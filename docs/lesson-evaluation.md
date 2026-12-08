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

## Propose–Probe–Compose pilot

The pilot takes authored proposals from `lesson-pilot-proposals.json` and requires
exactly one applicable proposal per case. The Barclays edit focuses on navigating
to the liquidity-risk framework. The B&M edit reprises the earlier retail guidance.
Run two paired repeats with local Gemma from the repository root:

```powershell
uv run --locked python -m agent.agent_ui.lesson_evaluation --pilot --cases tests/fixtures/lesson_cases.json.gz --lessons docs/lesson-pilot-proposals.json --output output/lesson-pilot-new --repeats 2
```

The probe uses the production selector and source validators. Each candidate must
preserve every target recovered by its paired baseline, with zero incorrect
accepted targets and successful selector runs. A proposal qualifies if it
recovers more targets, uses fewer model calls, or, with equal calls and complete
usage data, uses fewer total tokens. Runtime is reported as a descriptive measure.

`pilot.json` records the probe decisions and composed lesson set. The evaluator
uses fresh caches to replay that set against new baseline runs for the selected
cases. Cases without a qualifying edit keep baseline guidance in the composition.
`probe/results.json` and, when there is a composition, `compose/results.json`
contain the full paired runs. Both stages use the same development fixtures.
Promotion would require source-disjoint issuers and layouts.

### Local Gemma probe, 5 December 2026

Using `gemma4-e2b,gpu,8192`, with totals over two repeats per arm:

| Case | Correct targets, baseline → edit | Gemma calls | Prompt tokens | Selector time |
| --- | --- | --- | --- | --- |
| Barclays | 6/6 → 6/6 | 4 → 2 | 14,528 → 7,584 | 88.4s → 45.3s |
| B&M | 4/4 → 4/4 | 4 → 2 | 8,042 → 4,298 | 58.7s → 30.9s |

Every scored target was recovered with the expected evidence. Both edits
qualified for the offline composition on model-call savings. The fresh-cache
composition replay reproduced the coverage, call and token counts in the
table. Replay selector time fell from 78.0s to 45.8s for Barclays and from 55.3s
to 31.8s for B&M. The local run is under `output/lesson-pilot-20261205`.

### Held-out replay, 5 December 2026

Replay the exact composition from the pilot against three other issuers, with
two paired repeats and a clean cache per arm. The local input snapshot uses
saved OCR for the six target pages and the same saved navigation index for
both arms of each filing. The banks use navigation-v7 and M&S uses v12.
Issuer identities and filing hashes are distinct from the development set.
Each target passes the evaluator's source checks before either arm runs.

| Issuer and filing period | Layout exercised | Scored PDF pages |
| --- | --- | --- |
| Allica Bank Limited, 31 December 2025 | Standalone liquidity-risk section and consolidation policy in separate notes | 153, 95 |
| Chetwood Financial Limited, 31 March 2025 | Liquidity buffer inside a wider risk-management section and a related-party note | 75, 83 |
| Marks and Spencer plc, 28 March 2026 | Opening trading review and a separate company cash flow statement | 6, 98 |

Both M&S pages are retained before selection in both arms. The case compares
call cost and overall scored coverage. The bank targets test retrieval from
pages outside the retained set. The liquidity targets are narrative passages.

```powershell
uv run --locked python -m agent.agent_ui.lesson_evaluation --cases output/lesson-heldout-inputs-20261205/cases.json.gz --lessons output/lesson-heldout-inputs-20261205/composed-lessons.json --output output/lesson-heldout-new --repeats 2
```

The completed local run used `gemma4-e2b,gpu,8192`. Figures are totals
across two repeats for each arm.

| Issuer | Correct targets, baseline → composition | Model calls | Prompt tokens |
| --- | --- | --- | --- |
| Allica | 2/4 → 2/4 | 2 → 2 | 5,154 → 5,330 |
| Chetwood | 2/4 → 2/4 | 4 → 4 | 10,304 → 10,334 |
| M&S | 4/4 → 4/4 | 2 → 2 | 3,564 → 3,788 |

Every paired run agreed on which targets it recovered. Both arms missed
Allica's consolidation-policy passage and Chetwood's liquidity-buffer passage
in both repeats. Neither arm selected those pages. The pilot's call savings
did not carry over to this set. The results are in
`output/lesson-heldout-20261205/results.json`.

### Offline companion-heading experiment, 5 December 2026

The held-out retrieval traces show two different heading gaps:

- **Allica.** The model chose the related-party note on page 165 and Other
  Assets on pages 120–121. The consolidation policy is on page 95, inside
  the indexed pages 94–95 for Material Accounting Policies and Basis of
  Preparation. The initial request ranked those headings 19th and 17th,
  behind the two selected notes at 7th and 10th. Neither heading matched
  a baseline related-party companion.
- **Chetwood.** The model chose Liquidity Risk – Asset Encumbrance on pages
  78–81. The buffer is on page 75 inside note 36, Risk Management, indexed on
  pages 68–77. The initial request ranked Asset Encumbrance 4th and Risk
  Management 42nd. The baseline liquidity companions did not match the
  broader heading. Both original arms retried after Gemma returned a
  duplicate section ID for LCR.

The experiment adds the observed policy and risk heading families to the
candidate's companion lookup after Gemma returns its plan. Both arms use the
same packaged prompt, field definitions for model selection, and source
validators. The candidate uses the existing per-section and total page caps.
Its extra pages are retrieval candidates and provide evidence only if the
source extractor validates the passage.

```powershell
uv run --locked python -m agent.agent_ui.lesson_evaluation --bank-companions --cases output/lesson-heldout-inputs-20261205/bank-cases.json.gz --output output/lesson-bank-companions-new --repeats 2
```

Local `gemma4-e2b,gpu,8192` reproduced both baseline misses and recovered
both passages with the candidate in each repeat:

| Issuer | Correct targets over two repeats, baseline → candidate | Model calls | Additional pages per candidate run |
| --- | --- | --- | --- |
| Allica | 2/4 → 4/4 | 2 → 2 | 94–95 |
| Chetwood | 2/4 → 4/4 | 4 → 4 | 68–75 |

Prompt and response token counts matched in every pair. No previously selected
pages were dropped, and no scored target was incorrect. Chetwood's additional
range ends at page 75 under the eight-page section cap. The experiment was
designed against these misses and the source fixture scores only the frozen
target pages. The result is in `output/lesson-bank-companions-20261205/results.json`.

### Fresh held-out bank companion replay, 5 December 2026

The same companion-heading experiment was rerun on three issuers outside the
development pilot, composed-guidance holdout and two-bank retrieval diagnosis.
Saved navigation-v7 indexes and OCR were frozen before the replay. Filing
identity was verified against the saved cover and reporting-period evidence.
Every target passed the source extractor on its frozen page and fell outside
the opening and statement pages retained by both arms.

| Issuer and filing period | Layout tested | Scored PDF pages |
| --- | --- | --- |
| Starling Bank Limited, 31 March 2026 | Related-party policy on a continuation indexed under an intervening credit-loss heading, and a separate intercompany note | 157, 192 |
| Monzo Bank Limited, 31 March 2026 | Accounting-policies note and explicitly headed liquidity-risk and related-party notes | 127, 158, 189 |
| Tandem Bank Limited, 31 December 2025 | Liquidity-risk continuation falls after the indexed parent Risk Management range | 56 |

```powershell
uv run --locked python -m agent.agent_ui.lesson_evaluation --bank-companions --cases output/lesson-bank-companions-fresh-inputs-20261205/cases.json.gz --output output/lesson-bank-companions-fresh-new --repeats 2
```

Local `gemma4-e2b,gpu,8192` completed two paired repeats. The table sums
targets, calls and selected pages across the repeats.

| Issuer | Correct targets, baseline → candidate | Model calls | Selected pages |
| --- | --- | --- | --- |
| Starling | 2/4 → 2/4 | 2 → 2 | 12 → 18 |
| Monzo | 4/6 → 4/6 | 2 → 2 | 8 → 8 |
| Tandem | 2/2 → 2/2 | 2 → 2 | 16 → 16 |
| **Total** | **8/12 → 8/12** | **6 → 6** | **36 → 42** |

All pairs recovered the same targets with zero incorrect scores. In each
Starling repeat, the candidate added pages 146–150 and displaced pages 178
and 182 when the two policy sections used both companion slots. Neither arm
reached the policy on page 157. Both Monzo arms missed the policy on page 127.
Tandem already retrieved its liquidity continuation in the baseline. The
scored excerpts do not measure coverage on the displaced Starling pages.
Full results are in `output/lesson-bank-companions-fresh-20261205/results.json`.

### Offline policy continuation replay, 5 December 2026

The candidate starts with the normal selected and companion pages. When
related-party evidence is requested, it can append one observed numbered
accounting-policy note. Its range starts at the indexed policy heading and
ends before the next sequential note number, capped at ten pages and the
remaining total retrieval budget. If that successor is absent, the original
indexed end applies. The candidate can cross intervening numbered list
headings without using another companion slot or sending any new model
request. Both arms use the same prompts and source validators.

Starling's policy note 4 starts on page 149 and is split by intervening
numbered paragraphs. Note 5 starts on page 159, so the append includes the
target on page 157. Monzo's plain Accounting Policies heading starts on page
127. Note 2 starts on page 134. The rule was designed against Starling and
Monzo, with the cap chosen
to cover the observed policy range in Starling.

```powershell
uv run --locked python -m agent.agent_ui.lesson_evaluation --bank-policy-continuation --cases output/lesson-bank-companions-fresh-inputs-20261205/policy-cases.json.gz --output output/lesson-bank-policy-continuation-new --repeats 2
```

Local `gemma4-e2b,gpu,8192` completed both paired repeats for Starling and
Monzo. Totals across the repeats are below.

| Issuer | Correct targets, baseline → candidate | Model calls | Selected pages |
| --- | --- | --- | --- |
| Starling | 2/4 → 4/4 | 2 → 2 | 12 → 32 |
| Monzo | 4/6 → 6/6 | 2 → 2 | 8 → 22 |
| **Total** | **6/10 → 10/10** | **4 → 4** | **20 → 54** |

Every baseline page was retained. Per repeat the candidate added pages
149–158 at Starling and 127–133 at Monzo. Token counts matched within all
pairs and all scored targets were correct in the candidate. This replay
measures the retrieval fix on the filings used to design it. The optional
Tandem control was stopped after the requested pairs completed. The verified
requested-case report is
`output/lesson-bank-policy-continuation-20261205/requested-results.json`.

### Fresh held-out policy continuation replay, 5 December 2026

Aldermore Bank PLC (30 June 2026) and Persia International Bank PLC
(31 March 2025) are separate issuers and PDFs from the prior lesson
experiments. Both identities passed the existing source checks. The replay
used their saved navigation-v7 indexes, the packaged bank runbook, normal
related-party companions, and independent caches for one paired run per
filing. It uses the same offline append function as the earlier replay.

Both filings place the reviewed related-party disclosure beyond their
accounting-policy section. Aldermore uses a separate transactions
continuation with a table and repayment prose on PDF page 114. Its policy
range is already indexed on pages 60–66. Persia's related-party paragraph
spans lines in note 30 on PDF page 81. Its indexed policy range ends on
page 43, and the experimental continuation can reach page 49 under the cap.

The source passages were verified on rendered PDF pages and frozen before
selection. The replay checks retrieval of those pages separately from
recognition of the exact passage by the production extractor. This
measures page preservation and overhead on these two layouts. It does
not include a scored related-party disclosure inside a policy range.

```powershell
$env:PYTHONPATH = (Get-Location).Path
uv run --locked python output/lesson-bank-policy-fresh-inputs-20261205/replay.py output/lesson-bank-policy-fresh-new
```

The local Gemma run completed both pairs:

| Issuer | Verified disclosure pages reached, baseline → candidate | Exact passages extracted | Gemma calls | Selected pages | Candidate additions | Displaced |
| --- | --- | --- | --- | --- | --- | --- |
| Aldermore | 1/1 → 1/1 | 0 → 0 | 1 → 1 | 3 → 10 | 60–66 | 0 |
| Persia International | 1/1 → 1/1 | 0 → 0 | 1 → 1 | 3 → 13 | 40–49 | 0 |

Each candidate preserved its baseline plan and selected pages. Both arms
reached the two reviewed passages, and the existing extractor did not emit
either exact passage. The append added 17 pages across the two filings
without additional calls or a coverage gain on these targets.
See `output/lesson-bank-policy-fresh-20261205/results.json`.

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
