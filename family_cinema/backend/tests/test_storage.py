import os
from types import SimpleNamespace

import pytest

from family_cinema.storage import StorageManager, StoragePolicy, StorageError
from family_cinema.settings import Settings

GIB = 1024**3


@pytest.fixture
def storage(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    capacity = SimpleNamespace(total=100 * GIB, free=50 * GIB)
    manager = StorageManager(media, usage=lambda fd: capacity)
    manager.bind()
    return manager, capacity, media


def test_default_and_path_containment(storage):
    manager, _, media = storage
    assert Settings().media_root.as_posix() == "/media/family_cinema"
    assert manager.status().unavailable is False
    assert manager.resolve("movie.mp4") == media / "family_cinema" / "movie.mp4"
    (media / "family_cinema" / "link").symlink_to(media)
    for path in ("../unrelated", "/absolute", "x/../../unrelated", "link", "link/file", ""):
        with pytest.raises(StorageError):
            manager.resolve(path)


def test_reserves_and_cap(storage):
    manager, capacity, media = storage
    capacity.free = 19 * GIB
    assert manager.status().warning
    assert manager.can_write(9 * GIB, 0)
    assert not manager.can_write(9 * GIB, 1)
    capacity.total = 10 * GIB
    capacity.free = 2 * GIB
    assert not manager.can_write(1, 0)
    manager = StorageManager(media, policy=StoragePolicy(library_cap_bytes=100), managed_bytes=lambda _: 60,
                             usage=lambda fd: SimpleNamespace(total=100 * GIB, free=50 * GIB),
                             owner_id=manager.owner_id, expected_root_id=manager.expected_root_id)
    assert manager.can_write(30, 10)
    assert not manager.can_write(31, 10)


def test_other_mount_missing_readonly_and_changed(storage, monkeypatch):
    manager, capacity, media = storage
    old_id = manager.status().root_id
    (media / "family_cinema").rename(media / "previous")
    (media / "family_cinema").mkdir(mode=0o700)
    assert manager.status().unavailable
    (media / "family_cinema").rmdir()
    (media / "previous").rename(media / "family_cinema")
    network = media / "network"
    network.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda p, fd=None: p in (media, network))
    alternate = StorageManager(media, selection="network/family_cinema", usage=lambda fd: capacity)
    alternate.bind()
    assert alternate.status().root_id != old_id
    assert "network/family_cinema" in manager.status().available_roots
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda p, fd=None: p == media)
    assert alternate.status().unavailable
    assert not alternate.can_write(1, 0)
    monkeypatch.setattr("family_cinema.storage.os.fstatvfs", lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    assert manager.status().unavailable


def test_existing_shared_directory_not_adopted(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    root = media / "family_cinema"
    root.mkdir(mode=0o755)
    unrelated = root / "fixture.mp4"
    unrelated.write_bytes(b"unrelated")
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda p, fd=None: p == media)
    manager = StorageManager(media)
    assert manager.status().unavailable
    with pytest.raises(StorageError):
        manager.bind()
    assert unrelated.read_bytes() == b"unrelated"


def test_untrusted_provisioning_parent_is_rejected(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    media.chmod(0o777)
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda p, fd=None: p == media)
    manager = StorageManager(media)
    with pytest.raises(StorageError):
        manager.bind()
    assert not (media / "family_cinema").exists()


@pytest.mark.parametrize("fs_type,allowed", [("ext4", True), ("cifs", False), ("nfs4", False), ("overlay", False)])
def test_mountinfo_filesystem_policy(tmp_path, monkeypatch, fs_type, allowed):
    from io import StringIO
    from family_cinema.storage import is_media_mount
    media = tmp_path / "media"
    mountinfo = f"37 22 8:1 / {media} rw,relatime - {fs_type} /dev/mock rw\n"

    def fixture_open(path, *args, **kwargs):
        if path == "/proc/self/mountinfo":
            return StringIO(mountinfo)
        if path == "/proc/self/fdinfo/42":
            return StringIO("mnt_id:\t37\n")
        raise AssertionError("Unexpected fixture path")

    monkeypatch.setattr("builtins.open", fixture_open)
    assert is_media_mount(media, 42) is allowed


def test_provisioning_rechecks_parent_before_marker(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda p, fd=None: p == media)
    original = os.mkdir

    def fixture_mkdir(path, *args, **kwargs):
        original(path, *args, **kwargs)
        if path == "family_cinema":
            media.chmod(0o775)  # simulate trusted administrator's concurrent permission change

    monkeypatch.setattr("family_cinema.storage.os.mkdir", fixture_mkdir)
    with pytest.raises(StorageError):
        StorageManager(media).bind()
    assert not (media / "family_cinema" / ".family-cinema-owner").exists()


def test_sibling_is_explicit_and_requires_a_verified_foreign_default(storage):
    original, _, media = storage
    assert original.available_roots() == ("family_cinema",)
    with pytest.raises(StorageError):
        StorageManager(media, selection="family_cinema_store", owner_id=original.owner_id).bind(explicit=True)
    other = StorageManager(media, selection="family_cinema_store")
    assert "family_cinema_store" in other.available_roots()
    with pytest.raises(StorageError):
        other.bind()
    assert not (media / "family_cinema_store").exists()
    (media / "family_cinema" / ".family-cinema-owner").write_bytes(b"unverified marker")
    assert "family_cinema_store" not in other.available_roots()
    with pytest.raises(StorageError):
        other.bind(explicit=True)
    assert not (media / "family_cinema_store").exists()


@pytest.mark.parametrize("occupied", ["unmarked", "symlink", "third_owner"])
def test_sibling_never_adopts_or_clobbers_existing_directory(storage, occupied):
    original, _, media = storage
    sibling = media / "family_cinema_store"
    if occupied == "symlink":
        sibling.symlink_to(original.root, target_is_directory=True)
    elif occupied == "third_owner":
        StorageManager(media, selection="family_cinema_store").bind(explicit=True)
    else:
        sibling.mkdir(mode=0o700)
    private = sibling / "existing.mp4"
    private.write_bytes(b"original household content")
    other = StorageManager(media, selection="family_cinema_store")
    assert "family_cinema_store" not in other.available_roots()
    with pytest.raises(StorageError):
        other.bind(explicit=True)
    assert private.read_bytes() == b"original household content"
