function currentReviewRoute(workflows, change) {
  const workflow = workflows.find(w => w.id === (change.workflowId || 'source:' + change.workflow));
  if (!workflow) return null;
  const view = change.variant ? workflow.variants?.find(v => v.name === change.variant) : workflow;
  if (!view) return null;
  const definitions = new Map(workflow.nodes.map(n => [n.id, n]));
  function matches(id, name, path, builder) {
    const node = definitions.get(id);
    return node && node.name === name && node.source?.path === path && (node.builder || '') === builder;
  }
  const edges = view.edges.filter(edge => edge.kind === change.kind && (edge.tool_name || '') === change.toolName
    && matches(edge.from, change.from, change.fromPath, change.fromBuilder)
    && matches(edge.to, change.to, change.toPath, change.toBuilder));
  return edges.length === 1 ? {workflow, edge: edges[0]} : null;
}

// Historical routes have their own map so deleted edges remain visible.
function installGitReview() {
  const form = $('git-review-form');
  const status = $('git-review-status');
  const results = $('git-review-results');
  const button = form.querySelector('button');
  let requestNumber = 0;
  $('git-review').hidden = false;

  function routeRow(change, workingTree) {
    const added = change.status === 'added';
    const row = el('li', 'review-route ' + (added ? 'route-added' : 'route-removed'));
    const state = el('strong', 'review-route-state', added ? 'Added' : 'Removed');
    const path = el('div', 'review-route-path');
    const relation = terms[change.kind]?.[0] || change.kind.replaceAll('_', ' ');
    const route = workingTree && added && currentReviewRoute(workflows, change);
    const destination = el(route ? 'button' : 'strong', 'review-node', change.to);
    if (route) {
      destination.type = 'button';
      destination.title = 'Show ' + change.to + ' on the current map';
      destination.setAttribute('aria-label', destination.title);
      destination.onclick = () => {
        if (document.querySelector('.agent-form')?.hasChanges()) {
          status.textContent = 'Save or discard your agent edits before navigating to this route.';
          return;
        }
        if (flow?.id !== route.workflow.id || flow.variant !== change.variant) {
          setWorkflow(route.workflow.id, change.variant);
        }
        pick(route.edge.to, true);
        if (window.matchMedia('(min-width:980px)').matches) {
          $('graph').querySelector('[aria-pressed="true"]')?.scrollIntoView({block: 'nearest'});
        }
      };
    }
    path.append(el('strong', 'review-node', change.from), el('span', 'review-relation', relation + ' →'), destination);
    row.append(state, path);
    if (change.toolName) row.append(el('small', '', 'Registered tool name · ' + change.toolName));

    const by = el('small');
    if (change.attribution === 'commit' && change.commit) {
      by.append(change.author || 'Unknown author', ' · ');
      const commit = el('code', '', change.commit.slice(0, 12));
      commit.title = change.commit;
      by.append(commit);
    } else {
      by.textContent = change.attribution === 'working-tree' ? 'Uncommitted change' : 'Commit attribution unavailable';
    }
    row.append(by);
    const src = change.source;
    if (src) {
      const location = src.cell != null ? src.path + ' · Cell ' + src.cell + ', line ' + src.line : src.path + ':' + src.line;
      row.append(el('small', '', (added ? 'Target source · ' : 'Base source · ') + location));
    }
    if (change.lastObserved) {
      const observation = el('small', '', 'Last observed in run ');
      observation.append(el('code', '', change.lastObserved.id));
      const workflow = workflows.find(w => w.id === 'source:' + change.workflow);
      if (studioConfig.localTraces && workflow &&
          (!change.variant || workflow.variants?.some(v => v.name === change.variant))) {
        const open = el('button', 'trace-link', 'Open run on current map');
        open.type = 'button';
        open.onclick = () => {
          if (document.querySelector('.agent-form')?.hasChanges()) {
            status.textContent = 'Save or discard your agent edits before opening the recorded run.';
            return;
          }
          setWorkflow(workflow.id, change.variant);
          const picker = $('local-run-select');
          const id = change.lastObserved.id;
          if (![...picker.options].some(o => o.value === id)) picker.add(new Option(id, id));
          picker.value = id;
          $('run-trace').open = true;
          picker.dispatchEvent(new Event('change'));
          picker.focus();
        };
        observation.append(' ', open);
      }
      row.append(observation);
    }
    return row;
  }

  function showReport(report) {
    const fragment = document.createDocumentFragment();
    if (report.evidenceNote) fragment.append(el('p', 'review-note', report.evidenceNote));
    if (report.warnings.length) {
      const warnings = el('ul', 'review-warnings');
      for (const warning of report.warnings) warnings.append(el('li', '', warning));
      fragment.append(warnings);
    }
    const groups = new Map();
    for (const change of report.changes) {
      const groupKey = JSON.stringify([change.workflow, change.variant]);
      if (!groups.has(groupKey)) {
        const group = el('section', 'review-group');
        const title = [change.workflow, change.variant].filter(Boolean).join(' · ');
        const list = el('ul', 'review-routes');
        group.append(el('h3', '', title), list);
        fragment.append(group);
        groups.set(groupKey, list);
      }
      groups.get(groupKey).append(routeRow(change, report.target === null));
    }
    const count = report.changes.length;
    const comparison = report.base.slice(0, 12) + ' → ' + (report.target?.slice(0, 12) || 'working tree');
    const summary = count ? count + ' route ' + (count === 1 ? 'change' : 'changes') : 'No resolved route changes';
    status.textContent = comparison + ' · ' + summary;
    results.replaceChildren(fragment);
  }

  form.oninput = () => {
    requestNumber++;
    results.replaceChildren();
    status.textContent = '';
    button.disabled = false;
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const request = ++requestNumber;
    results.replaceChildren();
    status.textContent = 'Comparing routes…';
    button.disabled = true;
    try {
      const response = await fetch('/api/git-review', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Agent-Flow-Token': studioConfig.token},
        body: JSON.stringify({base: $('git-base').value.trim(), target: $('git-target').value.trim() || null})
      });
      const report = await response.json();
      if (!response.ok) throw new Error(report.error || 'Could not compare these revisions.');
      if (request === requestNumber) showReport(report);
    } catch (error) {
      if (request === requestNumber) status.textContent = error.message;
    } finally {
      if (request === requestNumber) button.disabled = false;
    }
  };
  if (location.hash === '#git-review') {
    $('git-review').open = true;
    form.requestSubmit();
  }
}

if (typeof module !== 'undefined') module.exports = {currentReviewRoute};
