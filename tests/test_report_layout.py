import json

from agent_ui.report_layout import layout_report


def test_saved_report_layout_groups_rows_and_preserves_scope_scale_and_citations():
    fact = dict(
        value="-1234", scale=1000, currency="GBP", period="2026-03-31", scope="group", page=12
    )
    raw = "\n".join(
        [
            "### Registry profile",
            '- company name: "Example | Retail [ev_999]" [ev_001]',
            '- company number: "00012345" [ev_002]',
            "### Filed financial figures",
            '- accounts filing: {"period_ended":"2026-03-31","extracted_figures":0} [ev_003]',
            f"- operating profit: {json.dumps(fact)} [ev_004]",
            "## Explicit Citation Block",
            "- ev_004 -> https://example.com/filing",
        ]
    )
    display = layout_report(raw)
    assert display.count("| Registry field |") == 1
    assert "| Company name | Example ¦ Retail [source 999] | [ev_001] |" in display
    assert "| Company number | 00012345 | [ev_002] |" in display
    assert "| 2026-03-31 | Not supplied | Not supplied | 0 | [ev_003] |" in display
    assert "| Operating profit | 2026-03-31 · group | GBP -1,234,000 | p. 12 [ev_004] |" in display
    assert display.endswith("- ev_004 -> https://example.com/filing")
    assert layout_report(display) == display


def test_unknown_note_and_unstructured_report_keep_original_content():
    raw = "### Accounts notes and management explanation\n- legacy note: {broken} [ev_001]"
    assert layout_report(raw) == raw
