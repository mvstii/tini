"""Aktif öğrenme kuyruğu için DB katmanı: sanatçı belirsizliği ve awaiting olayları."""
import threading
from collections import Counter, OrderedDict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import GraphSettings, ProfileSettings, RecommendSettings
from app.graph.matrix import GraphMatrix
from app.graph.service import get_matrix
from app.models import TasteProfile, Track, UnheardEvent, UserTrackArtist, VoteEvent
from app.profile.active import empirical_cutpoints, predict_vote, uncertainty
from app.profile.scoring import VoteEvt, current_votes
from app.recommend.ppr import artist_scores

UNSET: Any = object()  # "ön yüklenmedi" işareti (None geçerli bir değerdir: profil yok)

# PPR skorları saf bir türevdir (matris + profil gövdesi + ayarlar); profil anlık görüntüsü ve
# matris değişmedikçe yeniden hesaplanmaz. Süreç içi, kullanıcı başına tek kayıt, sınırlı boyut.
_SCORE_CACHE_USERS = 8
_score_lock = threading.Lock()  # yalnız önbellek erişimi (kısa)
_compute_lock = threading.Lock()  # tek-uçuş hesap; önbellek isabeti bunu beklemez
_score_cache: OrderedDict[Any, tuple[tuple, GraphMatrix, RecommendSettings, list[float], dict]] = (
    OrderedDict()
)


def clear_score_cache() -> None:
    with _score_lock:
        _score_cache.clear()


def _cached_scores(
    gm: GraphMatrix, row: TasteProfile, rcfg: RecommendSettings
) -> tuple[list[float], dict[int, float]]:
    """(sıralı skorlar, sanatçı → skor). Anahtar: profil anlık görüntüsü, matris, ayarlar."""
    key = (row.id, row.version, row.created_at)
    if (hit := _lookup_scores(row.user_id, key, gm, rcfg)) is not None:
        return hit
    with _compute_lock:
        if (hit := _lookup_scores(row.user_id, key, gm, rcfg)) is not None:
            return hit  # beklerken başka istek hesapladı
        scores = artist_scores(gm, row.body, rcfg)
        ref = sorted(scores.values())
        with _score_lock:
            _score_cache[row.user_id] = (key, gm, rcfg, ref, scores)
            _score_cache.move_to_end(row.user_id)
            while len(_score_cache) > _SCORE_CACHE_USERS:
                _score_cache.popitem(last=False)
    return ref, scores


def _lookup_scores(
    user_id, key: tuple, gm: GraphMatrix, rcfg: RecommendSettings
) -> tuple[list[float], dict[int, float]] | None:
    with _score_lock:
        hit = _score_cache.get(user_id)
        if hit is None or hit[0] != key or hit[1] is not gm or hit[2] != rcfg:
            return None
        _score_cache.move_to_end(user_id)
        return hit[3], hit[4]


def artist_uncertainties(
    db: Session, user_id, artist_ids: set[int], pcfg: ProfileSettings, rcfg: RecommendSettings,
    gcfg: GraphSettings, profile: TasteProfile | None = UNSET,
) -> dict[int, float]:
    """Profil veya graf yoksa boş sözlük döner (hepsi 'bilinmiyor' değerini alır).
    `profile` (son anlık görüntü ya da None) verilirse yeniden okunmaz."""
    row = profile
    if row is UNSET:
        row = db.scalar(
            select(TasteProfile)
            .where(TasteProfile.user_id == user_id)
            .order_by(TasteProfile.version.desc())
            .limit(1)
        )
    built = get_matrix(db, gcfg)
    if row is None or built is None:
        return {}
    ref, scores = _cached_scores(built[1], row, rcfg)
    return {
        a: uncertainty(scores.get(a), ref, pcfg.active_unknown_uncertainty) for a in artist_ids
    }


def predicted_vote(
    db: Session, user_id, track_id: int, pcfg: ProfileSettings, rcfg: RecommendSettings,
    gcfg: GraphSettings,
) -> int | None:
    """Oy yazılmadan ÖNCE çağrılır: son profil anlık görüntüsünde bu oy yoktur. Her uç durumda
    (az oy, önceki oy, profil/graf/sanatçı/skor yok) None."""
    events = [
        VoteEvt(*r)
        for r in db.execute(
            select(VoteEvent.id, VoteEvent.track_id, VoteEvent.vote, VoteEvent.created_at).where(
                VoteEvent.user_id == user_id
            )
        )
    ]
    current = current_votes(events)  # eşik ve sayımlar: olay değil FARKLI parça, güncel oy
    total = len(current)
    prior = any(e.track_id == track_id for e in current)
    if prior or total < pcfg.prediction_min_votes:
        return None
    row = db.scalar(
        select(TasteProfile)
        .where(TasteProfile.user_id == user_id)
        .order_by(TasteProfile.version.desc())
        .limit(1)
    )
    if row is None:
        return None
    artist = db.scalar(
        select(func.coalesce(Track.artist_id, UserTrackArtist.artist_id))
        .select_from(Track)
        .outerjoin(
            UserTrackArtist,
            (UserTrackArtist.track_id == Track.id) & (UserTrackArtist.user_id == user_id),
        )
        .where(Track.id == track_id)
    )
    built = get_matrix(db, gcfg)
    if artist is None or built is None:
        return None
    ref, scores = _cached_scores(built[1], row, rcfg)
    cuts = empirical_cutpoints(
        Counter(e.vote for e in current), pcfg.prediction_cutpoints,
        pcfg.prediction_quantile_min_votes, pcfg.prediction_quantile_prior,
    )
    return predict_vote(scores.get(artist), ref, cuts)


def mark_awaiting(db: Session, user_id, served_pool: set[int], statuses) -> None:
    """Kuyrukta sunulan havuz parçaları için 'awaiting' olayı (zaten awaiting değilse)."""
    already = {s.track_id for s in statuses if s.state == "awaiting"}
    for t in sorted(served_pool - already):
        db.add(UnheardEvent(user_id=user_id, track_id=t, state="awaiting"))
    if served_pool - already:
        db.commit()
