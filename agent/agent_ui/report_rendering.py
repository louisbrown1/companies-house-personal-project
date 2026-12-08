"""Render and validate the Markdown evidence report."""

import json

from .executive_summary import render_executive_summary
from .model_config import model_provider
from .validation import validate_report, validate_selection


def render_report(bundle, groups, selected):
    model_name = "Gemma" if model_provider() == "gemma" else "Gemini"
    by_id = {item.evidence_id: item for item in bundle.evidence}
    # Validate even when called outside the model adapter.
    selected = validate_selection(json.dumps({"selected_ids": selected}), list(by_id))

    def fact(eid):
        item = by_id[eid]
        value = json.dumps(item.structured_fact[item.claim], ensure_ascii=True)
        # Quoted external text cannot introduce fake evidence tokens to citation validation.
        value = value.replace("ev_", "ev\\u005f")
        # JSON escapes embedded newlines; the UI and PDF renderers escape HTML.
        return f"- {item.claim.replace('_', ' ')}: {value} [{eid}]"

    lines = [f"# Company evidence report — {model_name}", ""]
    lines += render_executive_summary(bundle, groups)
    from .parent_group_benchmark import render_parent_benchmark
    from .peer_comparison import render_peer_snapshot, render_peers

    lines += render_peer_snapshot(groups)
    lines += render_parent_benchmark(groups)
    if groups.get("gap_planner"):
        from .evidence_gap_planner import render_planner

        lines += render_planner(groups["gap_planner"])
    lines += [
        "",
        "## Business Model Summary",
        f"{model_name} selected the highlights below; citations are assembled from registry data and attributed web search results.",
        "Business activities beyond registered SIC codes have not been verified.",
        "",
        "### Selected highlights",
    ]
    lines += [fact(eid) for eid in selected] or ["No highlights selected."]
    lines += ["", "### Registry profile"] + [fact(eid) for eid in groups["profile"]]
    lines += [
        "",
        "## Competition (Structured)",
        "Competition level: unknown. A registry match count does not measure market competition or market share.",
    ]
    lines += [fact(eid) for eid in groups["competition"]] or ["Registry match count unavailable."]
    lines += [
        "The count may include the subject company. No named competitors have been verified.",
        "",
        "## Company Quality (Structured)",
        "Company creditworthiness is not assessed from reviews. Preliminary customer sentiment coverage is reported separately.",
    ]
    lines += [fact(eid) for eid in groups["quality"]]
    lines += [
        "",
        "### Web search",
        f"Search status: {groups.get('web_status', 'not_configured')}.",
        "Candidate sources below may refer to a brand, parent group or different entity. Excerpts are unverified search snippets.",
    ]
    lines += [fact(eid) for eid in groups.get("web", [])] or [
        "No web sources available; reviews and trade press remain unassessed."
    ]
    lines += [
        "",
        "## Customer sentiment — platform ratings",
        "Platform-published overall ratings and review counts are the primary indicators. Scores are kept separate; no combined score or credit rating is calculated. Business-name matches do not independently verify the legal entity. Yelp location scores are not brand-wide ratings.",
    ]
    fallback = groups.get("rating_fallback")
    if groups.get("reviews"):
        from .report_layout import cell

        lines += [
            "",
            "| Platform | Rating | Reviews | Coverage and verification |",
            "| --- | --- | --- | --- |",
        ]
        for provider in groups["reviews"]:
            platform = cell(provider["provider"])
            if not provider.get("rating_ids"):
                lines.append(f"| {platform} | Unavailable | — | No verified profile rating |")
            for eid in provider.get("rating_ids", []):
                rating = by_id[eid].structured_fact["platform_customer_rating"]
                if rating["status"] in {"confirmed_on_profile", "confirmed_via_tavily_extract"}:
                    scope = (
                        "Individual location"
                        if rating["scope"] == "individual_location"
                        else "Brand profile"
                    )
                    method = (
                        "Browser-rendered profile" + (", cached" if rating.get("cache_hit") else "")
                        if rating.get("retrieval_method") == "Browser"
                        else "Tavily extract, may be cached"
                        if rating["status"] == "confirmed_via_tavily_extract"
                        else "Confirmed on profile"
                    )
                    lines.append(
                        f"| {platform} | {rating['rating']:g}/{rating['scale_max']:g} | {rating['review_count']:,} | {scope} · {method} [{eid}] |"
                    )
                else:
                    lines.append(
                        f"| {platform} | Unavailable | — | {cell(rating.get('reason', 'Rating unverified'))} [{eid}] |"
                    )
        lines.append("")
    if fallback:
        lines.append(
            f"Tavily page-extraction fallback: {fallback['status']}; {fallback['returned_profiles']} of {fallback['requested_profiles']} profiles returned"
            + (
                f"; reported extraction credits: {fallback['credits']}"
                if "credits" in fallback
                else "; extraction usage unavailable"
            )
            + "."
        )
    browser_fallback = groups.get("browser_rating_fallback")
    if browser_fallback:
        lines.append(
            f"Browser profile fallback: {browser_fallback['status']}; "
            f"{browser_fallback['confirmed_profiles']} confirmed from "
            f"{browser_fallback['attempted_profiles']} attempted profiles."
        )
    for provider in groups.get("reviews", []):
        lines += [
            "",
            "### " + provider["provider"],
            "Search status: "
            + provider["status"]
            + (f"; search credits: {provider['credits']}" if "credits" in provider else "")
            + ".",
        ]
        for eid in provider.get("rating_ids", []):
            rating = by_id[eid].structured_fact["platform_customer_rating"]
            if rating["status"] in ("confirmed_on_profile", "confirmed_via_tavily_extract"):
                lines.append(
                    f"- Overall customer rating: {rating['rating']:g} / {rating['scale_max']:g}; {rating['review_count']:,} reviews. [{eid}]"
                )
                scope = (
                    "individual location"
                    if rating["scope"] == "individual_location"
                    else "brand/business profile"
                )
                lines.append(
                    f"- Coverage: {scope}; business name matches, but the legal-entity link is not independently verified. [{eid}]"
                )
                if rating["status"] == "confirmed_via_tavily_extract":
                    lines.append(
                        f"- Source access: Tavily page extraction; may be cached and was not confirmed by a direct fetch. [{eid}]"
                    )
                elif rating.get("retrieval_method") == "Browser":
                    lines.append(
                        f"- Source access: bounded browser rendering. {rating.get('freshness', '')} [{eid}]"
                    )
            else:
                lines.append(
                    f"- Overall customer rating: unavailable. {rating.get('reason', 'The profile rating could not be verified.')} [{eid}]"
                )
            lines.append(
                f"- Profile checked: {rating['checked_at']}; platform update time unknown. [{eid}]"
            )
        if not provider.get("rating_ids"):
            lines.append(
                "Overall customer rating: unavailable; no profile rating has been verified."
            )
        lines.append(
            f"Supporting excerpts only: these do not represent the overall score or a representative sample. {model_name} labels their sentiment separately."
        )
        lines += [fact(eid) for eid in provider["evidence_ids"]] or [
            "Insufficient evidence for sentiment analysis."
        ]
    lines += [
        "",
        "## Financial Health",
        (
            "Scope: company and consolidated group figures are labelled separately; no cross-scope calculations are made. "
            if groups.get("has_group_accounts")
            else "Scope: standalone company accounts; reporting dates are shown for each figure. "
        )
        + "Figures are extracted by OCR and require source review; brackets retain the filing's sign convention.",
        f"Calculations are performed in code. {model_name} selects the financial observations below from those calculations; this is not a credit rating.",
        "",
        f"### {model_name} financial observations",
    ]
    for eid in groups.get("financial_selected", []):
        observation = by_id[eid].structured_fact["financial_observation"]
        lines.append(
            f"- {observation['observation']} [{eid}] "
            + " ".join(f"[{source}]" for source in observation["inputs"])
        )
    if not groups.get("financial_selected"):
        lines.append(
            f"No {model_name} financial observations available; see extracted figures and limitations below."
        )
    if groups.get("banking"):
        lines.append(
            "Banking measures include customer loans, deposits and net interest income where available. Loans/deposits is not a regulatory liquidity ratio. Published regulatory disclosures and gaps are analysed below; no independent compliance assessment is made. Group figures do not substitute for missing standalone figures."
        )
    remaining = [
        eid
        for eid in groups.get("financial_observations", [])
        if eid not in groups.get("financial_selected", [])
    ]
    if remaining:
        lines += ["", "### Other calculated observations"]
        for eid in remaining:
            observation = by_id[eid].structured_fact["financial_observation"]
            lines.append(
                f"- {observation['observation']} [{eid}] "
                + " ".join(f"[{source}]" for source in observation["inputs"])
            )
    lines += ["", "### Filed financial figures"]
    lines += [fact(eid) for eid in groups.get("financial", [])] or [
        "Accounts figures unavailable; financial health not assessed."
    ]
    lines += [
        "",
        "### Accounts notes and management explanation",
        "Selected disclosures from the latest filing. Management explanations are attributed claims, not independently proven causes. Note details can overlap the statement figures and should not be added to the profit bridge again.",
    ]
    lines += [fact(eid) for eid in groups.get("financial_notes", [])] or [
        "Accounts-note analysis unavailable; lease commitments and group exposures remain incomplete."
    ]
    if groups.get("banking"):
        lines += [
            "",
            "### Banking notes, regulatory capital and liquidity",
            "Published filing ratios retain their stated period and group/company scope. Percentage-point changes use the reported values, which may be rounded. Accounting equity and cash balances are not substitutes for regulatory capital or high-quality liquid assets.",
        ]
        for eid in groups.get("banking_note_observations", []):
            observation = by_id[eid].structured_fact["financial_observation"]
            lines.append(
                f"- {observation['observation']} [{eid}] "
                + " ".join(f"[{source}]" for source in observation["inputs"])
            )
        current_period = max(
            (
                e.structured_fact["accounts_filing"]["period_ended"]
                for e in bundle.evidence
                if e.claim == "accounts_filing"
            ),
            default="",
        )
        for metric, label in [
            ("cet1", "CET1 ratio"),
            ("regulatory_capital", "Total regulatory capital"),
            ("lcr", "Liquidity coverage ratio (LCR)"),
            ("nsfr", "Net stable funding ratio (NSFR)"),
        ]:
            if not any(
                by_id[eid].structured_fact["banking_regulatory_metric"]["metric"] == metric
                and by_id[eid].structured_fact["banking_regulatory_metric"]["period"]
                == current_period
                for eid in groups.get("regulatory_metrics", [])
            ):
                lines.append(
                    f"- {label}: unavailable from reliably extracted current-period disclosures. Review the original filing and relevant Pillar 3 disclosure; no proxy or compliance conclusion is used."
                )
    parent_ids = groups.get("parent_group_metrics", [])
    if parent_ids:
        lines += ["", "### Parent-group Pillar 3 disclosures", ""]
        for eid in parent_ids:
            metric = by_id[eid].structured_fact["banking_regulatory_metric"]
            label = {
                "cet1": "CET1",
                "total_capital_ratio": "Total capital ratio",
                "lcr": "LCR",
                "nsfr": "NSFR",
            }[metric["metric"]]
            timing = (
                "average over the year"
                if metric["reporting_basis"] == "average"
                else metric["reporting_basis"].replace("_", " ")
            )
            lines.append(
                f"- {metric['reporting_entity']} (group), {metric['period']} — {label} {metric['value']}% ({timing}). [{eid}]"
            )
    lines += render_peers(groups)
    lines += ["", "## Explicit Citation Block"]
    lines += [f"- {item.evidence_id} -> {item.source.url}" for item in bundle.evidence]
    lines += ["", "## Uncertainty and Limitations"] + ["- " + gap for gap in bundle.uncertainty]
    lines += [
        "- This is a registry evidence report, not a lending recommendation. User requests only guide highlight selection."
    ]
    report = "\n".join(lines)
    validate_report(
        report, {"evidence": bundle.model_dump(), "competition": {}, "quality_signals": {}}
    )
    return report
