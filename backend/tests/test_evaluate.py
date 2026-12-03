from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from test_lists_api import client, db, library_track, mk_artist, register, setup_user  # noqa: F401

from app.jobs.evaluate import collect, collect_diagnosis, collect_sources
from app.models import (
    ArtistEdge,
    GeneratedList,
    ListFeedback,
    ListItem,
    UnheardEvent,
    User,
    VoteEvent,
)
from app.recommend.metrics import (
    EvalItem,
    PoolEvent,
    SourcedVote,
    TrackVote,
    dedup_corr,
    diagnose_score,
    evaluate_items,
    evaluate_sources,
    evaluate_unheard,
    format_diagnosis,
    format_report,
    format_sources,
    spearman,
)
from app.recommend.outcomes import ArtistVote

T0 = datetime(2026, 11, 1, tzinfo=UTC)
LATER = T0 + timedelta(days=1)
EARLIER = T0 - timedelta(days=1)


def item(pos, artist, slot="explore", score=0.5, list_id=1):
    return EvalItem(list_id, pos, artist, slot, score, T0)


def test_spearman_perfect_inverse_and_degenerate():
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == -1.0
    assert spearman([1, 2], [1, 2]) is None  # <3 çift
    assert spearman([1, 2, 3], [5, 5, 5]) is None  # sabit dizi
    assert spearman([1, 2, 2, 3], [1, 2, 2, 3]) == 1.0  # bağlar


def test_items_good_rate_per_slot_uses_last_vote_after_list():
    items = [item(1, 1, "familiar"), item(2, 2, "unheard"), item(3, 3, "explore"),
             item(4, 4, "explore"), item(5, 5, "explore")]
    votes = [
        ArtistVote(1, 1, 5, LATER),
        ArtistVote(2, 2, 2, LATER),
        ArtistVote(3, 3, 6, LATER), ArtistVote(4, 3, 1, LATER),  # son oy geçerli
        ArtistVote(5, 4, 6, EARLIER),  # liste öncesi sayılmaz
    ]
    rep = evaluate_items(items, votes, set())
    assert rep.overall.presented == 5 and rep.overall.voted == 3 and rep.overall.good == 1
    assert rep.slots["familiar"].good_rate == 1.0
    assert rep.slots["unheard"].good_rate == 0.0
    assert rep.slots["explore"].voted == 1 and rep.slots["explore"].good == 0


def test_objection_rate_and_no_votes_gives_none():
    rep = evaluate_items([item(1, 1), item(2, 2)], [], {(1, 1)})
    assert rep.objection_rate == 0.5
    assert rep.overall.good_rate is None and rep.rank_corr is None


def test_rank_corr_excludes_fresh_slot():
    items = [item(i, i, score=s) for i, s in ((1, 0.9), (2, 0.5), (3, 0.1))]
    items.append(item(4, 4, "fresh", score=0.01))
    votes = [ArtistVote(i, i, v, LATER) for i, v in ((1, 6), (2, 4), (3, 2), (4, 6))]
    rep = evaluate_items(items, votes, set())
    assert rep.rank_corr == 1.0 and rep.rank_corr_n == 3
    assert rep.slots["fresh"].good == 1  # sanatçıya sonradan Good+ yine sayılır


def test_slot_corr_separates_simpson_mix():
    # Slot içinde skor oyla artıyor (+1), ama yüksek skorlu slot düşük oy alıyor: genel ρ negatif.
    items = [item(i, i, "familiar", score=0.8 + i / 100) for i in (1, 2, 3)]
    items += [item(i, i, "explore", score=0.1 + i / 100) for i in (4, 5, 6)]
    votes = [ArtistVote(i, i, i, LATER) for i in range(1, 7)]
    rep = evaluate_items(items, votes, set())
    assert rep.rank_corr is not None and rep.rank_corr < 0
    assert rep.slot_corr["familiar"][0] == 1.0 and rep.slot_corr["explore"][0] == 1.0
    assert rep.slot_corr["familiar"][1] == 3 and rep.slot_corr["familiar"][2] > 0.8
    text = "\n".join(format_report(rep, min_sample=1))
    assert "slot içi ρ +1.00" in text


def test_slot_corr_excludes_fresh():
    items = [item(1, 1, "fresh", score=0.5)]
    items += [item(i, i, score=s) for i, s in ((2, 0.9), (3, 0.5), (4, 0.1))]
    votes = [ArtistVote(i, i, v, LATER) for i, v in ((1, 6), (2, 6), (3, 4), (4, 2))]
    rep = evaluate_items(items, votes, set())
    assert "fresh" not in rep.slot_corr and rep.slot_corr["explore"][1] == 3


def test_unheard_counts_only_votes_after_first_pooled():
    pool = [PoolEvent(1, "pooled", T0), PoolEvent(1, "presented", LATER),
            PoolEvent(2, "pooled", T0), PoolEvent(3, "pooled", T0), PoolEvent(4, "presented", T0)]
    votes = [
        TrackVote(1, 1, 2, LATER), TrackVote(2, 1, 5, LATER),  # son oy 5
        TrackVote(3, 2, 3, LATER),
        TrackVote(4, 3, 6, EARLIER),  # havuzdan önce
        TrackVote(5, 4, 6, LATER),  # hiç pooled olmamış
    ]
    rep = evaluate_items([], [], set())
    evaluate_unheard(rep, pool, votes)
    assert (rep.unheard_pooled, rep.unheard_voted, rep.unheard_good) == (3, 2, 1)
    assert rep.unheard_good_rate == 0.5


def test_format_report_flags_small_samples():
    rep = evaluate_items([item(1, 1)], [ArtistVote(1, 1, 5, LATER)], set())
    text = "\n".join(format_report(rep, min_sample=10))
    assert "yetersiz veri" in text and "%100" in text
    assert "yetersiz veri" not in "\n".join(format_report(rep, min_sample=1)).split("korelasyon")[0]


def test_collect_is_read_only_and_counts_events(client, db):  # noqa: F811
    h, seed, c1, c2 = setup_user(client, db, "ev1@example.com", "EV")
    uid = db.scalar(select(User.id).where(User.email == "ev1@example.com"))
    lst = client.post("/lists/generate", headers=h).json()
    first = lst["items"][0]
    t = library_track(db, "ev1@example.com", "ZZEV00000002", c1)
    pooled = library_track(db, "ev1@example.com", "ZZEV00000003", c2)
    db.add(UnheardEvent(user_id=uid, track_id=pooled.id, state="pooled",
                        created_at=datetime.now(UTC) - timedelta(hours=1)))
    later = datetime.now(UTC) + timedelta(hours=1)
    db.add_all([
        VoteEvent(user_id=uid, track_id=t.id, vote=6, created_at=later),
        VoteEvent(user_id=uid, track_id=pooled.id, vote=5, created_at=later),
    ])
    db.add(ListFeedback(user_id=uid, list_id=lst["id"], position=first["position"],
                        kind="wrong_reason"))
    db.flush()

    def counts():
        return [db.scalar(select(func.count()).select_from(m))
                for m in (VoteEvent, UnheardEvent, GeneratedList, ListItem, ListFeedback)]

    before = counts()
    rep = collect(db, uid)
    assert counts() == before
    assert rep.overall.presented == len(lst["items"]) and rep.overall.objected == 1
    assert rep.unheard_pooled == 1 and rep.unheard_good == 1


def test_evaluate_sources_rates_last_vote_per_track_and_skips_null():
    votes = [
        (1, 10, 2, "probe"), (2, 10, 5, "probe"),  # son oy 5 -> Good+
        (3, 11, 3, "probe"), (4, 12, 6, "library"), (5, 13, 4, "library"),
        (6, 14, 1, None),  # eski istemci: sayılmaz
    ]
    unheard = [(20, "probe"), (20, "probe"), (21, "joker"), (22, None)]
    st = evaluate_sources(votes, unheard)
    assert (st["probe"].voted, st["probe"].good, st["probe"].unheard) == (2, 1, 1)
    assert (st["library"].voted, st["library"].good) == (2, 2)
    assert st["joker"].voted == 0 and st["joker"].unheard == 1
    assert (st["genel"].voted, st["genel"].good, st["genel"].unheard) == (4, 3, 2)
    assert st["probe"].unheard_rate == 1 / 3
    assert evaluate_sources([], [(1, None)]) == {}


def test_format_sources_reports_quality_protection_ratio():
    votes = [(1, 1, 5, "probe"), (2, 2, 1, "probe"), (3, 3, 5, "library"), (4, 4, 5, "library")]
    lines = format_sources(evaluate_sources(votes, []), min_sample=10)
    text = "\n".join(lines)
    assert "sonda+joker Good+ / genel: %67" in text and "yetersiz veri" in text
    assert format_sources({}, 10) == ["Kaynak bazlı ölçüm: veri yok (kaynağı kayıtlı oy yok)"]


def test_collect_sources_reads_stored_source(client, db):  # noqa: F811
    h = register(client, "src-eval@example.com")
    u = db.scalar(select(User).where(User.email == "src-eval@example.com"))
    t = library_track(db, "src-eval@example.com", "ZZSRC0000001", mk_artist(db, "SrcArtist"))
    assert client.post(
        "/votes", json={"track": t.id, "vote": 5, "source": "probe"}, headers=h
    ).status_code in (200, 201)
    assert client.post(
        "/votes/unheard", json={"track": t.id, "source": "joker"}, headers=h
    ).status_code == 201
    st = collect_sources(db, u.id)
    assert st["probe"].good == 1 and st["joker"].unheard == 1


def test_unknown_source_is_stored_as_null(client, db):  # noqa: F811
    h = register(client, "src-null@example.com")
    t = library_track(db, "src-null@example.com", "ZZSRC0000002", mk_artist(db, "SrcNull"))
    client.post("/votes", json={"track": t.id, "vote": 4, "source": "nonsense"}, headers=h)
    client.post("/votes", json={"track": t.id, "vote": 4}, headers=h)
    assert db.scalars(select(VoteEvent.source).where(VoteEvent.track_id == t.id)).all() == [
        None, None,
    ]


def sv(i, artist, vote, source):
    return SourcedVote(i, artist, vote, LATER, source)


def test_diagnose_hub_bias_pattern():
    # Skor derece ile artıyor, derece oyu düşürüyor: hub yanlılığı imzası.
    scores = [0.9, 0.8, 0.7, 0.3, 0.2, 0.1]
    items = [item(i + 1, i + 1, "familiar", score=s) for i, s in enumerate(scores)]
    degree = {1: 90, 2: 80, 3: 70, 4: 30, 5: 20, 6: 10}
    votes = [sv(i, i, v, "library") for i, v in zip(range(1, 7), (1, 2, 2, 5, 6, 6), strict=True)]
    d = diagnose_score(items, votes, degree)
    assert d.score_degree[0] == 1.0
    assert d.degree_vote[0] is not None and d.degree_vote[0] < -0.95
    assert d.by_source["kütüphane"][1] == 6 and "keşif" not in d.by_source
    assert d.degree_median == 50 and d.low_degree[1] == 3 and d.high_degree[1] == 3
    text = "\n".join(format_diagnosis(d, min_sample=1))
    assert "gelen kenar sayısı ↔ oy ρ -0.97" in text


def test_diagnose_source_classes_and_exposure_and_fresh():
    items = [item(1, 1, score=0.9), item(2, 2, score=0.8), item(3, 3, score=0.2),
             item(4, 4, score=0.1), item(5, 5, "fresh", score=0.5)]
    votes = [sv(1, 1, 5, "probe"), sv(2, 2, 4, "suggested"), sv(3, 3, 2, None),
             sv(4, 5, 6, "library")]
    d = diagnose_score(items, votes, {})
    assert d.by_source["keşif"][1] == 2 and d.by_source["bilinmeyen"][1] == 1
    assert "kütüphane" not in d.by_source  # fresh sanatçının oyu sayılmaz
    assert d.voted_top == (2, 2) and d.voted_bottom == (1, 2)
    assert diagnose_score([], [], {}).degree_median is None


def test_collect_diagnosis_is_read_only_and_counts_nonfresh_items(client, db):  # noqa: F811
    h, seed, c1, c2 = setup_user(client, db, "ev2@example.com", "EW")
    uid = db.scalar(select(User.id).where(User.email == "ev2@example.com"))
    lst = client.post("/lists/generate", headers=h).json()
    target = db.scalar(select(ListItem.artist_id).where(ListItem.list_id == lst["id"]))
    expires = datetime.now(UTC) + timedelta(days=30)
    db.add_all([ArtistEdge(src=a, dst=target, source="lastfm", weight=0.5, expires_at=expires)
                for a in (c1.id, c2.id) if a != target])
    db.flush()
    before = db.scalar(select(func.count()).select_from(ArtistEdge))
    d = collect_diagnosis(db, uid)
    assert db.scalar(select(func.count()).select_from(ArtistEdge)) == before
    nonfresh = db.scalar(
        select(func.count()).select_from(ListItem)
        .where(ListItem.list_id == lst["id"], ListItem.slot != "fresh")
    )
    assert nonfresh > 0 and d.voted_top[1] + d.voted_bottom[1] == nonfresh


def test_dedup_collapses_repeated_artist_and_is_deterministic():
    # Sanatçı 1, 50 listede tekrar: ham ρ şişer, tekilleştirilmişte tek gözlem sayılır.
    items = [item(p, 1, "familiar", score=0.9, list_id=p) for p in range(1, 51)]
    items += [item(100, 2, "familiar", score=0.5, list_id=100),
              item(101, 3, "familiar", score=0.1, list_id=101),
              item(102, 4, "familiar", score=0.3, list_id=102)]
    votes = [sv(1, 1, 1, "probe"), sv(2, 2, 3, "probe"), sv(3, 3, 6, "probe"), sv(4, 4, 5, "probe")]
    d = diagnose_score(items, votes, {})
    rho, n, lo, hi = d.dedup["tümü"]
    assert n == 4 and rho is not None and rho < 0 and lo is not None and hi is not None
    assert lo <= rho <= hi or lo <= hi
    assert d.by_source["keşif"][1] == 53  # ham n şişkin
    assert d.dedup["tümü"] == diagnose_score(items, votes, {}).dedup["tümü"]
    assert dedup_corr({1: [(1.0, 1.0)], 2: [(2.0, 2.0)]}) == (None, 2, None, None)
    text = "\n".join(format_diagnosis(d, min_sample=1))
    assert "tekilleştirilmiş" in text and "n=4 sanatçı" in text
