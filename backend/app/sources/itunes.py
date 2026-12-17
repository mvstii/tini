"""iTunes Search API istemcisi: "sanatçı + başlık" -> 30 sn önizleme URL'si (imzasız m4a).

Yanıt `Content-Type: text/javascript` gelse de gövde JSON'dur; `SourceClient.get_json` içeriğin
türüne bakmadan `resp.json()` ile ayrıştırır. Apple'a yalnız arama metni gider."""
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from app.catalog.names import normalize_name
from app.sources.http import SourceClient, SourceError

_BRACKETS = re.compile(r"\s*[\(\[][^)\]]*[\)\]]")
_FEAT = re.compile(r"\s+(?:feat|ft|featuring)\b.*$", re.IGNORECASE)
_DASH_SUFFIX = re.compile(r"\s+-\s+.*$")
# Asıl sanatçı olmayan yorumcu/derleme sanatçıları: istenen adda yoksa sonuç elenir.
_NOT_ORIGINAL = frozenset({"karaoke", "tribute", "cover", "covers", "lullaby", "instrumental"})


def clean_title(title: str) -> str:
    """Karşılaştırma için başlık: parantez, "feat." ve "- Remastered" eki kırpılır."""
    s = _BRACKETS.sub("", title)
    s = _FEAT.sub("", s)
    s = _DASH_SUFFIX.sub("", s)
    return normalize_name(s) or normalize_name(title)


def pick_itunes(data: dict | None, artist: str | None, title: str | None) -> tuple[str, str] | None:
    """Arama yanıtından sanatçısı ve başlığı eşleşen ilk önizleme (url, başlık); yoksa None."""
    if not artist or not title or not isinstance(data, dict):
        return None
    want_a = normalize_name(artist)
    want_t = clean_title(title)
    if not want_a or not want_t:
        return None
    want_exact = normalize_name(title)
    candidates = []
    for r in data.get("results") or []:
        if not isinstance(r, dict) or not r.get("previewUrl"):
            continue
        got_a = normalize_name(r.get("artistName") or "")
        if f" {want_a} " not in f" {got_a} ":
            continue
        if (_NOT_ORIGINAL & set(got_a.split())) - set(want_a.split()):
            continue
        if clean_title(r.get("trackName") or "") != want_t:
            continue
        candidates.append(r)
    # Önce başlığı birebir tutan (stüdyo kaydı), yoksa temizlenmiş başlıkla eşleşen (Live olabilir).
    for r in candidates:
        if normalize_name(r.get("trackName") or "") == want_exact:
            return r["previewUrl"], r.get("trackName") or ""
    if candidates:
        return candidates[0]["previewUrl"], candidates[0].get("trackName") or ""
    return None


_log = logging.getLogger("tini.preview")
_MAX_ARTIST_IDS = 2
# Süreç içi sanatçı kataloğu önbelleği: anahtar normalize sanatçı adı -> (bitiş, şarkı satırları).
_catalog_cache: OrderedDict[str, tuple[float, list[dict]]] = OrderedDict()
_catalog_lock = threading.Lock()


def reset_catalog_cache() -> None:
    with _catalog_lock:
        _catalog_cache.clear()


def _cache_get(key: str) -> list[dict] | None:
    with _catalog_lock:
        hit = _catalog_cache.get(key)
        if hit is None:
            return None
        if hit[0] <= time.monotonic():
            del _catalog_cache[key]
            return None
        return hit[1]


def _cache_put(key: str, rows: list[dict], ttl_seconds: float, max_entries: int) -> None:
    with _catalog_lock:
        _catalog_cache.pop(key, None)
        _catalog_cache[key] = (time.monotonic() + ttl_seconds, rows)
        while len(_catalog_cache) > max(1, max_entries):
            _catalog_cache.popitem(last=False)


class ITunesClient:
    def __init__(
        self,
        http: SourceClient,
        base_url: str,
        country: str = "TR",
        gate: Callable[[], bool] | None = None,
        cache_hours: int = 6,
        cache_max: int = 100,
        miss_minutes: int = 30,
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._country = country
        self._gate = gate
        self._cache_seconds = cache_hours * 3600.0
        self._cache_max = cache_max
        self._miss_seconds = miss_minutes * 60.0

    def _guarded_get(self, path: str, params: dict[str, str]) -> dict | None:
        if self._gate is not None and not self._gate():
            raise SourceError("iTunes genel sınırı doldu")
        return self._http.get_json(f"{self._base}/{path}", params)

    def _artist_catalog(self, artist: str) -> list[dict]:
        key = normalize_name(artist)
        cached = _cache_get(key)
        if cached is not None:
            return cached
        found = self._guarded_get(
            "search",
            {"term": artist, "entity": "musicArtist", "limit": "3", "country": self._country},
        )
        ids: list[str] = []
        if isinstance(found, dict):
            for r in found.get("results") or []:
                if not isinstance(r, dict) or r.get("artistId") is None:
                    continue
                if normalize_name(r.get("artistName") or "") != key:
                    continue
                ids.append(str(r["artistId"]))
                if len(ids) >= _MAX_ARTIST_IDS:
                    break
        rows: list[dict] = []
        for artist_id in ids:
            data = self._guarded_get(
                "lookup",
                {"id": artist_id, "entity": "song", "limit": "200", "country": self._country},
            )
            if not isinstance(data, dict):
                continue
            for r in data.get("results") or []:
                if isinstance(r, dict) and r.get("trackName") and r.get("previewUrl"):
                    rows.append({
                        "artistName": r.get("artistName"),
                        "trackName": r.get("trackName"),
                        "previewUrl": r.get("previewUrl"),
                    })
        ttl = self._cache_seconds if rows else self._miss_seconds  # boş katalog kısa süre tutulur
        _cache_put(key, rows, ttl, self._cache_max)
        return rows

    def track_preview(self, artist: str | None, title: str | None) -> tuple[str, str] | None:
        if not artist or not title:
            return None
        data = self._http.get_json(
            f"{self._base}/search",
            {
                "term": f"{artist} {title}",
                "entity": "song",
                "media": "music",
                "limit": "10",
                "country": self._country,
            },
        )
        picked = pick_itunes(data, artist, title)
        if picked is not None:
            return picked
        if not normalize_name(artist):  # yalnız sembolden oluşan ad: yedek yol anlamsız
            return None
        catalog = self._artist_catalog(artist)
        picked = pick_itunes({"results": catalog}, artist, title)
        if picked is None:
            n_search = len(data.get("results") or []) if isinstance(data, dict) else 0
            _log.info("itunes eşleşme yok arama_sonucu=%d katalog_sarki=%d", n_search, len(catalog))
        return picked
