"""Tests for account-grounded application answer drafting."""

import json
from pathlib import Path

import pytest

from jobpilot.core import application_answerer
from jobpilot.core.application_answerer import (
    PROFILE_PLACEHOLDER,
    TRUE_ACCOUNTS_PATH,
    ApplicationAnswerer,
)
from jobpilot.core.profile_store import UserProfile


class DummyProfileStore:
    def load(self) -> UserProfile:
        return UserProfile(
            first_name="Alex",
            last_name="Candidate",
            city="Springfield",
            state="IL",
            authorized_to_work=True,
            requires_sponsorship=False,
            years_of_experience=15,
            current_title="Independent Contractor",
        )


class EmptyProfileStore:
    def load(self) -> UserProfile:
        return UserProfile()


@pytest.fixture
def answerer(tmp_path: Path) -> ApplicationAnswerer:
    # Keep the same drafting checks available on a clean checkout and CI.
    accounts = TRUE_ACCOUNTS_PATH
    if not accounts.exists():
        accounts = _write_accounts(
            tmp_path,
            {
                "accounts": [
                    {
                        "id": "jobpilot",
                        "title": "JobPilot",
                        "summary": "I tested browser automation with Playwright.",
                        "skills": [
                            "browser automation",
                            "agentic workflows",
                            "workflow tooling",
                        ],
                        "tags": ["headline", "ai"],
                    },
                    {
                        "id": "view-field-service",
                        "title": "View field service work",
                        "summary": "I tested equipment on site and documented failures.",
                        "skills": [
                            "client travel",
                            "deployment",
                            "production debugging",
                        ],
                        "tags": ["field-primary"],
                    },
                    {
                        "id": "other",
                        "title": "Unrelated example",
                        "summary": "I sorted books.",
                    },
                ]
            },
        )
    return ApplicationAnswerer(
        profile_store=DummyProfileStore(), accounts_path=accounts, use_bro=False
    )


def _write_accounts(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "true_accounts.json"
    path.write_text(json.dumps(payload))
    return path


def test_drafts_why_answer_from_true_accounts(answerer):
    jd = "Build agentic workflows, partner with clients, travel, demo progress, and turn feedback into product improvements."
    draft = answerer.draft(
        "Why are you interested in this role?",
        jd_text=jd,
        company="titan-ai",
        title="Forward Deployed Engineer - Applied AI Focus",
    )

    assert "Titan AI" in draft.answer
    assert "JobPilot" in draft.answer
    assert "View field service work" in draft.answer
    assert "direct customer contact" not in draft.answer
    assert draft.source == "fallback"


def test_browser_automation_question_uses_jobpilot_account(answerer):
    draft = answerer.draft(
        "Describe your experience with browser automation.",
        jd_text="This role uses browser automation, integrations, and workflow tooling.",
        company="example-ai",
        title="Automation Engineer",
    )

    assert "JobPilot" in draft.answer
    assert "Chrome DevTools Protocol" in draft.answer or "Playwright" in draft.answer
    assert "paid users" not in draft.answer.lower()


def test_account_selection_prioritizes_field_work_for_forward_deployed_roles(answerer):
    accounts = answerer.select_accounts(
        "Tell us about your customer-facing experience.",
        jd_text="Client travel, deployment, customer feedback, and production debugging.",
        company="titan-ai",
        title="Forward Deployed Engineer",
    )

    ids = [account.id for account in accounts]
    assert "view-field-service" in ids


def test_background_answer_uses_placeholder_when_no_profile_data(tmp_path):
    accounts_path = _write_accounts(
        tmp_path,
        {"accounts": [{"id": "first-job", "title": "Something I did once"}]},
    )
    answerer = ApplicationAnswerer(
        profile_store=EmptyProfileStore(),
        accounts_path=accounts_path,
        use_bro=False,
    )

    draft = answerer.draft("Tell me about yourself.")

    assert draft.answer == PROFILE_PLACEHOLDER
    assert "jobpilot profile --edit" in draft.answer


def test_background_answer_built_from_profile_and_accounts(tmp_path):
    accounts_path = _write_accounts(
        tmp_path,
        {
            "accounts": [
                {
                    "id": "clinic-scheduler",
                    "title": "Improved scheduling at a community clinic",
                    "summary": "Built a scheduling tracker that cut patient wait times at a community clinic.",
                    "skills": ["scheduling", "operations"],
                }
            ]
        },
    )

    class SyntheticProfileStore:
        def load(self) -> UserProfile:
            return UserProfile(
                first_name="Riley",
                last_name="Nguyen",
                current_title="Operations Coordinator",
                years_of_experience=7,
            )

    answerer = ApplicationAnswerer(
        profile_store=SyntheticProfileStore(),
        accounts_path=accounts_path,
        use_bro=False,
    )

    draft = answerer.draft("Tell me about yourself.")

    assert "an Operations Coordinator" in draft.answer
    assert "7+ years" in draft.answer
    assert "I built a scheduling tracker" in draft.answer


def test_background_answer_prefers_stored_background_summary(tmp_path):
    accounts_path = _write_accounts(
        tmp_path,
        {
            "narrative": {
                "background_summary": "I am a synthetic test person who fixes things."
            },
            "accounts": [{"id": "first-job", "title": "Something I did once"}],
        },
    )
    answerer = ApplicationAnswerer(
        profile_store=EmptyProfileStore(),
        accounts_path=accounts_path,
        use_bro=False,
    )

    draft = answerer.draft("Tell me about yourself.")

    assert draft.answer == "I am a synthetic test person who fixes things."


def test_account_tags_drive_selection_and_field_narrative(tmp_path):
    accounts_path = _write_accounts(
        tmp_path,
        {
            "accounts": [
                {
                    "id": "desk-job",
                    "title": "Ran reporting at a desk job",
                    "summary": "Built weekly reports for a regional office.",
                    "tags": ["headline"],
                },
                {
                    "id": "site-visits",
                    "title": "Handled on-site equipment installs",
                    "summary": "Worked as an installer visiting customer sites.",
                    "label": "my on-site install work",
                    "tags": ["field-primary"],
                },
            ]
        },
    )
    answerer = ApplicationAnswerer(
        profile_store=EmptyProfileStore(),
        accounts_path=accounts_path,
        use_bro=False,
    )

    selected = answerer.select_accounts(
        "Why are you interested?",
        jd_text="Frequent customer travel and on-site deployment.",
        title="Field Technician",
    )
    assert selected[0].id == "site-visits"

    draft = answerer.draft(
        "Why are you interested in this role?",
        jd_text="Frequent customer travel and on-site deployment.",
        title="Field Technician",
    )
    assert "my on-site install work" in draft.answer


def test_module_contains_no_author_identity():
    source = Path(application_answerer.__file__).read_text()
    for fragment in (
        "Navy",
        "Vartabedian",
        "View, Inc",
        "view-field-service",
        "christie",
        "atxbro",
        "columbia",
        "field engineering",
    ):
        assert fragment.lower() not in source.lower(), (
            f"author literal {fragment!r} still in module"
        )


def test_blank_authorization_is_not_a_claim_in_generated_materials(answerer):
    from jobpilot.core.job_scorer import JobScorer
    from jobpilot.core.resume_tailor import ResumeTailor

    prompt = answerer._build_prompt(
        "Can you work here?",
        profile=UserProfile(),
        accounts=[],
        jd_text="",
        company="Example",
        title="Engineer",
        max_words=100,
    )
    assert "US work authorized: unknown" in prompt
    assert "Requires sponsorship: unknown" in prompt
    assert "without sponsorship" not in ResumeTailor._work_auth_line(
        UserProfile(authorized_to_work=True)
    )
    _, risk = JobScorer._score_work_auth(
        None, None, "Must be authorized to work in the US"
    )
    assert not risk
