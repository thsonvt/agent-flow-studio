// Map one Langfuse trace to the active source graph. Only structural fields leave this function.
function mapRunTrace(raw, flow) {
  const page = !Array.isArray(raw?.observations) && Array.isArray(raw?.data);
  const rows = page ? raw.data : raw?.observations;
  if (!Array.isArray(rows) || !rows.length)
    throw new Error('Select a Langfuse trace containing observation objects.');
  if (rows.length > 2000) throw new Error('A trace can contain up to 2,000 observations.');
  if (page && raw.meta?.cursor) throw new Error('This observations page is incomplete. Load the run by trace ID.');
  const id = page ? rows[0]?.traceId : raw.id;
  function isText(value) { return typeof value === 'string' && value.trim().length > 0; }
  // The Agents SDK records microseconds, which Date.parse alone would discard.
  function timeMicros(value) {
    if (!isText(value)) return NaN;
    const fraction = value.match(/\.\d{3}(\d{1,3})/);
    return Date.parse(value) * 1000 + Number((fraction?.[1] || '').padEnd(3,'0'));
  }
  if (!isText(id)) throw new Error('The trace needs an ID.');
  const records = new Map();
  for (const row of rows) {
    if (!isText(row?.id) || !isText(row.type))
      throw new Error('Each observation needs an ID and type. Import full observations, including their parent IDs.');
    if ((page || row.traceId != null) && row.traceId !== id)
      throw new Error('Select observations belonging to one trace.');
    if (records.has(row.id)) throw new Error('The trace contains duplicate observation IDs.');
    if (row.parentObservationId != null && !isText(row.parentObservationId))
      throw new Error('Invalid parent observation ID.');

    function attribute(key) {
      const value = row.metadata?.attributes?.[key] ?? row.metadata?.[key];
      return isText(value) ? value : null;
    }
    let type = row.type.toUpperCase();
    if (type === 'SPAN') type = attribute('openinference.span.kind')?.toUpperCase() || type;
    if (type === 'LLM') type = 'GENERATION';
    let name = isText(row.name) ? row.name : null;
    if (type === 'AGENT') name = attribute('agent.name') || attribute('graph.node.id') || name;
    if (type === 'TOOL' || type === 'RETRIEVER') name = attribute('tool.name') || name;
    if (type === 'TOOL' && name?.startsWith('handoff to ')) type = 'HANDOFF';
    const start = timeMicros(row.startTime);
    const end = timeMicros(row.endTime);
    const durationMs = end >= start ? (end - start) / 1000 : null;
    const level = ['WARNING','ERROR','DEBUG'].includes(row.level) ? row.level : 'DEFAULT';
    const step = {id:row.id, type, name:name || 'Unnamed observation', callerName:null, callerId:null,
      nodeId:null, edge:null, durationMs, level, reason:null};
    records.set(row.id, {name, parent:row.parentObservationId, start, step, children:[]});
  }

  const byKind = new Map();
  for (const node of flow.nodes) {
    if (!byKind.has(node.kind)) byKind.set(node.kind,new Map());
    const names = byKind.get(node.kind);
    if (!names.has(node.name)) names.set(node.name,[]);
    names.get(node.name).push(node.id);
  }
  const outgoing = new Map();
  for (const edge of flow.edges) {
    if (!outgoing.has(edge.from)) outgoing.set(edge.from,[]);
    outgoing.get(edge.from).push(edge);
  }

  // Walk parent links before children even when the exporter returns children first.
  const queue = [];
  for (const record of records.values()) {
    const parent = records.get(record.parent);
    if (parent) parent.children.push(record);
    else queue.push(record);
  }
  for (let i = 0; i < queue.length; i++) {
    const record = queue[i], step = record.step;
    record.treeOrder = i;
    const parent = records.get(record.parent);
    record.owner = parent?.step.type === 'AGENT' ? parent : parent?.owner;
    record.missing = parent ? parent.missing : record.parent != null;
    const owner = record.owner;
    step.callerName = owner?.name || null;
    step.callerId = owner?.step.nodeId || null;

    let kind, edgeKinds = [];
    let targetName = record.name;
    switch (step.type) {
      case 'AGENT': kind = 'agent'; break;
      case 'HANDOFF':
        kind = 'agent';
        targetName = targetName?.startsWith('handoff to ') ? targetName.slice('handoff to '.length) : null;
        edgeKinds = ['handoff'];
        break;
      case 'TOOL': case 'RETRIEVER': kind = 'tool'; edgeKinds = ['tool']; break;
      case 'GUARDRAIL': kind = 'guardrail'; edgeKinds = ['input_guardrail','output_guardrail']; break;
    }
    const reasons = [];
    if (kind) {
      const available = outgoing.get(step.callerId) || [];
      const candidates = new Set(byKind.get(kind)?.get(targetName) || []);
      const aliases = kind === 'tool' && targetName
        ? available.filter(e => e.kind === 'agent_as_tool' && e.tool_name === targetName) : [];
      for (const alias of aliases) candidates.add(alias.to);
      if (candidates.size === 1) {
        step.nodeId = candidates.values().next().value;
        const edges = available.filter(e => e.to === step.nodeId &&
          (edgeKinds.includes(e.kind) || aliases.includes(e)));
        if (edges.length === 1) step.edge = edges[0];
        else if (edgeKinds.length && step.callerId)
          reasons.push(edges.length ? 'Multiple source relationships match.' : 'No matching source relationship.');
      } else {
        reasons.push(candidates.size ? 'Multiple source components match this name.' : 'No matching source component.');
      }
    }
    if (owner && !step.callerId) reasons.push('Caller has no unique source match.');
    else if (!owner && record.missing) reasons.push('Parent observation is missing.');
    else if (!owner && ['TOOL','GENERATION','HANDOFF','RETRIEVER','GUARDRAIL'].includes(step.type))
      reasons.push('No recorded agent ancestor.');
    step.reason = reasons.join(' ') || null;
    for (const child of record.children) queue.push(child);
  }
  if (queue.length !== records.size) throw new Error('The trace contains a cycle in its parent observations.');
  const ordered = [...records.values()].sort((a,b) => {
    if (!Number.isFinite(a.start)) return Number.isFinite(b.start) ? 1 : 0;
    if (!Number.isFinite(b.start)) return -1;
    return a.start - b.start || a.treeOrder - b.treeOrder;
  });
  return {id, name:isText(raw.name) ? raw.name : id, steps:ordered.map(record => record.step)};
}

if (typeof module !== 'undefined' && module.exports) module.exports = {mapRunTrace};
