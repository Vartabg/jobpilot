from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from product.api import create_app
from product.models import Draft, Listing, SearchResult, SourceResult
from product.store import Store


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        yield client


def test_profile_import_and_auth(client):
    profile = {
        "full_name": "Alex Example",
        "skills": ["Python"],
        "resume_text": "Built Python tools for a volunteer group.",
        "boards": [{"provider": "ashby", "slug": "example"}],
    }
    assert client.put("/api/profile", json=profile).status_code == 200
    assert client.get("/api/profile").json()["full_name"] == "Alex Example"
    assert client.put("/api/profile", json={"invented": True}).status_code == 422
    assert (
        client.post(
            "/api/resume-text",
            content=b"Some real resume text to import.",
            headers={"Content-Type": "text/plain"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/resume-text",
            content=b"bad",
            headers={"Content-Type": "application/pdf"},
        ).status_code
        == 400
    )
    assert client.get("/api/export").json()["profile"]["full_name"] == "Alex Example"
    assert client.get("/api/fill").json()["url"].startswith("javascript:")
    assert (
        client.get(
            "/api/profile", headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert (
        client.get("/api/profile", headers={"Host": "evil.example"}).status_code == 403
    )
    assert (
        client.post("/api/search", headers={"Sec-Fetch-Site": "cross-site"}).status_code
        == 403
    )
    client.cookies.clear()
    for path in ["profile", "jobs", "export", "fill"]:
        assert client.get("/api/" + path).status_code == 401
    assert client.post("/api/quit").status_code == 401
    token = client.app.state.token
    assert (
        client.get(
            "/api/profile", headers={"Authorization": "Bearer " + token}
        ).status_code
        == 200
    )


def test_text_pdf_import(client):
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    content = DecodedStreamObject()
    content.set_data(
        b"BT /F1 12 Tf 50 700 Td (I helped volunteers with scheduling and customer support.) Tj ET"
    )
    page[NameObject("/Contents")] = content
    output = BytesIO()
    writer.write(output)
    response = client.post(
        "/api/resume-text",
        content=output.getvalue(),
        headers={"Content-Type": "application/pdf"},
    )
    assert response.status_code == 200
    assert "helped volunteers" in response.json()["text"]


def test_search_reports_failures_and_keeps_tracking(client, monkeypatch):
    assert client.post("/api/search").status_code == 400
    client.put(
        "/api/profile", json={"boards": [{"provider": "ashby", "slug": "example"}]}
    )
    job = Listing(
        id="example-1",
        company="Example",
        title="Support",
        provider="ashby",
        board="example",
        url="https://jobs.ashbyhq.com/example/1",
    )
    result = SearchResult(
        jobs=[job],
        sources=[
            SourceResult(provider="ashby", slug="example", count=1),
            SourceResult(
                provider="lever", slug="failed", error="Board unavailable; try again."
            ),
        ],
    )
    monkeypatch.setattr("product.api.scan_boards", lambda boards: result)
    assert client.post("/api/search").json()["found"] == 1
    assert (
        client.patch(
            "/api/jobs/example-1", json={"status": "applied", "note": "Sent manually"}
        ).status_code
        == 200
    )
    client.post("/api/search")
    assert client.get("/api/jobs").json()[0]["status"] == "applied"
    assert (
        client.patch("/api/jobs/missing", json={"status": "applied"}).status_code == 404
    )
    assert (
        client.patch(
            "/api/jobs/example-1", json={"status": "applied", "follow_up": "2026-02-31"}
        ).status_code
        == 422
    )


def test_manual_posting_editable_draft_and_no_send(client):
    bad = client.post(
        "/api/jobs",
        json={"title": "Title", "company": "Example", "description": "too short"},
    )
    assert bad.status_code == 422
    job = client.post(
        "/api/jobs",
        json={
            "title": "Support",
            "company": "Example",
            "description": "Required: clear communication and customer support.",
        },
    ).json()
    path = f"/api/jobs/{job['id']}/draft"
    assert client.post(path).status_code == 400
    client.put(
        "/api/profile",
        json={
            "full_name": "Alex",
            "resume_text": "Wrote instructions to help volunteers with customer support.",
            "skills": ["customer support"],
        },
    )
    assert "volunteers" in client.post(path).json()["text"]
    assert client.put(path, json={"text": "My edited draft"}).status_code == 200
    assert client.post(path).json()["text"] == "My edited draft"
    assert client.put(path, json={"text": ""}).status_code == 422
    assert client.post("/api/jobs/missing/draft").status_code == 404
    assert client.post("/api/quit").status_code == 200


def test_tracking_patch_preserves_omitted_fields_and_clears_explicit_blanks(
    client, tmp_path
):
    job = client.post(
        "/api/jobs",
        json={
            "title": "Support",
            "company": "Example",
            "description": "Required: clear communication and customer support.",
        },
    ).json()
    path = f"/api/jobs/{job['id']}"
    assert (
        client.patch(
            path,
            json={"status": "applied", "note": "Reviewed", "follow_up": "2026-12-25"},
        ).status_code
        == 200
    )
    status_only = client.patch(path, json={"status": "interview"})
    assert status_only.status_code == 200
    assert status_only.json()["note"] == "Reviewed"
    assert status_only.json()["follow_up"] == "2026-12-25"
    restored = Store(tmp_path).job(job["id"])
    assert (restored.status, restored.note, restored.follow_up) == (
        "interview",
        "Reviewed",
        "2026-12-25",
    )

    cleared = client.patch(path, json={"note": "", "follow_up": ""})
    assert cleared.status_code == 200
    assert cleared.json()["status"] == "interview"
    restored = Store(tmp_path).job(job["id"])
    assert (restored.status, restored.note, restored.follow_up) == ("interview", "", "")


def test_a_draft_edit_wins_over_in_flight_generation(client, tmp_path, monkeypatch):
    job = client.post(
        "/api/jobs",
        json={
            "title": "Support",
            "company": "Example",
            "description": "Required: clear communication and customer support.",
        },
    ).json()
    started, resume = Event(), Event()

    def prepare(_profile, job):
        started.set()
        assert resume.wait(5)
        return Draft(job_id=job.id, text="Generated draft")

    monkeypatch.setattr("product.api.prepare", prepare)
    path = f"/api/jobs/{job['id']}/draft"
    with ThreadPoolExecutor(max_workers=1) as executor:
        generation = executor.submit(client.post, path)
        try:
            assert started.wait(5)
            edit = client.put(path, json={"text": "Deliberate draft edit"})
            assert edit.status_code == 200
            assert Store(tmp_path).draft(job["id"]).model_dump() == edit.json()
        finally:
            resume.set()
        result = generation.result(timeout=5)

    assert result.status_code == 200
    assert result.json() == edit.json()
    assert Store(tmp_path).draft(job["id"]).model_dump() == edit.json()
    assert Store(tmp_path).job(job["id"]).status == "prepared"


def test_partial_board_search_preserves_tracked_availability(client, monkeypatch):
    client.put(
        "/api/profile",
        json={
            "boards": [
                {"provider": "lever", "slug": "one"},
                {"provider": "ashby", "slug": "two"},
            ]
        },
    )
    initial_lever = {
        "id": "saved",
        "text": "Support",
        "hostedUrl": "https://jobs.lever.co/one/saved",
    }
    inventories = {
        "one": [initial_lever],
        "two": {"jobs": [{"id": "elsewhere", "title": "Engineer"}]},
    }
    monkeypatch.setattr(
        "product.sources._fetch_json", lambda board, _url: inventories[board.slug]
    )
    assert client.post("/api/search").json()["found"] == 2

    inventories["one"] = [
        {**initial_lever, "hostedUrl": "https://[malformed"},
        {"id": "new", "text": "New role", "hostedUrl": "https://jobs.lever.co/one/new"},
    ]
    inventories["two"] = {"jobs": []}
    result = client.post("/api/search").json()
    assert result["found"] == 1
    assert result["sources"][0]["count"] == 1
    assert "Incomplete board response" in result["sources"][0]["error"]
    assert result["sources"][1]["error"] == ""
    jobs = {job["title"]: job for job in client.get("/api/jobs").json()}
    assert jobs["Support"]["available"] is True
    assert jobs["New role"]["available"] is True
    assert jobs["Engineer"]["available"] is False


def test_returning_tracked_job_refreshes_outside_current_filter(client, monkeypatch):
    client.put(
        "/api/profile",
        json={
            "keywords": ["support"],
            "boards": [{"provider": "ashby", "slug": "example"}],
        },
    )
    inventory = {"jobs": [{"id": "one", "title": "Support"}]}
    monkeypatch.setattr("product.sources._fetch_json", lambda board, url: inventory)
    assert client.post("/api/search").json()["found"] == 1
    (saved,) = client.get("/api/jobs").json()
    assert (
        client.patch(
            f"/api/jobs/{saved['id']}",
            json={"status": "applied", "note": "Keep this", "follow_up": "2026-12-27"},
        ).status_code
        == 200
    )

    inventory["jobs"] = []
    assert client.post("/api/search").json()["sources"][0]["error"] == ""
    assert client.get("/api/jobs").json()[0]["available"] is False

    inventory["jobs"] = [{"id": "one", "title": "Engineer", "location": "Boston"}]
    assert client.post("/api/search").json()["found"] == 0
    (updated,) = client.get("/api/jobs").json()
    assert updated["id"] == saved["id"]
    assert updated["title"] == "Engineer"
    assert updated["location"] == "Boston"
    assert updated["available"] is True
    assert (updated["status"], updated["note"], updated["follow_up"]) == (
        "applied",
        "Keep this",
        "2026-12-27",
    )
