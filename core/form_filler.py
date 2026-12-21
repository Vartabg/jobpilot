"""Compatibility boundary for retired browser automation.

Applications are prepared locally and submitted manually. Importing this
module must not start a browser or connect to an existing browser session.
"""

from dataclasses import dataclass, field

from jobpilot.core.profile_store import UserProfile

DISALLOWED_FORM_LOCATION_PATTERNS = (
    "authorized to work in the uk",
    "authorised to work in the uk",
    "authorized to work in united kingdom",
    "authorised to work in united kingdom",
    "eligible to work in the uk",
    "eligible to work in united kingdom",
    "work in the uk",
    "work in united kingdom",
    "based in the uk",
    "based in united kingdom",
    "commuting distance of london",
    "london office",
    "based in germany",
    "work in germany",
    "professional fluency in german",
    "commuting distance of munich",
    "munich office",
)


@dataclass
class FillResult:
    success: bool
    filled_fields: list[str] = field(default_factory=list)
    skipped_fields: list[str] = field(default_factory=list)
    error: str | None = None
    stopped_before_submit: bool = True
    final_url: str | None = None
    final_title: str | None = None


def _detect_disallowed_form_location(text: str) -> str | None:
    normalized = " ".join((text or "").lower().split())
    for pattern in DISALLOWED_FORM_LOCATION_PATTERNS:
        if pattern in normalized:
            return pattern
    return None


async def fill_application(
    job_url: str,
    job_title: str,
    company: str,
    profile: UserProfile,
    cdp_port: int = 9222,
) -> FillResult:
    """Fail closed for callers of the former CDP entry point."""
    return FillResult(
        success=False,
        error="Automated form filling is disabled. Use jobpilot apply for manual steps.",
    )


async def submit_application(cdp_port: int = 9222) -> tuple[bool, str]:
    """Legacy callers cannot submit applications programmatically."""
    return (
        False,
        "Auto-submit disabled: you must click the final submit button yourself.",
    )
