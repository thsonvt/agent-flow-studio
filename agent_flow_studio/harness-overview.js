// The overview reads the same source catalog as the map and its offline export.
const harnessLayers = [
  ['context', 'Context', 'What guides the agent?'],
  ['actions', 'Actions', 'What can it do?'],
  ['boundaries', 'Boundaries', 'When must a person step in?'],
  ['persistence', 'Persistence', 'What can I reopen?']
];
const harnessEvidence = {code:'Configured in code', instruction:'Described in instructions', runtime:'Chosen at runtime'};
let preferredView, harnessRole;

function showHarnessSources(fact) {
  const sources = el('details', 'harness-sources');
  sources.append(el('summary', '', (harnessEvidence[fact.evidence] || 'Source') + ' · Show sources'));
  const list = el('ul');
  for (const source of fact.sources) {
    const location = source.cell ? source.path + ' · Cell ' + source.cell + ', line ' + source.line
      : source.path + (source.line ? ':' + source.line : '');
    const item = el('li');
    item.append(el('code', '', location));
    list.append(item);
  }
  sources.append(list);
  return sources;
}

function factsForRole(facts, role, actionRoles) {
  const visible = facts.filter(fact => (!fact.roles || fact.roles.includes(role)) &&
    (!actionRoles.has(fact.action) || actionRoles.get(fact.action).includes(role)));
  // An approval rule can be unreachable for a role whose tool list omits the action.
  for (const action of facts.filter(f => f.layer === 'actions' && f.action && f.roles?.length && !f.roles.includes(role))) {
    if (facts.some(f => f.layer === 'boundaries' && f.action === action.action && f.evidence === 'code')) {
      const names = action.roles.map(role => role[0].toUpperCase() + role.slice(1));
      visible.push({layer:'boundaries', title:'Role limit · ' + action.title, evidence:'code',
        detail:'The application gives this action to ' + names.join(', ') + ' only.', sources:action.sources, roleLimit:true});
    }
  }
  return visible;
}

function renderHarness(facts) {
  const roleSelect = $('harness-role');
  const roles = [...new Set(facts.flatMap(fact => fact.roles || []))];
  const actionRoles = new Map(facts.filter(fact => fact.layer === 'actions' && fact.action && fact.roles)
    .map(fact => [fact.action, fact.roles]));
  if (roles.length && !roles.includes(harnessRole)) {
    const gated = facts.find(fact => fact.layer === 'boundaries' && actionRoles.has(fact.action));
    harnessRole = actionRoles.get(gated?.action)?.[0] || roles[0] || '';
  }
  $('harness-role-field').hidden = !roles.length;
  roleSelect.replaceChildren(...roles.map(role => new Option(role[0].toUpperCase() + role.slice(1), role)));
  roleSelect.value = harnessRole;
  const visible = factsForRole(facts, harnessRole, actionRoles);
  function priority(fact) {
    if (fact.roleLimit || fact.layer === 'boundaries' && fact.action && fact.evidence === 'code') return 0;
    if (fact.layer === 'actions' && fact.roles?.length === 1) return 0;
    if (fact.layer === 'context' && fact.evidence === 'instruction') return 0;
    return 1;
  }
  const layers = $('harness-layers');
  layers.replaceChildren();
  const factIds = new Map(visible.map((fact, i) => [fact, 'harness-fact-' + i]));
  for (const [key, name, question] of harnessLayers) {
    const section = el('section', 'harness-layer ' + key);
    section.append(el('span', 'harness-layer-name', name), el('h3', '', question));
    const items = visible.filter(fact => fact.layer === key).sort((a,b) => priority(a)-priority(b));
    const more = el('details', 'harness-more');
    const limit = key === 'persistence' ? 2 : 1;
    const rest = items.length - limit;
    if (rest > 0) more.append(el('summary', '', rest + ' more ' + (rest === 1 ? 'finding' : 'findings')));
    for (const [index, fact] of items.entries()) {
      const item = el('article', 'harness-fact'), title = el('h4', '', fact.title);
      item.id = factIds.get(fact);
      title.tabIndex = -1;
      item.append(title);
      if (fact.detail) item.append(el('p', '', fact.detail));
      if (key === 'actions' && fact.action) {
        for (const rule of visible.filter(other => other.action === fact.action && other.layer === 'boundaries')) {
          const link = el('button', 'harness-rule', 'Boundary · ' + rule.title);
          link.type = 'button';
          link.onclick = () => {
            const target = $(factIds.get(rule)), more = target.closest('.harness-more');
            if (more) more.open = true;
            target.querySelector('h4').focus();
          };
          item.append(link);
        }
      }
      if (fact.sources?.length) item.append(showHarnessSources(fact));
      else item.append(el('span', 'harness-note', harnessEvidence[fact.evidence] || ''));
      (index < limit ? section : more).append(item);
    }
    if (rest > 0) section.append(more);
    if (!items.length) section.append(el('p', 'harness-note', 'The source scan found no details for this layer in the current selection.'));
    layers.append(section);
  }
}

function harnessAgentId(id) {
  if (Array.isArray(flow?.harness?.[id])) return id;
  const owners = flow.edges.filter(edge => edge.to === id && Array.isArray(flow.harness?.[edge.from]));
  if (owners.length === 1) return owners[0].from;
  return flow.nodes.find(node => node.id === flow.root && Array.isArray(flow.harness?.[node.id]))?.id ||
    flow.nodes.find(node => Array.isArray(flow.harness?.[node.id]))?.id;
}

function updateHarnessView() {
  const layout = document.querySelector('.layout');
  const available = flow && harnessAgentId(selected);
  const show = Boolean(available && (preferredView === 'overview' || !preferredView && isDeepAgentFlow(flow)) && Array.isArray(flow.harness[selected]));
  layout.classList.toggle('harness-active', show);
  $('harness-views').hidden = !available;
  $('harness-panel').hidden = !show;
  $('harness-show').setAttribute('aria-pressed', String(show));
  $('map-show').setAttribute('aria-pressed', String(!show));
  if (flow) $('map-title').textContent = show ? nodes.get(selected).name : 'Relationship map';
  if (show) renderHarness(flow.harness[selected]);
  return show;
}

function installHarnessView() {
  preferredView = location.hash === '#git-review' ? 'map' : history.state?.studioView?.view;
  harnessRole = history.state?.studioView?.role || '';
  $('harness-show').onclick = () => {
    if (!$('harness-panel').hidden) return;
    if (document.querySelector('.agent-form')?.hasChanges()) {
      $('sync-status').textContent = 'Save or discard your agent edits before opening the harness overview.';
      return;
    }
    preferredView = 'overview';
    pick(harnessAgentId(selected));
  };
  $('map-show').onclick = () => {
    if ($('harness-panel').hidden) return;
    preferredView = 'map';
    pick(selected);
  };
  $('harness-role').onchange = event => {
    harnessRole = event.target.value;
    renderHarness(flow.harness[selected]);
    rememberSelection();
  };
}

if (typeof module !== 'undefined') module.exports = {factsForRole};
