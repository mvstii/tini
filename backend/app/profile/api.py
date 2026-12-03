"""POST /votes, GET /votes/current. Oy silinmez; değişiklik yeni olaydır."""
import logging
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.catalog.tags import load_genre_pairs, load_genres
from app.config import (
    GraphSettings,
    ProfileSettings,
    RecommendSettings,
    get_graph_settings,
    get_profile_settings,
    get_recommend_settings,
)
from app.connect import get_http
from app.deps import current_user, get_db
from app.graph.auto import after_vote
from app.jobs.worker import get_worker
from app.models import (
    GeneratedList,
    ListenLater,
    ListItem,
    TasteProfile,
    Track,
    TrackLike,
    UnheardEvent,
    User,
    UserTrackLink,
    UserTrackMeta,
    VoteEvent,
)
from app.profile.active import diversify, order_active, order_unresolved
from app.profile.active_service import artist_uncertainties, mark_awaiting, predicted_vote
from app.profile.modes import name_clusters
from app.profile.queue import pick_versions
from app.profile.refill import maybe_refill
from app.profile.sampled_queue import sampled_items
from app.profile.scoring import VoteEvt, score_votes
from app.profile.service import load_vote_view, rebuild_profile, unheard_statuses
from app.profile.song_keys import remember_songs
from app.profile.suggest import (
    _latest_profile,
    connected_adapter,
    ready_suggestions,
    suggest_items,
)
from app.profile.track_artists import merge_track_artists, track_artist_parts
from app.profile.unheard import next_state
from app.timing import Stages

log = logging.getLogger(__name__)
router = APIRouter(prefix="/votes")
profile_router = APIRouter(prefix="/profile")


# Kuyruk kartının kaynağı (kalite koruması ölçümü). Bilinmeyen değer NULL olur, reddedilmez.
CARD_SOURCES = frozenset({"library", "suggested", "probe", "joker"})


def _card_source(raw: str | None) -> str | None:
    return raw if raw in CARD_SOURCES else None


class VoteIn(BaseModel):
    track: int
    vote: int = Field(ge=1, le=6)
    source: str | None = Field(default=None, max_length=32)
    client_event_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )


class UnheardIn(BaseModel):
    track: int
    source: str | None = Field(default=None, max_length=32)
    client_event_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )


def _existing_vote(db: Session, user_id, client_event_id: str | None) -> VoteEvent | None:
    if client_event_id is None:
        return None
    return db.scalar(
        select(VoteEvent).where(
            VoteEvent.user_id == user_id, VoteEvent.client_event_id == client_event_id
        )
    )


def _existing_unheard(db: Session, user_id, client_event_id: str | None) -> UnheardEvent | None:
    if client_event_id is None:
        return None
    return db.scalar(
        select(UnheardEvent).where(
            UnheardEvent.user_id == user_id, UnheardEvent.client_event_id == client_event_id
        )
    )


def _vote_replay(ev: VoteEvent, cfg: ProfileSettings) -> dict:
    return {
        "id": ev.id, "track": ev.track_id, "vote": ev.vote, "predicted": None,
        "prediction_algo_version": cfg.prediction_algo_version,
    }


def _unheard_body(db: Session, user_id, ev: UnheardEvent, cfg: ProfileSettings) -> dict:
    status = next(
        (s for s in unheard_statuses(db, user_id, cfg) if s.track_id == ev.track_id), None
    )
    return {
        "id": ev.id,
        "track": ev.track_id,
        "state": status.state if status else ev.state,
        "presentations": status.presentations if status else 0,
    }


def _events(db: Session, user_id) -> list[VoteEvt]:
    rows = db.execute(
        select(VoteEvent.id, VoteEvent.track_id, VoteEvent.vote, VoteEvent.created_at).where(
            VoteEvent.user_id == user_id
        )
    ).all()
    return [VoteEvt(*r) for r in rows]


def _presented(db: Session, user_id, track_id: int, gcfg: GraphSettings) -> bool:
    """D3: omurga açıkken kullanıcıya sunulmuş (kendi `UserTrackMeta` kaydı olan) parça oylanır."""
    if not gcfg.backbone_enabled:
        return False
    return db.scalar(
        select(UserTrackMeta.track_id)
        .where(UserTrackMeta.user_id == user_id, UserTrackMeta.track_id == track_id)
        .limit(1)
    ) is not None


@router.post("", status_code=201)
def cast_vote(
    body: VoteIn,
    response: Response,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    gcfg: GraphSettings = Depends(get_graph_settings),
    cfg: ProfileSettings = Depends(get_profile_settings),
    rcfg: RecommendSettings = Depends(get_recommend_settings),
) -> dict:
    owned = db.scalar(
        select(UserTrackLink.id)
        .where(UserTrackLink.user_id == user.id, UserTrackLink.track_id == body.track)
        .limit(1)
    )
    if owned is None:
        # Kütüphane dışı ama kullanıcıya üretilmiş bir listedeki öneri de oylanabilir.
        owned = db.scalar(
            select(ListItem.list_id)
            .join(GeneratedList, GeneratedList.id == ListItem.list_id)
            .where(GeneratedList.user_id == user.id, ListItem.track_id == body.track)
            .limit(1)
        )
    if owned is None and not _presented(db, user.id, body.track, gcfg):
        raise HTTPException(404, "Parça kütüphanede ya da listelerinde yok")
    dup = _existing_vote(db, user.id, body.client_event_id)
    if dup is not None:
        response.status_code = 200
        return _vote_replay(dup, cfg)
    predicted = None
    try:  # tahmin oy yazımından ÖNCE; hata oyu bozmaz (savepoint: DB hatası oturumu bozmaz)
        with db.begin_nested():
            predicted = predicted_vote(db, user.id, body.track, cfg, rcfg, gcfg)
    except Exception:
        log.exception("tahmin hesaplanamadı")
        predicted = None
    ev = VoteEvent(
        user_id=user.id, track_id=body.track, vote=body.vote, source=_card_source(body.source),
        client_event_id=body.client_event_id,
    )
    db.add(ev)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        dup = _existing_vote(db, user.id, body.client_event_id)
        if dup is None:
            raise
        response.status_code = 200
        return _vote_replay(dup, cfg)
    # Meta TTL ile silinebilir; oyun şarkı özeti oy anında kalıcılaşır (queue'dan bağımsız).
    meta = db.execute(
        select(UserTrackMeta.title, UserTrackMeta.artist_names).where(
            UserTrackMeta.user_id == user.id, UserTrackMeta.track_id == body.track
        )
    ).all()
    remember_songs(db, user.id, meta, cfg.queue_version_markers)
    if gcfg.auto_expand:
        artist_id = db.scalar(select(Track.artist_id).where(Track.id == body.track))
        get_worker().submit(("after_vote", artist_id), after_vote, body.track)
    maybe_refill(db, user, datetime.now(UTC), cfg)
    return {
        "id": ev.id, "track": ev.track_id, "vote": ev.vote, "predicted": predicted,
        "prediction_algo_version": cfg.prediction_algo_version,
    }


@router.post("/unheard", status_code=201)
def mark_unheard(
    body: UnheardIn,
    response: Response,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cfg: ProfileSettings = Depends(get_profile_settings),
    gcfg: GraphSettings = Depends(get_graph_settings),
) -> dict:
    """Sola kaydırma: "bu parçayı dinlemedim". Yeni bir Unheard olayı yazılır (silinmez)."""
    owned = db.scalar(
        select(UserTrackLink.id)
        .where(UserTrackLink.user_id == user.id, UserTrackLink.track_id == body.track)
        .limit(1)
    )
    if owned is None:
        owned = db.scalar(  # kuyruğa karışan öneri parçası
            select(ListItem.list_id)
            .join(GeneratedList, GeneratedList.id == ListItem.list_id)
            .where(GeneratedList.user_id == user.id, ListItem.track_id == body.track)
            .limit(1)
        )
    if owned is None and not _presented(db, user.id, body.track, gcfg):
        raise HTTPException(404, "Parça kütüphanede ya da listelerinde yok")
    dup = _existing_unheard(db, user.id, body.client_event_id)
    if dup is not None:
        response.status_code = 200
        return _unheard_body(db, user.id, dup, cfg)
    prior = db.scalar(
        select(func.count())
        .select_from(UnheardEvent)
        .where(UnheardEvent.user_id == user.id, UnheardEvent.track_id == body.track)
    )
    ev = UnheardEvent(
        user_id=user.id, track_id=body.track, state=next_state(prior),
        source=_card_source(body.source), client_event_id=body.client_event_id,
    )
    db.add(ev)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        dup = _existing_unheard(db, user.id, body.client_event_id)
        if dup is None:
            raise
        response.status_code = 200
        return _unheard_body(db, user.id, dup, cfg)
    return _unheard_body(db, user.id, ev, cfg)


@router.get("/queue")
def queue(
    request: Request,
    seed: int = 0,
    limit: int | None = None,
    recent: list[int] = Query(default=[]),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    http: httpx.Client = Depends(get_http),
    cfg: ProfileSettings = Depends(get_profile_settings),
    rcfg: RecommendSettings = Depends(get_recommend_settings),
    gcfg: GraphSettings = Depends(get_graph_settings),
) -> dict:
    """Oylanacak parçalar. Başlık/sanatçı kullanıcıya özel önbellekten gelir; süresi dolmuş
    önbellekli parçalar atlanır ve `stale` ile sayılır (istemci kütüphaneyi yeniden aktarır)."""
    st = request.state.stages = Stages()
    if len(recent) > cfg.queue_recent_max:
        raise HTTPException(422, f"recent en çok {cfg.queue_recent_max} kimlik içerebilir")
    # `recent`: istemcide zaten olan parçalar (son oylar, bekleyen kartlar; eskiden yeniye).
    recent_set = set(recent)
    size = min(limit or cfg.queue_size, cfg.queue_max_size)
    voted = select(VoteEvent.track_id).where(VoteEvent.user_id == user.id)
    later_ids = select(ListenLater.track_id).where(ListenLater.user_id == user.id)
    rows = db.execute(
        select(
            Track.id, Track.artist_id, UserTrackMeta.title, UserTrackMeta.artist_names,
            UserTrackMeta.expires_at, UserTrackMeta.image_url,
        )
        .join(UserTrackLink, UserTrackLink.track_id == Track.id)
        .outerjoin(
            UserTrackMeta,
            (UserTrackMeta.track_id == Track.id) & (UserTrackMeta.user_id == user.id),
        )
        .where(
            UserTrackLink.user_id == user.id,
            Track.id.not_in(voted),
            Track.id.not_in(later_ids),
        )
        .ext(distinct_on(Track.id))
        .order_by(Track.id)
    ).all()
    now = datetime.now(UTC)
    fresh = {r[0]: r for r in rows if r[4] is not None and r[4] > now}
    # Oy olayları istek başına bir kez okunur; türevleri (kimlikler, son oy, güncel oy) buradan.
    votes = load_vote_view(db, user.id)
    statuses = unheard_statuses(db, user.id, cfg, votes.last_at)
    expired = {s.track_id for s in statuses if s.state == "expired"}
    pool = {s.track_id for s in statuses} - expired
    # Yalnızca önbelleği dolmuş parçalar "eski" sayılır (yenileme bunları düzeltir); havuzda
    # süresi dolmuş parçalar kütüphane yenilemesiyle geri gelmez, sayılmaz.
    stale = sum(1 for r in rows if r[0] not in fresh and r[0] not in expired)
    fresh = {t: r for t, r in fresh.items() if t not in expired and t not in recent_set}
    # Oylananların ve istemcide bekleyen kartların başlıkları: aynı şarkının başka sürümü elenir.
    voted_meta = db.execute(
        select(UserTrackMeta.title, UserTrackMeta.artist_names).where(
            UserTrackMeta.user_id == user.id,
            or_(UserTrackMeta.track_id.in_(voted), UserTrackMeta.track_id.in_(recent_set)),
        )
    ).all()
    seen_hashes = remember_songs(db, user.id, voted_meta, cfg.queue_version_markers)
    keep = pick_versions(
        [(t, r[2], r[3]) for t, r in fresh.items()], voted_meta, pool, cfg.queue_version_markers,
        seen_hashes,
    )
    # Sanatçı: paylaşılan `track.artist_id`, yoksa kullanıcıya özel bağ (profille aynı kural).
    # Oylanan, kuyruğa girecek ve istemcideki parçalar tek sorguda çözülür.
    shared_artists, private_artists = track_artist_parts(
        db, user.id, votes.track_ids | set(keep) | recent_set
    )
    art = merge_track_artists(shared_artists, private_artists)
    voted_artists = {art[t] for t in votes.track_ids if t in art}
    fresh = {t: (r[0], art.get(t), *r[2:]) for t, r in fresh.items() if t in keep}
    cands = [(r[0], r[1]) for r in fresh.values() if r[1] is not None]
    unresolved = [t for t, r in fresh.items() if r[1] is None]
    st.lap("candidates")
    profile = _latest_profile(db, user.id)
    unc = artist_uncertainties(db, user.id, {a for _, a in cands}, cfg, rcfg, gcfg, profile)
    st.lap("uncertainty")
    sampled = cfg.queue_sampler_enabled
    # queue-8: kütüphane sırasına tohumlu gürültü (tazelik); queue-7 saf puan sırasında kalır.
    order = order_active(
        cands, unc, pool & set(fresh), voted_artists, seed, cfg,
        tau=cfg.queue_gumbel_tau if sampled else 0.0,
    )
    artist_of = dict(cands)
    prior = [art[t] for t in recent if art.get(t) is not None]
    if sampled:
        # queue-8: dört kaynaktan birleşik havuz + rerank (profile/sampled_queue.py).
        items, ready_total = sampled_items(
            db, user, http, now, size=size, seed=seed, fresh=fresh,
            library=order + order_unresolved(unresolved, pool, seed), expired=expired,
            recent_set=recent_set, prior=prior, voted_meta=voted_meta, cfg=cfg, rcfg=rcfg,
            gcfg=gcfg, votes=votes, shared_artists=shared_artists, profile=profile,
        )
        st.lap("rank")
    else:
        order = diversify(
            order, artist_of,
            load_genres(db, set(artist_of.values()) | set(prior)), pool & set(fresh), seed, cfg,
            size, prior,
        )
        order = (order + order_unresolved(unresolved, pool, seed))[:size]
        st.lap("rank")
        items = [
            {"track": t, "title": fresh[t][2], "artists": fresh[t][3], "image": fresh[t][5]}
            for t in order
        ]
        ready_total = None
    if sampled:
        pass  # öneri karışımı sampled_items içinde yapıldı
    elif len(fresh) < cfg.queue_suggest_threshold and cfg.fast_queue_enabled:
        # Hızlı yol: yalnızca hazır öneriler okunur; eksik tampon arka planda doldurulur.
        extra, ready_total = ready_suggestions(
            db, user, now, size - len(items),
            set(fresh) | expired | recent_set | set(db.scalars(later_ids)),
        )
        items += extra
    elif len(fresh) < cfg.queue_suggest_threshold:
        # Kütüphane tükeniyor: öneri motorundan sürekli yeni parça karışır.
        items += suggest_items(
            db, user, lambda: connected_adapter(db, user, http), now, size - len(items),
            set(fresh) | expired | recent_set | set(db.scalars(later_ids)), cfg, rcfg, gcfg,
        )
    st.lap("suggest")
    maybe_refill(db, user, now, cfg, ready_total, profile=profile, vote_times=votes.times)
    mark_awaiting(db, user.id, pool & {i["track"] for i in items}, statuses)
    shown = [i["track"] for i in items]
    liked = set(
        db.scalars(
            select(TrackLike.track_id).where(
                TrackLike.user_id == user.id, TrackLike.track_id.in_(shown)
            )
        )
    )
    items = [{**i, "liked": i["track"] in liked} for i in items]
    # İstek günlüğü: yalnız sayılar (kimlik ve başlık yazılmaz).
    request.state.log_extra = {
        "items": len(items), "remaining": len(fresh), "stale": stale, "recent": len(recent),
    }
    return {
        "algo_version": cfg.queue_sampler_algo_version if sampled else cfg.queue_algo_version,
        "remaining": len(fresh),
        "stale": stale,
        "items": items,
    }


@router.get("/history")
def history(
    limit: int = 50,
    offset: int = 0,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    http: httpx.Client = Depends(get_http),
) -> dict:
    """Parça başına güncel oy (son olay), yeniden eskiye. Başlık/kapak kullanıcıya özel TTL
    önbelleğinden gelir; süresi dolmuş ya da silinmiş olanlar bağlı servisten yenilenir
    (istek başına en çok `_REFRESH_MAX` çağrı; servis yoksa başlık null kalır)."""
    from app.tracks import track_cards

    latest = (
        select(VoteEvent.track_id, VoteEvent.vote, VoteEvent.created_at)
        .where(VoteEvent.user_id == user.id)
        .ext(distinct_on(VoteEvent.track_id))
        .order_by(VoteEvent.track_id, VoteEvent.id.desc())
        .subquery()
    )
    total = db.scalar(select(func.count()).select_from(latest))
    rows = db.execute(
        select(latest.c.track_id, latest.c.vote, latest.c.created_at)
        .order_by(latest.c.created_at.desc(), latest.c.track_id)
        .limit(min(max(limit, 1), 200))
        .offset(max(offset, 0))
    ).all()
    cards = track_cards(db, user, [r[0] for r in rows], http)
    return {
        "total": total,
        "items": [
            {"track": t, "vote": v, "voted_at": at.isoformat(), "title": cards[t]["title"],
             "artists": cards[t]["artists"], "image": cards[t]["image"]}
            for t, v, at in rows
        ],
    }


@router.get("/current")
def current(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cfg: ProfileSettings = Depends(get_profile_settings),
) -> dict:
    scored = score_votes(_events(db, user.id), datetime.now(UTC), cfg)
    return {
        "algo_version": cfg.profile_algo_version,
        "votes": [
            {"track": s.track_id, "vote": s.vote, "score": round(s.score, 6),
             "weight": round(s.weight, 6)}
            for s in scored
        ],
    }


def _out(row: TasteProfile, db: Session | None = None) -> dict:
    out = {"version": row.version, "created_at": row.created_at.isoformat(), **row.body}
    if db is not None:
        # Mod adları okuma anında güncel tür etiketlerinden türetilir (gövde değişmez).
        clusters = out.get("clusters", [])
        ids = {a["artist_id"] for c in clusters for a in c["artists"]}
        names = name_clusters(clusters, load_genre_pairs(db, ids) if ids else {})
        out["clusters"] = [
            {**c, "name": n["name"], "tags": n["tags"]}
            for c, n in zip(clusters, names, strict=True)
        ]
    return out


@profile_router.post("/rebuild", status_code=201)
def rebuild(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    cfg: ProfileSettings = Depends(get_profile_settings),
    graph_cfg: GraphSettings = Depends(get_graph_settings),
) -> dict:
    return _out(rebuild_profile(db, user.id, datetime.now(UTC), cfg, graph_cfg), db)


@profile_router.get("")
def latest(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = db.scalar(
        select(TasteProfile)
        .where(TasteProfile.user_id == user.id)
        .order_by(TasteProfile.version.desc())
        .limit(1)
    )
    if row is None:
        raise HTTPException(404, "Henüz profil üretilmedi")
    return _out(row, db)
