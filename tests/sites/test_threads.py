import pytest

from unreel.source import canonical_url


@pytest.mark.parametrize(
    "url",
    [
        "https://www.threads.com/@nasa/post/DAbc123",
        "https://www.threads.net/@nasa/post/DAbc123",
        "https://threads.net/@nasa/post/DAbc123?xmt=AQGz",
        "https://www.threads.com/@nasa/post/DAbc123?xmt=AQGz&slof=1&utm_source=x",
        "https://www.threads.net/@nasa/post/DAbc123/",
        "https://www.threads.com/@nasa/post/DAbc123/media",
    ],
)
def test_one_threads_post_is_one_link_on_either_host_and_shared_or_not(url):
    assert canonical_url(url) == "https://www.threads.com/@nasa/post/DAbc123"
