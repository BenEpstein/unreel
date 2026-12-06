import pytest

from unreel.source import source_for


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/posts/someone_a-title-activity-7123456789012345678-AbCd/?trk=public",
        "https://linkedin.com/feed/update/urn:li:activity:7123456789012345678",
        "https://www.linkedin.com/posts/someone_a-title-ugcPost-6850898786781339649-mM20",
        "https://m.linkedin.com/events/a-talk",
        "https://il.linkedin.com/posts/someone_a-title-activity-7123456789012345678-AbCd",
        "https://uk.linkedin.com/in/someone",
    ],
)
def test_every_linkedin_link_a_video_post_too_is_refused_before_any_request(url):
    with pytest.raises(SystemExit, match="does not read LinkedIn: its terms forbid"):
        source_for(url)


def test_a_host_that_only_ends_in_linkedin_is_not_linkedin():
    assert source_for("https://notlinkedin.com/posts/a").kind == "url"
