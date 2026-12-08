"""Extract standalone-company figures from parsed, two-column statements."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

STATEMENT = re.compile(
    r"(statement (?:of|af) (?:total comprehensive income|comprehensive income|financial position|cash\s*flows)|balance sheet|profit and loss account)",
    re.I,
)
LABELS = {
    "revenue": "revenue",
    "turnover": "revenue",
    "operating profit": "operating_profit",
    "operating loss": "operating_loss",
    "profit before tax": "profit_before_tax",
    "profit for the period": "profit_after_tax",
    "profit for the year": "profit_after_tax",
    "cash and cash equivalents": "cash",
    "total assets": "total_assets",
    "total liabilities": "total_liabilities",
    "net cash flows from operating activities": "operating_cash_flow",
    "net cash generated from operating activities": "operating_cash_flow",
}
CORE_METRICS = set(LABELS.values()) - {"operating_loss"}
LABELS.update(
    {
        "cost of sales": "cost_of_sales",
        "gross profit": "gross_profit",
        "administrative expenses": "administrative_expenses",
        "finance costs in relation to right of use assets": "lease_interest_expense",
        "repayment of the principal in relation to lease liabilities": "lease_principal_paid",
        "payment of interest in relation to lease liabilities": "lease_interest_paid",
        "dividends paid": "dividends_paid",
        "net funds received in respect of intragroup investing activities": "intragroup_investing_cash_flow",
        "net funds received paid in respect of intragroup investing activities": "intragroup_investing_cash_flow",
        "net funds paid received in respect of intragroup financing": "intragroup_financing_cash_flow",
        "net funds received paid in respect of intragroup financing activities": "intragroup_financing_cash_flow",
    }
)


def rows_from_boxes(boxes):
    """Retain row alignment; plain OCR token order loses the table columns."""
    rows = []
    for box in sorted(boxes, key=lambda b: sum(p[1] for p in b["box"]) / 4):
        y = sum(p[1] for p in box["box"]) / 4
        height = max(p[1] for p in box["box"]) - min(p[1] for p in box["box"])
        if not rows or abs(rows[-1]["y"] - y) > max(7, height * 0.55):
            rows.append({"y": y, "cells": []})
        rows[-1]["cells"].append(box)
    for row in rows:
        row["cells"].sort(key=lambda b: b["box"][0][0])
    return rows


def normalise(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("'", "").replace("’", "")).strip()


def number(text):
    value = text.strip().replace(",", "").replace(" ", "")
    if value in ("-", "–", "—"):
        return Decimal(0)
    if not re.fullmatch(r"(?:-?\d+(?:\.\d+)?|\(\d+(?:\.\d+)?\))", value):
        raise ValueError("Unrecognised financial value")
    return Decimal("-" + value[1:-1] if value.startswith("(") else value)


def unresolved_extraction_gaps(gaps, figures):
    """Remove provisional whole-page failures only after validated recovery there."""
    recovered = {f.get("page") for f in figures.values()}
    result = []
    for gap in gaps:
        match = re.match(
            r"Page (\d+): (?:entity scope unsupported or ambiguous|accounting date could not be confirmed|monetary scale unclear); figures withheld\.",
            gap,
        )
        if match and int(match[1]) in recovered:
            continue
        if figures and gap.startswith("No supported financial table could be extracted."):
            continue
        result.append(gap)
    return result


def supports_company_scope(statement_heading, company_name):
    """Require the company name and reject group or consolidated headings."""
    return not re.search(r"\b(group|consolidated)\b", statement_heading, re.I) and normalise(
        company_name
    ) in normalise(statement_heading)


def extract_figures(document, period, company_name, column=0):
    """Return figures, coverage gaps and conflict keys from parsed statement pages."""
    figures, gaps, conflicts, conflict_keys = {}, [], set(), []
    for page in document["pages"]:
        boxes = page["boxes"]
        header = [b for b in boxes if b["box"][0][1] < 240]
        text = " ".join(b["text"] for b in header)
        if not STATEMENT.search(text) or "contents" in text.lower():
            continue
        if not supports_company_scope(text, company_name):
            gaps.append(
                f"Page {page['page']}: entity scope unsupported or ambiguous; figures withheld."
            )
            continue
        rows = rows_from_boxes(boxes)
        year_rows = [
            r
            for r in rows
            if r["y"] < 500 and any(b["text"].strip() == period[:4] for b in r["cells"])
        ]
        if not year_rows:
            continue
        yr = year_rows[0]
        years = [b for b in yr["cells"] if re.fullmatch(r"20\d{2}", b["text"].strip())]
        if len(years) != 2 or years[column]["text"].strip() != period[:4]:
            gaps.append(f"Page {page['page']}: unsupported year columns.")
            continue
        x = sum(p[0] for p in years[column]["box"]) / 4
        label_boundary = sum(p[0] for p in years[0]["box"]) / 4 - 220
        date_parts = "".join(
            b["text"]
            for r in rows
            if yr["y"] - 48 < r["y"] < yr["y"]
            for b in r["cells"]
            if abs(sum(p[0] for p in b["box"]) / 4 - x) < 80
        )
        expected = date.fromisoformat(period)
        if normalise(f"{expected.day} {expected:%B}").replace(" ", "") not in normalise(
            date_parts
        ).replace(" ", ""):
            gaps.append(
                f"Page {page['page']}: accounting date could not be confirmed; figures withheld."
            )
            continue
        units = [
            b["text"]
            for r in rows
            if yr["y"] < r["y"] < yr["y"] + 45
            for b in r["cells"]
            if abs(sum(p[0] for p in b["box"]) / 4 - x) < 65
        ]
        unit = " ".join(units).lower().replace(" ", "")
        scale = (
            1000000
            if re.search(r"(?:['’]?m|million)$", unit)
            else 1000
            if ("000" in unit or "thousand" in unit)
            else None
        )
        currency = "GBP" if "£" in unit or "gbp" in unit else "EUR" if "€" in unit else None
        if scale is None:
            gaps.append(f"Page {page['page']}: monetary scale unclear; figures withheld.")
            continue
        if currency is None:
            gaps.append(
                f"Page {page['page']}: currency symbol not reliably recognised by OCR; values retain the printed scale only."
            )
        section = None
        section_label = ""
        for row in rows:
            cells = row["cells"]
            label_cells = [b for b in cells if b["box"][0][0] < label_boundary]
            label = normalise(" ".join(b["text"] for b in label_cells))
            candidates = [b for b in cells if abs(sum(p[0] for p in b["box"]) / 4 - x) < 65]
            if label in (
                "current assets",
                "current liabilities",
                "non current assets",
                "non current liabilities",
                "equity",
            ):
                section = label
                section_label = (
                    " ".join(b["text"] for b in label_cells)
                    if all(b["score"] >= 0.94 for b in label_cells)
                    else ""
                )
            metric = LABELS.get(label)
            if label == "lease liabilities" and section in (
                "current liabilities",
                "non current liabilities",
            ):
                metric = section.replace(" ", "_") + "_leases"
            if not label and section in ("current assets", "current liabilities"):
                metric = section.replace(" ", "_")
            if (
                metric is None
                or metric in conflicts
                or len(candidates) != 1
                or candidates[0]["score"] < 0.96
            ):
                continue
            if any(b["score"] < 0.94 for b in label_cells):
                continue
            try:
                value = number(candidates[0]["text"])
            except (ValueError, InvalidOperation):
                continue
            fact = {
                "value": str(value),
                "scale": scale,
                "currency": currency,
                "period": period,
                "scope": "company",
                "page": page["page"],
                "excerpt": " | ".join(b["text"] for b in cells),
                "method": "OCR; source review required",
            }
            if metric == "current_liabilities" and section_label:
                fact.update(source_label=section_label, source_text=candidates[0]["text"])
            if metric in figures and figures[metric]["value"] != fact["value"]:
                figures.pop(metric)
                conflicts.add(metric)
                conflict_keys.append(["company", period, metric])
                gaps.append(f"{metric}: conflicting values withheld.")
            else:
                figures[metric] = fact
    if not figures:
        gaps.append(
            "No supported financial table could be extracted. No financial conclusion inferred."
        )
    else:
        missing = sorted(CORE_METRICS - set(figures))
        if missing:
            gaps.append(
                "Unavailable or unrecognised figures: "
                + ", ".join(missing)
                + ". These are not treated as zero."
            )
    return figures, list(dict.fromkeys(gaps)), conflict_keys
