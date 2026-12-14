# Evidence ranking review

Baseline 43fe913. Independent Codex reviewer Bernoulli, fresh context, completed revision 1 review and targeted revision 2 check. Reviewed the plan, job-search workflow and relevant domain fit, ranking, settings, screening, fit graph, service and CLI excerpts.

Accepted all findings. Defined partial credit and capped distinct signals, a shared mandatory review gate, live screening and basis validation, and private local exact-requisition checks. Added display of the qualifying city. Second review found the missing-path case ambiguous. The CLI will require both sources before showing evidence-mode recommendations, including when no path is configured. This resolves the remaining decision. No external evidence is included in test fixtures. Text matching cannot verify undocumented experience or replace a human eligibility check. No estimate of saved time.

Implementation placement: existing ranking modules are shared with a concurrent branch. Kept those untouched and used the shared Ranked type and a separate versioned assessment kind to prevent mixing legacy and evidence scores. The reviewed scoring and eligibility rules are unchanged.
