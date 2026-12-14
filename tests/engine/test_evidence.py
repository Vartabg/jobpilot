from dataclasses import replace

import pytest

from jobpilot.engine.adapters.fit_graph import GraphFit
from jobpilot.engine.adapters.rules_fit import RulesFit
from jobpilot.engine.adapters.sqlite_ledger import SQLiteLedger
from jobpilot.engine.adapters.toml_settings import TomlSettings, render_settings
from jobpilot.engine.domain import (
    FitSettings,
    Listing,
    LocationRules,
    Posting,
    Rules,
    Settings,
    Targets,
    Workplace,
    screen,
)
from jobpilot.engine.domain.fit import EVIDENCE_FIT, Fit, ModelError, assess_with_rules
from jobpilot.engine.domain.rubric import evaluate, grade
from jobpilot.engine.service.fit import assess_fits, current_grades

NOW = "2026-12-12T14:35:00+00:00"
CITIES = (
    "Austin, TX",
    "San Francisco, CA",
    "Portland, OR",
    "Columbus, OH",
    "Seattle, WA",
    "San Diego, CA",
)
CONFIG = Settings(
    targets=Targets(
        titles=("Software Engineer",),
        skills=("Python",),
        demonstrated=(
            "Python|FastAPI",
            "SQL",
            "API|APIs",
            "private-example",
            "commissioning",
        ),
        transferable=("customer|customers", "troubleshoot|debug"),
        goals=("API|APIs", "Python|scripting", "AI agents"),
        review_terms=("privacy experience|trust and safety",),
    ),
    rules=Rules(location=LocationRules(home=CITIES, require_city_state=True)),
    fit=FitSettings(evidence_ranking=True),
)
TEXT = """Responsibilities:
- Build Python APIs for customers.
- Debug SQL queries and troubleshoot API responses.
Requirements:
- 1–3 years of experience in implementation.
Benefits:
- Mentorship and training.
"""


def job(text=TEXT, *, locations=("Austin, TX",), title="Workflow Analyst", key="abc"):
    listing = Listing("Example", title, url=f"https://jobs.ashbyhq.com/demo/{key}")
    return Posting(listing, text, Workplace.HYBRID, locations)


def test_config_roundtrip(tmp_path):
    path = tmp_path / "jobpilot.toml"
    path.write_text(render_settings(CONFIG))
    assert TomlSettings(path).load() == (CONFIG, [])


@pytest.mark.parametrize(
    ("points", "letter"),
    [
        (100, "A+"),
        (95, "A+"),
        (94, "A"),
        (85, "A"),
        (84, "B"),
        (75, "B"),
        (74, "C"),
        (65, "C"),
        (64, "D"),
        (0, "D"),
    ],
)
def test_boundaries(points, letter):
    assert grade(points) == letter


def test_transfer_and_real_work_outweigh_title():
    strong = assess_with_rules(job(), CONFIG)
    assert strong.title_relevance < 0.5
    assert strong.card.grade == "A"
    assert strong.card.total == 93
    assert strong.to_dict()["score"] == 93 and strong.to_dict()["grade"] == "A"
    assert Fit.from_dict(strong.to_dict()) == strong
    assert evaluate(replace(job(), compensation="$80k - $125k"), CONFIG).grade == "A+"
    weak = assess_with_rules(
        job(
            "About us:\nWe use Python, APIs and SQL for our customers.",
            title="Software Engineer",
        ),
        CONFIG,
    )
    assert weak.card.total < 65
    assert weak.card.hold
    old = strong.to_dict()
    del old["card"]
    assert Fit.from_dict(old).card is None


def test_distinct_work_and_terms_only():
    line = "Build Python services using Python and FastAPI.\n"
    card = evaluate(job(line * 3), CONFIG)
    assert (card.demonstrated, card.duties, card.transferable) == (10, 10, 0)
    assert evaluate(job("Uncapped commission on sales."), CONFIG).demonstrated == 0
    assert (
        evaluate(
            job(
                "Our platform helps customers build Python APIs.\nManage office inventory."
            ),
            CONFIG,
        ).duties
        == 0
    )
    assert evaluate(job(title="Field Service Technician"), CONFIG).field_service
    assert not evaluate(job(title="Associate Field Engineer"), CONFIG).field_service


@pytest.mark.parametrize(
    "line",
    [
        "Python and an active RN license",
        "Hands-on privacy experience",
        "Kubernetes expertise required",
        "Must have a professional certification",
    ],
)
def test_required_review_even_with_high_score(line):
    text = TEXT + "\nRequirements:\n- " + line
    assert assess_with_rules(job(text), CONFIG).card.hold
    assert not assess_with_rules(
        job(TEXT + "\nPreferred:\n- " + line), CONFIG
    ).card.hold


def test_mandatory_clause_and_equivalency():
    assert evaluate(job("Must have an RN license and Python."), CONFIG).hold
    assert not evaluate(
        job(TEXT + "\nRequirements:\n- Degree or equivalent work experience"), CONFIG
    ).hold
    assert evaluate(
        job(TEXT + "\nRequirements:\n- Python and a license required, SQL preferred."),
        CONFIG,
    ).hold


def test_graph_fallback_checks_low_title_and_keeps_evidence_local():
    class Down:
        name = "test"
        calls = 0

        def generate_json(self, prompt, *, schema):
            self.calls += 1
            assert "private-example" not in prompt
            raise ModelError("unavailable")

    model = Down()
    p = job(TEXT + "\nRequirements:\n- Python and an active RN license")
    fit = GraphFit(model).assess(p, CONFIG)
    assert model.calls and fit.card.hold
    assert fit.card == evaluate(p, CONFIG)
    assert "private-example" not in str(fit.to_dict())


@pytest.mark.parametrize(
    "site",
    [
        *CITIES,
        "Austin, Texas",
        "Seattle, Washington (Hybrid)",
        "Portland, Oregon, USA",
        "New York, NY | San Francisco, CA",
    ],
)
def test_later_approved_site(site):
    result = screen(job(locations=("New York, NY", "Miami, FL", site)), CONFIG)
    assert result.passed and result.checks[0].detail in CITIES


@pytest.mark.parametrize(
    "site",
    [
        "",
        "US Remote",
        "California",
        "Austin",
        "Seattle, WA territory",
        "Portland, ME",
        "Columbus, GA",
        "South San Francisco, CA",
        "San Diego County, CA",
        "Greater Seattle, WA",
        "Remote - Austin, TX",
    ],
)
def test_exact_city_state(site):
    assert not screen(job(locations=(site,)), CONFIG).passed


def test_remote_only_is_ineligible():
    assert not screen(replace(job(), workplace=Workplace.REMOTE), CONFIG).passed


def save(db, p):
    role = db.upsert(p.listing, seen_at=NOW)
    db.save_posting(role.id, p, fetched_at=NOW)
    return role


def test_limited_run_stale_inputs_and_return_to_original(tmp_path):
    with SQLiteLedger.in_data_dir(tmp_path) as db:
        role = save(db, job())
        save(db, job("Sell furniture", title="Software Engineer", key="other"))
        assert assess_fits(db, RulesFit(), CONFIG, now=NOW, limit=1).assessed == 1
        assert db.latest_assessment(role.id, EVIDENCE_FIT).result["card"]
        rows = current_grades(db, settings=CONFIG)
        assert rows[0].score == 93 and not rows[1].judged
        assert assess_fits(db, RulesFit(), CONFIG, now=NOW).up_to_date == 1
        assert len(current_grades(db, settings=CONFIG)) == 1
        assert len(current_grades(db, settings=CONFIG, include_held=True)) == 2
        moved = replace(
            CONFIG,
            rules=Rules(
                location=LocationRules(home=("Portland, OR",), require_city_state=True)
            ),
        )
        assert current_grades(db, settings=moved) == []
        other = replace(CONFIG, targets=replace(CONFIG.targets, goals=()))
        assert all(not row.judged for row in current_grades(db, settings=other))
        assess_fits(db, RulesFit(), other, now=NOW)
        assert current_grades(db, settings=other)[0].score == 83
        assess_fits(db, RulesFit(), CONFIG, now=NOW)
        assert current_grades(db, settings=CONFIG)[0].score == 93
        save(db, job(TEXT + "Extra detail."))
        assert not current_grades(db, settings=CONFIG)[0].judged
