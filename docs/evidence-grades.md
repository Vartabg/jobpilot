# Evidence grades in the opportunity ledger

The opt-in local grader compares a posting with skill groups you can back up with a project or a specific work example. It estimates how closely the work fits. It cannot predict an interview or verify a qualification.

Add the following keys to the matching tables in your private jobpilot.toml. Replace the sample terms, work sites and tracker path with your own. Each line in an array describes one concept. Use | between literal alternatives.

```toml
[targets]
demonstrated = ["Python|FastAPI", "SQL", "API|APIs"]
transferable = ["customer|customers", "troubleshoot|debug"]
goals = ["API|APIs", "scripting|Python", "automation"]
review_terms = ["clinical license", "trust and safety"]

[rules.location]
require_city_state = true
home = ["Chicago, IL", "Boston, MA"]
remote = "none"
relocate = false

[fit]
evidence_ranking = true
application_events = "~/private/application-events.csv"
```

Strict location mode needs a listed work site with a matching city and state. State names and postal abbreviations are accepted in postings. Enter postal abbreviations in settings. A remote-only listing, a region or a city without a state fails the check.

Run `jobpilot ledger fit` to grade saved postings. Use `jobpilot ledger ranked` for the shortlist, `jobpilot ledger ranked --field-service` to see field service separately, and `jobpilot ledger fits` to inspect grades held for review. Use the same settings file and engine for all commands. A changed posting or profile needs a fresh fit check. These commands do not check whether a saved job is still open online.

Before showing grades, the CLI checks applications.db beside the opportunity ledger and the configured CSV (company, posting_url_or_requisition_id, status). Any exact prior record, including a draft, is reserved for follow-up. A different requisition at that company stays eligible. Missing history stops the shortlist. The CLI leaves both sources unchanged.

| Criterion | Points |
| --- | --- |
| Demonstrated work | 10 each for up to three relevant concepts |
| Transferable experience | 10 each for up to two different work concepts |
| Duties | 10 each for two distinct supported tasks |
| Career direction | 5 each for up to three goals in those tasks |
| Level | 10 for entry-level or equivalent access or up to two years, 5 for intermediate or unspecified, 0 above four years |
| Pay and growth | 2 for disclosed qualifying annual pay, 3 for development opportunities |

A+ starts at 95, A at 85, B at 75, C at 65. Lower scores receive D. Scores and grades are separate from hard rules. The grader holds detected required credentials, configured specialties, known gaps and roles without clear evidence of the daily work. Optional terms do not block the role. Check the full posting for ambiguous, unrecognized or combined requirements before acting. Local evidence groups stay out of model prompts. Older profiles keep the original ranking method.