"""Retrieve registry competition and web research for the evidence report."""

from .web_search import company_web_search_tool


async def lookup_competition(profile, registry_tool):
    location = profile.get("registered_office_address", {}).get("locality")
    args = {
        "sic_codes": profile.get("sic_codes", []),
        "location": location,
        "company_status": ["active"],
        "size": 1,
        "start_index": 0,
    }
    competition = None
    if args["sic_codes"] and location:
        try:
            competition = await registry_tool("advanced_company_search", args)
        except Exception:
            # A failed optional search is an explicit evidence gap, never a zero count.
            competition = None
    return competition, args


async def search_company_web(company_name, company_number):
    return await company_web_search_tool.run_async(
        args={"company_name": company_name, "company_number": company_number},
        tool_context=None,
    )
