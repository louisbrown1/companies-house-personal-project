# Companies House control versus identity

These 26 cases use Companies House public API responses captured on
5 December 2026. The new head fits on the original 50 synthetic cases
plus 16 real training cases. Ten fresh companies make up the holdout.
Within the real cases, companies and recorded controller identifiers
are disjoint across splits. The earlier Barclays and B&M case companies
and their identified control entities are outside both splits.

The cases distinguish a company's registered name, legal form, previous
names or incorporation date from the identity, dates and powers of its
disclosed controllers. Each case offers the same three actions in shuffled
order. The benchmark projects the requested facts from the resource
chosen by the model. An identity check cannot supply a control fact,
and the control record cannot supply the entity's profile history.
The snapshot preserves source URLs and relevant fields. Personal PSC
names and identifiers are omitted.

Use the offline Vega environment to fit and run both Vega heads, then
score the same holdout with a loopback Gemma endpoint:

```powershell
$env:OMP_NUM_THREADS = "1"
$env:MKL_NUM_THREADS = "1"
$originalHead = "output/company-network-vega-20261205/head"
tmp/vega-env/Scripts/python.exe -m agent.agent_ui.company_network_control_benchmark vega output/control-benchmark-new --original-head $originalHead
.venv/Scripts/python.exe -m agent.agent_ui.company_network_control_benchmark gemma output/control-benchmark-new --original-head $originalHead
```

The test split is read after fitting and saving the separate head. All
three arms see identical prompts and menus. Reported latency covers
warm model selection and local transport where applicable. It excludes
registry fetches, fitting and the warm-up case. This holdout tests one
choice between two evidence types, with an option to stop.
