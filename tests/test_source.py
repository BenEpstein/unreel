import pytest

from unreel.sites import SITES, bare
from unreel.source import canonical_url, source_for


@pytest.mark.parametrize(
    "url, canonical",
    [
        ("https://Example.com/talk?id=7&utm_source=mail#part", "https://example.com/talk?id=7"),
        ("https://example.com/v?sig=abc&si=share", "https://example.com/v?sig=abc"),
        ("https://a.com/#/v/1", "https://a.com/#/v/1"),
    ],
)
def test_canonical_url(url, canonical):
    assert canonical_url(url) == canonical
    assert canonical_url(canonical) == canonical


def test_file_id_comes_from_its_bytes_wherever_it_sits(tmp_path):
    first, second = tmp_path / "a.opus", tmp_path / "b.opus"
    first.write_bytes(b"same bytes")
    second.write_bytes(b"same bytes")
    assert source_for(str(first)).id == source_for(str(second)).id == "58100dc8fc06562c"


def test_no_host_belongs_to_two_sites():
    hosts = [host for site in SITES for host in site.hosts]
    assert sorted(hosts) == sorted(set(hosts))


def test_every_site_names_its_hosts_bare_and_the_reader_its_failure_words_are_judged_on():
    assert [host for site in SITES for host in site.hosts if bare(host) != host] == []
    assert [site.hosts for site in SITES if site.errors and not site.reader] == []


@pytest.mark.parametrize("word", [word for site in SITES for word in site.tracking])
def test_a_sites_own_tracking_word_is_kept_on_a_link_of_no_site(word):
    assert canonical_url(f"https://example.com/v?{word}=1") == f"https://example.com/v?{word}=1"


def test_a_link_with_no_host_is_no_sites_and_none_refuses_it():
    assert source_for("https:///watch?v=aaaaaaaaaaa").ref == "https:///watch?v=aaaaaaaaaaa"
