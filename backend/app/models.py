"""Veri modeli.

Kişisel veri (user, service_connection, user_track_link, user_track_meta, vote_event):
user_id FK'leri ON DELETE CASCADE; hesap silinince hepsi gider.
Paylaşılan katalog (artist, track): kişisel veri ve Spotify metadata'sı içermez; yalnızca
ISRC/MBID ve kendi türettiğimiz veri.
"""
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

_now = func.now()


class User(Base):
    __tablename__ = "user_account"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserPhoto(Base):
    """Kişisel: profil fotoğrafı (512 px JPEG, en çok PHOTO_MAX_BYTES). Hesapla silinir."""

    __tablename__ = "user_photo"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    content: Mapped[bytes] = mapped_column(LargeBinary)
    mime: Mapped[str] = mapped_column(String(32))
    etag: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class ServiceConnection(Base):
    """Kullanıcının bağladığı müzik servisi. Token'lar Fernet ile şifreli."""

    __tablename__ = "service_connection"
    __table_args__ = (UniqueConstraint("user_id", "service"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    service: Mapped[str] = mapped_column(String(32))
    external_user_id: Mapped[str] = mapped_column(String(128))
    access_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    refresh_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scopes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class Artist(Base):
    """Paylaşılan katalog. Ad MusicBrainz/Last.fm'den gelir, Spotify'dan değil."""

    __tablename__ = "artist"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    mbid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True)
    name: Mapped[str | None] = mapped_column(Text)  # kanonik ad (MusicBrainz/Last.fm)
    name_norm: Mapped[str | None] = mapped_column(String(256), index=True)


class ArtistImage(Base):
    """Paylaşılan: sanatçı portresinin URL'si (dosya saklanmaz). url boşsa "bulunamadı" kaydıdır."""

    __tablename__ = "artist_image"

    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True)
    url: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ArtistTag(Base):
    """Paylaşılan: sanatçının tür etiketi (MusicBrainz/Last.fm). weight 0–100'e normalize edilir."""

    __tablename__ = "artist_tag"

    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True)
    tag: Mapped[str] = mapped_column(String(64), primary_key=True)
    weight: Mapped[int] = mapped_column(SmallInteger)
    source: Mapped[str] = mapped_column(String(16))


class ArtistTagFetch(Base):
    """Paylaşılan: etiket çekme denemesi; etiketsiz sanatçı her koşuda yeniden sorulmasın diye."""

    __tablename__ = "artist_tag_fetch"

    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    found: Mapped[bool] = mapped_column(Boolean)


class ArtistMember(Base):
    """Paylaşılan: işbirliği düğümü ("A & B") ile üyeleri; app.catalog.collab ile türetilir."""

    __tablename__ = "artist_member"

    collab_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True, index=True)


class ArtistRef(Base):
    """Paylaşılan: sanatçının sağlayıcıdaki kimliği (ör. musicbrainz/<mbid>)."""

    __tablename__ = "artist_ref"
    __table_args__ = (UniqueConstraint("provider", "provider_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    provider_id: Mapped[str] = mapped_column(String(128))
    match_method: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float)


class UserTrackArtist(Base):
    """Kullanıcıya özel: "bu şarkı bu sanatçıdır" bağı (kademe B). Kullanıcı silinince gider."""

    __tablename__ = "user_track_artist"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), index=True)
    confidence: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(32))


class FetchLog(Base):
    """Paylaşılan negatif/pozitif önbellek: aynı anahtar için tekrar dış çağrıyı önler.

    key örn. "isrc:USRC17607839" veya "artist:123"; status: ok | empty | error.
    """

    __tablename__ = "fetch_log"

    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ArtistEdge(Base):
    """Paylaşılan benzerlik kenarı (yönlü, kaynak ham ağırlığı 0–1). Kişisel veri içermez."""

    __tablename__ = "artist_edge"

    src: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True)
    dst: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    weight: Mapped[float] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=_now, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class GraphSnapshot(Base):
    """Paylaşılan: genişletme sonrası grafiğin sürümü (S4 matrisi bu sürümden kurulur)."""

    __tablename__ = "graph_snapshot"

    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    edge_count: Mapped[int] = mapped_column(Integer)
    params: Mapped[dict] = mapped_column(JSONB)


class TrackPopularity(Base):
    """Paylaşılan: parçanın ListenBrainz dinlenme bandı (top/mid/tail); kullanıcıdan bağımsız."""

    __tablename__ = "track_popularity"

    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), primary_key=True)
    band: Mapped[str] = mapped_column(String(8))
    listens: Mapped[int] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class GenreSeed(Base):
    """Paylaşılan: alt türün kullanıcıdan bağımsız temsilci parçaları (tür omurgası, PR-4)."""

    __tablename__ = "genre_seed"
    __table_args__ = (
        Index("ix_genre_seed_sub_genre_band", "sub_genre", "band"),
    )

    sub_genre: Mapped[str] = mapped_column(String(48), primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), primary_key=True)
    main_genre: Mapped[str] = mapped_column(String(32))
    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), index=True)
    band: Mapped[str] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(16))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class Track(Base):
    """Paylaşılan katalog. Kalıcı kimlik ISRC; başlık/sanatçı/süre burada tutulmaz."""

    __tablename__ = "track"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    isrc: Mapped[str] = mapped_column(String(12), unique=True)
    mbid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    artist_id: Mapped[int | None] = mapped_column(ForeignKey("artist.id"), index=True)


class UserTrackLink(Base):
    """Kimlik eşlemesi: kullanıcının servisindeki ID -> katalog parçası. Kullanıcıya özel."""

    __tablename__ = "user_track_link"
    __table_args__ = (UniqueConstraint("user_id", "service", "external_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    service: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(128))
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), index=True)


class UserTrackMeta(Base):
    """Servis metadata'sı için kullanıcıya özel TTL önbelleği (süresi dolunca yenilenir)."""

    __tablename__ = "user_track_meta"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    artist_names: Mapped[list[str]] = mapped_column(ARRAY(Text))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    image_url: Mapped[str | None] = mapped_column(Text)  # kapak URL'si; görsel dosyası saklanmaz
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class VoteEvent(Base):
    """Silinmeyen olay kaydı. Güncel oy = parçanın son olayı. UPDATE veritabanında engellidir."""

    __tablename__ = "vote_event"
    __table_args__ = (CheckConstraint("vote BETWEEN 1 AND 6", name="vote_range"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), index=True)
    vote: Mapped[int] = mapped_column(SmallInteger)
    source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class UnheardEvent(Base):
    """Silinmeyen Unheard olay kaydı (pooled/presented/awaiting/expired). UPDATE engelli."""

    __tablename__ = "unheard_event"
    __table_args__ = (
        CheckConstraint(
            "state IN ('pooled','presented','awaiting','expired')", name="unheard_state"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), index=True)
    state: Mapped[str] = mapped_column(String(16))
    source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class TasteProfile(Base):
    """Kişisel, sürümlü profil anlık görüntüsü (oy olaylarından türetilir). Hesapla silinir."""

    __tablename__ = "taste_profile"
    __table_args__ = (UniqueConstraint("user_id", "version"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    algo_version: Mapped[str] = mapped_column(String(32))
    graph_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    body: Mapped[dict] = mapped_column(JSONB)


class GeneratedList(Base):
    """Kişisel, değişmez öneri listesi anlık görüntüsü. Hesapla silinir."""

    __tablename__ = "generated_list"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    kind: Mapped[str] = mapped_column(String(16), server_default="main")
    algo_version: Mapped[str] = mapped_column(String(32))
    candidate_algo_version: Mapped[str] = mapped_column(String(32))
    profile_version: Mapped[int] = mapped_column(Integer)
    graph_version: Mapped[int] = mapped_column(Integer)
    params: Mapped[dict] = mapped_column(JSONB)


class ListItem(Base):
    __tablename__ = "list_item"

    list_id: Mapped[int] = mapped_column(
        ForeignKey("generated_list.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"))
    track_id: Mapped[int | None] = mapped_column(ForeignKey("track.id"))
    score: Mapped[float] = mapped_column(Float)
    reasons: Mapped[list] = mapped_column(JSONB)
    slot: Mapped[str] = mapped_column(String(16), server_default="explore")
    release_id: Mapped[int | None] = mapped_column(ForeignKey("release.id"), index=True)


class ListFeedback(Base):
    """Kişisel olay kaydı: kullanıcı bir liste öğesinin gerekçesine itiraz etti.

    Faz 4'te yalnızca kayıttır; profile/algoritmaya etkisi Faz 5'te. seed_id boşsa tüm gerekçe.
    """

    __tablename__ = "list_feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    list_id: Mapped[int] = mapped_column(
        ForeignKey("generated_list.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    seed_id: Mapped[int | None] = mapped_column(ForeignKey("artist.id"))
    kind: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class AppFeedback(Base):
    """Kişisel kayıt: kullanıcının uygulama içinden gönderdiği hata/öneri notu (Faz 6)."""

    __tablename__ = "app_feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    screen: Mapped[str] = mapped_column(String(64))
    app_version: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class UserSession(Base):
    """Oturum kaydı; veritabanında yalnızca SHA-256 özeti durur."""

    __tablename__ = "user_session"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OAuthState(Base):
    """Devam eden OAuth isteği (PKCE doğrulayıcısı); kısa ömürlü, kullanıcıya özel."""

    __tablename__ = "oauth_state"

    state: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    verifier: Mapped[str] = mapped_column(String(128))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Release(Base):
    """Paylaşılan katalog: MusicBrainz release-group. Spotify verisi içermez."""

    __tablename__ = "release"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    mb_rgid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    title: Mapped[str] = mapped_column(Text)
    primary_type: Mapped[str] = mapped_column(String(16))
    first_release_date: Mapped[date] = mapped_column(Date, index=True)


class ReleaseArtist(Base):
    __tablename__ = "release_artist"

    release_id: Mapped[int] = mapped_column(
        ForeignKey("release.id", ondelete="CASCADE"), primary_key=True
    )
    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True, index=True)


class FollowedArtist(Base):
    """Kişisel: elle takip (manual) veya otomatik takibin bırakılması (muted). Hesapla silinir."""

    __tablename__ = "followed_artist"
    __table_args__ = (
        CheckConstraint("source IN ('manual','muted')", name="followed_source"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    artist_id: Mapped[int] = mapped_column(ForeignKey("artist.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class ListenLater(Base):
    """Sonra dinle listesi: kullanıcıya özel, yalnızca katalog kimliği; oy yazmaz, profili
    etkilemez. Başlık/kapak gösterimde kullanıcıya özel TTL önbelleğinden gelir."""

    __tablename__ = "listen_later"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class TrackLike(Base):
    """Beğenilen parçalar: kullanıcıya özel yer imi, yalnızca katalog kimliği. Oy değildir; profili
    ve önerileri etkilemez. Hesap silinince tamamen silinir."""

    __tablename__ = "track_like"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class UserSongKey(Base):
    """Oylanmış şarkının tek yönlü özeti (`song_key` SHA-256): başlık/sanatçı saklanmaz. Meta TTL
    ile silinse de aynı şarkının başka sürümünün kuyruğa dönmesini önler. Kullanıcıya özel; hesap
    silinince tamamen silinir."""

    __tablename__ = "user_song_key"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class TrackComment(Base):
    """Parça yorumu (test kullanıcıları arasında herkese açık). Yalnızca kullanıcının kendi metni;
    Spotify verisi içermez."""

    __tablename__ = "track_comment"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("track.id"), index=True)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CommentReport(Base):
    """Kişisel: yorum şikayeti. Yorum ya da şikayetçi silinince gider."""

    __tablename__ = "comment_report"
    __table_args__ = (UniqueConstraint("comment_id", "reporter_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    comment_id: Mapped[int] = mapped_column(ForeignKey("track_comment.id", ondelete="CASCADE"))
    reporter_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)


class UserBlock(Base):
    """Kişisel: kullanıcı engeli. Taraflardan biri silinince gider."""

    __tablename__ = "user_block"
    __table_args__ = (
        UniqueConstraint("blocker_id", "blocked_id"),
        CheckConstraint("blocker_id <> blocked_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    blocker_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_account.id", ondelete="CASCADE")
    )
    blocked_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now)
