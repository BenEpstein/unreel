import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://rumble.com/v4abcd1-a-title.html?mref=abc&mc=x", "https://rumble.com/v4abcd1-a-title.html?mc=x"),
        ("https://rumble.com/embed/v1xyz2/", "https://rumble.com/embed/v1xyz2/"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
