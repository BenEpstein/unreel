import pytest
from yt_dlp.utils import DownloadError

from unreel import fetch
from unreel.fetch import classify
from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://x.com/someone/status/1000000000000000001?s=12", "https://x.com/i/status/1000000000000000001"),
        ("https://twitter.com/SpaceX/status/1481651037291225113", "https://x.com/i/status/1481651037291225113"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical


@pytest.mark.parametrize(
    "stderr, reason",
    [
        ("ERROR: [twitter] 1: No video could be found in this tweet", "no_video"),
        ("ERROR: [Instagram] x: No video could be found in this tweet", "fetch_error"),
    ],
)
def test_classify_real_ytdlp_messages(stderr, reason):
    failure = classify(stderr)
    assert failure.reason == reason


TWID = "1800000000000000000"
POST = f"https://x.com/i/status/{TWID}"
CUT = "A long post that X cuts short in its legacy text https://t.co/note"
FULL = "A long post that X cuts short in its legacy text, and its full text says the rest: tide tables"


def photo(n):
    return {
        "type": "photo",
        "id_str": str(n),
        "media_url_https": f"https://pbs.twimg.com/media/photo{n}.jpg",
        "original_info": {"width": 2048, "height": 1536},
    }


def a_video(n):
    variant = {"content_type": "video/mp4", "bitrate": 832000, "url": f"https://video.twimg.com/{n}/vid/640x360/v.mp4"}
    return {
        "type": "video",
        "id_str": str(n),
        "media_url_https": f"https://pbs.twimg.com/thumb{n}.jpg",
        "video_info": {"duration_millis": 12000, "variants": [variant]},
    }


def answer(text, media=(), links=(), note=None, quoted=None, article=None):
    """X's GraphQL answer to a logged-out reader, in the shape yt-dlp's X reader reads it."""
    legacy = {
        "full_text": text,
        "created_at": "Wed Oct 10 20:19:24 +0000 2018",
        "user_id_str": "11348282",
        "favorite_count": 5,
        "entities": {"hashtags": [], "urls": [{"expanded_url": link} for link in links]},
    }
    if media:
        legacy["extended_entities"] = {"media": list(media)}
    result = {
        "__typename": "Tweet",
        "rest_id": TWID,
        "core": {"user_results": {"result": {"legacy": {"name": "NASA", "screen_name": "NASA"}}}},
        "legacy": legacy,
    }
    if note:
        result["note_tweet"] = {"note_tweet_results": {"result": {"text": note}}}
    if quoted:
        result["quoted_status_result"] = {"result": quoted["tweetResult"]["result"]}
    if article:
        result["article"] = {"article": article}
    return {"tweetResult": {"result": result}}


@pytest.fixture
def read_x(monkeypatch):
    """yt-dlp's own X reader and YoutubeDL in process, X's answer made in place of the web."""
    from yt_dlp import YoutubeDL
    from yt_dlp.extractor.twitter import TwitterIE

    for name in ("_build_graphql_query", "_graphql_to_legacy", "_real_extract"):
        monkeypatch.setattr(TwitterIE, name, getattr(TwitterIE, name))
    fetch._read_x_posts()

    def read(made):
        monkeypatch.setattr(TwitterIE, "_call_graphql_api", lambda ie, endpoint, twid: made)
        with YoutubeDL({"quiet": True, "no_warnings": True, "ignore_no_formats_error": True}) as ydl:
            return ydl.sanitize_info(ydl.extract_info(POST, download=False, process=False))

    return read


@pytest.mark.parametrize(
    "media, source_type", [((), "text post"), ((photo(1),), "image post"), ((a_video(1),), "video")]
)
def test_a_long_post_keeps_its_full_text_whatever_it_holds(read_x, media, source_type):
    found = read_x(answer(CUT, media, note=FULL))
    assert (fetch.source_type(found), found["description"]) == (source_type, FULL)


def test_a_repost_of_a_long_post_keeps_the_reposted_full_text(read_x):
    original = answer(CUT, note=FULL)["tweetResult"]["result"]
    repost = answer("RT @NASA: " + CUT)
    repost["tweetResult"]["result"]["legacy"]["retweeted_status_result"] = {"result": original}
    assert read_x(repost)["description"] == FULL


@pytest.mark.parametrize(
    "nothing, reason",
    [
        pytest.param({"tweetResult": {}}, "dead", id="what X answers for a deleted post and for an id of no post"),
        pytest.param({}, "fetch_error", id="an answer of another shape"),
    ],
)
def test_an_answer_with_no_post_in_it_fails_and_is_never_an_empty_text_post(read_x, nothing, reason):
    with pytest.raises(DownloadError) as said:
        read_x(nothing)
    assert classify(str(said.value)).reason == reason


QUOTE = "Worth a read"


def with_visibility(made):
    return {
        "tweetResult": {"result": {"__typename": "TweetWithVisibilityResults", "tweet": made["tweetResult"]["result"]}}
    }


def named_under_core(made):
    made["tweetResult"]["result"]["core"]["user_results"]["result"] = {"core": {"screen_name": "NASA"}}
    return made


@pytest.mark.parametrize(
    "quoted, source_type, said",
    [
        (answer("Tide tables for the week"), "text post", "Tide tables for the week"),
        (answer(CUT, note=FULL), "text post", FULL),
        (answer("Liftoff", [a_video(1)]), "video", "Liftoff"),
        (with_visibility(answer("Tide tables for the week")), "text post", "Tide tables for the week"),
        (named_under_core(answer("Tide tables for the week")), "text post", "Tide tables for the week"),
    ],
)
def test_a_quote_keeps_its_own_text_then_the_quoted_posts_full_text_and_reads_a_quoted_video(
    read_x, quoted, source_type, said
):
    found = read_x(answer(QUOTE, quoted=quoted))
    assert (fetch.source_type(found), found["description"]) == (source_type, f"{QUOTE}  Quoting @NASA: {said}")


def test_a_quote_of_a_post_whose_author_x_does_not_name_keeps_its_text_with_no_name(read_x):
    quoted = answer("Tide tables for the week")
    del quoted["tweetResult"]["result"]["core"]
    assert read_x(answer(QUOTE, quoted=quoted))["description"] == f"{QUOTE}  Quoting: Tide tables for the week"


def test_a_repost_of_a_quote_keeps_the_quoted_posts_text(read_x):
    original = answer(QUOTE, quoted=answer("Tide tables for the week"))["tweetResult"]["result"]
    repost = answer("RT @NASA: " + QUOTE)
    repost["tweetResult"]["result"]["legacy"]["retweeted_status_result"] = {"result": original}
    assert read_x(repost)["description"] == f"{QUOTE}  Quoting @NASA: Tide tables for the week"


def test_a_post_of_one_image_is_an_image_post_of_its_full_size_image(read_x):
    found = read_x(answer("Our view", [photo(1)]))
    assert fetch.source_type(found) == "image post"
    assert max(found["thumbnails"], key=lambda t: t["width"]) | {"id": None} == {
        "id": None,
        "url": "https://pbs.twimg.com/media/photo1.jpg?name=orig",
        "width": 2048,
        "height": 1536,
    }


@pytest.mark.parametrize("media, items", [((photo(1), photo(2)), ["1", "2"]), ((photo(1), a_video(2)), ["1", "2"])])
def test_a_post_of_several_images_or_images_and_a_video_is_a_carousel_in_the_posts_order(read_x, media, items):
    found = read_x(answer("Two views", media))
    assert (fetch.source_type(found), [entry["id"] for entry in found["entries"]]) == ("carousel", items)


@pytest.mark.parametrize("link", ["https://example.com/blog/post", "https://x.com/someone/status/9"])
def test_a_post_whose_link_leads_to_a_page_or_another_x_post_is_read_as_the_post(read_x, link):
    found = read_x(answer("Read this https://t.co/x", links=[link]))
    assert ("url" in found, fetch.source_type(found), found["id"]) == (False, "text post", TWID)


@pytest.mark.parametrize(
    "link",
    ["https://www.youtube.com/watch?v=madeUpVid01", "https://instagr.am/p/Cabc/", "https://www.instagram.com/share/x/"],
)
def test_a_post_whose_link_leads_to_a_video_or_to_instagram_is_followed_there(read_x, link):
    found = read_x(answer("Watch https://t.co/y", links=[link]))
    assert (found["_type"], found["url"]) == ("url", link)


def test_x_is_asked_for_an_article_yt_dlp_leaves_out(read_x):
    from yt_dlp.extractor.twitter import TwitterIE

    asked = TwitterIE._build_graphql_query(TwitterIE(), TWID)
    assert asked["features"]["responsive_web_twitter_article_tweet_consumption_enabled"] is True
    assert asked["fieldToggles"]["withArticleRichContentState"] is True


# What X gives a logged out reader of an Article post, in the shape of its answer of 3 Dec 2026.
OPENING = "Today, we are excited to announce Articles, a new way to write and share long-form content with your"


def an_article(cover=True):
    made: dict[str, object] = {
        "rest_id": "1765821414056120320",
        "title": "Introducing Articles on X",
        "preview_text": OPENING,
    }
    if cover:
        image = {"original_img_url": "https://pbs.twimg.com/media/cover.jpg", "original_img_width": 2000}
        made["cover_media"] = {"media_id": "1765825664525946880", "media_info": image | {"original_img_height": 800}}
    return made


ARTICLE_LINK = "https://x.com/i/article/1765821414056120320"


def test_an_article_post_keeps_the_articles_title_opening_and_cover_and_says_the_rest_is_cut(read_x):
    found = read_x(answer("https://t.co/a", links=[ARTICLE_LINK], article=an_article()))
    assert fetch.source_type(found) == "image post"
    assert found["description"] == f'https://t.co/a  Article "Introducing Articles on X": {OPENING}'
    assert (
        max(found["thumbnails"], key=lambda t: t["width"])["url"] == "https://pbs.twimg.com/media/cover.jpg?name=orig"
    )
    assert found[fetch.X_ARTICLE] is True


@pytest.mark.parametrize("media, source_type, item", [((photo(1),), "image post", "1"), ((a_video(1),), "video", "1")])
def test_an_article_post_with_media_of_its_own_keeps_them_and_not_the_cover(read_x, media, source_type, item):
    found = read_x(answer("https://t.co/a", media, links=[ARTICLE_LINK], article=an_article()))
    assert (fetch.source_type(found), found["id"], found[fetch.X_ARTICLE]) == (source_type, item, True)


def test_an_article_with_no_cover_is_a_text_post_still_said_to_be_cut(read_x):
    found = read_x(answer("https://t.co/a", links=[ARTICLE_LINK], article=an_article(cover=False)))
    assert (fetch.source_type(found), found[fetch.X_ARTICLE]) == ("text post", True)


def test_a_post_with_no_article_is_not_said_to_be_cut(read_x):
    assert fetch.X_ARTICLE not in read_x(answer("Our view", [photo(1)]))
