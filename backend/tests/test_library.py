from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import connections
from app import library as lib_mod
from app.adapters.base import Library, LibraryTrack
from app.config import Settings
from app.connect import get_http
from app.deps import get_db
from app.library import store_library
from app.main import app
from app.models import ServiceConnection, Track, UserTrackLink, UserTrackMeta
from app.security import encrypt_value

KEY = Fernet.generate_key().decode()
TTL = timedelta(hours=24)


@pytest.fixture
def db(test_engine):
    engine = test_engine
    try:
        conn = engine.connect()
    except Exception:
        pytest.skip("PostgreSQL erişilemiyor")
    trans = conn.begin()
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    yield s
    s.close()
    trans.rollback()
    conn.close()


def _user(db):
    from app.models import User

    u = User(email="lib@example.com", password_hash="x")
    db.add(u)
    db.flush()
    return u


def _lib():
    return Library(
        tracks=[
            LibraryTrack("a1", "ZZTEST000001", "Bir", ("X",), 1000),
            LibraryTrack("a2", "ZZTEST000002", "Iki", ("Y", "Z"), None),
            LibraryTrack("a3", "ZZTEST000001", "Bir (yeniden)", ("X",), 1000),  # aynı ISRC
        ],
        skipped=2,
    )


def test_store_library_writes_catalog_links_and_meta(db):
    u = _user(db)
    n = store_library(db, u.id, "spotify", _lib(), TTL)
    assert n == 2
    isrcs = db.scalars(select(Track.isrc).where(Track.isrc.like("ZZTEST%"))).all()
    assert sorted(isrcs) == ["ZZTEST000001", "ZZTEST000002"]
    assert db.scalar(select(func.count()).select_from(UserTrackLink)) >= 3
    meta = db.scalars(select(UserTrackMeta).where(UserTrackMeta.user_id == u.id)).all()
    assert len(meta) == 2
    assert all(m.expires_at - m.fetched_at == TTL for m in meta)
    # Paylaşılan katalogda başlık/sanatçı alanı yok
    assert not hasattr(Track, "title") and not hasattr(Track, "artist_names")


def test_store_library_is_idempotent_and_refreshes_meta(db):
    u = _user(db)
    store_library(db, u.id, "spotify", _lib(), TTL)
    changed = Library(tracks=[LibraryTrack("a1", "ZZTEST000001", "Yeni ad", ("X",), 5)])
    store_library(db, u.id, "spotify", changed, TTL)
    assert db.scalar(
        select(func.count()).select_from(Track).where(Track.isrc == "ZZTEST000001")
    ) == 1
    titles = db.scalars(
        select(UserTrackMeta.title).where(UserTrackMeta.user_id == u.id)
    ).all()
    assert "Yeni ad" in titles
    links = db.scalars(select(UserTrackLink).where(UserTrackLink.user_id == u.id)).all()
    assert len(links) == 3


def test_store_library_saves_and_refreshes_image_url(db):
    u = _user(db)
    first = Library(tracks=[LibraryTrack("a1", "ZZTEST000001", "Bir", ("X",), 1, "https://i/1")])
    store_library(db, u.id, "spotify", first, TTL)
    url = lambda: db.scalar(  # noqa: E731
        select(UserTrackMeta.image_url).where(UserTrackMeta.user_id == u.id)
    )
    assert url() == "https://i/1"
    again = Library(tracks=[LibraryTrack("a1", "ZZTEST000001", "Bir", ("X",), 1, None)])
    store_library(db, u.id, "spotify", again, TTL)
    db.expire_all()
    assert url() is None


def test_spotify_cover_url_picks_nearest_300_and_tolerates_missing():
    from app.adapters.spotify.client import _cover_url

    imgs = [
        {"url": "big", "width": 640}, {"url": "mid", "width": 300}, {"url": "small", "width": 64},
    ]
    assert _cover_url(imgs) == "mid"
    assert _cover_url([{"url": "x"}, {"url": "y", "width": 64}]) == "y"
    assert _cover_url([]) is None and _cover_url(None) is None
    assert _cover_url([{"width": 300}]) is None


def test_spotify_read_library_includes_album_cover():
    from app.adapters.spotify.client import SpotifyAdapter

    def handler(request: httpx.Request) -> httpx.Response:
        track = {
            "id": "sp1", "name": "Sarki", "duration_ms": 1,
            "external_ids": {"isrc": "ZZTEST000009"}, "artists": [{"name": "S"}],
            "album": {"images": [{"url": "https://i/300", "width": 300}]},
        }
        if request.url.path == "/v1/me/tracks":
            return httpx.Response(200, json={"items": [{"track": track}], "next": None})
        return httpx.Response(200, json={"items": []})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    lib = SpotifyAdapter(http, "tok").read_library()
    assert lib.tracks[0].image_url == "https://i/300"


def test_store_empty_library_noop(db):
    u = _user(db)
    assert store_library(db, u.id, "spotify", Library(), TTL) == 0


def _spotify(request: httpx.Request) -> httpx.Response:
    track = {
        "id": "sp1", "name": "Sarki", "duration_ms": 1,
        "external_ids": {"isrc": "ZZTEST000009"}, "artists": [{"name": "S"}],
    }
    if request.url.path == "/v1/me/tracks":
        return httpx.Response(200, json={"items": [{"track": track}], "next": None})
    return httpx.Response(200, json={"items": []})


@pytest.fixture
def client(db, monkeypatch):
    cfg = Settings(_env_file=None, credential_key=KEY)
    monkeypatch.setattr(connections, "get_settings", lambda: cfg)
    monkeypatch.setattr(lib_mod, "get_settings", lambda: cfg)
    monkeypatch.setattr("app.auth.get_settings", lambda: cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_http] = lambda: httpx.Client(
        transport=httpx.MockTransport(_spotify)
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def _login(c):
    r = c.post("/auth/register", json={"email": "ep@example.com", "password": "uzun-parola-1"})
    return {"Authorization": f"Bearer {r.json()['token']}"}, r


def test_import_requires_connection_then_imports(client, db):
    h, _ = _login(client)
    assert client.post("/library/import").status_code == 401
    assert client.post("/library/import", headers=h).status_code == 409
    assert client.post("/library/import?service=yok", headers=h).status_code == 400

    from app.models import User

    uid = db.scalars(select(User.id).where(User.email == "ep@example.com")).one()
    db.add(
        ServiceConnection(
            user_id=uid, service="spotify", external_user_id="u",
            access_token_enc=encrypt_value(KEY, "AT"),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    db.flush()
    r = client.post("/library/import", headers=h)
    assert r.status_code == 200 and r.json() == {"imported": 1, "skipped": 0}
    assert db.scalar(select(func.count()).select_from(UserTrackMeta)
                     .where(UserTrackMeta.user_id == uid)) == 1


def test_import_with_undecryptable_token_is_409_not_500(client, db):
    from app.models import User

    h, _ = _login(client)
    uid = db.scalars(select(User.id).where(User.email == "ep@example.com")).one()
    db.add(
        ServiceConnection(
            user_id=uid, service="spotify", external_user_id="u",
            access_token_enc=encrypt_value(Fernet.generate_key().decode(), "AT"),  # başka anahtar
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    db.flush()
    r = client.post("/library/import", headers=h)
    assert r.status_code == 409 and "yeniden bağla" in r.json()["detail"]


def test_import_spotify_503_maps_to_503_with_retry_after(client, db):
    from app.models import User

    h, _ = _login(client)
    uid = db.scalars(select(User.id).where(User.email == "ep@example.com")).one()
    db.add(
        ServiceConnection(
            user_id=uid, service="spotify", external_user_id="u",
            access_token_enc=encrypt_value(KEY, "AT"),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    db.flush()
    app.dependency_overrides[get_http] = lambda: httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(503, headers={"Retry-After": "17"})
        )
    )
    r = client.post("/library/import", headers=h)
    assert r.status_code == 503
    assert r.headers["Retry-After"] == "17"
    assert "tekrar dene" in r.json()["detail"]


class _KeepOpen:
    """Test oturumunu `with` çıkışında kapatmadan verir (savepoint geri alınmasın)."""

    def __init__(self, s):
        self.s = s

    def __enter__(self):
        return self.s

    def __exit__(self, *a):
        return False


@pytest.fixture(autouse=False)
def clean_jobs():
    lib_mod._jobs.clear()
    yield
    lib_mod._jobs.clear()


def _spotify_http():
    return httpx.Client(transport=httpx.MockTransport(_spotify))


def test_run_import_job_stores_and_marks_done(db, clean_jobs):
    u = _user(db)
    gen = lib_mod._start_job(u.id)
    assert gen is not None
    lib_mod.run_import_job(
        u.id, "spotify", "AT", TTL, session_factory=lambda: _KeepOpen(db),
        http=_spotify_http(), gen=gen,
    )
    assert lib_mod._job_view(lib_mod._jobs[u.id]) == {"status": "done", "imported": 1, "skipped": 0}
    assert db.scalar(
        select(func.count()).select_from(UserTrackMeta).where(UserTrackMeta.user_id == u.id)
    ) == 1


def test_run_import_job_upstream_error_marks_error(db, clean_jobs):
    u = _user(db)
    gen = lib_mod._start_job(u.id)
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    lib_mod.run_import_job(
        u.id, "spotify", "AT", TTL, session_factory=lambda: _KeepOpen(db), http=bad, gen=gen
    )
    view = lib_mod._job_view(lib_mod._jobs[u.id])
    assert view["status"] == "error" and "Kütüphane içe aktarılamadı" in view["detail"]
    assert view["code"] == 503 and view["retry_after"] >= 1


def test_run_import_job_auth_denied_reports_409(db, clean_jobs):
    u = _user(db)
    gen = lib_mod._start_job(u.id)
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    lib_mod.run_import_job(
        u.id, "spotify", "AT", TTL, session_factory=lambda: _KeepOpen(db), http=bad, gen=gen
    )
    assert lib_mod._jobs[u.id]["code"] == 409


def test_enrich_failure_does_not_override_done(db, clean_jobs, monkeypatch):
    u = _user(db)
    gen = lib_mod._start_job(u.id)

    class _S:
        musicbrainz_contact = "x@y.z"

    monkeypatch.setattr(lib_mod, "get_settings", lambda: _S())
    monkeypatch.setattr(lib_mod, "run_background", lambda: 1 / 0)
    lib_mod.run_import_job(
        u.id, "spotify", "AT", TTL, session_factory=lambda: _KeepOpen(db),
        http=_spotify_http(), gen=gen,
    )
    assert lib_mod._jobs[u.id]["status"] == "done"


def test_start_job_blocks_duplicates_until_stale(clean_jobs):
    import uuid as _uuid

    uid = _uuid.uuid4()
    g1 = lib_mod._start_job(uid)
    assert g1 is not None
    assert lib_mod._start_job(uid) is None
    lib_mod._jobs[uid]["started"] -= lib_mod._JOB_STALE_SECONDS + 1  # çökmüş iş
    g2 = lib_mod._start_job(uid)
    assert g2 is not None and g2 != g1
    lib_mod._finish_job(uid, g1, status="done", imported=9, skipped=0)  # eski iş geç bitti
    assert lib_mod._jobs[uid]["status"] == "running"  # yeni işin durumunu ezmez
    lib_mod._finish_job(uid, g2, status="done", imported=1, skipped=0)
    assert lib_mod._start_job(uid) is not None  # bitmiş iş yenisini engellemez


def test_import_background_returns_202_and_status(client, db, clean_jobs, monkeypatch):
    from app.models import User

    calls = []
    monkeypatch.setattr(lib_mod, "run_import_job", lambda *a, **k: calls.append(a))
    h, _ = _login(client)
    assert client.get("/library/import/status").status_code == 401
    assert client.get("/library/import/status", headers=h).json() == {"status": "idle"}
    uid = db.scalars(select(User.id).where(User.email == "ep@example.com")).one()
    db.add(
        ServiceConnection(
            user_id=uid, service="spotify", external_user_id="u",
            access_token_enc=encrypt_value(KEY, "AT"),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    db.flush()
    r = client.post("/library/import?background=true", headers=h)
    assert r.status_code == 202 and r.json() == {"status": "running"}
    assert client.get("/library/import/status", headers=h).json() == {"status": "running"}
    # çift başlatma ikinci iş üretmez
    assert client.post("/library/import?background=true", headers=h).status_code == 202
    assert len(calls) == 1
