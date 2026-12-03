"""fix/refill-deadlock: öneri tamponu boş kalmamalı (engelli/bulunamayan adaylar kilitlemesin)."""
# ruff: noqa: F811  (sabitler başka test modüllerinden gelir; repo kalıbı)
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_lists_api import client, db, edge, library_track, mk_artist, register  # noqa: F401
from test_queue import suggested
from test_sampled_queue import IsrcAdapter, mk_seeds

from app.config import GraphSettings, ProfileSettings, RecommendSettings, get_settings
from app.models import (
    GeneratedList,
    GraphSnapshot,
    ListItem,
    Track,
    UnheardEvent,
    User,
    UserTrackMeta,
)
from app.profile import suggest
from app.profile.probe import resolve_seed_cards
from app.profile.service import unheard_statuses
from app.profile.suggest import ready_count, ready_suggestions, refill_buffer

TTL = timedelta(seconds=get_settings().spotify_cache_ttl_seconds)
RCFG, GCFG = RecommendSettings(_env_file=None), GraphSettings(_env_file=None)
SMALL = RecommendSettings(_env_file=None, list_size=2, max_cluster_share=1.0)


def pcfg(**kw) -> ProfileSettings:
    base = {"fast_queue_enabled": True, "queue_sampler_enabled": False, "buffer_target": 2}
    return ProfileSettings(_env_file=None, **(base | kw))


def new_user(db, email) -> User:
    u = User(email=email, password_hash="x")
    db.add(u)
    db.flush()
    return u


def isrc_of(db, track_id) -> str:
    return db.get(Track, track_id).isrc


def expire(db, user_id, track_id):
    for state in ("pooled", "presented", "presented"):
        db.add(UnheardEvent(user_id=user_id, track_id=track_id, state=state))
    db.flush()


def add_meta(db, user_id, track_id, now, ttl=TTL):
    db.add(UserTrackMeta(user_id=user_id, track_id=track_id, title=f"T{track_id}",
                         artist_names=["A"], expires_at=now + ttl))
    db.flush()


def main_lists(db, user_id) -> list[GeneratedList]:
    return list(db.scalars(
        select(GeneratedList).where(GeneratedList.user_id == user_id).order_by(GeneratedList.id)
    ))


def list_tracks(db, lst) -> list[int]:
    return list(db.scalars(
        select(ListItem.track_id).where(ListItem.list_id == lst.id, ListItem.track_id.is_not(None))
        .order_by(ListItem.position)
    ))


def graph_user(client, db, email, tag):
    """Profil + 4 aday sanatçı (her birinin parçası var) + 2 öğelik ilk liste."""
    h = register(client, email)
    seed = mk_artist(db, f"{tag}Seed")
    cands = [mk_artist(db, f"{tag}C{k}") for k in range(4)]
    db.add_all([edge(seed, c, w) for c, w in zip(cands, (0.9, 0.8, 0.5, 0.4), strict=True)])
    db.add(GraphSnapshot(edge_count=4, params={}))
    for k, c in enumerate(cands):
        db.add(Track(isrc=f"ZZ{tag}{k:08d}", artist_id=c.id))
    db.flush()
    t = library_track(db, email, f"ZZ{tag}99999999", seed)
    client.post("/votes", json={"track": t.id, "vote": 6}, headers=h)
    client.post("/profile/rebuild", headers=h)
    u = db.scalar(select(User).where(User.email == email))
    first = suggest.generate_list(db, u.id, datetime.now(UTC), SMALL, pcfg(), GCFG)
    assert len(list_tracks(db, first)) == 2
    return u, first


def turn(db, u, adapter, now, cfg=None):
    return refill_buffer(db, u, lambda: adapter, now, cfg or pcfg(), SMALL, GCFG)


def servable(db, u, now) -> set[int]:
    """Kuyruğun dışlamasıyla (süresi dolmuş Unheard dahil) hazır öneriler."""
    expired = {s.track_id for s in unheard_statuses(db, u.id, pcfg())
               if s.state == "expired"}
    return {i["track"] for i in ready_suggestions(db, u, now, 10, expired)[0]}


# a) mahalle: ilk partinin hepsi bulunamazsa sonrakiler denenmeli
def test_refill_moves_past_unfindable_neighborhood_candidates(db, monkeypatch):
    u = new_user(db, "d1@example.com")
    items = suggested(db, "d1@example.com", n=5)
    monkeypatch.setattr(suggest, "ensure_fresh_list", lambda *a, **k: items)
    ad = IsrcAdapter(unknown={isrc_of(db, i.track_id) for i in items[:2]})
    cfg = pcfg(refill_batch=2)
    now = datetime.now(UTC)
    for _ in range(2):
        assert turn(db, u, ad, now, cfg) is True
    assert ready_count(db, u.id, now, set()) == 2
    assert len(ad.calls) == 4  # bulunamayanlar yeniden denenmedi


# b) tohum kartları: aynı seçim sonsuza dek yinelenmemeli
def test_resolve_seed_cards_does_not_retry_the_same_misses(db):
    u = new_user(db, "d2@example.com")
    seeds = mk_seeds(db, 6, prefix="ZZM")
    ad = IsrcAdapter(unknown={t.isrc for t in seeds})
    now = datetime.now(UTC)
    cfg = pcfg(queue_sampler_enabled=True)
    resolve_seed_cards(db, u.id, lambda: ad, now, cfg, RCFG, 2, 1)
    first = set(ad.calls)
    resolve_seed_cards(db, u.id, lambda: ad, now, cfg, RCFG, 2, 1)
    assert len(first) == 2 and len(set(ad.calls)) == 4


# c) süresi dolmuş Unheard "hazır" sayılmamalı
def test_expired_unheard_seeds_do_not_count_as_ready(db):
    u = new_user(db, "d3@example.com")
    seeds = mk_seeds(db, 5, prefix="ZZE")
    now = datetime.now(UTC)
    for t in seeds[:2]:
        add_meta(db, u.id, t.id, now)
        expire(db, u.id, t.id)
    ad = IsrcAdapter()
    cfg = pcfg(queue_sampler_enabled=True)
    assert resolve_seed_cards(db, u.id, lambda: ad, now, cfg, RCFG, 5, 1) is True
    assert sorted(ad.calls) == sorted(t.isrc for t in seeds[2:])


def test_ready_count_excludes_expired_unheard(db):
    u = new_user(db, "d4@example.com")
    items = suggested(db, "d4@example.com", n=2)
    now = datetime.now(UTC)
    for i in items:
        add_meta(db, u.id, i.track_id, now)
    expire(db, u.id, items[0].track_id)
    assert ready_count(db, u.id, now) == 1


# d) listede kullanılabilir aday kalmadı: yeni oy olmadan yenilenmeli
def test_list_of_expired_candidates_is_regenerated_without_new_votes(client, db):
    u, first = graph_user(client, db, "d5@example.com", "KE")
    old = list_tracks(db, first)
    for t in old:
        expire(db, u.id, t)
    now = datetime.now(UTC)
    assert turn(db, u, IsrcAdapter(), now) is True
    assert len(servable(db, u, now)) == 2 and not servable(db, u, now) & set(old)
    lists = main_lists(db, u.id)
    assert len(lists) == 2 and lists[-1].params["skipped_artists"] == 2
    assert "skipped_artists" not in first.params


def test_list_of_unfindable_candidates_is_regenerated_without_new_votes(client, db):
    u, first = graph_user(client, db, "d6@example.com", "KU")
    ad = IsrcAdapter(unknown={isrc_of(db, t) for t in list_tracks(db, first)})
    now = datetime.now(UTC)
    turn(db, u, ad, now)
    turn(db, u, ad, now)
    assert len(servable(db, u, now)) == 2
    assert len(main_lists(db, u.id)) == 2 and len(ad.calls) == 4


def test_regeneration_is_rate_limited_and_never_piles_up(client, db):
    u, _ = graph_user(client, db, "d7@example.com", "KP")

    class Nothing(IsrcAdapter):
        def find_card(self, isrc, artist_name, isrc_only=False):
            self.calls.append(isrc)
            return None

    ad = Nothing()
    now = datetime.now(UTC)
    for _ in range(5):
        turn(db, u, ad, now)
    assert len(main_lists(db, u.id)) == 2  # ilk liste + tek yenileme
    for k in range(1, 6):
        turn(db, u, ad, now + timedelta(seconds=601 * k))
    # ikinci yenileme tüm adayları dışlar (boş liste); sonrası aynı sonucu üretmez
    assert len(main_lists(db, u.id)) == 3
    assert len(ad.calls) == 4  # her parça yalnız bir kez denendi


def test_generate_list_skip_artists_is_deterministic_and_counted(client, db):
    u, first = graph_user(client, db, "d8@example.com", "KS")
    artists = lambda lst: [  # noqa: E731
        i.artist_id for i in db.scalars(
            select(ListItem).where(ListItem.list_id == lst.id).order_by(ListItem.position)
        )
    ]
    skip = set(artists(first)[:1])
    now = datetime.now(UTC)
    a = suggest.generate_list(db, u.id, now, SMALL, pcfg(), GCFG, skip_artists=skip)
    b = suggest.generate_list(db, u.id, now, SMALL, pcfg(), GCFG, skip_artists=skip)
    assert artists(a) == artists(b) and not set(artists(a)) & skip
    assert a.params["skipped_artists"] == 1
    plain = suggest.generate_list(db, u.id, now, SMALL, pcfg(), GCFG)
    assert artists(plain) == artists(first) and "skipped_artists" not in plain.params


# bulunamayan belleği
def test_service_errors_are_not_remembered_as_misses(db, monkeypatch):
    u = new_user(db, "d9@example.com")
    items = suggested(db, "d9@example.com", n=2)
    monkeypatch.setattr(suggest, "ensure_fresh_list", lambda *a, **k: items)
    now = datetime.now(UTC)
    assert turn(db, u, IsrcAdapter(fail=True), now) is False
    assert turn(db, u, IsrcAdapter(), now) is True
    assert ready_count(db, u.id, now, set()) == 2


def test_card_misses_expire_and_are_bounded():
    from app.profile.probe import card_misses

    now = datetime.now(UTC)
    cfg = pcfg(card_miss_ttl_seconds=100, card_miss_max_entries=3)
    for t in range(5):
        card_misses.add("u", t, now, cfg)
    assert card_misses.active("u", now) == {2, 3, 4}
    assert card_misses.active("other", now) == set()
    assert card_misses.active("u", now + timedelta(seconds=101)) == set()


def test_meta_refresh_skips_remembered_misses(db, monkeypatch):
    u = new_user(db, "da@example.com")
    items = suggested(db, "da@example.com", n=2)
    now = datetime.now(UTC)
    add_meta(db, u.id, items[0].track_id, now, TTL * 0.1)
    add_meta(db, u.id, items[1].track_id, now, TTL * 0.05)
    monkeypatch.setattr(suggest, "ensure_fresh_list", lambda *a, **k: [])
    gone = isrc_of(db, items[0].track_id)
    ad = IsrcAdapter(unknown={gone})
    cfg = pcfg(meta_refresh_batch=1)
    turn(db, u, ad, now, cfg)
    turn(db, u, ad, now, cfg)
    assert ad.calls == [gone, isrc_of(db, items[1].track_id)]


# sıra ve sayaç satırı
def test_seed_cards_are_committed_before_list_work(db, monkeypatch):
    u = new_user(db, "db@example.com")
    mk_seeds(db, 3, prefix="ZZO")
    events = []
    commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: (events.append("commit"), commit())[1])
    ad = IsrcAdapter()

    def heavy(*a, **k):
        events.append(f"list after {len(ad.calls)}")
        return []

    monkeypatch.setattr(suggest, "ensure_fresh_list", heavy)
    assert turn(db, u, ad, datetime.now(UTC), pcfg(queue_sampler_enabled=True)) is True
    at = next(i for i, e in enumerate(events) if e.startswith("list"))
    assert events[at] != "list after 0" and "commit" in events[:at]


def test_seed_error_stops_further_service_calls(db, monkeypatch):
    u = new_user(db, "dc@example.com")
    mk_seeds(db, 3, prefix="ZZX")
    items = suggested(db, "dc@example.com", n=2)
    monkeypatch.setattr(suggest, "ensure_fresh_list", lambda *a, **k: items)
    ad = IsrcAdapter(fail=True)
    assert turn(db, u, ad, datetime.now(UTC), pcfg(queue_sampler_enabled=True)) is False
    assert len(ad.calls) == 1


def test_each_turn_writes_one_counter_line_without_identifiers(db, monkeypatch, caplog):
    u = new_user(db, "dd@example.com")
    items = suggested(db, "dd@example.com", n=3)
    monkeypatch.setattr(suggest, "ensure_fresh_list", lambda *a, **k: items)
    ad = IsrcAdapter(unknown={isrc_of(db, items[0].track_id)})
    caplog.set_level("INFO", logger="tini.refill")
    turn(db, u, ad, datetime.now(UTC))
    lines = [r.getMessage() for r in caplog.records if r.name == "tini.refill"]
    assert len(lines) == 1
    line = lines[0]
    assert "candidates=3" in line and "ready_nb=2" in line and "ready_seed=0" in line
    assert "tried=3" in line and "missed=1" in line and "blocked=0" in line
    assert "regenerated=0" in line and "ok=1" in line and "ms=" in line
    assert str(u.id) not in line and "Omurga" not in line and "ZZ" not in line


def test_refill_info_lines_are_visible_under_uvicorn_logging():
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = (
        "import logging, logging.config\n"
        "from uvicorn.config import LOGGING_CONFIG\n"
        "logging.config.dictConfig(LOGGING_CONFIG)\n"
        "import app.main\n"
        "logging.getLogger('tini.refill').info('refill-visible-probe')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).parents[1], capture_output=True,
        text=True, timeout=120,
        # alt süreç ortamdaki (canlı olabilecek) veritabanı adresini devralmasın
        env={**os.environ, "DATABASE_URL": "postgresql+psycopg://x:x@127.0.0.1:1/x"},
    )
    assert out.returncode == 0, out.stderr
    assert (out.stdout + out.stderr).count("refill-visible-probe") == 1
