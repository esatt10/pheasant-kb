from __future__ import annotations

import argparse
import io
import json
import random
import re
import tarfile
import urllib.request
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO / "benchmarks" / "scifact-retrieval.json"


def _slug(text: str, limit: int = 60) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (cleaned[:limit].rstrip("-")) or "untitled"


def download(url: str, into: Path) -> Path:
    into.mkdir(parents=True, exist_ok=True)
    data_dir = into / "data"
    if data_dir.exists():
        print(f"  reusing {data_dir}")
        return data_dir
    print(f"  downloading {url}")
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310 - pinned URL
        payload = response.read()
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        members = [m for m in archive.getmembers() if m.name.startswith("data/")]
        archive.extractall(into, members=members)  # noqa: S202 - members filtered
    return data_dir


def select(data_dir: Path, manifest: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    sample = manifest["sample"]
    corpus = {
        int(row["doc_id"]): row
        for row in (json.loads(line) for line in (data_dir / "corpus.jsonl").open())
    }
    claims = [json.loads(line) for line in (data_dir / "claims_dev.jsonl").open()]
    evidenced = [claim for claim in claims if claim.get("evidence")]
    evidenced.sort(key=lambda claim: int(claim["id"]))
    chosen = evidenced[: int(sample["claims"])]

    cited: set[int] = set()
    for claim in chosen:
        cited.update(int(doc_id) for doc_id in claim["evidence"])

    rest = sorted(set(corpus) - cited)
    rng = random.Random(int(sample["seed"]))
    decoys = rng.sample(rest, min(int(sample["decoy_documents"]), len(rest)))

    documents = [corpus[doc_id] for doc_id in sorted(cited | set(decoys)) if doc_id in corpus]
    return documents, chosen


def _abstract(document: dict[str, Any]) -> str:
    return " ".join(document.get("abstract") or [])


def write_markdown(document: dict[str, Any], path: Path) -> None:
    body = "\n\n".join(document.get("abstract") or [])
    path.write_text(
        f"# {document['title']}\n\n{body}\n\n---\n\nSciFact document {document['doc_id']}.\n",
        encoding="utf-8",
    )


def write_pdf(document: dict[str, Any], path: Path) -> bool:
    try:
        from pheasant.ingestion.pdf_write import wrapped_text_pdf
    except ImportError:  # pragma: no cover - pypdfium2 is a core dependency
        return False

    text = f"{document['title']}\n\n{_abstract(document)}"
    path.write_bytes(wrapped_text_pdf(text, font_size=9))
    return True


def materialize(documents: list[dict], out: Path, pdf_share: float) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    paths: dict[int, str] = {}
    pdfs = 0
    for index, document in enumerate(documents):
        doc_id = int(document["doc_id"])
        stem = f"{_slug(document['title'])}-{doc_id}"
        wants_pdf = pdf_share > 0 and (index % max(1, round(1 / pdf_share)) == 0)
        if wants_pdf and write_pdf(document, out / f"{stem}.pdf"):
            paths[doc_id] = f"{stem}.pdf"
            pdfs += 1
        else:
            write_markdown(document, out / f"{stem}.md")
            paths[doc_id] = f"{stem}.md"
    return {"documents": len(documents), "pdfs": pdfs, "paths": paths}


def judgements(claims: list[dict], paths: dict[int, str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for claim in claims:
        for doc_id, rationales in claim["evidence"].items():
            path = paths.get(int(doc_id))
            if not path:
                continue
            labels = sorted({str(r.get("label") or "") for r in rationales})
            out.append(
                {
                    "query": claim["claim"],
                    "path": path,
                    "doc_id": int(doc_id),
                    "labels": labels,
                    "event_type": "explicit_accept",
                }
            )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Materialize a public retrieval benchmark as a pheasant source directory.\n"
            "\n"
            "The demo corpus this replaces was written by the seeding script, which meant\n"
            "its known-positives were written by the seeding script too — so every number\n"
            "the evaluation and tuning planes produced over it was, at bottom, a\n"
            "measurement of the fixture's own opinion. That is fine for asserting the\n"
            "machinery runs and worthless for showing what the machinery *says*.\n"
            "\n"
            "SciFact fixes that at the root. Each claim comes with the document whose\n"
            "sentences a domain expert annotated as supporting or contradicting it, which\n"
            "is the same judgement pheasant calls typed proof: somebody looked, and said so.\n"
            "It is also the canonical small retrieval benchmark — one of the BEIR tasks,\n"
            "and the dataset most open-source retrieval stacks report on — so the numbers\n"
            "are comparable to something outside this repository.\n"
            "\n"
            "Three properties this script owes its callers.\n"
            "\n"
            "**Deterministic.** The subset is chosen by a stated rule with a fixed seed, not\n"
            "picked. A demo corpus assembled by hand until the charts looked good would be\n"
            "a worse lie than the synthetic one, because it would look real.\n"
            "\n"
            "**Network only here.** The offline suite never runs this. It is invoked by the\n"
            "screenshot script and by CI, both of which already have network, and its output\n"
            "is an ordinary directory of documents that pheasant indexes through the normal\n"
            "pipeline with no special casing.\n"
            "\n"
            "**Mixed formats, on purpose.** A quarter of the abstracts are written as real\n"
            "PDFs. The retrieval numbers then come from a corpus that genuinely exercised\n"
            "the PDF extraction path, rather than from Markdown standing in for documents.\n"
        )
    )
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--cache", default=str(REPO / ".benchmark-cache"))
    parser.add_argument("--out", required=True, help="Where to write the corpus directory.")
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    print(f"{manifest['title']}  ({manifest['license']['claims']})")
    data_dir = download(manifest["source"]["url"], Path(args.cache))
    documents, claims = select(data_dir, manifest)
    written = materialize(documents, Path(args.out), float(manifest.get("pdf_share", 0.0)))
    judged = judgements(claims, written["paths"])

    index = {
        "name": manifest["name"],
        "documents": written["documents"],
        "pdfs": written["pdfs"],
        "claims": len(claims),
        "judgements": len(judged),
        "queries": [{"query": claim["claim"], "id": int(claim["id"])} for claim in claims],
        "evidence": judged,
        "source": manifest["source"],
        "license": manifest["license"],
    }
    manifest_path = Path(args.out).parent / "benchmark.json"
    manifest_path.write_text(json.dumps(index, indent=2), encoding="utf-8")
    print(
        f"  {written['documents']} documents ({written['pdfs']} as PDF), "
        f"{len(claims)} claims, {len(judged)} expert judgements"
    )
    print(f"  corpus:    {args.out}")
    print(f"  judgements: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
