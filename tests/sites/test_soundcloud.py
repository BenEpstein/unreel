import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://m.soundcloud.com/someone/a-track?si=x", "https://soundcloud.com/someone/a-track"),
        ("https://www.soundcloud.com/someone/a-track", "https://soundcloud.com/someone/a-track"),
        ("https://on.soundcloud.com/AbC123", "https://on.soundcloud.com/AbC123"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
