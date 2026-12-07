"""Private, opt-in scheduler for the local IMDb ratings snapshot."""
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import fcntl
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

from .providers.imdb_snapshot import SnapshotError


COOLDOWN = 15 * 60
RETRY_DELAYS = (COOLDOWN, 60 * 60)
STALE_AFTER = 36 * 3600
POLL_SECONDS = 30
PUBLIC_ERRORS = {"invalid_dataset", "insufficient_space", "busy", "unavailable"}


def utcnow():
    return datetime.now(UTC)


def next_night(now: datetime):
    night = now.astimezone(UTC).replace(hour=3, minute=0, second=0, microsecond=0)
    return (night if night > now else night + timedelta(days=1)).timestamp()


def _date(stamp):
    return datetime.fromtimestamp(stamp, UTC) if stamp is not None else None


class CacheActionError(ValueError):
    def __init__(self, status_code, message):
        self.status_code = status_code
        super().__init__(message)


class _RunCancellation(threading.Event):
    """Also observe consent changes made by another server process."""

    def __init__(self, service, generation):
        super().__init__()
        self.service = service
        self.generation = generation
        self.next_check = 0.0

    def is_set(self):
        if not super().is_set() and time.monotonic() >= self.next_check:
            with self.service._transaction() as db:
                state = self.service._read(db)
            if not state["enabled"] or state["generation"] != self.generation:
                self.set()
            self.next_check = time.monotonic() + 0.25
        return super().is_set()


class IMDbCacheService:
    def __init__(self, data_dir: Path, snapshot, *, clock=utcnow):
        self.snapshot = snapshot
        self.clock = clock
        self.directory = Path(data_dir) / "imdb-cache-control"
        self.database = self.directory / "scheduler.sqlite3"
        self.worker_lock = self.directory / "worker.lock"
        self.wake = threading.Event()
        self.shutdown = threading.Event()
        self.guard = threading.Lock()
        self.cancel = None
        self.thread = None
        self.available = True
        try:
            self._initialize()
        except (OSError, sqlite3.Error):
            # Leave unknown consent and damaged data untouched. The rest of Family Cinema can start.
            self.available = False

    def _initialize(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._verify_directory()
        directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # Serialize only initialization; a second server can still attach during a refresh.
            fcntl.flock(directory_fd, fcntl.LOCK_EX)
            has_database = os.path.lexists(self.database)
            has_lock = os.path.lexists(self.worker_lock)
            if has_database != has_lock:
                raise OSError("IMDb cache control files are incomplete")
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            if not has_database:
                flags |= os.O_CREAT | os.O_EXCL
            for path in (self.database, self.worker_lock):
                fd = os.open(path, flags, 0o600)
                try:
                    self._verify_file(os.fstat(fd))
                finally:
                    os.close(fd)
            self._initialize_database(create=not has_database)
        finally:
            os.close(directory_fd)

    def _initialize_database(self, *, create):
        with self._transaction(write=True) as db:
            if create:
                db.execute("""CREATE TABLE schedule (
                    id INTEGER PRIMARY KEY CHECK (id=1), enabled INTEGER NOT NULL DEFAULT 0,
                    generation INTEGER NOT NULL DEFAULT 0, running INTEGER NOT NULL DEFAULT 0,
                    retries INTEGER NOT NULL DEFAULT 0, due REAL, attempt REAL, checked REAL,
                    success REAL, error TEXT)""")
                db.execute("INSERT INTO schedule(id) VALUES (1)")
            self._read(db)

    @contextmanager
    def _transaction(self, *, write=False):
        if not self.available:
            raise OSError("IMDb cache controls are unavailable")
        self._verify_directory()
        self._verify_file(self.database.lstat())
        for suffix in ("-journal", "-wal", "-shm"):
            try:
                self._verify_file(Path(str(self.database) + suffix).lstat())
            except FileNotFoundError:
                pass
        with closing(sqlite3.connect(self.database, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def _verify_directory(self):
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise OSError("IMDb cache controls require a private directory")

    @staticmethod
    def _verify_file(info):
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise OSError("IMDb cache controls require a private regular file")

    @staticmethod
    def _read(db):
        state = db.execute("""SELECT enabled, generation, running, retries, due, attempt,
                           checked, success, error FROM schedule WHERE id=1""").fetchone()
        if (state is None or state["enabled"] not in (0, 1) or state["running"] not in (0, 1)
                or type(state["generation"]) is not int or state["generation"] < 0
                or state["retries"] not in range(len(RETRY_DELAYS) + 1)
                or state["error"] not in PUBLIC_ERRORS | {None, "interrupted"}):
            raise sqlite3.DatabaseError("Invalid IMDb cache control state")
        for field in ("due", "attempt", "checked", "success"):
            value = state[field]
            if value is not None and (not isinstance(value, (int, float)) or not 0 <= value < 253402300799):
                raise sqlite3.DatabaseError("Invalid IMDb cache control timestamp")
        return state

    @property
    def enabled(self):
        try:
            with self._transaction() as db:
                return bool(self._read(db)["enabled"])
        except (OSError, sqlite3.Error):
            return False

    def status(self):
        with self._transaction() as db:
            state = self._read(db)
            enabled = bool(state["enabled"])
            try:
                info = self.snapshot.info() if enabled else None
                error = state["error"]
            except SnapshotError:
                info, error = None, "unavailable"
            if not enabled:
                status = "disabled"
            elif state["running"]:
                status = "refreshing"
            elif error:
                status = "error"
            elif not info or (state["due"] is not None and state["due"] <= self.clock().timestamp()):
                status = "scheduled"
            else:
                status = "ready"
            return {"enabled": enabled, "status": status, "rows": info.rows if info else 0,
                    "updated_at": info.updated_at if info else None,
                    "last_checked_at": _date(state["checked"]) if enabled else None,
                    "next_refresh_at": _date(state["due"]) if enabled else None,
                    "error": error if enabled else None, "can_manage": True}

    def rating(self, tconst):
        try:
            with self._transaction() as db:
                state = self._read(db)
                if not state["enabled"]:
                    return None
                result = self.snapshot.read(tconst)
                if not result or not result[1]:
                    return None
                info, score = result
                stale = (bool(state["error"]) or state["success"] is None or
                         self.clock().timestamp() - state["success"] > STALE_AFTER)
                return (*score, info.updated_at, stale)
        except (SnapshotError, OSError, sqlite3.Error):
            return None

    def set_enabled(self, enabled: bool):
        with self.guard, self._transaction(write=True) as db:
            state = self._read(db)
            if bool(state["enabled"]) != enabled:
                # Preserve cooldown / backoff when rapidly toggling consent.
                now = self.clock().timestamp()
                due = max(now, (state["attempt"] or 0) + COOLDOWN)
                if state["error"] and state["due"] is not None:
                    due = max(due, state["due"])
                db.execute("""UPDATE schedule SET enabled=?, generation=generation+1,
                           running=0, due=? WHERE id=1""", (enabled, due if enabled else state["due"]))
                if not enabled and self.cancel is not None:
                    self.cancel.set()
        self.wake.set()

    def request_refresh(self):
        with self._transaction(write=True) as db:
            state = self._read(db)
            if not state["enabled"]:
                raise CacheActionError(409, "Enable the IMDb ratings cache first.")
            now = self.clock().timestamp()
            if state["running"] or (state["due"] is not None and state["due"] <= now):
                return
            if state["attempt"] is not None and now < state["attempt"] + COOLDOWN:
                raise CacheActionError(429, "Wait before requesting another IMDb refresh.")
            db.execute("UPDATE schedule SET due=?, retries=0 WHERE id=1", (now,))
        self.wake.set()

    def _claim(self, db, now):
        state = self._read(db)
        if not state["enabled"] or self.shutdown.is_set():
            return None
        if state["running"]:
            # The OS released the exclusive worker lock on process exit.
            self._failure(db, state, now, "interrupted")
            return None
        if state["due"] is None or now.timestamp() < state["due"]:
            return None
        db.execute("UPDATE schedule SET running=1, due=NULL, attempt=? WHERE id=1", (now.timestamp(),))
        return state["generation"]

    @staticmethod
    def _failure(db, state, now, error):
        retry = state["retries"]
        if retry < len(RETRY_DELAYS):
            due = min(now.timestamp() + RETRY_DELAYS[retry], next_night(now))
            retry = 0 if due == next_night(now) else retry + 1
        else:
            due, retry = next_night(now), 0
        db.execute("""UPDATE schedule SET running=0, due=?, retries=?, checked=?, error=?
                   WHERE id=1""", (due, retry, now.timestamp(), error))

    def run_due(self):
        """Run at most one due attempt. The OS lock spans network I/O, never a DB transaction."""
        if not self.available:
            return
        with self._transaction() as db:
            state = self._read(db)
            if (not state["enabled"] or not state["running"] and
                    (state["due"] is None or state["due"] > self.clock().timestamp())):
                return
        with os.fdopen(os.open(self.worker_lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lockfile:
            self._verify_file(os.fstat(lockfile.fileno()))
            try:
                fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            with self.guard, self._transaction(write=True) as db:
                generation = self._claim(db, self.clock())
                if generation is None:
                    return
                cancel = self.cancel = _RunCancellation(self, generation)
            try:
                self._refresh(generation, cancel)
            finally:
                with self.guard:
                    self.cancel = None

    def _refresh(self, generation, cancel):
        def publish(replace):
            with self._transaction(write=True) as db:
                state = self._read(db)
                if cancel.is_set() or not state["enabled"] or state["generation"] != generation:
                    raise SnapshotError("cancelled")
                replace()

        try:
            self.snapshot.refresh(cancel, publish=publish)
            error = None
        except SnapshotError as exc:
            error = exc.code if exc.code in PUBLIC_ERRORS else "interrupted"
        except Exception:
            # Transport errors can contain URLs/headers. No exception text is persisted or exposed.
            error = "unavailable"
        with self._transaction(write=True) as db:
            state = self._read(db)
            if state["generation"] != generation or not state["enabled"]:
                return
            now = self.clock()
            if error:
                self._failure(db, state, now, error)
            else:
                db.execute("""UPDATE schedule SET running=0, retries=0, due=?, checked=?,
                           success=?, error=NULL WHERE id=1""",
                           (next_night(now), now.timestamp(), now.timestamp()))

    def _worker(self):
        while not self.shutdown.is_set():
            self.wake.clear()
            try:
                self.run_due()
            except (OSError, sqlite3.Error):
                # SQLite can be temporarily unavailable, and its durable due time survives this poll.
                pass
            if not self.shutdown.is_set():
                self.wake.wait(POLL_SECONDS)

    def start(self):
        with self.guard:
            if self.available and self.thread is None and not self.shutdown.is_set():
                self.thread = threading.Thread(target=self._worker, name="imdb-cache", daemon=True)
                self.thread.start()

    def close(self):
        with self.guard:
            self.shutdown.set()
            if self.cancel is not None:
                self.cancel.set()
            thread = self.thread
        self.wake.set()
        if thread is not None:
            thread.join()
