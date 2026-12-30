from __future__ import annotations

from typing import Any

from pheasant.extensions import PageItem, PageKind, PageOffer, PageTab, ReadySet
from pheasant.registry.kb_names import local_name
from pheasant_gtm import corrections


def _company(context: Any, kb_id: str, named: str) -> PageItem | None:
    held = corrections.exact(context, kb_id, named)
    if len(held) != 1:
        return None
    [(source, company, name)] = held
    catalog = local_name(source)
    return PageItem(
        name,
        {"company": f"{catalog}/{company}", "source": catalog},
        f"in the catalog {catalog}",
        (source,),
        company,
    )


def _catalog(context: Any, kb_id: str, named: str) -> PageItem | None:
    for source in corrections._catalogs(context, kb_id):
        if named in (source, local_name(source)):
            return PageItem(local_name(source), {"source": local_name(source)}, "", (source,))
    return None


REFRESH = {"do": "gtm.refresh_company", "company": "{company}"}

TAB = PageTab(
    "gtm",
    "GTM",
    ("Companies", "Watches", "Saved work"),
    (
        PageKind(
            "company",
            "Company",
            "company",
            _company,
            (
                PageOffer("Research it again", steps=(REFRESH,)),
                PageOffer(
                    "Write a brief", steps=({"do": "gtm.write_brief", "company": "{company}"},)
                ),
                PageOffer("Who runs sales?", "Who runs sales at {name}?"),
                PageOffer("Correct a field", begin="Set the employees of {name} to "),
            ),
        ),
        PageKind(
            "catalog",
            "Catalog",
            "source",
            _catalog,
            (
                PageOffer("Add a company", begin="Add a company to the company catalog: "),
                PageOffer("Who is hiring?", "Which companies in {name} are hiring, and for what?"),
                PageOffer(
                    "Read it again", steps=({"do": "gtm.read_catalog", "source": "{catalog}"},)
                ),
            ),
        ),
    ),
    offers=(
        PageOffer("Add a company", begin="Add a company to the company catalog: "),
        PageOffer("What changed?", "What changed about the companies we research?"),
    ),
)

SETS = (
    ReadySet(
        "refresh-account",
        "Refresh an account",
        "Research the open company again, brief you on it, and watch its leadership.",
        "gtm",
        (
            REFRESH,
            {"do": "gtm.write_brief", "company": "{company}", "after": [1]},
            {
                "do": "watches.add",
                "question": "Has the leadership of {company} changed?",
                "after": [1],
                "if_fails": "go on",
            },
        ),
    ),
)
