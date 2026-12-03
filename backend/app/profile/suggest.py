"""Oylama kuyruğuna öneri motoru karışımı: profil -> liste -> oylanmamış öneri parçaları.

Başlık/kapak servisten çözülür ve yalnızca kullanıcıya özel TTL önbelleğine (UserTrackMeta)
yazılır; kütüphane bağlantısı (UserTrackLink) yazılmaz.
"""
import logging
import time
from collections import Counter
from datetime import datetime, timedelta

import httpx
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import (
    GraphSettings,
    ProfileSettings,
    RecommendSettings,
    get_profile_settings,
    get_settings,
)
from app.models import (
    GeneratedList,
    ListItem,
    ServiceConnection,
    TasteProfile,
    Track,
    User,
    UserTrackMeta,
    VoteEvent,
)
from app.profile.probe import blocked_ids, card_misses, resolve_seed_cards
from app.profile.service import rebuild_profile
from app.recommend.service import ListBusy, NoGraph, NoProfile, generate_list

log = logging.getLogger("tini.refill")


def connected_adapter(db: Session, user: User, http: httpx.Client):
    """Kullanıcının bağlı servisinin adaptörü; bağlı servis yoksa ya da jeton alınamazsa None."""
    from app.library import ADAPTERS
    from app.recommend.api import _service_adapter

    for service in db.scalars(
        select(ServiceConnection.service).where(ServiceConnection.user_id == user.id)
    ):
        if service in ADAPTERS:
            try:
                return _service_adapter(db, user, service, http)
            except HTTPException:
                return None
    return None


def _latest_profile(db: Session, user_id) -> TasteProfile | None:
    return db.scalar(
        select(TasteProfile)
        .where(TasteProfile.user_id == user_id)
        .order_by(TasteProfile.version.desc())
        .limit(1)
    )


def _latest_list(db: Session, user_id) -> GeneratedList | None:
    return db.scalar(
        select(GeneratedList)
        .where(GeneratedList.user_id == user_id, GeneratedList.kind == "main")
        .order_by(GeneratedList.id.desc())
        .limit(1)
    )


def _candidates(db: Session, user_id, lst: GeneratedList | None, exclude: set[int]):
    if lst is None:
        return []
    voted = select(VoteEvent.track_id).where(VoteEvent.user_id == user_id)
    items = db.scalars(
        select(ListItem)
        .where(
            ListItem.list_id == lst.id,
            ListItem.track_id.is_not(None),
            ListItem.track_id.not_in(voted),
        )
        .order_by(ListItem.position)
    ).all()
    return [i for i in items if i.track_id not in exclude]


def _unusable_artists(db: Session, user_id, unusable: set[int]) -> set[int]:
    """Ana listelerde engelli ya da kartı bulunamamış (oylanmamış) adayların sanatçıları."""
    if not unusable:
        return set()
    voted = select(VoteEvent.track_id).where(VoteEvent.user_id == user_id)
    return set(db.scalars(
        select(ListItem.artist_id)
        .join(GeneratedList, GeneratedList.id == ListItem.list_id)
        .where(
            GeneratedList.user_id == user_id, GeneratedList.kind == "main",
            ListItem.track_id.in_(unusable), ListItem.track_id.not_in(voted),
        )
    ))


def _may_regenerate(
    db: Session, lst: GeneratedList, skipped: int, now: datetime, cfg: ProfileSettings
) -> bool:
    """Son liste zaten dışlamalı bir yenilemeyse: en sık `list_regen_min_seconds`; aynı sayıda
    dışlamayla boş çıkmışsa yeniden üretmek aynı boş listeyi yığar."""
    before = lst.params.get("skipped_artists")
    if before is None:
        return True
    if now - lst.created_at < timedelta(seconds=cfg.list_regen_min_seconds):
        return False
    return before != skipped or db.scalar(
        select(ListItem.position)
        .where(ListItem.list_id == lst.id, ListItem.track_id.is_not(None))
        .limit(1)
    ) is not None


def ensure_fresh_list(
    db: Session, user: User, now: datetime, exclude: set[int], cfg: ProfileSettings,
    rcfg: RecommendSettings, gcfg: GraphSettings,
) -> list[ListItem]:
    """Yeni oylar profile yansır; liste profilden eskiyse ya da kullanılabilir adayı kalmadıysa
    yeniden üretilir. İkinci durumda kullanılamayan adayların sanatçıları dışlanır."""
    profile = _latest_profile(db, user.id)
    if profile is None:
        return []
    new_votes = db.scalar(
        select(func.count()).select_from(VoteEvent).where(
            VoteEvent.user_id == user.id, VoteEvent.created_at > profile.created_at
        )
    )
    if new_votes >= cfg.queue_rebuild_after_votes:
        profile = rebuild_profile(db, user.id, now, cfg, gcfg)
    blocked = blocked_ids(db, user.id, cfg)
    exclude = exclude | blocked
    lst = _latest_list(db, user.id)
    cands = _candidates(db, user.id, lst, exclude)
    skip: set[int] = set()
    if lst is not None and lst.profile_version >= profile.version:
        misses = card_misses.active(user.id, now)
        if any(c.track_id not in misses for c in cands) or (
            cands and _fresh_metas(db, user.id, [c.track_id for c in cands], now)
        ):
            return cands
        skip = _unusable_artists(db, user.id, blocked | misses)
        if skip and not _may_regenerate(db, lst, len(skip), now, cfg):
            return cands
    try:
        lst = generate_list(db, user.id, now, rcfg, cfg, gcfg, skip_artists=skip)
    except (NoProfile, NoGraph):
        return []
    except ListBusy:
        return cands  # eski listenin adaylarıyla devam
    return _candidates(db, user.id, lst, exclude)


def _fresh_metas(db: Session, user_id, ids: list[int], now: datetime) -> dict[int, UserTrackMeta]:
    return {
        m.track_id: m
        for m in db.scalars(
            select(UserTrackMeta).where(
                UserTrackMeta.user_id == user_id,
                UserTrackMeta.track_id.in_(ids),
                UserTrackMeta.expires_at > now,
            )
        )
    }


def _item(it: ListItem, meta: UserTrackMeta, names: dict) -> dict:
    from app.recommend.api import _reason

    return {
        "track": it.track_id, "title": meta.title, "artists": meta.artist_names,
        "image": meta.image_url, "source": "suggested",
        "reasons": [_reason(r, names) for r in it.reasons],
    }


def _names_for(db: Session, cands: list[ListItem]) -> dict:
    from app.recommend.api import _names

    return _names(
        db, {i.artist_id for i in cands} | {r["seed_id"] for i in cands for r in i.reasons}
    )


def _ready(db: Session, user_id, now: datetime, exclude: set[int]):
    """Hazır öneriler: son ana listede, oylanmamış, kullanıcıya özel meta kaydı süresi dolmamış."""
    cands = _candidates(db, user_id, _latest_list(db, user_id), exclude)
    metas = _fresh_metas(db, user_id, [i.track_id for i in cands], now) if cands else {}
    return [i for i in cands if i.track_id in metas], metas


def ready_count(
    db: Session, user_id, now: datetime, exclude: set[int] | None = None,
    cfg: ProfileSettings | None = None,
) -> int:
    if exclude is None:
        exclude = blocked_ids(db, user_id, cfg or get_profile_settings())
    return len(_ready(db, user_id, now, exclude)[0])


def ready_suggestions(
    db: Session, user: User, now: datetime, need: int, exclude: set[int]
) -> tuple[list[dict], int]:
    """Salt okuma: (en çok `need` hazır öneri öğesi, toplam hazır sayısı). Servis çağrısı,
    liste üretimi ve profil yenilemesi yapmaz (hızlı yol)."""
    ready, metas = _ready(db, user.id, now, exclude)
    take = ready[: max(need, 0)]
    if not take:
        return [], len(ready)
    names = _names_for(db, take)
    return [_item(i, metas[i.track_id], names) for i in take], len(ready)


def suggest_items(
    db: Session, user: User, adapter, now: datetime, need: int, exclude: set[int],
    cfg: ProfileSettings, rcfg: RecommendSettings, gcfg: GraphSettings,
) -> list[dict]:
    """En çok `need` öneri öğesi: {track, title, artists, image, reasons, source}.

    `adapter` çağrılabilirdir (tembel): yalnızca önbellekte olmayan parça için çağrılır."""
    cands = ensure_fresh_list(db, user, now, exclude, cfg, rcfg, gcfg)
    if not cands or need <= 0:
        return []
    metas = _fresh_metas(db, user.id, [i.track_id for i in cands], now)
    misses = card_misses.active(user.id, now)
    cands = [i for i in cands if i.track_id in metas or i.track_id not in misses][: need * 3]
    if not cands:
        return []
    names = _names_for(db, cands)
    isrcs = dict(
        db.execute(select(Track.id, Track.isrc).where(Track.id.in_([i.track_id for i in cands])))
        .all()
    )
    ttl = timedelta(seconds=get_settings().spotify_cache_ttl_seconds)
    svc, calls, out = None, 0, []
    for it in cands:
        meta = metas.get(it.track_id)
        if meta is None and calls < cfg.queue_suggest_batch:
            svc = svc or adapter()
            if svc is None:
                break
            calls += 1
            try:
                card = svc.find_card(isrcs.get(it.track_id), names.get(it.artist_id) or "")
            except (httpx.HTTPError, PermissionError):
                break  # 429/ağ hatası: kalanlar sonraki istekte denenir
            if card is None:
                card_misses.add(user.id, it.track_id, now, cfg)
                continue
            meta = db.merge(UserTrackMeta(
                user_id=user.id, track_id=it.track_id, title=card.title,
                artist_names=list(card.artist_names), image_url=card.image_url,
                fetched_at=now, expires_at=now + ttl,
            ))
        if meta is None:
            continue
        out.append(_item(it, meta, names))
        if len(out) >= need:
            break
    db.commit()
    return out


def refill_buffer(
    db: Session, user: User, adapter, now: datetime, cfg: ProfileSettings,
    rcfg: RecommendSettings, gcfg: GraphSettings,
) -> bool:
    """Arka plan doldurucusu (hızlı yol): önce ucuz sonda/joker kartlarını çözüp commit eder,
    sonra süresi dolmak üzere olan meta kayıtlarını tazeler, en son profil/listeyi güncelleyip
    hazır öneri sayısını `buffer_target`'a çıkarır (liste üretimi uzun sürebilir).

    `adapter` tembel çağrılabilirdir. Servis hatasında (429/5xx/ağ) sessizce keser; hazır
    kayıtlara dokunulmaz. False dönerse çağıran bir süre geri çekilir."""
    ttl = timedelta(seconds=get_settings().spotify_cache_ttl_seconds)
    box: list = []

    def service():
        if not box:
            box.append(adapter())
        return box[0]

    started = time.perf_counter()
    stats: Counter = Counter()
    done = False
    try:
        stats["blocked"] = len(blocked_ids(db, user.id, cfg))
        ok = True
        if cfg.queue_sampler_enabled:
            # PR-6: sonda/joker kartları (omurga) önceden çözülür; kuyruk istek anında servis
            # çağırmaz.
            ok = resolve_seed_cards(
                db, user.id, service, now, cfg, rcfg, max(cfg.refill_batch // 2, 1),
                user.id.int % 10007, stats,
            )
            db.commit()
        if ok:
            ok = _refresh_metas(db, user, service, now, ttl, cfg, stats)
            db.commit()
        ok = _fill_neighborhood(db, user, service, now, ttl, cfg, rcfg, gcfg, ok, stats)
        db.commit()
        done = ok
        return ok
    finally:
        # Tur başına tek sayaç satırı; yalnız sayılar (kimlik ve başlık yazılmaz).
        log.info(
            "refill candidates=%d blocked=%d ready_nb=%d ready_seed=%d tried=%d missed=%d "
            "regenerated=%d ok=%d ms=%d",
            *(stats[k] for k in (
                "candidates", "blocked", "ready_nb", "ready_seed", "tried", "missed",
                "regenerated",
            )),
            done, round((time.perf_counter() - started) * 1000),
        )


def _fill_neighborhood(
    db: Session, user: User, service, now: datetime, ttl: timedelta, cfg: ProfileSettings,
    rcfg: RecommendSettings, gcfg: GraphSettings, ok: bool, stats: Counter,
) -> bool:
    """Profil/listeyi günceller; `ok` ise liste adaylarının kartlarını hedefe kadar çözer."""
    before = _latest_list(db, user.id)
    before_id = before.id if before is not None else None
    cands = ensure_fresh_list(
        db, user, now, blocked_ids(db, user.id, cfg), cfg, rcfg, gcfg
    )
    after = _latest_list(db, user.id)
    stats["regenerated"] = int(after is not None and after.id != before_id)
    stats["candidates"] = len(cands)
    if not cands:
        return ok
    metas = _fresh_metas(db, user.id, [i.track_id for i in cands], now)
    stats["ready_nb"] = ready = sum(1 for i in cands if i.track_id in metas)
    if ready >= cfg.buffer_target or not ok:
        return ok
    names = _names_for(db, cands)
    isrcs = dict(db.execute(
        select(Track.id, Track.isrc).where(Track.id.in_([i.track_id for i in cands]))
    ).all())
    misses = card_misses.active(user.id, now)
    calls = 0
    for it in cands:
        if ready >= cfg.buffer_target or calls >= cfg.refill_batch:
            break
        if it.track_id in metas or it.track_id in misses:
            continue
        svc = service()
        if svc is None:
            break
        calls += 1
        stats["tried"] += 1
        try:
            card = svc.find_card(isrcs.get(it.track_id), names.get(it.artist_id) or "")
        except (httpx.HTTPError, PermissionError):
            return False
        if card is None:
            card_misses.add(user.id, it.track_id, now, cfg)
            stats["missed"] += 1
            continue
        db.merge(UserTrackMeta(
            user_id=user.id, track_id=it.track_id, title=card.title,
            artist_names=list(card.artist_names), image_url=card.image_url,
            fetched_at=now, expires_at=now + ttl,
        ))
        stats["ready_nb"] = ready = ready + 1
    return True


def _refresh_metas(db: Session, user: User, service, now: datetime, ttl: timedelta,
                   cfg: ProfileSettings, stats: Counter) -> bool:
    """TTL'in `meta_refresh_at` oranını geçen ya da süresi dolmuş oylanmamış meta kayıtlarını
    yeniler (G6); en tazeden başlanır, böylece kuyruğa hızla kart döner. Bulunamayanlar
    (`card_misses`) atlanır. Hata olursa kayda dokunmadan keser ve False döner."""
    from app.recommend.api import _names

    soon = now + ttl * (1 - cfg.meta_refresh_at)
    voted = select(VoteEvent.track_id).where(VoteEvent.user_id == user.id)
    rows = db.execute(
        select(UserTrackMeta, Track.isrc, Track.artist_id)
        .join(Track, Track.id == UserTrackMeta.track_id)
        .where(
            UserTrackMeta.user_id == user.id,
            UserTrackMeta.expires_at <= soon,  # süresi dolmuşlar da dahil (TTL dolunca yenilenir)
            UserTrackMeta.track_id.not_in(voted),
            UserTrackMeta.track_id.not_in(card_misses.active(user.id, now)),
        )
        .order_by(UserTrackMeta.expires_at.desc())
        .limit(cfg.meta_refresh_batch)
    ).all()
    if not rows:
        return True
    svc = service()
    if svc is None:
        return True
    names = _names(db, {r[2] for r in rows if r[2] is not None})
    for meta, isrc, artist_id in rows:
        stats["tried"] += 1
        try:
            card = svc.find_card(isrc, names.get(artist_id) or "")
        except (httpx.HTTPError, PermissionError):
            return False
        if card is None:
            card_misses.add(user.id, meta.track_id, now, cfg)
            stats["missed"] += 1
            continue
        meta.title, meta.artist_names = card.title, list(card.artist_names)
        meta.image_url, meta.fetched_at, meta.expires_at = card.image_url, now, now + ttl
    return True
