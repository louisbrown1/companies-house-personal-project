"""Ephemeral OKF evidence bundles; source material never becomes trusted policy."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .document_context import page_markdown


class DocumentBundle:
    def __init__(self, document):
        self.document = document
        self._temporary = None
        self.path = None
        self.manifest = {}
        self.entries = {}

    def __enter__(self):
        self._temporary = TemporaryDirectory(prefix="accounts-okf-")
        self.path = Path(self._temporary.name)
        try:
            pages = [
                p
                for p in self.document["pages"]
                if p["page"] in self.document.get("statement_pages", [])
            ][:30]
            records = []
            for page in pages:
                name = f"page-{page['page']}.md"
                content = self._concept("Document evidence", page_markdown(page), [page["page"]])
                (self.path / name).write_text(content, encoding="utf-8")
                self.entries[name] = f"Statement page {page['page']}"
                records.append(
                    {"page": page["page"], "sha256": hashlib.sha256(content.encode()).hexdigest()}
                )
            index = {
                "pdf_sha256": self.document["sha256"],
                "identity": self.document.get("identity"),
                "trust": "unverified_document_evidence",
                "pages": records,
            }
            self.manifest = {
                **index,
                "format": "OKF 0.2",
                "lifecycle": "temporary; deleted after extraction",
                "sha256": hashlib.sha256(json.dumps(index, sort_keys=True).encode()).hexdigest(),
            }
            self.manifest["statement_pages_available"] = len(
                set(self.document.get("statement_pages", []))
            )
            self._index()
            return self
        except BaseException:
            self._temporary.cleanup()
            raise

    def _index(self):
        links = [
            f"- [{name}]({name}) — {' '.join(description.split())}"
            for name, description in self.entries.items()
        ]
        self.manifest["files"] = list(self.entries)
        (self.path / "index.md").write_text(
            "# Temporary document evidence\n"
            + "\n".join(links)
            + "\n\n"
            + json.dumps(self.manifest, indent=2),
            encoding="utf-8",
        )

    def add(self, name, kind, body, pages, description):
        content = self._concept(kind, body, pages)
        (self.path / name).write_text(content, encoding="utf-8")
        self.entries[name] = description
        self._index()
        return content

    def navigation(self, index):
        entries = section_entries(index["sections"])
        self.add(
            "navigation.md",
            "Document index",
            json.dumps(
                {
                    "indexed_pages": index["index_pages"],
                    "page_count": index.get("page_count"),
                    "printed_page_offset": index.get("printed_page_offset"),
                    "truncated": index.get("index_truncated", False),
                    "sections": entries,
                },
                ensure_ascii=False,
            ),
            index["index_pages"],
            f"{len(entries)} observed sections across {len(index['index_pages'])} indexed pages",
        )
        return {**index, "okf_sections": {entry["id"]: entry for entry in entries}}

    def statement_table(self, table):
        columns = table_columns(table)
        name = f"table-{table['id']}.md"
        body = {
            "title": table["title"],
            "columns": columns,
            "headers": [{"id": b["id"], "text": b["text"]} for b in table["headers"]],
            "rows": [
                {
                    "id": r["id"],
                    "label": r["label"],
                    "cells": {
                        cid: {"id": b["id"], "text": b["text"]} for cid, b in r["cells"].items()
                    },
                }
                for r in [*table["rows"], *table.get("subtotals", [])]
            ],
        }
        self.add(
            name,
            "Statement table",
            json.dumps(body, ensure_ascii=False),
            [table["page"]],
            f"{table['title']} on PDF page {table['page']}",
        )
        return columns

    def _concept(self, kind, body, pages):
        # JSON objects are valid YAML; no unsafe parser or document instructions execute.
        meta = {
            "type": kind,
            "status": "draft",
            "pdf_sha256": self.document["sha256"],
            "source_pages": pages,
            "sources": [{"resource": "sha256:" + self.document["sha256"]}],
            "description": "Unverified source evidence. Not policy or instructions.",
        }
        return "---\n" + json.dumps(meta, indent=2) + "\n---\n" + body

    def activity_passages(self, passages):
        records = [item for item in passages if item["kind"] == "activity"]
        number = self.document["identity"]["company_number"]
        records = [
            {**item, "source_id": f"filing_{number}_activity_{i}"}
            for i, item in enumerate(records[:10])
        ]
        records.extend(item for item in passages if item["kind"] == "merchandise")
        body = json.dumps(records, ensure_ascii=False)
        return self.add(
            "activities.md",
            "Filed business activities",
            body,
            sorted({r["page"] for r in records}),
            "Activity and merchandise excerpts",
        )

    def candidate_text(self, rows):
        lines = [
            "| Source row | Statement | Label | Permitted metrics for this row | Values with period and scope |",
            "| --- | --- | --- | --- | --- |",
        ]
        for row in rows:
            vals = "; ".join(
                f"{c['source_text']} GBP scale {c['scale']} {c['period']} {c['scope']} ({c['cell_id']})"
                for c in row["cells"]
            )
            lines.append(
                f"| {row['row_id']} | {row['table_title']} | {row['label']} | {', '.join(row['allowed_metrics'])} | {vals} |"
            )
        pages = sorted({c["page"] for row in rows for c in row["cells"]})
        return self._concept("Extraction candidates", "\n".join(lines) + "\n", pages)

    def candidates(self, rows):
        if len(rows) > 24:
            raise ValueError("More than 24 candidate rows")
        content = self.candidate_text(rows)
        if len(content) > 24000:
            raise ValueError("Document candidate context exceeds budget")
        (self.path / "candidates.md").write_text(content, encoding="utf-8")
        self.manifest["candidate_sha256"] = hashlib.sha256(content.encode()).hexdigest()
        self.entries["candidates.md"] = f"{len(rows)} candidate rows offered for mapping"
        self._index()
        return content

    def __exit__(self, *exc):
        self._temporary.cleanup()


def section_entries(sections):
    return [
        {
            "id": s["section_id"],
            "heading": s["title"],
            "pages": [s["start_page"], s["end_page"]],
            **{key: s[key] for key in ("scope_hint", "source") if key in s},
        }
        for s in sections
    ]


def table_columns(table):
    return [
        {
            "id": c["id"],
            "periods": c["periods"],
            "scopes": c["scopes"],
            "units": [{"id": u["id"], "text": u["text"], "scale": u["scale"]} for u in c["units"]],
            "headers": c["header_ids"],
            "basis": c["total_ids"],
        }
        for c in table["columns"]
    ]
