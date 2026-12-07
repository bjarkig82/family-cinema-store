"""Private, replace-on-success cache of the official IMDb title ratings TSV."""
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import errno
import fcntl
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
from threading import Event
from time import monotonic
import zlib

import httpx


RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
HEADER = b"tconst\taverageRating\tnumVotes"
TITLE_ID = re.compile(r"tt[0-9]{7,10}")
ROW = re.compile(rb"(tt[0-9]{7,10})\t(10(?:\.0)?|[1-9](?:\.[0-9])?|\\N)\t([1-9][0-9]{0,9}|\\N)")
STAGE_NAME = re.compile(r"staging-[a-z0-9_]{8}\.sqlite3")
CHUNK = 64 * 1024
BATCH = 4096
MIB = 1024**2
MAX_COMPRESSED = 128 * MIB
MAX_EXPANDED = 512 * MIB
MAX_DB_BYTES = 512 * MIB
RESERVE_BYTES = 96 * MIB
MIN_ROWS = 100_000
MAX_ROWS = 10_000_000
MAX_SECONDS = 30 * 60


class SnapshotError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class SnapshotInfo:
    rows: int
    updated_at: datetime
    etag: str | None
    last_modified: str | None


def _etag(value):
    if value and len(value) <= 256 and re.fullmatch(r'(?:W/)?"[\x21\x23-\x7e]*"', value):
        return value
    return None


def _modified(value):
    if value and len(value) <= 64 and re.fullmatch(r"[A-Za-z0-9 ,:-]+", value):
        try:
            if parsedate_to_datetime(value).tzinfo is not None:
                return value
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def _metadata(db) -> SnapshotInfo:
    row = db.execute("SELECT rows, updated_at, etag, last_modified FROM snapshot WHERE id=1").fetchone()
    if row is None or type(row[0]) is not int or not 0 < row[0] <= MAX_ROWS:
        raise SnapshotError("unavailable")
    stamp = datetime.fromisoformat(row[1])
    if stamp.tzinfo is None:
        raise SnapshotError("unavailable")
    return SnapshotInfo(row[0], stamp, _etag(row[2]), _modified(row[3]))


def _space(directory):
    if shutil.disk_usage(directory).free < RESERVE_BYTES:
        raise SnapshotError("insufficient_space")


def _private_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid() or info.st_nlink != 1):
        raise SnapshotError("unavailable")


def _blocks(response, check):
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    compressed = expanded = 0
    declared = response.headers.get("content-length")
    if declared is not None and (not re.fullmatch(r"[0-9]{1,12}", declared)
                                 or not 0 < int(declared) <= MAX_COMPRESSED):
        raise SnapshotError("invalid_dataset")
    # Do not wait for a 64 KiB buffer to fill before observing cancellation
    # or the overall deadline on a slowly arriving response.
    for raw in response.iter_raw():
        check()
        compressed += len(raw)
        if compressed > MAX_COMPRESSED:
            raise SnapshotError("invalid_dataset")
        for start in range(0, len(raw), CHUNK):
            portion = memoryview(raw)[start:start + CHUNK]
            while portion:
                check()
                block = decoder.decompress(portion, CHUNK)
                expanded += len(block)
                if expanded > MAX_EXPANDED or decoder.unused_data:
                    raise SnapshotError("invalid_dataset")
                if block:
                    yield block
                portion = decoder.unconsumed_tail
    if not decoder.eof or (declared is not None and compressed != int(declared)):
        raise SnapshotError("invalid_dataset")


def _lines(blocks):
    pending = b""
    for block in blocks:
        *lines, pending = (pending + block).split(b"\n")
        if len(pending) > 64:
            raise SnapshotError("invalid_dataset")
        for line in lines:
            yield line.removesuffix(b"\r")
    if pending:
        yield pending


def _batches(blocks):
    lines = _lines(blocks)
    if next(lines, None) != HEADER:
        raise SnapshotError("invalid_dataset")
    batch = []
    for line in lines:
        match = ROW.fullmatch(line)
        if not match:
            raise SnapshotError("invalid_dataset")
        ident, score, votes = match.groups()
        count = None if votes == b"\\N" else int(votes)
        if count is not None and count > 2**31 - 1:
            raise SnapshotError("invalid_dataset")
        average = None if score == b"\\N" else float(score)
        batch.append((ident.decode("ascii"), average, count))
        if len(batch) == BATCH:
            yield batch
            batch = []
    if batch:
        yield batch


class IMDbSnapshot:
    def __init__(self, data_dir: Path, *, transport: httpx.BaseTransport | None = None):
        self.directory = Path(data_dir) / "imdb-cache"
        self.path = self.directory / "ratings.sqlite3"
        self.transport = transport

    def _directory_exists(self):
        try:
            info = self.directory.lstat()
        except FileNotFoundError:
            return False
        if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
                or info.st_uid != os.geteuid()):
            raise SnapshotError("unavailable")
        return True

    @contextmanager
    def _writer(self):
        if not self._directory_exists():
            self.directory.mkdir(mode=0o700, exist_ok=True)
        self._directory_exists()
        fd = os.open(self.directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SnapshotError("busy") from None
            # Clean stages left by interrupted writers, inside the owned directory only.
            for name in os.listdir(fd):
                if STAGE_NAME.fullmatch(name):
                    _private_file(self.directory / name)
                    os.unlink(name, dir_fd=fd)
            yield fd
        finally:
            os.close(fd)

    def _read(self, tconst: str | None):
        try:
            if not self._directory_exists():
                return None
            _private_file(self.path)
            uri = self.path.absolute().as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                info = _metadata(db)
                rating = db.execute("SELECT score, votes FROM ratings WHERE tconst=?", (tconst,)).fetchone() if tconst else None
                if rating is not None and (type(rating[0]) not in (float, int) or not 1 <= rating[0] <= 10
                                           or type(rating[1]) is not int or not 0 < rating[1] <= 2**31 - 1):
                    raise SnapshotError("unavailable")
                return info, rating
        except FileNotFoundError:
            return None
        except (OSError, sqlite3.Error, TypeError, ValueError):
            raise SnapshotError("unavailable") from None

    def info(self) -> SnapshotInfo | None:
        result = self._read(None)
        return result[0] if result else None

    def read(self, tconst: str) -> tuple[SnapshotInfo, tuple[float, int] | None] | None:
        return self._read(tconst if isinstance(tconst, str) and TITLE_ID.fullmatch(tconst) else None)

    def lookup(self, tconst: str) -> tuple[float, int] | None:
        result = self.read(tconst)
        return result[1] if result else None

    def _prior_for_refresh(self):
        try:
            _private_file(self.path)
        except FileNotFoundError:
            return None
        # Inspect the owned file before reusing validators. A damaged snapshot
        # needs a full response, and stays in place until its replacement is ready.
        try:
            uri = self.path.absolute().as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                info = _metadata(db)
                if (db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",)
                        and db.execute("SELECT count(*) FROM ratings").fetchone()[0] == info.rows):
                    db.execute("SELECT score,votes FROM ratings WHERE tconst=?", ("",)).fetchone()
                    return info
        except (sqlite3.DatabaseError, TypeError, ValueError):
            pass
        return None

    def _build(self, stage, response, previous, check):
        with closing(sqlite3.connect(stage)) as db:
            # Only this disposable staging DB uses relaxed durability. After close
            # we fsync both the completed file and publication directory.
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={MAX_DB_BYTES // page_size}")
            db.execute("CREATE TABLE ratings (tconst TEXT PRIMARY KEY, score REAL, votes INTEGER) WITHOUT ROWID")
            total = rows = 0
            for batch in _batches(_blocks(response, check)):
                check()
                _space(self.directory)
                total += len(batch)
                rows += sum(score is not None and votes is not None for _, score, votes in batch)
                if total > MAX_ROWS:
                    raise SnapshotError("invalid_dataset")
                db.executemany("INSERT INTO ratings VALUES (?,?,?)", batch)
            if rows < MIN_ROWS or (previous and rows * 10 < previous.rows * 9):
                raise SnapshotError("invalid_dataset")
            if rows != total:
                # Inserting incomplete records first detects duplicate title IDs
                # even when either occurrence is missing a field.
                db.execute("DELETE FROM ratings WHERE score IS NULL OR votes IS NULL")
            info = SnapshotInfo(rows, datetime.now(UTC), _etag(response.headers.get("etag")),
                                _modified(response.headers.get("last-modified")))
            db.execute("CREATE TABLE snapshot (id INTEGER PRIMARY KEY, rows INTEGER, updated_at TEXT, etag TEXT, last_modified TEXT)")
            db.execute("INSERT INTO snapshot VALUES (1,?,?,?,?)",
                       (rows, info.updated_at.isoformat(), info.etag, info.last_modified))
            db.commit()
            check()
            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise SnapshotError("invalid_dataset")
        return info

    def refresh(self, cancel: Event, *, publish: Callable[[Callable[[], None]], None] | None = None) -> SnapshotInfo:
        deadline = monotonic() + MAX_SECONDS
        def check():
            if cancel.is_set():
                raise SnapshotError("cancelled")
            if monotonic() >= deadline:
                raise SnapshotError("unavailable")

        try:
            check()
            with self._writer() as directory_fd:
                previous = self._prior_for_refresh()
                headers = {"Accept-Encoding": "identity"}
                if previous and previous.etag:
                    headers["If-None-Match"] = previous.etag
                if previous and previous.last_modified:
                    headers["If-Modified-Since"] = previous.last_modified
                with httpx.Client(transport=self.transport, follow_redirects=False, trust_env=False,
                                  timeout=httpx.Timeout(30, connect=10)) as client:
                    with client.stream("GET", RATINGS_URL, headers=headers) as response:
                        check()
                        if response.status_code == 304 and previous and len(headers) > 1:
                            return previous
                        if response.status_code != 200:
                            raise SnapshotError("unavailable")
                        _space(self.directory)
                        fd, name = tempfile.mkstemp(prefix="staging-", suffix=".sqlite3", dir=self.directory)
                        try:
                            info = self._build(name, response, previous, check)
                            os.fsync(fd)
                            def replace():
                                check()
                                os.replace(name, self.path)
                                os.fsync(directory_fd)
                            if publish is None:
                                replace()
                            else:
                                publish(replace)
                                if Path(name).exists():
                                    raise SnapshotError("cancelled")
                            return info
                        finally:
                            os.close(fd)
                            Path(name).unlink(missing_ok=True)
        except SnapshotError:
            raise
        except (sqlite3.IntegrityError, zlib.error):
            raise SnapshotError("invalid_dataset") from None
        except sqlite3.Error as exc:
            code = "insufficient_space" if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL else "unavailable"
            raise SnapshotError(code) from None
        except OSError as exc:
            raise SnapshotError("insufficient_space" if exc.errno == errno.ENOSPC else "unavailable") from None
        except httpx.HTTPError:
            raise SnapshotError("unavailable") from None

    def remove(self) -> None:
        """Remove the dataset under the writer lock without touching household data."""
        try:
            if self._directory_exists():
                with self._writer() as fd:
                    try:
                        _private_file(self.path)
                    except FileNotFoundError:
                        return
                    self.path.unlink()
                    os.fsync(fd)
        except OSError:
            raise SnapshotError("unavailable") from None
