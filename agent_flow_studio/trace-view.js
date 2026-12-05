// Trace state lasts for the current source view only.
let runTrace = null;
let currentTraceStep = null;
let traceRequest = 0;
const traceEdges = new Set();
const traceNodes = new Map();

function resetRunTrace() {
  traceRequest++;
  const hadTrace = Boolean(runTrace);
  runTrace = null;
  currentTraceStep = null;
  traceEdges.clear();
  traceNodes.clear();
  $('trace-file').value = '';
  $('trace-id').value = '';
  $('trace-summary').textContent = '';
  $('trace-status').textContent = hadTrace ? 'Trace cleared.' : '';
  $('trace-steps').replaceChildren();
  $('trace-steps').hidden = true;
  $('clear-trace').hidden = true;
  $('trace-inspector')?.remove();
}

function decorateTraceNode(id, copy) {
  const visits = traceNodes.get(id);
  if (!visits) return;
  const label = el('span', 'trace-node-count');
  if (currentTraceStep && (currentTraceStep.nodeId === id || currentTraceStep.callerId === id)) {
    const number = visits.find(visit => visit.step === currentTraceStep).number;
    const caller = currentTraceStep.callerId === id && currentTraceStep.nodeId !== id;
    label.textContent = 'Step ' + number + (caller ? ' · Caller' : '');
    label.classList.add('current-step');
  } else {
    label.textContent = visits.length + (visits.length === 1 ? ' observed step' : ' observed steps');
  }
  copy.append(label);
}

function traceStepText(step) {
  const facts = [step.type.toLowerCase()];
  if (step.callerName) {
    const action = ['TOOL', 'GENERATION', 'HANDOFF', 'GUARDRAIL'].includes(step.type) ? 'Called by ' : 'Within ';
    facts.push(action + step.callerName);
  }
  if (step.durationMs !== null) {
    const ms = step.durationMs;
    if (ms > 0 && ms < 1) facts.push('<1 ms');
    else facts.push(ms < 1000 ? Math.round(ms) + ' ms' : (ms / 1000).toFixed(2) + ' s');
  }
  if (step.level !== 'DEFAULT') facts.push(step.level.toLowerCase());
  return facts.join(' · ');
}

function renderTraceInspector(id) {
  $('trace-inspector')?.remove();
  if (!runTrace) return;
  const panel = el('section', 'detail');
  panel.id = 'trace-inspector';
  panel.append(el('h3', '', 'In this run'));
  const visits = traceNodes.get(id) || [];
  if (!visits.length) panel.append(el('p', '', 'No observation matched this component.'));
  else {
    const list = el('ul', 'trace-related');
    for (const {number, step} of visits) {
      const item = el('li', '', 'Step ' + number + ' · ' + step.name);
      item.append(el('small', '', traceStepText(step)));
      list.append(item);
    }
    panel.append(list);
  }
  $('details').prepend(panel);
}

function selectTraceStep(step, row) {
  $('trace-steps').querySelector('[aria-current]')?.removeAttribute('aria-current');
  row.setAttribute('aria-current', 'step');
  currentTraceStep = step;
  const target = step.nodeId || step.callerId;
  const draft = document.querySelector('.agent-form')?.hasChanges();
  if (selected !== target && !draft) pick(target);
  else {
    document.querySelector('.layout').classList.remove('inspector-closed');
    renderGraph();
  }
  let status = 'Showing step ' + row.querySelector('.trace-number').textContent + ' on the map.';
  if (selected !== target && draft) status += ' The inspector is keeping your pending edit to ' + nodes.get(selected).name + '.';
  $('trace-status').textContent = status;
  const card = Array.from($('graph').querySelectorAll('.flow-node')).find(button => button.dataset.node === target);
  if (card) {
    card.focus({preventScroll: true});
    card.scrollIntoView({block: 'nearest'});
  }
}

function showRunTrace(trace) {
  resetRunTrace();
  runTrace = trace;
  const list = $('trace-steps');
  const fragment = document.createDocumentFragment();
  for (const [index, step] of trace.steps.entries()) {
    const number = index + 1;
    if (step.edge) traceEdges.add(step.edge);
    for (const id of new Set([step.callerId, step.nodeId])) {
      if (!id) continue;
      if (!traceNodes.has(id)) traceNodes.set(id, []);
      traceNodes.get(id).push({number, step});
    }
    const item = el('li');
    const hasTarget = step.nodeId || step.callerId;
    const row = el(hasTarget ? 'button' : 'div', 'trace-step');
    if (hasTarget) {
      row.type = 'button';
      row.title = 'Show step ' + number + ' on map';
      row.onclick = () => selectTraceStep(step, row);
    }
    const content = el('span');
    content.append(el('strong', '', step.name), el('small', '', traceStepText(step)));
    if (step.reason) content.append(el('small', 'trace-reason', step.reason));
    row.append(el('span', 'trace-number', String(number)), content);
    if (step.level === 'ERROR' || step.level === 'WARNING') row.classList.add('trace-problem');
    item.append(row);
    fragment.append(item);
  }
  list.replaceChildren(fragment);
  list.hidden = !trace.steps.length;
  $('clear-trace').hidden = false;
  $('trace-summary').textContent = trace.name;
  $('trace-status').textContent = trace.steps.length
    ? trace.steps.length + (trace.steps.length === 1 ? ' step' : ' steps') + ' · ' + traceNodes.size +
      (traceNodes.size === 1 ? ' component matched' : ' components matched')
    : 'This trace contains no observations.';
  renderGraph();
  renderTraceInspector(selected);
}

function installRunTrace() {
  $('trace-fetch').hidden = !studioConfig.langfuse;
  async function load(read) {
    if (!flow) return;
    const request = ++traceRequest;
    $('trace-status').textContent = 'Loading trace…';
    $('clear-trace').hidden = false;
    try {
      const raw = await read();
      if (request === traceRequest) showRunTrace(mapRunTrace(raw, flow));
    } catch (error) {
      if (request !== traceRequest) return;
      $('trace-status').textContent = error.message;
      $('clear-trace').hidden = !runTrace;
    }
  }
  $('import-trace').onclick = () => $('trace-file').click();
  $('trace-file').onchange = () => {
    const file = $('trace-file').files[0];
    $('trace-file').value = '';
    if (!file) return;
    load(async () => {
      if (file.size > 5 * 1024 * 1024) throw new Error('Choose a trace JSON file of 5 MiB or less.');
      const source = await file.text();
      try { return JSON.parse(source); }
      catch { throw new Error('Choose a valid Langfuse trace JSON file.'); }
    });
  };
  $('trace-fetch').onsubmit = event => {
    event.preventDefault();
    const id = $('trace-id').value.trim();
    if (!id || !studioConfig.langfuse) return;
    load(async () => {
      const response = await fetch('/api/trace', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Agent-Flow-Token': studioConfig.token},
        body: JSON.stringify({id})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not load the trace from Langfuse.');
      return result;
    });
  };
  $('clear-trace').onclick = () => {
    resetRunTrace();
    if (flow) renderGraph();
    $('import-trace').focus();
  };
}
