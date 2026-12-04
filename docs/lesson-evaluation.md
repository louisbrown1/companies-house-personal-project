# Offline lesson evaluation

Lesson records in `lesson-proposals.json` describe reusable retrieval guidance,
its applicability, supporting observations and regression-test references.
They are proposals, not financial evidence. Neither this file nor the evaluator
is loaded by the live report workflow. A `verified` status requires test references
but is a review declaration, not proof that tests ran or permission to promote it.

From the repository root, with local Gemma running and its configuration in `.env`:

```powershell
uv run python -m agent.agent_ui.lesson_evaluation --cases tests/fixtures/lesson_cases.json.gz --lessons docs/lesson-proposals.json --output output/lesson-evaluation-new --repeats 2
```

Use a new output directory each time. The command permits only a loopback Gemma
endpoint. It makes no filing downloads or search requests. Existing source OCR
and document indexes are supplied by the fixture; every model arm has a new,
isolated selection cache. There is no mutation of global cache configuration.

The command compares the current packaged navigation runbook with an in-memory
overlay of applicable lesson guidance. It reuses the production Pydantic field
definitions, selector, section/page budgets, companion coverage and source
extractors. Only a single selection round is measured.
Opening pages and statement pages already retained by production remain available
to both arms; their recovery is not attributed to experimental guidance.
Baseline/candidate order alternates across repetitions. Neither answer quotations nor expected scope,
values or page targets are passed to Gemma.

`results.json` records input fingerprints, runbook manifests, lesson versions,
model identity, selected pages, attempts, tokens (and whether usage is complete),
runtime, per-target outcomes and paired totals. Completed arms survive an
interruption. Model failures are recorded and the command exits nonzero when an
arm failed; missing evidence is a measured outcome, not a command failure.

## Included source checks

The compressed fixture contains saved indexes and selected OCR source pages:

- Barclays Bank UK PLC, 31 December 2025: group CET1 of 14.5%, liquidity framework
  narrative and the related-party consolidation explanation.
- B&M Retail Limited, 28 March 2026: the margin explanation and maturing-deposit
  passage, both with company scope established by the existing extractor.

Source references and PDF hashes are retained in each case. The B&M index was
rebuilt using navigation-v11 against its cached PDF. Expected disclosures must
pass existing source validators before either arm starts. Repeated title variants
can share an indexed ID only when their location and scope hint agree.

## Interpretation and review

This is a development-set retrieval experiment. It does not measure all report
figures, full-report precision, discovery time or generalisation to unseen issuers.
Selected pages without source excerpts in the fixture are listed explicitly.
Liquidity-framework recovery is a narrative target; it does not validate LCR.

Count correct targets, missing targets and wrong scope/value separately. A better
retrieval result is insufficient to change financial validators. Compare runtime
and tokens as costs, and use repeated runs before attributing a change to guidance.
Before promoting a proposal, review the source evidence, add a passing regression,
and evaluate other issuers/layouts under the same limits. Change the relevant OKF
runbook through ordinary code review and update `learnings.md`; this command has
no promotion operation and never changes lesson status automatically.

## Recorded development experiment, 20 November 2026

Local `gemma4-e2b,gpu,8192`, two repeats per arm, with fresh selection caches:

| Case | Current guidance, per repeat | Candidate, per repeat | Model calls across two repeats |
| --- | --- | --- | --- |
| Barclays | 3/3 correct targets | 2/3 correct targets | 2 baseline; 2 candidate |
| B&M | 2/2 correct targets | 2/2 correct targets | 4 baseline; 2 candidate |

No scored target had an incorrect accepted scope/value. The Barclays candidate
missed the liquidity-framework passage in both repeats, so it should not be
promoted. B&M retained both targets while avoiding one retry per repeat; aggregate
prompt tokens fell from 8,042 to 4,298. This is a promising efficiency observation,
not evidence of wider extraction accuracy. Both records remain proposed and live
runbooks are unchanged. The detailed local artifact is
`output/lesson-evaluation-20261120-final/results.json`.

The earlier `output/lesson-evaluation-20261120` artifact used retrieval-only scoring
and incorrectly treated B&M's retained opening-page passage as missing. It is
superseded by the final artifact above and must not be used for coverage claims.
