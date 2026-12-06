import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://clips.twitch.tv/AClipSlug-abc123", "https://clips.twitch.tv/AClipSlug-abc123"),
        ("https://www.twitch.tv/someone/clip/AClipSlug-abc123?t=5", "https://clips.twitch.tv/AClipSlug-abc123"),
        ("https://m.twitch.tv/clip/AClipSlug-abc123", "https://clips.twitch.tv/AClipSlug-abc123"),
        ("https://www.twitch.tv/videos/1234567890?t=1h2m3s", "https://www.twitch.tv/videos/1234567890"),
        ("https://m.twitch.tv/someone/v/1234567890", "https://www.twitch.tv/videos/1234567890"),
        ("https://www.twitch.tv/someone", "https://www.twitch.tv/someone"),
        ("https://clips.twitch.tv/embed?clip=AClipSlug", "https://clips.twitch.tv/embed?clip=AClipSlug"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
