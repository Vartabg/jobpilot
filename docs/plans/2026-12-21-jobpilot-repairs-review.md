# Independent design review · JobPilot repairs

**Scope** 18 findings, source baseline 43fe913, plan 2026-12-21-jobpilot-repairs.md v1 and v2.

**Evidence** Fresh native Codex reviewer repair_plan_review, independent context, read-only. The pinned Gemini model was unavailable. The reviewer read the v1 plan, review specification, docs/APPLICATION_FLOW.md and relevant sections of cli.py, core/{form_filler,engine_run,application_tracker,application_evidence}.py, extension/{actions,content,diagnostics}.js, engine/{domain/identity,adapters/sqlite_ledger,service/refresh}.py, product/{api,store}.py and gigs/core/swipe.py. A targeted second pass read v2 against the original findings at the same baseline.

**Disposition** All three findings accepted. Make watcher modes observation-only including voice and chat, restrict dropdown menus and guard implicit submits, and isolate incomplete links from synthetic placeholders and real IDs. Also process partial boards independently from closure decisions and persist current assessment separately from append-only history. V2 adds the corresponding regression checks.

**Result** Reviewer confirmed v2 resolves all findings and additional checks, with no remaining plan blockers. This review covers design only. Changes and test results require separate verification.
