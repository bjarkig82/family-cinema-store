"""Synthetic gzip fixtures only; every refresh has an injected HTTP transport."""
import gzip
from contextlib import closing
import sqlite3
from threading import Event
from types import SimpleNamespace

import httpx
import pytest

from family_cinema.providers import imdb_snapshot as module
from family_cinema.providers.imdb_snapshot import IMDbSnapshot, RATINGS_URL, SnapshotError

HEADER = b"tconst\taverageRating\tnumVotes\n"
FIRST = b"tt0000001\t7.2\t10\n"
SECOND = b"tt0000002\t10.0\t200\n"
DATE = "Wed, 03 Dec 2025 12:34:56 GMT"


class Wire(httpx.SyncByteStream):
    def __init__(self, compressed, step=11):
        self.compressed = compressed
        self.step = step

    def __iter__(self):
        for pos in range(0, len(self.compressed), self.step):
            yield self.compressed[pos:pos + self.step]


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "MIN_ROWS", 2)
    state = dict(status=200, compressed=gzip.compress(HEADER + FIRST + SECOND),
                 headers={"ETag": '"fixture"', "Last-Modified": DATE})
    requests = []

    def handler(request):
        assert request.method == "GET" and str(request.url) == RATINGS_URL
        requests.append(request)
        return httpx.Response(state["status"], headers=state["headers"], stream=Wire(state["compressed"]))

    return IMDbSnapshot(tmp_path, transport=httpx.MockTransport(handler)), state, requests


def test_private_indexed_read_and_conditional_304(snapshot):
    cache, state, calls = snapshot
    assert cache.info() is None and cache.read("tt0000001") is None
    assert not cache.directory.exists()
    info = cache.refresh(Event())
    assert info.rows == 2 and info.updated_at.utcoffset().total_seconds() == 0
    assert cache.path.stat().st_mode & 0o777 == 0o600
    assert cache.directory.stat().st_mode & 0o777 == 0o700
    assert cache.read("tt0000001") == (info, (7.2, 10))
    assert cache.read("tt0000003") == (info, None)
    assert cache.lookup("tt0000001' OR 1=1") is None
    with closing(sqlite3.connect(cache.path)) as db:
        plan = db.execute("EXPLAIN QUERY PLAN SELECT score,votes FROM ratings WHERE tconst=?", ("tt0000001",)).fetchone()
        assert "PRIMARY KEY" in plan[-1]
    old_inode = cache.path.stat().st_ino
    state.update(status=304, compressed=b"")
    assert cache.refresh(Event()) == info
    assert cache.path.stat().st_ino == old_inode
    assert calls[0].headers["accept-encoding"] == "identity"
    assert "if-none-match" not in calls[0].headers
    assert calls[1].headers["if-none-match"] == '"fixture"'
    assert calls[1].headers["if-modified-since"] == DATE
    assert sorted(cache.directory.iterdir()) == [cache.path]
    cache.remove()
    assert cache.info() is None


@pytest.mark.parametrize("bad", [
    b"wrong header\n" + FIRST + SECOND, HEADER + FIRST + FIRST, HEADER + FIRST,
    HEADER + FIRST + b"tt0000002\t10.0\t", HEADER + FIRST + b"nm0000002\t5.2\t2\n",
    HEADER + FIRST + b"tt0000002\t10.1\t10\n", HEADER + FIRST + b"tt0000002\t7.2\t0\n",
    HEADER + FIRST + b"tt0000002\t7.2\t1\tprivate-text\n", HEADER + FIRST + b"x" * 1000,
    HEADER + FIRST + b"tt0000002\tbad\t\\N\n", HEADER + FIRST + b"tt0000002\t\\N\tbroken\n",
    HEADER + FIRST + SECOND + b"tt0000002\t\\N\t\\N\n",
])
def test_malformed_source_keeps_prior_snapshot(snapshot, bad):
    cache, state, _ = snapshot
    last_good = cache.refresh(Event())
    state["compressed"] = gzip.compress(bad)
    with pytest.raises(SnapshotError, match="^invalid_dataset$"):
        cache.refresh(Event())
    assert cache.read("tt0000002") == (last_good, (10.0, 200))
    assert list(cache.directory.iterdir()) == [cache.path]


@pytest.mark.parametrize("corruption", ["truncated", "extra", "concatenated", "crc", "size_header"])
def test_rejects_incomplete_or_extra_gzip(snapshot, corruption):
    cache, state, _ = snapshot
    data = state["compressed"]
    if corruption == "truncated":
        state["compressed"] = data[:-4]
    elif corruption == "extra":
        state["compressed"] = data + b"garbage"
    elif corruption == "concatenated":
        state["compressed"] = data + gzip.compress(HEADER + FIRST + SECOND)
    elif corruption == "crc":
        state["compressed"] = data[:-8] + bytes([data[-8] ^ 0x01]) + data[-7:]
    else:
        state["headers"]["content-length"] = str(len(data) + 1)
    with pytest.raises(SnapshotError, match="^invalid_dataset$"):
        cache.refresh(Event())
    assert not list(cache.directory.iterdir())


def test_crlf_optional_final_newline_and_missing_values(snapshot):
    cache, state, _ = snapshot
    state["compressed"] = gzip.compress((HEADER + FIRST + SECOND +
        b"tt0000003\t\\N\t10\ntt0000004\t6.5\t\\N").replace(b"\n", b"\r\n"))
    assert cache.refresh(Event()).rows == 2
    assert cache.lookup("tt0000003") is None and cache.lookup("tt0000004") is None
    assert cache.lookup("tt0000002") == (10.0, 200)


@pytest.mark.parametrize("damage", ["corrupt", "missing_table"])
def test_valid_full_response_recovers_owned_damaged_database(snapshot, damage):
    cache, _, requests = snapshot
    cache.refresh(Event())
    if damage == "corrupt":
        cache.path.write_bytes(b"damaged")
    else:
        with closing(sqlite3.connect(cache.path)) as db:
            db.execute("DROP TABLE ratings")
            db.commit()
    cache.refresh(Event())
    assert all(header not in requests[-1].headers for header in ("if-none-match", "if-modified-since"))
    assert cache.lookup("tt0000001") == (7.2, 10)


def test_refuses_foreign_file_and_symlink_instead_of_replacing_or_deleting(snapshot, tmp_path):
    cache, _, requests = snapshot
    cache.directory.mkdir(mode=0o700)
    target = tmp_path / "household-data"
    target.write_bytes(b"private")
    cache.path.symlink_to(target)
    with pytest.raises(SnapshotError, match="unavailable"):
        cache.refresh(Event())
    with pytest.raises(SnapshotError, match="unavailable"):
        cache.remove()
    assert not requests and target.read_bytes() == b"private"


@pytest.mark.parametrize("limit", ["MAX_COMPRESSED", "MAX_EXPANDED", "MAX_ROWS"])
def test_bounds_the_stream_not_only_response_headers(snapshot, monkeypatch, limit):
    cache, _, _ = snapshot
    monkeypatch.setattr(module, limit, 1)
    with pytest.raises(SnapshotError, match="^invalid_dataset$"):
        cache.refresh(Event())
    assert cache.info() is None


def test_same_count_and_growth_accepted_unexpected_drop_refused(snapshot):
    cache, state, _ = snapshot
    state["compressed"] = gzip.compress(HEADER + b"".join(f"tt{i:07d}\t8.2\t3\n".encode() for i in range(20)))
    original = cache.refresh(Event())
    state["compressed"] = gzip.compress(HEADER + FIRST + SECOND)
    with pytest.raises(SnapshotError, match="^invalid_dataset$"):
        cache.refresh(Event())
    assert cache.info() == original
    state["compressed"] = gzip.compress(HEADER + b"".join(f"tt{i:07d}\t9.2\t4\n".encode() for i in range(21)))
    assert cache.refresh(Event()).rows == 21
    assert cache.lookup("tt0000015") == (9.2, 4)


def test_redirect_unsolicited_304_free_space_and_guarded_cancel(snapshot, monkeypatch):
    cache, state, calls = snapshot
    state["status"] = 304
    with pytest.raises(SnapshotError, match="^unavailable$"):
        cache.refresh(Event())
    state.update(status=302, headers={"Location": "https://example.invalid/"})
    with pytest.raises(SnapshotError, match="^unavailable$"):
        cache.refresh(Event())
    assert len(calls) == 2
    state.update(status=200, headers={})
    original = cache.refresh(Event())
    cancel = Event()
    def cancel_before_publish(replace):
        cancel.set()
        replace()
    with pytest.raises(SnapshotError, match="^cancelled$"):
        cache.refresh(cancel, publish=cancel_before_publish)
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(SnapshotError, match="^insufficient_space$"):
        cache.refresh(Event())
    assert cache.info() == original
    assert list(cache.directory.iterdir()) == [cache.path]


def test_only_one_writer_and_cleanup_of_abandoned_stage(snapshot):
    cache, _, _ = snapshot
    cache.refresh(Event())
    stage = cache.directory / "staging-aaaaaaaa.sqlite3"
    stage.write_bytes(b"abandoned")
    stage.chmod(0o600)
    other = cache.directory / "unrelated"
    other.touch()
    def guarded(replace):
        with pytest.raises(SnapshotError, match="^busy$"):
            cache.refresh(Event())
        assert not stage.exists()
        replace()
    cache.refresh(Event(), publish=guarded)
    cache.remove()
    assert other.exists()


@pytest.mark.parametrize("outcome", ["cancel", "disconnect"])
def test_midstream_interruption_closes_stream_and_preserves_cache(snapshot, outcome):
    cache, _, _ = snapshot
    original = cache.refresh(Event())
    cancel = Event()
    closed = []
    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            data = gzip.compress(HEADER + FIRST + SECOND)
            yield data[:4]
            if outcome == "disconnect":
                raise httpx.ReadError("fixture connection lost")
            cancel.set()
            yield data[4:5]
            pytest.fail("A slow stream continued after cancellation")

        def close(self):
            closed.append(True)

    cache.transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Interrupted()))
    code = "cancelled" if outcome == "cancel" else "unavailable"
    with pytest.raises(SnapshotError, match=f"^{code}$"):
        cache.refresh(cancel)
    assert closed and cache.read("tt0000001") == (original, (7.2, 10))
    assert list(cache.directory.iterdir()) == [cache.path]


def test_readers_see_one_complete_snapshot_across_publication(snapshot):
    cache, state, _ = snapshot
    original = cache.refresh(Event())
    state["compressed"] = gzip.compress(HEADER + FIRST.replace(b"7.2", b"5.6") + SECOND)
    def inspect(replace):
        assert cache.read("tt0000001") == (original, (7.2, 10))
        replace()
        assert cache.lookup("tt0000001") == (5.6, 10)
    cache.refresh(Event(), publish=inspect)
