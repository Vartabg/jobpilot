# JobPilot — Application Flow (automation drafts, human submits)

The durable recipe for applying to a role.
Refined 2026-06-08 after an ATS spam-flag incident.

## Principle

Automation drafts; the human submits.
The agent sources, scores, and drafts tailored answers plus a resume from verified evidence.
The human pastes those into their own browser and clicks Submit.
No automated browser ever fills or submits the live application form.

## Existing installations

- Run `jobpilot apply JOB_ID` for the role link and manual instructions. Add `--show-contact` only in a private terminal to print contact details for copying. Record an application only after the employer confirms it.
- `jobpilot start` observes applications in every mode. It cannot attach files, answer questions or advance the page. Leaving a tab leaves the outcome unconfirmed.
- Start `jobpilot serve` and open its private link. Replace older Fill Button bookmarks from the install page. Old bookmarks retain their original code and embedded profile. The current version fills empty contact fields only.
- GigPilot saves an Apply swipe to the pipeline. Change the status to `sent` only after actually sending the message. Job applications still require employer confirmation.
- Earlier records with a missing job identifier need manual review. Keep the original evidence and confirm the requisition before updating a historical row.

## Why (the spam-flag learning)

On 2026-06-08 a Comfy (Ashby) application was filled and the submit driven by a Playwright-controlled
"Chrome for Testing" browser.
Ashby flagged the submission as spam and required resubmission.
The same application, pasted and submitted by hand in a normal Chrome, went through cleanly.

ATS anti-spam systems detect automated browsers. The signals that tripped it:

| Signal | What it is |
|--------|-----------|
| `navigator.webdriver = true` | Playwright/CDP-controlled browsers announce themselves as automated |
| Fresh cookieless profile | A brand-new "Chrome for Testing" profile with no history is a bot fingerprint |
| Repeated loads | The live form was loaded ~5× in minutes (inspect + fill runs) from one IP |
| Instant bulk fills | ~2,600 chars filled instantly, with no human typing or mouse movement |

## The flow

1. **Source / score** the role with JobPilot (`scan`, `score`).
2. **Draft answers** into `data/answers/<company>/<role>.md` — verified evidence only, no inflation.
   Apply the supreme alignment filter and the Navy hard rule before drafting.
3. **Tailor the resume** and regenerate the PDF (`scripts/render_resume_html.py` for HTML, then the
   Playwright PDF step in `core/resume_tailor.py`). Every claim must be defensible against the live codebase.
4. **Generate the paste sheet**: `scripts/make_paste_sheet.py <answers.md>` writes `PASTE_SHEET.txt`
   beside it (fields labeled, answers backtick-stripped, links extracted). No browser involved.
5. **Human submits**: open the form in your *own* normal browser, paste the fields, upload the PDF,
   review, and click Submit yourself.

## Hard rule

Do not fill or submit a live application form with an automated browser (Playwright, CDP, a fresh
"Chrome for Testing" profile, etc.).
It trips ATS spam filters and risks misrepresenting the applicant.
The human submits from a real browser session — this is the human-in-the-loop gate for the submit step.

Reading a form once, read-only, to enumerate its questions is lower-risk — but prefer pasting the
questions to the agent over repeated automated loads of a form you intend to submit to.

## Qualification gate

Before drafting an application, separate the posting's required qualifications from its preferred or nice-to-have items. For each core requirement, record `meets`, `credible equivalent`, `gap`, or `unknown`. A material product-domain gap blocks the normal apply queue; it is a stretch only when the user explicitly asks for stretch roles. Do not treat a broad “equivalent experience” clause or keyword overlap as proof of product-specific experience. The user's current correction overrides the scorer, stored memory, or generic job language. Every role brief must state the biggest gap and separate interview and offer probabilities.

## Artifacts

| File | Purpose |
|------|---------|
| `scripts/make_paste_sheet.py` | answers markdown → human `PASTE_SHEET.txt` (no browser) |
| `data/answers/<company>/<role>.md` | the drafted, approved answers (single source of truth) |
| `core/form_filler.py` | compatibility entry points that refuse automated browser filling and submission |

## Answers file format

The markdown the paste-sheet generator expects:

- `# <Company> - <Role>` title line
- `Source: <application URL>`
- `## Form Values` — `Key: Value` lines (Name, Email, Resume path, yes/no pickers, "how did you hear", etc.)
- One `## <question>` section per free-text question, with the drafted answer as the body
