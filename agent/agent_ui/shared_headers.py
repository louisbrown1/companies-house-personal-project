"""Explicit shared GBP units with two/four dated columns and labelled scope bands."""

import re

from .scoped_accounts import clean, right


def bank_scope_columns(boxes, heading_y):
    """Read paired year columns under Group and Bank bands, with a unit per column."""
    headers = [b for b in boxes if heading_y < b["box"][0][1] < heading_y + 210]
    names = {"the group": "group", "group": "group", "the bank": "company", "bank": "company"}
    bands = sorted([b for b in headers if clean(b["text"]) in names], key=right)
    if not any(names[clean(b["text"])] == "company" for b in bands) or (
        len(bands) == 1
        and sum(bool(re.fullmatch(r"20\d{2}", b["text"].strip())) for b in headers) <= 2
    ):
        return None  # A different header layout.
    if len(bands) != 2 or {names[clean(b["text"])] for b in bands} != {"group", "company"}:
        return []
    if (
        any(b["score"] < 0.96 for b in bands)
        or abs(bands[0]["box"][0][1] - bands[1]["box"][0][1]) > 12
    ):
        return []
    band_y = max(b["box"][0][1] for b in bands)
    years = sorted(
        [
            b
            for b in headers
            if band_y < b["box"][0][1] < band_y + 45
            and re.fullmatch(r"20\d{2}", b["text"].strip())
            and b["score"] >= 0.96
        ],
        key=right,
    )
    if (
        len(years) != 4
        or max(b["box"][0][1] for b in years) - min(b["box"][0][1] for b in years) > 12
    ):
        return []
    year_text = [b["text"].strip() for b in years]
    if year_text[:2] != year_text[2:] or year_text[0] == year_text[1]:
        return []
    dates = {
        (int(d), m.lower())
        for b in headers
        if b["box"][0][1] < band_y and b["score"] >= 0.96
        for d, m in re.findall(
            r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December)\b",
            b["text"],
            re.I,
        )
    }
    spacing = min(right(b) - right(a) for a, b in zip(years, years[1:]))
    if len(dates) != 1 or spacing < 50:
        return []
    tolerance = min(28, spacing * 0.35)
    columns = []
    for i, year in enumerate(years):
        band = bands[i // 2]
        centre = (band["box"][0][0] + right(band)) / 2
        first, second = years[:2] if i < 2 else years[2:]
        if not first["box"][0][0] <= centre <= right(second):
            return []
        units = [
            b
            for b in headers
            if year["box"][0][1] + 6 < b["box"][0][1] <= year["box"][0][1] + 32
            and abs(right(b) - right(year)) < tolerance
        ]
        unit = units[0] if len(units) == 1 else None
        match = (
            re.fullmatch(r"(?:£|GBP)['’]?(000|m)", unit["text"].strip(), re.I)
            if unit and unit["score"] >= 0.96
            else None
        )
        columns.append(
            {
                "x": right(year),
                "year": year_text[i],
                "day_month": next(iter(dates)),
                "scope": names[clean(band["text"])],
                "scale": (1000000 if match[1].lower() == "m" else 1000) if match else None,
                "y": max(p[1] for p in (unit or year)["box"]),
                "tolerance": tolerance,
            }
        )
    return columns


def shared_column_headers(boxes, heading_y):
    headers = [b for b in boxes if heading_y + 20 < b["box"][0][1] < heading_y + 210]
    units = [
        b
        for b in headers
        if re.fullmatch(r"(?:£|GBP)['’]?(?:000|m)", b["text"].replace(" ", ""), re.I)
    ]
    if len(units) != 1:
        return []
    unit = units[0]
    years = []
    for b in headers:
        if abs(b["box"][0][1] - unit["box"][0][1]) > 22 or b["score"] < 0.96:
            continue
        match = re.fullmatch(r"(?:(\d{1,2})\s+(\w+)\s+)?(20\d{2})\*?", b["text"].strip())
        if match:
            years.append((b, match))
    years.sort(key=lambda pair: right(pair[0]))
    if len(years) not in (2, 4):
        return []
    shared_dates = re.findall(
        r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December)\b",
        " ".join(b["text"] for b in headers),
        re.I,
    )
    dates = {(int(d), m.lower()) for d, m in shared_dates}
    if len(dates) != 1:
        return []
    scopes = sorted(
        [b for b in headers if clean(b["text"]) in ("group", "company") and b["score"] >= 0.96],
        key=right,
    )
    if len(scopes) > 2 or (
        len(scopes) == 2
        and (len(years) != 4 or {clean(b["text"]) for b in scopes} != {"group", "company"})
    ):
        return []
    if len(years) == 4 and len(scopes) != 2:
        return []
    if len(scopes) == 2:
        for i, s in enumerate(scopes):
            centre = (s["box"][0][0] + right(s)) / 2
            pair = years[2 * i : 2 * i + 2]
            if not pair[0][0]["box"][0][0] - 50 < centre < right(pair[1][0]) + 50:
                return []
    spacing = min(right(years[i + 1][0]) - right(years[i][0]) for i in range(len(years) - 1))
    if spacing < 50:
        return []
    return [
        {
            "x": right(b),
            "year": m.group(3),
            "day_month": next(iter(dates)),
            "scope": clean(scopes[i // 2]["text"])
            if len(scopes) == 2
            else clean(scopes[0]["text"])
            if scopes
            else None,
            "scale": 1000000 if unit["text"].lower().endswith("m") else 1000,
            "y": max(max(p[1] for p in b["box"]), max(p[1] for p in unit["box"])),
            "tolerance": min(28, spacing * 0.35),
        }
        for i, (b, m) in enumerate(years)
    ]
