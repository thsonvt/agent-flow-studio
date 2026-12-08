const { test } = require('node:test');
const assert = require('node:assert/strict');
const { factsForRole } = require('../agent_flow_studio/harness-overview.js');

test('a tool, its approval, and its role restriction come from the same action', () => {
  const action = {layer: 'actions', title: 'Publish article', action: 'publish', roles: ['editor'],
    evidence: 'code', sources: [{path: 'policy.py', line: 8}]};
  const gate = {layer: 'boundaries', title: 'Pause for review', action: 'publish', evidence: 'code'};
  const handbook = {layer: 'boundaries', title: 'Written review guidance', evidence: 'instruction'};
  const facts = [action, gate, handbook], roles = new Map([['publish', ['editor']]]);
  assert.deepEqual(factsForRole(facts, 'editor', roles), facts);
  const visible = factsForRole(facts, 'reader', roles);
  assert.deepEqual(visible.map(fact => fact.title), ['Written review guidance', 'Role limit · Publish article']);
  assert.equal(visible[1].detail, 'The application gives this action to Editor only.');
  assert.deepEqual(visible[1].sources, action.sources);
  assert.deepEqual(factsForRole([action, handbook], 'editor', roles), [action, handbook]);
});
