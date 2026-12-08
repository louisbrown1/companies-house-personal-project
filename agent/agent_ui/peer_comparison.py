"""Bounded registry discovery and source-validated financial benchmarking."""

import asyncio
import hashlib
import os
from datetime import date
from pathlib import Path

import yaml

from .accounts import collect_accounts
from .evidence_builder import append_evidence
from .evidence_models import FinancialFact, RegulatoryRatio
from .filing_history import latest_periods
from .peer_discovery import discover_web_peers
from .peer_models import (
    RATIOS,
    MetricSource,
    PeerComparison,
    PeerFinancialSnapshot,
    PeerIdentity,
    PeerMeasurement,
    PeerPolicy,
    PeerReport,
    PeerSelection,
    StandaloneMeasurement,
    ratio_denominator,
)
from .research_requests import report_progress

ROOT = Path(__file__).parent / "knowledge" / "peers"


def load_peer_runbook(sector):
    from .business_profiles import INSURANCE_PROFILES

    if sector not in {"bank", "retail", "trading", *INSURANCE_PROFILES}:
        raise ValueError("Unknown peer sector")
    raw = (ROOT / f"{sector}.md").read_bytes()
    if len(raw) > 8192:
        raise ValueError("Oversized peer runbook")
    text = raw.decode("utf-8").replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise ValueError("Missing peer runbook frontmatter")
    head, guidance = text[4:].split("\n---\n", 1)
    meta = yaml.safe_load(head)
    policy = PeerPolicy.model_validate(meta["policy"])
    if meta["type"] != "Playbook" or meta["status"] != "stable" or policy.sector != sector:
        raise ValueError("Invalid peer runbook")
    return policy, guidance, hashlib.sha256(raw).hexdigest()


def source(filing, field, fact, unit):
    return MetricSource(
        url=filing["url"],
        page=fact.page,
        excerpt=fact.excerpt,
        source_text=getattr(fact, "source_text", None),
        source_label=getattr(fact, "source_label", None),
        field=field,
        value=fact.value,
        scale=fact.scale,
        unit=unit,
        period=fact.period,
        scope=fact.scope,
    )


def selected_period(accounts, reference=None):
    periods = [f["period"] for f in accounts.get("filings", [])]
    if reference is not None:
        return min(
            periods,
            key=lambda p: (
                abs((date.fromisoformat(p) - reference).days),
                -date.fromisoformat(p).toordinal(),
            ),
            default=None,
        )
    return max(periods, default=None)


def measurements(number, accounts, policy, reference=None):
    """Choose one period before metrics; never fill individual gaps from other years."""
    filings = accounts.get("filings", [])
    latest = selected_period(accounts, reference)
    result, gaps = [], []
    for filing in filings + accounts.get("supplemental_filings", []):
        if filing.get("period") != latest or filing.get("parent_group_disclosure"):
            continue
        for scope, key in (("company", "figures"), ("group", "group_figures")):
            if key not in filing:
                continue
            figures = filing.get(key, {})
            for metric in policy.metrics:
                if metric not in RATIOS:
                    continue
                left, right, multiplier = RATIOS[metric]
                try:
                    a, b = [FinancialFact.model_validate(figures[k]) for k in (left, right)]
                    if (
                        a.scope != scope
                        or b.scope != scope
                        or a.period != b.period
                        or str(a.period) != latest
                    ):
                        raise ValueError("Input scope or period mismatch")
                    denominator = ratio_denominator(
                        right,
                        b.value,
                        getattr(b, "source_text", None),
                        getattr(b, "source_label", None),
                        b.excerpt,
                    )
                    value = a.value * a.scale / (denominator * b.scale) * multiplier
                    denominator_label = right if b.value > 0 else f"abs({right})"
                    result.append(
                        PeerMeasurement(
                            company_number=number,
                            metric=metric,
                            value=value,
                            unit="times" if metric == "current_ratio" else "%",
                            period=a.period,
                            scope=scope,
                            reporting_basis="point_in_time",
                            sources=[
                                source(filing, left, a, "GBP"),
                                source(filing, right, b, "GBP"),
                            ],
                            formula=f"{left} / {denominator_label} * {multiplier}",
                        )
                    )
                except (KeyError, ValueError, TypeError, ArithmeticError):
                    gaps.append(
                        f"{number}: {scope} {metric} unavailable from compatible selected-period inputs."
                    )
        for raw in (filing.get("banking_notes") or {}).get("metrics", []):
            if raw.get("metric") not in policy.metrics:
                continue
            try:
                fact = RegulatoryRatio.model_validate(raw)
                if str(fact.period) != latest:
                    continue
                result.append(
                    PeerMeasurement(
                        company_number=number,
                        metric=fact.metric,
                        value=fact.value,
                        unit="%",
                        period=fact.period,
                        scope=fact.scope,
                        reporting_basis=fact.reporting_basis,
                        averaging_window=fact.averaging_window,
                        sources=[source(filing, fact.metric, fact, "%")],
                        formula="published ratio",
                    )
                )
            except (ValueError, TypeError):
                gaps.append(
                    f"{number}: regulatory comparison withheld for unknown scope, basis or averaging window."
                )
    # Conflicting duplicates must not win by ordering of documents.
    indexed = {}
    for item in result:
        key = (item.metric, item.scope, item.reporting_basis, item.averaging_window)
        indexed.setdefault(key, []).append(item)
    clean = []
    for key, items in indexed.items():
        if len({i.value for i in items}) != 1:
            gaps.append(f"{number}: conflicting {key[0]} {key[1]} values; comparison withheld.")
        else:
            clean.append(items[0])
    return clean, list(dict.fromkeys(gaps))


def sector_accounts_verified(accounts, sector, reference=None, scope="company"):
    latest = selected_period(accounts, reference)
    fields = (
        ("customer_loans", "customer_deposits") if sector == "bank" else ("revenue", "total_assets")
    )
    for filing in accounts.get("filings", []):
        if filing.get("period") != latest or filing.get("parent_group_disclosure"):
            continue
        from .business_profiles import INSURANCE_PROFILES, BusinessProfile

        if sector in INSURANCE_PROFILES:
            try:
                profile = BusinessProfile.model_validate(filing.get("business_profile") or {})
                identity = filing.get("document_identity") or {}
                if (
                    scope != "company"
                    or profile.status != "supported"
                    or profile.profile != sector
                    or profile.period != latest
                    or profile.pdf_sha256 != filing.get("sha256")
                    or not identity.get("verified")
                    or profile.company_number != identity.get("company_number")
                ):
                    continue
            except ValueError:
                continue
        try:
            figures = filing["group_figures" if scope == "group" else "figures"]
            facts = [FinancialFact.model_validate(figures[k]) for k in fields]
            if all(f.value > 0 and f.scope == scope and str(f.period) == latest for f in facts):
                return True
        except (KeyError, ValueError, TypeError):
            pass
    return False


def eligible_measurements(number, accounts, policy, reference=None):
    values, gaps = measurements(number, accounts, policy, reference)
    if policy.sector in {"retail", "trading"}:
        # Each ratio already validates its own dated, scoped source inputs.
        # Revenue is context, not an input to liquidity or equity/assets ratios.
        period = selected_period(accounts, reference)
        for scope in sorted({v.scope for v in values}):
            revenue_valid = False
            for filing in accounts.get("filings", []):
                if filing.get("period") != period or filing.get("parent_group_disclosure"):
                    continue
                try:
                    revenue = FinancialFact.model_validate(
                        filing.get("group_figures" if scope == "group" else "figures", {})[
                            "revenue"
                        ]
                    )
                    revenue_valid |= revenue.scope == scope and str(revenue.period) == period
                except (KeyError, ValueError, TypeError):
                    pass
            if not revenue_valid:
                gaps.append(
                    f"{number}: {scope} revenue not validated; turnover-based size matching unavailable. "
                    "Each ratio is assessed on its own inputs; asset-size, business-overlap, scope and date checks still apply."
                )
        return values, gaps
    eligible = {
        scope
        for scope in {v.scope for v in values}
        if sector_accounts_verified(
            accounts, policy.sector, reference, "company" if policy.sector == "bank" else scope
        )
    }
    for scope in sorted({v.scope for v in values} - eligible):
        required = (
            "company loans and deposits"
            if policy.sector == "bank"
            else f"{scope} revenue and total assets"
        )
        gaps.append(
            f"{number}: {scope} ratios withheld from peer comparison because positive {required} could not both be validated for the selected filing period."
        )
        for filing in accounts.get("filings", []):
            if filing.get("period") != selected_period(accounts, reference):
                continue
            for record in filing.get("metric_coverage", []):
                if (
                    record["scope"] == scope
                    and record["metric"] == "revenue"
                    and record["period"] == filing["period"]
                    and record["status"] == "statement_omitted"
                ):
                    gaps.append(
                        f"{number}: the company reports omitting its own income statement (p. {record['page']}). Company turnover was not validated in the pages reviewed."
                    )
    return [v for v in values if v.scope in eligible], gaps


def standalone_ratio(measurement, identity, accounts):
    period = str(measurement.period)
    scope = measurement.scope
    filing = next(
        (
            f
            for f in accounts.get("filings", [])
            if f["period"] == period
            and not f.get("parent_group_disclosure")
            and f.get("url") == str(measurement.sources[0].url)
        ),
        {},
    )
    coverage = {
        r["metric"]: r
        for r in filing.get("metric_coverage", [])
        if r["period"] == period and r["scope"] == scope
    }
    revenue = coverage.get("revenue", {})
    omission_page = None
    if revenue.get("status") == "statement_omitted":
        omission_page = revenue["page"]
        reason = "The company omitted its own income statement. Company turnover could not be validated in the pages reviewed."
    else:
        reason = f"Positive {scope} revenue and total assets could not both be validated for this period."
    return StandaloneMeasurement(
        **measurement.model_dump(),
        company_name=identity.company_name,
        withholding_reason=reason,
        omission_page=omission_page,
    )


SNAPSHOT_FIELDS = ("revenue", "total_assets", "current_assets", "current_liabilities", "cash")


def financial_snapshot(identity, accounts, reference=None):
    """Retain scoped facts independently of the financial comparison gates."""
    period = selected_period(accounts, reference)
    if period is None:
        return None
    candidates = {}
    for filing in accounts.get("filings", []):
        if filing.get("period") != period or filing.get("parent_group_disclosure"):
            continue
        conflicts = {tuple(k) for k in filing.get("extraction_conflicts", [])}
        for scope, key in (("company", "figures"), ("group", "group_figures")):
            for field in SNAPSHOT_FIELDS:
                if (scope, period, field) in conflicts:
                    candidates.setdefault((scope, field), []).append(None)
                    continue
                try:
                    fact = FinancialFact.model_validate(filing.get(key, {})[field])
                    if fact.scope != scope or str(fact.period) != period or fact.currency != "GBP":
                        continue
                    candidates.setdefault((scope, field), []).append(
                        source(filing, field, fact, "GBP")
                    )
                except (KeyError, ValueError, TypeError):
                    continue
    sources = [
        items[0]
        for items in candidates.values()
        if None not in items and len({s.value * s.scale for s in items}) == 1
    ]
    if not sources:
        return None
    return PeerFinancialSnapshot(
        company_number=identity.company_number,
        company_name=identity.company_name,
        period=period,
        sources=sources,
        filing_sha256=next(
            (
                f.get("sha256")
                for f in accounts.get("filings", [])
                if f.get("period") == period and not f.get("parent_group_disclosure")
            ),
            None,
        ),
        extraction_conflicts=[
            k
            for f in accounts.get("filings", [])
            if f.get("period") == period
            for k in f.get("extraction_conflicts", [])
        ],
    )


def compare_measurements(subject, peer, policy):
    comparisons, gaps = [], []
    for a in subject:
        matches = [
            b
            for b in peer
            if (a.metric, a.scope, a.reporting_basis, a.averaging_window)
            == (b.metric, b.scope, b.reporting_basis, b.averaging_window)
        ]
        if not matches:
            gaps.append(
                f"{a.metric} ({a.scope}): peer has no matching scope and measurement basis."
            )
        for b in matches:
            days = abs((a.period - b.period).days)
            if days > policy.max_period_gap_days:
                gaps.append(
                    f"{a.metric} ({a.scope}): reporting dates differ by {days} days; comparison withheld."
                )
                continue
            comparisons.append(
                PeerComparison(
                    subject=a,
                    peer=b,
                    difference=a.value - b.value,
                    difference_unit="percentage_points" if a.unit == "%" else "times",
                    period_gap_days=days,
                )
            )
    return comparisons, gaps


def benchmark_registry(registry_tool, number, subject_periods, max_gap, selection_audit=None):
    """Select one eligible source filing before expensive OCR; keep original metadata."""

    selected_history = None

    async def call(name, arguments):
        nonlocal selected_history
        if name != "filing_history" or arguments.get("company_number") != number:
            return await registry_tool(name, arguments)
        if selected_history is not None:
            return selected_history
        result = await registry_tool(name, arguments)
        filings = latest_periods(result.get("items", []))
        chosen = []
        for period in sorted(subject_periods, reverse=True):
            eligible = [
                f
                for f in filings
                if abs((date.fromisoformat(f["description_values"]["made_up_date"]) - period).days)
                <= max_gap
            ]
            if eligible:
                chosen = [
                    min(
                        eligible,
                        key=lambda f: abs(
                            (
                                date.fromisoformat(f["description_values"]["made_up_date"]) - period
                            ).days
                        ),
                    )
                ]
                break
        if selection_audit is not None:
            selection_audit.update(
                available_periods=[f["description_values"]["made_up_date"] for f in filings],
                selected_periods=[f["description_values"]["made_up_date"] for f in chosen],
            )
        selected_history = {**result, "items": chosen}
        return selected_history

    return call


async def collect_candidate(identity, registry, sector, subject_accounts, subject_number, lead):
    """Screen and extract one candidate inside its allocated timeout."""
    if lead:
        from .filing_peers import screen_filing
        from .nonbank_peers import validate_business_overlap

        await report_progress(f"Screening filed business activities for {identity.company_name}.")
        try:
            history = await registry(
                "filing_history",
                {
                    "company_number": identity.company_number,
                    "category": "accounts",
                    "items_per_page": 100,
                },
            )
            if history["items"]:
                preview = await screen_filing(identity, history["items"][0])
                shared, reason = await validate_business_overlap(
                    subject_accounts,
                    subject_number,
                    preview,
                    identity.company_number,
                    criteria=lead.criteria,
                    sector=sector,
                )
                if not shared and sector == "insurance_carrier":
                    from .insurer_web_overlap import collect_website_overlap

                    await report_progress(
                        f"Checking issuer website overlap for {identity.company_name}."
                    )
                    web = await collect_website_overlap(
                        identity.company_name, identity.company_number, preview
                    )
                    lead.reasons.extend(web.gaps)
                    if web.sources:
                        retry_criteria = []
                        shared, reason = await validate_business_overlap(
                            subject_accounts,
                            subject_number,
                            preview,
                            identity.company_number,
                            criteria=retry_criteria,
                            sector=sector,
                            candidate_sources=web.sources,
                            prior_criteria=lead.criteria,
                        )
                        lead.criteria = retry_criteria
            else:
                shared, reason = [], "No filed accounts within the subject comparison window."
        except Exception as exc:
            shared, reason = (
                [],
                f"Filed activity screening unavailable ({type(exc).__name__}): {exc}"
                if isinstance(exc, ValueError)
                else f"Filed activity screening unavailable ({type(exc).__name__}).",
            )
        lead.reasons.append(reason)
        if not shared:
            lead.status = "excluded"
            return None
        lead.shared_facets = shared
        lead.status = "shortlisted"
    await report_progress(f"Checking filed accounts for {identity.company_name}.")
    return await collect_accounts(
        identity.company_number,
        identity.company_name,
        registry,
        sector,
        include_notes=False,
        reuse_comparatives=False,
    )


async def collect_peer_comparison(
    pack, accounts, registry_tool, sector, *, deadline=None, discovery_override=None
):
    policy, guidance, digest = load_peer_runbook(sector)
    report = PeerReport(sector=sector, runbook_sha256=digest)
    report.gaps.append(
        "Bounded peer sample; registry identity, SIC and sector accounts are checked, but web business overlap is assessed from quoted pages where available; direct competition and independent ownership remain unverified. These are financial benchmarks, not verified direct competitors or a representative market sample."
    )
    report.gaps.append(
        "Profitability and growth comparisons withheld: consistent period lengths and accounting definitions are not yet validated."
    )
    report.gaps.append(
        "Peer extraction focuses on validated statements. Targeted notes and supplementary Pillar 3 discovery are not run for peers; absent regulatory comparisons remain gaps."
    )
    subject, gaps = eligible_measurements(pack["company_number"], accounts, policy)
    report.gaps.extend(gaps)
    subject_ready = bool(subject)
    if not subject_ready and sector == "bank":
        report.gaps.append(
            "Subject lacks validated latest-period sector accounts; peer collection not attempted."
        )
        return report, guidance
    codes = pack["profile"].get("sic_codes", [])
    if not codes:
        report.gaps.append("No SIC classification for peer discovery.")
        return report, guidance
    now = asyncio.get_running_loop().time()
    report_deadline = deadline
    deadline = min(now + policy.budget_seconds, deadline if deadline is not None else float("inf"))
    if deadline <= now:
        report.gaps.append(
            "Insufficient remaining report time for peer collection; primary evidence retained."
        )
        return report, guidance
    try:
        async with asyncio.timeout_at(deadline) as timer:
            selection = PeerSelection(
                company_numbers=list(
                    dict.fromkeys(
                        n.strip().upper()
                        for n in os.getenv("PEER_COMPANY_NUMBERS", "").split(",")
                        if n.strip()
                    )
                )
            )
            if discovery_override is not None:
                from .peer_discovery_models import DiscoveryAudit

                report.discovery = DiscoveryAudit.model_validate(discovery_override).model_copy(
                    deep=True
                )
                discovery = {
                    "items": [
                        {"company_number": c.company_number, "company_name": c.name}
                        for c in report.discovery.candidates
                        if c.status in {"lead", "shortlisted"} and c.company_number
                    ]
                }
                report.gaps.extend(report.discovery.gaps)
            elif selection.company_numbers:
                report.selection_mode = "explicit"
                discovery = {"items": [{"company_number": n} for n in selection.company_numbers]}
            else:
                from .research_requests import active_budget

                budget = active_budget.get()
                paid_search = os.getenv("TAVILY_API_KEY", "").strip() and not (
                    budget
                    and (budget.blocked_status or budget.usage.searches >= budget.limits.searches)
                )
                if sector == "bank" or paid_search:
                    report.discovery = await discover_web_peers(
                        pack,
                        registry_tool,
                        guidance,
                        # Leave time to receive and retain a partial discovery audit
                        # before this enclosing timeout can cancel the whole stage.
                        deadline=deadline - min(10, max(0, deadline - now) / 4),
                        accounts=accounts,
                        sector_query=policy.discovery_query,
                    )
                if sector != "bank" and (
                    not report.discovery
                    or not any(c.status == "shortlisted" for c in report.discovery.candidates)
                ):
                    from .nonbank_peers import discover_filing_peers

                    fallback = await discover_filing_peers(pack, accounts, registry_tool)
                    if report.discovery:
                        fallback.subject = report.discovery.subject
                        fallback.research = report.discovery.research
                        fallback.searches = report.discovery.searches
                        fallback.gaps = report.discovery.gaps + fallback.gaps
                        fallback.candidates = report.discovery.candidates + fallback.candidates
                        fallback.discovery_sources = (
                            report.discovery.discovery_sources + fallback.discovery_sources
                        )
                    report.discovery = fallback
                report.gaps.extend(report.discovery.gaps)
                discovery = {
                    "items": [
                        {
                            "company_number": c.company_number,
                            "company_name": c.profile.company_name if c.profile else c.name,
                        }
                        for c in report.discovery.candidates
                        if c.status in {"shortlisted", "lead"} and c.company_number
                    ]
                }
            candidates = {}
            for item in discovery.get("items", [])[: policy.max_candidates]:
                number = item.get("company_number")
                if number and number != pack["company_number"]:
                    candidates.setdefault(number, item)
            report.candidates_considered = len(candidates)
            if not subject_ready:
                report.gaps.append(
                    "Subject lacks validated latest-period sector accounts or a comparable financial measurement. Candidate leads remain unverified."
                )
                return report, guidance
            # Keep discovery (or explicit user) order for equal reporting dates.
            ordered = list(candidates.values())
            profiles = []
            target = max(m.period for m in subject)
            subject_periods = {date.fromisoformat(f["period"]) for f in accounts.get("filings", [])}
            for candidate in ordered[: policy.max_profiles]:
                number = candidate["company_number"]
                try:
                    p = await registry_tool("company_profile", {"company_number": number})
                    if (
                        p.get("company_number") != number
                        or p.get("company_status") != "active"
                        or not set(codes) & set(p.get("sic_codes", []))
                    ):
                        raise ValueError("Registry identity, status or SIC mismatch")
                    identity = PeerIdentity(
                        company_number=number,
                        company_name=p["company_name"],
                        sic_codes=p["sic_codes"],
                        registry_url=f"https://api.company-information.service.gov.uk/company/{number}",
                    )
                    if p["accounts"]["last_accounts"].get("type") == "dormant":
                        raise ValueError("Dormant accounts are not an operating peer")
                    end = date.fromisoformat(p["accounts"]["last_accounts"]["made_up_to"])
                    # Prefer evidence near the latest subject period. Inferring a
                    # prior filing by subtracting 365 days can misrank old accounts.
                    proximity = abs((end - target).days)
                    profiles.append((proximity, number, identity))
                except Exception:
                    report.gaps.append(
                        f"Candidate {number}: registry identity or accounts metadata could not be validated."
                    )
                    record_decision(
                        report,
                        number,
                        "excluded",
                        "Registry identity, active status, SIC or accounts metadata failed validation.",
                    )
            attempts = 0
            profiles.sort(key=lambda row: row[0])
            # Discovery remains bounded by the runbook. Financial work shares the
            # caller's remaining allowance, respecting its reserved rendering time.
            collection_deadline = report_deadline if report_deadline is not None else deadline
            timer.reschedule(collection_deadline)
            for index, (separation, number, identity) in enumerate(profiles):
                now = asyncio.get_running_loop().time()
                if now >= collection_deadline:
                    report.gaps.append(
                        "Peer collection time budget exhausted; completed evidence preserved."
                    )
                    break
                if separation > policy.max_period_gap_days + 366:
                    report.gaps.append(
                        f"{number}: latest filed period outside comparison date window."
                    )
                    record_decision(
                        report,
                        number,
                        "excluded",
                        "Reporting periods fall outside the comparison window.",
                    )
                    continue
                if attempts >= policy.max_attempts or len(report.peers) >= policy.max_peers:
                    break
                remaining_attempts = min(policy.max_attempts - attempts, len(profiles) - index)
                candidate_seconds = (collection_deadline - now) / remaining_attempts
                candidate_deadline = now + candidate_seconds
                if report.discovery:
                    for candidate in report.discovery.candidates:
                        if candidate.company_number == number:
                            candidate.reasons.append(
                                f"Financial collection position {index + 1}: latest filed date is "
                                f"{separation} days from the latest subject period; discovery order "
                                f"breaks date ties. Allocated {candidate_seconds:.0f} seconds "
                                "from remaining report time."
                            )
                selection_audit = {}
                registry = benchmark_registry(
                    registry_tool,
                    number,
                    subject_periods,
                    policy.max_period_gap_days,
                    selection_audit,
                )
                lead = (
                    next(
                        (
                            c
                            for c in report.discovery.candidates
                            if c.company_number == number and c.status == "lead"
                        ),
                        None,
                    )
                    if report.discovery
                    else None
                )
                try:
                    async with asyncio.timeout_at(candidate_deadline):
                        peer_accounts = await collect_candidate(
                            identity, registry, sector, accounts, pack["company_number"], lead
                        )
                except TimeoutError:
                    attempts += 1
                    reason = "Candidate time budget exhausted; time reserved for later candidates."
                    report.gaps.append(f"{number}: {reason}")
                    record_decision(report, number, "excluded", reason)
                    continue
                except Exception as exc:
                    attempts += 1
                    reason = f"Candidate extraction unavailable ({type(exc).__name__}); later candidates retained."
                    report.gaps.append(f"{number}: {reason}")
                    record_decision(report, number, "excluded", reason)
                    continue
                if peer_accounts is None:
                    continue
                attempts += 1
                if selection_audit and not selection_audit["selected_periods"]:
                    reason = (
                        f"No filed accounts within {policy.max_period_gap_days} days of subject periods "
                        + ", ".join(str(p) for p in sorted(subject_periods))
                        + "; available peer periods: "
                        + (", ".join(selection_audit["available_periods"]) or "none")
                        + ". No financial extraction attempted."
                    )
                    record_decision(report, number, "excluded", reason)
                    report.gaps.append(f"{number}: {reason}")
                    attempts -= 1
                    continue
                report.gaps.extend(f"{number}: {gap}" for gap in peer_accounts.get("gaps", []))
                snapshot = financial_snapshot(identity, peer_accounts, target)
                if snapshot:
                    report.financial_snapshots.append(snapshot)
                values, peer_gaps = eligible_measurements(number, peer_accounts, policy, target)
                measured, _ = measurements(number, peer_accounts, policy, target)
                for value in measured:
                    missing_subject = not any(
                        a.metric == value.metric and a.scope == value.scope for a in subject
                    )
                    if value.metric == "current_ratio" and (value not in values or missing_subject):
                        standalone = standalone_ratio(value, identity, peer_accounts)
                        if value in values and missing_subject:
                            standalone.withholding_reason = "The subject has no validated current ratio at the matching reporting scope."
                        report.standalone_measurements.append(standalone)
                comparisons, comparison_gaps = compare_measurements(subject, values, policy)
                if not comparisons:
                    # Fall back as a whole dated benchmark, never one metric at a time.
                    prior_periods = sorted(
                        {
                            date.fromisoformat(f["period"])
                            for f in accounts.get("filings", [])
                            if date.fromisoformat(f["period"]) < target
                        },
                        reverse=True,
                    )
                    for prior in prior_periods:
                        older_subject, _ = eligible_measurements(
                            pack["company_number"], accounts, policy, prior
                        )
                        older_peer, older_gaps = eligible_measurements(
                            number, peer_accounts, policy, prior
                        )
                        older_comparisons, older_comparison_gaps = compare_measurements(
                            older_subject, older_peer, policy
                        )
                        if older_comparisons:
                            comparisons, peer_gaps, comparison_gaps = (
                                older_comparisons,
                                older_gaps,
                                older_comparison_gaps,
                            )
                            report.gaps.append(
                                f"{number}: no validated benchmark for subject latest period {target}; historical subject period {prior} used explicitly. This does not describe current relative performance."
                            )
                            break
                report.gaps.extend(peer_gaps)
                report.gaps.extend(f"{number}: {g}" for g in comparison_gaps)
                if not comparisons:
                    report.gaps.append(
                        f"{number}: no comparable validated measurements; candidate excluded."
                    )
                    record_decision(
                        report,
                        number,
                        "excluded",
                        "Accounts did not yield compatible validated metrics for the selected periods and scope.",
                    )
                    continue
                admitted = []
                for comparison in comparisons:
                    size_reason = size_compatibility(
                        accounts,
                        peer_accounts,
                        comparison,
                        policy.max_asset_multiple,
                        scope="company" if sector == "bank" else comparison.subject.scope,
                    )
                    if size_reason:
                        report.gaps.append(f"{number}: {size_reason}")
                    else:
                        admitted.append(comparison)
                if not admitted:
                    record_decision(report, number, "excluded", size_reason)
                    continue
                comparisons = admitted
                report.peers.append(identity)
                report.comparisons.extend(comparisons)
                await report_progress(
                    f"{len(report.comparisons)} validated financial comparisons available."
                )
                record_decision(
                    report,
                    number,
                    "included",
                    "Registry, sector accounts, asset-size band, period, scope and calculation checks passed.",
                )
    except TimeoutError:
        report.gaps.append(
            "Peer collection time budget exhausted; completed comparisons preserved."
        )
    except Exception as exc:
        report.gaps.append(
            f"Peer discovery/extraction unavailable ({type(exc).__name__}); completed comparisons preserved."
        )
    report.status = "partial" if report.comparisons else "unavailable"
    if report.discovery:
        for c in report.discovery.candidates:
            if c.status in {"shortlisted", "lead"}:
                c.status = "excluded"
                c.reasons.append(
                    "Not admitted within the bounded accounts/time budget; financial comparability is unverified."
                )
    report.gaps = list(dict.fromkeys(report.gaps))
    return report, guidance


def record_decision(report, number, status, reason):
    if report.discovery:
        for candidate in report.discovery.candidates:
            if candidate.company_number == number:
                candidate.status = status
                candidate.reasons.append(reason)


def size_compatibility(subject_accounts, peer_accounts, comparison, maximum, *, scope=None):
    scope = scope or comparison.subject.scope
    amounts = []
    for accounts, period in [
        (subject_accounts, comparison.subject.period),
        (peer_accounts, comparison.peer.period),
    ]:
        found = set()
        for filing in accounts.get("filings", []):
            if filing.get("period") != str(period) or filing.get("parent_group_disclosure"):
                continue
            try:
                figures = filing["group_figures" if scope == "group" else "figures"]
                fact = FinancialFact.model_validate(figures["total_assets"])
                if fact.scope == scope and fact.period == period and fact.value > 0:
                    found.add(fact.value * fact.scale)
            except (KeyError, ValueError, TypeError):
                pass
        if len(found) != 1:
            return (
                f"Asset-size comparability could not be validated for the selected {scope} periods."
            )
        amounts.append(next(iter(found)))
    if max(amounts) / min(amounts) > maximum:
        return f"{scope.capitalize()} asset sizes differ by more than the runbook's {maximum}× limit; peer excluded."
    return None


def add_peer_evidence(bundle, groups, report):

    groups["peer_report"] = report.model_dump(mode="json")
    groups["peer_comparisons"] = []
    for comparison in report.comparisons:
        append_evidence(
            bundle.evidence,
            claim="peer_comparison",
            source={"url": comparison.peer.sources[0].url, "kind": "companies_house_api"},
            verbatim_excerpt=comparison.peer.sources[0].excerpt,
            structured_fact={"peer_comparison": comparison.model_dump(mode="json")},
            confidence=0.8,
            group=groups["peer_comparisons"],
        )
    bundle.uncertainty.extend(report.gaps)


def render_peer_snapshot(groups):
    from .executive_summary import display_name

    report = groups.get("peer_report")
    lines = ["", "## Financial peer comparison", ""]
    if not report:
        return lines + ["Peer benchmarks were unavailable for this report."]
    for raw in report.get("financial_snapshots", []):
        snapshot = PeerFinancialSnapshot.model_validate(raw)
        facts = {(s.scope, s.field): s for s in snapshot.sources}
        lines += [
            f"**{display_name(snapshot.company_name)} — filed figures at {snapshot.period}**",
            "",
            "Amounts in £m. Group means the consolidation in this filing; figures shown do not establish eligibility for comparison.",
            "",
            "| Figure | Company only | Consolidated group |",
            "| --- | ---: | ---: |",
        ]
        for field in SNAPSHOT_FIELDS:
            cells = []
            for scope in ("company", "group"):
                fact = facts.get((scope, field))
                cells.append(
                    f"{fact.value * fact.scale / 1000000:,.1f} [p. {fact.page}]({fact.url}#page={fact.page})"
                    if fact
                    else "Not validated"
                )
            lines.append(f"| {field.replace('_', ' ').capitalize()} | {' | '.join(cells)} |")
        lines.append("")
    for item in report.get("standalone_measurements", []):
        m = StandaloneMeasurement.model_validate(item)
        if any(
            (
                c["peer"]["company_number"],
                c["peer"]["scope"],
                c["peer"]["period"],
                c["peer"]["metric"],
            )
            == (m.company_number, m.scope, str(m.period), m.metric)
            for c in report.get("comparisons", [])
        ):
            continue
        source = m.sources[0]
        name = display_name(m.company_name) if m.company_name else f"Company {m.company_number}"
        reason = (
            m.withholding_reason
            or "Positive revenue and assets must be validated at the same scope."
        )
        lines.append(
            f"{name} · {m.scope} current ratio **{m.value:.2f}x** at {m.period}. "
            f"[Filed accounts, p. {source.page}]({source.url}) "
            f"Comparison withheld. {reason}"
            + (f" [Accounts note, p. {m.omission_page}]({source.url})" if m.omission_page else "")
        )
    if not report["comparisons"]:
        count = report["candidates_considered"]
        message = (
            "No peer candidates reached the financial comparison stage."
            if count == 0
            else f"The workflow considered {count} candidate(s) and found no compatible financial measurements."
        )
        reasons = report.get("gaps", [])
        if any("Subject lacks validated latest-period" in reason for reason in reasons):
            return lines + [
                f"{count} candidate leads found. Financial comparison withheld because the subject lacks validated inputs at a compatible reporting scope for the required period."
            ]
        if any("Peer collection time budget exhausted" in gap for gap in reasons):
            message = f"Peer collection ran out of time after considering {count} candidates."
            if not report.get("standalone_measurements"):
                message += " No validated figures were available at the deadline."
            return lines + [message]
        if report.get("standalone_measurements"):
            return lines
        return lines + [message] + [display_name(reason) for reason in reasons[-1:]]
    names = {p["company_number"]: display_name(p["company_name"]) for p in report["peers"]}
    lines += ["", "| Metric and scope | Subject | Peer | Difference |", "| --- | --- | --- | --- |"]
    for eid, raw in zip(groups["peer_comparisons"], report["comparisons"], strict=True):
        c = PeerComparison.model_validate(raw)
        a, b = c.subject, c.peer
        lines.append(
            f"| {a.metric.replace('_', ' ')} ({a.scope}, {a.reporting_basis.replace('_', ' ')}) "
            f"| {a.value:.2f}{a.unit} · {a.period} "
            f"| {names.get(b.company_number, b.company_number)} · {b.value:.2f}{b.unit} · {b.period} "
            f"| {c.difference:+.2f} {c.difference_unit.replace('_', ' ')} [{eid}] |"
        )
    for gap in report.get("gaps", []):
        if "turnover-based size matching unavailable" in gap:
            lines += ["", display_name(gap)]
    return lines


def render_peers(groups):
    report = groups.get("peer_report")
    if not report:
        return []
    lines = [
        "",
        "## Peer selection and source evidence",
        f"Coverage: {report['status']}. Sector: {report['sector']}.",
        f"Peer selection: {report['selection_mode']}.",
        "Financial benchmarks only: web business overlap is assessed from quoted pages where available; direct competition and independent ownership remain unverified. No market ranking, market share or credit score is inferred.",
        f"Runbook: {report['runbook_sha256']}; candidates considered: {report['candidates_considered']}.",
    ]
    if report.get("discovery"):
        from .peer_discovery import render_discovery

        lines += render_discovery(report["discovery"])
    for peer in report["peers"]:
        # JSON quoting prevents external names from becoming Markdown headings/links.
        import json

        lines.append(
            f"- Peer: {json.dumps(peer['company_name'])} ({peer['company_number']}); registry: {peer['registry_url']}"
        )
    if not report["comparisons"]:
        lines.append("No compatible peer measurements available; see explicit gaps below.")
    if groups.get("peer_highlights"):
        lines.append(
            "Model-selected comparison highlights: "
            + ", ".join(groups["peer_highlights"])
            + ". All validated comparisons follow."
        )
    for eid, raw in zip(groups["peer_comparisons"], report["comparisons"], strict=True):
        c = PeerComparison.model_validate(raw)
        a, b = c.subject, c.peer
        lines.append(
            f"- {a.metric} ({a.scope}; {a.reporting_basis}): subject {a.value:.2f}{a.unit} at {a.period}; peer {b.company_number} {b.value:.2f}{b.unit} at {b.period}; subject minus peer {c.difference:+.2f} {c.difference_unit.replace('_', ' ')}. Date separation: {c.period_gap_days} days. [{eid}]"
        )
        for label, measurement in (("Subject", a), ("Peer", b)):
            for s in measurement.sources:
                lines.append(
                    f"  - {label} input: {s.field} = {s.value} × {s.scale} {s.unit}; page {s.page}: {s.url}"
                )
    return lines
