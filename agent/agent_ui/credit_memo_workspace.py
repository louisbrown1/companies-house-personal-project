"""Operations on the analyst's credit memo workspace."""

from .campari import validate_campari_references
from .credit_memo import draft_memo
from .credit_memo_evidence import reviewed_facts
from .registry_relationships import enrich_appointments, merge_workspace, registry_rows


class RegistryIdentityMismatch(ValueError):
    """The registry returned a different company from the one requested."""


class StaleMemoWorkspace(ValueError):
    """The review no longer matches the current report and workspace revision."""


def validate_memo_workspace(record, approved_company, facility, reviews, *, generated_at, revision):
    workspace = record.get("memo_workspace")
    if (
        workspace is None
        or record.get("generated_at") != generated_at
        or workspace["revision"] != revision
        or record.get("approved_company") != approved_company
    ):
        raise StaleMemoWorkspace("Report or review changed. Reload the report before saving.")
    rows = workspace["rows"]
    reviewed_facts(rows, reviews)
    validate_campari_references(facility, rows, reviews)
    return workspace


async def refresh_registry_evidence(workspace, company_number, registry):
    pack = await registry(
        "underwriting_pack", {"company_number": company_number, "include_details": False}
    )
    if pack.get("company_number") != company_number:
        raise RegistryIdentityMismatch("Registry identity mismatch")
    recovered = await enrich_appointments(registry_rows(pack), registry)
    return merge_workspace(workspace, recovered)


async def update_memo_workspace(workspace, company, facility, reviews, analyst_view, *, generate):
    draft = (
        await draft_memo(company, facility, workspace["rows"], reviews, analyst_view)
        if generate
        else None
    )
    return {
        **workspace,
        "facility": facility.model_dump(mode="json"),
        "reviews": {key: review.model_dump(mode="json") for key, review in reviews.items()},
        "analyst_view": analyst_view,
        "revision": workspace["revision"] + 1,
        "draft": draft,
    }
