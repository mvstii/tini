"""iTunes Search API istemcisi: "sanatçı + başlık" -> 30 sn önizleme URL'si (imzasız m4a).

Yanıt `Content-Type: text/javascript` gelse de gövde JSON'dur; `SourceClient.get_json` içeriğin
türüne bakmadan `resp.json()` ile ayrıştırır. Apple'a yalnız arama metni gider."""
import re

from app.catalog.names import normalize_name
from app.sources.http import SourceClient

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


class ITunesClient:
    def __init__(self, http: SourceClient, base_url: str, country: str = "TR") -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._country = country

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
        return pick_itunes(data, artist, title)
