"""Render a downloadable PDF from a stored report."""

import io
import json
from datetime import datetime, timezone
from typing import Any, Optional
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import LongTable, Paragraph, Preformatted, SimpleDocTemplate, Spacer

from .report_layout import layout_report


def _try_parse_json(text: str) -> Optional[Any]:
    try:
        return json.loads(text)
    except Exception:
        return None


def _json_to_pretty_text(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)


def build_report_pdf_bytes(report_record: dict[str, Any]) -> bytes:
    """
    Build a PDF from a stored report record:
    {
      "session_id": "...",
      "approved_company": {"company_number": "...", "company_name": "..."},
      "response": "<agent final text>",
      "generated_at": "ISO timestamp"
    }
    """
    buf = io.BytesIO()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="Underwriting Intelligence Report",
        author="Underwriting Agent",
    )

    styles = getSampleStyleSheet()
    title_style = styles["Title"]
    heading_style = styles["Heading2"]
    meta_style = ParagraphStyle(
        "Meta",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor="#555555",
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontSize=10,
        leading=14,
        spaceAfter=8,
    )
    mono_style = ParagraphStyle(
        "MonoWrap",
        parent=styles["Code"],
        fontName="Courier",
        fontSize=8.5,
        leading=10.5,
        spaceAfter=6,
    )

    story = []

    approved = report_record.get("approved_company") or {}
    company_name = approved.get("company_name") or "Unknown company"
    company_number = approved.get("company_number") or "Unknown number"
    generated_at = report_record.get("generated_at") or datetime.now(timezone.utc).isoformat()
    response_text = report_record.get("response") or ""

    story.append(Paragraph("Underwriting Intelligence Report", title_style))
    story.append(Spacer(1, 4))
    story.append(Paragraph(f"<b>Approved company:</b> {xml_escape(str(company_name))}", body_style))
    story.append(
        Paragraph(f"<b>Companies House number:</b> {xml_escape(str(company_number))}", body_style)
    )
    story.append(
        Paragraph(f"<b>Generated at (UTC):</b> {xml_escape(str(generated_at))}", meta_style)
    )
    story.append(Spacer(1, 6))
    story.append(Paragraph("Report", heading_style))
    story.append(Spacer(1, 4))

    parsed = _try_parse_json(str(response_text))

    if parsed is not None:
        pretty = _json_to_pretty_text(parsed)
        chunk_size = 3000
        for i in range(0, len(pretty), chunk_size):
            chunk = pretty[i : i + chunk_size]
            story.append(Preformatted(chunk, mono_style))
            story.append(Spacer(1, 4))
    else:
        lines = layout_report(str(response_text)).splitlines() or ["(No report content available)"]
        i = 0
        while i < len(lines):
            line = lines[i].strip()
            i += 1
            columns = line.count("|") - 1
            if (
                2 <= columns <= 8
                and line.startswith("| ")
                and i < len(lines)
                and lines[i] == "| " + " | ".join(["---"] * columns) + " |"
            ):
                rows = [line]
                i += 1
                while (
                    i < len(lines)
                    and lines[i].startswith("| ")
                    and lines[i].count("|") == columns + 1
                ):
                    rows.append(lines[i])
                    i += 1
                cells = [
                    [
                        Paragraph(xml_escape(cell.strip()), meta_style)
                        for cell in row[1:-1].split("|")
                    ]
                    for row in rows
                ]
                story.append(
                    LongTable(
                        cells,
                        colWidths=[
                            doc.width * n
                            for n in (
                                (0.25, 0.59, 0.16)
                                if columns == 3
                                else (0.24, 0.25, 0.35, 0.16)
                                if columns == 4
                                else (1 / columns,) * columns
                            )
                        ],
                        repeatRows=1,
                        splitInRow=1,
                        style=[
                            ("BACKGROUND", (0, 0), (-1, 0), "#e5f0eb"),
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LINEBELOW", (0, 0), (-1, -1), 0.4, "#cdd9d4"),
                        ],
                    )
                )
            elif line.startswith(("# ", "## ", "### ")):
                story.append(Paragraph(xml_escape(line.lstrip("# ")), heading_style))
            elif line:
                story.append(Paragraph(xml_escape(line), body_style))

    doc.build(story)
    pdf_bytes = buf.getvalue()
    buf.close()
    return pdf_bytes
