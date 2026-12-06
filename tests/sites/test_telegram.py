import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://t.me/Some_Channel/123", "https://t.me/some_channel/123"),
        ("http://t.me/some_channel/123/", "https://t.me/some_channel/123"),
        ("https://t.me/some_channel/123?single", "https://t.me/some_channel/123"),
        ("https://t.me/some_channel/123?embed=1", "https://t.me/some_channel/123"),
        ("https://www.t.me/some_channel/123", "https://t.me/some_channel/123"),
        ("https://telegram.me/some_channel/123", "https://t.me/some_channel/123"),
        ("https://t.me/s/some_channel/123", "https://t.me/some_channel/123"),
        ("https://t.me/some_channel/123?comment=5", "https://t.me/some_channel/123?comment=5"),
        ("https://t.me/c/1234567890/56", "https://t.me/c/1234567890/56"),
        ("https://t.me/some_channel", "https://t.me/some_channel"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
