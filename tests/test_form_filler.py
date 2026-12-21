"""Retired browser entry points must fail before touching any live page."""

from unittest.mock import patch

import pytest

from jobpilot.core.form_filler import fill_application, submit_application
from jobpilot.core.profile_store import UserProfile
from jobpilot.core.server import _bookmarklet_js, _bookmarklet_profile


@pytest.mark.asyncio
async def test_legacy_form_filler_cannot_connect_or_submit():
    with patch("playwright.async_api.BrowserType.connect_over_cdp") as connect:
        result = await fill_application(
            "https://example.test/jobs/123", "Engineer", "Example", UserProfile()
        )
        assert not result.success and not result.filled_fields
        assert "disabled" in result.error
        assert result.final_url is None
        submitted, message = await submit_application()
        assert not submitted and "disabled" in message
        connect.assert_not_called()


@pytest.mark.parametrize("authorized", [None, True, False])
def test_contact_only_bookmarklet_omits_sensitive_answers(authorized):
    profile = UserProfile(
        authorized_to_work=authorized,
        first_name="Sample  Applicant",
        custom_answers={"citizenship": "PRIVATE-ANSWER"},
    )
    assert profile.requires_sponsorship is None
    assert UserProfile().authorized_to_work is None
    with patch("jobpilot.core.server.get_profile_store") as store:
        store.return_value.load.return_value = profile
        payload = _bookmarklet_profile()
        script = _bookmarklet_js()
    assert (
        not {"authorized_to_work", "requires_sponsorship", "custom_answers"}
        & payload.keys()
    )
    assert "PRIVATE-ANSWER" not in script
    assert "Sample  Applicant" in script
