"""
Tests for ApplicationTracker — SQLite-backed job application deduplication and tracking.
"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from jobpilot.core import application_tracker
from jobpilot.core.application_tracker import ApplicationTracker


@pytest.fixture()
def tracker(tmp_path: Path) -> ApplicationTracker:
    return ApplicationTracker(data_dir=tmp_path)


class TestMarkAndQuery:
    def test_mark_started(self, tracker: ApplicationTracker):
        tracker.mark_started("https://linkedin.com/jobs/view/123", "SWE", "Acme")
        assert tracker.has_applied("https://linkedin.com/jobs/view/123") is True
        assert tracker.get_status("https://linkedin.com/jobs/view/123") == "started"

    def test_has_applied_false_for_unknown(self, tracker: ApplicationTracker):
        assert tracker.has_applied("https://example.com/unknown") is False

    def test_mark_submitted(self, tracker: ApplicationTracker):
        tracker.mark_started("https://linkedin.com/jobs/view/1", "SWE", "Acme")
        tracker.mark_submitted("https://linkedin.com/jobs/view/1")
        assert tracker.get_status("https://linkedin.com/jobs/view/1") == "submitted"

    def test_mark_abandoned(self, tracker: ApplicationTracker):
        tracker.mark_started("https://linkedin.com/jobs/view/2", "PM", "Corp")
        tracker.mark_abandoned("https://linkedin.com/jobs/view/2", step_reached=3)
        assert tracker.get_status("https://linkedin.com/jobs/view/2") == "abandoned"

    def test_url_normalization_strips_query(self, tracker: ApplicationTracker):
        tracker.mark_started("https://linkedin.com/jobs/view/99?ref=feed", "Job", "Co")
        assert tracker.has_applied("https://linkedin.com/jobs/view/99") is True

    def test_duplicate_start_preserves_outcome_and_metadata(
        self, tracker: ApplicationTracker
    ):
        tracker.mark_started("https://linkedin.com/jobs/view/5", "Old Title", "Old Co")
        tracker.mark_submitted("https://linkedin.com/jobs/view/5")
        tracker.mark_started("https://linkedin.com/jobs/view/5", "New Title", "New Co")
        (row,) = tracker.get_recent()
        assert (row.status, row.job_title, row.company) == (
            "submitted",
            "Old Title",
            "Old Co",
        )

    def test_log_application_without_url_uses_synthetic_url(
        self, tracker: ApplicationTracker
    ):
        app = tracker.log_application(
            company="Titan AI",
            title="Forward Deployed Engineer",
            status="applied",
            applied_at="2026-06-02",
        )

        assert app.job_url.startswith("manual://titan-ai-forward-deployed-engineer/")
        assert tracker.has_applied(app.job_url) is True
        assert tracker.company_status("Titan AI") == "applied"

    def test_repeat_manual_log_without_a_title(self, tracker):
        first = tracker.log_application("Acme", status="applied")
        repeat = tracker.log_application("Acme", status="interview")
        assert repeat.job_url == first.job_url
        assert tracker.get_status(first.job_url) == "interview"
        assert tracker.get_stats()["total"] == 1

    def test_log_application_idempotent_by_company_title(
        self, tracker: ApplicationTracker
    ):
        tracker.log_application(
            company="Titan AI",
            title="Forward Deployed Engineer",
            status="applied",
        )
        tracker.log_application(
            company="titan ai",
            title="Forward Deployed Engineer",
            status="interview",
        )

        recent = tracker.get_recent(limit=10)
        assert len(recent) == 1
        assert recent[0].status == "interview"
        assert tracker.company_status("Titan AI") == "interview"

    def test_log_application_without_url_preserves_existing_real_url(
        self, tracker: ApplicationTracker
    ):
        tracker.log_application(
            company="Titan AI",
            title="Forward Deployed Engineer",
            url="https://jobs.ashbyhq.com/titan-ai/123?utm=x",
            status="applied",
        )
        app = tracker.log_application(
            company="Titan AI",
            title="Forward Deployed Engineer",
            status="interview",
        )

        assert app.job_url == "https://jobs.ashbyhq.com/titan-ai/123"
        assert (
            tracker.get_status("https://jobs.ashbyhq.com/titan-ai/123") == "interview"
        )

    def test_log_application_rejects_unknown_status(self, tracker: ApplicationTracker):
        with pytest.raises(ValueError):
            tracker.log_application(company="Titan AI", status="maybe")

    def test_log_application_url_owned_by_other_row(self, tracker: ApplicationTracker):
        """Regression: re-logging with a URL another row already owns must not
        raise sqlite3.IntegrityError — the URL-owning row is the same
        application and should be updated instead."""
        # Row 1: manual application with a synthetic URL.
        tracker.log_application(company="Acme", title="Engineer", status="applied")
        # Row 2: a started application that owns the real URL.
        tracker.mark_started("https://jobs.example.com/123", "Engineer", "Acme Inc")

        # Re-log row 1's company+title, now pointing at row 2's URL.
        app = tracker.log_application(
            company="Acme",
            title="Engineer",
            url="https://jobs.example.com/123",
            status="interview",
        )

        assert app.job_url == "https://jobs.example.com/123"
        assert tracker.get_status("https://jobs.example.com/123") == "interview"
        assert tracker.company_status("Acme") == "interview"

    def test_log_application_prefers_exact_url_match(self, tracker: ApplicationTracker):
        """When both a URL match and a company+title match exist, the URL row wins."""
        tracker.log_application(company="Acme", title="Engineer", status="applied")
        tracker.mark_started("https://jobs.example.com/9", "Engineer", "Acme")

        tracker.log_application(
            company="Acme",
            title="Engineer",
            url="https://jobs.example.com/9",
            status="rejected",
        )

        assert tracker.get_status("https://jobs.example.com/9") == "rejected"
        # The synthetic-URL row was not the one updated.
        synthetic = [
            a for a in tracker.get_recent(limit=10) if a.job_url.startswith("manual://")
        ]
        assert len(synthetic) == 1
        assert synthetic[0].status == "applied"

    def test_log_application_rejects_ambiguous_company_title(
        self, tracker: ApplicationTracker
    ):
        tracker.mark_started("https://jobs.example.com/old", "Engineer", "Acme")
        tracker.mark_started("https://jobs.example.com/new", "Engineer", "Acme")

        with pytest.raises(ValueError, match="Supply the application URL"):
            tracker.log_application(company="Acme", title="Engineer", status="applied")

        assert tracker.get_status("https://jobs.example.com/new") == "started"
        assert tracker.get_status("https://jobs.example.com/old") == "started"

    @pytest.mark.parametrize(
        ("first", "second", "variant"),
        [
            (
                "https://www.indeed.com/viewjob?jk=first",
                "https://www.indeed.com/viewjob?jk=second",
                "https://www.indeed.com/rc/clk?jk=first&fromage=2",
            ),
            (
                "https://example.com/careers?gh_jid=1",
                "https://example.com/careers?gh_jid=2",
                "https://example.com/careers?gh_jid=1&utm_source=feed",
            ),
            (
                "https://jobs.lever.co/acme/first",
                "https://jobs.lever.co/acme/second",
                "https://jobs.lever.co/acme/first/apply",
            ),
        ],
    )
    def test_distinct_requisitions_keep_status(self, tracker, first, second, variant):
        tracker.log_application("Acme", "Engineer", first, "interview")
        assert not tracker.has_applied(second)
        tracker.log_application("Acme", "Engineer", second, "rejected")
        tracker.mark_started(variant, "Different title", "Other company")

        assert tracker.get_status(variant) == "interview"
        assert tracker.get_status(second) == "rejected"
        assert tracker.get_stats()["total"] == 2

    @pytest.mark.parametrize("status", ["submitted", "interview", "rejected"])
    def test_repeat_confirmation_preserves_outcome(self, tracker, status):
        url = "https://jobs.lever.co/acme/first"
        tracker.log_application("Acme", "Engineer", url, status)
        tracker.mark_applied(url, "Other title", "Other company")
        tracker.mark_abandoned(url)
        (row,) = tracker.get_recent()
        assert (row.status, row.job_title, row.company) == (status, "Engineer", "Acme")

    def test_submission_confirmation_preserves_interview(self, tracker):
        url = "https://jobs.lever.co/acme/first"
        tracker.log_application("Acme", "Engineer", url, "interview")
        tracker.mark_submitted(url)
        assert tracker.get_status(url) == "interview"


class TestRecent:
    def test_get_recent(self, tracker: ApplicationTracker):
        tracker.mark_started("https://job/1", "Job A", "Co A")
        tracker.mark_started("https://job/2", "Job B", "Co B")
        recent = tracker.get_recent(limit=10)
        assert len(recent) == 2

    def test_get_recent_respects_limit(self, tracker: ApplicationTracker):
        for i in range(5):
            tracker.mark_started(f"https://job/{i}", f"Job {i}", "Co")
        recent = tracker.get_recent(limit=3)
        assert len(recent) == 3


class TestStats:
    def test_empty_stats(self, tracker: ApplicationTracker):
        stats = tracker.get_stats()
        assert stats["total"] == 0
        assert stats["submitted"] == 0

    def test_stats_counts(self, tracker: ApplicationTracker):
        tracker.mark_started("https://job/1", "A")
        tracker.mark_submitted("https://job/1")
        tracker.mark_started("https://job/2", "B")
        tracker.mark_abandoned("https://job/2")
        tracker.mark_started("https://job/3", "C")

        stats = tracker.get_stats()
        assert stats["total"] == 3
        assert stats["submitted"] == 1
        assert stats["abandoned"] == 1
        assert stats["in_progress"] == 1

    def test_stats_include_organizer_statuses(self, tracker: ApplicationTracker):
        tracker.log_application("A", status="applied")
        tracker.log_application("B", status="rejected")
        tracker.log_application("C", status="interview")

        stats = tracker.get_stats()
        assert stats["applied"] == 1
        assert stats["rejected"] == 1
        assert stats["interview"] == 1
        assert tracker.get_status_counts() == {
            "applied": 1,
            "interview": 1,
            "rejected": 1,
        }


class TestLifecycle:
    def test_close_and_reopen(self, tmp_path: Path):
        t1 = ApplicationTracker(data_dir=tmp_path)
        t1.mark_started("https://job/x", "Test")
        t1.close()

        t2 = ApplicationTracker(data_dir=tmp_path)
        assert t2.has_applied("https://job/x") is True
        t2.close()


def test_existing_database_keeps_incomplete_indeed_history(tmp_path, caplog):
    db = tmp_path / "applications.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT, job_url TEXT NOT NULL,
                job_title TEXT NOT NULL DEFAULT '', company TEXT NOT NULL DEFAULT '',
                applied_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'started',
                step_reached INTEGER NOT NULL DEFAULT 1,
                fields_filled INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
            );
            INSERT INTO applications
                (job_url, job_title, company, applied_at, status, updated_at)
            VALUES ('https://www.indeed.com/viewjob', 'Engineer', 'Acme',
                    '2026-06-01', 'interview', '2026-06-10'),
                   ('https://job-boards.greenhouse.io/acme/jobs/99', 'Analyst', 'Acme',
                    '2026-06-02', 'submitted', '2026-06-11');
        """)

    with caplog.at_level("WARNING"):
        tracker = ApplicationTracker(data_dir=tmp_path)
    assert (
        "Application row 1 has an incomplete role URL and needs review" in caplog.text
    )
    assert (
        tracker.get_status("https://boards.greenhouse.io/acme/jobs/99") == "submitted"
    )
    first = "https://www.indeed.com/viewjob?jk=first"
    second = "https://www.indeed.com/viewjob?jk=second"
    assert tracker.get_status(first) is None
    tracker.mark_applied(first, "Engineer", "Acme")
    tracker.log_application("Acme", "Engineer", second, "rejected")
    tracker.close()

    reopened = ApplicationTracker(data_dir=tmp_path)
    assert reopened.get_status(first) == "applied"
    assert reopened.get_status(second) == "rejected"
    assert reopened.get_status("https://www.indeed.com/viewjob") == "interview"
    assert reopened.get_stats()["total"] == 4
    reopened.close()


def test_global_tracker_connection_is_owned_by_the_calling_thread(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(application_tracker, "DB_DIR", tmp_path)
    monkeypatch.setattr(
        application_tracker, "_tracker_local", application_tracker.local()
    )
    url = "https://jobs.lever.co/acme/first"

    def write_in_worker():
        tracker = application_tracker.get_application_tracker()
        try:
            tracker.mark_applied(url, "Engineer", "Acme")
            return tracker
        finally:
            tracker.close()

    caller = application_tracker.get_application_tracker()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(write_in_worker).result() is not caller
        assert caller.get_status(url) == "applied"
    finally:
        caller.close()
