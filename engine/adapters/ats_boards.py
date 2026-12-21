"""Public ATS job boards (Greenhouse, Lever, Ashby) as a Boards adapter.

Reads only public board APIs and never sends candidate data. Every fetch is
bounded: a timeout, no redirects, a response-size cap, and a posting cap. Board
problems come back as ``BoardResult.error``, never as exceptions. The fetch
safeguards follow the Mac app's hardened scanner (product/sources.py).
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import requests

from jobpilot.engine.domain import (
    BoardResult,
    BoardTarget,
    Lane,
    Listing,
    Posting,
    Workplace,
)

TIMEOUT_SECONDS = 15
MAX_BYTES = 8 * 1024 * 1024
MAX_POSTINGS = 2000
BOARD_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true",
}
_WORKPLACES = {
    "remote": Workplace.REMOTE,
    "hybrid": Workplace.HYBRID,
    "onsite": Workplace.ONSITE,
    "on-site": Workplace.ONSITE,
    "in-office": Workplace.ONSITE,
}


class BoardError(Exception):
    """A board couldn't be read. The message is safe to show the user."""


def html_to_text(markup: str) -> str:
    """Readable plain text from board HTML, one block or list item per line."""
    text = html.unescape(markup or "")  # Greenhouse sends escaped HTML
    text = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", text)
    text = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", text)
    text = re.sub(r"(?i)</\s*(p|div|li|h[1-6]|tr|ul|ol|section)\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = (re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line and line != "-")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))


def _listing(
    target: BoardTarget, job_id: str, title: str, url: str, location: str
) -> Listing:
    return Listing(
        company=target.company or target.token,
        title=title,
        url=url,
        location=location,
        lane=Lane.JOB,
        provider=target.provider,
        tenant=target.token.lower(),
        provider_job_id=job_id,
    )


def _jobs(
    payload: Any,
    key: str | None,
    target: BoardTarget,
    parse_job: Callable[[dict[str, Any], BoardTarget], Posting | None],
    issues: list[str] | None,
) -> list[Posting]:
    jobs = payload
    if key is not None:
        jobs = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise BoardError("the board answered in an unexpected format")
    if len(jobs) > MAX_POSTINGS:
        raise BoardError(f"the board lists more than {MAX_POSTINGS} postings")
    postings = []
    for job in jobs:
        try:
            if not isinstance(job, dict):
                raise BoardError("expected a posting object")
            posting = parse_job(job, target)
        except (BoardError, OverflowError, OSError, ValueError):
            if issues is not None:
                issues.append("malformed posting")
            continue
        if posting is not None:
            postings.append(posting)
    return postings


def _url(value: Any, fallback: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return fallback
    if not isinstance(value, str):
        raise BoardError("expected a posting URL")
    url = value.strip()
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in url):
        raise BoardError("invalid posting URL")
    parsed = urlsplit(url)
    _ = parsed.port  # validates the port, if present
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
    ):
        raise BoardError("invalid posting URL")
    return url


def _entries(value: Any, item_type: type) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list) or any(
        not isinstance(item, item_type) for item in value
    ):
        raise BoardError("invalid posting list")
    return value


def _require_identity(job_id: str, title: str) -> None:
    if not job_id or not title:
        raise BoardError("posting has no job ID or title")


def _greenhouse_job(job: dict[str, Any], target: BoardTarget) -> Posting:
    raw_id = job.get("id")
    job_id = str(raw_id) if type(raw_id) is int else _text(raw_id)
    title = _text(job.get("title"))
    _require_identity(job_id, title)
    token, safe_id = quote(unquote(target.token), safe=""), quote(job_id, safe="")
    url = _url(
        job.get("absolute_url"), f"https://boards.greenhouse.io/{token}/jobs/{safe_id}"
    )
    place = job.get("location")
    location = _text(place.get("name")) if isinstance(place, dict) else _text(place)
    offices = (
        _text(office.get("name")) for office in _entries(job.get("offices"), dict)
    )
    return Posting(
        listing=_listing(target, job_id, title, url, location),
        description=html_to_text(_text(job.get("content"))),
        locations=_unique([location, *offices]),
        posted_at=_text(job.get("updated_at")),
    )


def parse_greenhouse(
    payload: Any, target: BoardTarget, issues: list[str] | None = None
) -> list[Posting]:
    return _jobs(payload, "jobs", target, _greenhouse_job, issues)


def _lever_pay(job: dict[str, Any]) -> str:
    salary = job.get("salaryRange")
    if (
        isinstance(salary, dict)
        and salary.get("currency") == "USD"
        and "year" in _text(salary.get("interval"))
    ):
        low, high = salary.get("min"), salary.get("max")
        if isinstance(low, int | float) and isinstance(high, int | float):
            return f"${int(low):,} – ${int(high):,}"
    return _text(job.get("salaryDescriptionPlain"))


def _lever_job(job: dict[str, Any], target: BoardTarget) -> Posting:
    job_id, title = _text(job.get("id")), _text(job.get("text"))
    _require_identity(job_id, title)
    url = _url(
        job.get("hostedUrl"),
        f"https://jobs.lever.co/{quote(unquote(target.token), safe='')}/{quote(job_id, safe='')}",
    )
    categories = (
        job.get("categories") if isinstance(job.get("categories"), dict) else {}
    )
    location = _text(categories.get("location"))
    # Lever's lists are titled sections ("Requirements", "Nice to have");
    # a trailing colon keeps them recognizable as section headings.
    sections = [
        f"{_text(section.get('text'))}:\n{html_to_text(_text(section.get('content')))}"
        for section in _entries(job.get("lists"), dict)
    ]
    description = "\n".join(
        part
        for part in (
            _text(job.get("descriptionPlain")),
            *sections,
            _text(job.get("additionalPlain")),
        )
        if part
    )
    created = job.get("createdAt")
    posted_at = (
        datetime.fromtimestamp(created / 1000, UTC).isoformat(timespec="seconds")
        if isinstance(created, int | float)
        else ""
    )
    return Posting(
        listing=_listing(target, job_id, title, url, location),
        description=description,
        workplace=_WORKPLACES.get(
            _text(job.get("workplaceType")).lower(), Workplace.UNKNOWN
        ),
        locations=_unique(
            [location, *map(_text, _entries(categories.get("allLocations"), str))]
        ),
        compensation=_lever_pay(job),
        employment_type=_text(categories.get("commitment")),
        posted_at=posted_at,
    )


def parse_lever(
    payload: Any, target: BoardTarget, issues: list[str] | None = None
) -> list[Posting]:
    return _jobs(payload, None, target, _lever_job, issues)


def _ashby_job(job: dict[str, Any], target: BoardTarget) -> Posting | None:
    if job.get("isListed") is False:
        return None
    job_id, title = _text(job.get("id")), _text(job.get("title"))
    _require_identity(job_id, title)
    url = _url(
        job.get("jobUrl"),
        f"https://jobs.ashbyhq.com/{quote(unquote(target.token), safe='')}/{quote(job_id, safe='')}",
    )
    location = _text(job.get("location"))
    secondary = (
        _text(place.get("location"))
        for place in _entries(job.get("secondaryLocations"), dict)
    )
    workplace = _WORKPLACES.get(_text(job.get("workplaceType")).lower()) or (
        Workplace.REMOTE if job.get("isRemote") is True else Workplace.UNKNOWN
    )
    pay = job.get("compensation") if isinstance(job.get("compensation"), dict) else {}
    return Posting(
        listing=_listing(target, job_id, title, url, location),
        description=_text(job.get("descriptionPlain"))
        or html_to_text(_text(job.get("descriptionHtml"))),
        workplace=workplace,
        locations=_unique([location, *secondary]),
        compensation=_text(pay.get("compensationTierSummary")),
        employment_type=_text(job.get("employmentType")),
        posted_at=_text(job.get("publishedAt")),
    )


def parse_ashby(
    payload: Any, target: BoardTarget, issues: list[str] | None = None
) -> list[Posting]:
    return _jobs(payload, "jobs", target, _ashby_job, issues)


PARSERS: dict[str, Callable[[Any, BoardTarget, list[str]], list[Posting]]] = {
    "greenhouse": parse_greenhouse,
    "lever": parse_lever,
    "ashby": parse_ashby,
}


class HttpBoards:
    """Boards read over HTTPS from each provider's public API."""

    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": "JobPilot (+https://github.com/Vartabg/jobpilot)",
            }
        )

    def fetch(self, target: BoardTarget) -> BoardResult:
        if target.provider not in BOARD_URLS:
            return BoardResult(
                target, error=f"{target.provider} boards aren't supported yet"
            )
        url = BOARD_URLS[target.provider].format(quote(unquote(target.token), safe=""))
        issues: list[str] = []
        try:
            postings = PARSERS[target.provider](self._get_json(url), target, issues)
        except BoardError as exc:
            return BoardResult(target, error=str(exc))
        error = (
            f"the board sent {len(issues)} malformed posting(s); inventory is incomplete"
            if issues
            else ""
        )
        return BoardResult(target, tuple(postings), error)

    def _get_json(self, url: str) -> Any:
        try:
            response = self.session.get(
                url, timeout=TIMEOUT_SECONDS, allow_redirects=False, stream=True
            )
        except requests.RequestException:
            raise BoardError("the board is unreachable") from None
        try:
            if 300 <= response.status_code < 400:
                raise BoardError("the board redirected; it may have moved")
            if response.status_code != 200:
                raise BoardError(f"the board answered HTTP {response.status_code}")
            body = bytearray()
            try:
                for chunk in response.iter_content(chunk_size=65536):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise BoardError("the board's response was too large")
            except requests.RequestException:
                raise BoardError("the board stopped responding") from None
            try:
                return json.loads(bytes(body))
            except ValueError:
                raise BoardError("the board didn't answer with JSON") from None
        finally:
            response.close()
