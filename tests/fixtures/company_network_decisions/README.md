# Companies House network decisions

`train/` contains 50 JSON case files and `test/` contains 10. Each is a
synthetic underwriting research decision with one expected next action.
The scenarios model control notifications, officer appointments, filing
disclosures, registered charges, identity checks and decisions to stop.
They contain no real borrower or officer records. Barclays and B&M remain
available for a separate evaluation using real filings.

Use only `input.state` and `input.questions` as the Vega typed-choice input.
`target.action` is the supervised label. `target.rationale` explains the label
for reviewers. Keep the rationale, file name and other metadata out of the
prompt. `stop` is available in every menu. The correct action was shuffled
among the eligible options.

The test cases have separately written prompts and evidence snapshots.
They share the same action vocabulary and task families as training. They
measure performance on synthetic scenarios. Keep them out of training,
checkpoint selection and threshold calibration.

The existing fitted head uses the report planner's action vocabulary.
Use the separate offline benchmark to fit and reload an uncalibrated
company-network head, then compare it with the running loopback Gemma server:

```powershell
$env:OMP_NUM_THREADS = "1"
$env:MKL_NUM_THREADS = "1"
tmp/vega-env/Scripts/python.exe -m agent.agent_ui.company_network_benchmark vega tests/fixtures/company_network_decisions output/company-network-new
.venv/Scripts/python.exe -m agent.agent_ui.company_network_benchmark gemma tests/fixtures/company_network_decisions output/company-network-new
```

The benchmark fits on all 50 training cases with three training-only
cross-validation folds. It saves and reloads the separate head before scoring
the test split. Each model gets the same eligible options in the same order,
and one untimed warm-up on a training case. Reported test latency is local
request-to-choice time. The two model results and the review-only head are
saved under the output directory. The live planner and its head stay unchanged.

`manifest.json` records label counts and SHA-256 hashes. Validate the split
with `uv run --locked pytest -q tests/test_company_network_decisions.py`.
