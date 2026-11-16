"""Parent-group Pillar 3 evidence for a named subsidiary bank."""

import re
from decimal import Decimal

from .reporting_dates import full_dates

_ROWS = {
    "common equity tier 1 ratio": "cet1",
    "total capital ratio": "total_capital_ratio",
    "liquidity coverage ratio": "lcr",
    "net stable funding ratio": "nsfr",
}


def parent_group_metrics(pages, bank, period):
    opening = " ".join(" ".join(page.split()) for page in pages[:6])
    subject = re.search(
        r"Pillar 3 disclosures on capital and risk management for ([^().]{1,120}?) "
        r"\([^()]{1,120}\) as at ([^.]{1,40})\.",
        opening,
        re.I,
    )
    if not subject or full_dates(subject[2]) != [period]:
        return []
    parent = subject[1].strip()
    if parent.casefold() == bank.casefold():
        return []
    relationship = re.search(
        r"the Group['’]s principal subsidiary is " + re.escape(bank) + r"(?=\s*[(.])",
        opening,
        re.I,
    )
    perimeter = re.search(
        r"This report is published as " + re.escape(parent) + r"\.", opening, re.I
    )
    if not relationship or not perimeter:
        return []
    evidence = f"{subject[0]} {relationship[0]}. {perimeter[0]}"
    rows = {}
    previous_dates = []
    for page_number, page in enumerate(pages, 1):
        lines = [" ".join(line.split()) for line in page.splitlines() if line.strip()]
        headings = [
            line for line in lines if re.fullmatch(r"(?:[\d.]+\s+)?Key metrics", line, re.I)
        ]
        date_lines = [line for line in lines if len(full_dates(line)) >= 2]
        dates = full_dates(date_lines[0]) if len(date_lines) == 1 else []
        continuation = bool(dates and dates == previous_dates and lines[0] == date_lines[0])
        previous_dates = []
        if (
            not (headings or continuation)
            or not dates
            or dates[0] != period
            or dates != sorted(set(dates), reverse=True)
        ):
            continue
        if any(
            re.fullmatch(r"(?:group\s+)?(?:bank|company|solo)(?:\s+group)?", line, re.I)
            for line in lines
        ) or any(
            re.search(r"\b(?:bank|company|solo)\b", line, re.I)
            for line in lines[: lines.index(date_lines[0]) + 1]
        ):
            continue
        previous_dates = dates
        for line in lines[lines.index(date_lines[0]) + 1 :]:
            match = re.fullmatch(r"(.+?) \(%\) ((?:\d+(?:\.\d+)?\s*%\s*)+)", line)
            if not match or (metric := _ROWS.get(match[1].casefold())) is None:
                continue
            values = re.findall(r"(\d+(?:\.\d+)?)\s*%", match[2])
            if len(values) != len(dates):
                continue
            liquidity = metric in {"lcr", "nsfr"}
            average = (
                liquidity
                and any(
                    re.fullmatch(re.escape(match[1]) + r"\(b\)", heading, re.I) for heading in lines
                )
                and any(
                    re.fullmatch(
                        r"\(b\) The LCR and NSFR represent averages over the year\.", note, re.I
                    )
                    for note in lines
                )
            )
            for date, value in zip(dates, values):
                if not 0 <= Decimal(value) <= (10000 if liquidity else 100):
                    continue
                row = dict(
                    metric=metric,
                    period=date,
                    value=value,
                    scale=1,
                    unit="%",
                    scope="group",
                    reporting_entity=parent,
                    related_bank=bank,
                    page=page_number,
                    excerpt=line,
                    scope_excerpt=evidence,
                    header_excerpt=date_lines[0],
                    reporting_basis="average"
                    if average
                    else "unspecified"
                    if liquidity
                    else "point_in_time",
                    averaging_window="year" if average else None,
                )
                rows.setdefault((metric, date), []).append(row)
    return [
        items[0]
        for items in rows.values()
        if len({(r["value"], r["reporting_basis"]) for r in items}) == 1
    ]
