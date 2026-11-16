"""Conservative KM1 table interpretation with explicit issuer and column bindings."""

import re
from decimal import Decimal

from .reporting_dates import MONTH_NUMBERS, full_dates


def _acronym_scope(pages, opening, company_name, period):
    if not pages:
        return None
    cover = [line.strip() for line in pages[0].splitlines() if line.strip()]
    if len(cover) < 2 or cover[0].casefold() != company_name.casefold():
        return None
    title = re.fullmatch(r"Pillar 3 ([A-Z][A-Z0-9]{1,9}) Disclosures (20\d{2})", cover[1])
    if not title or title[2] != period[:4]:
        return None
    alias = re.escape(title[1])
    definition = re.search(
        re.escape(company_name) + r"\s*\([‘'“\"]" + alias + r"[’'”\"]", opening, re.I
    )
    declarations = re.findall(
        r"sets out the Pillar 3 disclosures of (\w+) as at ([^.]+)\.", opening, re.I
    )
    if (
        not definition
        or not declarations
        or any(
            subject.casefold() != alias.casefold() or full_dates(date) != [period]
            for subject, date in declarations
        )
    ):
        return None
    return f"{cover[0]} | {cover[1]} | {definition[0]} | disclosures of {title[1]} as at {declarations[0][1]}"


def _bank_year_columns(pages, period, document_text):
    """Bind adjacent KM1 pages through their repeated bank column header."""
    columns = {}
    previous = None
    for index, page in enumerate(pages):
        lines = [" ".join(line.split()) for line in page.splitlines() if line.strip()]
        caption = re.findall(r"^Bank\na b\n(20\d{2}) (20\d{2})$", "\n".join(lines), re.M)
        start = any(re.fullmatch(r"(?:UK )?KM1\s*[–-]\s*Key Metrics", line, re.I) for line in lines)
        continuation = bool(
            previous
            and lines
            and re.match(r"^(?:UK 11a|12 CET1|17 Liquidity coverage ratio)\b", lines[0], re.I)
        )
        if len(caption) != 1 or not (start or continuation) or "Group" in lines:
            previous = None
            continue
        current, prior = caption[0]
        if (
            current != period[:4]
            or prior >= current
            or (continuation and previous[0] != caption[0])
        ):
            previous = None
            continue
        if start:
            previous = (caption[0], [period, None])
        dates = previous[1]
        columns[index] = (f"Bank | a b | {current} {prior}", dates)
        # A year header alone cannot establish the comparative's month and day.
        # Match both leverage values to an explicitly dated bank narrative.
        leverage = re.search(
            r"^14 Leverage ratio[^\n]*?\(%\) (\d+\.\d+)% (\d+\.\d+)%$", "\n".join(lines), re.M
        )
        if leverage:
            pattern = (
                r"the Bank[’']s leverage ratio (?:decreased|increased) from "
                + re.escape(leverage[2])
                + r"% at (.{1,25}?) to "
                + re.escape(leverage[1])
                + r"% at (\d{1,2} [A-Za-z]+ 20\d{2})\b"
            )
            matches = list(re.finditer(pattern, document_text, re.I))
            if len(matches) == 1:
                earlier, latest = (full_dates(text) for text in matches[0].groups())
                if len(earlier) == 1 and earlier[0][:4] == prior and latest == [period]:
                    dates[1] = earlier[0]
                    for entry, (header, bound_dates) in list(columns.items()):
                        if bound_dates is dates:
                            columns[entry] = (header + " | " + matches[0][0], dates)
    return columns


def km1_metrics(pages, company_name, period):
    opening = " ".join(" ".join(p.split()) for p in pages[:5])
    name = re.escape(company_name)
    # A mention in a subsidiary list is insufficient: the introduction must name
    # the bank as a subject of these disclosures, with an explicit reporting date.
    dual = re.search(
        r"This document comprises .{1,150}? and "
        + name
        + r"[’']s\s*\([“\"]the Bank[”\"]\) Pillar 3 disclosures.{0,100}?as at ([^.]+)",
        opening,
        re.I,
    )
    single = re.search(
        r"This document provides the Pillar 3 disclosures.{0,150}?required of "
        + name
        + r",?\s*(?:trading as .{1,80}? )?as at ([^.]+)",
        opening,
        re.I,
    )
    binding = dual or single
    acronym_scope = None if binding else _acronym_scope(pages, opening, company_name, period)
    if not acronym_scope and (not binding or full_dates(binding[1]) != [period]):
        return []
    document_text = " ".join(" ".join(p.split()) for p in pages) if acronym_scope else ""
    bank_columns = _bank_year_columns(pages, period, document_text) if acronym_scope else {}
    metrics = []
    previous_km1 = False
    for page_number, page in enumerate(pages, 1):
        lines = [" ".join(line.split()) for line in page.splitlines() if line.strip()]
        flat = " ".join(lines)
        km1 = bool(re.search(r"\bKM1\b", flat))
        continuation = previous_km1 and bool(
            re.search(r"^17 Liquidity coverage ratio", page, re.M | re.I)
        )
        previous_km1 = km1
        if acronym_scope and page_number - 1 not in bank_columns:
            continue
        if not (km1 or continuation or acronym_scope):
            continue
        header = flat.split("Available own funds", 1)[0].split("Liquidity Coverage Ratio", 1)[0]
        dates = []
        scope = "bank (regulatory perimeter unspecified)"
        start, count = 0, 1
        if acronym_scope:
            header, dates = bank_columns[page_number - 1]
            count = len(dates)
            scope = "company"
        elif dual:
            # Two explicit column groups, repeated date sequences, and the
            # legal-name-to-Bank binding above are all required. Omit parent data.
            if not re.search(r"\bGroup Bank\b", header):
                continue
            for day, month, year in re.findall(r"(\d{1,2})-\s*([A-Za-z]{3})-(\d{2})\b", header):
                month_number = MONTH_NUMBERS.get(month.lower())
                if month_number:
                    dates.extend(full_dates(f"{day}/{month_number}/20{year}"))
            if not dates or len(dates) % 2:
                continue
            count = len(dates)
            start = count // 2
            if (
                dates[:start] != dates[start:]
                or dates[start] != period
                or len(set(dates[:start])) != start
            ):
                continue
            scope = "company"
        else:
            # A sole year column is bound only by the explicit as-at statement.
            years = re.findall(r"^20\d{2}$", "\n".join(lines), re.M)
            if years != [period[:4]]:
                continue
            dates = [period]
        patterns = {
            "cet1": r"5 Common Equity Tier 1(?: \(CET1\))? ratio",
            "total_capital_ratio": r"7 Total capital ratio",
            "lcr": r"17 Liquidity coverage ratio",
            "nsfr": r"20 (?:NSFR|Net stable funding) ratio",
        }
        for line in lines:
            for metric, pattern in patterns.items():
                row = re.fullmatch(pattern + r" \(%\)\s+(.+)", line, re.I)
                if not row or not re.fullmatch(
                    r"\d+(?:\.\d+)?\s*%?(?:\s+\d+(?:\.\d+)?\s*%?)*", row[1]
                ):
                    continue
                values = re.findall(r"\d+(?:\.\d+)?", row[1])
                if len(values) != count:
                    continue
                if acronym_scope and not re.fullmatch(
                    r"\d+(?:\.\d+)?%(?: \d+(?:\.\d+)?%)*", row[1]
                ):
                    continue
                basis, window = "point_in_time", None
                if metric in {"lcr", "nsfr"}:
                    basis = "unspecified"
                    title = (
                        "Liquidity Coverage Ratio"
                        if metric == "lcr"
                        else "Net Stable Funding Ratio"
                    )
                    foot = re.search(title + r"\s+([¹²³⁴⁵⁶⁷⁸⁹])", flat, re.I)
                    if foot:
                        number = str("¹²³⁴⁵⁶⁷⁸⁹".index(foot[1]) + 1)
                        note = re.search(
                            r"\b"
                            + number
                            + r" Figures presented are for the (12 month|4 quarter) average to the period end\.",
                            flat,
                            re.I,
                        )
                        if note:
                            basis, window = "average", note[1].lower().replace(" ", "-")
                for value, date in zip(values[start:], dates[start:]):
                    if not date or not 0 <= Decimal(value) <= (
                        10000 if metric in {"lcr", "nsfr"} else 100
                    ):
                        continue
                    row_basis, row_window = basis, window
                    if acronym_scope and metric == "lcr":
                        note = re.search(
                            r"the Bank[’']s 12-month average LCR for (\d{1,2} [A-Za-z]+ 20\d{2}) was "
                            + re.escape(value)
                            + r"%",
                            document_text,
                            re.I,
                        )
                        if note and full_dates(note[1]) == [date]:
                            row_basis, row_window = "average", "12-month"
                    metrics.append(
                        {
                            "metric": metric,
                            "scope": scope,
                            "period": date,
                            "value": value,
                            "scale": 1,
                            "unit": "%",
                            "page": page_number,
                            "reporting_basis": row_basis,
                            "averaging_window": row_window,
                            "header_excerpt": header,
                            "excerpt": line,
                            "scope_excerpt": acronym_scope or binding[0],
                            "basis": "Issuer-published KM1 table; literal PDF text. "
                            + (
                                "Averaging basis not specified. "
                                if row_basis == "unspecified"
                                else ""
                            )
                            + (
                                note[0] + ". "
                                if acronym_scope
                                and metric == "lcr"
                                and row_basis == "average"
                                and note
                                else ""
                            )
                            + "No independent compliance assessment.",
                        }
                    )
    grouped = {}
    for metric in metrics:
        grouped.setdefault((metric["metric"], metric["scope"], metric["period"]), []).append(metric)
    return [
        rows[0]
        for rows in grouped.values()
        if len({(r["value"], r["reporting_basis"], r["averaging_window"]) for r in rows}) == 1
    ]
