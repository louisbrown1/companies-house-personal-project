"""Grounded reports: code owns facts/citations; models select source-backed highlights."""

import asyncio
import os

from . import (
    report_accounts,
    report_evidence,
    report_finalisation,
    report_financial_evidence,
    report_highlights,
    report_peer_evidence,
    report_peer_research,
    report_rendering,
    report_research,
    report_reviews,
    research_requests,
    review_sentiment,
)


@research_requests.research_budget
async def generate_local_report(pack, user_text, registry_tool, *, deadline=None):
    if deadline is None:
        deadline = asyncio.get_running_loop().time() + int(os.getenv("REPORT_TIMEOUT_SEC", "600"))
    profile = pack["profile"]
    competition, args = await report_research.lookup_competition(profile, registry_tool)
    bundle, groups = report_evidence.build_evidence(pack, competition, args)
    web = await report_research.search_company_web(profile["company_name"], pack["company_number"])
    report_evidence.add_web_evidence(bundle, groups, web)
    selected = await report_highlights.select_highlights(bundle, user_text)
    reviews = await report_reviews.research_company_reviews(
        profile["company_name"], pack["company_number"], web
    )
    review_sentiment.add_review_evidence(bundle, groups, reviews)
    accounts, company_type = await report_accounts.collect_report_accounts(
        pack, web, registry_tool, deadline=deadline
    )
    accounts, peers, guidance = await report_peer_research.collect_report_peers(
        pack, accounts, registry_tool, company_type, groups, deadline=deadline
    )
    await report_financial_evidence.build_report_financial_evidence(
        bundle, groups, accounts, company_type, user_text
    )
    await report_peer_evidence.build_report_peer_evidence(
        bundle, groups, peers, guidance, deadline=deadline
    )
    report_finalisation.append_research_usage(bundle)
    report = report_rendering.render_report(bundle, groups, selected)
    report_finalisation.capture_review_facts(bundle, accounts, pack["company_number"])
    return report
