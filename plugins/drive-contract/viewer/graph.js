'use strict';

const byId = id => document.getElementById(id);
const map = byId('map');
const edgesStyle = {
  requires: ['Requires', '#8fd2a9', '', 'Required by', 'Requires'],
  evidence: ['Evidence input', '#c6edaa', '6 3', 'Evidence used by', 'Uses evidence from'],
  contains: ['Contains', '#9cbcf6', '', 'Contains', 'Part of'],
  verifies: ['Verifies', '#b8a5ff', '6 4', 'Verifies', 'Verified by'],
  references: ['References', '#83d0df', '3 4', 'Referenced by', 'References'],
  blocks: ['Blocks', '#efd690', '7 4', 'Blocks', 'Blocked by'],
  inhibits: ['Inhibits', '#ffa197', '4 4', 'Inhibits', 'Inhibited by'],
  corroborates: ['Corroborates', '#d3b0f0', '2 4', 'Corroborates', 'Corroborates'],
  supersedes: ['Supersedes', '#a6b1a8', '5 5', 'Supersedes', 'Superseded by'],
};
const statuses = {
  pass: ['Passing', 'var(--mint)'], satisfied: ['Satisfied', 'var(--mint)'],
  reused: ['Reused', 'var(--mint)'], stale: ['Stale', 'var(--amber)'],
  fail: ['Failing', 'var(--red)'], blocked: ['Blocked', 'var(--amber)'],
  active: ['Active', 'var(--blue)'], pending: ['Pending', 'var(--muted)'],
  superseded: ['Superseded', 'var(--muted)'], unchecked: ['Unchecked', 'var(--muted)'], rejected: ['Rejected', 'var(--red)'],
  merged: ['Superseded', 'var(--violet)'],
  checking: ['Checking', 'var(--blue)'], repairing: ['Repairing', 'var(--blue)'],
  'no-match': ['No match', 'var(--muted)'],
};
const priority = ['fail', 'blocked', 'stale', 'active', 'pending', 'unchecked', 'pass', 'reused', 'satisfied', 'merged', 'rejected', 'superseded'];
const hiddenEdges = new Set();
let snapshot, fingerprint, fetchVersion = 0, selected, layout, runSnapshot, selectedRun;
let sessionSelection = '';
const tabs = ['runs', 'map', 'list'];
const requestedTab = location.hash.slice(1);
let view = tabs.includes(requestedTab) ? requestedTab : 'map';
let zoom = 1, originX = 0, originY = 0;

function element(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function svg(tag, attributes) {
  const item = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attributes)) item.setAttribute(key, value);
  return item;
}

function status(node) {
  return statuses[node.status] || [node.status, 'var(--muted)'];
}

function badge(node, caption) {
  const [label, color] = status(node);
  const item = element('span', 'status', caption ?? label);
  item.style.setProperty('--node-color', color);
  return item;
}

function relationText(edge, source) {
  return edgesStyle[edge.kind][edge.source === source ? 3 : 4];
}

function short(text, length) {
  return text.length <= length ? text : `${text.slice(0, length - 1)}…`;
}

function arrange(nodes, edges) {
  const count = nodes.length;
  const width = Math.max(720, Math.round(140 * Math.sqrt(count)));
  const height = Math.max(450, Math.round(width * .63));
  const points = new Map(nodes.map(({ id }, index) => {
    const angle = index * Math.PI * (3 - Math.sqrt(5));
    const radius = Math.sqrt(index + 1) * 42;
    return [id, { x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, dx: 0, dy: 0 }];
  }));
  const positions = [...points.values()];
  const links = edges.map(edge => [points.get(edge.source), points.get(edge.target)]);
  const steps = count > 250 ? 18 : count > 90 ? 42 : 115;
  for (let step = 0; step < steps; step++) {
    for (let i = 0; i < count; i++) {
      const point = positions[i];
      point.dx = -.015 * point.x;
      point.dy = -.020 * point.y;
      for (let j = 0; j < i; j++) {
        const peer = positions[j];
        const dx = point.x - peer.x;
        const dy = point.y - peer.y;
        const force = 1750 / Math.max(dx * dx + dy * dy, 90);
        point.dx += dx * force;
        point.dy += dy * force;
        peer.dx -= dx * force;
        peer.dy -= dy * force;
      }
    }
    for (const [a, b] of links) {
      if (a === b) continue;
      const dx = b.x - a.x, dy = b.y - a.y;
      const distance = Math.hypot(dx, dy) || 1;
      const pull = .038 * (distance - 115) / distance;
      a.dx += dx * pull; a.dy += dy * pull;
      b.dx -= dx * pull; b.dy -= dy * pull;
    }
    const cooling = .75 * (1 - step / steps) + .14;
    for (const point of positions) {
      point.x += Math.max(-24, Math.min(24, point.dx)) * cooling;
      point.y += Math.max(-24, Math.min(24, point.dy)) * cooling;
    }
  }
  if (!count) return { width, height, points };
  const extentX = Math.max(1, ...positions.map(point => Math.abs(point.x)));
  const extentY = Math.max(1, ...positions.map(point => Math.abs(point.y)));
  const factor = Math.min(1.5, (width / 2 - 98) / extentX, (height / 2 - 53) / extentY);
  for (const point of positions) {
    point.x = width / 2 + factor * point.x;
    point.y = height / 2 + factor * point.y;
  }
  return { width, height, points };
}

function zoomMap() {
  if (!layout) return;
  const { width, height } = layout;
  map.setAttribute('viewBox', [width / 2 + originX - width / (2 * zoom),
    height / 2 + originY - height / (2 * zoom), width / zoom, height / zoom].join(' '));
}

function drawGraph(nodes, edges) {
  map.replaceChildren();
  zoomMap();
  const connected = new Set([selected]);
  const groups = new Map();
  for (const edge of edges) {
    if (edge.source === selected) connected.add(edge.target);
    if (edge.target === selected) connected.add(edge.source);
    const key = [edge.source, edge.target].sort().join('|');
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(edge);
  }
  const defs = svg('defs', {});
  for (const [kind, [, color]] of Object.entries(edgesStyle)) {
    const marker = svg('marker', { id: `arrow-${kind}`, markerWidth: 7, markerHeight: 7,
      refX: 6, refY: 3.5, orient: 'auto', markerUnits: 'userSpaceOnUse' });
    marker.append(svg('path', { d: 'M0 0 L7 3.5 L0 7 Z', fill: color }));
    defs.append(marker);
  }
  map.append(defs);
  for (const group of groups.values()) {
    group.forEach((edge, index) => {
      const a = layout.points.get(edge.source), b = layout.points.get(edge.target);
      const dx = b.x - a.x, dy = b.y - a.y, length = Math.hypot(dx, dy) || 1;
      const sign = edge.source < edge.target ? 1 : -1;
      const curve = (index - (group.length - 1) / 2) * 34 * sign + 9;
      const path = a === b ? `M${a.x - 6} ${a.y} a19 19 0 1 1 12 0` :
        `M${a.x + dx * 13 / length} ${a.y + dy * 13 / length}
         Q${(a.x + b.x) / 2 - dy * curve / length} ${(a.y + b.y) / 2 + dx * curve / length}
         ${b.x - dx * 15 / length} ${b.y - dy * 15 / length}`;
      const [, color, dash] = edgesStyle[edge.kind];
      const line = svg('path', { d: path, class: 'edge', stroke: color, 'stroke-dasharray': dash,
        'data-muted': selected && ![edge.source, edge.target].includes(selected), 'aria-hidden': 'true' });
      if (edge.kind !== 'corroborates') line.setAttribute('marker-end', `url(#arrow-${edge.kind})`);
      map.append(line);
    });
  }
  for (const node of nodes) {
    const { x, y } = layout.points.get(node.id);
    const [label, color] = status(node);
    const group = svg('g', { transform: `translate(${x},${y})`, class: 'node', tabindex: '0',
      'data-kind': node.kind, 'data-id': node.id, 'data-selected': selected === node.id,
      'data-muted': selected && !connected.has(node.id), role: 'button',
      'aria-pressed': selected === node.id, 'aria-label': `${node.claim} (${label})` });
    group.style.setProperty('--node-color', color);
    const title = svg('title', {});
    title.textContent = `${node.claim} · ${label}`;
    group.append(title, svg('circle', { class: 'halo', r: 14 }), svg('circle', { class: 'core', r: 7 }));
    if (nodes.length <= 26 || connected.has(node.id)) {
      const text = svg('text', { y: 30, 'text-anchor': 'middle' });
      text.textContent = short(node.name === node.id.split(':')[1] && node.kind === 'session' ?
        node.claim : node.name.replaceAll('-', ' '), 26);
      group.append(text);
    }
    group.addEventListener('click', () => choose(node.id, true));
    group.addEventListener('keydown', event => {
      if (![' ', 'Enter'].includes(event.key)) return;
      event.preventDefault();
      choose(node.id, true);
    });
    map.append(group);
  }
}

function drawList(nodes, edges) {
  const order = [...nodes].sort((a, b) => priority.indexOf(a.status) - priority.indexOf(b.status));
  byId('tasks').replaceChildren(...order.map(node => {
    const item = element('button', 'task');
    item.type = 'button';
    item.dataset.id = node.id;
    item.setAttribute('aria-pressed', node.id === selected);
    const text = element('span', '', node.claim);
    text.append(element('small', '', `${node.kind === 'session' ? 'Session' : 'Standing test'} · ${node.name}`));
    const count = edges.filter(edge => [edge.source, edge.target].includes(node.id)).length;
    const links = element('span', 'links', String(count));
    links.setAttribute('aria-label', `${count} relationships`);
    item.append(text, badge(node), links);
    item.addEventListener('click', () => choose(node.id, true));
    return item;
  }));
}

function detailRow(title, value, tag = 'p') {
  const row = element('div', 'detail-row');
  row.append(element('p', 'section-label', title), element(tag, '', value));
  return row;
}

function drawDetails(nodes, edges) {
  const detail = byId('detail');
  const lookup = new Map(nodes.map(node => [node.id, node]));
  const node = lookup.get(selected);
  detail.replaceChildren();
  if (!node) {
    detail.append(element('p', 'muted', 'Select a contract to inspect it.'));
    return;
  }
  detail.append(badge(node), element('h2', 'detail-heading', node.claim),
    element('p', 'detail-id', `${node.kind === 'session' ? 'Session task' : 'Standing test'} · ${node.name}`));
  if (node.checked) detail.append(detailRow('Last check', new Date(node.checked).toLocaleString()));
  if (node.reason) detail.append(detailRow('Why it needs a check', node.reason));
  if (node.wave) detail.append(detailRow('Wave', String(node.wave)));
  if (node.layer) detail.append(detailRow('Layer', node.layer));
  if (node.test) {
    const command = node.test.map(arg => /^[\w./:@=+-]+$/.test(arg) ? arg : JSON.stringify(arg)).join(' ');
    detail.append(detailRow('Test command', command, 'code'));
  }
  if (node.proof) detail.append(detailRow('Evidence', node.proof));
  const links = edges.filter(edge => [edge.source, edge.target].includes(node.id));
  if (!links.length) return;
  const related = element('div', 'related');
  for (const edge of links) {
    const peer = lookup.get(edge.source === node.id ? edge.target : edge.source);
    if (!peer) continue;
    const item = element('button', '', peer.claim);
    item.type = 'button';
    const label = relationText(edge, node.id);
    item.append(element('small', '', edge.label ? `${label} · ${edge.label}` : label));
    item.addEventListener('click', () => {
      byId('search').value = '';
      choose(peer.id, true);
    });
    related.append(item);
  }
  const row = element('div', 'detail-row');
  row.append(element('p', 'section-label', 'Relationships'), related);
  detail.append(row);
}

function drawLegend(edges) {
  const kinds = new Set(edges.map(edge => edge.kind));
  byId('legend').replaceChildren(...Object.entries(edgesStyle).filter(([kind]) => kinds.has(kind))
    .map(([kind, [label, color, dash]]) => {
      const item = element('button', dash ? 'dashed' : '');
      item.type = 'button';
      item.style.setProperty('--edge-color', color);
      item.setAttribute('aria-pressed', !hiddenEdges.has(kind));
      const swatch = element('i');
      swatch.setAttribute('aria-hidden', 'true');
      item.append(swatch, document.createTextNode(label));
      item.addEventListener('click', () => {
        if (!hiddenEdges.delete(kind)) hiddenEdges.add(kind);
        render();
        [...byId('legend').children].find(button => button.textContent === label)?.focus();
      });
      return item;
    }));
}

function runBadge(outcome) {
  const labels = { pass: 'Passed', fail: 'Failed' };
  return badge({ status: outcome }, labels[outcome]);
}

function drawRunReceipt(run) {
  const detail = byId('run-detail');
  detail.hidden = !run;
  detail.replaceChildren();
  if (!run) return;

  const summary = element('div', 'run-summary');
  summary.append(runBadge(run.outcome), element('h3', '', run.topic));
  const facts = element('div', 'run-facts');
  facts.append(detailRow('Delivery', run.delivery), detailRow('Started', new Date(run.started).toLocaleString()));
  if (run.finished) facts.append(detailRow('Finished', new Date(run.finished).toLocaleString()));
  if (run.repair) facts.append(detailRow('Repair', run.repair.replaceAll('-', ' ')));

  const checks = element('div', 'run-checks');
  const passCount = run.checks.filter(check => check.status === 'PASS').length;
  const checkHeading = element('div', 'run-check-heading');
  checkHeading.append(element('h4', '', 'Contract checks'));
  if (run.checks.length) checkHeading.append(element('span', 'muted', `${passCount} of ${run.checks.length} passed`));
  checks.append(checkHeading);
  if (!run.checks.length) checks.append(element('p', 'muted', 'No contracts subscribed to this event.'));
  for (const check of run.checks) {
    const row = element('button', 'run-check');
    row.type = 'button';
    row.dataset.check = check.name;
    const title = element('span', 'run-check-name', check.name);
    if (run.triggers.includes(check.name)) title.append(element('small', '', 'Triggered by this event'));
    if (check.initial) title.append(element('small', '', `Initial result · ${check.initial.toLowerCase()}`));
    const arrow = element('span', 'run-arrow', '↗');
    arrow.setAttribute('aria-hidden', 'true');
    row.append(title, runBadge(check.status?.toLowerCase() || 'pending'), arrow);
    row.addEventListener('click', async () => {
      selected = `test:${check.name}`;
      sessionSelection = 'standing';
      byId('search').value = '';
      await setView('list');
      if (view === 'list' && selected) choose(selected, true);
    });
    checks.append(row);
  }
  const receipt = element('div', 'run-source');
  receipt.append(detailRow('Receipt', run.receipt, 'code'));
  detail.append(summary, facts, checks, receipt);
}

function drawRuns() {
  if (!runSnapshot) return;
  const { runs } = runSnapshot;
  byId('run-count').textContent = runs.length === 30 ? 'Latest 30' : String(runs.length);
  if (!runs.some(run => run.id === selectedRun)) selectedRun = runs[0]?.id;
  const focused = document.activeElement.dataset;
  const list = byId('run-list');
  list.replaceChildren();
  if (!runs.length) list.append(element('p', 'empty', 'Runs appear when a named event or file watcher checks this project.'));
  for (const run of runs) {
    const item = element('button', 'run-item');
    item.type = 'button';
    item.dataset.runId = run.id;
    item.setAttribute('aria-pressed', run.id === selectedRun);
    const label = element('span', 'run-label', run.topic);
    label.append(element('small', 'run-delivery', run.delivery),
      element('small', '', new Date(run.started).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })));
    item.append(label, runBadge(run.outcome));
    item.addEventListener('click', () => { selectedRun = run.id; drawRuns(); });
    list.append(item);
  }
  drawRunReceipt(runs.find(run => run.id === selectedRun));
  if (focused.runId) [...list.children].find(item => item.dataset.runId === focused.runId)?.focus();
  if (focused.check) [...byId('run-detail').querySelectorAll('[data-check]')].find(item => item.dataset.check === focused.check)?.focus();
}

function showTab() {
  for (const tab of tabs) byId(`${tab}-view`).setAttribute('aria-pressed', view === tab);
  byId('runs-workspace').hidden = view !== 'runs';
  byId('graph-workspace').hidden = view === 'runs';
  byId('graph-tools').hidden = view === 'runs';
}

function render() {
  if (!snapshot) return;
  const query = byId('search').value.trim().toLowerCase();
  const nodes = snapshot.nodes.filter(node => (node.claim + ' ' + node.name).toLowerCase().includes(query));
  const ids = new Set(nodes.map(node => node.id));
  const edges = snapshot.edges.filter(edge => ids.has(edge.source) && ids.has(edge.target) && !hiddenEdges.has(edge.kind));
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  byId('counts').textContent = `${plural(nodes.length, 'contract')} · ${plural(edges.length, 'relationship')}`;
  byId('map-panel').hidden = view !== 'map' || !nodes.length;
  byId('zoom').hidden = byId('map-panel').hidden;
  byId('list-panel').hidden = view !== 'list' || !nodes.length;
  byId('empty').hidden = !!nodes.length;
  byId('empty').textContent = query ? 'No contracts match this search.' : 'This project has no contracts in this view.';
  if (view === 'map') drawGraph(nodes, edges);
  else drawList(nodes, edges);
  drawDetails(snapshot.nodes, snapshot.edges);
  drawLegend(snapshot.edges);
}

function choose(id, focus) {
  selected = id;
  render();
  if (focus) {
    const container = view === 'map' ? map : byId('tasks');
    [...container.querySelectorAll('[data-id]')].find(item => item.dataset.id === id)?.focus();
  }
}

function applySnapshot(data) {
  const sessionPicker = byId('sessions');
  const activeElement = document.activeElement;
  const options = [new Option('Current or latest session', ''), new Option('Standing tests only', 'standing')];
  for (const entry of data.sessions) {
    const date = new Date(entry.modified).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
    const title = `${entry.id.slice(-8)} · ${date}`;
    options.push(new Option(entry.id === data.preferred ? `Current · ${entry.id.slice(-8)}` : title, entry.id));
  }
  sessionPicker.replaceChildren(...options);
  sessionPicker.value = sessionSelection;
  const layoutKey = JSON.stringify([data.nodes.map(node => node.id), data.edges.map(edge => [edge.source, edge.target])]);
  if (layout?.key !== layoutKey) {
    layout = { ...arrange(data.nodes, data.edges), key: layoutKey };
  }
  snapshot = data;
  if (!data.nodes.some(node => node.id === selected)) selected = undefined;
  render();
  if (activeElement.dataset?.id) {
    const sameNode = [...document.querySelectorAll('[data-id]')].find(item => item.dataset.id === activeElement.dataset.id);
    sameNode?.focus();
  }
}

async function update() {
  const request = ++fetchVersion;
  const route = view === 'runs' ? './runs' : `./graph${sessionSelection ? `?session=${encodeURIComponent(sessionSelection)}` : ''}`;
  const warnings = byId('warnings');
  try {
    const response = await fetch(route, { cache: 'no-store' });
    const data = await response.json();
    if (request !== fetchVersion) return;
    if (!response.ok) throw new Error(data.error || 'Could not read the project.');
    byId('connection-dot').dataset.live = 'true';
    byId('connection-label').textContent = 'Live';
    byId('project').textContent = data.project;
    const preview = byId('product-preview');
    preview.hidden = !data.productPreview;
    if (data.productPreview) preview.href = data.productPreview;
    else preview.removeAttribute('href');
    warnings.textContent = data.warnings.join('\n');
    warnings.hidden = !warnings.textContent;
    const key = `${route}:${JSON.stringify(data)}`;
    if (key !== fingerprint) {
      fingerprint = key;
      if (view === 'runs') {
        runSnapshot = data;
        drawRuns();
      } else applySnapshot(data);
    }
  } catch (error) {
    if (request !== fetchVersion) return;
    byId('connection-dot').dataset.live = 'false';
    byId('connection-label').textContent = snapshot || runSnapshot ? 'Update unavailable' : 'Unable to load';
    warnings.textContent = error.message;
    warnings.hidden = false;
    fingerprint = undefined;
  }
}

function setView(next) {
  view = next;
  history.replaceState(null, '', `#${view}`);
  showTab();
  if (view !== 'runs') render();
  return update();
}
for (const tab of tabs) byId(`${tab}-view`).addEventListener('click', () => setView(tab));
byId('search').addEventListener('input', render);
byId('sessions').addEventListener('change', event => {
  sessionSelection = event.target.value;
  selected = undefined;
  zoom = 1; originX = 0; originY = 0;
  update();
});
function scale(factor) {
  zoom = Math.max(.7, Math.min(4, zoom * factor));
  zoomMap();
}
byId('zoom-out').addEventListener('click', () => scale(1 / 1.22));
byId('zoom-in').addEventListener('click', () => scale(1.22));
byId('zoom-reset').addEventListener('click', () => { zoom = 1; originX = 0; originY = 0; zoomMap(); });
let drag;
map.addEventListener('pointerdown', event => {
  if (!layout || event.target.closest('.node') || event.button !== 0) return;
  drag = { id: event.pointerId, x: event.clientX, y: event.clientY, originX, originY };
  map.setPointerCapture(event.pointerId);
  map.classList.add('dragging');
});
map.addEventListener('pointermove', event => {
  if (drag?.id !== event.pointerId) return;
  const matrix = map.getScreenCTM();
  originX = drag.originX - (event.clientX - drag.x) / matrix.a;
  originY = drag.originY - (event.clientY - drag.y) / matrix.d;
  zoomMap();
});
map.addEventListener('lostpointercapture', () => { drag = undefined; map.classList.remove('dragging'); });
showTab();
update();
setInterval(() => {
  if (!document.hidden) update();
}, 1800);
