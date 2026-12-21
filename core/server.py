"""
JobPilot HTTP server — phone-first job tracker.

No auto-fill, no Mac Chrome control, no CAPTCHAs to dance around.
Just: curated queue + tap to open + mark applied.

Endpoints:
  GET  /                         → dashboard.html (mobile responsive)
  GET  /api/queue                → current queue as JSON
  GET  /api/profile              → profile summary (non-sensitive)
  POST /api/queue/refresh        → rescan all portals (background)
  POST /api/job/<id>/opened      → mark that you tapped Apply (for analytics)
  POST /api/job/<id>/mark-applied → you submitted it, mark done
  POST /api/job/<id>/skip        → not interested
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from jobpilot.core.application_tracker import get_application_tracker
from jobpilot.core.config import DATA_DIR
from jobpilot.core.logger import get_logger
from jobpilot.core.profile_store import get_profile_store
from jobpilot.core.queue_builder import (
    QueueLoadError,
    build_queue,
    focus_queue_company_first,
    get_job,
    load_queue,
    reconcile_queue_with_tracker,
    record_confirmed_application,
    save_queue,
    update_job_status,
)
from jobpilot.core.server_auth import access_url, install_authentication

log = get_logger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent
DASHBOARD_PATH = PROJECT_ROOT / "ui" / "dashboard.html"

app = FastAPI(title="JobPilot Remote", version="0.3.0")
install_authentication(app, dashboard=True)


@app.exception_handler(QueueLoadError)
async def queue_recovery_required(request, exc):
    return JSONResponse(
        {
            "error": "Your saved queue needs recovery.",
            "action": "Repair queue.json from a recovery copy on your Mac, then retry.",
        },
        status_code=503,
    )


class ApplicationLogPayload(BaseModel):
    company: str
    title: str = ""
    url: str = ""
    status: str = "applied"
    applied_at: str | None = None
    source: str = "dashboard"


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    if not DASHBOARD_PATH.exists():
        raise HTTPException(404, "dashboard.html missing")
    return FileResponse(
        DASHBOARD_PATH,
        media_type="text/html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


def _bookmarklet_profile() -> dict:
    """Profile payload baked into the fill bookmarklet.

    Single builder shared by /install and /api/bookmarklet so the two
    endpoints can't drift apart.
    """
    p = get_profile_store().load()
    return {
        "first_name": p.first_name,
        "last_name": p.last_name,
        "full_name": f"{p.first_name} {p.last_name}".strip(),
        "email": p.email,
        "phone": p.phone,
        "city": p.city,
        "region": p.state,
        "country": p.country,
        "postal_code": p.zip_code,
        "linkedin": p.linkedin_url,
        "portfolio": p.portfolio_url,
        "github": p.github_url,
        "headline": p.current_title,
    }


def _bookmarklet_js() -> str:
    """Use the same empty contact field allowlist as the standalone app."""
    source = (PROJECT_ROOT / "product/static/fill.js").read_text(encoding="utf-8")
    function = source.strip().removesuffix(";")
    return f"{function}({json.dumps(_bookmarklet_profile())});void(0)"


@app.get("/install", include_in_schema=False)
async def install_page() -> HTMLResponse:
    """Install-the-bookmarklet page — user loads this in Safari, gets
    step-by-step instructions to save the bookmark on their phone."""
    # Generate the bookmarklet URL
    import urllib.parse as _up

    href = "javascript:" + _up.quote(_bookmarklet_js(), safe="")

    html = f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="theme-color" content="#0d1117">
<title>Install JobPilot Fill</title>
<style>
  body {{ font:16px -apple-system,sans-serif; background:#0d1117; color:#e6edf3; padding:20px; max-width:560px; margin:0 auto; }}
  h1 {{ color:#58a6ff; font-size:22px; margin-bottom:16px; }}
  h2 {{ font-size:15px; color:#8b949e; text-transform:uppercase; letter-spacing:0.5px; margin:24px 0 8px; }}
  .bookmark {{
    display:inline-block;
    padding:16px 28px;
    background:#238636;
    color:#fff !important;
    border-radius:12px;
    font-size:18px;
    font-weight:600;
    text-decoration:none;
    margin:16px 0;
  }}
  ol li {{ margin:12px 0 12px 20px; line-height:1.5; }}
  code {{ background:#21262d; padding:2px 6px; border-radius:4px; font-family:ui-monospace,monospace; font-size:14px; }}
  .tip {{ background:#161b22; border-left:3px solid #d29922; padding:12px 14px; border-radius:6px; margin:16px 0; font-size:14px; color:#e6edf3; }}
  a {{ color:#58a6ff; }}
  a.back {{ font-size:14px; }}
  :focus-visible {{ outline:3px solid #58a6ff; outline-offset:3px; }}
</style>
</head><body>
<a href="#instructions">Skip to instructions</a>
<main id="instructions" tabindex="-1">
<a href="/" class="back">← Back to JobPilot</a>
<h1>⚡ Install the Fill Button</h1>

<p>Replace older bookmarks to use this version. It fills empty contact fields only.</p>

<h2>Step 1 — Save it to bookmarks</h2>
<p>Drag or tap the button below to test:</p>
<a href="{href}" class="bookmark">⚡ Fill Application</a>

<h2>Step 2 — Save as a Safari Favorite (iPhone)</h2>
<ol>
  <li>Tap the <b>Share icon</b> (box with arrow up) at bottom of Safari</li>
  <li>Scroll down → tap <b>Add Bookmark</b></li>
  <li>Change the Location to <b>Favorites</b> → tap Save</li>
  <li>The bookmark is now in your Favorites bar</li>
</ol>

<h2>Step 3 — Use it on any job form</h2>
<ol>
  <li>Tap Apply on a job in JobPilot</li>
  <li>Job page opens in Safari</li>
  <li>Tap the address bar → your Favorites appear → tap <b>⚡ Fill Application</b></li>
  <li>Green confirmation appears: "Filled N fields"</li>
  <li>Upload resume manually (from Files app → iCloud Drive)</li>
  <li>Solve CAPTCHA, tap Submit</li>
</ol>

<div class="tip">
  <b>Heads up:</b> The button embeds your current profile data. If you update your profile in the JobPilot server, revisit this page and re-add the bookmark.
</div>

<h2>What it fills automatically</h2>
<p>Name, email, phone, LinkedIn, portfolio, location and current title from your saved profile. Review all answers before submitting.</p>

<p>Answer work authorization, sponsorship, referral source, relocation, privacy and acknowledgment, employment-history, and voluntary demographic questions yourself on each form.</p>

<p style="margin-top:24px; color:#8b949e; font-size:13px">
  <b>What it can't do:</b> Upload your resume file (iOS blocks programmatic file selection), solve CAPTCHAs (designed to require humans), answer essay questions (that's your voice — do those manually).
</p>
</main>
</body></html>"""
    return HTMLResponse(
        html,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------


@app.get("/api/queue")
async def api_queue() -> JSONResponse:
    reconcile_queue_with_tracker()
    jobs = load_queue()
    return JSONResponse([asdict(j) for j in jobs])


@app.post("/api/queue/refresh")
async def api_queue_refresh() -> JSONResponse:
    def _run() -> int:
        tracker = get_application_tracker()
        try:
            jobs = build_queue(limit=100)
            save_queue(jobs)
            return len(jobs)
        finally:
            tracker.close()

    count = await asyncio.to_thread(_run)
    return JSONResponse({"ok": True, "count": count})


@app.post("/api/queue/reconcile")
async def api_queue_reconcile() -> JSONResponse:
    changed, total = reconcile_queue_with_tracker()
    return JSONResponse({"ok": True, "changed": changed, "total": total})


@app.post("/api/queue/focus")
async def api_queue_focus() -> JSONResponse:
    changed, total, companies = focus_queue_company_first()
    return JSONResponse(
        {
            "ok": True,
            "changed": changed,
            "total": total,
            "companies": companies,
        }
    )


# ---------------------------------------------------------------------------
# Application organizer
# ---------------------------------------------------------------------------


@app.get("/api/applications")
async def api_applications(limit: int = 40) -> JSONResponse:
    tracker = get_application_tracker()
    recent = tracker.get_recent(limit=limit)
    return JSONResponse(
        {
            "stats": tracker.get_stats(),
            "status_counts": tracker.get_status_counts(),
            "recent": [asdict(app) for app in recent],
        }
    )


@app.post("/api/applications/log")
async def api_log_application(payload: ApplicationLogPayload) -> JSONResponse:
    tracker = get_application_tracker()
    try:
        app_row = tracker.log_application(
            company=payload.company,
            title=payload.title,
            url=payload.url,
            status=payload.status,
            applied_at=payload.applied_at,
            source=payload.source or "dashboard",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    changed, total = reconcile_queue_with_tracker()
    return JSONResponse(
        {
            "ok": True,
            "application": asdict(app_row),
            "queue_changed": changed,
            "queue_total": total,
        }
    )


# ---------------------------------------------------------------------------
# Job state
# ---------------------------------------------------------------------------


@app.post("/api/job/{job_id}/opened")
async def api_opened(job_id: str) -> JSONResponse:
    """Track that the user tapped Apply (opened the link). Sets status to
    'viewing' so the UI can show a 'Did you submit?' prompt."""
    if not update_job_status(job_id, "viewing"):
        raise HTTPException(404, f"Job {job_id} not found")
    return JSONResponse({"ok": True})


@app.post("/api/job/{job_id}/mark-applied")
async def api_mark_applied(job_id: str) -> JSONResponse:
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, f"Job {job_id} not found")
    try:
        status = record_confirmed_application(job)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if status is None:
        raise HTTPException(
            409, "Application saved in history. Refresh to reconcile the queue."
        )
    return JSONResponse({"ok": True, "status": status})


@app.post("/api/job/{job_id}/skip")
async def api_skip(job_id: str) -> JSONResponse:
    if not update_job_status(job_id, "skipped"):
        raise HTTPException(404, f"Job {job_id} not found")
    return JSONResponse({"ok": True})


@app.post("/api/job/{job_id}/reset")
async def api_reset(job_id: str) -> JSONResponse:
    """Put a job back in the queue (e.g. you tapped Apply but decided not to
    submit)."""
    if not update_job_status(job_id, "queued"):
        raise HTTPException(404, f"Job {job_id} not found")
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


@app.get("/api/profile")
async def api_profile() -> JSONResponse:
    p = get_profile_store().load()
    return JSONResponse(
        {
            "name": f"{p.first_name} {p.last_name}".strip(),
            "email": p.email,
            "phone": p.phone,
            "city": p.city,
            "state": p.state,
            "current_title": p.current_title,
            "years_experience": p.years_of_experience,
            "linkedin": p.linkedin_url,
            "portfolio": p.portfolio_url,
            "resume": Path(p.resume_path).name if p.resume_path else "",
        }
    )


@app.get("/api/latest-draft")
async def api_latest_draft() -> JSONResponse:
    path = DATA_DIR / "resumes" / "latest_draft.json"
    if not path.exists():
        return JSONResponse({})
    try:
        return JSONResponse(json.loads(path.read_text()))
    except Exception as exc:
        log.warning("Could not read latest draft manifest: %s", exc)
        return JSONResponse({})


@app.get("/api/bookmarklet")
async def api_bookmarklet() -> JSONResponse:
    """Return a self-contained JS bookmarklet with profile data baked in.
    User saves this as a Safari bookmark, taps it on any job form to auto-fill."""
    import urllib.parse as _up

    js = _bookmarklet_js()
    return JSONResponse(
        {
            "bookmarklet": "javascript:" + _up.quote(js, safe=""),
            "raw": js,
            "preview": "Fill empty contact fields only",
        }
    )


# ---------------------------------------------------------------------------
# Network helpers
# ---------------------------------------------------------------------------


def get_tailscale_ip() -> str | None:
    try:
        result = subprocess.run(
            ["tailscale", "ip", "-4"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        ip = result.stdout.strip().split("\n")[0]
        if ip and ip.startswith("100."):
            return ip
    except Exception:
        pass
    return None


def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def run_server(host: str = "127.0.0.1", port: int | None = None) -> None:
    import uvicorn

    from jobpilot.core.config import DEFAULT_SERVE_PORT

    serve_port = port or DEFAULT_SERVE_PORT
    print(f"\n  JobPilot — private access link:\n    {access_url(host, serve_port)}\n")
    uvicorn.run(app, host=host, port=serve_port, log_level="info", access_log=False)
