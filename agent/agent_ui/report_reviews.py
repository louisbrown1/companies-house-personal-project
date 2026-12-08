"""Collect and enrich review evidence for the company report."""

from .review_ratings import enrich_review_ratings
from .review_sentiment import (
    analyse_review_snippets,
    company_review_search_tool,
    merge_discovered_profiles,
)


async def research_company_reviews(company_name, company_number, web):
    reviews = await company_review_search_tool.run_async(
        args={"company_name": company_name, "company_number": company_number},
        tool_context=None,
    )
    merge_discovered_profiles(reviews, web, company_name)
    await enrich_review_ratings(reviews, company_name)
    await analyse_review_snippets(reviews)
    return reviews
