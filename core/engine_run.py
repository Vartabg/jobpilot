"""Observe application pages and suggest answers without changing any controls."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from jobpilot.core.bro_client import get_pending_commands
from jobpilot.core.config import WATCH_LOOP_INTERVAL
from jobpilot.core.engine_helpers import (
    _load_session,
    _save_session,
)
from jobpilot.core.events import (
    APPLICATION_STARTED,
    INFO,
    WARNING,
)
from jobpilot.core.jd_parser import JDParser
from jobpilot.core.job_scorer import JobScorer
from jobpilot.core.linkedin_parser import LinkedInParser, SemanticType
from jobpilot.core.logger import get_logger

if TYPE_CHECKING:
    from jobpilot.core.engine import ApplicationEngine

log = get_logger(__name__)


async def run_watch_loop(engine: ApplicationEngine, *, watch: bool) -> None:
    """Poll Chrome for suggestions and answer chat requests."""
    page_info = await engine.bridge.get_page_info()
    engine.events.emit(
        INFO,
        message=(
            f"  Page: {page_info.title[:50]}..."
            if page_info.title
            else "  Page: (no title)"
        ),
    )
    engine.events.emit(
        INFO,
        message=f"  LinkedIn: {'✓' if page_info.is_linkedin else '✗'}",
    )

    if not page_info.is_linkedin:
        engine.events.emit(
            INFO,
            message="Navigate to LinkedIn Jobs to get started.",
        )

    health = engine.get_runtime_health()
    bro_s = "✓" if health.get("status") == "ok" else "✗"
    whisper_s = "✓" if health.get("whisper") == "ready" else "✗"
    engine.events.emit(
        INFO,
        message=f"  Bro: {bro_s}  Whisper: {whisper_s}",
    )

    saved = _load_session()
    if saved:
        engine.events.emit(
            INFO,
            message=(f"📂 Found saved session: {saved.get('url', '')[:60]}"),
        )

    engine.events.emit(
        INFO,
        message=(
            f"✓ Ready! Read-only watch. Mode: {engine.autonomy_config.mode.value}\n"
            "Press Ctrl+C to exit (session will be saved)"
        ),
    )
    log.info("JobPilot started — mode=%s", engine.autonomy_config.mode.value)

    if not watch:
        engine.app_tracker.close()
        await engine.bridge.disconnect()
        return

    # ----- watch loop state -----
    parser = LinkedInParser(engine.bridge.page)
    jd_parser = JDParser(engine.bridge.page)
    app_page = None
    parsed_jd = None
    parsed_jd_url: str | None = None
    prev_job_url: str | None = None

    try:
        while True:
            await engine.bridge.get_active_page()
            page_info = await engine.bridge.get_page_info()

            # Reduce polling noise in logs (only log if path changes)
            if page_info.url != prev_job_url:
                log.debug("Polling page: %s", page_info.url)

            # --- job description parsing ---
            # Parse the JD as soon as we land on a job page so the fit
            # score and contextual-answer paths below get
            # real data.  A parse failure must never crash the loop —
            # we log it and continue with parsed_jd = None.
            if page_info.is_job_application:
                if parsed_jd is None or page_info.url != parsed_jd_url:
                    try:
                        parsed_jd = await jd_parser.parse()
                        if parsed_jd and (parsed_jd.raw_text or parsed_jd.summary()):
                            log.info(
                                "JD parsed: %s @ %s",
                                parsed_jd.title or "(no title)",
                                parsed_jd.company or "(no company)",
                            )
                    except Exception as exc:
                        parsed_jd = None
                        log.warning(
                            "JD parse failed — continuing without it: %s",
                            exc,
                        )
                    parsed_jd_url = page_info.url
            elif parsed_jd is not None or parsed_jd_url is not None:
                parsed_jd = None
                parsed_jd_url = None

            # --- lifecycle tracking ---
            if page_info.is_job_application and page_info.url != prev_job_url:
                prev_status = engine.app_tracker.get_status(page_info.url)
                if prev_status in {"applied", "submitted", "interview", "rejected"}:
                    engine.events.emit(
                        WARNING,
                        message="⚠  You already submitted this application!",
                    )
                    if engine.overlay:
                        await engine.overlay.update_status("⚠ Already Applied")
                    log.info("Duplicate detected: %s", page_info.url)
                elif prev_status == "abandoned":
                    engine.events.emit(
                        INFO,
                        message="↩  Resuming previously abandoned application",
                    )

                # Calculate Fit Analysis immediately
                fit_score = 0
                fit_result = None
                if parsed_jd and (parsed_jd.raw_text or parsed_jd.summary()):
                    try:
                        fit_result = JobScorer().score_parsed_jd(parsed_jd)
                        fit_score = fit_result.score
                    except Exception as exc:
                        log.debug("Fit scoring fallback failed: %s", exc)

                # Keep fit context available to read-only suggestions.
                page_info.fit_score = fit_score
                page_info.fit_recommendation = getattr(fit_result, "recommendation", "")
                page_info.fit_matches = (
                    getattr(fit_result, "matched_skills", [])[:5] if fit_result else []
                )
                page_info.fit_risks = (
                    getattr(fit_result, "risks", [])[:3] if fit_result else []
                )

                # Revisiting a completed application must not rewrite its history.
                if prev_status in (None, "started", "abandoned"):
                    engine.app_tracker.mark_started(
                        page_info.url, page_info.title or "", "LinkedIn"
                    )
                    engine.action_recorder.record_application_started(
                        page_info.url, page_info.title or "", "LinkedIn"
                    )
                    engine.events.emit(
                        APPLICATION_STARTED,
                        title=page_info.title or "",
                        url=page_info.url,
                    )

            elif prev_job_url and not page_info.is_job_application:
                # Navigation and page titles are not evidence of an outcome.
                engine.events.emit(
                    INFO,
                    message="Left application. Record confirmed outcomes using jobpilot log.",
                )
                app_page = None

            prev_job_url = page_info.url if page_info.is_job_application else None

            # --- chat (overlay disabled) ---
            if engine.chat:
                await engine.chat.ensure_injected()
                user_msgs = await engine.chat.get_messages()
                for msg in user_msgs:
                    engine.events.emit(INFO, message=f"User: {msg}")
                    await engine.handle_chat(msg, page_info, app_page, parsed_jd)

            # --- voice ---
            pending_cmds = get_pending_commands()
            for cmd in pending_cmds:
                await engine.handle_voice(cmd, app_page)

            # Only propose answers. The applicant owns every form change.
            if page_info.is_job_application:
                app_page = await parser.parse_application()

                if app_page and app_page.fields:
                    if engine.overlay:
                        await engine.overlay.update_status(
                            f"Step {app_page.current_step}/{app_page.total_steps}"
                        )

                    suggestions = []
                    for field in app_page.fields:
                        suggestion = {
                            "label": (field.label or field.semantic_type.value),
                            "confidence": field.confidence,
                            "suggestion": None,
                        }

                        value = engine.profile_store.get_field_value(
                            field.semantic_type.value
                        )
                        if value:
                            suggestion["suggestion"] = value
                            suggestion["confidence"] = max(field.confidence, 0.8)
                        elif field.semantic_type == SemanticType.CUSTOM_QUESTION:
                            jd_summary = parsed_jd.summary() if parsed_jd else ""
                            match = (
                                engine.question_matcher.match_with_context(
                                    field.label, jd_summary
                                )
                                if jd_summary
                                else engine.question_matcher.match(field.label)
                            )
                            if match.answer:
                                suggestion["suggestion"] = match.answer
                                suggestion["confidence"] = match.confidence

                        suggestions.append(suggestion)

                    if engine.overlay:
                        fit_score = getattr(page_info, "fit_score", 0)
                        await engine.overlay.show_suggestions(
                            suggestions, fit_score=fit_score
                        )
                        filled_count = len(
                            [f for f in app_page.fields if f.current_value]
                        )
                        total_count = len(app_page.fields)
                        apps_today = engine.app_tracker.get_stats().get("submitted", 0)
                        await engine.overlay.update_progress(
                            filled=filled_count,
                            total=total_count,
                            step=app_page.current_step,
                            total_steps=app_page.total_steps,
                            apps_today=apps_today,
                        )

                    filled_names = [f.label for f in app_page.fields if f.current_value]
                    _save_session(
                        page_info.url,
                        app_page.current_step,
                        filled_names,
                    )
                else:
                    if engine.overlay:
                        await engine.overlay.update_status("Ready")
            else:
                if engine.overlay:
                    await engine.overlay.update_status("Navigate to a job")

            await asyncio.sleep(WATCH_LOOP_INTERVAL)

    except KeyboardInterrupt:
        engine.events.emit(
            INFO,
            message="Session saved. Run 'jobpilot start' to resume.",
        )
        log.info("Graceful shutdown — session saved")
    finally:
        engine.app_tracker.close()
        await engine.bridge.disconnect()
