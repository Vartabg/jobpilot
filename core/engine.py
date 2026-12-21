"""
Application Engine — the brain of JobPilot.

Owns read-only observation, chat/voice dispatch, and application lifecycle
tracking.  Communicates outward exclusively through an ``EventBus``.

The main watch-loop lives in ``engine_run.py``; standalone helpers live
in ``engine_helpers.py``.  This file contains the ``ApplicationEngine``
class itself.
"""

from __future__ import annotations

from jobpilot.core import llm_client
from jobpilot.core.application_tracker import ApplicationTracker
from jobpilot.core.autonomy import AutonomyConfig, AutonomyMode
from jobpilot.core.bro_client import get_health, is_bro_running, query_rag
from jobpilot.core.browser_interface import BrowserInterface
from jobpilot.core.engine_helpers import (
    _build_job_context,
)
from jobpilot.core.events import (
    INFO,
    EventBus,
)
from jobpilot.core.logger import get_logger
from jobpilot.core.profile_store import ProfileStore
from jobpilot.core.question_matcher import QuestionMatcher
from jobpilot.learning.action_recorder import ActionRecorder

log = get_logger(__name__)


class ApplicationEngine:
    """Orchestrates the job-application watch loop.

    All side-effects to the user are communicated via the ``events``
    bus so that neither ``rich`` nor any UI code is imported here.
    """

    def __init__(
        self,
        *,
        bridge: BrowserInterface,
        events: EventBus,
        overlay,
        chat_overlay,
        profile_store: ProfileStore,
        question_matcher: QuestionMatcher,
        action_recorder: ActionRecorder,
        app_tracker: ApplicationTracker,
        autonomy_config: AutonomyConfig,
    ) -> None:
        self.bridge = bridge
        self.events = events
        self.overlay = overlay
        self.chat = chat_overlay
        self.profile_store = profile_store
        self.question_matcher = question_matcher
        self.action_recorder = action_recorder
        self.app_tracker = app_tracker
        self.autonomy_config = autonomy_config

    # Keep old integrations safe even when called directly.
    async def fill_field(self, field, value: str) -> bool:
        return False

    async def upload_files(self, app_page, profile, parsed_jd=None) -> None:
        return None

    async def auto_advance(self, app_page) -> None:
        return None

    async def handle_chat(self, msg, page_info, app_page, parsed_jd) -> None:
        """Dispatch a single user chat message."""
        msg_lower = msg.lower().strip()

        if msg_lower == "help":
            await self.chat.send_message(
                "Commands: help, status, stats, history, profile, advice, "
                "mode [suggest|semi-auto|full-auto]. Or ask me anything!"
            )
        elif msg_lower == "status":
            h = get_health()
            bro = "✓" if h.get("status") == "ok" else "✗"
            whisper = "✓" if h.get("whisper") == "ready" else "✗"
            fast = (
                "✓" if any("mistral" in m for m in h.get("ollama_models", [])) else "✗"
            )
            await self.chat.send_message(
                f"Bro:{bro} Whisper:{whisper} FastModel:{fast} "
                f"Mode:{self.autonomy_config.mode.value}"
            )
        elif msg_lower == "stats":
            t_stats = self.app_tracker.get_stats()
            await self.chat.send_message(
                f"Applied: {t_stats['submitted']} | "
                f"Abandoned: {t_stats['abandoned']} | "
                f"In Progress: {t_stats['in_progress']} | "
                f"Total: {t_stats['total']}"
            )
        elif msg_lower == "history":
            recent = self.app_tracker.get_recent(5)
            if recent:
                lines = [
                    f"{'✓' if a.status == 'submitted' else '✗'} "
                    f"{a.job_title[:40]} ({a.status})"
                    for a in recent
                ]
                await self.chat.send_message("\n".join(lines))
            else:
                await self.chat.send_message("No applications yet.")
        elif msg_lower == "profile":
            p = self.profile_store.load()
            await self.chat.send_message(
                f"{p.first_name} {p.last_name} | {p.email} | {p.current_title}"
            )
        elif msg_lower.startswith("mode "):
            new_mode = msg_lower.split(" ", 1)[1].strip()
            try:
                from jobpilot.core.autonomy import set_autonomy_mode

                self.autonomy_config = set_autonomy_mode(AutonomyMode(new_mode))
                await self.chat.send_message(
                    f"Mode set to: {new_mode}. Watching remains read-only."
                )
                log.info("Autonomy mode changed to %s", new_mode)
            except ValueError:
                await self.chat.send_message(
                    "Valid modes: suggest, semi-auto, full-auto"
                )
        elif msg_lower.startswith("advice") or msg_lower.startswith("help me with"):
            if app_page and app_page.fields:
                current_field = next(
                    (f for f in app_page.fields if not f.current_value), None
                )
                if current_field:
                    job_title = (
                        page_info.title.replace("Easy Apply", "").strip()
                        if page_info.title
                        else "Unknown"
                    )
                    advice = self._field_advice(
                        job_title, "LinkedIn", current_field.label
                    )
                    await self.chat.send_message(advice)
                else:
                    await self.chat.send_message(
                        "All fields filled! Click Next or tell me what you need."
                    )
            else:
                await self.chat.send_message(
                    "Navigate to an application form for advice."
                )
        else:
            job_context = _build_job_context(page_info, app_page, parsed_jd)
            try:
                reply = llm_client.complete(msg, context=job_context)
            except llm_client.LLMUnavailable as exc:
                reply = str(exc)
            await self.chat.send_message(reply)

    @staticmethod
    def _field_advice(job_title: str, company: str, question: str) -> str:
        """AI advice for one application question via the active backend.

        Resume RAG context is included when the local Bro stack is up. On
        failure the error text is returned as the chat reply (legacy contract).
        """
        rag_context = (
            query_rag(f"{question} {job_title} {company}", top_k=5)
            if is_bro_running()
            else ""
        )

        context = f"""You are helping with a job application.
Job: {job_title} at {company}
Question: {question}

Relevant background from resume:
{rag_context if rag_context else "(No resume indexed yet)"}

Provide a concise, professional answer suggestion."""

        try:
            return llm_client.complete(question, context=context, smart=True)
        except llm_client.LLMUnavailable as exc:
            return str(exc)

    # -- voice dispatch ------------------------------------------------------

    async def handle_voice(self, cmd: dict, app_page) -> None:
        """Dispatch a single voice command."""
        cmd_name = cmd.get("command", "").lower()
        self.events.emit(INFO, message=f"🎤 Voice: {cmd_name}")
        log.info("Voice command: %s", cmd_name)

        if self.chat is None:
            self.events.emit(
                INFO,
                message="Watch mode is read-only. Use the browser for form actions.",
            )
            return
        if cmd_name in ("approve", "approve_all", "next"):
            await self.chat.send_message(
                "Watch mode is read-only. Complete this step in your browser."
            )

        elif cmd_name == "skip":
            if app_page and app_page.fields:
                current_field = next(
                    (f for f in app_page.fields if not f.current_value), None
                )
                if current_field:
                    self.action_recorder.record_field_skipped(
                        current_field.label,
                        current_field.semantic_type.value,
                    )
            await self.chat.send_message("Skipped current field.")

        elif cmd_name == "status":
            await self.chat.send_message(
                f"On step {app_page.current_step}/{app_page.total_steps}"
                if app_page
                else "No active application."
            )

    def get_runtime_health(self) -> dict:
        """Return Bro/Whisper health data for operator status and tests."""
        return get_health()

    # -- main loop -----------------------------------------------------------

    async def run(self, *, watch: bool) -> None:
        """Main watch loop — delegates to engine_run.run_watch_loop."""
        from jobpilot.core.engine_run import run_watch_loop

        await run_watch_loop(self, watch=watch)
