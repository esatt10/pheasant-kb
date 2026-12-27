# Retrieval by company size and by access

Measured 2026-12-27 at commit `53aa574a`. The numbers are in
[`benchmarks/scale/retrieval.json`](../benchmarks/scale/retrieval.json).

**What it found.** Search checked each person's access after fetching one page
of candidates. Someone who may open a tenth of a company's documents was given
a quarter to a third of their true top ten, and someone who may open a
hundredth almost none. Nobody was shown a document they may not open. Search
now fetches further until it has ten the person may open, and checks access
before it loads any text.

**The decision it supports.** Keep the current engine. No measured constraint
calls for another one.

## The corpus

20,000 synthetic documents in three companies (2.5%, 17.5% and 80%), one
passage each, 384 dimensions, 200 topics, seed 7. Each document
is open to four test people at different rates, 3% are private to someone else,
and 2% were deleted with their vectors left behind on purpose.

"True top ten" is every authorized vector compared directly. 20 questions per
row, one at a time, after one warm-up search.

## Results

| Company | Person may open | Documents | Recall@10 before | Exact | Resident | HNSW | Hybrid p95: exact / resident / HNSW |
|---|---|---|---|---|---|---|---|
| small | all | 479 | 1.00 | 1.000 | 1.000 | 0.975 | 115 / 81 / 61 ms |
| small | half | 248 | 1.00 | 1.000 | 1.000 | 0.980 | 103 / 49 / 63 ms |
| small | 10% | 52 | 0.32 | 1.000 | 1.000 | 0.990 | 146 / 127 / 80 ms |
| small | 1% | 5 | 0.03 | 1.000 | 1.000 | 1.000 | 1,504 / 487 / 320 ms |
| medium | all | 3,330 | 1.00 | 1.000 | 1.000 | 0.990 | 77 / 30 / 40 ms |
| medium | half | 1,625 | 0.99 | 1.000 | 1.000 | 0.990 | 78 / 40 / 78 ms |
| medium | 10% | 332 | 0.25 | 1.000 | 1.000 | 0.985 | 196 / 102 / 244 ms |
| medium | 1% | 38 | 0.03 | 1.000 | 1.000 | 0.990 | 934 / 755 / 808 ms |
| large | all | 15,240 | 1.00 | 1.000 | 1.000 | 0.985 | 70 / 26 / 42 ms |
| large | half | 7,494 | 1.00 | 1.000 | 1.000 | 0.995 | 122 / 36 / 42 ms |
| large | 10% | 1,525 | 0.29 | 1.000 | 1.000 | 0.995 | 514 / 177 / 246 ms |
| large | 1% | 159 | 0.04 | 1.000 | 1.000 | 0.980 | 1,203 / 928 / 1,093 ms |

- Results a person may not open: **0** in every row, before and after.
- Answers with fewer results than existed (up to ten): 100% before for the 10% and 1%
  rows, 0% after in every row.
- nDCG@10 against the topic labels was 1.000 after the change in every row that has labels.
  Before, it fell to 0.51 and 0.48 for the large company's 10% and 1% rows.
  The labels are synthetic, so this shows ordering, not answer quality.

| | Write | Index build | On disk | First search | Small company alone, p95 | Beside a busy large one, p95 |
|---|---|---|---|---|---|---|
| exact | 4.22 s | 0.05 s | 31.7 MB | 133 ms | 28 ms | 386 ms |
| resident | 5.86 s | 0.11 s | 31.7 MB | 688 ms | 20 ms | 234 ms |
| hnsw | 6.93 s | 8.04 s | 44.3 MB | 440 ms | 38 ms | 160 ms |

## Proposed limits

These need the service owner's agreement before they mean anything.

| Limit | Proposed | Result |
|---|---|---|
| Results a person may not open | 0 | met |
| Recall@10 against the true top ten | 0.95 | met; lowest 0.975 (HNSW) |
| Short answers | 0% | met |
| Vector search p95 | 500 ms | met |
| Hybrid search p95 | 1,000 ms | **missed** for people who may open 1%: exact 1,504 ms (small) and 1,203 ms (large), HNSW 1,093 ms (large). Resident met it in every row. |

## What it costs, and where it stops

- A person who may open very little waits longer, because search reads further
  for them. A median hybrid search for the large company's 1% row went from 43
  to 454 ms (exact).
- Search reads at most 4,000 candidates. Someone who may open less than about
  one document in 400 can still be given fewer than ten.
- A neighbour's load is felt. A small company's p95 rose 4 to 14 times beside
  three constant searches from a large one. The database held its own data
  apart; processor time is shared.

## What this does not show

- One Windows PC (8 logical cores) that was running another stack, PostgreSQL
  17.11 in Docker. Not production hardware.
- 20 questions per row makes p95 the slowest or next slowest one.
- Synthetic text and vectors. 20,000 documents, not millions.
- No model calls, no graph arm, no sustained load. Processor and memory use were
  not recorded.

## Run it

```bash
python scripts/benchmark_scale.py --dsn postgresql://… --documents 20000 --out report.json
python scripts/benchmark_scale.py --dsn postgresql://… --one-page   # the earlier behaviour
```

It makes its own database and drops it afterwards.
