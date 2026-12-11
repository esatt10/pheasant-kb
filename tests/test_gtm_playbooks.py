"""Industry playbooks: one per NAICS sector, chosen without being asked, and
only ever widening what a profile looks for. And the general catalog a
registration lands in when it names no source."""

from __future__ import annotations

import pytest
from pheasant_gtm import naics, profiles, research_inputs, sources
from pheasant_gtm.catalog import Request
from pheasant_gtm.collection_service import DEFAULT_CATALOG, CollectionRequest
from pydantic import ValidationError

ROOT = "https://acme.example/"
NAME = "Acme Industries"


def _request(**kwargs) -> Request:
    return Request(company=NAME, website=ROOT, **kwargs)


@pytest.mark.parametrize(
    ("code", "industry", "public", "expected"),
    [
        ("221122", "", False, "utilities"),
        ("481111", "", False, "aviation"),  # more specific than transportation's 48
        ("484121", "", False, "transportation_logistics"),
        ("336411", "", True, "manufacturing"),
        ("541611", "", False, "professional_services"),
        ("541512", "", False, "technology_media"),  # 5415 beats 54
        ("622110", "", False, "healthcare"),
        ("", "Regional airline", False, "aviation"),
        ("", "Software publishers", False, "technology_media"),
        ("", "Commercial banking", False, "financial_services"),
        ("", "Diversified holdings", True, "public_company"),
        ("", "", False, None),
    ],
)
def test_a_playbook_is_chosen_from_the_naics_code_then_the_industry(
    code, industry, public, expected
):
    assert research_inputs.selected_pack(_request(), industry, code, public) == expected


def test_every_naics_sector_has_a_playbook_and_every_playbook_validates():
    from pheasant_gtm.naics import titles

    sectors = {code for code in titles() if len(code) == 2 or "-" in code}
    listing = research_inputs.listing()["playbooks"]
    prefixes = [row["code"] for entry in listing for row in entry["naics"]]
    for sector in sectors:
        # "31-33" is one sector of three two-digit codes.
        first, _, last = sector.partition("-")
        codes = [str(n) for n in range(int(first), int(last or first) + 1)]
        if sector == "55":  # holding companies are read by what they hold
            continue
        assert any(code.startswith(prefix) for code in codes for prefix in prefixes), sector
    for entry in listing:
        playbook, _ = research_inputs.effective(_request(), entry["id"])
        assert playbook is not None and playbook.name == entry["name"]


def test_a_named_playbook_must_be_one_that_ships():
    assert _request(industry_pack="retail").industry_pack == "retail"
    with pytest.raises(ValidationError, match="Unknown industry playbook"):
        _request(industry_pack="widgets")


def test_a_playbook_adds_to_the_default_terms_and_never_narrows_them():
    plants = f"{NAME} runs 14 plants across three countries."
    staff = f"{NAME} has 900 employees in North America."
    doc = sources.Document(
        ROOT + "about/", "About Acme", "official", "\n".join([plants, staff]), attributed=True
    )
    plain = profiles.descriptions([doc], ROOT, NAME, playbook=None).get("scale", [])
    playbook, _ = research_inputs.effective(_request(), "manufacturing")
    widened = profiles.descriptions([doc], ROOT, NAME, playbook=playbook)["scale"]
    assert [row["quote"] for row in plain] == [staff]
    # Both sentences qualify now; "employees" was not dropped for "plants".
    assert widened[0]["quote"] in {plants, staff}
    assert "employees" in profiles._DEFAULT_TERMS["scale"]
    assert "plants" in next(rule.terms for rule in playbook.slots if rule.slot == "scale")


def test_naming_no_source_files_the_company_in_the_general_catalog():
    request = CollectionRequest.model_validate(
        {"target": {"company": "MISO Energy", "website": "https://www.misoenergy.org"}}
    )
    assert (request.name, request.company_id) == (DEFAULT_CATALOG, "miso-energy")
    by_host = CollectionRequest.model_validate(
        {"target": {"website": "https://www.misoenergy.org"}}
    )
    assert (by_host.name, by_host.company_id) == (DEFAULT_CATALOG, "misoenergy-org")
    chosen = CollectionRequest.model_validate(
        {"company_id": "miso", "target": {"website": "https://www.misoenergy.org"}}
    )
    assert (chosen.name, chosen.company_id) == (DEFAULT_CATALOG, "miso")
    # A named source without a company id is a single-company source, as before.
    single = CollectionRequest.model_validate(
        {"name": "miso", "target": {"website": "https://www.misoenergy.org"}}
    )
    assert (single.name, single.company_id) == ("miso", None)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        # Grid operators control transmission: 221121, not a distribution utility.
        (
            "MISO is an independent system operator and regional transmission organization.",
            "221121",
        ),
        ("Statnett is the transmission system operator for Norway.", "221121"),
        (
            "Acme Electric is an electric cooperative delivering electric service to members.",
            "221122",
        ),
        ("The distribution system operator maintains local lines.", "221122"),
    ],
)
def test_grid_operators_and_distribution_utilities_get_their_own_codes(text, code):
    assert naics.infer([(text, ROOT)])["code"] == code
