"""Explicit source dates. Numeric dates use UK day/month/year or ISO year-month-day."""

import calendar
import re
from datetime import date

MONTH_NUMBERS = {
    name.lower(): i
    for i in range(1, 13)
    for name in (calendar.month_name[i], calendar.month_abbr[i])
}
MONTH_NUMBERS["sept"] = 9
MONTH_PATTERN = "(?:" + "|".join(sorted(MONTH_NUMBERS, key=len, reverse=True)) + ")"
DATE_PATTERN = re.compile(
    r"(?<![\w/.-])(?:"
    r"(?P<iy>20\d{2})\s*-\s*(?P<im>\d{1,2})\s*-\s*(?P<id>\d{1,2})"
    r"|(?P<d>\d{1,2})\s*(?P<sep>[/.-])\s*(?P<m>\d{1,2})\s*(?P=sep)\s*(?P<y>20\d{2})"
    r"|(?P<wd>\d{1,2})\s+(?P<month>" + MONTH_PATTERN + r")\.?\s+(?P<wy>20\d{2})"
    r")(?![\w/.-])",
    re.I,
)


def date_matches(text):
    for match in DATE_PATTERN.finditer(text):
        g = match.groupdict()
        try:
            if g["iy"]:
                value = date(int(g["iy"]), int(g["im"]), int(g["id"]))
            elif g["y"]:
                value = date(int(g["y"]), int(g["m"]), int(g["d"]))
            else:
                value = date(int(g["wy"]), MONTH_NUMBERS[g["month"].lower()], int(g["wd"]))
        except ValueError:
            continue
        yield match, value.isoformat()


def full_dates(text):
    return [value for _, value in date_matches(text)]


def standalone_date(text):
    text = text.strip()
    return next(
        (value for m, value in date_matches(text) if m.start() == 0 and m.end() == len(text)), None
    )


def labelled_period_dates(text):
    """Cover filing/receipt stamps do not establish the accounts period."""
    return [
        value
        for m, value in date_matches(text)
        if re.search(
            r"(?:year|period)\s+ended\s*:?\s*$|(?:as\s+at|to)\s*:?\s*$",
            text[max(0, m.start() - 45) : m.start()],
            re.I,
        )
    ]


def explicit_period_duration(text, period):
    """Inclusive reporting range; never derive duration from filing/receipt dates."""
    dates = list(date_matches(text))
    for (first, start), (last, end) in zip(dates, dates[1:]):
        prefix = text[max(0, first.start() - 45) : first.start()]
        between = text[first.end() : last.start()]
        if (
            end != period
            or not re.search(r"(?:period|year)\s+from\s*$", prefix, re.I)
            or not re.fullmatch(r"\s+to\s+", between, re.I)
        ):
            continue
        days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        if 1 <= days <= 731:
            return {
                "period_start": start,
                "period_days": days,
                "period_basis_excerpt": text[
                    max(0, first.start() - len(prefix)) : last.end()
                ].strip(),
            }
    return {}


def statement_period_durations(pages):
    """Match printed week counts to dated statement columns by horizontal alignment."""
    result = {}
    conflicts = set()
    for page in pages:
        boxes = page.get("boxes", [])
        headers = [
            (b, re.search(r"\b(\d{1,2})\s+weeks?\b", b["text"], re.I))
            for b in boxes
            if b.get("score", 1) >= 0.94
        ]
        headers = [(b, m) for b, m in headers if m and 1 <= int(m[1]) <= 53]

        def centre(box):
            return sum(p[0] for p in box["box"]) / 4

        for header, match in headers:
            top = min(p[1] for p in header["box"])
            cells = [
                b
                for b in boxes
                if top <= min(p[1] for p in b["box"]) <= top + 150
                and abs(centre(b) - centre(header)) <= 90
                and all(
                    abs(centre(b) - centre(header)) < abs(centre(b) - centre(other))
                    for other, _ in headers
                    if other is not header
                )
            ]
            text = " ".join(
                b["text"] for b in sorted(cells, key=lambda b: min(p[1] for p in b["box"]))
            )
            dates = set(full_dates(text))
            if len(dates) != 1:
                continue
            period = dates.pop()
            days = int(match[1]) * 7
            if period in result and result[period]["period_days"] != days:
                conflicts.add(period)
            result[period] = {
                "period_days": days,
                "period_basis_excerpt": text,
                "period_basis_page": page["page"],
            }
    return {p: v for p, v in result.items() if p not in conflicts}
