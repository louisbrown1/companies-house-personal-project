import asyncio
import threading
from pathlib import Path

import pytest
from fixture_documents import discovery_box as box

from agent_ui import accounts, filing_reader
from agent_ui.filing_budget import (
    FilingStopped,
    active_filing,
    allocate_filing_seconds,
    cancellable_ocr_lock,
    check_filing,
    filing_budget,
    page_progress,
)
from agent_ui.research_requests import progress_sink


@pytest.mark.asyncio
async def test_timeout_stops_worker_after_current_page_and_keeps_checkpoint(tmp_path):
    began, release, finished = threading.Event(), threading.Event(), threading.Event()
    visited = []
    path = tmp_path / "page.json"

    def worker():
        try:
            for page in [1, 2]:
                check_filing()
                visited.append(page)
                began.set()
                release.wait(2)
                filing_reader.save_page_checkpoint(path, "a" * 64, 2, page, "normal-full", [])
                check_filing()
        except FilingStopped:
            pass
        finally:
            finished.set()

    with pytest.raises(TimeoutError):
        async with filing_budget("Example 2025", 0.1):
            await asyncio.to_thread(worker)
    release.set()
    assert await asyncio.to_thread(finished.wait, 2)
    assert began.is_set() and visited == [1]
    assert filing_reader.load_page_checkpoint(path, "a" * 64, 2, 1, "normal-full") == []
    assert active_filing.get() is None


@pytest.mark.asyncio
async def test_cancelled_lock_waiter_does_not_run_ocr():
    lock = threading.Lock()
    lock.acquire()
    finished = threading.Event()
    entered = []

    def worker():
        try:
            with cancellable_ocr_lock(lock):
                entered.append(True)
        except FilingStopped:
            pass
        finally:
            finished.set()

    try:
        with pytest.raises(TimeoutError):
            async with filing_budget("Example", 0.05):
                await asyncio.to_thread(worker)
        assert await asyncio.to_thread(finished.wait, 1)
        assert not entered
    finally:
        lock.release()


def test_page_checkpoint_requires_exact_pdf_page_count_page_and_render_mode(tmp_path):
    path = tmp_path / "page.json"
    filing_reader.save_page_checkpoint(path, "a" * 64, 20, 3, "normal-header", [])
    assert filing_reader.load_page_checkpoint(path, "a" * 64, 20, 3, "normal-header") == []
    for sha, count, page, mode in [
        ("b" * 64, 20, 3, "normal-header"),
        ("a" * 64, 21, 3, "normal-header"),
        ("a" * 64, 20, 4, "normal-header"),
        ("a" * 64, 20, 3, "normal-full"),
    ]:
        assert filing_reader.load_page_checkpoint(path, sha, count, page, mode) is None
    path.write_text("{broken")
    assert filing_reader.load_page_checkpoint(path, "a" * 64, 20, 3, "normal-header") is None


@pytest.mark.asyncio
async def test_progress_names_filing_page_and_is_finished_before_worker_returns():
    messages = []

    async def sink(message):
        messages.append(message)

    token = progress_sink.set(sink)
    try:
        async with filing_budget("Example 2024-12-31", 2):
            await asyncio.to_thread(page_progress, 3, 29, "reading statements")
        assert messages == ["Example 2024-12-31: reading statements, page 3/29"]
    finally:
        progress_sink.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("context_fails", [False, True])
async def test_expired_filing_retains_completed_figures_with_explicit_gap(
    monkeypatch, context_fails
):
    from agent_ui import document_context, hybrid_accounts, table_interpretation

    monkeypatch.setenv("DOCUMENT_MEMORY_ENABLED", "1")
    memories = []

    async def registry(*args):
        return {
            "items": [
                {
                    "category": "accounts",
                    "date": "2026-01-01",
                    "description_values": {"made_up_date": "2025-12-31"},
                    "transaction_id": "abc",
                    "links": {"document_metadata": "source"},
                }
            ]
        }

    async def download(*args):
        return Path("unused")

    doc = {
        "sha256": "a" * 64,
        "pages": [
            {"page": 1, "boxes": [box("Period from 1 January 2025 to 31 December 2025")]},
            {
                "page": 6,
                "boxes": [box("52 weeks"), box("31 December 2024", y=80)],
            },
            {"page": 7, "boxes": [box("Parent company accounts")]},
        ],
        "page_count": 7,
        "statement_pages": [6, 7],
        "identity": {"verified": True},
    }
    monkeypatch.setattr(filing_reader, "download_document", download)
    monkeypatch.setattr(filing_reader, "read_statement_pages", lambda *a, **k: doc)
    monkeypatch.setattr(document_context, "bind_document", lambda d, *a, **k: d)

    def prepare(path, document):
        if context_fails:
            raise ValueError("Auditor pages unavailable")
        return {**document, "table_context_pages": [6]}

    monkeypatch.setattr(table_interpretation, "prepare_context", prepare)

    async def enrich(filing, document, company_type, prior, memory):
        assert document.get("table_context_pages") == (None if context_fails else [6])
        assert (memory.pdf_sha256, memory.company_name, memory.period) == (
            doc["sha256"],
            "Example",
            "2025-12-31",
        )
        memory.add(page=6, source_id="row-1", label="Revenue", status="source_context")
        memories.append(memory)
        filing["figures"]["revenue"] = {
            "value": "123",
            "scope": "company",
            "page": 1,
            "excerpt": "Revenue 123",
        }
        filing["group_figures"] = {"cash": {"page": 6}, "revenue": {"page": 7}}
        filing["group_comparatives"] = {"total_assets": {"page": 7}}
        raise FilingStopped()

    monkeypatch.setattr(hybrid_accounts, "enrich_filing", enrich)
    result = await accounts.collect_accounts(
        "12345678", "Example", registry, "bank", include_notes=False
    )
    partial = result["filings"][0]
    assert partial["figures"]["revenue"]["value"] == "123"
    assert partial["group_figures"] == {"cash": {"page": 6}}
    assert partial["group_comparatives"] == {}
    assert partial["period_start"] == "2025-01-01"
    assert partial["period_days"] == 365 and partial["period_basis_page"] == 1
    assert partial["column_durations"]["2024-12-31"]["period_days"] == 364
    assert partial["column_durations"]["2024-12-31"]["period_basis_page"] == 6
    assert len(memories) == 1 and not memories[0].entries
    assert partial["coverage_status"] == "partial_budget_exhausted"
    assert [gap for gap in result["gaps"] if "parent-company accounts" in gap] == [
        "2025-12-31: group revenue withheld because the cited page is parent-company accounts.",
        "2025-12-31: group total_assets withheld because the cited page is parent-company accounts.",
    ]
    assert any("completed validated figures retained" in gap for gap in result["gaps"])


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_headers_only", [False, True])
async def test_real_reader_resumes_page_checkpoint_without_repeating_completed_page(
    monkeypatch, tmp_path, resume_headers_only
):
    import sys
    from types import SimpleNamespace

    import pypdfium2

    from agent_ui import document_discovery

    path = tmp_path / "filing.pdf"
    path.write_bytes(b"test pdf identity")
    visited = []
    stop = [True]

    class Page:
        def __init__(self, index):
            self.index = index

        def close(self):
            pass

    class PDF:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def __len__(self):
            return 2

        def __getitem__(self, index):
            return Page(index)

    def native(page):
        visited.append(page.index)
        if stop[0]:
            active_filing.get().stopped.set()
        return [{"text": "Example", "score": 1, "box": [[0, 0], [10, 0], [10, 10], [0, 10]]}]

    def discover(pages, read, total, **kwargs):
        read(0, headers_only=resume_headers_only and not stop[0])
        read(1)
        return {"targets": {0, 1}, "sections": [], "contents": [], "printed_page_offset": 0}

    monkeypatch.setattr(filing_reader, "CACHE", tmp_path)
    monkeypatch.setattr(filing_reader, "_engine", object())
    monkeypatch.setitem(sys.modules, "rapidocr", SimpleNamespace(RapidOCR=object))
    monkeypatch.setattr(filing_reader, "native_page_boxes", native)
    monkeypatch.setattr(pypdfium2, "PdfDocument", lambda path: PDF())
    monkeypatch.setattr(document_discovery, "discover", discover)
    with pytest.raises(TimeoutError):
        async with filing_budget("Example", 5):
            await asyncio.to_thread(filing_reader.read_statement_pages, path)
    assert visited == [0]
    assert not list(tmp_path.glob("*-ocr-v5.json"))
    stop[0] = False
    async with filing_budget("Example retry", 5):
        result = await asyncio.to_thread(filing_reader.read_statement_pages, path)
    assert visited == [0, 1]
    assert len(result["pages"]) == 2
    assert list(tmp_path.glob("*-ocr-v5.json"))


@pytest.mark.asyncio
async def test_filing_allowance_caps_configured_budget_at_report_reserve(monkeypatch):
    monkeypatch.setenv("ACCOUNTS_FILING_BUDGET_SEC", "90")
    loop = asyncio.get_running_loop()
    assert allocate_filing_seconds() == 90
    assert allocate_filing_seconds(loop.time() + 240) == 90

    before = loop.time()
    seconds = allocate_filing_seconds(before + 140)
    assert 20 - (loop.time() - before) <= seconds <= 20

    monkeypatch.setenv("ACCOUNTS_FILING_BUDGET_SEC", "0")
    assert allocate_filing_seconds() == 0.01
    assert allocate_filing_seconds(loop.time() + 100) < 0


@pytest.mark.asyncio
async def test_report_completion_reserve_does_not_start_another_filing(monkeypatch):
    from fixture_accounts import filing

    async def registry(*args):
        return {"items": [filing("2025-12-31", "2026-01-01")]}

    async def download(*args):
        pytest.fail("No download should start inside the report completion reserve")

    messages = []

    async def sink(message):
        messages.append(message)

    monkeypatch.setattr(filing_reader, "download_document", download)
    token = progress_sink.set(sink)
    try:
        result = await accounts.collect_accounts(
            "12345678", "Example", registry, deadline=asyncio.get_running_loop().time() + 100
        )
    finally:
        progress_sink.reset(token)
    assert result["filings"][0]["coverage_status"] == "not_started_budget"
    assert not result["filings"][0]["figures"]
    assert any("report completion reserve" in gap for gap in result["gaps"])
    assert messages == ["Example 2025-12-31: skipped older history to finish the report."]


@pytest.mark.asyncio
async def test_peer_screen_cancellation_signals_ocr_worker(monkeypatch):
    from types import SimpleNamespace

    from agent_ui import filing_peers

    observed = []

    async def download(*args):
        return "example.pdf"

    def screen(*args):
        work = active_filing.get()
        assert work is not None
        observed.append(work)
        work.stopped.set()
        work.check()

    monkeypatch.setattr(filing_reader, "download_document", download)
    monkeypatch.setattr(filing_peers, "screen_activity_document", screen)
    with pytest.raises(TimeoutError):
        await filing_peers.screen_filing(
            SimpleNamespace(company_name="Example"),
            {
                "description_values": {"made_up_date": "2025-12-31"},
                "transaction_id": "abc",
                "links": {"document_metadata": "example"},
            },
        )
    assert observed[0].stopped.is_set()
    assert active_filing.get() is None


@pytest.mark.parametrize("headers_only", [False, True])
def test_note_navigation_reuses_complete_discovery_checkpoint(monkeypatch, tmp_path, headers_only):
    import hashlib
    import io

    from reportlab.pdfgen import canvas

    from agent_ui.document_navigation import read_pages

    data = io.BytesIO()
    pdf = canvas.Canvas(data)
    pdf.drawString(50, 750, "Existing source page")
    pdf.save()
    path = tmp_path / "source.pdf"
    path.write_bytes(data.getvalue())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    boxes = [{"text": "Source evidence", "score": 1, "box": [[0, 0], [10, 0], [10, 10], [0, 10]]}]
    checkpoint = tmp_path / f"{digest}-page-checkpoint-v1-normal-full-1.json"
    filing_reader.save_page_checkpoint(checkpoint, digest, 1, 1, "normal-full", boxes)
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path)

    def no_ocr(*args):
        pytest.fail("A verified full-page checkpoint must avoid repeated OCR")

    monkeypatch.setattr(filing_reader, "_engine", no_ocr)
    monkeypatch.setattr(filing_reader, "page_progress", no_ocr)
    doc = {"sha256": digest, "page_count": 1, "pages": []}
    assert read_pages(path, doc, [1], headers_only=headers_only) == [{"page": 1, "boxes": boxes}]
