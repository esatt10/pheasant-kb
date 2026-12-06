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
