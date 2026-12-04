"""A short, source-bound financial brief and a snapshot of comparable figures."""

import json
from datetime import date

from .financial_health import amount, compatible

MONEY_METRICS = {
    "profit_before_tax": "pre-tax profit",
    "operating_profit": "operating profit",
    "profit_after_tax": "profit after tax",
    "revenue": "revenue",
    "customer_deposits": "customer deposits",
    "net_interest_income": "net interest income",
    "cash": "cash",
}


def display_name(value):
    # Keep external names on one line and outside the Markdown/citation grammar.
    return (
        json.dumps(str(value), ensure_ascii=False)[1:-1]
        .translate(
            str.maketrans({"[": "(", "]": ")", "|": "/", "*": "", "<": "", ">": "", "`": ""})
        )
        .replace("ev_", "ev ")
    )


def money(value, currency):
    divisor, suffix = (
        (10**9, "bn") if abs(value) >= 10**9 else (10**6, "m") if abs(value) >= 10**6 else (1, "")
    )
    symbol = "£" if currency == "GBP" else currency + " "
    return f"{symbol}{value / divisor:,.2f}{suffix}"


def render_executive_summary(bundle, groups):
    by_id = {e.evidence_id: e for e in bundle.evidence}
    profile = next((e for e in bundle.evidence if e.claim == "company_name"), None)
    name = display_name(profile.structured_fact["company_name"]) if profile else "The company"
    latest = max(
        (
            e.structured_fact[e.claim]["period_ended"]
            for e in bundle.evidence
            if e.claim == "accounts_filing"
        ),
        default="",
    )
    observations = []
    for eid in groups.get("financial_observations", []):
        fact = by_id[eid].structured_fact["financial_observation"]
        if latest and fact.get("period") == latest:
            observations.append((eid, fact))

    pairs = {}
    for eid, fact in observations:
        metric = fact.get("metric")
        if metric not in MONEY_METRICS or len(fact["inputs"]) != 2:
            continue
        a, b = (by_id[i] for i in fact["inputs"])
        if a.claim != metric or b.claim not in (metric, "comparative_" + metric):
            continue
        current, prior = a.structured_fact[a.claim], b.structured_fact[b.claim]
        if (
            current["period"] == latest
            and prior["period"] < latest
            and current["scope"] == "company"
            and compatible(current, prior)
        ):
            pairs.setdefault(metric, (current, prior, eid))

    paragraphs = []
    table = []
    for metric, label in MONEY_METRICS.items():
        if metric not in pairs:
            continue
        current, prior, eid = pairs[metric]
        a, b = amount(current), amount(prior)
        now, before = money(a, current["currency"]), money(b, prior["currency"])
        if not paragraphs:
            direction = "rose to" if a > b else "fell to" if a < b else "held at"
            day = date.fromisoformat(latest)
            verb = f"{direction} {now} from {before}" if a != b else f"{direction} {now}"
            paragraphs.append(
                f"{name}’s {label} {verb} in the period ended {day.day} {day:%B %Y}, "
                f"according to its filed accounts. [{eid}]"
            )
        elif metric in {"customer_deposits", "revenue"} and len(paragraphs) == 1:
            verb = "rose to" if a > b else "fell to" if a < b else "held at"
            comparison = f" from {before}" if a != b else ""
            paragraphs.append(
                f"{label.capitalize()} {verb} {now}{comparison} over the same period. [{eid}]"
            )
        table.append(
            f"| {label.capitalize()} | {prior['period']} · {before} | {latest} · {now} | [{eid}] |"
        )

    if not paragraphs:
        paragraphs.append(
            f"The report covers {name}." + (f" [{profile.evidence_id}]" if profile else "")
        )
    for eid, fact in observations:
        if fact.get("scope") == "group" and fact.get("metric") == "profit_after_tax":
            item = by_id[fact["inputs"][0]]
            raw = item.structured_fact[item.claim]
            value = amount(raw)
            paragraphs.append(
                f"The consolidated group reported an after-tax {'loss' if value < 0 else 'profit'} "
                f"of {money(abs(value), raw['currency'])} for the same period. [{eid}]"
            )
            break
    for eid, fact in sorted(observations, key=lambda x: x[1].get("metric") != "cet1"):
        if len(paragraphs) >= 3:
            break
        if fact.get("takeaway") and fact.get("metric") not in pairs:
            text = (
                fact["takeaway"]
                .split(" Check changes in capital")[0]
                .split(" Look to the sales")[0]
            )
            if text not in " ".join(paragraphs):
                paragraphs.append(f"{text} [{eid}] " + " ".join(f"[{i}]" for i in fact["inputs"]))
    parent = next(
        (
            by_id[i]
            for i in groups.get("parent_group_metrics", [])
            if by_id[i].structured_fact["banking_regulatory_metric"]["period"] == latest
        ),
        None,
    )
    if parent:
        entity = display_name(parent.structured_fact[parent.claim]["reporting_entity"])
        paragraphs.append(
            f"{entity} reports its Pillar 3 figures for the parent group. They describe the group’s capital and funding position. [{parent.evidence_id}]"
        )
    if not pairs and len(paragraphs) == 1:
        used = set()
        for eid, fact in observations:
            if fact.get("metric") in used:
                continue
            used.add(fact.get("metric"))
            paragraphs.append(
                f"{fact['observation']} [{eid}] " + " ".join(f"[{i}]" for i in fact["inputs"])
            )
            if len(paragraphs) == 3:
                break
        if len(paragraphs) == 1:
            paragraphs.append(
                "The available evidence does not establish how earnings or liquidity changed over the period."
            )
    if groups.get("banking"):
        available = {fact.get("metric") for _, fact in observations}
        missing = [metric.upper() for metric in ("cet1", "lcr", "nsfr") if metric not in available]
        if missing:
            paragraphs.append(
                "The available banking disclosures leave gaps in " + ", ".join(missing) + "."
            )
    if not observations and not parent:
        for provider in groups.get("reviews", []):
            for eid in provider.get("rating_ids", []):
                rating = by_id[eid].structured_fact["platform_customer_rating"]
                if rating["status"] in {"confirmed_on_profile", "confirmed_via_tavily_extract"}:
                    scope = "location" if rating["scope"] == "individual_location" else "brand"
                    cached = (
                        " The extracted profile may be cached."
                        if rating["status"] == "confirmed_via_tavily_extract"
                        or rating.get("cache_hit")
                        else ""
                    )
                    paragraphs.append(
                        f"The {display_name(provider['provider'])} {scope} profile showed {rating['rating']:g}/{rating['scale_max']:g} from {rating['review_count']:,} reviews. [{eid}]{cached}"
                    )
    lines = ["## Executive summary", ""]
    for p in paragraphs:
        lines.extend([p, ""])
    for eid, fact in observations:
        if fact.get("scope") != "company" or fact.get("metric") not in {
            "cet1",
            "total_capital_ratio",
            "lcr",
            "nsfr",
        }:
            continue
        rows = [
            by_id[i].structured_fact.get("banking_regulatory_metric", {}) for i in fact["inputs"]
        ]
        if not rows or any(row.get("unit") != "%" for row in rows):
            continue

        def cell(row):
            basis = row["reporting_basis"].replace("_", " ")
            if basis == "average" and row.get("averaging_window"):
                basis = row["averaging_window"] + " average"
            return f"{row['period']} · {row['value']}% ({basis})"

        label = (
            "Total capital ratio"
            if fact["metric"] == "total_capital_ratio"
            else fact["metric"].upper()
        )
        table.append(
            f"| {label} | {cell(rows[1]) if len(rows) == 2 else '—'} | {cell(rows[0])} | [{eid}] |"
        )
    if table:
        lines += [
            "### Key figures · standalone company",
            "",
            "| Measure | Previous period | Latest period | Evidence |",
            "| --- | --- | --- | --- |",
            *table,
            "",
        ]
    return lines
