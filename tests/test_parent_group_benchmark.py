"""Real tagged parent facts must never become the borrower's own group figures."""

import gzip
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest

from agent_ui import parent_group_benchmark as parent
from agent_ui.peer_models import PeerReport

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def case(monkeypatch):
    with gzip.open(FIXTURES / "bm_company_parent_scope.json.gz", "rt", encoding="utf-8") as f:
        document = json.load(f)
    with gzip.open(FIXTURES / "bm_parent_peer_report.json.gz", "rt", encoding="utf-8") as f:
        peers = PeerReport.model_validate(json.load(f))
    with gzip.open(FIXTURES / "bm_parent_ixbrl.xhtml.gz", "rb") as f:
        data = f.read()
    source = parent.ParentSource.model_validate(
        json.loads(parent.SOURCES.read_text(encoding="utf-8"))["01357507"]
    )
    filing = {
        "period": "2026-03-28",
        "sha256": document["sha256"],
        "url": "https://example.org/borrower.pdf",
        "document_identity": {
            "verified": True,
            "company_number": "01357507",
            "period": "2026-03-28",
        },
    }
    monkeypatch.setattr(parent, "cached_pages", lambda _: {p["page"]: p for p in document["pages"]})
    relation = parent.relationship(filing, "01357507", "B & M RETAIL LIMITED", source.parent_name)
    return data, source, relation, peers, filing


def test_parent_benchmark_keeps_real_group_and_borrower_figures_separate(case):
    data, source, relation, peers, _ = case
    before = peers.model_dump(mode="json")
    benchmark = parent.parse_benchmark(data, source, relation)
    assert benchmark.amount("current_assets") == Decimal("1286000000")
    assert benchmark.amount("current_liabilities") == Decimal("903000000")
    assert round(benchmark.current_ratio, 2) == Decimal("1.42")
    comparisons = parent.compare_parent(benchmark, peers)
    assert len(comparisons) == 1
    assert round(comparisons[0].peer.value, 2) == Decimal("0.86")
    assert round(comparisons[0].difference, 2) == Decimal("0.56")
    assert peers.model_dump(mode="json") == before
    assert peers.comparisons[0].subject.scope == "company"
    assert round(peers.comparisons[0].subject.value, 2) == Decimal("1.53")
    text = "\n".join(
        parent.render_parent_benchmark(
            {
                "parent_group_benchmark": {
                    "benchmark": benchmark.model_dump(mode="json"),
                    "comparisons": [c.model_dump(mode="json") for c in comparisons],
                }
            }
        )
    )
    assert "Separately identified parent-group benchmark" in text
    assert source.parent_name in text and "MARKS AND SPENCER" in text
    assert "1.42×" in text and "0.86×" in text and "#fact-77" in text
    assert "parent guarantee" in text and "not B & M RETAIL LIMITED's own consolidation" in text


@pytest.mark.parametrize(
    "before,after",
    [
        (b"213800UK7ZRLY2K1X530", b"213800UK7ZRLY2K1X531"),
        (b"2026-03-28", b"2026-03-31"),
        (b"iso4217:GBP", b"iso4217:USD"),
        (
            b"https://xbrl.ifrs.org/taxonomy/2024-03-27/ifrs-full",
            b"https://example.org/taxonomy/2024-03-27/ifrs-full",
        ),
    ],
)
def test_parent_tags_reject_identity_period_currency_and_taxonomy_mismatches(case, before, after):
    data, source, relation, _, _ = case
    assert before in data
    with pytest.raises(ValueError):
        parent.parse_benchmark(data.replace(before, after), source, relation)


@pytest.mark.parametrize(
    "mutation", ["name", "company_heading", "dimension", "conflict", "sign", "doctype"]
)
def test_parent_tags_reject_uncertain_scope_or_numeric_facts(case, mutation):
    data, source, relation, _, _ = case
    root = parent.ET.fromstring(data)
    for _, (prefix, uri) in parent.ET.iterparse(parent.io.BytesIO(data), events=["start-ns"]):
        if prefix in {"ifrs-full", "iso4217", "ixt4"}:
            root.set("xmlns:" + prefix, uri)
    assert parent.parse_benchmark(parent.ET.tostring(root), source, relation).current_ratio > 1
    if mutation == "doctype":
        data = b'<!DOCTYPE html [<!ENTITY x "bad">]>' + data
    else:
        if mutation == "name":
            node = next(
                n
                for n in root.iter()
                if n.get("name", "").endswith(":NameOfReportingEntityOrOtherMeansOfIdentification")
            )
            for child in list(node):
                node.remove(child)
            node.text = "Unrelated Company plc"
        elif mutation == "company_heading":
            headings = [
                n
                for n in root.iter()
                if parent.compact("".join(n.itertext()))
                == "consolidatedstatementoffinancialposition"
            ]
            assert headings
            for node in headings:
                node.clear()
                node.text = "Company statement of financial position"
        elif mutation == "dimension":
            ctx = next(n for n in root.iter() if n.get("id") == "c-3")
            parent.ET.SubElement(ctx, parent.X + "scenario")
        else:
            fact = next(n for n in root.iter() if n.get("id") == "fact-77")
            if mutation == "sign":
                fact.set("sign", "-")
            else:
                duplicate = deepcopy(fact)
                duplicate.set("id", "conflict")
                duplicate.clear()
                duplicate.attrib.update(fact.attrib)
                duplicate.set("id", "conflict")
                duplicate.text = "999"
                container = next(n for n in root.iter() if fact in list(n))
                container.append(duplicate)
        data = parent.ET.tostring(root)
    with pytest.raises(ValueError):
        parent.parse_benchmark(data, source, relation)


def test_parent_relationship_requires_current_verified_borrower(case, monkeypatch):
    _, source, _, _, filing = case
    monkeypatch.setattr(
        parent,
        "cached_pages",
        lambda _: {1: {"boxes": [{"text": f"Former parent: {source.parent_name}."}]}},
    )
    with pytest.raises(ValueError, match="No explicit current parent"):
        parent.relationship(filing, "01357507", "B&M", source.parent_name)
    filing["document_identity"]["verified"] = False
    with pytest.raises(ValueError, match="identity"):
        parent.relationship(filing, "01357507", "B&M", source.parent_name)


def test_parent_comparison_requires_admitted_dated_group_peer(case):
    data, source, relation, peers, _ = case
    benchmark = parent.parse_benchmark(data, source, relation)
    peers.comparisons = []
    assert parent.compare_parent(benchmark, peers) == []
    assert parent.render_parent_benchmark({}) == []


@pytest.mark.asyncio
async def test_failed_parent_source_preserves_borrower_data(case, monkeypatch, tmp_path):
    _, source, _, peers, filing = case
    before = deepcopy(filing)
    config = tmp_path / "sources.json"
    config.write_text(json.dumps({"01357507": source.model_dump(mode="json")}), encoding="utf-8")
    monkeypatch.setenv("PARENT_GROUP_SOURCES_FILE", str(config))

    async def fail(*args, **kwargs):
        raise ValueError("Invalid source")

    monkeypatch.setattr(parent, "fetch_public", fail)
    monkeypatch.setattr(parent.filing_reader, "CACHE", tmp_path)
    result = await parent.collect_parent_benchmark(
        "01357507",
        "B&M",
        {"filings": [filing]},
        peers,
        deadline=parent.asyncio.get_running_loop().time() + 30,
    )
    assert "Invalid source" in result["gap"]
    assert filing == before and "benchmark" not in result


@pytest.mark.asyncio
async def test_parent_download_is_cached_but_identity_revalidated(case, monkeypatch, tmp_path):
    data, source, _, peers, filing = case
    config = tmp_path / "sources.json"
    config.write_text(json.dumps({"01357507": source.model_dump(mode="json")}), encoding="utf-8")
    monkeypatch.setenv("PARENT_GROUP_SOURCES_FILE", str(config))
    monkeypatch.setattr(parent.filing_reader, "CACHE", tmp_path)
    calls = []

    async def download(client, url, host, *, max_bytes):
        calls.append(max_bytes)
        return data, url

    monkeypatch.setattr(parent, "fetch_public", download)

    async def collect():
        return await parent.collect_parent_benchmark(
            "01357507",
            "B&M",
            {"filings": [filing]},
            peers,
            deadline=parent.asyncio.get_running_loop().time() + 30,
        )

    first = await collect()
    assert len(first["comparisons"]) == 1
    assert await collect() == first
    assert calls == [parent.MAX_PDF_BYTES]
    cache = next(tmp_path.glob("*-parent-ixbrl.xhtml"))
    cache.write_bytes(data.replace(b"213800UK7ZRLY2K1X530", b"213800UK7ZRLY2K1X531"))
    assert "benchmark" not in await collect()
