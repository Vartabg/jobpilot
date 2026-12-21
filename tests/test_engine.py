"""
Tests for core/engine.py — ApplicationEngine with mocked browser/services.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jobpilot.core.autonomy import AutonomyConfig, AutonomyMode
from jobpilot.core.engine import ApplicationEngine, _build_job_context
from jobpilot.core.events import (
    INFO,
    EventBus,
)
from jobpilot.core.linkedin_parser import FieldType, SemanticType

# ---------------------------------------------------------------------------
# Lightweight fakes
# ---------------------------------------------------------------------------


@dataclass
class FakePageInfo:
    url: str = "https://linkedin.com/jobs/view/123"
    title: str = "Senior Engineer - Easy Apply"
    is_linkedin: bool = True
    is_job_application: bool = True
    application_step: int | None = 1


@dataclass
class FakeFormField:
    element: MagicMock = field(default_factory=lambda: MagicMock())
    field_type: FieldType = FieldType.TEXT
    semantic_type: SemanticType = SemanticType.EMAIL
    label: str = "Email address"
    placeholder: str = ""
    is_required: bool = True
    current_value: str = ""
    options: list = field(default_factory=list)
    confidence: float = 0.9


@dataclass
class FakeApplicationPage:
    current_step: int = 1
    total_steps: int = 3
    fields: list = field(default_factory=list)
    has_resume_upload: bool = False
    has_cover_letter: bool = False
    submit_button_text: str = "Next"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def events():
    return EventBus()


@pytest.fixture
def mock_bridge():
    bridge = MagicMock()
    bridge.page = MagicMock()
    bridge.get_page_info = AsyncMock(return_value=FakePageInfo())
    bridge.get_active_page = AsyncMock(return_value=MagicMock())
    bridge.disconnect = AsyncMock()
    return bridge


@pytest.fixture
def mock_overlay():
    overlay = MagicMock()
    overlay.update_status = AsyncMock()
    overlay.show_suggestions = AsyncMock()
    overlay.update_progress = AsyncMock()
    overlay.show_review = AsyncMock(return_value="submit")
    overlay.get_pending_action = AsyncMock(return_value=None)
    return overlay


@pytest.fixture
def mock_chat():
    chat = MagicMock()
    chat.send_message = AsyncMock()
    chat.get_messages = AsyncMock(return_value=[])
    chat.ensure_injected = AsyncMock()
    return chat


@pytest.fixture
def mock_profile_store():
    store = MagicMock()
    profile = MagicMock()
    profile.first_name = "Test"
    profile.last_name = "User"
    profile.email = "test@example.com"
    profile.current_title = "Engineer"
    profile.resume_path = ""
    profile.cover_letter_path = ""
    store.load.return_value = profile
    store.get_field_value.return_value = "test@example.com"
    return store


@pytest.fixture
def mock_question_matcher():
    matcher = MagicMock()
    match_result = MagicMock()
    match_result.answer = None
    match_result.confidence = 0.0
    matcher.match.return_value = match_result
    return matcher


@pytest.fixture
def mock_recorder():
    return MagicMock()


@pytest.fixture
def mock_tracker():
    tracker = MagicMock()
    tracker.get_status.return_value = None
    tracker.get_stats.return_value = {
        "submitted": 0,
        "abandoned": 0,
        "in_progress": 0,
        "total": 0,
    }
    tracker.get_recent.return_value = []
    return tracker


@pytest.fixture
def engine(
    mock_bridge,
    events,
    mock_overlay,
    mock_chat,
    mock_profile_store,
    mock_question_matcher,
    mock_recorder,
    mock_tracker,
):
    return ApplicationEngine(
        bridge=mock_bridge,
        events=events,
        overlay=mock_overlay,
        chat_overlay=mock_chat,
        profile_store=mock_profile_store,
        question_matcher=mock_question_matcher,
        action_recorder=mock_recorder,
        app_tracker=mock_tracker,
        autonomy_config=AutonomyConfig(mode=AutonomyMode.SEMI_AUTO),
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestBuildJobContext:
    def test_basic_context(self):
        info = FakePageInfo()
        ctx = _build_job_context(info, None, None)
        assert "LinkedIn" in ctx

    def test_with_application_page(self):
        info = FakePageInfo()
        app = FakeApplicationPage(fields=[FakeFormField()])
        ctx = _build_job_context(info, app, None)
        assert "Step 1/3" in ctx
        assert "Unfilled" in ctx

    def test_non_application(self):
        info = FakePageInfo(is_job_application=False)
        ctx = _build_job_context(info, None, None)
        assert "Easy Apply" not in ctx


class TestAutoAdvance:
    @pytest.mark.asyncio
    async def test_auto_advance_never_clicks_final_submit(self, engine, mock_overlay):
        engine.autonomy_config.never_auto_submit = False
        app_page = FakeApplicationPage(submit_button_text="Submit application")

        await engine.auto_advance(app_page)

        mock_overlay.update_status.assert_not_awaited()


class TestChatDispatch:
    @pytest.mark.asyncio
    async def test_help_command(self, engine, mock_chat):
        await engine.handle_chat("help", FakePageInfo(), None, None)
        mock_chat.send_message.assert_called_once()
        msg = mock_chat.send_message.call_args[0][0]
        assert "Commands:" in msg

    @pytest.mark.asyncio
    async def test_profile_command(self, engine, mock_chat):
        await engine.handle_chat("profile", FakePageInfo(), None, None)
        mock_chat.send_message.assert_called_once()
        msg = mock_chat.send_message.call_args[0][0]
        assert "Test User" in msg

    @pytest.mark.asyncio
    async def test_stats_command(self, engine, mock_chat):
        await engine.handle_chat("stats", FakePageInfo(), None, None)
        mock_chat.send_message.assert_called_once()
        msg = mock_chat.send_message.call_args[0][0]
        assert "Applied:" in msg

    @pytest.mark.asyncio
    async def test_mode_command_valid(self, engine, mock_chat):
        with patch("jobpilot.core.engine.set_autonomy_mode", create=True) as _:
            await engine.handle_chat("mode suggest", FakePageInfo(), None, None)
        # Should not crash; mode change handled gracefully

    @pytest.mark.asyncio
    async def test_history_no_apps(self, engine, mock_chat):
        await engine.handle_chat("history", FakePageInfo(), None, None)
        msg = mock_chat.send_message.call_args[0][0]
        assert "No applications" in msg

    @pytest.mark.asyncio
    @patch("jobpilot.core.engine.llm_client.complete")
    async def test_freeform_message(self, mock_complete, engine, mock_chat):
        mock_complete.return_value = "AI response"
        await engine.handle_chat("what is python?", FakePageInfo(), None, None)
        msg = mock_chat.send_message.call_args[0][0]
        assert msg == "AI response"

    @pytest.mark.asyncio
    @patch("jobpilot.core.engine.llm_client.complete")
    async def test_freeform_message_backend_down_replies_with_hint(
        self, mock_complete, engine, mock_chat
    ):
        from jobpilot.core.llm_client import NO_BACKEND_MESSAGE, LLMUnavailable

        mock_complete.side_effect = LLMUnavailable(NO_BACKEND_MESSAGE)
        await engine.handle_chat("what is python?", FakePageInfo(), None, None)
        msg = mock_chat.send_message.call_args[0][0]
        assert "GEMINI_API_KEY" in msg


class TestVoiceDispatch:
    @pytest.mark.asyncio
    async def test_skip_command(self, engine, mock_chat, mock_recorder):
        app = FakeApplicationPage(fields=[FakeFormField()])
        await engine.handle_voice({"command": "skip"}, app)
        mock_chat.send_message.assert_called_once()
        assert "Skipped" in mock_chat.send_message.call_args[0][0]

    @pytest.mark.asyncio
    async def test_status_command(self, engine, mock_chat):
        app = FakeApplicationPage(current_step=2, total_steps=4)
        await engine.handle_voice({"command": "status"}, app)
        msg = mock_chat.send_message.call_args[0][0]
        assert "2/4" in msg

    @pytest.mark.asyncio
    async def test_status_no_app(self, engine, mock_chat):
        await engine.handle_voice({"command": "status"}, None)
        msg = mock_chat.send_message.call_args[0][0]
        assert "No active" in msg


class TestReadOnlyWatcher:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", ["approve", "approve_all", "next"])
    async def test_voice_control_cannot_change_the_page(
        self, engine, command, mock_bridge
    ):
        field = FakeFormField()
        app = FakeApplicationPage(fields=[field])
        engine.fill_field = AsyncMock()
        await engine.handle_voice({"command": command}, app)
        engine.fill_field.assert_not_awaited()
        assert not field.element.mock_calls
        assert not mock_bridge.page.mock_calls

    @pytest.mark.asyncio
    async def test_no_upload_or_advance_even_with_resume_fields(
        self, engine, mock_bridge
    ):
        app = FakeApplicationPage(has_resume_upload=True, has_cover_letter=True)
        await engine.upload_files(app, engine.profile_store.load())
        await engine.auto_advance(app)
        assert not mock_bridge.page.mock_calls


class TestEventEmission:
    @pytest.mark.asyncio
    async def test_run_emits_info_on_start(self, engine, events, mock_bridge):
        received = []
        events.on(INFO, lambda **kw: received.append(kw))

        # run() with watch=False exits immediately after initial status
        await engine.run(watch=False)
        assert len(received) > 0
        messages = " ".join(r.get("message", "") for r in received)
        assert "Ready" in messages

    @pytest.mark.asyncio
    @patch("jobpilot.core.engine.get_health")
    async def test_run_reports_bro_status(
        self, mock_health, engine, events, mock_bridge
    ):
        mock_health.return_value = {"status": "ok", "whisper": "ready"}
        received = []
        events.on(INFO, lambda **kw: received.append(kw))

        await engine.run(watch=False)
        messages = " ".join(r.get("message", "") for r in received)
        assert "Bro:" in messages
