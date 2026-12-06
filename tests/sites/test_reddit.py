import pytest

from unreel.source import source_for


@pytest.mark.parametrize(
    "url",
    [
        "https://www.reddit.com/r/space/comments/1abcde/a_title/?share_id=x",
        "https://old.reddit.com/r/space/comments/1abcde/a_title/",
        "https://redd.it/1abcde",
        "https://sh.reddit.com/r/space/comments/1abcde/a_title/",
        "https://www.redditmedia.com/r/space/comments/1abcde/a_title/",
        "https://v.redd.it/abc123",
        "https://i.redd.it/abc123.jpeg",
        "https://preview.redd.it/abc123.jpeg?width=640",
        "https://de.reddit.com/r/space/comments/1abcde/a_title/",
        "https://pay.reddit.com/r/space/comments/1abcde/a_title/",
    ],
)
def test_every_reddit_link_a_video_too_is_refused_before_any_request(url):
    with pytest.raises(SystemExit, match=r"does not read Reddit: .* logged in"):
        source_for(url)
