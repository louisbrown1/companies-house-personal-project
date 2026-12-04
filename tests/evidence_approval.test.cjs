const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');

test('bulk evidence approval preserves corrections and exclusions and tracks mixed state', () => {
  const html = fs.readFileSync('agent/agent_ui/index.html', 'utf8');
  const source = html.slice(html.indexOf('  const memoApproveAll ='), html.indexOf('  function openMemo('));
  const elements = new Map();
  let choices = ['', 'confirmed', 'corrected', 'excluded'].map(value => ({value}));
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, {
        textContent: '', handlers: {},
        addEventListener(event, handler) { this.handlers[event] = handler; }
      });
      return elements.get(id);
    },
    querySelectorAll() { return choices; }
  };
  const context = vm.createContext({document});
  vm.runInContext(source + '\nsyncEvidenceApproval();', context);
  const toggle = elements.get('memoApproveAll');
  assert.equal(toggle.indeterminate, true);
  toggle.checked = true;
  toggle.handlers.change();
  assert.deepEqual(choices.map(choice => choice.value), ['confirmed', 'confirmed', 'corrected', 'excluded']);
  assert.equal(toggle.checked, true);
  assert.equal(toggle.indeterminate, false);
  assert.equal(elements.get('memoStatus').textContent, 'Unsaved changes.');
  assert.equal(elements.get('memoDraft').textContent, '');
  choices[0].value = '';
  elements.get('memoRows').handlers.change();
  assert.equal(toggle.indeterminate, true);
  toggle.checked = false;
  toggle.handlers.change();
  assert.deepEqual(choices.map(choice => choice.value), ['', '', 'corrected', 'excluded']);
  for (const remaining of [[], [{value: 'excluded'}, {value: 'corrected'}]]) {
    choices = remaining;
    elements.get('memoRows').handlers.change();
    assert.equal(toggle.disabled, true);
    assert.equal(toggle.checked, false);
    assert.equal(toggle.indeterminate, false);
  }
});
