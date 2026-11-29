"""Kayan pencereli hız sınırı. Durum bellekte tutulur (tek işlemli MVP); saat parametre."""
import time
from collections import defaultdict, deque
from collections.abc import Callable
from functools import lru_cache
from math import ceil

from fastapi import HTTPException, Request

from app.config import AuthSettings, MediaLimitSettings, PhotoSettings, get_moderation_settings

SWEEP_EVERY = 256  # bu kadar vuruşta bir tüm anahtarlar süpürülür


class SlidingWindowLimiter:
    """`limit` vuruşa kadar izin verir; pencere (saniye) içindeki vuruşlar sayılır."""

    def __init__(
        self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._since_sweep = 0

    def _prune(self, key: str) -> deque[float]:
        q = self._hits[key]
        cutoff = self._clock() - self.window
        while q and q[0] <= cutoff:
            q.popleft()
        if not q:
            self._hits.pop(key, None)
            return deque()
        return q

    def retry_after(self, key: str) -> int | None:
        """Sınır dolmuşsa beklenecek saniye, değilse None."""
        q = self._prune(key)
        if len(q) < self.limit:
            return None
        return max(1, ceil(q[0] + self.window - self._clock()))

    def hit(self, key: str) -> None:
        self._prune(key)
        self._hits[key].append(self._clock())
        self._since_sweep += 1
        if self._since_sweep >= SWEEP_EVERY:
            self.sweep()

    def sweep(self) -> None:
        """Bir daha gelmeyen anahtarların kalıntısını temizler (bellek sızmasın)."""
        self._since_sweep = 0
        for key in list(self._hits):
            self._prune(key)

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)

    def clear(self) -> None:
        self._hits.clear()


class AuthLimits:
    """Giriş (e-posta + IP) ve kayıt (IP) sınırlayıcıları."""

    def __init__(self, s: AuthSettings) -> None:
        self.login_email = SlidingWindowLimiter(s.login_email_limit, s.login_window_seconds)
        self.login_ip = SlidingWindowLimiter(s.login_ip_limit, s.login_window_seconds)
        self.register_ip = SlidingWindowLimiter(s.register_ip_limit, s.register_window_seconds)

    def clear(self) -> None:
        for lim in (self.login_email, self.login_ip, self.register_ip):
            lim.clear()


@lru_cache
def get_auth_limits() -> AuthLimits:
    return AuthLimits(AuthSettings())


@lru_cache
def get_photo_limiter() -> SlidingWindowLimiter:
    """Profil fotoğrafı yüklemeleri: kullanıcı başına pencere içinde en çok `put_limit`."""
    s = PhotoSettings()
    return SlidingWindowLimiter(s.put_limit, s.put_window_seconds)


@lru_cache
def get_media_limiter() -> SlidingWindowLimiter:
    """/preview ve /artists/images: kullanıcı başına pencere içinde en çok `limit` istek."""
    s = MediaLimitSettings()
    return SlidingWindowLimiter(s.limit, s.window_seconds)


@lru_cache
def get_comment_limiter() -> SlidingWindowLimiter:
    """Yorum yazma: kullanıcı başına pencere içinde en çok `comment_limit`."""
    s = get_moderation_settings()
    return SlidingWindowLimiter(s.comment_limit, s.comment_window_seconds)


@lru_cache
def get_report_limiter() -> SlidingWindowLimiter:
    """Şikâyet/engel uçları: kullanıcı başına pencere içinde en çok `report_limit`."""
    s = get_moderation_settings()
    return SlidingWindowLimiter(s.report_limit, s.report_window_seconds)


def check_media_limit(user_id: object, limiter: SlidingWindowLimiter) -> None:
    key = str(user_id)
    wait = limiter.retry_after(key)
    if wait is not None:
        raise too_many(wait)
    limiter.hit(key)


def login_key(email: str, ip: str) -> str:
    """Giriş kilidi e-posta+IP çiftine bağlıdır: başka IP'den biri e-postayı kilitleyemez."""
    return f"{email}|{ip}"


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def too_many(retry_after: int) -> HTTPException:
    return HTTPException(
        429,
        "Çok fazla deneme, biraz sonra tekrar dene",
        headers={"Retry-After": str(retry_after)},
    )
