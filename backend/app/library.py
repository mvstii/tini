"""Kütüphane içe aktarma: adaptörün okuduğu parçaları veritabanına yazar.

Paylaşılan katalogya yalnızca ISRC girer; başlık/sanatçı/süre kullanıcıya özel
TTL'li önbelleğe (user_track_meta) yazılır (bkz. CLAUDE.md).
"""
import logging
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.adapters.base import Library
from app.adapters.spotify.client import SpotifyAdapter
from app.config import get_settings
from app.connect import get_http
from app.connections import valid_access_value
from app.deps import current_user, get_db
from app.jobs.enrich import run_background
from app.models import ServiceConnection, Track, User, UserTrackLink, UserTrackMeta
from app.upstream import upstream_unavailable

log = logging.getLogger("tini.library")

router = APIRouter()

ADAPTERS = {"spotify": SpotifyAdapter}


def store_library(
    db: Session, user_id: uuid.UUID, service: str, lib: Library, ttl: timedelta
) -> int:
    """Parçaları yazar (tekrar çalıştırılabilir); yazılan parça sayısını döndürür."""
    if not lib.tracks:
        return 0
    now = datetime.now(UTC)
    isrcs = [t.isrc for t in lib.tracks]
    db.execute(
        insert(Track).values([{"isrc": i} for i in set(isrcs)]).on_conflict_do_nothing()
    )
    ids = dict(db.execute(select(Track.isrc, Track.id).where(Track.isrc.in_(isrcs))).all())

    # Aynı ISRC'ye bağlı birden çok servis kimliği olabilir; meta parça başına tek satırdır.
    links = {
        (t.external_id): {
            "user_id": user_id, "service": service,
            "external_id": t.external_id, "track_id": ids[t.isrc],
        }
        for t in lib.tracks
    }
    stmt = insert(UserTrackLink).values(list(links.values()))
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "service", "external_id"],
            set_={"track_id": stmt.excluded.track_id},
        )
    )
    metas = {
        ids[t.isrc]: {
            "user_id": user_id, "track_id": ids[t.isrc], "title": t.title,
            "artist_names": list(t.artist_names), "duration_ms": t.duration_ms,
            "image_url": t.image_url, "fetched_at": now, "expires_at": now + ttl,
        }
        for t in lib.tracks
    }
    stmt = insert(UserTrackMeta).values(list(metas.values()))
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "track_id"],
            set_={
                c: getattr(stmt.excluded, c)
                for c in (
                    "title", "artist_names", "duration_ms", "image_url", "fetched_at", "expires_at"
                )
            },
        )
    )
    db.commit()
    return len(metas)


# Arka plan içe aktarma durumu: kullanıcı başına, bellekte (yeniden başlatmada kaybolur;
# istemci yeniden başlatır, içe aktarma tekrar çalıştırılabilir olduğundan zararsız).
_JOB_STALE_SECONDS = 600.0
_jobs: dict[uuid.UUID, dict] = {}
_jobs_lock = threading.Lock()


def _job_view(job: dict | None) -> dict:
    if job is None:
        return {"status": "idle"}
    return {k: v for k, v in job.items() if k not in ("started", "gen")}


def _start_job(user_id: uuid.UUID) -> int | None:
    """Çalışan (bayat olmayan) iş yoksa yenisini kaydeder; iş kimliğini (nesil) döndürür."""
    with _jobs_lock:
        job = _jobs.get(user_id)
        if (
            job is not None
            and job["status"] == "running"
            and time.monotonic() - job["started"] < _JOB_STALE_SECONDS
        ):
            return None
        gen = (job["gen"] + 1) if job is not None else 1
        _jobs[user_id] = {"status": "running", "started": time.monotonic(), "gen": gen}
        return gen


def _finish_job(user_id: uuid.UUID, gen: int | None, **fields) -> None:
    """Bitişi yazar; araya yeni bir iş girdiyse (bayat devralma) eski işin sonucu yok sayılır."""
    with _jobs_lock:
        job = _jobs.get(user_id)
        if gen is not None and job is not None and job.get("gen") != gen:
            return
        _jobs[user_id] = {"started": time.monotonic(), "gen": gen or 0, **fields}


def run_import_job(
    user_id: uuid.UUID, service: str, access_value: str, ttl: timedelta,
    session_factory=None, http: httpx.Client | None = None, gen: int | None = None,
) -> None:
    """BackgroundTasks için: kendi DB oturumu ve HTTP istemcisiyle çalışır; hata durumu yazılır."""
    from app.db import get_session_factory

    own_http = http is None
    client = http or httpx.Client(timeout=15)
    ok = False
    try:
        lib = ADAPTERS[service](client, access_value).read_library()
        with (session_factory or get_session_factory())() as db:
            stored = store_library(db, user_id, service, lib, ttl)
        _finish_job(user_id, gen, status="done", imported=stored, skipped=lib.skipped)
        ok = True
    except httpx.HTTPError as e:
        err = upstream_unavailable(e, "Kütüphane içe aktarılamadı")
        log.warning("içe aktarma başarısız: %s", err.detail)
        retry = (err.headers or {}).get("Retry-After")
        _finish_job(
            user_id, gen, status="error", detail=str(err.detail), code=err.status_code,
            retry_after=int(retry) if retry else None,
        )
    except Exception:  # noqa: BLE001
        log.exception("içe aktarma başarısız")
        _finish_job(
            user_id, gen, status="error", detail="Kütüphane içe aktarılamadı", code=500,
            retry_after=None,
        )
    finally:
        if own_http:
            client.close()
    if ok and get_settings().musicbrainz_contact:
        try:
            run_background()
        except Exception:  # noqa: BLE001 — zenginleştirme hatası içe aktarmayı bozmaz
            log.exception("zenginleştirme başarısız")


@router.get("/library/import/status")
def import_status(user: User = Depends(current_user)) -> dict:
    with _jobs_lock:
        return _job_view(_jobs.get(user.id))


@router.post("/library/import")
def import_library(
    background: BackgroundTasks,
    response: Response,
    service: str = "spotify",
    run_in_background: bool = Query(False, alias="background"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    http: httpx.Client = Depends(get_http),
) -> dict:
    adapter_cls = ADAPTERS.get(service)
    if adapter_cls is None:
        raise HTTPException(400, "Bilinmeyen servis")
    conn = db.scalars(
        select(ServiceConnection).where(
            ServiceConnection.user_id == user.id, ServiceConnection.service == service
        )
    ).first()
    if conn is None:
        raise HTTPException(409, "Servis bağlı değil")
    try:
        value = valid_access_value(db, conn, http)
    except PermissionError as e:
        raise HTTPException(409, str(e)) from e
    ttl = timedelta(seconds=get_settings().spotify_cache_ttl_seconds)
    if run_in_background:
        # Bloklamadan döner; ilerleme GET /library/import/status ile okunur.
        response.status_code = 202
        gen = _start_job(user.id)
        if gen is not None:
            background.add_task(run_import_job, user.id, service, value, ttl, gen=gen)
        return {"status": "running"}
    try:
        lib = adapter_cls(http, value).read_library()
    except httpx.HTTPError as e:
        raise upstream_unavailable(e, "Kütüphane içe aktarılamadı") from e
    stored = store_library(db, user.id, service, lib, ttl)
    if get_settings().musicbrainz_contact:
        background.add_task(run_background)
    return {"imported": stored, "skipped": lib.skipped}
