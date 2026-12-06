import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        (
            "https://www.dropbox.com/scl/fi/abc123/a.mp4?rlkey=k1&dl=0",
            "https://www.dropbox.com/scl/fi/abc123/a.mp4?rlkey=k1",
        ),
        (
            "https://dropbox.com/scl/fi/abc123/a.mp4?rlkey=k1&dl=1",
            "https://www.dropbox.com/scl/fi/abc123/a.mp4?rlkey=k1",
        ),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
