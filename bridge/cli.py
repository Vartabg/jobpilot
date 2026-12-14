"""`jobpilot ledger`: bring legacy data into the one ledger, and look inside it."""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.table import Table

from jobpilot.bridge import importers, sources
from jobpilot.bridge.prior_attempts import exclusions
from jobpilot.core.config import DATA_DIR
from jobpilot.engine.adapters.sqlite_ledger import LEDGER_FILENAME, SQLiteLedger
from jobpilot.engine.adapters.toml_settings import SETTINGS_FILENAME, TomlSettings
from jobpilot.engine.domain import (
    SCREEN,
    BoardTarget,
    Lane,
    Screening,
    Settings,
    SettingsError,
    Status,
    screen,
    utc_now,
)
from jobpilot.engine.domain.ranking import Ranked
from jobpilot.engine.domain.settings import FitEngine
from jobpilot.engine.ports import Boards, FitChecker
from jobpilot.engine.service.fit import FitReport, assess_fits, current_grades
from jobpilot.engine.service.ranking import rank_opportunities
from jobpilot.engine.service.refresh import RefreshReport, refresh

app = typer.Typer(
    help="The one opportunity ledger: import legacy data and inspect it.",
    no_args_is_help=True,
)
console = Console()


def _modified_or_now(path: Path) -> str:
    """When a store was last written: the best guess for undated rows."""
    moment = (
        datetime.fromtimestamp(path.stat().st_mtime, UTC)
        if path.exists()
        else datetime.now(UTC)
    )
    return moment.isoformat(timespec="seconds")


def _gigs_paths() -> tuple[Path, Path]:
    from jobpilot.gigs.core.paths import data_dir, pipeline_dir

    return pipeline_dir() / "pipeline.md", data_dir() / "first_seen.json"


def _status_counts(ledger: SQLiteLedger) -> Counter[tuple[Lane, Status]]:
    return Counter(
        (opportunity.lane, ledger.status(opportunity.id))
        for opportunity in ledger.opportunities()
    )


def _print_status(counts: Counter[tuple[Lane, Status]]) -> None:
    table = Table(title="Ledger by status")
    table.add_column("Status")
    for lane in Lane:
        table.add_column(lane.value.title() + "s", justify="right")
    table.add_column("Total", justify="right")
    for status in Status:
        row = [counts[(lane, status)] for lane in Lane]
        if any(row):
            table.add_row(status.value.replace("_", " "), *map(str, row), str(sum(row)))
    console.print(table)


@app.command("import")
def import_legacy(
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run", help="Show what would change without writing anything."
        ),
    ] = False,
    ledger: Annotated[
        Path | None, typer.Option(help="Ledger file (default: data/opportunities.db).")
    ] = None,
    queue: Annotated[Path | None, typer.Option(help="queue.json to import.")] = None,
    tracker: Annotated[
        Path | None, typer.Option(help="applications.db to import.")
    ] = None,
    pipeline: Annotated[
        Path | None, typer.Option(help="Gigs pipeline.md to import.")
    ] = None,
    first_seen: Annotated[
        Path | None, typer.Option(help="Gigs first_seen.json.")
    ] = None,
) -> None:
    """Import the tracker, queue, and gig pipeline into the ledger. Safe to re-run."""
    ledger_path = ledger or DATA_DIR / LEDGER_FILENAME
    queue = queue or DATA_DIR / "queue.json"
    tracker = tracker or DATA_DIR / "applications.db"
    if pipeline is None or first_seen is None:
        default_pipeline, default_first_seen = _gigs_paths()
        pipeline = pipeline or default_pipeline
        first_seen = first_seen or default_first_seen

    # The tracker goes first: it knows real application dates, so the queue's
    # undated "applied" marks are skipped when the tracker already has them.
    loaders: list[
        tuple[str, Callable[[], tuple[list[importers.ImportRecord], list[str]]]]
    ] = [
        (
            "tracker",
            lambda: importers.from_tracker(
                sources.read_tracker(tracker), default_time=_modified_or_now(tracker)
            ),
        ),
        (
            "queue",
            lambda: importers.from_queue(
                sources.read_queue(queue), default_time=_modified_or_now(queue)
            ),
        ),
        (
            "pipeline",
            lambda: importers.from_pipeline(
                sources.read_pipeline(pipeline),
                first_seen=sources.read_first_seen(first_seen),
                default_time=_modified_or_now(pipeline),
            ),
        ),
    ]
    batches: list[tuple[str, list[importers.ImportRecord], list[str]]] = []
    failures: list[str] = []
    for name, load in loaders:
        try:
            batches.append((name, *load()))
        except (OSError, ValueError, sqlite3.Error) as exc:
            failures.append(f"{name}: {exc}")

    with tempfile.TemporaryDirectory(prefix="jobpilot-ledger-dry-run-") as scratch:
        target = ledger_path
        if dry_run:
            # Rehearse on a copy so the real ledger is never touched.
            target = Path(scratch) / LEDGER_FILENAME
            if ledger_path.exists():
                with (
                    closing(sqlite3.connect(ledger_path)) as real,
                    closing(sqlite3.connect(target)) as copy,
                ):
                    real.backup(copy)
        with SQLiteLedger(target) as store:
            reports = [
                importers.write(store, records, source=name, skipped=skipped)
                for name, records, skipped in batches
            ]
            counts = _status_counts(store)

    _print_reports(reports, failures)
    _print_status(counts)
    if dry_run:
        console.print("[yellow]Dry run: nothing was written.[/yellow]")
    else:
        console.print(f"[green]Ledger updated:[/green] {ledger_path}")
    if failures:
        raise typer.Exit(1)


def _print_reports(reports: list[importers.ImportReport], failures: list[str]) -> None:
    table = Table(title="Import")
    for column in (
        "Source",
        "Rows",
        "New roles",
        "Events added",
        "Already recorded",
        "Skipped",
    ):
        table.add_column(column, justify="left" if column == "Source" else "right")
    for report in reports:
        cells: list[Any] = [
            report.records,
            report.new_opportunities,
            report.events_added,
            report.events_already_recorded,
            len(report.skipped),
        ]
        table.add_row(report.source, *map(str, cells))
    console.print(table)
    for report in reports:
        for reason in report.skipped:
            console.print(f"[yellow]skipped[/yellow] {reason}")
    for failure in failures:
        console.print(f"[red]could not read[/red] {failure}")


@app.command("status")
def ledger_status(
    ledger: Annotated[
        Path | None, typer.Option(help="Ledger file (default: data/opportunities.db).")
    ] = None,
) -> None:
    """Count opportunities by lane and status."""
    path = ledger or DATA_DIR / LEDGER_FILENAME
    if not path.exists():
        console.print("No ledger yet. Run `jobpilot ledger import` first.")
        raise typer.Exit(1)
    with SQLiteLedger(path) as store:
        _print_status(_status_counts(store))


# ----- boards -------------------------------------------------------------------

BOARD_PROVIDERS = frozenset({"greenhouse", "lever", "ashby"})
_ACTIONABLE = frozenset({Status.NEW, Status.SHORTLISTED, Status.READY})


def _make_boards() -> Boards:
    """The live board reader. Tests replace this."""
    from jobpilot.engine.adapters.ats_boards import HttpBoards

    return HttpBoards()


def board_targets(portals: Path, only: str | None = None) -> list[BoardTarget]:
    """Enabled Greenhouse, Lever, and Ashby boards from the legacy portals.json."""
    data = json.loads(portals.read_text()) if portals.exists() else []
    targets = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or item.get("enabled", True) is False:
            continue
        provider = str(item.get("portal", "")).strip().lower()
        token = str(item.get("value", "")).strip()
        if provider not in BOARD_PROVIDERS or not token:
            continue
        if only and only.lower() not in {token.lower(), f"{provider}:{token}".lower()}:
            continue
        targets.append(
            BoardTarget(provider, token, str(item.get("label") or token).strip())
        )
    return targets


@contextmanager
def _ledger_for(path: Path, dry_run: bool) -> Iterator[SQLiteLedger]:
    """The real ledger, or a throwaway copy of it for a dry run."""
    with tempfile.TemporaryDirectory(prefix="jobpilot-ledger-dry-run-") as scratch:
        target = path
        if dry_run:
            target = Path(scratch) / LEDGER_FILENAME
            if path.exists():
                with (
                    closing(sqlite3.connect(path)) as real,
                    closing(sqlite3.connect(target)) as copy,
                ):
                    real.backup(copy)
        with SQLiteLedger(target) as store:
            yield store


def _print_refresh(report: RefreshReport) -> None:
    table = Table(title="Refresh")
    for column in (
        "Boards",
        "Failed",
        "Postings",
        "New",
        "Reopened",
        "Closed",
        "Passed rules",
        "Failed rules",
    ):
        table.add_column(column, justify="right")
    table.add_row(
        *map(
            str,
            (
                report.boards,
                len(report.failed_boards),
                report.postings,
                report.new_roles,
                report.reopened,
                report.closed,
                report.passed,
                report.failed,
            ),
        )
    )
    console.print(table)
    if report.failures_by_rule:
        reasons = ", ".join(
            f"{rule} {count}" for rule, count in report.failures_by_rule.most_common()
        )
        console.print(f"Failed by rule: {reasons}", markup=False)
    if report.unknowns_by_rule:
        unsure = ", ".join(
            f"{rule} {count}" for rule, count in report.unknowns_by_rule.most_common()
        )
        console.print(f"Unsure (kept for review): {unsure}", markup=False)
    for failure in report.failed_boards:
        console.print(f"[yellow]board skipped[/yellow] {failure}")


@app.command("refresh")
def refresh_boards(
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run", help="Show what would change without writing anything."
        ),
    ] = False,
    ledger: Annotated[
        Path | None, typer.Option(help="Ledger file (default: data/opportunities.db).")
    ] = None,
    portals: Annotated[
        Path | None, typer.Option(help="Boards to read (default: data/portals.json).")
    ] = None,
    settings: Annotated[
        Path | None, typer.Option(help="Settings file (default: data/jobpilot.toml).")
    ] = None,
    only: Annotated[
        str | None, typer.Option(help="Read one board, by token or provider:token.")
    ] = None,
) -> None:
    """Read every job board, store full postings, and screen them against your rules."""
    try:
        loaded, warnings = TomlSettings(settings or DATA_DIR / SETTINGS_FILENAME).load()
    except SettingsError as exc:
        for problem in exc.problems:
            console.print(f"[red]✗[/red] {problem}")
        raise typer.Exit(1) from None
    for warning in warnings:
        console.print(f"[yellow]![/yellow] {warning}")
    targets = board_targets(portals or DATA_DIR / "portals.json", only)
    if not targets:
        console.print("No Greenhouse, Lever, or Ashby boards to read.")
        raise typer.Exit(1)
    with _ledger_for(ledger or DATA_DIR / LEDGER_FILENAME, dry_run) as store:
        report = refresh(store, _make_boards(), targets, loaded, now=utc_now())
    _print_refresh(report)
    console.print(
        "[yellow]Dry run: nothing was written.[/yellow]"
        if dry_run
        else "[green]Ledger updated.[/green]"
    )


def _settings(path: Path | None) -> Settings:
    source = TomlSettings(path or DATA_DIR / SETTINGS_FILENAME)
    if path is not None and not path.is_file():
        raise typer.BadParameter("Settings file not found")
    try:
        loaded, warnings = source.load()
    except SettingsError as exc:
        for problem in exc.problems:
            console.print(f"[red]✗[/red] {problem}")
        raise typer.Exit(1) from None
    for warning in warnings:
        console.print(f"[yellow]![/yellow] {warning}")
    return loaded


def _excluded(store: SQLiteLedger, loaded: Settings, path: Path) -> frozenset[str]:
    if not loaded.fit.evidence_ranking:
        return frozenset()
    try:
        if not loaded.fit.application_events:
            raise ValueError("Missing tracker path")
        return exclusions(
            Path(loaded.fit.application_events).expanduser(),
            path.with_name("applications.db"),
            store.opportunities(Lane.JOB),
        )
    except (OSError, ValueError, sqlite3.Error, csv.Error):
        console.print(
            "Prior application check pending. Verify fit.application_events and applications.db."
        )
        raise typer.Exit(1) from None


def _rows(
    store: SQLiteLedger, loaded: Settings, path: Path, *, include_held: bool = False
) -> list[Ranked]:
    if loaded.fit.evidence_ranking or loaded.rules.location.require_city_state:
        return current_grades(
            store,
            settings=loaded,
            include_held=include_held,
            excluded=_excluded(store, loaded, path),
        )
    return rank_opportunities(store)


@app.command("screened")
def screened(
    settings: Annotated[Path | None, typer.Option(help="Local settings file.")] = None,
    ledger: Annotated[
        Path | None, typer.Option(help="Ledger file (default: data/opportunities.db).")
    ] = None,
    failed: Annotated[
        bool, typer.Option("--failed", help="Show roles that broke a rule, and why.")
    ] = False,
    limit: Annotated[int, typer.Option(help="Most rows to show.")] = 50,
) -> None:
    """Open roles that pass your rules, or with --failed, the ones that don't and why."""
    path = ledger or DATA_DIR / LEDGER_FILENAME
    if not path.exists():
        console.print("No ledger yet. Run `jobpilot ledger refresh` first.")
        raise typer.Exit(1)
    rows: list[tuple[str, str, str, str]] = []
    loaded = _settings(settings)
    with SQLiteLedger(path) as store:
        for opportunity in store.opportunities(Lane.JOB):
            if store.status(opportunity.id) not in _ACTIONABLE:
                continue
            posting = store.posting(opportunity.id)
            if loaded.fit.evidence_ranking or loaded.rules.location.require_city_state:
                if posting is None:
                    continue
                screening = screen(posting, loaded)
            else:
                assessment = store.latest_assessment(opportunity.id, SCREEN)
                if assessment is None:
                    continue
                screening = Screening.from_dict(assessment.result)
            if screening.passed == failed:
                continue
            where = (
                " / ".join(posting.all_locations[:2])
                if posting
                else opportunity.location
            )
            if posting and posting.workplace.value != "unknown":
                where = f"{posting.workplace.value}: {where}"
            notes = screening.failures if failed else screening.unknowns
            rows.append(
                (
                    opportunity.company,
                    opportunity.title,
                    where,
                    "; ".join(check.detail for check in notes),
                )
            )
    rows.sort(key=lambda row: (row[0].lower(), row[1].lower()))
    table = Table(title=f"{'Failed' if failed else 'Passed'} your rules ({len(rows)})")
    for column in ("Company", "Role", "Where", "Why" if failed else "Check"):
        table.add_column(column, overflow="fold")
    for row in rows[:limit]:
        table.add_row(*row)
    console.print(table)


# ----- fit ------------------------------------------------------------------------

_TIER_ORDER = {"strong": 0, "possible": 1, "stretch": 2, "off_target": 3}


def _make_checker(engine: FitEngine, model: str) -> FitChecker:
    """The fit checker for an engine. Tests replace this."""
    if engine is FitEngine.RULES:
        from jobpilot.engine.adapters.rules_fit import RulesFit

        return RulesFit()
    from jobpilot.engine.adapters.fit_graph import GraphFit
    from jobpilot.engine.adapters.ollama_model import OllamaModel

    return GraphFit(OllamaModel(model))


def _print_fit_report(report: FitReport) -> None:
    table = Table(title="Fit check")
    for column in (
        "Open roles that passed",
        "Judged now",
        "Already current",
        "Waiting",
        "Failed",
    ):
        table.add_column(column, justify="right")
    table.add_row(
        *map(
            str,
            (
                report.candidates,
                report.assessed,
                report.up_to_date,
                report.deferred,
                len(report.failed),
            ),
        )
    )
    console.print(table)
    if report.by_tier:
        tiers = ", ".join(
            f"{tier.replace('_', ' ')} {report.by_tier[tier]}"
            for tier in sorted(
                report.by_tier, key=lambda name: _TIER_ORDER.get(name, 9)
            )
        )
        console.print(f"By tier: {tiers}", markup=False)
    for failure in report.failed:
        console.print(f"[yellow]not judged[/yellow] {failure}")


@app.command("fit")
def fit_roles(
    engine: Annotated[
        str | None, typer.Option(help='"rules" or "ollama" (default: from settings).')
    ] = None,
    model: Annotated[
        str | None, typer.Option(help="Ollama model (default: from settings).")
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option(help="Judge at most this many roles now, most relevant first."),
    ] = None,
    allow_cloud: Annotated[
        bool,
        typer.Option(
            "--allow-cloud", help="Allow an Ollama model that runs on remote servers."
        ),
    ] = False,
    ledger: Annotated[
        Path | None, typer.Option(help="Ledger file (default: data/opportunities.db).")
    ] = None,
    settings: Annotated[
        Path | None, typer.Option(help="Settings file (default: data/jobpilot.toml).")
    ] = None,
) -> None:
    """Judge how well each open role that passed your rules fits you."""
    loaded = _settings(settings)
    try:
        chosen = FitEngine(engine.lower()) if engine else loaded.fit.engine
    except ValueError:
        console.print('--engine must be "rules" or "ollama".')
        raise typer.Exit(1) from None
    chosen_model = model or loaded.fit.model
    if chosen is FitEngine.OLLAMA and not chosen_model:
        console.print("Name a model with --model, or set [fit] model in your settings.")
        raise typer.Exit(1)
    if (
        chosen is FitEngine.OLLAMA
        and chosen_model.endswith(":cloud")
        and not allow_cloud
    ):
        console.print(
            f"{chosen_model} runs on remote servers, so posting text and your skills list would leave "
            "this computer. Re-run with --allow-cloud to allow that."
        )
        raise typer.Exit(1)
    path = ledger or DATA_DIR / LEDGER_FILENAME
    if not path.exists():
        console.print("No ledger yet. Run `jobpilot ledger refresh` first.")
        raise typer.Exit(1)
    with SQLiteLedger(path) as store:
        report = assess_fits(
            store,
            _make_checker(chosen, chosen_model),
            loaded,
            excluded=_excluded(store, loaded, path),
            now=utc_now(),
            limit=limit,
        )
    _print_fit_report(report)


@app.command("fits")
def show_fits(
    settings: Annotated[Path | None, typer.Option(help="Local settings file.")] = None,
    tier: Annotated[
        str | None,
        typer.Option(help="Only this tier: strong, possible, stretch, or off_target."),
    ] = None,
    limit: Annotated[int, typer.Option(help="Most rows to show.")] = 30,
    ledger: Annotated[
        Path | None, typer.Option(help="Ledger file (default: data/opportunities.db).")
    ] = None,
) -> None:
    """Inspect grades including review holds, highest raw score first."""
    path = ledger or DATA_DIR / LEDGER_FILENAME
    if not path.exists():
        console.print("No ledger yet. Run `jobpilot ledger refresh` first.")
        raise typer.Exit(1)
    loaded = _settings(settings)
    with SQLiteLedger(path) as store:
        rows = _rows(store, loaded, path, include_held=True)
    judged = [
        r for r in rows if r.fit and (not tier or r.fit.tier.value == tier.lower())
    ]
    table = Table(title=f"Fit ({len(judged)} judged)")
    for column in ("Fit", "Company", "Role", "Score", "Review"):
        table.add_column(column, overflow="fold")
    for row in judged[:limit]:
        fit = row.fit
        assert fit is not None
        table.add_row(
            ("Hold" if fit.card.hold else fit.card.grade)
            if fit.card
            else fit.tier.value.replace("_", " "),
            row.opportunity.company,
            row.opportunity.title,
            f"{row.score:g}",
            (fit.card.hold or fit.card.explain()) if fit.card else fit.biggest_gap,
        )
    console.print(table)


@app.command("ranked")
def show_ranked(
    settings: Annotated[Path | None, typer.Option(help="Local settings file.")] = None,
    field_service: Annotated[
        bool, typer.Option("--field-service", help="Show just field service grades.")
    ] = False,
    limit: Annotated[int, typer.Option(help="Most rows to show.")] = 20,
    ledger: Annotated[
        Path | None, typer.Option(help="Ledger file (default: data/opportunities.db).")
    ] = None,
) -> None:
    """Saved roles that passed your rules, ranked by fit, best first."""
    path = ledger or DATA_DIR / LEDGER_FILENAME
    if not path.exists():
        console.print("No ledger yet. Run `jobpilot ledger refresh` first.")
        raise typer.Exit(1)
    loaded = _settings(settings)
    with SQLiteLedger(path) as store:
        ranked = _rows(store, loaded, path)
        if loaded.fit.evidence_ranking:
            pending = sum(not row.judged for row in ranked)
            if pending:
                console.print(
                    f"{pending} pending. Run ledger fit with the same settings."
                )
            ranked = [
                row
                for row in ranked
                if row.fit
                and row.fit.card
                and row.fit.card.field_service == field_service
            ]
            if not field_service:
                console.print(
                    "Separate field service results: ledger ranked --field-service"
                )
        places = {}
        for row in ranked[:limit]:
            if loaded.rules.location.require_city_state:
                places[row.opportunity.id] = next(
                    c.detail for c in row.screening.checks if c.rule == "location"
                )
                continue
            posting = store.posting(row.opportunity.id)
            places[row.opportunity.id] = (
                " / ".join(posting.all_locations[:2])
                if posting
                else row.opportunity.location
            )
    if loaded.fit.evidence_ranking:
        console.print(
            "Saved postings only. Verify the opening and requirements before applying."
        )
    table = Table(title=f"Ranked roles ({len(ranked)} passed your rules)")
    for column in ("#", "Score", "Fit", "Company", "Role", "Where", "Why"):
        table.add_column(column, overflow="fold")
    for index, row in enumerate(ranked[:limit], start=1):
        table.add_row(
            str(index),
            f"{row.score:.0f}" if row.judged else "—",
            row.fit.card.grade
            if row.fit and row.fit.card
            else (row.fit.tier.value.replace("_", " ") if row.fit else "not judged"),
            row.opportunity.company,
            row.opportunity.title,
            places[row.opportunity.id],
            "; ".join(row.reasons),
        )
    console.print(table)
    unjudged = sum(1 for row in ranked if not row.judged)
    if unjudged:
        console.print(
            f"{unjudged} role{'s' if unjudged > 1 else ''} not judged yet — "
            "run `jobpilot ledger fit` to rank them by fit too."
        )
