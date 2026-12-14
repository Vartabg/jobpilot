"""Local evidence grading. Only points and review reasons leave the scorer."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from jobpilot.engine.domain.facts import (
    annual_pay_max,
    is_optional,
    required_years,
    sections,
)
from jobpilot.engine.domain.posting import Posting
from jobpilot.engine.domain.settings import Settings


def grade(score: int) -> str:
    for threshold, letter in ((95, "A+"), (85, "A"), (75, "B"), (65, "C")):
        if score >= threshold:
            return letter
    return "D"


@dataclass(frozen=True)
class Scorecard:
    demonstrated: int
    transferable: int
    duties: int
    direction: int
    level: int
    rewards: int
    hold: str = ""
    field_service: bool = False

    @property
    def total(self) -> int:
        return (
            self.demonstrated
            + self.transferable
            + self.duties
            + self.direction
            + self.level
            + self.rewards
        )

    @property
    def grade(self) -> str:
        return grade(self.total)

    def explain(self) -> str:
        return (
            f"Proof {self.demonstrated}/30, transfer {self.transferable}/20, "
            f"tasks {self.duties}/20, direction {self.direction}/15, "
            f"level {self.level}/10, pay/growth {self.rewards}/5"
        )


@lru_cache(maxsize=1024)
def _concept(group: str) -> re.Pattern[str]:
    # Literal alternatives only. A configured synonym never adds a second point.
    terms = [re.escape(s.strip()) for s in group.split("|") if s.strip()]
    if not terms:
        raise ValueError("Empty evidence concept")
    return re.compile(r"(?<!\w)(?:" + "|".join(terms) + r")(?!\w)", re.I)


def _hits(groups: tuple[str, ...], text: str) -> set[str]:
    return {group.casefold() for group in groups if _concept(group).search(text)}


_ACTION = re.compile(
    r"(?:^|\byou(?: will|['\u2019]ll| can) |:\s+)(?:[\w-]+ly\s+)?"
    r"(?:build|develop|create|write|maintain|deliver|integrate|test|deploy|monitor|"
    r"implement|support|debug|diagnose|configure|reproduce|design|automate|investigate|"
    r"onboard|manage|triage|partner|assist|help|work|resolve|install|repair|"
    r"troubleshoot|improve|ship|prototype|collaborate|operate|document|analyze|run|"
    r"validate|optimize|own|connect|translate|identify|teach|guide|lead|use|provide|"
    r"solve|handle|drive|take|ensure|serve|conduct|understand|perform|complete|"
    r"participate|respond|learn|read|track|evaluate|contribute|escalate|act|answer)\b",
    re.I,
)
_GROWTH = re.compile(
    r"\b(?:mentorship|mentoring|career development|professional development|"
    r"learning budget|tuition reimbursement|growth opportunities|career growth|"
    r"training budget|career progression|advancement opportunities)\b",
    re.I,
)
_ENTRY = re.compile(
    r"\b(?:entry[- ]level|early[- ]career|new grads?|equivalent experience|"
    r"equivalent work experience|self[- ]taught|junior|apprentice|0\s*[-–]\s*\d\+? years?)\b",
    re.I,
)
_EXPLICIT = re.compile(
    r"\b(?:must|required|mandatory|non-negotiable|need to have)\b", re.I
)
_CREDENTIAL = re.compile(
    r"\b(?:licen[cs]e[d]?|certified|certifications?|clearance|doctorate|ph\.?d|"
    r"bachelor['\u2019]?s?|master['\u2019]?s?|degree)\b",
    re.I,
)
_FIELD = re.compile(r"\b(?:field service|field technician|service technician)\b", re.I)


def _review(lines: list[tuple[str, str]], settings: Settings) -> str:
    """Look beyond partial keyword matches, including compound credentials."""
    targets = settings.targets
    for kind, line in lines:
        if kind == "preferred":
            continue
        for part in re.split(
            r";|\.\s+|,\s+but\s+|,\s+(?=.{0,50}(?:preferred|optional))", line
        ):
            if is_optional(part) or re.search(
                r"\b(?:not required|no .+ required)\b", part, re.I
            ):
                continue
            explicit = _EXPLICIT.search(part)
            if (
                kind != "required"
                and not explicit
                and not re.search(
                    r"\b(?:you have|hands-on experience|experience required)\b",
                    part,
                    re.I,
                )
            ):
                continue
            if _hits(targets.review_terms, part):
                return "Review required specialty experience"
            if _CREDENTIAL.search(part) and not re.search(
                r"\bequivalent\b|\bin lieu of\b", line, re.I
            ):
                return "Verify mandatory credential"
            if (
                explicit
                and re.search(
                    r"\b(?:experience|proficiency|knowledge|skills?|expertise|must (?:have|know)|required)\b",
                    part,
                    re.I,
                )
                and not _hits(
                    targets.demonstrated + targets.transferable + targets.skills, part
                )
            ):
                return "Check unsupported mandatory experience"
    return ""


def evaluate(posting: Posting, settings: Settings) -> Scorecard:
    """Calculate the six independent, capped contributions before applying holds."""
    targets = settings.targets
    lines = list(sections(posting.description))
    # Exclude marketing prose. Accept duties and requirement-like text even
    # when the board has no recognizable section headers.
    relevant = []
    duties = set()
    for kind, line in lines:
        if kind == "preferred" or is_optional(line):
            continue
        action = _ACTION.search(line)
        if (
            kind == "required"
            or action
            or re.search(
                r"\b(?:experience|proficiency|familiarity|you have|you are|you can|"
                r"expertise|strong|knowledge|ability|comfortable|skills|self-taught|"
                r"entry.level|early.career|equivalent|working with|must)\b",
                line,
                re.I,
            )
        ):
            relevant.append(line)
        if action and _hits(
            targets.demonstrated + targets.skills + targets.transferable, line
        ):
            duties.add(line.casefold())
    core = "\n".join(relevant)
    proof = _hits(targets.demonstrated, core)
    transfer = _hits(targets.transferable, core) - proof
    # Career direction is about what the person will build or operate.
    duty_text = "\n".join(sorted(duties))
    direction = _hits(targets.goals, duty_text)
    years = required_years(posting.description)
    if years is not None:
        level = 10 if years <= 2 else 5 if years <= 4 else 0
    else:
        level = 10 if _ENTRY.search(core) else 5
    pay = annual_pay_max(posting.compensation)
    if not pay:
        for pay_line in re.finditer(
            r"(?:salary|base pay|compensation|pay range)[^\n]*(?:\n\s*\$[^\n]*)?",
            posting.description,
            re.I,
        ):
            pay = annual_pay_max(pay_line.group())
            if pay:
                break
    rewards = 2 if pay and pay >= settings.rules.pay_floor else 0
    if _GROWTH.search(posting.description):
        rewards += 3
    hold = _review(lines, settings)
    if (
        not proof
        or not duties
        or not _hits(targets.demonstrated + targets.skills, duty_text)
    ):
        hold = hold or "Check direct evidence for the day-to-day work"
    return Scorecard(
        min(3, len(proof)) * 10,
        min(2, len(transfer)) * 10,
        min(2, len(duties)) * 10,
        min(3, len(direction)) * 5,
        level,
        rewards,
        hold,
        bool(_FIELD.search(posting.listing.title)),
    )
