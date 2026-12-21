"""Swipe engine + mobile server API (no network: build_queue is stubbed)."""

import pytest
from fastapi.testclient import TestClient

from jobpilot.gigs import server
from jobpilot.gigs.core import swipe
from jobpilot.gigs.core.models import Gig


def _gig(**kw):
    base = dict(
        id="hn-1",
        source="hn",
        title="Senior AI Engineer",
        company="Acme",
        description="rag agentic python",
        url="https://post.test/1",
        apply_url="mailto:jobs@acme.test",
        fit_score=95,
        location="Remote",
        salary_min=160000,
        salary_max=200000,
    )
    base.update(kw)
    return Gig(**base)


def test_card_has_everything_the_phone_needs():
    c = swipe.card(_gig())
    for key in (
        "id",
        "company",
        "role",
        "score",
        "pay",
        "location",
        "offer",
        "subject",
        "draft",
        "apply_target",
        "is_mailto",
        "crib",
    ):
        assert key in c
    assert c["is_mailto"] is True
    assert c["apply_target"].startswith("mailto:jobs@acme.test?subject=")
    assert "example.com" not in c["draft"]
    crib = c["crib"]
    assert "salary_paste" in crib and "relocate" in crib
    assert "identity" in crib and "ats_answers" in crib
    assert isinstance(crib["ats_answers"], list) and crib["ats_answers"]


def test_session_meta_has_criteria_pills():
    meta = swipe.session_meta()
    assert "criteria_pills" in meta
    assert isinstance(meta["criteria_pills"], list)
    assert meta.get("on_demand") is True


def test_card_non_mailto_uses_apply_url():
    c = swipe.card(_gig(apply_url="https://boards.greenhouse.io/acme/jobs/1"))
    assert c["is_mailto"] is False
    assert c["apply_target"].startswith("https://boards.greenhouse.io")


@pytest.fixture
def client(monkeypatch, tmp_path):
    # No network: stub the scan + the pipeline-writing record/undo.
    monkeypatch.setattr(
        swipe, "build_queue", lambda **k: [_gig(), _gig(id="hn-2", company="Globex")]
    )
    recorded, undone = [], []
    monkeypatch.setattr(
        swipe,
        "record_decision",
        lambda gig, action, reason="": recorded.append((gig.id, action)) or "saved",
    )
    monkeypatch.setattr(swipe, "undo_decision", lambda gig: undone.append(gig.id))
    server._GIGS.clear()
    from jobpilot.core import config

    monkeypatch.setattr(config, "SERVER_AUTH_TOKEN", "test-only-swiper")
    c = TestClient(server.app, headers={"X-JobPilot-Token": "test-only-swiper"})
    c._recorded, c._undone = recorded, undone
    return c


def test_queue_endpoint_returns_cards(client):
    r = client.get("/api/queue")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 2
    assert {c["company"] for c in data["cards"]} == {"Acme", "Globex"}
    assert "meta" in data and "criteria_pills" in data["meta"]
    assert data["cards"][0].get("crib")


def test_meta_endpoint_no_scan(client):
    r = client.get("/api/meta")
    assert r.status_code == 200
    body = r.json()
    assert "criteria_pills" in body
    assert "resumes" in body


def test_decision_records_and_keeps_gig_for_undo(client):
    client.get("/api/queue")  # populate
    r = client.post("/api/decision", json={"id": "hn-1", "action": "apply"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["status"] == "saved"
    assert client._recorded == [("hn-1", "apply")]
    # gig is kept in the session so it can be undone
    u = client.post("/api/undo", json={"id": "hn-1"})
    assert u.status_code == 200 and u.json()["ok"] is True
    assert client._undone == ["hn-1"]


def test_decision_rejects_bad_action(client):
    client.get("/api/queue")
    r = client.post("/api/decision", json={"id": "hn-1", "action": "maybe"})
    assert r.status_code == 422  # Literal['apply','pass'] enforced


def test_decision_unknown_id_404(client):
    client.get("/api/queue")
    r = client.post("/api/decision", json={"id": "nope", "action": "pass"})
    assert r.status_code == 404


def test_index_serves_the_mobile_page(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "GigPilot" in r.text and "Get jobs" in r.text
    assert "Crib" in r.text or "crib" in r.text
    assert "/api/meta" in r.text


# --- decision persistence (the showstopper: status must reach pipeline.md) ---


def _seed_pipeline_with_new(gig_id: str):
    from jobpilot.gigs.core import pipeline
    from jobpilot.gigs.core.pipeline import Row

    pipeline.PIPELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    pipeline.PIPELINE_PATH.unlink(missing_ok=True)
    pipeline.write(
        [Row(status="new", company="Acme", role="Senior AI Engineer", gig_id=gig_id)]
    )


@pytest.mark.parametrize("target", ["mailto:jobs@example.test", "https://post.test/1"])
def test_apply_swipe_saves_intent_even_if_posting_never_opens(target):
    from jobpilot.gigs.core import pipeline, swipe

    _seed_pipeline_with_new("sw-apply")
    assert (
        swipe.record_decision(_gig(id="sw-apply", apply_url=target), "apply") == "saved"
    )
    rows = {r.gig_id: r for r in pipeline.parse()}
    assert rows["sw-apply"].status == "saved"
    assert pipeline.followups_due(list(rows.values()), days=0) == []


def test_pass_swipe_persists_passed_with_reason():
    from jobpilot.gigs.core import pipeline, swipe

    _seed_pipeline_with_new("sw-pass")
    assert swipe.record_decision(_gig(id="sw-pass"), "pass", "low-pay") == "passed"
    rows = {r.gig_id: r for r in pipeline.parse()}
    assert rows["sw-pass"].status == "passed"
    assert "pass:low-pay" in rows["sw-pass"].notes


def test_refused_write_raises_and_does_not_mark_seen(monkeypatch):
    from jobpilot.gigs.core import pipeline, swipe

    _seed_pipeline_with_new("sw-refused")
    monkeypatch.setattr(
        pipeline,
        "write",
        lambda rows, **k: pipeline.WriteResult(pipeline.PIPELINE_PATH, refused=True),
    )
    seen: list[str] = []
    monkeypatch.setattr(swipe, "mark_seen", lambda ids: seen.extend(ids))
    with pytest.raises(RuntimeError):
        swipe.record_decision(_gig(id="sw-refused"), "apply")
    assert seen == []  # a refused write must not mark the gig seen (would lose it)


def test_refused_undo_preserves_pipeline_and_seen_state(monkeypatch):
    from jobpilot.gigs.core import pipeline

    _seed_pipeline_with_new("sw-undo")
    gig = _gig(id="sw-undo")
    swipe.record_decision(gig, "apply")
    unseen = []
    monkeypatch.setattr(swipe, "unmark_seen", unseen.extend)
    monkeypatch.setattr(server, "_GIGS", {gig.id: gig})
    from jobpilot.core import config

    monkeypatch.setattr(config, "SERVER_AUTH_TOKEN", "fixture-only")
    with TestClient(server.app, headers={"X-JobPilot-Token": "fixture-only"}) as api:
        with monkeypatch.context() as refused:
            refused.setattr(
                pipeline,
                "write",
                lambda *a, **k: pipeline.WriteResult(
                    pipeline.PIPELINE_PATH, refused=True
                ),
            )
            response = api.post("/api/undo", json={"id": gig.id})
            assert response.status_code == 503 and not response.json()["ok"]
            assert unseen == []
            assert pipeline.parse()[0].status == "saved"
        assert api.post("/api/undo", json={"id": gig.id}).status_code == 200
        assert pipeline.parse()[0].status == "new"
        assert unseen == [gig.id]
