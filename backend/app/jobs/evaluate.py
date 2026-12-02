"""Faz 5 değerlendirme raporu: ölçütleri kişisel olay kayıtlarından hesaplar. Yalnızca okur.

CLI: python -m app.jobs.evaluate EPOSTA
"""
import argparse
import sys
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.catalog.tags import load_genre_pairs
from app.config import (
    GraphSettings,
    ProfileSettings,
    RecommendSettings,
    get_graph_settings,
    get_profile_settings,
    get_recommend_settings,
)
from app.db import make_engine
from app.graph.service import get_matrix
from app.models import (
    ArtistEdge,
    GeneratedList,
    ListFeedback,
    ListItem,
    Track,
    TrackLike,
    UnheardEvent,
    User,
    UserTrackArtist,
    VoteEvent,
)
from app.profile.active import empirical_cutpoints, predict_vote
from app.profile.build import ProfileVote, build_profile
from app.profile.scoring import VoteEvt, current_votes, implicit_positives, score_votes
from app.recommend.metrics import (
    Diagnosis,
    EvalItem,
    PoolEvent,
    PredictionStat,
    PredStep,
    Report,
    SourcedVote,
    SourceStat,
    TrackVote,
    diagnose_score,
    evaluate_items,
    evaluate_sources,
    evaluate_unheard,
    format_diagnosis,
    format_prediction,
    format_report,
    format_sources,
    prediction_errors,
)
from app.recommend.outcomes import ArtistVote
from app.recommend.ppr import artist_scores


def collect(db: Session, user_id) -> Report:
    items = [
        EvalItem(*r)
        for r in db.execute(
            select(
                ListItem.list_id, ListItem.position, ListItem.artist_id, ListItem.slot,
                ListItem.score, GeneratedList.created_at,
            )
            .join(GeneratedList, GeneratedList.id == ListItem.list_id)
            .where(GeneratedList.user_id == user_id)
        )
    ]
    artist = func.coalesce(Track.artist_id, UserTrackArtist.artist_id)
    artist_votes = [
        ArtistVote(*r)
        for r in db.execute(
            select(VoteEvent.id, artist, VoteEvent.vote, VoteEvent.created_at)
            .join(Track, Track.id == VoteEvent.track_id)
            .outerjoin(
                UserTrackArtist,
                (UserTrackArtist.track_id == VoteEvent.track_id)
                & (UserTrackArtist.user_id == user_id),
            )
            .where(VoteEvent.user_id == user_id, artist.is_not(None))
        )
    ]
    feedback = {
        (r[0], r[1])
        for r in db.execute(
            select(ListFeedback.list_id, ListFeedback.position).where(
                ListFeedback.user_id == user_id
            )
        )
    }
    rep = evaluate_items(items, artist_votes, feedback)
    pool = [
        PoolEvent(*r)
        for r in db.execute(
            select(UnheardEvent.track_id, UnheardEvent.state, UnheardEvent.created_at).where(
                UnheardEvent.user_id == user_id
            )
        )
    ]
    track_votes = [
        TrackVote(*r)
        for r in db.execute(
            select(VoteEvent.id, VoteEvent.track_id, VoteEvent.vote, VoteEvent.created_at).where(
                VoteEvent.user_id == user_id
            )
        )
    ]
    evaluate_unheard(rep, pool, track_votes)
    return rep


def collect_diagnosis(db: Session, user_id) -> Diagnosis:
    """Skor ↔ oy ters ilişkisi tanısı; yalnız okur. Hub ölçüsü: artist_edge GELEN kenar sayısı."""
    items = [
        EvalItem(*r)
        for r in db.execute(
            select(
                ListItem.list_id, ListItem.position, ListItem.artist_id, ListItem.slot,
                ListItem.score, GeneratedList.created_at,
            )
            .join(GeneratedList, GeneratedList.id == ListItem.list_id)
            .where(GeneratedList.user_id == user_id)
        )
    ]
    artist = func.coalesce(Track.artist_id, UserTrackArtist.artist_id)
    votes = [
        SourcedVote(*r)
        for r in db.execute(
            select(VoteEvent.id, artist, VoteEvent.vote, VoteEvent.created_at, VoteEvent.source)
            .join(Track, Track.id == VoteEvent.track_id)
            .outerjoin(
                UserTrackArtist,
                (UserTrackArtist.track_id == VoteEvent.track_id)
                & (UserTrackArtist.user_id == user_id),
            )
            .where(VoteEvent.user_id == user_id, artist.is_not(None))
        )
    ]
    degree = dict(
        db.execute(
            select(ArtistEdge.dst, func.count(func.distinct(ArtistEdge.src)))
            .where(ArtistEdge.dst.in_({i.artist_id for i in items}))
            .group_by(ArtistEdge.dst)
        ).all()
    )
    return diagnose_score(items, votes, degree)


def collect_sources(db: Session, user_id) -> dict[str, SourceStat]:
    votes = db.execute(
        select(VoteEvent.id, VoteEvent.track_id, VoteEvent.vote, VoteEvent.source).where(
            VoteEvent.user_id == user_id
        )
    ).all()
    unheard = db.execute(
        select(UnheardEvent.track_id, UnheardEvent.source).where(UnheardEvent.user_id == user_id)
    ).all()
    return evaluate_sources(votes, unheard)


def _predict_from(
    votes: list[ProfileVote], artist: int, counts: Counter, gm, graph_version, db: Session,
    pcfg: ProfileSettings, rcfg: RecommendSettings,
) -> int | None:
    """Verilen profil oylarından hedef sanatçı için tahmin (canlıdaki yolla aynı girdiler)."""
    genre_of = load_genre_pairs(db, {v.artist_id for v in votes if v.artist_id is not None})
    body = build_profile(votes, gm, pcfg, graph_version, genre_of)
    scores = artist_scores(gm, body, rcfg)
    cuts = empirical_cutpoints(
        counts, pcfg.prediction_cutpoints, pcfg.prediction_quantile_min_votes,
        pcfg.prediction_quantile_prior,
    )
    return predict_vote(scores.get(artist), sorted(scores.values()), cuts)


def collect_prediction(
    db: Session, user_id, pcfg: ProfileSettings, rcfg: RecommendSettings, gcfg: GraphSettings
) -> PredictionStat:
    """Zaman sıralı yeniden oynatma: her parçanın İLK oyu bir adım; profil yalnız o andan önceki
    açık oylar + beğenilerle (Unheard örtük negatifleri dışarıda) taze kurulur. Yalnız okur."""
    built = get_matrix(db, gcfg)
    if built is None:
        return PredictionStat(graph_missing=True)
    graph_version, gm = built
    rows = db.execute(
        select(VoteEvent.id, VoteEvent.track_id, VoteEvent.vote, VoteEvent.created_at)
        .where(VoteEvent.user_id == user_id)
        .order_by(VoteEvent.id)
    ).all()
    events = [VoteEvt(*r) for r in rows]
    likes = db.execute(
        select(TrackLike.track_id, TrackLike.created_at).where(TrackLike.user_id == user_id)
    ).all()
    track_ids = {e.track_id for e in events}
    all_ids = track_ids | {t for t, _ in likes}
    shared = dict(
        db.execute(select(Track.id, Track.artist_id).where(Track.id.in_(all_ids))).all()
    )
    private = dict(
        db.execute(
            select(UserTrackArtist.track_id, UserTrackArtist.artist_id).where(
                UserTrackArtist.user_id == user_id, UserTrackArtist.track_id.in_(all_ids)
            )
        ).all()
    )
    artist_of = {t: shared.get(t) or private.get(t) for t in all_ids}

    first: dict[int, int] = {}
    for i, e in enumerate(events):
        first.setdefault(e.track_id, i)
    eligible = [
        i for i in sorted(first.values())
        if len(current_votes(events[:i])) >= pcfg.prediction_min_votes
    ][-rcfg.eval_prediction_max_steps:]

    steps: list[PredStep] = []
    for i in eligible:
        cur_event = events[i]
        prior = events[:i]
        now = cur_event.created_at
        current = current_votes(prior)
        voted = {e.track_id for e in prior}
        scored = score_votes(prior, now, pcfg)
        scored += implicit_positives([(t, at) for t, at in likes if at < now], voted, now, pcfg)
        pvotes = [ProfileVote(s.track_id, artist_of.get(s.track_id), s.vote, s.score, s.weight)
                  for s in scored]
        vals = sorted(e.vote for e in current)
        artist = artist_of.get(cur_event.track_id)
        pred = loo = None
        seed = False
        if artist is not None:
            counts = Counter(vals)
            pred = _predict_from(pvotes, artist, counts, gm, graph_version, db, pcfg, rcfg)
            seed = any(artist_of.get(e.track_id) == artist for e in current)
            loo = pred
            if seed:
                rest = [v for v in pvotes if v.artist_id != artist]
                loo = _predict_from(rest, artist, counts, gm, graph_version, db, pcfg, rcfg)
        steps.append(
            PredStep(cur_event.vote, pred, seed, loo, len(current), vals[(len(vals) - 1) // 2],
                     sum(vals) / len(vals))
        )
    return prediction_errors(steps, pcfg.prediction_quantile_min_votes) or PredictionStat(
        no_prediction=len(steps)
    )


def run(email: str) -> list[str]:
    cfg = get_recommend_settings()
    pcfg, gcfg = get_profile_settings(), get_graph_settings()
    with Session(make_engine()) as db:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            raise SystemExit(f"Kullanıcı yok: {email}")
        return [
            *format_report(collect(db, user.id), cfg.eval_min_sample),
            *format_diagnosis(collect_diagnosis(db, user.id), cfg.eval_min_sample),
            *format_sources(collect_sources(db, user.id), cfg.eval_min_sample),
            *format_prediction(
                collect_prediction(db, user.id, pcfg, cfg, gcfg), cfg.eval_min_sample
            ),
        ]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("email")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # Windows konsolu ↔ ve ★ yazamaz
    print("\n".join(run(args.email)))
