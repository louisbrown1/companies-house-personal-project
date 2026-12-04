"""Reviewed regulatory observations retain their extractor's identity and basis."""

from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from .evidence_models import RegulatoryRatio
from .insurance_solvency import SolvencyRatio


class PublishedObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_number: str = Field(pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    source_url: HttpUrl
    document_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    fact: RegulatoryRatio | SolvencyRatio

    @model_validator(mode="after")
    def source_binding(self):
        from .evidence_graph import filing_identity

        fact = self.fact
        url = urlsplit(str(self.source_url))
        if (
            url.scheme != "https"
            or url.username
            or url.password
            or url.fragment != f"page={fact.page}"
        ):
            raise ValueError("Missing page-anchored source")
        if fact.scope not in {"company", "group"}:
            raise ValueError("Unresolved regulatory perimeter")
        if isinstance(fact, SolvencyRatio):
            if (
                fact.company_number != self.entity_number
                or fact.document_sha256 != self.document_sha256
            ):
                raise ValueError("SFCR identity or hash mismatch")
        else:
            if (
                getattr(fact, "issuer_company_number", self.entity_number) != self.entity_number
                or getattr(fact, "document_sha256", self.document_sha256) != self.document_sha256
            ):
                raise ValueError("Conflicting issuer or source hash")
            if (
                fact.unit != "%"
                or getattr(fact, "related_bank", None)
                or getattr(fact, "related_bank_company_number", None)
            ):
                raise ValueError("Amount or separately identified parent disclosure")
            if url.hostname == "find-and-update.company-information.service.gov.uk":
                if filing_identity(str(self.source_url))[0] != self.entity_number:
                    raise ValueError("Filing identity mismatch")
            elif (
                getattr(fact, "issuer_company_number", None) != self.entity_number
                or getattr(fact, "document_sha256", None) != self.document_sha256
                or not getattr(fact, "publisher_identity_url", None)
            ):
                raise ValueError("Missing verified Pillar 3 issuer binding")
            elif urlsplit(str(HttpUrl(fact.publisher_identity_url))).scheme != "https":
                raise ValueError("Invalid publisher identity source")
        return self

    def row(self, evidence_id):
        fact = self.fact
        return dict(
            id=evidence_id,
            kind="regulatory",
            metric=fact.metric,
            company_number=self.entity_number,
            scope=fact.scope,
            period=str(fact.period),
            value=str(fact.value),
            unit="percent",
            reporting_basis=fact.reporting_basis,
            averaging_window=getattr(fact, "averaging_window", None),
            url=str(self.source_url),
            page=fact.page,
            excerpt=fact.excerpt,
            source_pdf_sha256=self.document_sha256,
            published_observation=self.model_dump(mode="json"),
        )


def reviewed_observation(row):
    """Revalidate both the typed source and its flattened UI representation."""
    observation = PublishedObservation.model_validate(row["published_observation"])
    expected = observation.row(row["id"])
    if any(
        row.get(key) != value for key, value in expected.items() if key != "published_observation"
    ):
        raise ValueError("Regulatory row differs from its validated source")
    return observation


def collect_observation(item, number, hashes):
    fact = item.typed_fact
    if not isinstance(fact, (RegulatoryRatio, SolvencyRatio)):
        return None
    try:
        url = str(item.source.url)
        observation = PublishedObservation(
            entity_number=number,
            source_url=url,
            fact=fact,
            document_sha256=getattr(fact, "document_sha256", None)
            or hashes.get(url.partition("#")[0], ""),
        )
        if item.verbatim_excerpt != fact.excerpt:
            return None
        return observation.row(item.evidence_id)
    except ValueError:
        return None
