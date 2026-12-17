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
