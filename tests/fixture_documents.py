"""Shared test builders; each call returns fresh mutable evidence."""

import json
from pathlib import Path

from agent_ui.accounts_notes import extract_notes
from agent_ui.document_context import bind_document


def accounts_box(text, x, y, score=1):
    return {
        "text": text,
        "score": score,
        "box": [[x, y], [x + 40, y], [x + 40, y + 20], [x, y + 20]],
    }


def accounts_document():
    boxes = [
        accounts_box("Example Limited", 140, 80),
        accounts_box("Statement of Comprehensive Income", 140, 180),
        accounts_box("28 March", 800, 260),
        accounts_box("29 March", 980, 260),
        accounts_box("2026", 815, 285),
        accounts_box("2025", 985, 285),
        accounts_box("£'m", 815, 310),
        accounts_box("£'m", 985, 310),
        accounts_box("Revenue", 140, 355),
        accounts_box("2", 650, 355),
        accounts_box("4,624", 815, 355),
        accounts_box("4,489", 985, 355),
        accounts_box("Operating profit", 140, 400),
        accounts_box("327", 815, 400),
        accounts_box("492", 985, 400),
    ]
    return {"pages": [{"page": 56, "boxes": boxes}]}


def note_document(rows):
    boxes = [
        accounts_box("Example Limited", 140, 80),
        accounts_box("Notes to the financial statements", 140, 140),
    ]
    for index, row in enumerate(rows):
        for x, text in row:
            boxes.append(accounts_box(text, x, 220 + index * 30))
    return {"notes_start": 10, "pages": [{"page": 12, "boxes": boxes}]}


def extract_notes_fixture(document):
    return extract_notes(document, "2026-03-28", "2025-03-29", "EXAMPLE LIMITED")


def maturity_document(total):
    return note_document(
        [
            [(140, "The following table shows the liquidity risk maturity of the debt:")],
            [
                (
                    140,
                    "Within 1 year Between 1 and 2 years Between 2 and 5 years More than 5 years Total",
                )
            ],
            [(600, "£'m")],
            [(140, "28 March 2026")],
            [
                (140, "Lease liabilities"),
                (600, "219"),
                (700, "212"),
                (800, "506"),
                (900, "492"),
                (1000, str(total)),
            ],
        ]
    )


def cell(text, x, y, width=40, score=1):
    return {
        "text": text,
        "score": score,
        "box": [[x, y], [x + width, y], [x + width, y + 14], [x, y + 14]],
    }


def table_document(complex=False):
    boxes = [cell("Consolidated income statement", 20, 30, 300)]
    columns = (
        [(300, "2026"), (400, "2025")]
        if not complex
        else [
            (300, "2026"),
            (400, "2026"),
            (500, "2026"),
            (600, "2025"),
            (700, "2025"),
            (800, "2025"),
        ]
    )
    for i, (x, year) in enumerate(columns):
        boxes += [cell(year, x, 75), cell("GBP000", x, 120)]
        if complex:
            boxes.append(
                cell(["Excluding exceptional", "Exceptional", "Total"][i % 3], x - 30, 98, 70)
            )
    for ri, label in enumerate(
        ["Revenue", "Profit before income tax", "Profit for the financial year"]
    ):
        boxes.append(cell(label, 20, 160 + ri * 30, 250))
        for i, (x, _) in enumerate(columns):
            boxes.append(cell(str(1000 + 100 * ri + i), x, 160 + ri * 30))
    return {
        "sha256": "synthetic",
        "page_count": 1,
        "statement_pages": [1],
        "identity": {"verified": True, "company_name": "Example Limited", "period": "2026-06-30"},
        "pages": [{"page": 1, "boxes": boxes}],
    }


def discovery_box(text, x=40, y=50, width=200):
    return {
        "text": text,
        "score": 1,
        "box": [[x, y], [x + width, y], [x + width, y + 15], [x, y + 15]],
    }


def identity_document(number="140269"):
    return {
        "page_count": 40,
        "statement_pages": [20],
        "pages": [
            {
                "page": 1,
                "boxes": [
                    discovery_box("Example Trading", y=40),
                    discovery_box("Limited", y=65),
                    discovery_box("Company registration number " + number, y=110),
                    discovery_box("Report and Accounts 2026", y=160),
                ],
            },
            {
                "page": 20,
                "boxes": [
                    discovery_box("Company income statement", y=50),
                    discovery_box("Year ended 31 March", y=100),
                    discovery_box("2026", 300, 130, 40),
                    discovery_box("2025", 400, 129, 40),
                    discovery_box("GBP000", 300, 160, 40),
                ],
            },
        ],
    }


def bind_identity(d, period="2026-03-31"):
    return bind_document(d, "EXAMPLE TRADING LIMITED", "00140269", period)["identity"]


def investec_document():
    raw = json.loads((Path(__file__).parent / "fixtures/investec_statements_2026.json").read_text())
    return bind_document(raw, "INVESTEC BANK PLC", "00489604", "2026-03-31")


def bank_notes_document(page=None):
    doc = json.loads((Path(__file__).parent / "fixtures/chetwood_banking_notes.json").read_text())
    if page:
        doc["pages"] = [p for p in doc["pages"] if p["page"] == page]
    return doc


def business_profile_document(text, verified=True, score=1):
    return {
        "sha256": "a" * 64,
        "identity": {
            "verified": verified,
            "company_name": "Example Limited",
            "company_number": "12345678",
            "period": "2025-12-31",
        },
        "pages": [
            {
                "page": 4,
                "boxes": [
                    {
                        "text": text,
                        "score": score,
                        "box": [[10, 10], [1000, 10], [1000, 30], [10, 30]],
                    }
                ],
            }
        ],
    }


NAVIGATION_INDEX = {
    "page_count": 100,
    "sections": [
        {"section_id": "s001", "title": "Capital adequacy", "start_page": 80, "end_page": 90},
        {"section_id": "s002", "title": "Liquidity risk", "start_page": 91, "end_page": 95},
    ],
}
