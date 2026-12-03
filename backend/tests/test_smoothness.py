"""PR-B akıcılık: kuyruk günlüğü sayıları, matris ısıtma, Last.fm hatası, profil sürüm yarışı."""
import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_queue import client, db, lib_track, mk_artist, register  # noqa: F401

from app.catalog import tags as tags_mod
from app.catalog.tags import fetch_artist_tags
from app.config import GraphSettings, ProfileSettings
from app.graph import scheduler
from app.graph.scheduler import warm_matrix
from app.jobs.worker import Worker
from app.models import Artist, ArtistTagFetch, TasteProfile, User
from app.profile.service import rebuild_profile
from app.sources.http import SourceError

NOW = datetime(2026, 12, 3, tzinfo=UTC)


def test_queue_logs_only_counts(client, db, caplog):  # noqa: F811
    h = register(client, "counts@example.com")
    a = mk_artist(db, "Zzz Counts")
    lib_track(db, "counts@example.com", "ZZCNT0000001", a, "Gizli Başlık")
    lib_track(db, "counts@example.com", "ZZCNT0000002", a, "Eski", expired=True)
    with caplog.at_level(logging.INFO, logger="tini.request"):
        r = client.get("/votes/queue?recent=999999991&recent=999999992", headers=h)
    assert r.status_code == 200
    entry = json.loads(caplog.records[-1].getMessage())
    assert entry["extra"] == {
        "items": len(r.json()["items"]), "remaining": 1, "stale": 1, "recent": 2,
    }
    assert "Gizli" not in caplog.records[-1].getMessage()
    with caplog.at_level(logging.INFO, logger="tini.request"):
        client.get("/health")
    assert "extra" not in json.loads(caplog.records[-1].getMessage())


class _Cfg:
    auto_expand = False

    def __init__(self, warm):
        self.warm_on_start = warm


class _Factory:
    def __call__(self):
        return self

    def __enter__(self):
        return "oturum"

    def __exit__(self, *a):
        return False


def _run_lifespan(monkeypatch, warm, get_matrix):
    w = Worker(5)
    cfg = _Cfg(warm)
    monkeypatch.setattr(scheduler, "warm_matrix", warm_matrix)
    monkeypatch.setattr(scheduler, "get_graph_settings", lambda: cfg)
    monkeypatch.setattr(scheduler, "get_worker", lambda: w)
    monkeypatch.setattr(scheduler, "get_session_factory", lambda: _Factory())
    monkeypatch.setattr(scheduler, "get_matrix", get_matrix)

    async def go():
        async with scheduler.lifespan(None):
            pass

    asyncio.run(go())
    assert w.wait_idle()
    return cfg


@pytest.mark.parametrize("warm", [True, False])
def test_lifespan_warms_matrix_in_worker(monkeypatch, warm):
    import threading

    seen = []
    cfg = _run_lifespan(
        monkeypatch, warm, lambda s, c: seen.append((s, c, threading.current_thread().name))
    )
    assert [(s, c) for s, c, _ in seen] == ([("oturum", cfg)] if warm else [])
    assert all(name == "tini-worker" for *_, name in seen)
    assert GraphSettings().warm_on_start is True


def test_warm_failure_is_only_logged(monkeypatch, caplog):
    def boom(s, c):
        raise RuntimeError("boom")

    with caplog.at_level(logging.ERROR, logger="tini.graph.auto"):
        _run_lifespan(monkeypatch, True, boom)
    assert any(r.name == "tini.graph.auto" and r.exc_info for r in caplog.records)


class _NoMb:
    def artist_tags(self, mbid):
        return [("hip hop", 4)] if str(mbid).startswith("f1") else []


class _Lfm:
    def __init__(self, fail):
        self.fail = fail
        self.calls = 0

    def get_top_tags(self, name=None, mbid=None):
        self.calls += 1
        if self.fail(name, mbid):
            raise SourceError("https://lfm/?api_key=GIZLI 403")
        return [("metal", 80)]


def _artists(db, n, prefix="e0"):  # noqa: F811
    out = [
        Artist(mbid=uuid.UUID(prefix + uuid.uuid4().hex[2:]), name=f"Zzz Lfm {i}")
        for i in range(n)
    ]
    db.add_all(out)
    db.flush()
    return out


def test_lastfm_error_does_not_record_attempt(db, caplog):  # noqa: F811
    bad, good = _artists(db, 2)
    lfm = _Lfm(lambda name, mbid: mbid == bad.mbid)
    with caplog.at_level(logging.WARNING):
        stats = fetch_artist_tags(db, _NoMb(), lfm, GraphSettings(), 1000000)
    assert stats["lastfm_errors"] == 1
    assert db.get(ArtistTagFetch, bad.id) is None
    assert db.get(ArtistTagFetch, good.id).found is True
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert "GIZLI" not in caplog.text and "https://" not in caplog.text


def test_three_consecutive_lastfm_errors_drop_lastfm_for_the_round(db):  # noqa: F811
    arts = _artists(db, 5)
    (mb_hit,) = _artists(db, 1, prefix="f1")
    lfm = _Lfm(lambda name, mbid: True)
    stats = fetch_artist_tags(db, _NoMb(), lfm, GraphSettings(), 1000000)
    assert lfm.calls == 3 and stats["lastfm_errors"] == 3
    assert all(db.get(ArtistTagFetch, a.id) is None for a in arts)
    assert db.get(ArtistTagFetch, mb_hit.id).found is True


def test_deferred_lastfm_artists_do_not_block_the_window(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tags_mod, "_lfm_deferred", set())
    (bad,) = _artists(db, 1)
    lfm = _Lfm(lambda name, mbid: mbid == bad.mbid)
    fetch_artist_tags(db, _NoMb(), lfm, GraphSettings(), 1000000)
    assert tags_mod._lfm_deferred == {bad.id}
    (fresh,) = _artists(db, 1)
    stats = fetch_artist_tags(db, _NoMb(), lfm, GraphSettings(), 1)
    assert stats["tried"] == 1 and db.get(ArtistTagFetch, fresh.id).found is True


class _Racing(Session):
    """Sürüm okunduktan hemen sonra ikinci oturumla aynı sürümü ekler (belirlenimci yarış)."""

    races = 0

    def scalar(self, statement, *args, **kwargs):
        value = super().scalar(statement, *args, **kwargs)
        if self.races and "max(taste_profile.version)" in str(statement):
            self.races -= 1
            with Session(self.engine) as other:
                other.add(TasteProfile(
                    user_id=self.uid, version=(value or 0) + 1, algo_version="rakip", body={},
                ))
                other.commit()
        return value


@pytest.fixture
def racing(test_engine):
    try:
        with Session(test_engine) as s:
            user = User(email=f"{uuid.uuid4()}@race.io", password_hash="x")
            s.add(user)
            s.commit()
            uid = user.id
    except Exception:
        pytest.skip("PostgreSQL erişilemiyor")
    session = _Racing(test_engine, expire_on_commit=False)
    session.engine, session.uid = test_engine, uid
    marker = f"Zzz Race {uid}"
    yield session, marker
    session.close()
    with Session(test_engine) as s:
        s.execute(delete(User).where(User.id == uid))
        s.execute(delete(Artist).where(Artist.name == marker))
        s.commit()


def _rebuild(session, uid):
    gcfg = GraphSettings(edge_source="test_race")
    return rebuild_profile(session, uid, NOW, ProfileSettings(), gcfg)


def test_rebuild_retries_version_race_without_losing_caller_work(racing, test_engine):
    session, marker = racing
    session.races = 2
    session.add(Artist(name=marker))
    row = _rebuild(session, session.uid)
    assert row.version == 3
    with Session(test_engine) as s:
        assert s.scalar(select(func.count()).select_from(Artist).where(Artist.name == marker)) == 1


def test_rebuild_gives_up_after_three_attempts(racing):
    session, _ = racing
    session.races = 10
    with pytest.raises(IntegrityError):
        _rebuild(session, session.uid)
    assert session.races == 7


def test_rebuild_does_not_retry_other_integrity_errors(racing):
    session, _ = racing
    reads = []
    original = session.scalar

    def counting(statement, *a, **k):
        if "max(taste_profile.version)" in str(statement):
            reads.append(1)
        return original(statement, *a, **k)

    session.scalar = counting
    with pytest.raises(IntegrityError):
        _rebuild(session, uuid.uuid4())  # olmayan kullanıcı: yabancı anahtar ihlali
    assert len(reads) == 1
