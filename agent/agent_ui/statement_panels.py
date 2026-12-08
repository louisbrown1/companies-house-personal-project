"""Separate side-by-side statement panels using repeated dated column headers."""

import re
from statistics import median

from .document_discovery import left, right, top
from .figure_extraction import normalise, number, rows_from_boxes


def statement_panels(page):
    boxes = page["boxes"]
    titles = [
        b
        for b in boxes
        if re.fullmatch(
            r"(?:(?:company|group|consolidated) )?(?:statement of financial position|balance sheet)",
            normalise(b["text"]),
        )
    ]
    if len(titles) != 1:
        return [page]
    title = titles[0]
    years = [
        b
        for b in boxes
        if top(title) < top(b) < top(title) + 350
        and re.fullmatch(r"20\d{2}", b["text"].strip())
        and b.get("score", 1) >= 0.9
    ]
    if len(years) < 4 or not any(sum(y["text"] == b["text"] for y in years) >= 2 for b in years):
        return [page]
    years.sort(key=right)
    gaps = [left(b) - right(a) for a, b in zip(years, years[1:])]
    if len(gaps) < 3:
        return [page]
    index = max(range(len(gaps)), key=gaps.__getitem__)
    ordinary = [g for i, g in enumerate(gaps) if i != index and g > 0]
    if not ordinary or gaps[index] < max(100, median(ordinary) * 2.5):
        return [page]
    a, b = years[index : index + 2]
    labels = [
        x
        for x in boxes
        if top(x) > max(top(y) for y in years)
        and left(x) > right(a) + 5
        and right(x) < left(b) - 10
        and re.search(r"[A-Za-z]{3}", x["text"])
    ]
    if not labels:
        return [page]
    boundary = (right(a) + min(left(x) for x in labels)) / 2
    result = []
    for panel in range(2):
        selected = [
            {**box, "source_index": i}
            for i, box in enumerate(boxes)
            if box is title or (right(box) <= boundary if panel == 0 else left(box) >= boundary)
        ]
        result.append({**page, "boxes": selected, "panel_id": f"p{page['page']}panel{panel}"})
    return result


def reconcile_panel_subtotals(tables):
    """Require a printed current subtotal plus same-date/scope/unit sibling and total."""
    records = []
    for table in tables:
        if not table.get("panel_block"):
            continue
        columns = []
        for col in table["columns"]:
            scopes = {s["scope"] for s in col["scopes"]}
            scales = {u["scale"] for u in col["units"]}
            if len(col["periods"]) == len(scopes) == len(scales) == 1:
                columns.append(
                    (
                        col,
                        (table["page"], col["periods"][0], next(iter(scopes)), next(iter(scales))),
                    )
                )

        def add(field, cells, heading, row_id):
            for col, signature in columns:
                hits = [
                    c
                    for c in cells
                    if abs(right(c) - col["x"]) <= col["tolerance"] and c.get("score", 1) >= 0.96
                ]
                if len(hits) != 1:
                    continue
                try:
                    amount = number(hits[0]["text"])
                except ValueError:
                    continue
                records.append(
                    {
                        "field": field,
                        "signature": signature,
                        "value": amount,
                        "cell": hits[0],
                        "col": col["id"],
                        "heading": heading,
                        "row_id": row_id,
                        "table": table,
                    }
                )

        active = None
        for i, row in enumerate(rows_from_boxes(table["panel_block"])):
            label = normalise(
                " ".join(c["text"] for c in row["cells"] if re.search(r"[A-Za-z]{3}", c["text"]))
            )
            if label in {
                "current assets",
                "non current assets",
                "current liabilities",
                "non current liabilities",
            }:
                active = (
                    label,
                    next(c for c in row["cells"] if re.search(r"[A-Za-z]{3}", c["text"])),
                )
            numeric = []
            for cell in row["cells"]:
                try:
                    number(cell["text"])
                    numeric.append(cell)
                except ValueError:
                    pass
            if active and len(numeric) == len(row["cells"]) and numeric:
                add(active[0], numeric, active[1], f"{table['id']}subtotal{i}")
                active = None
            if label in {"total assets", "total liabilities"}:
                add(label, numeric, row["cells"][0], f"{table['id']}total{i}")
                active = None
    for record in records:
        if record["field"] not in {"current assets", "current liabilities"}:
            continue
        sibling = [
            r
            for r in records
            if r["signature"] == record["signature"] and r["field"] == "non " + record["field"]
        ]
        totals = [
            r
            for r in records
            if r["signature"] == record["signature"]
            and r["field"] == "total " + record["field"].split()[-1]
        ]
        if (
            len(sibling) != 1
            or len(totals) != 1
            or record["value"] + sibling[0]["value"] != totals[0]["value"]
        ):
            continue
        if min(record["value"], sibling[0]["value"], totals[0]["value"]) < 0:
            continue
        subtotal = {
            "id": record["row_id"] + record["col"],
            "label": "Total " + record["field"],
            "labels": [record["heading"]],
            "cells": {record["col"]: record["cell"]},
            "source_section": record["field"],
            "metric": record["field"].replace(" ", "_"),
            "detail_count": 0,
            "reconciliation_ids": [sibling[0]["cell"]["id"], totals[0]["cell"]["id"]],
        }
        record["table"].setdefault("subtotals", []).append(subtotal)
    for table in tables:
        table.pop("panel_block", None)
