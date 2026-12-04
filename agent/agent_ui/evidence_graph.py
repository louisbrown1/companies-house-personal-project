"""Versioned, source-bound evidence relationships; SQLite is derived storage, not truth."""

import hashlib
import json
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

VERSION = 3
DEFAULT_PATH = Path(__file__).resolve().parents[2] / ".data" / "evidence_graph.sqlite3"


class GraphNode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Literal[
        "fact",
        "note",
        "management",
        "calculation",
        "reporting_context",
        "registry",
        "registry_entity",
        "regulatory",
    ]
    company_number: str = Field(pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    scope: Literal["company", "group"]
    period: date
    document_url: str
    document_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    metric: str = ""
    page: int | None = Field(default=None, ge=1)
    excerpt: str = ""
    review_status: Literal["unreviewed", "confirmed", "corrected", "excluded"] = "unreviewed"
    interpretation: str = ""
    corrected_value: Decimal | None = None
    payload: dict = Field(default_factory=dict)


class GraphEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    target: str
    relation: Literal[
        "in_reporting_context",
        "calculated_from",
        "registered_charge",
        "controlled_by",
        "has_appointment",
        "has_registry_record",
    ]


class RelatedDisclosure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str
    metric: str
    scope: Literal["company", "group"]
    period: date
    url: str
    page: int
    excerpt: str
    interpretation: str = ""
    review_status: Literal["unreviewed", "confirmed", "corrected", "excluded"]
    relevance_score: int
    relationship: Literal["related_context_not_causation"] = "related_context_not_causation"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def filing_identity(url):
    """Only our identity-validated registry filing namespace is eligible in phase one."""
    u = urlsplit(url)
    parts = u.path.strip("/").split("/")
    if (
        u.scheme != "https"
        or u.hostname != "find-and-update.company-information.service.gov.uk"
        or u.username
        or u.password
        or len(parts) != 5
        or parts[0] != "company"
        or parts[2] != "filing-history"
        or parts[4] != "document"
    ):
        raise ValueError("Not a Companies House filing")
    return parts[1], urlunsplit((u.scheme, u.netloc, u.path, u.query, ""))


class EvidenceGraph:
    def __init__(self, path=None):
        path = Path(path or DEFAULT_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS snapshots (id TEXT PRIMARY KEY, version INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS nodes (
                snapshot TEXT NOT NULL REFERENCES snapshots(id), id TEXT NOT NULL,
                kind TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(snapshot,id));
            CREATE TABLE IF NOT EXISTS edges (
                snapshot TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL,
                relation TEXT NOT NULL, PRIMARY KEY(snapshot,source,target,relation),
                FOREIGN KEY(snapshot,source) REFERENCES nodes(snapshot,id),
                FOREIGN KEY(snapshot,target) REFERENCES nodes(snapshot,id));
            CREATE INDEX IF NOT EXISTS edges_by_target ON edges(snapshot,target,relation);
        """)
        self.skipped = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def ingest(self, rows, reviews):
        if len({r["id"] for r in rows}) != len(rows):
            raise ValueError("Duplicate evidence IDs in one report")
        review_data = {k: v.model_dump(mode="json") for k, v in reviews.items()}
        snapshot = digest(
            {
                "version": VERSION,
                "rows": sorted(rows, key=lambda r: r["id"]),
                "reviews": review_data,
            }
        )
        nodes = {}
        edges = []
        self.skipped = []
        for row in rows:
            try:
                if row.get("registry_record"):
                    from .registry_relationships import validate_row

                    record = validate_row(row)
                    review = review_data.get(row["id"], {})
                    if review.get("status") == "corrected":
                        raise ValueError(
                            "Registry records require source refresh, not amount corrections"
                        )
                    node = GraphNode(
                        id=row["id"],
                        kind="registry",
                        company_number=record.company_number,
                        scope="company",
                        period=record.observed_on,
                        document_url=record.source_url,
                        document_hash=row["source_response_sha256"],
                        metric=row["metric"],
                        excerpt=row["excerpt"],
                        review_status=review.get("status", "unreviewed"),
                        interpretation=review.get("reason") or "",
                        payload=row,
                    )
                    entity = "registry_company_" + record.company_number
                    nodes.setdefault(
                        entity,
                        GraphNode(
                            id=entity,
                            kind="registry_entity",
                            company_number=record.company_number,
                            scope="company",
                            period=record.observed_on,
                            document_url="https://api.company-information.service.gov.uk/company/"
                            + record.company_number,
                            document_hash=digest([record.company_number]),
                            payload={
                                "entity_type": "company",
                                "company_number": record.company_number,
                            },
                        ),
                    )
                    nodes[node.id] = node
                    relation = {
                        "charge": "registered_charge",
                        "control": "controlled_by",
                        "appointment": "has_appointment",
                    }.get(record.category, "has_registry_record")
                    # Edges point to source records, not guessed person/entity matches.
                    edges.append(GraphEdge(source=entity, target=node.id, relation=relation))
                    continue
                if row.get("kind") == "regulatory":
                    from .regulatory_evidence import reviewed_observation

                    observation = reviewed_observation(row)
                    company = observation.entity_number
                    url = str(observation.source_url).partition("#")[0]
                else:
                    company, url = filing_identity(row.get("url", ""))
                declared = row.get("company_number")
                if declared and declared != company:
                    raise ValueError("Conflicting company identity")
                kind = row.get("kind") or "fact"
                if kind not in {"fact", "note", "management", "calculation", "regulatory"}:
                    raise ValueError("Unsupported evidence kind")
                review = review_data.get(row["id"], {})
                node = GraphNode(
                    id=row["id"],
                    kind=kind,
                    company_number=company,
                    scope=row.get("scope"),
                    period=row.get("period"),
                    document_url=url,
                    document_hash=row.get("source_pdf_sha256", ""),
                    corrected_value=review.get("corrected_value"),
                    metric=row.get("metric", ""),
                    page=row.get("page"),
                    excerpt=row.get("excerpt", ""),
                    review_status=review.get("status", "unreviewed"),
                    interpretation=review.get("reason") or "",
                    payload=row,
                )
                if (
                    not node.page
                    or not node.excerpt
                    or urlsplit(row["url"]).fragment != f"page={node.page}"
                ):
                    raise ValueError("Missing page-anchored source")
                context_id = "context_" + digest(
                    [company, node.scope, str(node.period), url, node.document_hash]
                )
                nodes[context_id] = GraphNode(
                    id=context_id,
                    kind="reporting_context",
                    company_number=company,
                    scope=node.scope,
                    period=node.period,
                    document_url=url,
                    document_hash=node.document_hash,
                )
                nodes[node.id] = node
                edges.append(
                    GraphEdge(source=node.id, target=context_id, relation="in_reporting_context")
                )
            except (ValueError, ValidationError, TypeError):
                self.skipped.append(row["id"])
        for node in list(nodes.values()):
            if node.kind == "calculation":
                for eid in node.payload.get("inputs", []):
                    other = nodes.get(eid)
                    if other and (
                        other.company_number,
                        other.scope,
                        other.document_url,
                        other.document_hash,
                    ) == (node.company_number, node.scope, node.document_url, node.document_hash):
                        edges.append(
                            GraphEdge(source=node.id, target=eid, relation="calculated_from")
                        )
        snapshot = digest(
            {
                "request": snapshot,
                "nodes": [
                    n.model_dump(mode="json") for n in sorted(nodes.values(), key=lambda n: n.id)
                ],
            }
        )
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO snapshots VALUES (?,?)", (snapshot, VERSION))
            self.db.executemany(
                "INSERT OR IGNORE INTO nodes VALUES (?,?,?,?)",
                [(snapshot, n.id, n.kind, n.model_dump_json()) for n in nodes.values()],
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO edges VALUES (?,?,?,?)",
                [(snapshot, e.source, e.target, e.relation) for e in edges],
            )
        return snapshot

    def registry_records(self, snapshot, company_number):
        """Retrieve confirmed dated registry facts; never join them to a filing period."""
        from .registry_relationships import validate_row

        result = []
        records = self.db.execute(
            "SELECT n.payload FROM edges e JOIN nodes n ON n.snapshot=e.snapshot AND n.id=e.target WHERE e.snapshot=? AND e.source=? AND n.kind='registry'",
            (snapshot, "registry_company_" + company_number),
        )
        for (payload,) in records:
            node = GraphNode.model_validate_json(payload)
            if node.company_number == company_number and node.review_status == "confirmed":
                validate_row(node.payload)
                result.append(node.payload)
        return result

    def related(
        self, snapshot, seed_ids, scope, period, document_url, topics, keywords=(), limit=4
    ):
        """Traverse two containment edges; shared context never establishes causation."""
        if not document_url or not seed_ids or not topics:
            return []
        try:
            company, document_url = filing_identity(document_url)
        except ValueError:
            return []
        # Validate every input's identity; previous-period columns may share the filing.
        seeds = []
        for eid in seed_ids:
            result = self.db.execute(
                "SELECT payload FROM nodes WHERE snapshot=? AND id=?", (snapshot, eid)
            ).fetchone()
            if not result:
                return []
            n = GraphNode.model_validate_json(result[0])
            if n.review_status == "excluded" or (n.company_number, n.scope, n.document_url) != (
                company,
                scope,
                document_url,
            ):
                return []
            seeds.append(n)
        if len({n.document_hash for n in seeds}) != 1:
            return []
        candidates = {}
        for seed in seeds:
            if str(seed.period) != str(period):
                continue
            records = self.db.execute(
                """SELECT n.payload FROM edges a
                JOIN edges b ON a.snapshot=b.snapshot AND a.target=b.target AND b.relation='in_reporting_context'
                JOIN nodes n ON n.snapshot=b.snapshot AND n.id=b.source
                WHERE a.snapshot=? AND a.source=? AND a.relation='in_reporting_context'
                  AND n.kind IN ('note','management')""",
                (snapshot, seed.id),
            )
            for (payload,) in records:
                n = GraphNode.model_validate_json(payload)
                if (
                    n.scope != scope
                    or str(n.period) != str(period)
                    or n.company_number != company
                    or n.document_url != document_url
                    or n.document_hash != seed.document_hash
                    or n.review_status == "excluded"
                    or n.metric not in topics
                ):
                    continue
                body = (n.excerpt + " " + n.interpretation).casefold()
                score = sum(term.casefold() in body for term in keywords)
                candidates[n.id] = RelatedDisclosure(
                    evidence_id=n.id,
                    metric=n.metric,
                    scope=n.scope,
                    period=n.period,
                    url=n.document_url + f"#page={n.page}",
                    page=n.page,
                    excerpt=n.excerpt,
                    interpretation=n.interpretation,
                    review_status=n.review_status,
                    relevance_score=score,
                )
        return sorted(
            candidates.values(),
            key=lambda n: (-n.relevance_score, topics.index(n.metric), n.evidence_id),
        )[: max(0, min(limit, 4))]
