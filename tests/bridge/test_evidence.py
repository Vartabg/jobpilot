import sqlite3
from dataclasses import replace

from typer.testing import CliRunner

from jobpilot.bridge.cli import app
from jobpilot.engine.adapters.sqlite_ledger import SQLiteLedger
from jobpilot.engine.adapters.toml_settings import render_settings
from jobpilot.engine.domain import (
    FitSettings,
    Listing,
    LocationRules,
    Posting,
    Rules,
    Settings,
    Targets,
)


def test_private_shortlist(tmp_path):
    events = tmp_path / "events.csv"
    settings = tmp_path / "jobpilot.toml"
    ledger = tmp_path / "opportunities.db"
    tracker = tmp_path / "applications.db"
    cfg = Settings(
        targets=Targets(
            demonstrated=("Python", "API", "SQL"),
            transferable=("customers", "support"),
            goals=("Python", "API", "SQL"),
            review_terms=("privacy experience",),
        ),
        rules=Rules(
            location=LocationRules(home=("Seattle, WA",), require_city_state=True)
        ),
        fit=FitSettings(evidence_ranking=True),
    )
    settings.write_text(render_settings(cfg))
    with SQLiteLedger(ledger) as db:
        for n, title in enumerate(
            ["Old", "Attempted", "Fresh", "Field Service Engineer", "Held", "Same-ID"]
        ):
            listing = Listing("Demo", title, url=f"https://jobs.ashbyhq.com/demo/{n}")
            role = db.upsert(listing, seen_at="2026-12-10T14:00:00Z")
            text = "Build Python API tools for customers.\nDebug SQL support issues.\nRequirements:\n- 1 year of experience."
            if title == "Held":
                text += "\n- Hands-on privacy experience."
            db.save_posting(
                role.id,
                Posting(
                    listing, text, locations=("Denver, CO", "Boston, MA", "Seattle, WA")
                ),
                fetched_at=role.first_seen,
            )

    def run(*args):
        return CliRunner().invoke(
            app,
            [*args, "--settings", str(settings), "--ledger", str(ledger)],
            terminal_width=200,
        )

    assert "pending" in run("ranked").output
    cfg = replace(cfg, fit=replace(cfg.fit, application_events=str(events)))
    settings.write_text(render_settings(cfg))
    events.write_text(
        "company,posting_url_or_requisition_id,status\nDemo,https://jobs.ashbyhq.com/demo/0/application,submission_unverified\nDemo,5,confirmed\n"
    )
    assert run("ranked").exit_code == 1
    assert not tracker.exists()
    db = sqlite3.connect(tracker)
    db.execute("create table applications(company text, job_url text)")
    db.execute(
        "insert into applications values ('Demo','https://jobs.ashbyhq.com/demo/1')"
    )
    db.commit()
    db.close()
    assert run("fit").exit_code == 0
    ranked = run("ranked")
    assert ranked.exit_code == 0, ranked.output
    assert all(s in ranked.output for s in ("Fresh", "A+", "Seattle, WA", "Proof"))
    assert not any(
        s in ranked.output
        for s in ("Old", "Attempted", "Same-ID", "Held", "Field Service Engineer")
    )
    service = run("ranked", "--field-service")
    assert (
        service.exit_code == 0
        and "Field Service" in service.output
        and "Fresh" not in service.output
    )
    assert "Held" in run("fits").output
    events.write_text(
        events.read_text() + "Demo,https://jobs.ashbyhq.com/demo/2,confirmed\n"
    )
    assert "Fresh" not in run("ranked").output
