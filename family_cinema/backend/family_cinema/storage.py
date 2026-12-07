"""Storage only beneath the documented HA media mount, with descriptor-relative IO."""
import hashlib
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Callable
from uuid import uuid4

GIB = 1024**3
SELECTION_PATH = r"(?:[A-Za-z0-9][A-Za-z0-9 _.-]{0,79}/)?family_cinema(?:_store)?"
SELECTION_PATTERN = "^" + SELECTION_PATH + "$"
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
STORAGE_LOCK = RLock()
OWNER_MARKER = ".family-cinema-owner"
# V1 requires native local Linux ownership, mode and durable rename semantics.
SUPPORTED_FILESYSTEMS = frozenset({"ext4", "xfs", "btrfs", "f2fs"})


class StorageError(ValueError):
    pass


@dataclass(frozen=True)
class StoragePolicy:
    warning_pct: int = 20
    reserve_pct: int = 10
    reserve_bytes: int = 2 * GIB
    library_cap_bytes: int | None = None

    def __post_init__(self):
        if not 0 <= self.warning_pct <= 100 or not 0 <= self.reserve_pct <= 100:
            raise ValueError("Invalid storage percentage")
        if self.reserve_bytes < 0 or (self.library_cap_bytes is not None and self.library_cap_bytes < 0):
            raise ValueError("Invalid storage byte limit")


@dataclass(frozen=True)
class StorageStatus:
    total: int = 0
    free: int = 0
    managed: int = 0
    warning: bool = False
    unavailable: bool = True
    root_id: str | None = None
    selection: str = "family_cinema"
    available_roots: tuple[str, ...] = ()


@dataclass(frozen=True)
class DiskUsage:
    total: int
    free: int


def disk_usage(fd: int) -> DiskUsage:
    usage = os.fstatvfs(fd)
    return DiskUsage(usage.f_blocks * usage.f_frsize, usage.f_bavail * usage.f_frsize)


def is_media_mount(path: Path, fd: int | None = None) -> bool:
    """Linux mountinfo detects bind mounts even when st_dev equals the parent."""
    try:
        mount_id = None
        if fd is not None:
            with open(f"/proc/self/fdinfo/{fd}", encoding="utf-8") as info:
                mount_id = next((line.split()[1] for line in info if line.startswith("mnt_id:")), None)
            if mount_id is None:
                return False
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            for line in mounts:
                fields = line.split()
                name = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
                if name == str(path) and (fd is None or fields[0] == mount_id):
                    separator = fields.index("-")
                    return fields[separator + 1] in SUPPORTED_FILESYSTEMS
    except (OSError, IndexError, ValueError):
        return False
    return False


class StorageManager:
    def __init__(self, media_mount: Path = Path("/media"), *, selection="family_cinema", policy=None,
                 managed_bytes: Callable[[str], int] = lambda _: 0, usage=None,
                 owner_id=None, expected_root_id=None, persist_binding=None):
        if not re.fullmatch(SELECTION_PATTERN, selection):
            raise StorageError("Invalid media root selection")
        self.media_mount = Path(media_mount)
        self.selection = selection
        self.policy = policy or StoragePolicy()
        self.managed_bytes = managed_bytes
        self.usage = usage or disk_usage
        self.owner_id = owner_id or uuid4().hex
        self.expected_root_id = expected_root_id
        self.persist_binding = persist_binding

    def bind(self, *, explicit=False) -> str:
        """Initialize a new private namespace; existing unmarked roots are never adopted."""
        with STORAGE_LOCK:
            with self.open_root(create=True, explicit=explicit) as (_, identity):
                if identity != self.expected_root_id:
                    if self.persist_binding is not None:
                        self.persist_binding(identity)
                    self.expected_root_id = identity
                return identity

    @property
    def root(self) -> Path:
        return self.media_mount / self.selection

    @staticmethod
    def _trusted_parent(path: Path, fd: int, expected=None):
        """Pin the trusted provisioning parent before and after namespace changes."""
        info = os.fstat(fd)
        visible = os.stat(path, follow_symlinks=False)
        snapshot = (info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode))
        visible_snapshot = (visible.st_dev, visible.st_ino, visible.st_uid, stat.S_IMODE(visible.st_mode))
        if (not stat.S_ISDIR(info.st_mode) or not stat.S_ISDIR(visible.st_mode)
                or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022
                or snapshot != visible_snapshot or (expected is not None and snapshot != expected)
                or not is_media_mount(path, fd)):
            raise StorageError("Media parent ownership or mount is unverified")
        return snapshot

    def available_roots(self) -> tuple[str, ...]:
        try:
            if not is_media_mount(self.media_mount):
                return ()
            base = os.open(self.media_mount, DIRECTORY_FLAGS)
            try:
                self._trusted_parent(self.media_mount, base)
                choices = self._choices(base, "")
                for name in os.listdir(base):
                    choice = f"{name}/family_cinema"
                    if re.fullmatch(SELECTION_PATTERN, choice) and is_media_mount(self.media_mount / name):
                        try:
                            child = os.open(name, DIRECTORY_FLAGS, dir_fd=base)
                            try:
                                self._trusted_parent(self.media_mount / name, child)
                                choices.extend(self._choices(child, name + "/"))
                            finally:
                                os.close(child)
                        except (OSError, StorageError):
                            continue
                return tuple(sorted(choices))
            finally:
                os.close(base)
        except (OSError, StorageError):
            return ()

    def _verified_existing(self, selection, *, foreign):
        probe = StorageManager(self.media_mount, selection=selection, owner_id=self.owner_id)
        try:
            with probe._open_root(read_only_reference=foreign, discover=True):
                return True
        except StorageError:
            return False

    def _choices(self, parent_fd, prefix):
        original, sibling = prefix + "family_cinema", prefix + "family_cinema_store"
        try:
            os.stat("family_cinema_store", dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            offer = self._verified_existing(original, foreign=True)
        else:
            offer = self._verified_existing(sibling, foreign=False)
        return [original, sibling] if offer else [original]

    def open_root(self, *, create=False, explicit=False, read_only_reference=False):
        return self._open_root(create=create, explicit=explicit, read_only_reference=read_only_reference)

    @contextmanager
    def _open_root(self, *, create=False, explicit=False, read_only_reference=False, discover=False):
        """Return (directory fd, persistent identity), never following a symlink."""
        if read_only_reference and (create or explicit or (not discover and not self.expected_root_id)):
            raise StorageError("Read-only references require an existing bound root")
        fds = []
        try:
            if not is_media_mount(self.media_mount):
                raise StorageError("Media mount unavailable")
            base = os.open(self.media_mount, DIRECTORY_FLAGS)
            fds.append(base)
            base_snapshot = self._trusted_parent(self.media_mount, base)
            parent = base
            parts = self.selection.split("/")
            leaf = parts[-1]
            if len(parts) == 2:
                if not is_media_mount(self.media_mount / parts[0]):
                    raise StorageError("Selected media mount unavailable")
                parent = os.open(parts[0], DIRECTORY_FLAGS, dir_fd=base)
                fds.append(parent)
                if not is_media_mount(self.media_mount / parts[0], parent):
                    raise StorageError("Selected media mount changed")
            parent_path = self.root.parent
            parent_snapshot = self._trusted_parent(parent_path, parent)
            if not read_only_reference and os.fstatvfs(parent).f_flag & os.ST_RDONLY:
                raise StorageError("Media mount is read-only")
            created = False
            provision = create and (self.expected_root_id is None or explicit)
            if provision and leaf == "family_cinema_store":
                try:
                    os.stat(leaf, dir_fd=parent, follow_symlinks=False)
                    provision = False
                except FileNotFoundError:
                    original = self.selection.removesuffix("_store")
                    if not explicit or not self._verified_existing(original, foreign=True):
                        raise StorageError("Select the separate storage root in Settings first")
            if provision:
                try:
                    os.mkdir(leaf, mode=0o700, dir_fd=parent)
                    created = True
                except FileExistsError:
                    pass
            root = os.open(leaf, DIRECTORY_FLAGS, dir_fd=parent)
            fds.append(root)
            if not read_only_reference and (os.fstatvfs(root).f_flag & os.ST_RDONLY or not os.access(
                ".", os.W_OK | os.X_OK, dir_fd=root, effective_ids=True
            )):
                raise StorageError("Media root is not writable")
            p, r = os.fstat(parent), os.fstat(root)
            # Mounted subdirectories cannot silently cross to another filesystem.
            self._trusted_parent(self.media_mount, base, base_snapshot)
            self._trusted_parent(parent_path, parent, parent_snapshot)
            if (p.st_dev != r.st_dev or not stat.S_ISDIR(r.st_mode) or
                    not is_media_mount(parent_path, root) or is_media_mount(self.root)):
                raise StorageError("Invalid managed media root")
            # A private namespace is the trust boundary for descriptor-relative
            # mutations: only our UID (and privileged host administrators) may
            # edit entries. Never chmod/chown/adopt an existing shared directory.
            if r.st_uid != os.geteuid() or stat.S_IMODE(r.st_mode) != 0o700:
                raise StorageError("Managed directory must be private and app-owned")
            def root_identity(owner):
                return hashlib.sha256(
                    f"{owner}:{self.selection}:{p.st_dev}:{p.st_ino}:{r.st_dev}:{r.st_ino}".encode()
                ).hexdigest()
            identity = root_identity(self.owner_id)
            if created:
                marker = os.open(OWNER_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                 os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=root)
                try:
                    marker_content = f"{self.owner_id}:{identity}".encode()
                    if os.write(marker, marker_content) != len(marker_content):
                        raise StorageError("Could not initialize ownership marker")
                    os.fsync(marker)
                finally:
                    os.close(marker)
                os.fsync(root)
                os.fsync(parent)
            self._trusted_parent(self.media_mount, base, base_snapshot)
            self._trusted_parent(parent_path, parent, parent_snapshot)
            marker = os.open(OWNER_MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC |
                             os.O_NONBLOCK, dir_fd=root)
            try:
                info = os.fstat(marker)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
                        stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                    raise StorageError("Managed directory ownership mismatch")
                content = os.read(marker, 256)
                owner = self.owner_id
                if read_only_reference:
                    # Derive the owner ONLY from the local private marker. Never install
                    # it as this app's storage owner or accept one from a transfer file.
                    prefix = content.partition(b":")[0]
                    if not re.fullmatch(b"[0-9a-f]{32}", prefix):
                        raise StorageError("Original media ownership cannot be verified")
                    owner = prefix.decode("ascii")
                    if owner == self.owner_id:
                        raise StorageError("Source and destination share a storage owner")
                    identity = root_identity(owner)
                if content != f"{owner}:{identity}".encode():
                    raise StorageError("Managed directory ownership mismatch")
            finally:
                os.close(marker)
            if not discover and self.expected_root_id != identity and not (create and
                    (self.expected_root_id is None or (explicit and created))):
                raise StorageError("Managed root identity changed")
            visible_root = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
            if (visible_root.st_dev, visible_root.st_ino, visible_root.st_uid, stat.S_IMODE(visible_root.st_mode)) != (
                    r.st_dev, r.st_ino, r.st_uid, stat.S_IMODE(r.st_mode)):
                raise StorageError("Managed root changed")
            yield root, identity
        except OSError as error:
            raise StorageError("Media storage unavailable") from error
        finally:
            for fd in reversed(fds):
                os.close(fd)

    def status(self, *, discover=True) -> StorageStatus:
        choices = self.available_roots() if discover else ()
        try:
            with self.open_root() as (fd, identity):
                usage = self.usage(fd)
                return StorageStatus(usage.total, usage.free, self.managed_bytes(identity),
                                     usage.free * 100 <= usage.total * self.policy.warning_pct,
                                     False, identity, self.selection, choices)
        except StorageError:
            return StorageStatus(selection=self.selection, available_roots=choices)

    def can_write(self, additional_bytes: int, reserved_bytes: int = 0, *, expected_root_id=None) -> bool:
        if additional_bytes < 0 or reserved_bytes < 0:
            return False
        status = self.status(discover=False)
        if status.unavailable or (expected_root_id is not None and status.root_id != expected_root_id):
            return False
        required = additional_bytes + reserved_bytes
        reserve = max((status.total * self.policy.reserve_pct + 99) // 100, self.policy.reserve_bytes)
        return (status.free - required >= reserve and
                (self.policy.library_cap_bytes is None or
                 status.managed + required <= self.policy.library_cap_bytes))

    def resolve(self, relative_path: str) -> Path:
        """Only immediate managed-directory entries are supported; no unsafe joins."""
        if (not relative_path or relative_path in (".", "..") or
                "/" in relative_path or "\\" in relative_path or "\0" in relative_path):
            raise StorageError("Invalid relative media path")
        with self.open_root() as (fd, _):
            try:
                info = os.stat(relative_path, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(info.st_mode):
                    raise StorageError("Invalid media file")
        return self.root / relative_path
