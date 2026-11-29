"""Oylanmış şarkıların kalıcı özeti (`user_song_key`).

Başlık/sanatçı Spotify verisidir ve TTL ile silinir (CLAUDE.md); burada yalnızca `song_key`'in
tek yönlü SHA-256 özeti kullanıcıya özel tutulur. Böylece meta satırı silindikten sonra da aynı
şarkının başka sürümü (remaster, feat.) kuyruğa dönmez.
"""
import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import UserSongKey
from app.profile.queue import song_hash, song_key


def remember_songs(
    db: Session,
    user_id: uuid.UUID,
    titles: Iterable[tuple[str, list[str] | None]],
    markers: Iterable[str],
) -> set[str]:
    """Verilen (başlık, sanatçılar) çiftlerinin özetlerini kaydeder; kullanıcının hepsini döner."""
    markers = tuple(markers)
    known = set(db.scalars(select(UserSongKey.key_hash).where(UserSongKey.user_id == user_id)))
    missing = {song_hash(song_key(t, a, markers)) for t, a in titles} - known
    if missing:
        db.execute(
            insert(UserSongKey)
            .values([{"user_id": user_id, "key_hash": h} for h in missing])
            .on_conflict_do_nothing()
        )
        db.commit()
    return known | missing
