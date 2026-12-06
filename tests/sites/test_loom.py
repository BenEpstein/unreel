import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url, canonical",
    [
        (
            "https://www.loom.com/share/0123456789abcdef0123456789abcdef?sid=x",
            "https://www.loom.com/share/0123456789abcdef0123456789abcdef",
        ),
        (
            "https://loom.com/embed/0123456789abcdef0123456789abcdef",
            "https://www.loom.com/share/0123456789abcdef0123456789abcdef",
        ),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical
