"""Collect accounts and regulatory disclosures for the company report."""

from .accounts import collect_accounts
from .okf_context import company_context_type


async def collect_report_accounts(pack, web, registry_tool, *, deadline):
    """Return the account evidence and company type used by later report stages."""
    profile = pack["profile"]
    company_type = company_context_type(profile.get("sic_codes", []))
    accounts = await collect_accounts(
        pack["company_number"],
        profile["company_name"],
        registry_tool,
        company_type,
        period_limit=3,
        deadline=deadline,
    )
    company_type = accounts.get("company_type", company_type)
    if company_type == "bank" and accounts.get("filings"):
        from .pillar3 import collect_pillar3

        period = accounts["filings"][0]["period"]
        regulatory_sources = [r["url"] for r in web.get("results", [])] + [
            s["url"] for f in accounts["filings"] for s in f.get("issuer_website_candidates", [])
        ]
        accounts["pillar3_attempt"] = {"sources": regulatory_sources}
        supplements, gap = await collect_pillar3(
            profile["company_name"],
            pack["company_number"],
            period,
            known_sources=[r["url"] for r in web.get("results", [])]
            + [
                s["url"]
                for f in accounts["filings"]
                for s in f.get("issuer_website_candidates", [])
            ],
        )
        accounts["supplemental_filings"] = supplements
        if gap:
            accounts["gaps"].append(gap)
        else:
            from .evidence_models import resolve_metric_gaps

            recovered = [
                m
                for f in supplements
                if not f.get("parent_group_disclosure")
                for m in f["banking_notes"]["metrics"]
            ]
            for filing in accounts["filings"]:
                if filing["period"] == period and filing.get("banking_notes"):
                    resolve_metric_gaps(filing["banking_notes"], recovered)
    from .insurance_solvency import supplement_accounts

    await supplement_accounts(
        accounts,
        profile["company_name"],
        pack["company_number"],
        [r["url"] for r in web.get("results", [])],
        deadline=deadline,
    )
    return accounts, company_type
