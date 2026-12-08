const { test } = require('node:test');
const assert = require('node:assert/strict');
const { currentReviewRoute } = require('../agent_flow_studio/git-review.js');

test('navigate only to a unique route in the compared workflow and variant', () => {
  const source = {path: 'router.py'};
  const nodes = [
    {id: 'orders', name: 'Orders', source, builder: 'triage'},
    {id: 'complaints', name: 'Complaints', source, builder: 'triage'}
  ];
  const edge = {from: 'orders', to: 'complaints', kind: 'handoff'};
  const workflow = {id: 'source:router.py', nodes, edges: [edge],
    variants: [{name: 'TRIAGE', edges: [edge]}, {name: 'BASELINE', edges: []}]};
  const change = {workflow: 'router.py', variant: 'TRIAGE', from: 'Orders', to: 'Complaints',
    fromBuilder: 'triage', toBuilder: 'triage', fromPath: 'router.py', toPath: 'router.py',
    kind: 'handoff', toolName: ''};
  const match = overrides => currentReviewRoute([workflow], {...change, ...overrides});
  assert.equal(match({}).edge, edge);
  const deep = {...workflow, id: 'deepagents:router.py'};
  assert.equal(currentReviewRoute([workflow, deep], {...change, workflowId: deep.id}).workflow, deep);
  assert.equal(match({variant: ''}).edge, edge);
  for (const overrides of [{variant: 'BASELINE'}, {variant: 'missing'}, {workflow: 'other.py'},
    {fromBuilder: 'another_builder'}, {toPath: 'other.py'}, {kind: 'agent_as_tool'}, {toolName: 'alias'}]) {
    assert.equal(match(overrides), null);
  }
  workflow.variants[0].edges.push({...edge});
  assert.equal(match({}), null);
});
