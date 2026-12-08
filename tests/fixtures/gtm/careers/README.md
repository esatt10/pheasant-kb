# Careers discovery snapshots

Captured on December 6, 2026 UTC. These fixtures record public discovery inputs
for offline regression testing.

| Publisher | Origin | Captured files | Observed inventory |
| --- | --- | --- | --- |
| MISO Energy | `https://careers.misoenergy.org` | `/robots.txt`, `/sitemaps/index.xml`, `/sitemaps/jobs_1.xml` | 96 job URLs |
| Republic Airways | `https://careers.rjet.com` | `/robots.txt`, `/sitemap.xml`, `/jobs/sitemap.xml` | 48 job URLs |
| Microsoft | `https://apply.careers.microsoft.com` | `/robots.txt` | `/careers` allowed, no sitemap declared |

The sitemap labels measure URL discovery only. Some listed jobs may have expired
or require a different publisher-supported presentation. For example, Republic
returned HTTP 403 for the two sampled details. The job content and 429 responses
used by the workflow regression tests are controlled replay inputs.

For the synthetic utility replay with an 80-attempt page budget, baseline
commit `08cfe8b` made 77 archive-page requests and read zero job details.
The current planner inventories all 96 synthetic job URLs, verifies 74 details,
and spends three attempts on archive pages within the same budget. At a
100-attempt budget the regression verifies at least 80 job details with UKG
apply links while retaining the 12-attempt ceiling for the unproductive archive.
