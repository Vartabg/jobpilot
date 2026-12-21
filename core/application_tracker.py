"""
Application Tracker — prevents re-applying to the same job.

SQLite-backed store of every application with URL deduplication,
status tracking, and stats queries.
"""

import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import local
from urllib.parse import urlsplit

from rich.console import Console
from rich.table import Table

from jobpilot.core.config import DATA_DIR
from jobpilot.core.logger import get_logger
from jobpilot.engine.domain.identity import identify_role

console = Console()
log = get_logger(__name__)

DB_DIR = DATA_DIR
VALID_STATUSES = {
    "started",
    "submitted",
    "applied",
    "rejected",
    "interview",
    "abandoned",
    "skipped",
}


# These boards need a native ID to distinguish a listing from a landing page.
_ID_REQUIRED = {"greenhouse", "lever", "ashby", "indeed"}
_CONFIRMED_OUTCOMES = {"submitted", "applied", "rejected", "interview"}


def normalize_role_label(value: str) -> str:
    return " ".join(value.casefold().split())


def is_role_placeholder(url: str) -> bool:
    """Identify missing links and our synthetic URLs, never incomplete HTTP links."""
    if not url.strip():
        return True
    try:
        scheme = urlsplit(url.strip()).scheme.lower()
    except ValueError:
        return False
    return bool(scheme and scheme not in {"http", "https"})


def application_role_key(url: str) -> str:
    if is_role_placeholder(url):
        return ""
    role = identify_role(url)
    if role.provider in _ID_REQUIRED and not role.provider_job_id:
        return ""
    return role.key


@dataclass
class TrackedApplication:
    """A single tracked application."""

    job_url: str
    job_title: str
    company: str
    applied_at: str
    status: str  # "started", "submitted", "abandoned"


class ApplicationTracker:
    """
    SQLite-backed tracker that remembers every application.

    Prevents duplicates, tracks status, and provides stats.
    The database lives alongside other data files in data/applications.db.
    """

    def __init__(self, data_dir: Path | None = None):
        self.db_path = (data_dir or DB_DIR) / "applications.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None
        self._ensure_schema()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(str(self.db_path))
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def _ensure_schema(self):
        conn = self._get_conn()
        with self._write():
            conn.execute("""
                CREATE TABLE IF NOT EXISTS applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_url TEXT NOT NULL,
                    job_title TEXT NOT NULL DEFAULT '',
                    company TEXT NOT NULL DEFAULT '',
                    applied_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'started',
                    step_reached INTEGER NOT NULL DEFAULT 1,
                    fields_filled INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_applications_url
                ON applications(job_url)
            """)
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(applications)")
            }
            if "role_key" not in columns:
                conn.execute(
                    "ALTER TABLE applications ADD COLUMN role_key TEXT NOT NULL DEFAULT ''"
                )
                for row in conn.execute(
                    "SELECT id, job_url FROM applications"
                ).fetchall():
                    url = row["job_url"]
                    key = application_role_key(url)
                    if key:
                        conn.execute(
                            "UPDATE applications SET role_key = ? WHERE id = ?",
                            (key, row["id"]),
                        )
                    elif not is_role_placeholder(url):
                        log.warning(
                            "Application row %d has an incomplete role URL and needs review",
                            row["id"],
                        )
                duplicates = conn.execute("""
                    SELECT COUNT(*) FROM (
                        SELECT role_key FROM applications WHERE role_key != ''
                        GROUP BY role_key HAVING COUNT(*) > 1
                    )
                """).fetchone()[0]
                if duplicates:
                    log.warning(
                        "%d application identities have multiple historical rows and need review",
                        duplicates,
                    )
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_applications_role_key ON applications(role_key)
            """)

    @contextmanager
    def _write(self):
        conn = self._get_conn()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def _normalize_url(url: str) -> str:
        if is_role_placeholder(url):
            return url.strip()
        return identify_role(url).canonical_url or url.strip()

    @staticmethod
    def _url_row(
        conn: sqlite3.Connection, url: str, *, writing: bool = False
    ) -> sqlite3.Row | None:
        normalized = ApplicationTracker._normalize_url(url)
        key = application_role_key(url)
        rows = conn.execute(
            """SELECT * FROM applications
               WHERE job_url = ? OR job_url = ? OR (role_key = ? AND role_key != '')""",
            (url.strip(), normalized, key),
        ).fetchall()
        for exact_url in (url.strip(), normalized):
            for row in rows:
                if row["job_url"] == exact_url:
                    return row
        if len(rows) == 1:
            return rows[0]
        if rows:
            if writing:
                raise ValueError(
                    "Multiple historical rows match the application URL. Review them before updating."
                )
            log.warning(
                "Multiple historical application rows match this role and need review"
            )
        return None

    # ------------------------------------------------------------------
    # Core operations
    # ------------------------------------------------------------------

    def _normalize_status(self, status: str) -> str:
        normalized = (status or "applied").strip().lower()
        if normalized not in VALID_STATUSES:
            raise ValueError(
                f"Unsupported status '{status}'. Use one of: {', '.join(sorted(VALID_STATUSES))}"
            )
        return normalized

    def _synthetic_url(
        self,
        company: str,
        title: str = "",
        applied_at: str = "",
        source: str = "manual",
    ) -> str:
        """Build a stable synthetic URL for external/manual applications."""
        slug = (
            re.sub(
                r"[^a-z0-9]+",
                "-",
                f"{company}-{title or 'role'}".lower(),
            ).strip("-")
            or "unknown"
        )
        date = (applied_at or datetime.now().date().isoformat())[:10]
        source_slug = re.sub(r"[^a-z0-9]+", "-", source.lower()).strip("-") or "manual"
        return f"{source_slug}://{slug}/{date}"

    def has_applied(self, url: str) -> bool:
        """Check if we've already started/submitted this job."""
        return self._url_row(self._get_conn(), url) is not None

    def get_status(self, url: str) -> str | None:
        """Get the status of a previous application."""
        row = self._url_row(self._get_conn(), url)
        return row["status"] if row else None

    def has_applied_to_company(self, company: str) -> bool:
        """Case-insensitive dedup at the company level.

        URL-based dedup misses cases where the same company is on a different
        board, posts a slightly different role, or where backfilled rows use
        synthetic URLs (e.g. `gmail-backfill://...`). Company-level dedup
        catches those for sourcing-time filtering.
        """
        if not company or not company.strip():
            return False
        row = (
            self._get_conn()
            .execute(
                "SELECT 1 FROM applications WHERE LOWER(company) = LOWER(?) LIMIT 1",
                (company.strip(),),
            )
            .fetchone()
        )
        return row is not None

    def company_status(self, company: str) -> str | None:
        """Latest application status for a company (rejected > applied > queued)."""
        if not company or not company.strip():
            return None
        # Prefer terminal/interview states for company-first dedup. This is
        # intentionally conservative because JobPilot should steer toward one
        # best role per company, not repeated applications to the same firm.
        rows = (
            self._get_conn()
            .execute(
                "SELECT status FROM applications WHERE LOWER(company) = LOWER(?)",
                (company.strip(),),
            )
            .fetchall()
        )
        if not rows:
            return None
        statuses = {r["status"] for r in rows}
        if "interview" in statuses:
            return "interview"
        if "rejected" in statuses:
            return "rejected"
        if "applied" in statuses or "submitted" in statuses:
            return "applied"
        return next(iter(statuses), None)

    def log_application(
        self,
        company: str,
        title: str = "",
        url: str = "",
        status: str = "applied",
        applied_at: str | None = None,
        source: str = "manual",
    ) -> TrackedApplication:
        """Log an application from any source.

        This is the durable entry point for manual applies, Gmail backfills,
        dashboard quick logs, and queue actions. It is idempotent by role
        identity, with a unique company/title fallback when a URL is missing.
        """
        return self._record_application(
            company=company,
            title=title,
            url=url,
            status=status,
            applied_at=applied_at,
            source=source,
        )

    def _record_application(
        self,
        *,
        company: str,
        title: str,
        url: str,
        status: str,
        applied_at: str | None = None,
        source: str = "manual",
        confirmation: bool = False,
    ) -> TrackedApplication:
        company = (company or "").strip()
        title = (title or "").strip()
        if not company and not confirmation:
            raise ValueError("company is required")

        status = self._normalize_status(status)
        date_value = applied_at or datetime.now().date().isoformat()
        has_url = bool(url and url.strip())
        raw_url = (
            url if has_url else self._synthetic_url(company, title, date_value, source)
        )
        stored_url = self._normalize_url(raw_url)
        key = application_role_key(raw_url)
        now = datetime.now().isoformat()

        with self._write() as conn:
            existing = self._url_row(conn, raw_url, writing=True) if has_url else None
            if not existing and title and company:
                existing = self._match_role_label(conn, company, title, raw_url)
            if not existing and not has_url:
                existing = self._url_row(conn, raw_url, writing=True)
                if existing and (
                    normalize_role_label(existing["company"])
                    != normalize_role_label(company)
                    or normalize_role_label(existing["job_title"])
                    != normalize_role_label(title)
                ):
                    raise ValueError(
                        "This manual record matches an existing placeholder. Supply the application URL."
                    )
            if existing:
                # Preserve the saved link unless a complete URL replaces a placeholder.
                if not (key and is_role_placeholder(existing["job_url"])):
                    stored_url = existing["job_url"]
                    key = existing["role_key"]
                if confirmation and existing["status"] in _CONFIRMED_OUTCOMES:
                    status = existing["status"]
                    title = existing["job_title"] or title
                    company = existing["company"] or company
                else:
                    title = title or existing["job_title"]
                    company = company or existing["company"]
                date_value = existing["applied_at"]
                conn.execute(
                    """UPDATE applications
                       SET job_url = ?, role_key = ?, job_title = ?, company = ?,
                           status = ?, updated_at = ?
                       WHERE id = ?""",
                    (stored_url, key, title, company, status, now, existing["id"]),
                )
            else:
                conn.execute(
                    """INSERT INTO applications
                       (job_url, role_key, job_title, company, applied_at, status, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (stored_url, key, title, company, date_value, status, now),
                )
        return TrackedApplication(stored_url, title, company, date_value, status)

    @staticmethod
    def _match_role_label(
        conn: sqlite3.Connection, company: str, title: str, url: str
    ) -> sqlite3.Row | None:
        company_label = normalize_role_label(company)
        title_label = normalize_role_label(title)
        if not company_label or not title_label:
            return None
        matches = [
            row
            for row in conn.execute("SELECT * FROM applications")
            if normalize_role_label(row["company"]) == company_label
            and normalize_role_label(row["job_title"]) == title_label
        ]
        placeholder = is_role_placeholder(url)
        if len(matches) > 1 and placeholder:
            raise ValueError(
                "Multiple applications match this company and role. Supply the application URL."
            )
        if len(matches) != 1:
            return None
        match = matches[0]
        if not match["role_key"] and not is_role_placeholder(match["job_url"]):
            log.warning(
                "Application row %d has an incomplete role URL and needs review",
                match["id"],
            )
            return None
        if placeholder or (
            application_role_key(url) and is_role_placeholder(match["job_url"])
        ):
            return match
        return None

    def mark_started(self, url: str, title: str = "", company: str = ""):
        """Record a new observation without rewriting an existing application."""
        with self._write() as conn:
            if self._url_row(conn, url, writing=True) is None:
                now = datetime.now().isoformat()
                conn.execute(
                    """INSERT INTO applications
                       (job_url, role_key, job_title, company, applied_at, status, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'started', ?)""",
                    (
                        self._normalize_url(url),
                        application_role_key(url),
                        title,
                        company,
                        now,
                        now,
                    ),
                )

    def mark_submitted(self, url: str):
        """Record confirmed submission while preserving later outcomes."""
        with self._write() as conn:
            row = self._url_row(conn, url, writing=True)
            if row and row["status"] not in {"submitted", "interview", "rejected"}:
                conn.execute(
                    "UPDATE applications SET status = 'submitted', updated_at = ? WHERE id = ?",
                    (datetime.now().isoformat(), row["id"]),
                )

    def mark_applied(
        self, url: str, title: str = "", company: str = ""
    ) -> TrackedApplication:
        """Record a manually confirmed application while preserving later outcomes."""
        return self._record_application(
            company=company,
            title=title,
            url=url,
            status="applied",
            source="queue",
            confirmation=True,
        )

    def mark_abandoned(self, url: str, step_reached: int = 1):
        """Record that an unfinished application was abandoned."""
        with self._write() as conn:
            row = self._url_row(conn, url, writing=True)
            if row and row["status"] == "started":
                conn.execute(
                    """UPDATE applications SET status = 'abandoned', step_reached = ?,
                           updated_at = ? WHERE id = ?""",
                    (step_reached, datetime.now().isoformat(), row["id"]),
                )

    def update_progress(self, url: str, fields_filled: int = 0):
        """Update the progress count for an application."""
        with self._write() as conn:
            row = self._url_row(conn, url, writing=True)
            if row and row["status"] == "started":
                conn.execute(
                    "UPDATE applications SET fields_filled = ?, updated_at = ? WHERE id = ?",
                    (fields_filled, datetime.now().isoformat(), row["id"]),
                )

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def get_recent(
        self, limit: int = 10, status: str | None = None
    ) -> list[TrackedApplication]:
        """Get the most recent applications."""
        if status:
            normalized_status = self._normalize_status(status)
            rows = (
                self._get_conn()
                .execute(
                    "SELECT job_url, job_title, company, applied_at, status "
                    "FROM applications WHERE status = ? ORDER BY applied_at DESC LIMIT ?",
                    (normalized_status, limit),
                )
                .fetchall()
            )
        else:
            rows = (
                self._get_conn()
                .execute(
                    "SELECT job_url, job_title, company, applied_at, status "
                    "FROM applications ORDER BY applied_at DESC LIMIT ?",
                    (limit,),
                )
                .fetchall()
            )
        return [TrackedApplication(**dict(r)) for r in rows]

    def get_stats(self) -> dict[str, int]:
        """Get aggregate statistics."""
        conn = self._get_conn()
        total = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        applied = conn.execute(
            "SELECT COUNT(*) FROM applications WHERE status = 'applied'"
        ).fetchone()[0]
        submitted = conn.execute(
            "SELECT COUNT(*) FROM applications WHERE status = 'submitted'"
        ).fetchone()[0]
        rejected = conn.execute(
            "SELECT COUNT(*) FROM applications WHERE status = 'rejected'"
        ).fetchone()[0]
        interview = conn.execute(
            "SELECT COUNT(*) FROM applications WHERE status = 'interview'"
        ).fetchone()[0]
        abandoned = conn.execute(
            "SELECT COUNT(*) FROM applications WHERE status = 'abandoned'"
        ).fetchone()[0]
        in_progress = conn.execute(
            "SELECT COUNT(*) FROM applications WHERE status = 'started'"
        ).fetchone()[0]
        return {
            "total": total,
            "applied": applied,
            "submitted": submitted,
            "rejected": rejected,
            "interview": interview,
            "abandoned": abandoned,
            "in_progress": in_progress,
        }

    def get_status_counts(self) -> dict[str, int]:
        """Return counts by stored status."""
        rows = (
            self._get_conn()
            .execute(
                "SELECT status, COUNT(*) AS count FROM applications GROUP BY status"
            )
            .fetchall()
        )
        return {r["status"]: int(r["count"]) for r in rows}

    def display_recent(self, limit: int = 10):
        """Display recent applications in a Rich table."""
        apps = self.get_recent(limit)
        if not apps:
            console.print("[dim]No applications tracked yet.[/dim]")
            return

        table = Table(title=f"Recent Applications (last {limit})", show_header=True)
        table.add_column("Title", style="cyan", max_width=40)
        table.add_column("Company", style="white")
        table.add_column("Status", style="bold")
        table.add_column("Date", style="dim")

        status_colors = {
            "applied": "green",
            "submitted": "green",
            "interview": "cyan",
            "rejected": "red",
            "abandoned": "red",
            "started": "yellow",
        }
        for app in apps:
            color = status_colors.get(app.status, "white")
            date_str = app.applied_at[:10] if app.applied_at else ""
            table.add_row(
                app.job_title or "(untitled)",
                app.company or "(unknown)",
                f"[{color}]{app.status}[/{color}]",
                date_str,
            )
        console.print(table)

    def close(self):
        if self._conn:
            self._conn.close()
            self._conn = None


# ---------------------------------------------------------------------------
# Thread-owned default tracker
# ---------------------------------------------------------------------------
_tracker_local = local()


def get_application_tracker() -> ApplicationTracker:
    """Get the application tracker owned by the calling thread."""
    tracker = getattr(_tracker_local, "tracker", None)
    if tracker is None:
        tracker = _tracker_local.tracker = ApplicationTracker()
    return tracker
