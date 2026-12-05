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
    if (url === '/api/models' && response.status === 404) {
      throw new Error('The running Studio server needs an update. Restart Studio and reload this page.');
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'The local server could not complete this request.');
    return result;
  }

  let catalogModels = [];
  function fillPicker(select, value) {
    select.replaceChildren(new Option('SDK default', ''));
    const listed = new Set(catalogModels.map(model => model.id));
    if (value && !listed.has(value)) select.add(new Option(value, value));
    const groups = new Map();
    for (const model of catalogModels) {
      if (model.group && !groups.has(model.group)) {
        const group = element('optgroup');
        group.label = model.group;
        select.append(group);
        groups.set(model.group, group);
      }
      const option = new Option(model.description ? model.id + ' — ' + model.description : model.id, model.id);
      (groups.get(model.group) || select).append(option);
    }
    select.value = value;
    showDescription(select);
  }

  function showDescription(select) {
    const summary = select.parentElement?.querySelector('.model-description');
    if (summary) summary.textContent = catalogModels.find(model => model.id === select.value)?.description || '';
  }

  window.refreshModels = async function() {
    const refresh = document.getElementById('refresh-models');
    const status = document.getElementById('model-catalog-status');
    refresh.disabled = true;
    status.textContent = 'Loading OpenAI models…';
    try {
      const result = await api('/api/models');
      catalogModels = result.models;
      for (const select of document.querySelectorAll('.card-model select')) fillPicker(select, select.value);
      status.textContent = result.source + ' · ' + result.models.length + ' models';
      if (result.models.some(model => model.description)) {
        const source = element('a', '', 'OpenAI descriptions');
        source.href = 'https://developers.openai.com/api/docs/models/all';
        source.target = '_blank';
        source.rel = 'noopener noreferrer';
        status.append(' · ', source);
      }
    } catch (error) {
      status.textContent = error.message + (catalogModels.length ? ' Showing the previous list.' : '');
    } finally { refresh.disabled = false; }
  };

  window.agentModelPicker = function(node) {
    const label = element('label', 'card-model', 'Model');
    const original = node.model ?? '';
    if (!window.AGENT_FLOW_LIVE || node.model_editable === false ||
        (studioConfig.notebook && node.source?.path !== studioConfig.notebook)) {
      label.append(element('span', '', original || 'SDK default'));
      return label;
    }
    const select = element('select');
    select.setAttribute('aria-label', 'Model for ' + node.name);
    const summary = element('span', 'model-description');
    label.append(select, summary);
    fillPicker(select, original);
    select.onchange = async () => {
      const value = select.value;
      const status = document.getElementById('sync-status');
      const workspace = document.querySelector('main');
      const form = document.querySelector('.agent-form');
      const draft = form?.hasChanges() ? form : null;
      const draftNode = nodes.get(selected);
      workspace.inert = true;
      let saved = false;
      try {
        status.textContent = 'Saving model…';
        const {path, line, cell, code, revision} = node.source;
        const address = cell ? {path, line, cell} : {path, line};
        const metadata = await api('/api/edit?' + new URLSearchParams(address));
        if ((revision && revision !== metadata.revision) || metadata.source_code !== code ||
            !Object.hasOwn(metadata.fields, 'model')) {
          throw new Error('The source changed or its model is computed. Refresh the diagram before editing.');
        }
        if (draft && draftNode.source.path === path && draft.revision() !== metadata.revision) {
          throw new Error('The file changed since your pending edit. Review it before saving a new model.');
        }
        const result = await api('/api/save', {...address, revision: metadata.revision, fields: {model: value}});
        saved = true;
        node.model = value;
        if (draft && draftNode.source.path === path) draft.acceptRevision(result.revision);
        await reloadCatalog(draft ? draftNode : node, draft);
        status.textContent = 'Model saved to ' + path + (draft ? '. Other edits are still pending.' : '.');
      } catch (error) {
        if (!saved) select.value = original;
        showDescription(select);
        status.textContent = saved ? 'Model saved. Refresh the diagram to see the change.' : error.message;
      } finally {
        workspace.inert = false;
      }
    };
    return label;
  };

  async function reloadCatalog(oldNode, draft) {
    const savedShell = draft?.closest('.configure-agent');
    // The local page already rebuilds the whole catalog on GET, including trusted lab factories.
    const response=await fetch(location.pathname,{cache:'no-store'});
    if(!response.ok) throw new Error('Could not read the project. Check the local server and retry.');
    const html=new DOMParser().parseFromString(await response.text(),'text/html');
    const catalog=JSON.parse(html.getElementById('agent-data').textContent);
    const oldFlow=flow?.id, oldVariant=flow?.variant;
    workflows=catalog.workflows;
    const select=document.getElementById('workflow');
    select.replaceChildren(...workflows.map(w=>new Option(w.label,w.id)));
    select.disabled=!workflows.length;
    document.getElementById('search').disabled=!workflows.length;
    if(!workflows.length) {
      document.getElementById('variant-field').hidden=true;
      mapObserver?.disconnect(); flow=null; nodes=new Map(); selected=null;
      resetRunTrace();
      for(const id of ['graph','inventory','identity','details','legend','count']) document.getElementById(id).replaceChildren();
      document.getElementById('map-title').textContent='No agent declarations found';
    } else {
      const next=workflows.find(w=>w.id===oldFlow) || workflows[0];
      document.getElementById('map-title').textContent='Relationship map';
      setWorkflow(next.id,next.id===oldFlow ? oldVariant : undefined);
      const candidates=flow.nodes.filter(n=>n.source?.path===oldNode?.source?.path && n.source?.cell===oldNode?.source?.cell &&
        n.name===oldNode?.name && n.kind===oldNode?.kind && n.builder===oldNode?.builder);
      const match=candidates.find(n=>n.source.line===oldNode.source.line) || (candidates.length===1 ? candidates[0] : null);
      if(match) {
        pick(match.id);
        if (savedShell) {
          // The existing form owns the pending values; preserve it across the rescan.
          oldNode.source = match.source;
          document.querySelector('.configure-agent').replaceWith(savedShell);
        }
      }
    }
  }

  window.syncWithPython = async function() {
    const sync=document.getElementById('sync'), status=document.getElementById('sync-status');
    const form=document.querySelector('.agent-form');
    if(form?.hasChanges()) {
      form.closest('details').open=true;
      await form.syncDraft();
      return;
    }
    sync.disabled=true;
    const workspace=document.querySelector('main');
    workspace.inert=true;
    const notebook = studioConfig.notebook || nodes?.get(selected)?.source?.cell;
    status.textContent=notebook ? 'Reading notebook…' : 'Reading Python…';
    try {
      await reloadCatalog(nodes?.get(selected));
      status.textContent=notebook ? 'Diagram refreshed from source.' : 'Diagram synced with Python.';
    } catch(error) { status.textContent=error.message; }
    finally { workspace.inert=false; sync.disabled=false; sync.focus(); }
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
        const selection = {flow:flow.id, variant:flow.variant, builder:node.builder, path:node.source.path, line:result.line ?? node.source.line, name};
        try { sessionStorage.setItem(resumeKey, JSON.stringify(selection)); } catch (_) {}
        location.reload();
      } catch (error) {
        clearPreview();
        document.getElementById('sync-status').textContent=error.message;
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
    form.revision=()=>metadata.revision;
    form.acceptRevision=revision=>{
      metadata.revision=revision;
      clearPreview();
      status.textContent='';
    };
    form.hasChanges=dirty;
    form.syncDraft=async () => {
      const summary=document.getElementById('sync-status');
      if(review.disabled && !previewed) return;
      if(previewed) {
        if(!save.disabled) save.click();
      } else if(form.reportValidity()) {
        summary.textContent='Review the Python diff, then click Sync with Python again to save.';
        form.requestSubmit();
      }
    };
    function clearPreview() {
      diffBox.hidden = true;
      previewed = null;
    }
    function lock(busy) {
      for (const {input} of inputs.values()) input.disabled = busy;
      for (const box of choices) box.disabled = busy;
      review.disabled = busy || !dirty();
      save.disabled = busy;
      document.getElementById('sync').disabled=busy;
    }
    form.addEventListener('input', () => {
      document.getElementById('sync-status').textContent='';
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
        document.getElementById('sync-status').textContent=error.message;
        status.textContent = error.message;
      } finally {
        lock(false);
      }
    });
    form.append(review, status, diffBox);
    shell.append(form);
    return form;
  }

  window.renderAgentEditor = function(node, flow, container) {
    if (!window.AGENT_FLOW_LIVE || studioConfig.notebook || node.kind !== 'agent' || !node.source?.line || node.source.cell) return;
    const shell = element('details', 'configure-agent');
    const toggle = element('summary', '', 'Configure agent');
    shell.append(toggle);
    container.append(shell);
    let pending;
    async function load() {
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
        return showForm(metadata, shell, node, flow);
      } catch (error) {
        message.textContent = error.message;
      }
    }
    shell.loadForm = () => pending ??= load();
    shell.addEventListener('toggle', () => { if (shell.open) shell.loadForm(); });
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
    setWorkflow(targetFlow.id, saved.variant);
    const agents = flow.nodes.filter(node => node.kind === 'agent' && node.source?.path === saved.path &&
      node.name === saved.name && (saved.builder === undefined || node.builder === saved.builder));
    const target = agents.find(node => node.source.line === saved.line) || (agents.length === 1 ? agents[0] : null);
    if (target) {
      pick(target.id, true);
      const notice = element('p', 'edit-saved', 'Changes saved to ' + saved.path);
      notice.setAttribute('role', 'status');
      document.getElementById('details').prepend(notice);
    }
  };
})();
