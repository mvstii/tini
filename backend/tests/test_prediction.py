"""Tahminim: `predict_vote`, `predicted_vote` uç durumları, POST /votes yanıtı/sorgu tavanı."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from test_queue import client, db, lib_track, mk_artist, register  # noqa: F401
from test_queue_preload import count_queries, vote
from test_sampled_queue import user_of

from app.config import GraphSettings, ProfileSettings, RecommendSettings
from app.graph.service import clear_cache
from app.models import ArtistEdge, GraphSnapshot, TasteProfile, VoteEvent
from app.profile.active import predict_vote
from app.profile.active_service import clear_score_cache, predicted_vote
from app.recommend.ppr import artist_scores

_FIXTURES = (client, db)  # yeniden dışa aktarılan fixture'lar (F811 önler)
CFG = ProfileSettings(_env_file=None)
CUTS = CFG.prediction_cutpoints
REF = [float(i) for i in range(1, 11)]
MEASURED_MAX = 15  # ölçülen 14 (+1 pay)
NOW = datetime(2026, 11, 1, tzinfo=UTC)


def test_predict_bounds_and_ties():
    assert predict_vote(0.5, REF, CUTS) == 1  # p = 0.05
    assert predict_vote(10.0, REF, CUTS) == 6  # p = 0.95
    assert predict_vote(-5.0, REF, CUTS) == 1  # p = 0
    assert predict_vote(99.0, REF, CUTS) == 6  # p = 1
    # p tam kesim noktasında: o nokta "p'den küçük" sayılmaz (alt banda düşer)
    assert predict_vote(1.0, [1.0, 2.0], (0.25,)) == 1  # p = 0.25
    assert predict_vote(2.0, [1.0, 2.0], (0.75,)) == 1  # p = 0.75
    assert predict_vote(1.0, [1.0, 1.0], CUTS) == 3  # hepsi eşit: p = 0.5


def test_predict_missing_inputs_and_determinism():
    assert predict_vote(None, REF, CUTS) is None
    assert predict_vote(3.0, [], CUTS) is None
    assert {predict_vote(5.5, REF, CUTS) for _ in range(5)} == {3}  # p = 0.5 = 3/6: sayılmaz
    got = [predict_vote(s, REF, CUTS) for s in REF]
    assert got == sorted(got)


def _world(db, client, email, n_votes=10):
    clear_cache()
    clear_score_cache()
    h = register(client, email)
    u = user_of(db, email)
    seed = mk_artist(db, f"{email[:3]}Seed")
    arts = [mk_artist(db, f"{email[:3]}A{k}") for k in range(8)]
    for k, a in enumerate(arts):
        db.add(ArtistEdge(src=seed.id, dst=a.id, source="lastfm", weight=0.1 + 0.1 * k,
                          fetched_at=NOW, expires_at=NOW + timedelta(days=1)))
    db.add(GraphSnapshot(edge_count=len(arts), params={}))
    body = {"anchors": [{"artist_id": seed.id, "weight": 1.0}], "clusters": [], "avoid": [],
            "unclustered": [{"artist_id": seed.id, "affinity": 1.0}]}
    prof = TasteProfile(user_id=u.id, version=1, algo_version="t", graph_version=1, body=body)
    db.add(prof)
    voted = [lib_track(db, email, f"ZZ{email[:3].upper()}V{k:06d}", None, f"V{k}")
             for k in range(n_votes)]
    for t in voted:
        vote(db, u, t, 4)
    target = lib_track(db, email, f"ZZ{email[:3].upper()}T000001", arts[-1], "Hedef")
    db.flush()
    return h, u, arts, target, prof, body


def _expect(db, arts, body, art):
    from app.graph.service import get_matrix
    gm = get_matrix(db, GraphSettings(_env_file=None))[1]
    scores = artist_scores(gm, body, RecommendSettings(_env_file=None))
    ref = sorted(scores.values())
    return predict_vote(scores.get(art.id), ref, CUTS)


def test_api_first_vote_returns_prediction_from_prior_profile(client, db):
    h, u, arts, target, prof, body = _world(db, client, "pr1@example.com")
    want = _expect(db, arts, body, arts[-1])
    assert want is not None and 1 <= want <= 6
    r = client.post("/votes", json={"track": target.id, "vote": 2}, headers=h)
    assert r.status_code == 201
    j = r.json()
    assert j["predicted"] == want and j["prediction_algo_version"] == "predict-1"
    assert j["track"] == target.id and j["vote"] == 2 and "id" in j
    clear_cache()
    clear_score_cache()


def test_api_null_for_prior_vote_no_profile_and_few_votes(client, db):
    h, u, arts, target, prof, body = _world(db, client, "pr2@example.com")
    first = client.post("/votes", json={"track": target.id, "vote": 5}, headers=h)
    assert first.json()["predicted"] is not None
    # önceki oyu olan parça: null
    assert client.post("/votes", json={"track": target.id, "vote": 1}, headers=h
                       ).json()["predicted"] is None
    # profil yok
    db.delete(prof)
    db.flush()
    t2 = lib_track(db, "pr2@example.com", "ZZPR2T000002", arts[-1], "Iki")
    assert client.post("/votes", json={"track": t2.id, "vote": 3}, headers=h
                       ).json()["predicted"] is None
    # eşik altı
    h3, _, _, t3, _, _ = _world(db, client, "pr3@example.com", n_votes=3)
    r = client.post("/votes", json={"track": t3.id, "vote": 3}, headers=h3)
    assert r.status_code == 201 and r.json()["predicted"] is None
    clear_cache()
    clear_score_cache()


def test_prediction_failure_never_breaks_vote(client, db, monkeypatch):
    h, u, arts, target, prof, body = _world(db, client, "pr4@example.com")

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr("app.profile.api.predicted_vote", boom)
    r = client.post("/votes", json={"track": target.id, "vote": 4}, headers=h)
    assert r.status_code == 201 and r.json()["predicted"] is None
    clear_cache()
    clear_score_cache()


@pytest.mark.parametrize("kind", ["db", "other"])
def test_prediction_db_or_other_error_keeps_vote_and_data(client, db, monkeypatch, kind):
    h, u, arts, target, prof, body = _world(db, client, f"pf{kind}@example.com")

    def boom(session, *a, **k):
        if kind == "db":
            session.execute(text("SELECT * FROM tablo_yok_xyz"))  # gerçek DB hatası
        raise KeyError("x")

    monkeypatch.setattr("app.profile.api.predicted_vote", boom)
    r = client.post("/votes", json={"track": target.id, "vote": 4}, headers=h)
    assert r.status_code == 201 and r.json()["predicted"] is None
    assert db.scalar(select(func.count()).select_from(VoteEvent).where(
        VoteEvent.user_id == u.id, VoteEvent.track_id == target.id)) == 1
    # create_savepoint modunda önceki veri silinmedi (rollback yalnız tahmin savepoint'ine)
    assert db.scalar(select(func.count()).select_from(VoteEvent).where(
        VoteEvent.user_id == u.id)) == 11
    assert db.get(TasteProfile, prof.id) is not None
    clear_cache()
    clear_score_cache()


def test_min_votes_counts_distinct_tracks_not_events(client, db):
    h, u, arts, target, prof, body = _world(db, client, "pr8@example.com", n_votes=0)
    same = lib_track(db, "pr8@example.com", "ZZPR8S000001", None, "Ayni")
    for _ in range(10):
        vote(db, u, same, 4)
    got = predicted_vote(db, u.id, target.id, CFG, RecommendSettings(_env_file=None),
                         GraphSettings(_env_file=None))
    assert got is None
    r = client.post("/votes", json={"track": target.id, "vote": 4}, headers=h)
    assert r.status_code == 201 and r.json()["predicted"] is None
    clear_cache()
    clear_score_cache()


@pytest.mark.parametrize("bad", [
    (0.2, 0.4, 0.6, 0.8), (0.1, 0.2, 0.3, 0.4, 0.5, 0.6), (0.5, 0.4, 0.6, 0.7, 0.8),
    (0.2, 0.2, 0.6, 0.7, 0.8), (0.0, 0.2, 0.4, 0.6, 0.8), (0.2, 0.4, 0.6, 0.8, 1.0),
])
def test_cutpoints_validation_rejects_bad_values(bad):
    with pytest.raises(ValueError):
        ProfileSettings(_env_file=None, prediction_cutpoints=bad)
    assert ProfileSettings(_env_file=None).prediction_cutpoints == CUTS


def test_predicted_vote_unmapped_artist_is_none(client, db):
    h, u, arts, target, prof, body = _world(db, client, "pr5@example.com")
    t = lib_track(db, "pr5@example.com", "ZZPR5T000009", None, "Sanatcisiz")
    got = predicted_vote(db, u.id, t.id, CFG, RecommendSettings(_env_file=None),
                         GraphSettings(_env_file=None))
    assert got is None
    clear_cache()
    clear_score_cache()


def test_post_vote_query_count_is_bounded_and_independent_of_vote_count(client, db):
    counts, bases = [], []
    for email, n in (("pr6@example.com", 10), ("pr7@example.com", 40)):
        h, u, arts, target, prof, body = _world(db, client, email, n_votes=n)
        seen, stop = count_queries(db)
        try:
            r = client.post("/votes", json={"track": target.id, "vote": 4}, headers=h)
        finally:
            stop()
        assert r.status_code == 201 and r.json()["predicted"] is not None
        counts.append(len(seen))
        # taban: tahmin None (monkeypatch) -> tahminsiz sorgu sayısı
        h2, u2, _, t2, _, _ = _world(db, client, "qb" + email[2:], n_votes=n)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("app.profile.api.predicted_vote", lambda *a, **k: None)
            seen, stop = count_queries(db)
            try:
                r = client.post("/votes", json={"track": t2.id, "vote": 4}, headers=h2)
            finally:
                stop()
        assert r.status_code == 201 and r.json()["predicted"] is None
        bases.append(len(seen))
    print("POST /votes sorgu sayisi (tahminli, taban):", counts, bases)
    assert counts[0] == counts[1] and bases[0] == bases[1], (counts, bases)
    assert counts[0] - bases[0] <= 5, (counts, bases)
    assert max(counts) <= MEASURED_MAX, counts
    clear_cache()
    clear_score_cache()
