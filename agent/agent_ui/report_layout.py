"""Presentation of validated report text, including previously saved reports."""

import json
import re
from decimal import Decimal, InvalidOperation

FACT = re.compile(r"^- ([\w -]+): (.+) \[(ev_\d+)\]$")
REGISTRY = {"Registry profile", "Competition (Structured)", "Company Quality (Structured)"}


def readable(value):
    if isinstance(value, dict):
        return "; ".join(f"{k.replace('_', ' ')}: {readable(v)}" for k, v in value.items())
    if isinstance(value, list):
        return ", ".join(map(readable, value))
    if value is None:
        return "Not supplied"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def cell(value):
    # A source string cannot insert a column, heading, or apparent evidence reference.
    return " ".join(readable(value).split()).replace("|", "¦").replace("[ev_", "[source ")


def evidence_row(section, label, value):
    if section in REGISTRY:
        return ("Registry field", "Reported value", "Evidence"), (label.capitalize(), value)
    if not isinstance(value, dict):
        return None
    if section == "Filed financial figures":
        if label == "accounts filing":
            return ("Period ended", "Scope", "Filed", "Figures extracted", "Evidence"), (
                value.get("period_ended"),
                value.get("scope"),
                value.get("filed"),
                value.get("extracted_figures"),
            )
        if {"value", "scale", "currency", "period", "scope", "page"} <= value.keys():
            try:
                amount = Decimal(str(value["value"])) * int(value["scale"])
            except (ValueError, TypeError, InvalidOperation):
                return None
            return ("Measure", "Period and scope", "Amount", "Source"), (
                label.capitalize(),
                f"{value['period']} · {value['scope']}",
                f"{value['currency']} {amount:,f}",
            )
    if section == "Accounts notes and management explanation":
        if {
            "current",
            "previous",
            "currency",
            "scale",
            "period",
            "prior_period",
            "scope",
        } <= value.keys():
            unit = f"{value['currency']} × {value['scale']}"
            return ("Note and scope", "Previous period", "Latest period", "Source"), (
                f"{label.removeprefix('note ').capitalize()} · {value['scope']}",
                f"{value['prior_period']} · {value['previous']} ({unit})",
                f"{value['period']} · {value['current']} ({unit})",
            )
        if (
            label == "banking regulatory metric"
            and {"metric", "period", "scope", "value", "unit", "scale"} <= value.keys()
        ):
            return ("Measure", "Period and scope", "Published value", "Source"), (
                str(value["metric"]).replace("_", " ").upper(),
                f"{value['period']} · {value['scope']}",
                f"{value['value']} {value['unit']} (scale {value['scale']}) · "
                + " ".join(
                    str(v).replace("_", " ")
                    for v in (value.get("averaging_window"), value.get("reporting_basis"))
                    if v
                ),
            )
        if value.get("excerpt") and value.get("topic"):
            return ("Disclosure", "Period and scope", "Filing excerpt", "Source"), (
                str(value["topic"]).replace("_", " "),
                f"{value.get('period', '')} · {value.get('scope', '')}",
                value["excerpt"],
            )
    return None


def layout_report(text):
    """Group adjacent facts with the same schema; leave unrecognised content intact."""
    section, header = "", None
    out = []
    for line in text.splitlines():
        if line.startswith(("# ", "## ", "### ")):
            section = line.lstrip("# ")
        match = FACT.fullmatch(line)
        row = None
        if match and (
            section in REGISTRY
            or section in {"Filed financial figures", "Accounts notes and management explanation"}
        ):
            label, raw, eid = match.groups()
            try:
                value = json.loads(raw)
                row = evidence_row(section, label, value)
            except (ValueError, TypeError):
                pass
        if row is None:
            header = None
            out.append(line)
            continue
        columns, values = row
        if columns != header:
            out.extend(
                [
                    "",
                    "| " + " | ".join(columns) + " |",
                    "| " + " | ".join("---" for _ in columns) + " |",
                ]
            )
            header = columns
        page = value.get("page") if isinstance(value, dict) and columns[-1] == "Source" else None
        source = (f"p. {cell(page)} " if page else "") + f"[{eid}]"
        out.append("| " + " | ".join([*(cell(v) for v in values), source]) + " |")
    return "\n".join(out)
