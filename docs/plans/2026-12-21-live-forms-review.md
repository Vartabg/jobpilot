# Independent review of the live form repairs

The independent reviewer `forms_egm` worked from a fresh context on the revision 1 plan, the form matcher in `extension/content.js` at 7f53b19, and the corresponding 0.15.1 matching, form discovery and disclosure paths. The second pass looked at the amended plan only. The reviewer confirmed revision 2 resolves the three findings and keeps network isolation in place through tab closure. The review covered the plan. Verification of the implementation uses the regression tests.

* **Résumé targeting.** Accepted. Filtering at attachment time alone leaves a parser in a separate form able to block discovery. Filter it before inventory and scope selection. Keep the unique target, current form and enabled checks.
* **Website questions.** Accepted. An identifier can disagree with a visible label. Restrict the optional suffix to an explicit personal website question, and protect other people’s fields and existing answers.
* **Dropdown evidence.** Accepted. A shared dial code or a search string cannot establish a selection. Check the owned option again after mouse events, verify the country marker and code, and require the displayed answer to survive menu closure. Preserve the existing opt-in requirement for disclosures.

## Reproducing the checks

Run `node --test extension/tests/live-forms.test.mjs` after installing the locked development dependencies. All fixture requests are intercepted. The older build leaves gender manual.

The [compatibility patch](../patches/jobpilot-0.15.2.patch) targets a clean copy of the 0.15.1 extension directory. Check with `git apply --check` before applying it to that copy. It touches only the form matcher and manifest version. Run the same fixture file under that copy’s tests directory with `JOBPILOT_TEST_DISCLOSURES=1` to exercise the existing saved decline preference. Keep all private storage, original documents and seed files outside the source tree.

An isolated attachment test can verify which control receives the file. It cannot establish that the server accepted the upload.

## Follow-up from the network-isolated retest

The live form exposed two differences from the first fixtures. The Greenhouse select control ignored a synthetic ArrowDown. Its city lookup could disable itself during an unavailable request, stopping subsequent checks. The revised test requires the control’s mouse event, a verified displayed answer, and continued processing when only the lookup is disabled. Ashby rendered a filename before displaying a separate upload failure. The matcher waits through the observation window and treats a visible failure for the selected file as an error. Hidden notices and errors for another file are ignored.

For a 0.15.2 installation, the [0.15.3 patch](../patches/jobpilot-0.15.3.patch) contains these follow-up changes. Starting at 0.15.1, check and apply the patches in version order. Use the latest tests after applying both.
