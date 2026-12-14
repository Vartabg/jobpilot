"""Read-only attempt checks for the evidence shortlist. No email or contact data."""

from __future__ import annotations

import csv
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

from jobpilot.engine.domain import Opportunity, identify_role


def exclusions(
    events: Path, database: Path, roles: Iterable[Opportunity]
) -> frozenset[str]:
    """Hold attempted requisitions, including unverified submissions and drafts."""
    identities: set[str] = set()
    references: set[tuple[str, str]] = set()

    def add(company: str, reference: str) -> None:
        reference = reference.strip()
        if not reference:
            return
        key = identify_role(reference).key
        if key:
            identities.add(key)
        else:
            references.add((company.casefold().strip(), reference.casefold()))

    with events.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source, strict=True)
        required = {"company", "posting_url_or_requisition_id", "status"}
        if not required.issubset(rows.fieldnames or ()):
            raise ValueError("Missing event columns")
        for row in rows:
            if None in row or any(row[k] is None for k in required):
                raise ValueError("Invalid event row")
            add(row["company"], row["posting_url_or_requisition_id"])
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        for company, url in db.execute("SELECT company, job_url FROM applications"):
            add(company or "", url or "")

    def attempted(role: Opportunity) -> bool:
        observed = identify_role(role.url)
        req = role.provider_job_id or observed.provider_job_id
        return (
            role.identity_key in identities
            or observed.key in identities
            or (role.company.casefold().strip(), req.casefold()) in references
        )

    return frozenset(role.id for role in roles if attempted(role))
