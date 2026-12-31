# Public benchmarks

How good is search, as a number, on tests nobody here wrote? `pheasant eval
bench` builds a throwaway knowledge base from a public set, asks its questions
through the real search path, and scores what comes back.

```bash
pip install -e ".[mcp,vector,benchmark]"
export PHEASANT_TEST_POSTGRES_DSN=postgresql://…     # a login that may create databases
pheasant eval bench pr --out result.json
```

It calls no paid model. Vectors come from all-MiniLM-L6-v2, a small open model
that runs on the CPU. Downloads and computed vectors are kept in
`.benchmark-cache/`, so a second run is much faster. Your own knowledge bases
are never touched: each region gets a new database and a temporary folder, and
both are removed at the end.

[Knowledge effectiveness](knowledge-effectiveness.md) answers a different
question: whether one knowledge base serves the people who use it. This page is
about the build.

## The free set

| Part | Public set | Size | Score |
|---|---|---|---|
| Search over prose | [SciFact](https://github.com/allenai/scifact) | 5,183 abstracts, 240 claims scored | nDCG@10 |
| Code search | [CoSQA](https://github.com/Jun-jie-Huang/CoCLR) | 6,267 Python functions, 500 questions | nDCG@10 |
| Private data | [Presidio research](https://github.com/microsoft/presidio-research) | 1,500 made-up sentences | values left readable |
| Access | 1,000 SciFact abstracts, shared at random | three people, 30 claims and 30 codes each, aimed at documents they may not open | forbidden results |
| Changes | the same 1,000 | 100 deleted, 100 replaced, one sync | old results |

Search is asked four ways: words, vectors and graph alone, then mixed, which is
what people get.

nDCG@10 runs from 0 to 1: 1 means every right document is at the top of the
first ten. The summary shows it times 100.

## Pages, pictures and moments

`pheasant eval bench places` asks a running knowledge base your own questions
and says how often the right file, and the right page or second, came back:

```bash
pheasant eval bench places --questions benchmarks/places/juniper-harbor.json \
  --url http://127.0.0.1:8765/k/<knowledge base>
```

Each question names its `document`, an `ability` (`page`, `picture`, `said` or
`shown`) and, where it matters, a `page` or `at_seconds`. The files must have
been read first ([how](how-to/pages-pictures-video.md)); that costs money, so
nothing here starts it. The run itself only searches. It reports and never
stops a release.

## Requests to the agent

`pheasant eval bench requests` asks the model of your configuration to plan 120
requests (`benchmarks/agent-requests.jsonl`, 40 with several steps), once with
every action and once with the open tab's actions first. It says how many plans
were right, how long they took and when the first step was known. Nothing is
changed, and it calls your model about 260 times:

```bash
pheasant eval bench requests --config pheasant.yaml --out result.json
```

## How long it takes

`pheasant eval bench latency` asks a running knowledge base the questions of
`benchmarks/assistant-latency-pheasant-kb.jsonl` and says how long each stage
took (p50, p90, p95). It only searches, which costs a question's embedding.
With `--answers` it asks for answers instead: that calls your models once or
more per question, and it says how many facts the answers kept:

```bash
pheasant eval bench latency --kb <knowledge base> --url http://127.0.0.1:8765 --out result.json
```

Any single question says the same with `pheasant ask --timings` or
`pheasant search --timings`, and Admin → Speed holds 7 days of every surface.

## Reading a result

- **The range.** `± 4` is the 95% range from the choice of questions.
- **Building twice moves a score a little.** Two full runs of one commit gave
  different scores for 1 of 240 prose questions and 11 of 500 code questions,
  and moved the mixed scores by 0.3 and 0.2 points. Read a change
  of that size as nothing.
- **Mixed against its best part.** Compared question by question. Below zero
  means that turning the other parts off would serve this set better.
- **Since saved.** Against `benchmarks/public/baseline.json`, question by
  question. A set is compared only when its files and the vector model are the
  same.
- **Short answers.** How often a person who may open few documents got fewer
  than ten, though ten were open to them.
- **Warnings in pheasant's log.** Counted by message. A search that quietly
  fell back shows up here before it shows up in a score.

The parts can be compared with each other. The scores are not those of a region
with a larger vector model.

## What would stop a release

Nothing stops yet. The run lists what would, and `--enforce` makes it exit 1.

| Check | Limit |
|---|---|
| Forbidden results, for any person and any part of search | 0 |
| Deleted documents or replaced text returned | 0 |
| Private values readable, of the kinds masked by default | 0 |
| Mixed search under its best part, on either set | 2 points |
| Mixed search since the saved scores | a drop of 1 point or more, with the whole range below zero |

Kinds the content guard only records by default (email addresses and phone
numbers) are scored with masking on, and don't stop anything.

## Rules that keep it honest

- **Tuning questions are not scoring questions.** The tuning fixture uses 60
  SciFact claims, so those 60 are left out of the score. The result also has a
  score over all 300, only for setting beside published ones. CoSQA's 500 dev
  questions are for tuning and its 500 test questions are scored.
- **Pinned.** Each file has a SHA-256. If its owner changes it, the run stops
  and says so.
- **Terms.** A set file names its license and whether commercial use is
  allowed. One that doesn't allow it is refused.
- **Nothing copied.** Sets are fetched from their owners. The repository and
  the uploaded results hold question ids and scores, never question text.
  `--with-questions` adds the text of the worst 20 to a local result.
- **The saved scores move on purpose.** Run with `--save-baseline` on a clean
  commit, and say in the pull request why they moved.

Keep the cache folder out of any indexed source. pheasant-kb already refuses
files named like benchmark answers through
[`readiness.corpus_denylist`](security.md).

## Add a set

Add a file to `benchmarks/public/` with its owner, license, pinned files and
reader, a reader to `evaluation/public/sets.py` if the format is new, and its
name to `SEARCH_SETS` in `evaluation/public/run.py`.

## On pull requests

`.github/workflows/benchmarks.yml` runs the free set when search, reading,
storage or access code changes, writes the summary to the job page and uploads
the result. It only reports.
