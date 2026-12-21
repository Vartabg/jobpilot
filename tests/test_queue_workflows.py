"""Offline CLI and dashboard workflows over a real queue and tracker."""

import asyncio
import json
import webbrowser
from threading import local
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from jobpilot import cli
from jobpilot.core import (
    application_tracker,
    cdp_bridge,
    config,
    form_filler,
    queue_builder,
    server,
    server_auth,
)
from jobpilot.core.application_evidence import ApplicationEvidenceIndex
from jobpilot.core.policy_config import policy_from_dict
from jobpilot.core.portal_scanner import PortalJob, PortalScanner, ScanTarget
from jobpilot.core.profile_store import UserProfile

TEST_TOKEN = "fixture-only-jobpilot-token"
AUTH_HEADERS = {"X-JobPilot-Token": TEST_TOKEN}


@pytest.fixture
def queued_job(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cli, "CLAUDE_VETTED_TARGETS_DIR", tmp_path / "reports")
    monkeypatch.setattr(cli, "CLAUDE_VETTED_TARGETS_PATH", None)
    monkeypatch.setattr(application_tracker, "DB_DIR", tmp_path)
    monkeypatch.setattr(application_tracker, "_tracker_local", local())
    monkeypatch.setattr(config, "SERVER_AUTH_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(queue_builder, "DATA_DIR", tmp_path)
    monkeypatch.setattr(queue_builder, "QUEUE_PATH", tmp_path / "queue.json")
    monkeypatch.setattr(queue_builder, "PORTALS_PATH", tmp_path / "portals.json")
    monkeypatch.setattr(
        queue_builder, "PSYCHE_PROFILE_PATH", tmp_path / "psyche_profile.json"
    )
    policy = policy_from_dict({})
    monkeypatch.setattr(queue_builder, "get_policy", lambda: policy)
    monkeypatch.setattr(
        queue_builder,
        "get_application_evidence_index",
        lambda tracker: ApplicationEvidenceIndex.build(tracker=tracker),
    )
    job = queue_builder.QueueJob(
        id="example",
        company="Example",
        title="Systems Engineer",
        url="https://jobs.lever.co/example/first",
        location="Remote",
        portal="lever",
        track="tech",
        fit_score=70,
        keywords=["systems"],
    )
    queue_builder.save_queue([job])
    try:
        yield job
    finally:
        application_tracker.get_application_tracker().close()


@pytest.mark.parametrize(
    "refresh_first", [False, True], ids=["history-first", "refresh-first"]
)
def test_dashboard_history_survives_refresh_in_both_orders(
    queued_job, monkeypatch, tmp_path, refresh_first
):
    previous = application_tracker.ApplicationTracker(data_dir=tmp_path)
    try:
        previous.log_application(
            queued_job.company, queued_job.title, queued_job.url, "interview"
        )
    finally:
        previous.close()

    target = ScanTarget("lever", "example")
    posting = PortalJob(
        company=queued_job.company,
        title=queued_job.title,
        url=queued_job.url,
        location=queued_job.location,
        portal=queued_job.portal,
        matched_keywords=queued_job.keywords,
    )
    monkeypatch.setattr(PortalScanner, "load_targets", staticmethod(lambda: [target]))
    scan = Mock(return_value=[posting])
    monkeypatch.setattr(PortalScanner, "scan_targets", scan)

    def assert_history(client):
        response = client.get("/api/applications")
        assert response.status_code == 200
        history = response.json()
        assert history["stats"]["total"] == 1
        assert history["recent"][0]["job_url"] == queued_job.url
        assert history["recent"][0]["status"] == "interview"

    with TestClient(server.app, headers=AUTH_HEADERS) as client:
        if not refresh_first:
            assert_history(client)
        response = client.post("/api/queue/refresh")
        assert response.status_code == 200
        assert response.json() == {"ok": True, "count": 1}
        assert_history(client)

    scan.assert_called_once_with([target])
    (saved_job,) = queue_builder.load_queue()
    assert (saved_job.url, saved_job.status) == (queued_job.url, "interview")


@pytest.fixture
def browser_spies(monkeypatch):
    cli_cdp = AsyncMock(side_effect=AssertionError("CLI connected to CDP"))
    direct_cdp = AsyncMock(side_effect=AssertionError("CDP connected"))
    monkeypatch.setattr(cli, "connect_to_chrome", cli_cdp)
    monkeypatch.setattr(cdp_bridge, "connect_to_chrome", direct_cdp)
    monkeypatch.setattr(form_filler, "connect_to_chrome", direct_cdp, raising=False)
    browser = Mock(side_effect=AssertionError("Apply opened the browser"))
    monkeypatch.setattr(webbrowser, "open", browser)
    yield
    cli_cdp.assert_not_called()
    direct_cdp.assert_not_called()
    browser.assert_not_called()


@pytest.mark.parametrize(
    ("answer", "queue_status", "history_status"),
    [("y\n", "applied", "applied"), ("n\n", "queued", None)],
    ids=["confirmed", "declined"],
)
def test_cli_apply_records_only_employer_confirmed_application(
    queued_job, browser_spies, tmp_path, answer, queue_status, history_status
):
    fill = AsyncMock(side_effect=AssertionError("CLI invoked the retired filler"))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(form_filler, "fill_application", fill)
        result = CliRunner().invoke(cli.app, ["apply", queued_job.id], input=answer)
    assert result.exit_code == 0, result.output
    assert "Has the employer confirmed this application" in result.output
    assert queued_job.url in result.output
    fill.assert_not_called()
    assert queue_builder.get_job(queued_job.id).status == queue_status
    tracker = application_tracker.ApplicationTracker(data_dir=tmp_path)
    try:
        assert tracker.get_status(queued_job.url) == history_status
    finally:
        tracker.close()


def test_legacy_form_automation_is_disabled(queued_job, browser_spies):
    fill = asyncio.run(
        form_filler.fill_application(
            queued_job.url, queued_job.title, queued_job.company, UserProfile()
        )
    )
    submitted, message = asyncio.run(form_filler.submit_application())
    assert not fill.success
    assert fill.error and "disabled" in fill.error.lower()
    assert not submitted
    assert "disabled" in message.lower()
    assert application_tracker.get_application_tracker().get_recent() == []


@pytest.mark.parametrize("entrypoint", ["cli", "dashboard"])
def test_confirmation_survives_a_queue_write_failure(
    queued_job, monkeypatch, tmp_path, entrypoint
):
    before = queue_builder.QUEUE_PATH.read_bytes()
    write = queue_builder.atomic_write_text

    def fail_queue_write(path, content):
        if path == queue_builder.QUEUE_PATH:
            raise OSError("Fixture queue write failure")
        return write(path, content)

    monkeypatch.setattr(queue_builder, "atomic_write_text", fail_queue_write)
    if entrypoint == "cli":
        result = CliRunner().invoke(cli.app, ["apply", queued_job.id], input="y\n")
        assert result.exit_code == 1
        detail = result.output
    else:
        with TestClient(server.app, headers=AUTH_HEADERS) as client:
            response = client.post(f"/api/job/{queued_job.id}/mark-applied")
        assert response.status_code == 409
        detail = response.json()["detail"]
    assert "saved in history" in detail
    assert "reconcile" in detail
    assert queue_builder.QUEUE_PATH.read_bytes() == before

    tracker = application_tracker.ApplicationTracker(data_dir=tmp_path)
    try:
        assert tracker.get_status(queued_job.url) == "applied"
    finally:
        tracker.close()


def test_fresh_queue_json_reconciles_immediately_after_cli_log(queued_job):
    runner = CliRunner()
    result = runner.invoke(
        cli.app,
        [
            "log",
            queued_job.company,
            "--title",
            queued_job.title,
            "--url",
            queued_job.url,
        ],
    )
    assert result.exit_code == 0, result.output
    assert queue_builder.get_job(queued_job.id).status == "queued"

    fresh = runner.invoke(cli.app, ["queue", "--fresh", "--json"])
    assert fresh.exit_code == 0, fresh.output
    assert json.loads(fresh.stdout) == []
    assert queue_builder.get_job(queued_job.id).status == "applied"


@pytest.mark.parametrize("listener", ["dashboard", "absent", "unexpected"])
def test_queue_opens_only_a_verified_running_dashboard(
    queued_job, monkeypatch, listener
):
    browser = Mock(return_value=True)
    monkeypatch.setattr(webbrowser, "open", browser)
    connection = Mock()
    if listener == "absent":
        connection.request.side_effect = ConnectionRefusedError
    elif listener == "unexpected":
        connection.getresponse.return_value = SimpleNamespace(
            status=401, getheader=lambda header: "wrong-dashboard-proof"
        )

    with TestClient(server.app) as client:
        if listener == "dashboard":

            def request(method, path, *, headers):
                assert (method, path) == ("GET", "/")
                assert set(headers) == {"X-JobPilot-Challenge"}
                assert len(headers["X-JobPilot-Challenge"]) == 32
                response = client.get(path, headers=headers)
                assert response.status_code == 401
                assert TEST_TOKEN not in response.text
                connection.getresponse.return_value = SimpleNamespace(
                    status=response.status_code, getheader=response.headers.get
                )

            connection.request.side_effect = request

        connect = Mock(return_value=connection)
        monkeypatch.setattr(server_auth, "HTTPConnection", connect)
        result = CliRunner().invoke(cli.app, ["queue", "--no-board"])
        assert result.exit_code == 0, result.output
        connect.assert_called_once_with(
            "127.0.0.1", config.DEFAULT_SERVE_PORT, timeout=1
        )
        connection.close.assert_called_once()

        if listener == "dashboard":
            browser.assert_called_once()
            opened_url = urlsplit(browser.call_args.args[0])
            assert opened_url.hostname == "127.0.0.1"
            assert opened_url.port == config.DEFAULT_SERVE_PORT
            shell = client.get(
                f"{opened_url.path}?{opened_url.query}", follow_redirects=False
            )
            assert shell.status_code == 303
            assert shell.headers["location"] == "/"
        else:
            assert "jobpilot serve" in result.output
            browser.assert_not_called()


def test_stale_confirmation_preserves_interview_in_queue_and_history(
    queued_job, browser_spies
):
    job = queued_job
    tracker = application_tracker.get_application_tracker()
    tracker.log_application(job.company, job.title, job.url, "interview")
    result = CliRunner().invoke(cli.app, ["apply", job.id])
    assert result.exit_code == 0 and "Already recorded as interview" in result.output
    with TestClient(server.app, headers=AUTH_HEADERS) as client:
        response = client.post(f"/api/job/{job.id}/mark-applied")
        assert response.status_code == 200
        assert response.json()["status"] == "interview"
    assert queue_builder.get_job(job.id).status == "interview"
    assert tracker.get_status(job.url) == "interview"
