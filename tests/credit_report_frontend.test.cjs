const fs = require('node:fs');
const {createElement: element, flatten} = require('./frontend_helpers.cjs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');
const html = fs.readFileSync('agent/agent_ui/index.html','utf8');

test('multi-year report keeps missing values, scopes, qualifications and IDs distinct', () => {
  const panel=element('section');
  const point=(period,value,id)=>({period,value,evidence_ids:[id],versions:[{evidence_id:id,filing_period:period,value}],qualification:'',status:'verified'});
  const company={metric:'revenue',scope:'company',currency:'GBP',accounting_basis:'reported',unit:'GBP',
    points:[point('2024-03-30',1000000,'ev_1'),point('2026-03-28',null,'ev_2')],
    movements:[{status:'withheld',qualification:'Missing source',percentage_change:null,absolute_change:null}]};
  const group={...company,scope:'group',points:[point('2025-03-29',9000000,'ev_3')],movements:[]};
  const p={title:'Source-linked movement',text:'<script>not markup</script>',evidence_ids:['ev_2','ev_1']};
  const assessment={financial_history:{series:[company,group],gaps:['Only two periods']},
    credit_report:{credit_view:'Defer pending information',comparison_basis:'Historical only',strengths:[],concerns:[],movements:[p],group_movements:[{title:"Group context",text:"Not the standalone borrower",evidence_ids:["ev_3"]}],liquidity:p}};
  const source=html.slice(html.indexOf('  function renderCreditReport('),html.indexOf('  function renderCreditAssessment('));
  vm.runInNewContext(source+'\nrenderCreditReport(assessment,panel);',{document:{createElement:element},assessment,panel});
  const nodes=flatten(panel);
  assert.deepEqual(nodes.filter(n=>n.tag==='caption').map(n=>n.textContent),['company · GBP · reported','group · GBP · reported']);
  assert.ok(nodes.some(n=>n.textContent==='—'));
  assert.ok(nodes.some(n=>n.textContent==='Not the standalone borrower'));
  assert.ok(nodes.some(n=>n.textContent==='Evidence IDs (reading order): ev_3'));
  assert.ok(nodes.some(n=>n.textContent==='Withheld: Missing source'));
  assert.ok(nodes.some(n=>n.textContent==='Evidence IDs (reading order): ev_2, ev_1'));
  assert.ok(nodes.filter(n=>n.textContent==='<script>not markup</script>').every(n=>n.innerHTML===undefined));
});
