"""Build and enrich the assessment used in a draft credit memo."""

from .credit_assessment import assess_credit


async def prepare_assessment(company, facility, facts, rows, reviews):
    assessment = assess_credit(facility, facts, rows, reviews)
    from .credit_knowledge import build_knowledge, persist_metrics

    assessment.knowledge = build_knowledge(company, facts, rows, reviews)
    persist_metrics(assessment.knowledge, rows, reviews)
    from .campari_writeup import include_sector_findings

    include_sector_findings(assessment)
    if assessment.campari.management:
        from .management_interpretation import interpret_management

        management = assessment.campari.management
        management.automatic_draft = await interpret_management(rows, reviews, facility)
        if management.automatic_draft and management.automatic_draft.status == "draft":
            management.gaps = [
                gap
                for gap in management.gaps
                if gap
                != "Biographies are available, but a reviewed interpretation of their relevance is still needed."
            ]
    from .memo_context import apply_sections, build_packages, select_sections

    packages = build_packages(company, facility, assessment, rows, reviews)
    assessment.memo_context = await select_sections(packages, facility)
    apply_sections(assessment, assessment.memo_context)
    return assessment
