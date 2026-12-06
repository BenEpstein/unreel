import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://www.dailymotion.com/video/x8abc12", "https://www.dailymotion.com/video/x8abc12"),
        ("https://dailymotion.com/embed/video/x8abc12?autoplay=1", "https://www.dailymotion.com/video/x8abc12"),
        ("https://touch.dailymotion.com/video/x8abc12_a-title_news", "https://www.dailymotion.com/video/x8abc12"),
        ("https://dai.ly/x8abc12", "https://www.dailymotion.com/video/x8abc12"),
        ("https://www.dailymotion.com/someone", "https://www.dailymotion.com/someone"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
