import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://www.facebook.com/watch/?v=1234567890", "https://www.facebook.com/watch/?v=1234567890"),
        ("https://m.facebook.com/watch?v=1234567890&mibextid=abc", "https://www.facebook.com/watch/?v=1234567890"),
        ("https://web.facebook.com/video.php?v=1234567890", "https://www.facebook.com/watch/?v=1234567890"),
        ("https://www.facebook.com/someone/videos/1234567890/", "https://www.facebook.com/watch/?v=1234567890"),
        ("https://www.facebook.com/someone/videos/a-title/1234567890", "https://www.facebook.com/watch/?v=1234567890"),
        ("https://www.facebook.com/reel/1234567890?mibextid=abc", "https://www.facebook.com/watch/?v=1234567890"),
        ("https://m.facebook.com/share/v/AbC123/?mibextid=abc", "https://www.facebook.com/share/v/AbC123/"),
        ("https://www.facebook.com/someone/posts/pfbid0abc", "https://www.facebook.com/someone/posts/pfbid0abc"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
