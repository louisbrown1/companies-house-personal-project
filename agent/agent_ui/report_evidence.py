"""Build registry and web evidence for the company report."""

import json
from urllib.parse import urlencode

from .evidence_builder import append_evidence
from .registry_context import LOCAL_SCOPE
from .validation import EvidenceBundle


def add_web_evidence(bundle, groups, web):
    groups["web"] = []
    groups["web_status"] = web["status"]
    for result in web["results"]:
        append_evidence(
            bundle.evidence,
            claim="unverified_web_search_result",
            source={"url": result["url"], "kind": "search_result"},
            verbatim_excerpt=result["excerpt"],
            structured_fact={"unverified_web_search_result": result},
            confidence=0.0,
            group=groups["web"],
        )
    bundle.uncertainty.append(
        f"Tavily web search status: {web['status']}. {len(web['results'])} candidate sources retained. "
        "Search snippets are not full-page verification; company identity matches, review authenticity, "
        "publication dates and claims have not been independently verified. No sentiment or quality rating is inferred."
    )
    for search in web["searches"]:
        bundle.uncertainty.append(
            "Web query "
            + json.dumps(search["query"])
            + ": "
            + search["status"]
            + (f"; credits: {search['credits']}" if "credits" in search else "")
        )


def build_evidence(pack, competition, search_args):
    number = pack["company_number"]
    base = f"https://api.company-information.service.gov.uk/company/{number}"
    evidence, groups = [], {"profile": [], "quality": [], "competition": []}
    gaps = [
        LOCAL_SCOPE,
        "Registry entries are reported facts, not independent verification of trading activity or creditworthiness.",
        "Registered-office location may differ from trading locations. SIC matches are not a verified competitor list.",
    ]

    def add(group, label, value, url):
        append_evidence(
            evidence,
            group=groups[group],
            claim=label,
            source=dict(url=url, kind="companies_house_api"),
            verbatim_excerpt="",
            structured_fact={label: value},
            confidence=1.0,
        )

    profile = pack["profile"]
    for field in (
        "company_name",
        "company_number",
        "company_status",
        "type",
        "date_of_creation",
        "sic_codes",
    ):
        if field in profile:
            add("profile", field, profile[field], base)
    for field in (
        "registered_office_address",
        "accounts",
        "confirmation_statement",
        "has_charges",
        "has_insolvency_history",
        "undeliverable_registered_office_address",
    ):
        if field in profile and profile[field] != {}:
            add(
                "quality" if field != "registered_office_address" else "profile",
                field,
                profile[field],
                base,
            )
    for field, endpoint in (
        ("officers", "officers"),
        ("psc", "persons-with-significant-control"),
        ("charges", "charges"),
        ("filing_history_recent", "filing-history"),
    ):
        if pack.get(field):
            add("quality", field + "_counts", pack[field], base + "/" + endpoint)
    count = None
    if isinstance(competition, dict):
        for field in ("hits", "total_results"):
            value = competition.get(field)
            if type(value) is int and value >= 0:
                count = value
                break
    if count is not None:
        params = {
            **search_args,
            "sic_codes": ",".join(search_args["sic_codes"]),
            "company_status": "active",
        }
        url = (
            "https://api.company-information.service.gov.uk/advanced-search/companies?"
            + urlencode(params)
        )
        add(
            "competition",
            "active_registry_matches",
            {
                "count": count,
                "sic_codes": search_args["sic_codes"],
                "registered_office_location_filter": search_args["location"],
            },
            url,
        )
    else:
        gaps.append(
            "Competition registry count unavailable: search was not possible, failed, or returned no valid total."
        )
    bundle = EvidenceBundle.model_validate({"evidence": evidence, "uncertainty": gaps})
    return bundle, groups
