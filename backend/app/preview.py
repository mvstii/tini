"""GET /preview: parçanın 30 sn'lik önizleme URL'si, istek anında çözülür.

URL imzalı ve süreli olduğundan hiçbir yerde saklanmaz; ses dosyası da indirilmez (istemci yayın
olarak çalar). Birincil kaynak iTunes, yedek Deezer (docs/ARCHITECTURE.md, "Kısa önizleme")."""
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import httpx
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import (
    ArtworkSettings,
    GraphSettings,
    get_artwork_settings,
    get_graph_settings,
    get_settings,
)
from app.connect import get_http
from app.deps import current_user
from app.deps import get_db as _get_db
from app.models import Artist, Track, User, UserTrackMeta
from app.ratelimit import SlidingWindowLimiter, check_media_limit, get_media_limiter
from app.sources.deezer import DeezerClient
from app.sources.http import SourceClient, SourceError
from app.sources.itunes import ITunesClient, reset_catalog_cache

router = APIRouter()
log = logging.getLogger("tini.preview")


def get_deezer(
    http: httpx.Client = Depends(get_http),
    cfg: ArtworkSettings = Depends(get_artwork_settings),
    gcfg: GraphSettings = Depends(get_graph_settings),
) -> DeezerClient:
    contact = get_settings().musicbrainz_contact or "dev"
    src = SourceClient.from_settings(
        http,
        gcfg,
        user_agent=f"Tini/0.1 ( {contact} )",
        min_interval=cfg.deezer_min_interval_seconds,
        source="deezer",
    )
    return DeezerClient(src, cfg.deezer_base_url)


@lru_cache
def get_itunes_limiter() -> SlidingWindowLimiter:
    """Tüm kullanıcılar için ortak iTunes sınırı (dakikada `itunes_per_minute`)."""
    return SlidingWindowLimiter(ArtworkSettings().itunes_per_minute, 60.0)


def get_itunes(
    http: httpx.Client = Depends(get_http),
    cfg: ArtworkSettings = Depends(get_artwork_settings),
    gcfg: GraphSettings = Depends(get_graph_settings),
    limiter: SlidingWindowLimiter = Depends(get_itunes_limiter),
) -> ITunesClient:
    # Yeniden deneme yok (limiter'a 1 vuruş = Apple'a 1 istek); UA nötr: iletişim bilgisi gitmez.
    src = SourceClient.from_settings(
        http,
        gcfg.model_copy(update={"http_max_retries": 0}),
        user_agent="Tini/0.1",
        min_interval=0.0,
        source="itunes",
    )
    return ITunesClient(
        src,
        cfg.itunes_base_url,
        cfg.itunes_country,
        gate=lambda: _itunes_acquire(limiter),
        cache_hours=cfg.itunes_catalog_cache_hours,
        cache_max=cfg.itunes_catalog_cache_max,
        miss_minutes=cfg.itunes_catalog_miss_minutes,
    )


def get_itunes_fetcher(
    itunes: ITunesClient = Depends(get_itunes),
) -> Callable[[str | None, str | None], tuple[str, str] | None]:
    return itunes.track_preview



# Süreç içi durum (tek işlemli MVP). Yalnız iTunes sonucu ve gerçek "bulunamadı" saklanır.
_clock: Callable[[], float] = time.monotonic
_cache: OrderedDict[tuple[str, int | None], tuple[float, tuple[str, str] | None]] = OrderedDict()
_cache_lock = threading.Lock()
_deezer_blocked_until = 0.0
_block_lock = threading.Lock()
_itunes_lock = threading.Lock()


def reset_state() -> None:
    """Test izolasyonu: önbellek ve Deezer blokunu sıfırlar."""
    global _deezer_blocked_until
    with _cache_lock:
        _cache.clear()
    with _block_lock:
        _deezer_blocked_until = 0.0
    reset_catalog_cache()


def _cache_get(key: tuple[str, int | None]) -> tuple[bool, tuple[str, str] | None]:
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return False, None
        if entry[0] <= _clock():
            del _cache[key]
            return False, None
        return True, entry[1]


def _cache_put(
    key: tuple[str, int | None],
    value: tuple[str, str] | None,
    ttl: timedelta,
    cfg: ArtworkSettings,
) -> None:
    with _cache_lock:
        _cache.pop(key, None)
        _cache[key] = (_clock() + ttl.total_seconds(), value)
        while len(_cache) > cfg.preview_cache_max:
            _cache.popitem(last=False)


def _itunes_acquire(limiter: SlidingWindowLimiter) -> bool:
    """Genel iTunes sınırından hak ayırır; denetim + vuruş tek kilit altında."""
    with _itunes_lock:
        if limiter.retry_after("itunes") is not None:
            return False
        limiter.hit("itunes")
        return True


def _deezer_blocked() -> bool:
    with _block_lock:
        return _clock() < _deezer_blocked_until


def _maybe_block_deezer(msg: str, cfg: ArtworkSettings) -> None:
    global _deezer_blocked_until
    if "HTTP 403" in msg or "HTTP 503" in msg:
        with _block_lock:
            _deezer_blocked_until = _clock() + cfg.deezer_block_minutes * 60


def get_preview_fetcher(
    deezer: DeezerClient = Depends(get_deezer),
) -> Callable[[str | None, str | None], tuple[str, str] | None]:
    return deezer.track_preview


def get_preview_by_id(
    deezer: DeezerClient = Depends(get_deezer),
) -> Callable[[int], tuple[str, str] | None]:
    return deezer.track_preview_by_id


@router.get("/preview")
def preview(
    artist_id: int | None = None,
    track_id: int | None = None,
    deezer_id: int | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(_get_db),
    fetch: Callable[[str | None, str | None], tuple[str, str] | None] = Depends(
        get_preview_fetcher
    ),
    by_id: Callable[[int], tuple[str, str] | None] = Depends(get_preview_by_id),
    itunes: Callable[[str | None, str | None], tuple[str, str] | None] = Depends(
        get_itunes_fetcher
    ),
    itunes_limiter: SlidingWindowLimiter = Depends(get_itunes_limiter),
    cfg: ArtworkSettings = Depends(get_artwork_settings),
    limiter: SlidingWindowLimiter = Depends(get_media_limiter),
) -> dict:
    """Zincir: önbellek -> iTunes (sanatçı+başlık) -> Deezer (ISRC/sanatçı); yoksa `url` null."""
    check_media_limit(user.id, limiter)
    empty = {"url": None, "title": None}
    if not cfg.preview_enabled:
        return empty
    if deezer_id is not None:  # yeni çıkan parça: Deezer kimliğiyle doğrudan
        try:
            found = by_id(deezer_id)
        except SourceError as e:
            log.warning("preview deezer_id kaynak hatası: %s", e)
            return empty
        return {"url": found[0], "title": found[1]} if found else empty
    isrc = db.scalar(select(Track.isrc).where(Track.id == track_id)) if track_id else None
    name = db.scalar(select(Artist.name).where(Artist.id == artist_id)) if artist_id else None
    if not name and track_id:  # sanatçı kimliği verilmediyse parçanın sanatçısından
        name = db.scalar(
            select(Artist.name)
            .join(Track, Track.artist_id == Artist.id)
            .where(Track.id == track_id)
        )
    meta = (
        db.execute(
            select(UserTrackMeta.title, UserTrackMeta.artist_names).where(
                UserTrackMeta.user_id == user.id,
                UserTrackMeta.track_id == track_id,
                UserTrackMeta.expires_at > datetime.now(UTC),
            )
        ).first()
        if track_id
        else None
    )
    title = meta.title if meta else None
    if not name and meta and meta.artist_names:  # Spotify parçalarında Track.artist_id boştur
        name = meta.artist_names[0]
    if not isrc and not name:
        log.info("preview kimlik yok track=%s artist=%s", track_id, artist_id)
        return empty
    key = ("t", track_id) if track_id else ("a", artist_id)
    hit, cached = _cache_get(key)
    if hit:
        return {"url": cached[0], "title": cached[1]} if cached else empty
    genuine_miss = True  # her kaynak temiz yanıtla "yok" dediyse önbelleğe "bulunamadı" yazılır
    if name and title:
        if _itunes_acquire(itunes_limiter):
            try:
                found = itunes(name, title)
            except SourceError as e:
                log.warning("preview kaynak=itunes track=%s hata: %s", track_id, e)
                genuine_miss = False
            else:
                if found:
                    _cache_put(key, found, timedelta(hours=cfg.preview_cache_hours), cfg)
                    return {"url": found[0], "title": found[1]}
        else:
            log.info("preview kaynak=itunes atlandı (genel sınır) track=%s", track_id)
            genuine_miss = False
    else:
        genuine_miss = False
    if _deezer_blocked():
        log.info("preview kaynak=deezer atlandı (blok) track=%s", track_id)
        genuine_miss = False
    else:
        try:
            found = fetch(isrc, name)
        except SourceError as e:
            log.warning("preview kaynak=deezer track=%s hata: %s", track_id, e)
            _maybe_block_deezer(str(e), cfg)
            genuine_miss = False
        else:
            if found:  # Deezer URL'si imzalı ve süreli: önbelleğe girmez
                return {"url": found[0], "title": found[1]}
    if genuine_miss:
        _cache_put(key, None, timedelta(minutes=cfg.preview_miss_minutes), cfg)
    log.info("preview bulunamadı track=%s artist=%s", track_id, bool(name))
    return empty
