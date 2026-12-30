const stages = [
  ['todo', 'To Do'],
  ['in-progress', 'In Progress'],
  ['review', 'Review'],
  ['done', 'Done'],
];

function element(tag, text, attributes = {}) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  for (const [name, value] of Object.entries(attributes)) item.setAttribute(name, value);
  return item;
}

const ROUTE = /^#task-boards(?:\/([\w-]+))?$/;
const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" '
  + 'stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="4" width="4.5" height="16" rx="1"/>'
  + '<rect x="9.75" y="4" width="4.5" height="10" rx="1"/><rect x="16" y="4" width="4.5" height="13" rx="1"/></svg>';

const board = element('section', '', {id: 'wf-board', 'aria-labelledby': 'wf-project-title', hidden: ''});
const header = element('header');
const heading = element('h1', 'Task boards', {id: 'wf-project-title', tabindex: '-1'});
const allProjects = element('a', 'All projects', {href: '#task-boards', class: 'wf-button', hidden: ''});
const picker = element('select', '', {id: 'wf-picker', 'aria-label': 'Project', hidden: ''});
const close = element('button', 'Close', {type: 'button'});
const nav = element('nav', '', {'aria-label': 'Task board projects'});
nav.append(allProjects, picker, close);
header.append(heading, nav);
const notice = element('p', '', {role: 'status', id: 'wf-notice'});
const content = element('div', '', {id: 'wf-content'});
board.append(header, notice, content);
document.body.append(board);

let activeView;
let admin = {token: null, allowed: false};
let covered = [];
let warned = false;
let wanted = wantedRoute();

function boardRoute() {
  const match = location.hash.match(ROUTE);
  return match && {folder: match[1]};
}

function wantedRoute() {
  return boardRoute() && {path: location.pathname, hash: location.hash};
}

function entryTarget() {
  const folder = location.pathname.match(/^\/folders\/([\w-]+)\/?$/)?.[1];
  return folder ? `#task-boards/${folder}` : '#task-boards';
}

// The API accepts administrators only, so nobody else is offered the entry.
async function checkAdmin() {
  const token = localStorage.getItem('token');
  if (token === admin.token) return;
  const current = admin = {token, allowed: false};
  if (token) {
    try {
      const response = await fetch('/api/v1/auths/', {headers: {Authorization: `Bearer ${token}`}, cache: 'no-store'});
      if (response.status >= 500) throw new Error('Open WebUI is not ready.');
      current.allowed = response.ok && (await response.json()).role === 'admin';
    } catch {
      // Ask again shortly rather than hiding the entry for good.
      setTimeout(() => {
        if (admin !== current) return;
        admin = {token: null, allowed: false};
        syncSoon();
      }, 5000);
      return;
    }
  }
  if (admin === current) sync();
}

// A button, because Open WebUI opens every "#sidebar a[href]" click in its own page tabs.
function entry(id, className, label) {
  const button = element('button', '', {id, class: className, type: 'button', 'aria-label': 'Task boards'});
  const icon = element('span', '', {class: 'wf-entry-icon'});
  icon.innerHTML = ICON;
  button.append(icon);
  if (label) button.append(element('span', label));
  button.addEventListener('click', (event) => {
    // A click that reaches the collapsed rail itself would open the sidebar.
    event.stopPropagation();
    location.hash = entryTarget();
  });
  return button;
}

// Open WebUI renders an open sidebar and a collapsed rail, and rebuilds either at any time.
function placeEntries() {
  const newChat = document.querySelector('a#sidebar-new-chat-button');
  const rail = document.querySelector('#sidebar-open-button')?.closest('#sidebar');
  const railNewChat = rail?.querySelector('a[href="/"]');
  if (!admin.allowed) {
    document.querySelectorAll('#wf-entry, #wf-rail-entry').forEach((item) => item.remove());
    return;
  }
  if (newChat && !document.getElementById('wf-entry')) {
    const row = element('div', '', {class: newChat.parentElement.className});
    row.append(entry('wf-entry', newChat.className, 'Task boards'));
    newChat.parentElement.after(row);
  }
  if (railNewChat && !document.getElementById('wf-rail-entry')) {
    railNewChat.parentElement.after(entry('wf-rail-entry', railNewChat.className));
  }
  if (!newChat && !railNewChat && document.getElementById('sidebar') && !warned) {
    warned = true;
    console.warn('Task boards could not find the Open WebUI sidebar. Open #task-boards directly.');
  }
  for (const link of document.querySelectorAll('#wf-entry, #wf-rail-entry')) {
    if (activeView && !link.hasAttribute('aria-current')) link.setAttribute('aria-current', 'page');
    if (!activeView && link.hasAttribute('aria-current')) link.removeAttribute('aria-current');
  }
}

function sidebars() {
  const row = document.getElementById('sidebar')?.parentElement
    ?? document.querySelector('a#sidebar-new-chat-button')?.closest('.app > *')
    // On a phone a closed sidebar is not in the page at all.
    ?? document.querySelector('.app > *');
  const items = [...(row?.children ?? [])];
  const side = items.filter((item) => item.id === 'sidebar' || item.querySelector('a#sidebar-new-chat-button'));
  return {side, rest: items.filter((item) => !side.includes(item))};
}

const resized = new ResizeObserver(() => placeBoard());
const observed = new Set();

function placeBoard() {
  const {side, rest} = sidebars();
  for (const item of observed) if (!side.includes(item)) { resized.unobserve(item); observed.delete(item); }
  for (const item of side) if (!observed.has(item)) { resized.observe(item); observed.add(item); }
  const phone = matchMedia('(max-width: 767px)').matches;
  const edge = phone ? 0 : Math.max(0, ...side.map((item) => item.getBoundingClientRect().right));
  const left = `${edge}px`;
  if (board.style.left !== left) board.style.left = left;
  // The chat stays loaded underneath but must not be reachable by keyboard.
  const cover = activeView ? rest : [];
  for (const item of covered) if (!cover.includes(item)) item.inert = false;
  for (const item of cover) if (!item.inert) item.inert = true;
  covered = cover;
  showBriefToggles();
}

// Whether a brief is cut off depends on the column width, so check again after a resize.
function showBriefToggles() {
  const cut = [...content.querySelectorAll('.wf-brief:not(.wf-open)')]
    .map((brief) => [brief.nextElementSibling, brief.scrollHeight > brief.clientHeight + 1]);
  for (const [more, needed] of cut) if (more.hidden === needed) more.hidden = !needed;
}

function sync() {
  checkAdmin();
  const route = admin.allowed ? boardRoute() : null;
  if (!route && activeView) leave();
  if (route && (!activeView || activeView.folder !== route.folder)) openView(route.folder);
  placeEntries();
  placeBoard();
}

let queued = false;
function syncSoon() {
  if (queued) return;
  queued = true;
  requestAnimationFrame(() => { queued = false; sync(); });
}

// Open WebUI uses client-side navigation. Also handle back/forward and sign-out.
window.navigation?.addEventListener('currententrychange', (event) => {
  if (event.navigationType === 'replace' && wanted && !boardRoute() && location.pathname === wanted.path) {
    // Open WebUI rewrites the address shortly after a chat loads, which drops the board.
    history.replaceState(history.state, '', location.pathname + location.search + wanted.hash);
  } else {
    wanted = wantedRoute();
  }
  syncSoon();
});
for (const event of ['popstate', 'hashchange', 'storage', 'resize']) window.addEventListener(event, syncSoon);
new MutationObserver((changes) => {
  if (changes.some((change) => !board.contains(change.target))) syncSoon();
}).observe(document.body, {childList: true, subtree: true});

function clearRoute() {
  if (!boardRoute()) return;
  location.hash = '';
  history.replaceState(history.state, '', location.pathname + location.search);
  sync();
}

close.addEventListener('click', clearRoute);
picker.addEventListener('change', () => { location.hash = `task-boards/${picker.value}`; });
document.addEventListener('keydown', (event) => {
  const ours = event.target === document.body || board.contains(event.target);
  if (activeView && ours && event.key === 'Escape' && event.target.tagName !== 'SELECT') clearRoute();
});
document.addEventListener('click', (event) => {
  const own = event.target.closest?.('#wf-entry, #wf-rail-entry');
  if (own) {
    // On a phone the open sidebar would cover the board. This is its close button.
    if (matchMedia('(max-width: 767px)').matches) {
      document.querySelector('button[class*="w-resize"]')?.click();
    }
    return;
  }
  // A link that opens elsewhere leaves this page, and the board, as they are.
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
      || event.target.closest?.('a[target="_blank"], a[download]')) return;
  // Choosing the page already underneath does not change the address, so close here.
  if (activeView && event.target.closest?.('a[href], [id^="folder-"][id$="-button"]')
      && !event.target.closest('[id$="-expand-button"]') && !board.contains(event.target)) {
    const before = location.href;
    setTimeout(() => { if (location.href === before) clearRoute(); }, 150);
  }
}, true);

function leave() {
  activeView.controller.abort();
  activeView = undefined;
  const focused = board.contains(document.activeElement);
  board.hidden = true;
  placeBoard();
  if (!focused) return;
  const target = [...document.querySelectorAll('#wf-entry, #wf-rail-entry')]
    .find((item) => item.checkVisibility({visibilityProperty: true}) && item.getBoundingClientRect().right > 0);
  target?.focus();
}

function openView(folder) {
  activeView?.controller.abort();
  const view = {folder, controller: new AbortController(), busy: false};
  activeView = view;
  heading.textContent = folder ? 'Task board' : 'Task boards';
  allProjects.hidden = picker.hidden = !folder;
  content.replaceChildren();
  notice.textContent = folder ? 'Loading tasks…' : 'Loading projects…';
  board.hidden = false;
  board.scrollTop = 0;
  placeBoard();
  heading.focus();
  const load = folder ? Promise.all([refresh(view), fillPicker(view)]) : showProjects(view);
  load.catch((error) => showError(view, error));
}

async function projectFolders(view) {
  const folders = await fetchJson(view, '/api/v1/folders/');
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  return folders.map((folder) => {
    const names = [folder.name];
    const seen = new Set([folder.id]);
    let parent = byId.get(folder.parent_id);
    while (parent && !seen.has(parent.id)) {
      names.unshift(parent.name);
      seen.add(parent.id);
      parent = byId.get(parent.parent_id);
    }
    return {id: folder.id, name: names.join(' / ')};
  }).sort((a, b) => a.name.localeCompare(b.name));
}

async function fillPicker(view) {
  const folders = await projectFolders(view);
  if (view !== activeView) return;
  picker.replaceChildren(...folders.map((folder) => element('option', folder.name, {value: folder.id})));
  if (!folders.some((folder) => folder.id === view.folder)) {
    picker.prepend(element('option', 'Choose a project', {value: '', disabled: ''}));
    picker.value = '';
    return;
  }
  picker.value = view.folder;
}

async function showProjects(view) {
  const folders = await projectFolders(view);
  if (view !== activeView) return;
  notice.textContent = folders.length ? 'Choose a project.'
    : 'Create a folder in the Open WebUI sidebar, then open Task boards again.';
  if (!folders.length) return;
  const list = element('ul', '', {class: 'wf-projects', 'aria-label': 'Projects'});
  for (const folder of folders) {
    const item = element('li');
    item.append(element('a', folder.name, {href: `#task-boards/${folder.id}`}));
    list.append(item);
  }
  content.replaceChildren(list);
}

function request(view, path = '', method = 'GET', body) {
  return fetchJson(view, `/api/v1/workforce/folders/${encodeURIComponent(view.folder)}${path}`, method, body);
}

async function fetchJson(view, url, method = 'GET', body) {
  const token = localStorage.getItem('token');
  if (!token) throw new Error('Sign in to open the task board.');
  const response = await fetch(url, {
    method,
    headers: {Authorization: `Bearer ${token}`, ...(body && {'Content-Type': 'application/json'})},
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
    signal: view.controller.signal,
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not save or load tasks.');
  }
  return data;
}

function showError(view, error) {
  if (view === activeView && !view.controller.signal.aborted) notice.textContent = error.message;
}

async function refresh(view, message = '') {
  const data = await request(view);
  if (view !== activeView || view.controller.signal.aborted) return;
  if (heading.textContent !== data.folder) heading.textContent = data.folder;
  render(view, data);
  notice.textContent = message;
}

async function save(view, control, path, method, body, message) {
  if (view.busy) return false;
  view.busy = true;
  const controls = [...content.querySelectorAll('button, select, input, textarea')];
  controls.forEach((item) => { item.disabled = true; });
  notice.textContent = 'Saving…';
  try {
    await request(view, path, method, body);
    await refresh(view, message);
    document.getElementById(control.id)?.focus();
    return true;
  } catch (error) {
    showError(view, error);
    controls.forEach((item) => { item.disabled = false; });
    return false;
  } finally {
    view.busy = false;
  }
}

function render(view, data) {
  const actions = element('div', '', {class: 'wf-actions'});
  const panel = element('div', '', {class: 'wf-panel'});
  const form = element('form', '', {hidden: ''});
  const title = element('input', '', {id: 'wf-title', required: '', maxlength: '180'});
  const brief = element('textarea', '', {id: 'wf-brief', required: '', maxlength: '8000', rows: '3'});
  const agent = element('select', '', {id: 'wf-agent', required: ''});
  agent.append(element('option', 'Choose an agent', {value: ''}));
  for (const name of data.agents) agent.append(element('option', name, {value: name}));
  const submit = element('button', 'Create task', {type: 'submit'});
  const newTask = element('button', 'New task', {id: 'wf-new-task', type: 'button', class: 'wf-primary'});
  form.append(
    element('label', 'Title', {for: title.id}), title,
    element('label', 'Brief', {for: brief.id}), brief,
    element('label', 'Agent', {for: agent.id}), agent, submit,
  );
  let submission = crypto.randomUUID();
  form.addEventListener('input', () => { submission = crypto.randomUUID(); });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    save(view, newTask, '/tasks', 'POST', {
      submission, title: title.value, brief: brief.value, agent: agent.value,
    }, 'Task added to To Do.');
  });
  actions.append(newTask);
  panel.append(form);
  const toggles = [[newTask, form]];

  if (data.unfiled.length) {
    const addSummary = element('button', 'Add existing task', {id: 'wf-add-existing', type: 'button'});
    const existing = element('form', '', {hidden: ''});
    const select = element('select', '', {id: 'wf-existing', required: ''});
    select.append(element('option', 'Choose an unfiled task', {value: ''}));
    for (const task of data.unfiled) select.append(element('option', task.title, {value: task.id}));
    existing.append(element('label', 'Unfiled task', {for: select.id}), select,
      element('button', 'Add to board', {type: 'submit'}));
    existing.addEventListener('submit', (event) => {
      event.preventDefault();
      save(view, addSummary, `/tasks/${select.value}`, 'PUT', undefined, 'Task added to To Do.');
    });
    actions.append(addSummary);
    panel.append(existing);
    toggles.push([addSummary, existing]);
  }
  for (const [button, target] of toggles) {
    button.setAttribute('aria-expanded', 'false');
    button.addEventListener('click', () => {
      const opening = target.hidden;
      for (const [other, item] of toggles) {
        item.hidden = item !== target || !opening;
        other.setAttribute('aria-expanded', String(!item.hidden));
      }
      if (opening) target.querySelector('input, select').focus();
    });
  }

  const columns = element('div', '', {class: 'wf-columns'});
  for (const [stage, label] of stages) {
    const cards = data.cards.filter((card) => card.stage === stage);
    const column = element('section', '', {class: 'wf-column', 'aria-labelledby': `wf-${stage}`});
    const title = element('h2', label, {id: `wf-${stage}`});
    title.append(element('span', cards.length.toString(), {class: 'wf-count'}));
    column.append(title);
    for (const card of cards) column.append(renderCard(view, card, data.task_url));
    if (!cards.length) column.append(element('p', 'No tasks', {class: 'wf-empty'}));
    columns.append(column);
  }
  content.replaceChildren(actions, panel, columns);
  showBriefToggles();
}

function renderCard(view, card, taskUrl) {
  const item = element('article', '', {class: 'wf-card'});
  const brief = element('p', card.brief, {class: 'wf-brief', id: `wf-brief-${card.id}`});
  const more = element('button', 'Show more', {
    type: 'button', class: 'wf-more', 'aria-expanded': 'false', 'aria-controls': brief.id,
  });
  more.addEventListener('click', () => {
    const open = brief.classList.toggle('wf-open');
    more.textContent = open ? 'Show less' : 'Show more';
    more.setAttribute('aria-expanded', String(open));
  });
  const footer = element('div', '', {class: 'wf-card-footer'});
  const move = element('select', '', {
    id: `wf-stage-${card.id}`, 'aria-label': `Status for ${card.title}`,
  });
  for (const [value, label] of stages) move.append(element('option', label, {value}));
  move.value = card.stage;
  move.addEventListener('change', async () => {
    const saved = await save(view, move, `/tasks/${card.id}`, 'PATCH',
      {stage: move.value}, 'Task moved.');
    if (!saved) move.value = card.stage;
  });
  footer.append(move, element('a', 'Details', {
    href: taskUrl + card.id, target: '_blank', rel: 'noopener', 'aria-label': `Details for ${card.title}`,
  }));
  item.append(
    element('h3', card.title),
    element('p', card.agent, {class: 'wf-agent'}),
    brief,
    more,
    footer,
  );
  return item;
}

sync();
