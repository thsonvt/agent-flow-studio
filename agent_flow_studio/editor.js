// Local Python editing and navigation for the project inspector.
(() => {
  const fieldLabels = {
    name: 'Agent name',
    instructions: 'What should this agent do?',
    handoff_description: 'When should other agents hand work to this agent?',
  };
  const resumeKey = 'agent-flow-studio:selection';

  function element(tag, className, text) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined) item.textContent = text;
    return item;
  }

  function button(label, className, action) {
    const item = element('button', className, label);
    item.type = 'button';
    item.addEventListener('click', action);
    return item;
  }

  async function api(url, payload) {
    const options = payload ? {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Agent-Flow-Token': window.AGENT_FLOW_TOKEN},
      body: JSON.stringify(payload),
    } : {};
    const response = await fetch(url, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'The local server could not complete this request.');
    return result;
  }

  window.renderAgentOverview = function(flow, container) {
    if (!container) return;
    container.replaceChildren();
    const routes = flow.edges.filter(edge => edge.kind === 'handoff');
    const byId = new Map(flow.nodes.map(node => [node.id, node]));
    const section = element('section', 'routes-panel');
    const heading = element('h3', '', 'Handoff routes');
    const rows = element('div', 'route-rows');
    const seen = new Set();
    function endpoint(id) {
      const target = byId.get(id);
      return button(target.name, 'route-endpoint', () => pick(id, true));
    }
    for (const edge of routes) {
      if (!byId.has(edge.from) || !byId.has(edge.to)) continue;
      const key = JSON.stringify([edge.from, edge.to]);
      if (seen.has(key)) continue;
      const reverse = edge.from !== edge.to && routes.some(r => r.from === edge.to && r.to === edge.from);
      seen.add(key);
      if (reverse) seen.add(JSON.stringify([edge.to, edge.from]));
      const route = element('div', 'route-pair');
      const arrow = element('span', 'route-arrow', reverse ? '↔' : '→');
      arrow.setAttribute('role', 'img');
      const direction = reverse ? 'Handoff in either direction' : 'Hands off to';
      arrow.setAttribute('aria-label', direction);
      arrow.title = direction;
      route.append(endpoint(edge.from), arrow, endpoint(edge.to));
      rows.append(route);
    }
    if (!rows.childElementCount) rows.append(element('span', 'route-note', 'No handoff routes found in this view.'));
    section.append(heading, rows);
    container.append(section);
  };

  function showForm(metadata, shell, node, flow) {
    const form = element('form', 'agent-form');
    const inputs = new Map();
    for (const [key, title] of Object.entries(fieldLabels)) {
      if (!Object.hasOwn(metadata.fields, key)) continue;
      const label = element('label', 'edit-field', title);
      const input = element(key === 'name' ? 'input' : 'textarea');
      input.name = key;
      if (key === 'name') input.required = true;
      if (key !== 'name') input.rows = key === 'instructions' ? 5 : 3;
      input.value = metadata.fields[key] ?? '';
      inputs.set(key, {input, original: input.value});
      label.append(input);
      form.append(label);
    }
    const choices = [];
    if (metadata.routes_editable && metadata.routes.length) {
      const group = element('fieldset', 'edit-routes');
      group.append(element('legend', '', 'Where can this agent hand work next?'));
      for (const route of metadata.routes) {
        const label = element('label', 'edit-choice');
        const box = element('input');
        box.type = 'checkbox';
        box.value = route.id;
        box.checked = metadata.selected_routes.includes(route.id);
        choices.push(box);
        label.append(box, document.createTextNode(route.label));
        group.append(label);
      }
      form.append(group);
    }
    if (metadata.route_note) form.append(element('p', 'route-note', metadata.route_note));
    if (inputs.size === 0 && choices.length === 0) {
      shell.append(element('p', 'route-note', 'This agent’s configuration is computed in Python.'));
      return;
    }
    const status = element('p', 'edit-status');
    status.setAttribute('role', 'status');
    const diffBox = element('section', 'edit-preview');
    diffBox.hidden = true;
    const review = element('button', 'edit-button', 'Preview changes');
    review.type = 'submit';
    review.disabled = true;
    const previewCode = element('pre', 'edit-code');
    const save = button('Save to Python', 'edit-button primary', async () => {
      if (!previewed) return;
      lock(true);
      status.textContent = 'Saving…';
      try {
        const result = await api('/api/save', previewed);
        const name = previewed.fields?.name ?? node.name;
        const selection = {flow:flow.id, path:node.source.path, line:result.line ?? node.source.line, name};
        try { sessionStorage.setItem(resumeKey, JSON.stringify(selection)); } catch (_) {}
        location.reload();
      } catch (error) {
        clearPreview();
        status.textContent = error.message;
        lock(false);
      }
    });
    diffBox.append(element('h4', '', 'Changes to ' + node.source.path), previewCode, save);
    let previewed = null;
    function changes() {
      const fields = {};
      for (const [key, {input, original}] of inputs) {
        if (input.value !== original) fields[key] = input.value;
      }
      const payload = {path:node.source.path, line:node.source.line, revision:metadata.revision, fields};
      if (choices.some(box => box.checked !== metadata.selected_routes.includes(box.value))) {
        // Keep the relative order of existing handoffs when adding a destination.
        const checked = choices.filter(box => box.checked).map(box => box.value);
        payload.selected_routes = [...metadata.selected_routes.filter(id => checked.includes(id)),
                                   ...checked.filter(id => !metadata.selected_routes.includes(id))];
      }
      return payload;
    }
    function dirty() {
      const next = changes();
      return Object.keys(next.fields).length > 0 || Object.hasOwn(next, 'selected_routes');
    }
    function clearPreview() {
      diffBox.hidden = true;
      previewed = null;
    }
    function lock(busy) {
      for (const {input} of inputs.values()) input.disabled = busy;
      for (const box of choices) box.disabled = busy;
      review.disabled = busy || !dirty();
      save.disabled = busy;
    }
    form.addEventListener('input', () => {
      clearPreview();
      review.disabled = !dirty();
      status.textContent = '';
    });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (!dirty()) return;
      const payload = changes();
      lock(true);
      status.textContent = 'Preparing preview…';
      try {
        const result = await api('/api/preview', payload);
        previewCode.textContent = result.diff;
        previewed = result.diff ? payload : null;
        diffBox.hidden = !previewed;
        status.textContent = previewed ? 'Review the changes, then save.' : 'No changes to save.';
      } catch (error) {
        clearPreview();
        status.textContent = error.message;
      } finally {
        lock(false);
      }
    });
    form.append(review, status, diffBox);
    shell.append(form);
  }

  window.renderAgentEditor = function(node, flow, container) {
    if (!window.AGENT_FLOW_LIVE || node.kind !== 'agent' || !node.source?.line) return;
    const shell = element('details', 'configure-agent');
    const toggle = element('summary', '', 'Configure agent');
    shell.append(toggle);
    container.append(shell);
    shell.addEventListener('toggle', async () => {
      if (!shell.open || shell.childElementCount > 1) return;
      const message = element('p', 'route-note', 'Reading configuration…');
      shell.append(message);
      try {
        const query = new URLSearchParams({path:node.source.path, line:node.source.line});
        const metadata = await api('/api/edit?' + query);
        if ((node.source.revision && node.source.revision !== metadata.revision) ||
            (metadata.source_code && node.source.code !== metadata.source_code)) {
          message.textContent = 'The Python file changed. Refresh the page to load the current agent.';
          return;
        }
        message.remove();
        showForm(metadata, shell, node, flow);
      } catch (error) {
        message.textContent = error.message;
      }
    });
  };

  window.restoreAgentSelection = function(workflows) {
    if (!window.AGENT_FLOW_LIVE) return;
    let saved;
    try {
      saved = JSON.parse(sessionStorage.getItem(resumeKey));
      sessionStorage.removeItem(resumeKey);
    } catch (_) { return; }
    const targetFlow = workflows.find(flow => flow.id === saved?.flow);
    if (!targetFlow) return;
    const agents = targetFlow.nodes.filter(node => node.kind === 'agent' && node.source?.path === saved.path);
    const target = agents.find(node => node.name === saved.name && node.source.line === saved.line) ||
                   agents.find(node => node.name === saved.name);
    document.getElementById('workflow').value = targetFlow.id;
    setWorkflow(targetFlow.id);
    if (target) {
      pick(target.id, true);
      const notice = element('p', 'edit-saved', 'Changes saved to ' + saved.path);
      notice.setAttribute('role', 'status');
      document.getElementById('details').prepend(notice);
    }
  };
})();
