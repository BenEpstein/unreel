import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://www.ted.com/talks/someone_a_title", "https://www.ted.com/talks/someone_a_title"),
        ("https://ted.com/talks/someone_a_title?language=en", "https://www.ted.com/talks/someone_a_title"),
        ("https://embed.ted.com/talks/someone_a_title", "https://www.ted.com/talks/someone_a_title"),
        ("https://www.ted.com/talks/lang/he/someone_a_title", "https://www.ted.com/talks/someone_a_title"),
        ("https://www.ted.com/playlists/1/a_list", "https://www.ted.com/playlists/1/a_list"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
