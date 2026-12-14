"""Assess fit: judge every open role that passed screening.

Roles are taken most relevant first, so a limited run spends its time where it
matters. Each judgment is recorded as a ``fit`` assessment keyed by its inputs:
the posting text, the evidence, the target titles, and the checker. A role is
only judged again when one of those changes.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field

from jobpilot.engine.domain import (
    SCREEN,
    Assessment,
    Lane,
    Screening,
    Settings,
    Status,
    screen,
)
from jobpilot.engine.domain.fit import (
    EVIDENCE_FIT,
    EVIDENCE_VERSION,
    FIT,
    FIT_VERSION,
    Fit,
    ModelError,
    fit_inputs,
    title_relevance,
)
from jobpilot.engine.domain.ranking import Ranked, build_ranked
from jobpilot.engine.domain.rubric import evaluate
from jobpilot.engine.ports import FitChecker, Ledger

ACTIONABLE = frozenset({Status.NEW, Status.SHORTLISTED, Status.READY})


@dataclass
class FitReport:
    candidates: int = 0
    assessed: int = 0
    up_to_date: int = 0
    deferred: int = 0
    failed: list[str] = field(default_factory=list)
    by_tier: Counter[str] = field(default_factory=Counter)


def assess_fits(
    ledger: Ledger,
    checker: FitChecker,
    settings: Settings,
    *,
    now: str,
    excluded: frozenset[str] = frozenset(),
    limit: int | None = None,
) -> FitReport:
    report = FitReport()
    inputs = fit_inputs(settings, checker.name)
    kind, version = (
        (EVIDENCE_FIT, EVIDENCE_VERSION)
        if settings.fit.evidence_ranking
        else (FIT, FIT_VERSION)
    )
    candidates = []
    for opportunity in ledger.opportunities(Lane.JOB):
        if (
            opportunity.id in excluded
            or ledger.status(opportunity.id) not in ACTIONABLE
        ):
            continue
        posting = ledger.posting(opportunity.id)
        if posting is None:
            continue
        if settings.fit.evidence_ranking or settings.rules.location.require_city_state:
            if not screen(posting, settings).passed:
                continue
        else:
            saved = ledger.latest_assessment(opportunity.id, SCREEN)
            if saved is None or not Screening.from_dict(saved.result).passed:
                continue
        if settings.fit.evidence_ranking:
            card = evaluate(posting, settings)
            relevance = -1 if card.hold else card.total
        else:
            relevance = title_relevance(opportunity.title, settings.targets.titles)
        candidates.append((relevance, opportunity, posting))
    candidates.sort(
        key=lambda row: (-row[0], row[1].company.lower(), row[1].title.lower())
    )

    for _, opportunity, posting in candidates:
        report.candidates += 1
        basis = f"{posting.content_hash}:{inputs}"
        latest = ledger.latest_assessment(opportunity.id, kind)
        if latest is not None and latest.basis == basis:
            report.up_to_date += 1
            report.by_tier[str(latest.result.get("tier", ""))] += 1
            continue
        if limit is not None and report.assessed >= limit:
            report.deferred += 1
            continue
        try:
            fit = checker.assess(posting, settings)
        except ModelError as exc:
            report.failed.append(f"{opportunity.company} — {opportunity.title}: {exc}")
            continue
        # A -> B -> A is a new decision. Include the preceding assessment
        # so append-only deduplication cannot leave B as the latest judgment.
        revision = hashlib.sha256(
            f"{opportunity.id}:{basis}:{latest.id if latest else ''}".encode()
        ).hexdigest()
        ledger.record_assessment(
            Assessment(
                opportunity.id,
                kind,
                version,
                now,
                fit.to_dict(),
                basis,
                id="asm_" + revision[:24],
            )
        )
        report.assessed += 1
        report.by_tier[fit.tier.value] += 1
    return report


def current_grades(
    ledger: Ledger,
    *,
    settings: Settings,
    excluded: frozenset[str] = frozenset(),
    include_held: bool = False,
) -> list[Ranked]:
    """Read the opt-in shortlist without mixing grades with legacy title scores."""
    inputs = fit_inputs(settings)
    kind = EVIDENCE_FIT if settings.fit.evidence_ranking else FIT
    rows = []
    for role in ledger.opportunities(Lane.JOB):
        if role.id in excluded or ledger.status(role.id) not in ACTIONABLE:
            continue
        posting = ledger.posting(role.id)
        if posting is None:
            continue
        screening = screen(posting, settings)
        if not screening.passed:
            continue
        saved = ledger.latest_assessment(role.id, kind)
        if not saved or saved.basis != f"{posting.content_hash}:{inputs}":
            rows.append(build_ranked(role, screening, None))
            continue
        fit = Fit.from_dict(saved.result)
        if not settings.fit.evidence_ranking:
            rows.append(build_ranked(role, screening, fit))
            continue
        card = fit.card
        if card is None or (card.hold and not include_held):
            continue
        reasons = [card.explain()]
        reasons.extend(
            c.detail for c in screening.checks if c.rule == "travel" and "%" in c.detail
        )
        reasons.extend(c.detail for c in screening.unknowns)
        rows.append(Ranked(role, card.total, fit, screening, tuple(reasons)))
    rows.sort(
        key=lambda r: (r.opportunity.company.lower(), r.opportunity.title.lower())
    )
    rows.sort(key=lambda r: r.opportunity.last_seen, reverse=True)
    rows.sort(key=lambda r: (r.judged, r.score), reverse=True)
    return rows
