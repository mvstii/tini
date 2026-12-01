"""Tahmin doğruluğu (predict-2): empirik kesimler, MAE ölçütleri, zamansal yeniden oynatma."""
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_prediction import _FIXTURES, CFG, CUTS, REF  # noqa: F401
from test_queue import client, db, lib_track, mk_artist, register
from test_queue_preload import vote
from test_sampled_queue import user_of

from app.config import GraphSettings, ProfileSettings, RecommendSettings
from app.graph.service import clear_cache
from app.jobs.evaluate import collect_prediction
from app.models import ArtistEdge, GraphSnapshot, VoteEvent
from app.profile.active import empirical_cutpoints, predict_vote
from app.recommend.metrics import PredictionStat, PredStep, format_prediction, prediction_errors

T0 = datetime(2026, 11, 1, tzinfo=UTC)
_FX = (client, db)  # fixture yeniden dışa aktarımı (F811 önler)


def cuts(counts, min_votes=30, prior=10.0):
    return empirical_cutpoints(counts, CUTS, min_votes, prior)


def test_cutpoints_below_min_returns_default_exactly():
    assert cuts({1: 5, 6: 20}, min_votes=30) == tuple(CUTS)
    assert cuts({}, min_votes=0) == tuple(CUTS)  # n=0: bölme yok
    assert predict_vote(5.5, REF, cuts({4: 3})) == predict_vote(5.5, REF, CUTS)


def test_cutpoints_uniform_distribution_hand_computed():
    counts = {k: 10 for k in range(1, 7)}  # n=60, F(k)=k/6 -> kesimler default'a eşit
    assert cuts(counts) == pytest.approx(CUTS)


def test_cutpoints_single_level_and_missing_level():
    # hepsi 5: F(1..4)=0, F(5)=1; n=40, m=10: c_k=(40F+10d)/50
    got = cuts({5: 40})
    assert got == pytest.approx(
        [0.2 * CUTS[0], 0.2 * CUTS[1], 0.2 * CUTS[2], 0.2 * CUTS[3], (40 + 10 * CUTS[4]) / 50]
    )
    miss = cuts({2: 20, 4: 20})  # 1 oyu yok; F=(0,.5,.5,1,1)
    assert miss[0] == pytest.approx(10 * CUTS[0] / 50) and miss[0] > 0
    assert miss[1] == pytest.approx((20 + 10 * CUTS[1]) / 50)
    assert miss[3] == pytest.approx((40 + 10 * CUTS[3]) / 50)


@pytest.mark.parametrize("counts", [{5: 40}, {1: 35}, {2: 20, 4: 20}, {k: 7 for k in range(1, 7)}])
def test_cutpoints_shape_increasing_in_unit_interval_deterministic(counts):
    got = cuts(counts)
    assert len(got) == 5 and all(0 < c < 1 for c in got)
    assert all(a < b for a, b in zip(got, got[1:], strict=False))
    assert got == cuts(dict(counts))


def test_config_validators():
    with pytest.raises(ValidationError):
        ProfileSettings(_env_file=None, prediction_quantile_prior=0)
    with pytest.raises(ValidationError):
        ProfileSettings(_env_file=None, prediction_min_votes=31, prediction_quantile_min_votes=30)
    for bad in (float("inf"), float("nan")):
        with pytest.raises(ValidationError):
            ProfileSettings(_env_file=None, prediction_quantile_prior=bad)
    with pytest.raises(ValidationError):
        ProfileSettings(_env_file=None, prediction_min_votes=0)
    with pytest.raises(ValidationError):
        RecommendSettings(_env_file=None, eval_prediction_max_steps=0)
    assert ProfileSettings(_env_file=None).prediction_algo_version == "predict-2"


def step(actual, pred, seed=False, loo=None, n_votes=10, med=4, mean=4.0):
    return PredStep(actual, pred, seed, loo, n_votes, med, mean)


def test_prediction_errors_empty_and_no_prediction_only():
    assert prediction_errors([]) is None
    assert prediction_errors([step(3, None)]) is None


def test_prediction_errors_known_pairs():
    steps = [
        step(6, 4, seed=True, loo=3, n_votes=40, med=4, mean=4.5),
        step(2, 3, seed=False, loo=None, n_votes=10, med=4, mean=3.5),
        step(5, 5, seed=True, loo=6, n_votes=30, med=5, mean=5.0),
        step(1, None),
    ]
    st = prediction_errors(steps, quantile_min=30)
    assert st.n == 3 and st.no_prediction == 1
    assert st.mae == pytest.approx((2 + 1 + 0) / 3)
    assert st.mae_median == pytest.approx((2 + 2 + 0) / 3)
    assert st.mae_mean == pytest.approx((1.5 + 1.5 + 0) / 3)
    assert (st.seed_n, st.seed_mae) == (2, pytest.approx(1.0))
    assert (st.nonseed_n, st.nonseed_mae) == (1, pytest.approx(1.0))
    assert (st.loo_n, st.loo_mae) == (2, pytest.approx((3 + 1) / 2))
    assert (st.small_n, st.small_mae) == (1, pytest.approx(1.0))
    assert (st.large_n, st.large_mae) == (2, pytest.approx(1.0))


def test_format_prediction_small_sample_and_missing_graph():
    st = prediction_errors([step(3, 3)])
    assert "yetersiz veri" in "\n".join(format_prediction(st, min_sample=10))
    assert "MAE" in "\n".join(format_prediction(st, min_sample=1))
    assert "graf yok" in "\n".join(format_prediction(PredictionStat(graph_missing=True), 1))


def _replay_world(db, client, email, target_vote):
    clear_cache()
    register(client, email)
    u = user_of(db, email)
    seed = mk_artist(db, f"{email[:3]}S")
    arts = [mk_artist(db, f"{email[:3]}A{k}") for k in range(8)]
    for k, a in enumerate(arts):
        db.add(ArtistEdge(src=seed.id, dst=a.id, source="lastfm", weight=0.1 + 0.1 * k,
                          fetched_at=T0, expires_at=T0 + timedelta(days=30)))
    db.add(GraphSnapshot(edge_count=len(arts), params={}))
    n = 0

    def cast(artist, v):
        nonlocal n
        t = lib_track(db, email, f"ZZ{email[:3].upper()}{n:07d}", artist, f"T{n}")
        vote(db, u, t, v, T0 + timedelta(minutes=n))
        n += 1
        return t

    first = cast(seed, 6)
    for a in arts:
        cast(a, 4)
    cast(seed, 6)  # 10 farklı parça
    target = cast(seed, target_vote)  # 11. parça: tohum sanatçının başka parçası
    vote(db, u, first, 2, T0 + timedelta(minutes=n))  # yeniden oy: adım olmaz
    return u, target


def _cfgs():
    return CFG, RecommendSettings(_env_file=None), GraphSettings(_env_file=None)


def test_replay_target_vote_does_not_leak_and_revote_is_not_a_step(client, db):
    u, _ = _replay_world(db, client, "rp1@example.com", 1)
    low = collect_prediction(db, u.id, *_cfgs())
    u2, _ = _replay_world(db, client, "rp4@example.com", 6)  # olaylar değişmez: ikiz dünya
    high = collect_prediction(db, u2.id, *_cfgs())
    assert low.n == high.n == 1 and low.no_prediction == 0  # yalnız hedef parça adım
    assert low.mae + high.mae == pytest.approx(5.0)  # |1-p| + |6-p| = 5: aynı p
    assert low.seed_n == 1 and low.nonseed_n == 0


def test_replay_artist_loo_is_separate_and_read_only(client, db):
    u, _ = _replay_world(db, client, "rp2@example.com", 5)
    before = db.scalar(select(func.count()).select_from(VoteEvent))
    st = collect_prediction(db, u.id, *_cfgs())
    assert db.scalar(select(func.count()).select_from(VoteEvent)) == before
    assert st.n == 1 and st.seed_n == 1
    assert st.loo_n == 1 and st.loo_mae is not None  # sanatçı çıkarılınca komşular kalır


def test_replay_without_graph_reports_missing(client, db):
    clear_cache()
    register(client, "rp3@example.com")
    u = user_of(db, "rp3@example.com")
    assert collect_prediction(db, u.id, *_cfgs()).graph_missing
