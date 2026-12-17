from app.sources.itunes import ITunesClient, clean_title, pick_itunes


def _row(artist, title, url="https://a/p.m4a"):
    return {"artistName": artist, "trackName": title, "previewUrl": url}


def test_match_and_returns_url_and_title():
    data = {"resultCount": 1, "results": [_row("Sade", "Smooth Operator")]}
    assert pick_itunes(data, "Sade", "Smooth Operator") == ("https://a/p.m4a", "Smooth Operator")


def test_feat_parentheses_and_remaster_suffix_trimmed():
    data = {"results": [_row("Sade", "Smooth Operator (Live) [feat. X] - Remastered 2011")]}
    assert pick_itunes(data, "sade", "Smooth Operator feat. Someone") is not None
    assert clean_title("Song - Remastered") == "song"
    assert clean_title("Song (feat. A)") == "song"
    assert clean_title("Song ft. A") == "song"


def test_artist_name_containing_wanted_artist_is_accepted():
    data = {"results": [_row("Sade & Friends", "Song")]}
    assert pick_itunes(data, "Sade", "Song") is not None
    assert pick_itunes({"results": [_row("Persade", "Song")]}, "Sade", "Song") is None


def test_empty_preview_url_skipped():
    data = {"results": [_row("Sade", "Song", url=""), _row("Sade", "Song", url="https://a/2.m4a")]}
    assert pick_itunes(data, "Sade", "Song") == ("https://a/2.m4a", "Song")
    no_url = {"results": [{"artistName": "Sade", "trackName": "Song"}]}
    assert pick_itunes(no_url, "Sade", "Song") is None


def test_no_results_none_or_wrong_title():
    assert pick_itunes({"resultCount": 0, "results": []}, "Sade", "Song") is None
    assert pick_itunes(None, "Sade", "Song") is None
    assert pick_itunes({"results": [_row("Sade", "Other")]}, "Sade", "Song") is None


def test_missing_title_or_artist_returns_none():
    data = {"results": [_row("Sade", "Song")]}
    assert pick_itunes(data, "Sade", None) is None
    assert pick_itunes(data, "Sade", "") is None
    assert pick_itunes(data, None, "Song") is None


def test_turkish_characters_and_case():
    data = {"results": [_row("Sezen Aksu", "Hadi Bakalım")]}
    assert pick_itunes(data, "SEZEN AKSU", "hadi bakalim") is not None
    data = {"results": [_row("Tarkan", "Şımarık")]}
    assert pick_itunes(data, "tarkan", "SIMARIK") is not None


class _FakeSrc:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def get_json(self, url, params=None, **kw):
        self.calls.append((url, params))
        return self.data


def test_client_builds_query_and_skips_call_without_title():
    src = _FakeSrc({"results": [_row("Sade", "Song")]})
    c = ITunesClient(src, "https://itunes.example/", "TR")
    assert c.track_preview("Sade", "Song") == ("https://a/p.m4a", "Song")
    url, params = src.calls[0]
    assert url == "https://itunes.example/search"
    assert params == {
        "term": "Sade Song", "entity": "song", "media": "music", "limit": "10", "country": "TR",
    }
    assert c.track_preview("Sade", None) is None
    assert len(src.calls) == 1


def test_javascript_content_type_body_is_parsed():
    import httpx

    from app.sources.http import SourceClient

    def handler(request):
        return httpx.Response(
            200, text='{"resultCount":0,"results":[]}',
            headers={"Content-Type": "text/javascript; charset=utf-8"},
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    src = SourceClient(
        http, user_agent="t", min_interval=0, max_retries=0, backoff_base=0, backoff_max=0,
        sleep=lambda s: None,
    )
    assert src.get_json("https://itunes.example/search") == {"resultCount": 0, "results": []}


def test_exact_title_preferred_over_cleaned_variant():
    data = {"results": [
        _row("Sade", "Smooth Operator (Live)", url="https://a/live.m4a"),
        _row("Sade", "Smooth Operator", url="https://a/studio.m4a"),
    ]}
    got = pick_itunes(data, "Sade", "Smooth Operator")
    assert got == ("https://a/studio.m4a", "Smooth Operator")


def test_cleaned_variant_used_when_no_exact_title():
    data = {"results": [_row("Sade", "Smooth Operator (Live)", url="https://a/live.m4a")]}
    assert pick_itunes(data, "Sade", "Smooth Operator") == (
        "https://a/live.m4a", "Smooth Operator (Live)"
    )


def test_karaoke_and_tribute_artists_rejected():
    for name in ("Sade Karaoke Band", "Sade Tribute Band", "Sade Covers"):
        assert pick_itunes({"results": [_row(name, "Song")]}, "Sade", "Song") is None
    # istenen sanatçı adının kendisi bu sözcüğü içeriyorsa elenmez
    assert pick_itunes({"results": [_row("Tribute", "Song")]}, "Tribute", "Song") is not None


# --- Sanatçı kataloğu yedek yolu ---

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.sources.http import SourceClient, SourceError  # noqa: E402
from app.sources.itunes import _catalog_cache, reset_catalog_cache  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_catalog_cache():
    reset_catalog_cache()
    yield
    reset_catalog_cache()


def _client(handler, gate=None):
    calls = []

    def wrapped(request):
        calls.append(request.url)
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(wrapped))
    src = SourceClient(
        http, user_agent="t", min_interval=0, max_retries=0, backoff_base=0, backoff_max=0,
        sleep=lambda s: None,
    )
    return ITunesClient(src, "https://itunes.example", "TR", gate=gate), calls


def _catalog_handler(artists, songs):
    def handler(request):
        q = request.url.params
        if q.get("entity") == "musicArtist":
            return httpx.Response(200, json={"results": artists})
        if request.url.path.endswith("/lookup"):
            return httpx.Response(200, json={"results": songs.get(q.get("id"), [])})
        return httpx.Response(200, json={"resultCount": 0, "results": []})

    return handler


_WRAP = {"wrapperType": "artist", "artistName": "Frank Ocean", "artistId": 1}


def test_fallback_finds_song_via_artist_catalog():
    songs = {"1": [_WRAP, _row("Frank Ocean", "Nights", "https://a/nights.m4a")]}
    c, calls = _client(_catalog_handler([{"artistName": "Frank Ocean", "artistId": 1}], songs))
    assert c.track_preview("Frank Ocean", "Nights") == ("https://a/nights.m4a", "Nights")
    assert len(calls) == 3


def test_only_exact_artist_names_and_max_two_ids():
    artists = [
        {"artistName": "Frank Ocean (IT)", "artistId": 9},
        {"artistName": "Frank Ocean", "artistId": 1},
        {"artistName": "Frank Ocean", "artistId": 2},
        {"artistName": "Frank Ocean", "artistId": 3},
    ]
    c, calls = _client(_catalog_handler(artists, {"2": [_row("Frank Ocean", "Nights")]}))
    assert c.track_preview("Frank Ocean", "Nights") is not None
    ids = [u.params["id"] for u in calls if u.path.endswith("/lookup")]
    assert ids == ["1", "2"]


def test_second_song_uses_cached_catalog():
    songs = {"1": [_row("Frank Ocean", "Nights"), _row("Frank Ocean", "Ivy", "https://a/ivy.m4a")]}
    c, calls = _client(_catalog_handler([{"artistName": "Frank Ocean", "artistId": 1}], songs))
    assert c.track_preview("Frank Ocean", "Nights") is not None
    n = len(calls)
    assert c.track_preview("Frank Ocean", "Ivy") == ("https://a/ivy.m4a", "Ivy")
    assert len(calls) == n + 1  # yalnız metin araması; katalog istekleri yok


def test_gate_false_raises_and_does_not_cache():
    c, calls = _client(
        _catalog_handler([{"artistName": "Frank Ocean", "artistId": 1}], {}), gate=lambda: False
    )
    with pytest.raises(SourceError):
        c.track_preview("Frank Ocean", "Nights")
    assert len(calls) == 1
    assert not _catalog_cache


def test_unknown_artist_returns_none_and_caches_empty_catalog():
    c, calls = _client(_catalog_handler([], {}))
    assert c.track_preview("Nobody", "Song") is None
    n = len(calls)
    assert c.track_preview("Nobody", "Song") is None
    assert len(calls) == n + 1
    assert len(_catalog_cache) == 1


def test_wrapper_ignored_and_karaoke_filtered_in_catalog():
    songs = {"1": [
        _WRAP,
        _row("Frank Ocean Karaoke Band", "Nights", "https://a/karaoke.m4a"),
        _row("Frank Ocean", "Nights", "https://a/real.m4a"),
    ]}
    c, _ = _client(_catalog_handler([{"artistName": "Frank Ocean", "artistId": 1}], songs))
    assert c.track_preview("Frank Ocean", "Nights") == ("https://a/real.m4a", "Nights")
