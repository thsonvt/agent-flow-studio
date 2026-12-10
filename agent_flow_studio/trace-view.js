// Trace state lasts for the current source view only.
let runTrace = null;
let currentTraceStep = null;
let traceRequest = 0;
let localVersion = '';
const traceEdges = new Set();
const traceNodes = new Map();

function resetRunTrace() {
  traceRequest++;
  localVersion = '';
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
  if (step.running) facts.push('running');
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

function showRunTrace(trace, status = '') {
  const focused = document.activeElement;
  const previousStepId = runTrace?.id === trace.id ? currentTraceStep?.id : null;
  let restoreFocus;
  currentTraceStep = previousStepId ? trace.steps.find(step => step.id === previousStepId) : null;
  traceNodes.clear();
  traceEdges.clear();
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
      row.dataset.step = step.id;
      if (focused?.dataset?.step === step.id) restoreFocus = row;
      if (currentTraceStep === step) row.setAttribute('aria-current', 'step');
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
  $('trace-summary').textContent = [trace.name, status].filter(Boolean).join(' · ');
  $('trace-status').textContent = trace.steps.length
    ? trace.steps.length + (trace.steps.length === 1 ? ' step' : ' steps') + ' · ' + traceNodes.size +
      (traceNodes.size === 1 ? ' component matched' : ' components matched')
    : status === 'running' ? 'Waiting for the first observation.' : 'This trace contains no observations.';
  renderGraph();
  if (focused?.dataset?.node) {
    restoreFocus = Array.from($('graph').querySelectorAll('.flow-node')).find(card => card.dataset.node === focused.dataset.node);
  }
  restoreFocus?.focus({preventScroll: true});
  renderTraceInspector(selected);
}

function localRunMatches(run) {
  const source = run.source;
  return source?.path && flow.id === 'source:' + source.path && (!source.variant || flow.variant === source.variant);
}

function pauseLocalRuns() {
  if (!studioConfig.localTraces) return;
  $('local-run-select').value = '@paused';
  $('local-run-status').textContent = 'Live updates paused.';
}

function installLocalRuns() {
  const picker = $('local-run-select');
  if (studioConfig.traceBackend === 'supabase') $('run-store-label').textContent = 'Supabase runs';
  $('local-run-controls').hidden = false;
  $('run-trace').open = true;
  let busy = false;
  let optionsKey;
  function status(text) {
    if ($('local-run-status').textContent !== text) $('local-run-status').textContent = text;
  }
  function editingSource() {
    return document.querySelector('.agent-form')?.hasChanges() ||
      document.activeElement?.matches('.configure-agent input,.configure-agent textarea,.card-model select,#trace-id');
  }
  async function get(path) {
    const response = await fetch(path, {headers: {'X-Agent-Flow-Token': studioConfig.token}, cache: 'no-store'});
    if (!response.ok) throw new Error('Could not read run history (HTTP ' + response.status + ').');
    return response.json();
  }
  async function poll() {
    if (busy || !flow || document.hidden || picker.value === '@paused') return;
    if (editingSource()) { status('Live updates paused while editing.'); return; }
    busy = true;
    const request = traceRequest;
    try {
      const {runs} = await get('/api/runs');
      if (request !== traceRequest || editingSource()) return;
      const available = runs.filter(run => localRunMatches(run) || !run.source?.path);
      const labels = available.map(run => {
        const date = new Date(run.startTime);
        const time = Number.isFinite(date.getTime()) ? date.toLocaleString() : run.id;
        return [run.id, run.name + ' · ' + run.status + ' · ' + time + ' · ' + run.id.slice(-8)];
      });
      const key = JSON.stringify(labels);
      if (key !== optionsKey) {
        const choice = picker.value;
        picker.replaceChildren(new Option('Follow newest run', '@latest'), new Option('Pause live updates', '@paused'),
          ...labels.map(([id, label]) => new Option(label, id)));
        optionsKey = key;
        if (choice !== '@latest' && !available.some(run => run.id === choice)) {
          picker.value = '@paused';
          status('Selected run is no longer available. Live updates paused.');
          return;
        }
        picker.value = choice;
      }
      // Only automatically follow runs that identify their source. Other captures are selectable explicitly.
      const target = picker.value === '@latest' ? available.find(localRunMatches) : available.find(run => run.id === picker.value);
      if (!target) {
        if (runTrace) { resetRunTrace(); renderGraph(); }
        status(available.length ? 'Select a run to map it to this workflow.' : 'Waiting for a run in this workflow.');
        return;
      }
      const version = JSON.stringify([target.id, target.status, target.updatedAt]);
      const label = target.status[0].toUpperCase() + target.status.slice(1);
      if (version !== localVersion) {
        const raw = await get('/api/runs/' + encodeURIComponent(target.id));
        if (request !== traceRequest || editingSource()) return;
        if (raw.id !== target.id || (raw.source?.path && !localRunMatches(raw))) {
          throw new Error('Run source changed. Refreshing run history.');
        }
        const trace = Array.isArray(raw.observations) && !raw.observations.length
          ? {id: raw.id, name: raw.name || raw.id, steps: []} : mapRunTrace(raw, flow);
        if (raw.status === 'running') {
          const openSpans = new Set(raw.observations.filter(row => !row.endTime).map(row => row.id));
          for (const step of trace.steps) step.running = openSpans.has(step.id);
        }
        showRunTrace(trace, raw.status);
        localVersion = version;
      }
      status([label, target.id.slice(-8), target.commit && target.commit.slice(0, 8)].filter(Boolean).join(' · '));
    } catch (error) {
      if (request === traceRequest) status(error.message + ' Retrying…');
    } finally { busy = false; }
  }
  picker.onchange = () => {
    traceRequest++;
    localVersion = '';
    if (picker.value === '@paused') pauseLocalRuns();
    else { status('Loading run…'); poll(); }
  };
  setInterval(poll, 1000);
  document.addEventListener('visibilitychange', poll);
  queueMicrotask(poll);
}

function installRunTrace() {
  if (studioConfig.localTraces) installLocalRuns();
  $('trace-fetch').hidden = !studioConfig.langfuse;
  async function load(read) {
    if (!flow) return;
    pauseLocalRuns();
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
    pauseLocalRuns();
    resetRunTrace();
    if (flow) renderGraph();
    $('import-trace').focus();
  };
}
