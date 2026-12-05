const { test } = require('node:test');
const assert = require('node:assert/strict');
const { mapRunTrace } = require('../agent_flow_studio/trace.js');

const nodes = [
  { id: 'front', kind: 'agent', name: 'Triage' },
  { id: 'orders', kind: 'agent', name: 'Orders' },
  { id: 'lookup', kind: 'tool', name: 'lookup_order' }
];
const edges = [
  { from: 'front', to: 'orders', kind: 'handoff' },
  { from: 'front', to: 'orders', kind: 'agent_as_tool', tool_name: 'ask_orders' },
  { from: 'orders', to: 'lookup', kind: 'tool' }
];
const flow = {nodes, edges};
const obs = (id,type,name,parentObservationId=null,extra={}) =>
  ({id,type,name,parentObservationId,...extra});
const trace = (...observations) => ({id:'run', observations});

test('maps actual parents through wrappers, including repeated tools, generations and handoffs', () => {
  const startTime = '2026-01-02T00:00:00.000Z';
  const endTime = '2026-01-02T00:00:01.123Z';
  const run = mapRunTrace(trace(
    obs('one','TOOL','lookup_order','chain',{startTime,endTime,level:'ERROR',input:'secret'}),
    obs('two','TOOL','lookup_order','chain'),
    obs('gen','GENERATION','response','orders'),
    obs('chain','CHAIN','function dispatch','orders'),
    obs('orders','AGENT','Orders'),
    obs('front','AGENT','Triage'),
    obs('hand','TOOL','handoff to Orders','front'),
    obs('delegate','TOOL','ask_orders','front')
  ),flow);
  assert.equal(run.steps[0].id, 'one');
  const step = Object.fromEntries(run.steps.map(s => [s.id,s]));
  for (const key of ['one','two']) {
    assert.equal(step[key].callerId,'orders');
    assert.equal(step[key].callerName,'Orders');
    assert.equal(step[key].nodeId,'lookup');
    assert.equal(step[key].edge,edges[2]);
  }
  assert.equal(step.one.durationMs,1123);
  assert.equal(step.one.level,'ERROR');
  assert.equal(step.two.durationMs,null);
  assert.equal(step.gen.callerId,'orders');
  assert.equal(step.gen.nodeId,null);
  assert.equal(step.gen.edge,null);
  assert.equal(step.hand.type,'HANDOFF');
  assert.equal(step.hand.edge,edges[0]);
  assert.equal(step.delegate.edge,edges[1]);
  assert.doesNotMatch(JSON.stringify(run),/secret/);
});

test('no invented routes, ambiguous names or attribution across unknown agent boundaries', () => {
  const ambiguous = {nodes: [...nodes,{id:'other',kind:'agent',name:'Orders'}],edges};
  const {steps} = mapRunTrace(trace(
    obs('a','AGENT','Triage'),
    obs('b','AGENT','Orders','a'),
    obs('t','TOOL','lookup_order','b'),
    obs('u','TOOL','lookup_order','a'),
    obs('v','TOOL','lookup_order','absent'),
    obs('g','GENERATION','response','v')
  ),ambiguous);
  assert.equal(steps[1].nodeId,null);
  assert.match(steps[1].reason,/multiple|ambiguous/i);
  assert.equal(steps[2].callerName,'Orders');
  assert.equal(steps[2].callerId,null);
  assert.equal(steps[2].edge,null);
  assert.equal(steps[3].edge,null);
  assert.equal(steps[4].callerId,null);
  assert.equal(steps[5].callerId,null);
  assert.match(steps[5].reason,/missing/i);
});

test('supports complete single-trace v2 pages and generic OpenInference spans', () => {
  const attr = attributes => ({metadata:{attributes},traceId:'run'});
  const run = mapRunTrace({data:[
    obs('a','SPAN','Agent execution',null,attr({'openinference.span.kind':'AGENT','agent.name':'Orders'})),
    obs('t','SPAN','call tool','a',attr({'openinference.span.kind':'TOOL','tool.name':'lookup_order'})),
    obs('g','SPAN','response','a',attr({'openinference.span.kind':'LLM'}))
  ],meta:{cursor:null}},flow);
  assert.equal(run.id,'run');
  assert.equal(run.steps[0].nodeId,'orders');
  assert.equal(run.steps[1].edge,edges[2]);
  assert.equal(run.steps[2].type,'GENERATION');
});

test('rejects ambiguous or incomplete input before showing the run', () => {
  const a = obs('a','AGENT','Orders','b');
  const b = obs('b','CHAIN','outer','a');
  for (const raw of [
    {id:'run', observations:['observation-id']}, trace(a,b),trace(a,a),
    trace({...a,traceId:'other'}),{data:[{...a,traceId:'run'}],meta:{cursor:'next'}},
    {data:[{...a,traceId:'one'},{...b,traceId:'two'}],meta:{cursor:null}}
  ]) assert.throws(() => mapRunTrace(raw,flow));
});

test('orders sub-millisecond SDK calls, placing parents first on exact ties', () => {
  const time = fraction => '2026-01-02T12:00:00.' + fraction + '+00:00';
  const {steps} = mapRunTrace(trace(
    obs('last','GENERATION','response','a',{startTime:time('123789')}),
    obs('first','TOOL','lookup_order','a',{startTime:time('123456'),endTime:time('123501')}),
    obs('a','AGENT','Orders',null,{startTime:time('123456')})
  ),flow);
  assert.deepEqual(steps.map(s=>s.id),['a','first','last']);
  assert.equal(steps[1].durationMs,0.045);
});

test('guardrail direction uses the source registration; duplicate tool aliases stay unresolved', () => {
  const guard = {id:'check',kind:'guardrail',name:'check_input'};
  const checkEdge = {from:'orders',to:'check',kind:'input_guardrail'};
  const otherAlias = {from:'front',to:'front',kind:'agent_as_tool',tool_name:'ask_orders'};
  const {steps} = mapRunTrace(trace(
    obs('a','AGENT','Orders'),
    obs('check','GUARDRAIL','check_input','a'),
    obs('f','AGENT','Triage'),
    obs('amb','TOOL','ask_orders','f')
  ),{nodes:[...nodes,guard],edges:[...edges,checkEdge,otherAlias]});
  assert.equal(steps[1].nodeId,guard.id);
  assert.equal(steps[1].edge,checkEdge);
  assert.equal(steps[3].callerId,'front');
  assert.equal(steps[3].nodeId,null);
  assert.equal(steps[3].edge,null);
  assert.match(steps[3].reason,/multiple/i);
});
