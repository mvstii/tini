# ruff: noqa: F811
import itertools
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from test_lists_api import client, db, mk_artist, register, setup_user  # noqa: F401

import app.preview as preview_mod
from app.main import app
from app.models import Track, User, UserTrackMeta
from app.preview import (
    get_itunes_fetcher,
    get_itunes_limiter,
    get_preview_by_id,
    get_preview_fetcher,
)
from app.ratelimit import SlidingWindowLimiter
from app.sources.deezer import pick_preview
from app.sources.http import SourceError


@pytest.fixture(autouse=True)
def _fresh_preview_state():
    preview_mod.reset_state()
    yield
    preview_mod.reset_state()


def test_pick_preview_single_track_and_artist_search():
    one = {"preview": "http://p/1.mp3", "title": "Song"}
    assert pick_preview(one) == ("http://p/1.mp3", "Song")
    assert pick_preview({"id": 1, "preview": ""}) is None
    assert pick_preview(None) is None
    search = {"data": [
        {"preview": "http://p/a.mp3", "title": "A", "artist": {"name": "Cover Band"}},
        {"preview": "http://p/b.mp3", "title": "B", "artist": {"name": "Radiohead"}},
    ]}
    assert pick_preview(search, "radiohead") == ("http://p/b.mp3", "B")
    assert pick_preview(search, "Nobody") is None


_n = itertools.count()


def _no_itunes(artist, title):
    return None


def _call(client, fetch, itunes=_no_itunes, itunes_limiter=None, by_id=None, **params):
    app.dependency_overrides[get_preview_fetcher] = lambda: fetch
    app.dependency_overrides[get_itunes_fetcher] = lambda: itunes
    app.dependency_overrides[get_itunes_limiter] = lambda: itunes_limiter or SlidingWindowLimiter(
        100, 60
    )
    if by_id is not None:
        app.dependency_overrides[get_preview_by_id] = lambda: by_id
    try:
        h = register(client, f"p{next(_n)}@x.com")
        return client.get("/preview", params=params, headers=h)
    finally:
        for dep in (get_preview_fetcher, get_itunes_fetcher, get_itunes_limiter, get_preview_by_id):
            app.dependency_overrides.pop(dep, None)


def _track_with_meta(client, db, isrc="USABC1", artist="Sade", title="Smooth", with_artist_id=True):
    """Kullanıcıyı kaydeder; parça + UserTrackMeta oluşturur. (headers, track, artist) döner."""
    email = f"m{next(_n)}@x.com"
    h = register(client, email)
    u = db.scalar(select(User).where(User.email == email))
    a = mk_artist(db, artist)
    t = Track(isrc=isrc, artist_id=a.id if with_artist_id else None)
    db.add(t)
    db.flush()
    db.add(UserTrackMeta(
        user_id=u.id, track_id=t.id, title=title, artist_names=[artist],
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    ))
    db.flush()
    return h, t, a


def _get(client, h, itunes, fetch, limiter=None, **params):
    app.dependency_overrides[get_preview_fetcher] = lambda: fetch
    app.dependency_overrides[get_itunes_fetcher] = lambda: itunes
    app.dependency_overrides[get_itunes_limiter] = lambda: limiter or SlidingWindowLimiter(100, 60)
    try:
        return client.get("/preview", params=params, headers=h)
    finally:
        for dep in (get_preview_fetcher, get_itunes_fetcher, get_itunes_limiter):
            app.dependency_overrides.pop(dep, None)


def test_preview_uses_isrc_and_artist_name(client, db):
    a = mk_artist(db, "Sade")
    t = Track(isrc="USABC1", artist_id=a.id)
    db.add(t)
    db.flush()
    seen = []

    def fetch(isrc, name):
        seen.append((isrc, name))
        return "http://p/x.mp3", "Smooth"

    r = _call(client, fetch, artist_id=a.id, track_id=t.id)
    assert r.status_code == 200
    assert r.json() == {"url": "http://p/x.mp3", "title": "Smooth"}
    assert seen == [("USABC1", "Sade")]


def test_preview_empty_when_unknown_or_source_fails(client, db):
    a = mk_artist(db, "Ghost")

    def boom(isrc, name):
        raise SourceError("x")

    assert _call(client, boom, artist_id=a.id).json() == {"url": None, "title": None}
    assert _call(client, lambda i, n: None).json() == {"url": None, "title": None}


def test_preview_requires_auth(client):
    assert client.get("/preview", params={"artist_id": 1}).status_code == 401


def test_itunes_primary_deezer_not_called(client, db):
    h, t, _ = _track_with_meta(client, db)
    seen = []

    def itunes(artist, title):
        seen.append((artist, title))
        return "http://apple/x.m4a", "Smooth"

    def deezer(isrc, name):
        raise AssertionError("Deezer çağrılmamalı")

    r = _get(client, h, itunes, deezer, track_id=t.id)
    assert r.json() == {"url": "http://apple/x.m4a", "title": "Smooth"}
    assert seen == [("Sade", "Smooth")]  # sanatçı Track.artist_id'den


def test_itunes_artist_from_meta_when_track_has_no_artist_id(client, db):
    """Spotify parçalarında Track.artist_id boştur; sanatçı UserTrackMeta.artist_names'ten gelir."""
    h, t, _ = _track_with_meta(client, db, with_artist_id=False)
    seen = []

    def itunes(artist, title):
        seen.append((artist, title))
        return "http://apple/x.m4a", "Smooth"

    def deezer(isrc, name):
        raise AssertionError("Deezer çağrılmamalı")

    r = _get(client, h, itunes, deezer, track_id=t.id)
    assert r.json() == {"url": "http://apple/x.m4a", "title": "Smooth"}
    assert seen == [("Sade", "Smooth")]


def test_itunes_not_called_with_expired_meta(client, db):
    h, t, _ = _track_with_meta(client, db, with_artist_id=False)
    db.execute(
        update(UserTrackMeta)
        .where(UserTrackMeta.track_id == t.id)
        .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
    )
    db.flush()

    def itunes(artist, title):
        raise AssertionError("süresi dolmuş meta iTunes'a gönderilmemeli")

    r = _get(client, h, itunes, lambda isrc, name: None, track_id=t.id)
    assert r.json() == {"url": None, "title": None}


def test_itunes_not_called_with_other_users_meta(client, db):
    _, t, _ = _track_with_meta(client, db, with_artist_id=False)
    h2 = register(client, f"o{next(_n)}@x.com")

    def itunes(artist, title):
        raise AssertionError("başka kullanıcının meta'sı iTunes'a gönderilmemeli")

    r = _get(client, h2, itunes, lambda isrc, name: None, track_id=t.id)
    assert r.json() == {"url": None, "title": None}


def test_deezer_error_falls_back_from_itunes_error_and_both_fail_gives_empty_200(client, db):
    h, t, _ = _track_with_meta(client, db)

    def itunes_boom(artist, title):
        raise SourceError("HTTP 500")

    r = _get(client, h, itunes_boom, lambda i, n: ("http://d/x.mp3", "Smooth"), track_id=t.id)
    assert r.json() == {"url": "http://d/x.mp3", "title": "Smooth"}

    def deezer_boom(isrc, name):
        raise SourceError("HTTP 500")

    r = _get(client, h, itunes_boom, deezer_boom, track_id=t.id)
    assert r.status_code == 200
    assert r.json() == {"url": None, "title": None}


def test_deezer_403_then_itunes_and_deezer_blocked(client, db):
    h, t, _ = _track_with_meta(client, db)
    deezer_calls = []

    def deezer(isrc, name):
        deezer_calls.append(1)
        raise SourceError("HTTP 403")

    r = _get(client, h, _no_itunes, deezer, track_id=t.id)
    assert r.json() == {"url": None, "title": None}
    assert len(deezer_calls) == 1
    r = _get(client, h, _no_itunes, deezer, track_id=t.id)  # blok süresince Deezer çağrılmaz
    assert len(deezer_calls) == 1
    assert r.json() == {"url": None, "title": None}


def test_deezer_block_expires(client, db, monkeypatch):
    h, t, _ = _track_with_meta(client, db)
    now = [1000.0]
    monkeypatch.setattr(preview_mod, "_clock", lambda: now[0])
    calls = []

    def deezer(isrc, name):
        calls.append(1)
        raise SourceError("HTTP 403")

    _get(client, h, _no_itunes, deezer, track_id=t.id)
    now[0] += 11 * 60
    _get(client, h, _no_itunes, deezer, track_id=t.id)
    assert len(calls) == 2


def test_cache_hit_single_external_call(client, db):
    h, t, _ = _track_with_meta(client, db)
    calls = []

    def itunes(artist, title):
        calls.append(1)
        return "http://apple/x.m4a", "Smooth"

    for _i in range(2):
        r = _get(client, h, itunes, lambda i, n: None, track_id=t.id)
        assert r.json()["url"] == "http://apple/x.m4a"
    assert len(calls) == 1


def test_genuine_miss_cached_but_source_error_is_not(client, db):
    h, t, _ = _track_with_meta(client, db)
    itunes_calls = []

    def itunes_none(artist, title):
        itunes_calls.append(1)
        return None

    for _i in range(2):
        _get(client, h, itunes_none, lambda i, n: None, track_id=t.id)
    assert len(itunes_calls) == 1  # temiz "yok" önbelleğe girer

    preview_mod.reset_state()
    errs = []

    def itunes_boom(artist, title):
        errs.append(1)
        raise SourceError("HTTP 500")

    for _i in range(2):
        _get(client, h, itunes_boom, lambda i, n: None, track_id=t.id)
    assert len(errs) == 2  # hata önbelleğe yazılmaz


def test_deezer_result_not_cached(client, db):
    h, t, _ = _track_with_meta(client, db)
    calls = []

    def deezer(isrc, name):
        calls.append(1)
        return "http://d/x.mp3", "Smooth"

    for _i in range(2):
        _get(client, h, _no_itunes, deezer, track_id=t.id)
    assert len(calls) == 2


def test_global_itunes_limit_skips_itunes_without_429(client, db):
    h, t, _ = _track_with_meta(client, db)
    full = SlidingWindowLimiter(1, 60)
    full.hit("itunes")

    def itunes(artist, title):
        raise AssertionError("iTunes atlanmalı")

    r = _get(client, h, itunes, lambda i, n: ("http://d/x.mp3", "S"), limiter=full, track_id=t.id)
    assert r.status_code == 200
    assert r.json()["url"] == "http://d/x.mp3"


def test_no_title_skips_itunes(client, db):
    a = mk_artist(db, "Sade")
    t = Track(isrc="USABC9", artist_id=a.id)
    db.add(t)
    db.flush()

    def itunes(artist, title):
        raise AssertionError("başlık yok: iTunes atlanmalı")

    r = _call(client, lambda i, n: ("http://d/x.mp3", "S"), itunes=itunes, track_id=t.id)
    assert r.json()["url"] == "http://d/x.mp3"


def test_flag_off_makes_no_external_call(client, db, monkeypatch):
    h, t, _ = _track_with_meta(client, db)
    from app.config import ArtworkSettings, get_artwork_settings

    app.dependency_overrides[get_artwork_settings] = lambda: ArtworkSettings(
        _env_file=None, preview_enabled=False
    )

    def boom(*a):
        raise AssertionError("dış çağrı yok")

    try:
        r = _get(client, h, boom, boom, track_id=t.id)
    finally:
        app.dependency_overrides.pop(get_artwork_settings, None)
    assert r.json() == {"url": None, "title": None}


def test_deezer_id_path_unchanged(client, db):
    def boom(*a):
        raise AssertionError("zincir çalışmamalı")

    r = _call(client, boom, itunes=boom, by_id=lambda i: (f"http://d/{i}.mp3", "New"),
              deezer_id=77)
    assert r.json() == {"url": "http://d/77.mp3", "title": "New"}
