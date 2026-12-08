# Publisher reference facts

These labels are a small dated comparison set drawn from regulator and issuer
records independently of the GTM predictions. They complement the controlled
HTML and jobs replay tests. The set is too small to fit technology sense or
relation confidence thresholds.

- The Indiana IRS master file confirms MISO's tax status, filing address,
  and 2024 Form 990 revenue. GLEIF independently supplies its legal name.
  [Indiana IRS extract](https://www.irs.gov/pub/irs-soi/eo_in.csv).
- Republic's employee figure applies to the public holding company as of
  December 31, 2025. Its 10-K reports approximately 8,400 employees, so the
  reference uses the 5,001–10,000 employee band.
- Microsoft's revenue applies to the year ended June 30, 2026. The issuer
  presents amounts in millions of dollars, while the SEC XBRL endpoint uses
  dollars.

Export the analyst report and run `pheasant gtm evaluate REPORT LABELS`.
Acquisition recall counts facts for which the run admitted at least one
labeled source. Extraction recall is measured over that admitted subset.

## Independent calibration

Have a reviewer who did not write the extraction rules label frozen passages
before seeing model predictions. Record the company, source URL, snapshot
date, exact span, catalog ID or no match, and the relation supported by the
span. Include ambiguous aliases, competitor mentions, logo walls, hiring
requirements and current-use statements. Keep companies disjoint between
threshold fitting and holdout evaluation. Record reviewer disagreements and
the supporting evidence before adjudication. The [GAO assessment guide](https://www.gao.gov/assets/710/706680.pdf)
provides a process for independent review and traceable evidence.

The human-labeled [ESCO job-market linking benchmark](https://aclanthology.org/2024.findings-eacl.28/)
can inform evaluation of span-to-catalog matching and abstention. GTM
relation thresholds need examples labeled with GTM's company-to-technology
relations and the production model's probability outputs. Freeze the
thresholds before scoring the holdout and report precision, recall,
abstentions and cost per correct decision.
