const fs = require('node:fs');
const {createElement, flatten} = require('./frontend_helpers.cjs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');
function setup() {
  const element = tag => ({...createElement(tag), attrs:{}, events:{},
    setAttribute(k,v){this.attrs[k]=v;},
    addEventListener(k,fn){this.events[k]=fn;},
    contains(target){return this===target || this.children.some(n=>n.contains(target));},
    replaceChildren(){this.children=[];}, focus(){this.focused=true;}
  });
  const context = {document:{createElement:element},URL};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('agent/agent_ui/report-boards.js','utf8'),context);
  return {api:context.ReportBoards, element};
}
test('signed bars retain exact labels and reject executable source links',()=>{
  const {api}=setup();
  const card=api.chart({kind:'period_bars',metric:'<script>profit</script>',scope:'company',accounting_basis:'reported',currency:'GBP',unit:'GBP',status:'qualified',qualification:'Duration unknown',points:[
    {period:'2024',value:'-1000000',evidence_ids:['a'],source_urls:['javascript:alert(1)'],excerpts:{a:'<img src=x>'}},
    {period:'2025',value:'3000000',evidence_ids:['b'],source_urls:['https://example.com/accounts#page=5']}
  ]});
  const nodes=flatten(card);
  assert.ok(nodes.some(n=>n.textContent==='GBP -1m'));
  assert.ok(nodes.some(n=>n.textContent==='GBP 3m'));
  assert.equal(nodes.filter(n=>n.tag==='a').length,1);
  assert.ok(nodes.some(n=>n.className==='chart-bar negative' && n.style.width==='25%'));
  assert.ok(nodes.some(n=>n.className==='chart-bar' && n.style.left==='25%' && n.style.width==='75%'));
  assert.ok(nodes.some(n=>n.textContent==='Qualified comparison. Duration unknown'));
  assert.ok(nodes.every(n=>n.innerHTML===undefined));
});
test('research routes peers, financials and uncertainty without discarding unknown sections',()=>{
  const {api}=setup();
  assert.equal(api.sectionBoard('Financial peer comparison'),2);
  assert.equal(api.sectionBoard('Separately identified parent-group benchmark'),2);
  assert.equal(api.sectionBoard('Financial Health'),1);
  assert.equal(api.sectionBoard('Uncertainty and Limitations'),4);
  assert.equal(api.sectionBoard('Customer sentiment'),3);
  assert.equal(api.sectionBoard('New unfamiliar heading'),0);
});
test('credit boards support keyboard selection and scope switches',()=>{
  const {api,element}=setup(); const root=element('main');
  const point={title:'Liquidity',text:'Historical only',evidence_ids:[]};
  const a={required_information:[],credit_report:{credit_view:'Defer',strengths:[],concerns:[],liquidity:point,comparison_basis:'Separate scopes',movements:[],group_movements:[],dashboard:{charts:[],gaps:['Unavailable']}}};
  api.credit(a,root,()=>{},()=>{});
  const tabs=flatten(root).filter(n=>n.attrs.role==='tab');
  const panels=flatten(root).filter(n=>n.attrs.role==='tabpanel');
  assert.equal(tabs.length,4); assert.equal(panels[0].hidden,false);
  tabs[0].events.keydown({key:'ArrowRight',preventDefault(){}});
  assert.equal(panels[1].hidden,false); assert.equal(panels[0].hidden,true);
  assert.equal(tabs[1].attrs['aria-selected'],'true'); assert.equal(tabs[1].focused,true);
});
test('preparation boards preserve form controls and reveal invalid hidden inputs',()=>{
  const {api,element}=setup(); const form=element('form');
  const nodes=['fieldset','fieldset','label','details','div'].map(element);
  nodes.forEach((node,i)=>{node.classList={contains:name=>name==='toolbar' && i===4};});
  const input=element('input'); nodes[0].append(input); form.append(...nodes);
  api.prepareForm(form);
  const tabs=flatten(form).filter(n=>n.attrs.role==='tab');
  const panels=flatten(form).filter(n=>n.attrs.role==='tabpanel');
  assert.equal(panels[0].children[0],nodes[0]);
  assert.equal(panels[1].children[0],nodes[1]);
  assert.equal(form.children.at(-1),nodes[4]);
  tabs[1].events.click(); assert.equal(panels[0].hidden,true);
  form.events.invalid({target:input}); assert.equal(panels[0].hidden,false);
});
