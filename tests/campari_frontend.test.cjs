const fs = require('node:fs');
const {createElement: element} = require('./frontend_helpers.cjs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');
const html = fs.readFileSync('agent/agent_ui/index.html', 'utf8');
const areas = ['character', 'ability', 'means', 'purpose', 'amount', 'repayment', 'insurance'];

test('CAMPARI renders seven areas and evidence as text with safe source links', () => {
  const panel = element('section');
  const section = {status:'insufficient_evidence', conclusion:'<img src=x onerror=alert(1)>',
    evidence:[{evidence_id:'ev_1', summary:'Reviewed excerpt', scope:'group', period:'2026-03-28', source_url:'https://example.com/filing#page=5'},
      {evidence_id:'ev_2', summary:'Untrusted URL', scope:'company', period:'2026-03-28', source_url:'javascript:alert(1)'}],
    risks:['Group cash is not borrower cash.'], questions:['Check scope'], missing_information:['Borrower support'], analyst_review:null};
  const campari = Object.fromEntries(areas.map(area => [area, section]));
  const safeUrl = html.slice(html.indexOf('  function safeUrl('), html.indexOf('  function safeUrl(') + html.slice(html.indexOf('  function safeUrl(')).indexOf('\n  }') + 4);
  const source = html.slice(html.indexOf('  function renderCampariAssessment('), html.indexOf('  function renderCreditAssessment('));
  const status = html.slice(html.indexOf('  function campariStatus('), html.indexOf('  function renderCampariReviews('));
  const context = vm.createContext({document:{createElement:element}, CAMPARI_AREAS:areas, URL, campari, panel});
  vm.runInContext(safeUrl + status + source + '\nrenderCampariAssessment(campari, panel);', context);
  const body = panel.children[0].children[0];
  assert.equal(body.children.length, 7);
  for (const row of body.children) {
    assert.equal(row.children[1].textContent, 'Insufficient evidence');
    const content = row.children[2];
    assert.equal(content.children[0].textContent, section.conclusion);
    assert.equal(content.children[0].innerHTML, undefined);
    const details = content.children[1];
    assert.equal(details.children[1].children[0].href, 'https://example.com/filing#page=5');
    assert.equal(details.children[2].children[0].href, undefined);
    assert.match(details.children[1].textContent, /group/);
  }
  campari.management = {borrower:'Borrower appointments only',
    strengths:[{text:'<img src=x onerror=alert(1)>', evidence_ids:['bio_1']}],
    gaps:['Verify borrower duties'], execution_risks:[{text:'Interim leadership', evidence_ids:['bio_2']}]};
  panel.children = [];
  vm.runInContext('renderCampariAssessment(campari, panel);', context);
  assert.equal(panel.children[0].textContent, 'Management assessment');
  assert.match(panel.children[2].textContent, /\[bio_1\]/);
  assert.equal(panel.children[2].innerHTML, undefined);
  assert.match(panel.children[4].textContent, /Interim leadership/);
  campari.management.automatic_draft = {message:'AI draft — not analyst approved', content:{
    strengths:[{text:'Relevant experience <script>bad</script>', evidence_id:'ev_1', quotation:'Reviewed excerpt'}],
    gaps:[], execution_risks:[]}};
  panel.children = [];
  vm.runInContext('renderCampariAssessment(campari, panel);', context);
  assert.match(panel.children[1].textContent, /not analyst approved/);
  assert.equal(panel.children[2].innerHTML, undefined);
  assert.equal(panel.children[3].children[1].textContent, 'Reviewed excerpt');
  assert.equal(panel.children[3].children[2].href, 'https://example.com/filing#page=5');
  campari.character = {...section, character_coverage:{
    evidenced:[{summary:'<script>published biography</script>', evidence_id:'bio_1'}],
    unchecked:['Credit conduct unchecked'], judgement_status:'pending', analyst_judgement:'Record a cited conclusion'
  }};
  panel.children = [];
  vm.runInContext('renderCampariAssessment(campari, panel);', context);
  const characterContent = panel.children.at(-1).children[0].children[0].children[2];
  const headings = characterContent.children.filter(item => item.tag === 'h4').map(item => item.textContent);
  assert.deepEqual(headings, ['Evidenced', 'Unchecked — not adverse findings', 'Analyst judgement — pending']);
  const biography = characterContent.children.find(item => item.textContent?.includes('<script>published biography'));
  assert.equal(biography.innerHTML, undefined);
  campari.ability = {...section, financial_coverage:{
    evidenced_findings:[{category:'risk', scope:'company', summary:'<script>profit change</script>', evidence_ids:['ev_1']}],
    unchecked:['Current trading unchecked'], judgement_status:'pending', analyst_judgement:'Assess the plan'
  }};
  panel.children = [];
  vm.runInContext('renderCampariAssessment(campari, panel);', context);
  const abilityContent = panel.children.at(-1).children[0].children[1].children[2];
  assert.match(abilityContent.children[0].textContent, /^Partial conclusion:/);
  assert.deepEqual(abilityContent.children.filter(item => item.tag === 'h4').map(item => item.textContent),
    ['Evidenced findings', 'Unchecked — not adverse findings', 'Analyst judgement — pending']);
  assert.equal(abilityContent.children.find(item => item.textContent?.includes('<script>profit change')).innerHTML, undefined);
  campari.purpose = {...section, financial_coverage:{
    supplied_inputs:[{provenance:'hypothetical_request', summary:'<script>stock purchases</script>', source_reference:''}],
    evidenced_findings:[], unchecked:['Verify use of proceeds'], judgement_status:'pending', analyst_judgement:'Assess the purpose'
  }};
  panel.children = [];
  vm.runInContext('renderCampariAssessment(campari, panel);', context);
  const purposeContent = panel.children.at(-1).children[0].children[3].children[2];
  assert.ok(purposeContent.children.some(item => item.textContent === 'Supplied inputs — not independently verified'));
  const supplied = purposeContent.children.find(item => item.textContent?.includes('<script>stock purchases'));
  assert.equal(supplied.innerHTML, undefined);
  assert.match(supplied.textContent, /hypothetical request/);
});

test('independent review confirmations survive but substantive edits invalidate affected reviews', () => {
  const elements = {case_reviewed:{checked:true}};
  for (const area of areas) elements[`cr_${area}_reviewed`] = {checked:true};
  const handlers = {};
  const context = vm.createContext({CAMPARI_AREAS:areas,
    memoForm:{elements, addEventListener(name, fn) { handlers[name] = fn; }},
    document:{getElementById() { return {}; }}
  });
  const source = html.slice(html.indexOf('  memoForm.addEventListener("input"'), html.indexOf('  memoForm.addEventListener("submit"'));
  vm.runInContext(source, context);
  handlers.input({target:{name:'cr_character_reviewed'}});
  assert.ok(Object.values(elements).every(value => value.checked));
  handlers.input({target:{name:'case_reviewed'}});
  assert.ok(Object.values(elements).every(value => value.checked));
  handlers.input({target:{name:'cr_character_rationale'}});
  assert.equal(elements.cr_character_reviewed.checked, false);
  assert.equal(elements.cr_ability_reviewed.checked, true);
  assert.equal(elements.case_reviewed.checked, true);
  handlers.input({target:{name:'amount_gbp'}});
  assert.ok(Object.values(elements).every(value => !value.checked));
});

test('narrative CAMPARI keeps ordered IDs below the write-up and hides raw excerpts', () => {
  const panel = element('section');
  const section = {status:'concern', conclusion:'Old duplicate conclusion', evidence:[{summary:'RAW EXCERPT'}],
    risks:['Retained risk'], questions:['Retained question'], missing_information:[],
    writeup:{paragraphs:[{label:'Assessment',text:'Profit weakened <script>unsafe</script>',evidence_ids:['ev_2']},
      {label:'Decision requirement',text:'Obtain current forecasts.',evidence_ids:[]}],evidence_ids:['ev_2','ev_1']}};
  const campari = Object.fromEntries(areas.map(area => [area, section]));
  const status = html.slice(html.indexOf('  function campariStatus('),html.indexOf('  function renderCampariReviews('));
  const source = html.slice(html.indexOf('  function renderCampariAssessment('),html.indexOf('  function renderCreditAssessment('));
  const context = vm.createContext({document:{createElement:element}, CAMPARI_AREAS:areas,campari,panel});
  vm.runInContext(status + source + '\nrenderCampariAssessment(campari,panel);',context);
  const content = panel.children[0].children[0].children[0].children[2];
  assert.equal(content.children[1].textContent, 'Profit weakened <script>unsafe</script>');
  assert.equal(content.children[1].innerHTML,undefined);
  assert.equal(content.children[4].tag,'details');
  assert.equal(content.children[4].open,undefined);
  assert.equal(content.children[4].children[0].textContent,'Evidence references (2)');
  assert.equal(content.children[4].children[1].textContent,'ev_2, ev_1');
  assert.equal(content.children[5].tag,'details');
  assert.equal(content.children[5].open,undefined);
  assert.ok(!JSON.stringify(content).includes('RAW EXCERPT'));
  assert.ok(!JSON.stringify(content).includes('Old duplicate conclusion'));
});
