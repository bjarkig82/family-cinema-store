from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json

import pytest
from sqlalchemy import event, func, select, text

from family_cinema import state_transfer as transfer
from family_cinema.db import create_database, make_session_factory, migrate
from family_cinema.jellyfin_account import JellyfinAccount
from family_cinema.models import HouseholdProfile, TitleRef, TitleSummary, WatchlistRecord, WatchProgressRecord
from family_cinema.providers.mock import GRANT
from family_cinema.settings import ProviderKey, SettingRecord, SettingsPatch, load_public_settings, patch_public_settings


@pytest.fixture
def pair(tmp_path, settings):
    factories = []
    for name in ("source", "target"):
        engine = create_database(tmp_path / name)
        migrate(engine)
        factories.append(make_session_factory(engine))
    return *factories, settings


STAMP = datetime(2025, 4, 3, 2, 1, 1, 123456)


def sample(session):
    summary = TitleSummary(ref=TitleRef(kind="movie", tmdb_id=12), title="Synthetic film",
                           vote_average=7, release_date="2022-01-02",
                           poster_url="https://image.tmdb.org/t/p/w500/fixture.jpg")
    session.add_all([
        SettingRecord(name="public", value='{"theme":"dark","retention_kind":"watched"}'),
        WatchlistRecord(profile_id="household", kind="movie", tmdb_id=12,
                        payload=summary.model_dump_json(), saved_at=STAMP),
        WatchProgressRecord(profile_id="household", ref_key="episode:3:0:4", position=21.4,
                            duration=47.0, status="partial", updated_at=STAMP, manual=False,
                            observed_at=STAMP, source="plex"),
    ])
    session.commit()


def dump(factory, settings):
    with factory() as session:
        return transfer.export_state(session, settings)


def apply(factory, settings, blob, preview=False):
    with factory() as session:
        return transfer.import_state(session, settings, blob, preview=preview)


def resign(obj):
    body = json.dumps(obj["state"], ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode()
    obj["sha256"] = sha256(body).hexdigest()
    return json.dumps(obj).encode()


def test_roundtrip_preserves_all_fields_and_preview_is_read_only(pair):
    src, dst, settings = pair
    with src() as session:
        sample(session)
    blob = dump(src, settings)
    report = {"counts": {"watchlist": 1, "progress": 1, "library": 0}, "reauthorization": []}
    assert apply(dst, settings, blob, preview=True) == report
    with dst() as session:
        assert not session.scalar(select(func.count()).select_from(SettingRecord))
    assert apply(dst, settings, blob) == report
    assert dump(dst, settings) == blob
    with dst() as session:
        checkpoint = session.get(WatchProgressRecord, ("household", "episode:3:0:4"))
        assert (checkpoint.observed_at, checkpoint.position, checkpoint.duration) == (STAMP, 21.4, 47)
        assert checkpoint.source == "plex"
        assert session.get(WatchlistRecord, ("household", "movie", 12)).saved_at == STAMP
    with pytest.raises(transfer.TransferError):
        apply(dst, settings, blob)


def test_legacy_import_preserves_an_empty_personal_profile(pair):
    src, dst, settings = pair
    profile_id = "a" * 32
    with src() as session:
        sample(session)
    with dst.begin() as session:
        session.add(HouseholdProfile(id=profile_id, name="Personal profile"))
    apply(dst, settings, dump(src, settings))
    with dst() as session:
        assert session.get(HouseholdProfile, profile_id) is not None
        assert session.get(WatchProgressRecord, (profile_id, "episode:3:0:4")) is None
        assert session.get(WatchProgressRecord, ("household", "episode:3:0:4")).status == "partial"


def test_discover_warming_preferences_round_trip_with_legacy_defaults(pair):
    src, dst, settings = pair
    defaults = json.loads(dump(src, settings))["state"]["settings"]
    assert "availability_warming_enabled" not in defaults
    assert "availability_warming_interval_minutes" not in defaults
    with src() as session:
        patch_public_settings(session, SettingsPatch(
            availability_warming_enabled=False, availability_warming_interval_minutes=90,
        ))
    apply(dst, settings, dump(src, settings))
    with dst() as session:
        public = load_public_settings(session)
        assert public.availability_warming_enabled is False
        assert public.availability_warming_interval_minutes == 90


def test_credentials_name_only_and_matching_destination_authorization(pair):
    src, dst, settings = pair
    for factory, value in ((src, "fake-source"), (dst, "fake-target")):
        with factory() as session:
            session.add(ProviderKey(provider="omdb", key=value))
            if factory == src:
                session.add(SettingRecord(name=GRANT, value="fake-secret"))
            session.commit()
    reads = []
    def observe(conn, cursor, sql, params, ctx, many):
        if sql.lstrip().upper().startswith("SELECT"):
            reads.append((sql, params))
    for factory in (src, dst):
        event.listen(factory.kw["bind"], "before_cursor_execute", observe)
    blob = dump(src, settings)
    assert b"fake-" not in blob
    assert b"supervisor" not in blob
    assert apply(dst, settings, blob, True)["reauthorization"] == ["mock_demo"]
    with pytest.raises(transfer.TransferError, match="required providers"):
        apply(dst, settings, blob)
    with dst() as session:
        session.add(SettingRecord(name=GRANT, value="fake-nonexportable-grant"))
        session.commit()
    assert apply(dst, settings, blob)["reauthorization"] == []
    assert all("provider_keys.key" not in sql for sql, params in reads)
    assert all(not ("app_settings.value" in sql and GRANT in params) for sql, params in reads)
    with dst() as session:
        assert session.get(ProviderKey, "omdb").key == "fake-target"
        assert session.get(SettingRecord, GRANT).value == "fake-nonexportable-grant"


def test_export_excludes_jellyfin_account(pair):
    src, dst, settings = pair
    with src() as session:
        sample(session)
        session.add(JellyfinAccount(
            id=1, device_id="d" * 32, server_url="http://192.168.1.10:8096", server_id="fixtureserver", user_name="fixture-family",
            token_ciphertext=b"synthetic-TOKEN-ciphertext",
        ))
        session.commit()
    blob = dump(src, settings)
    assert b"jellyfin_account" not in blob and b"TOKEN" not in blob and b"192.168.1.10" not in blob
    assert apply(dst, settings, blob)["counts"]["watchlist"] == 1
    with dst() as session:
        assert session.scalar(select(func.count()).select_from(JellyfinAccount)) == 0


@pytest.mark.parametrize("change", ["bad_type", "extra", "duplicate_title", "signed_url", "reference",
                                     "invalid_date", "unicode", "wrong_version", "duplicate_receiver"])
def test_invalid_archives_are_rejected_even_with_matching_checksum(pair, change):
    src, dst, settings = pair
    with src() as session:
        sample(session)
    obj = json.loads(dump(src, settings))
    state = obj["state"]
    if change == "bad_type":
        state["settings"]["completion_threshold"] = True
    elif change == "extra":
        state["settings"]["provider_key"] = "hidden"
    elif change == "duplicate_title":
        state["watchlist"] *= 2
    elif change == "signed_url":
        state["watchlist"][0]["summary"]["poster_url"] += "?access_token=hidden"
    elif change == "reference":
        state["progress"][0]["ref"]["series"]["kind"] = "movie"
    elif change == "invalid_date":
        state["progress"][0]["updated_at"] = "2026-02-30T00:00:00"
    elif change == "wrong_version":
        obj["version"] = True
    blob = resign(obj)
    if change == "unicode":
        blob = blob.replace(b"Synthetic film", b"\\ud800")
    if change == "duplicate_receiver":
        blob = blob.replace(b'"preferred_receiver": null', b'"preferred_receiver": null, "preferred_receiver": null')
    with pytest.raises(transfer.TransferError):
        apply(dst, settings, blob)
    with dst() as session:
        assert session.get(SettingRecord, transfer.IMPORT_MARKER) is None


def test_boundary_and_checksum(pair):
    src, dst, settings = pair
    blob = dump(src, settings)
    for invalid in (b"{", blob.replace(b'"auto"', b'"dark"'), b"NaN", b"["*1500, b"\xff"):
        with pytest.raises(transfer.TransferError) as error:
            apply(dst, settings, invalid)
        assert error.value.status_code == 422
    with pytest.raises(transfer.TransferError) as error:
        apply(dst, settings, b" "*(transfer.MAX_TRANSFER_BYTES + 1))
    assert error.value.status_code == 413


@pytest.mark.parametrize("existing", ["settings", "provider", "profile", "unknown", "watchlist"])
def test_nonfresh_conflicts(pair, existing):
    src, dst, settings = pair
    blob = dump(src, settings)
    with dst() as session:
        if existing == "watchlist":
            sample(session)
        else:
            record = {
                "settings": SettingRecord(name="public", value='{"theme":"light"}'),
                "provider": ProviderKey(provider="tmdb", key="test"),
                "profile": HouseholdProfile(id="other", name="Other"),
                "unknown": SettingRecord(name="new_private_option", value="hidden"),
            }[existing]
            session.add(record)
            session.commit()
    with pytest.raises(transfer.TransferError):
        apply(dst, settings, blob, preview=True)


def test_atomic_rollback_and_one_time_import_under_contention(pair, monkeypatch):
    src, dst, settings = pair
    with src() as session:
        sample(session)
    blob = dump(src, settings)
    def fail_after_write(session, *args):
        session.flush()
        raise transfer.MediaTransferError("Test fixture failure")
    with monkeypatch.context() as patch:
        patch.setattr(transfer, "import_media", fail_after_write)
        with pytest.raises(transfer.TransferError):
            apply(dst, settings, blob)
    with dst() as session:
        assert not session.scalar(select(func.count()).select_from(WatchlistRecord))
        assert session.get(SettingRecord, "public") is None
    def attempt(_):
        try:
            apply(dst, settings, blob)
            return True
        except transfer.TransferError:
            return False
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(attempt, [0, 1])) == [False, True]


@pytest.mark.parametrize("unsupported", ["extension", "future_revision", "setting", "snapshot", "grant"])
def test_export_refuses_to_silently_drop_unsupported_state(pair, unsupported):
    src, _, settings = pair
    with src() as session:
        if unsupported == "extension":
            session.execute(text("CREATE TABLE extension_preferences (id INTEGER)"))
        elif unsupported == "future_revision":
            session.execute(text("UPDATE alembic_version SET version_num='future'"))
        elif unsupported == "setting":
            session.add(SettingRecord(name="extra_preference", value="fixture-private"))
        elif unsupported == "snapshot":
            sample(session)
            record = session.get(WatchlistRecord, ("household", "movie", 12))
            data = json.loads(record.payload)
            data["ref"]["kind"] = "tv"
            record.payload = json.dumps(data)
        else:
            session.add(ProviderKey(provider="unsupported", key="fixture-private"))
        session.commit()
    with pytest.raises(transfer.TransferError) as result:
        dump(src, settings)
    assert result.value.status_code == 409
    assert "fixture-private" not in str(result.value)
