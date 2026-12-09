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

const launch = element('button', 'Task boards', {id: 'wf-launch', type: 'button', hidden: ''});
const dialog = element('dialog', '', {id: 'wf-board', 'aria-labelledby': 'wf-project-title'});
const heading = element('h2', 'Task board', {id: 'wf-project-title'});
const close = element('button', 'Close', {type: 'button', autofocus: ''});
const projects = element('button', 'All projects', {type: 'button', hidden: ''});
const buttons = element('div', '', {class: 'wf-header-actions'});
buttons.append(projects, close);
const header = element('header');
const notice = element('p', '', {role: 'status', id: 'wf-notice'});
const content = element('div', '', {id: 'wf-content'});
header.append(heading, buttons);
dialog.append(header, notice, content);
document.body.append(launch, dialog);

let activeView;

function folderId() {
  return location.pathname.match(/^\/folders\/([\w-]+)\/?$/)?.[1];
}

function syncRoute() {
  const id = folderId();
  launch.hidden = !localStorage.getItem('token') || location.pathname.startsWith('/auth');
  const label = id ? 'Task board' : 'Task boards';
  if (launch.textContent !== label) launch.textContent = label;
  if (dialog.open && (launch.hidden || location.pathname !== activeView?.pathname)) dialog.close();
}

// Open WebUI uses client-side navigation. Also handle back/forward and sign-out.
window.navigation?.addEventListener('currententrychange', syncRoute);
window.addEventListener('popstate', syncRoute);
window.addEventListener('storage', syncRoute);
new MutationObserver(syncRoute).observe(document.body, {childList: true, subtree: true});
syncRoute();

close.addEventListener('click', () => dialog.close());
dialog.addEventListener('close', () => {
  activeView?.controller.abort();
  activeView = undefined;
  launch.focus();
});
launch.addEventListener('click', () => openView(folderId()));
projects.addEventListener('click', () => openView());

function openView(folder) {
  activeView?.controller.abort();
  const view = {folder, pathname: location.pathname, controller: new AbortController(), busy: false};
  activeView = view;
  heading.textContent = folder ? 'Task board' : 'Task boards';
  projects.hidden = !folder;
  content.replaceChildren();
  notice.textContent = folder ? 'Loading tasks…' : 'Loading projects…';
  if (!dialog.open) dialog.showModal();
  const load = folder ? refresh(view) : showProjects(view);
  load.catch((error) => showError(view, error));
}

async function showProjects(view) {
  const folders = await fetchJson(view, '/api/v1/folders/');
  if (view !== activeView || view.controller.signal.aborted) return;
  notice.textContent = folders.length ? '' : 'Create a folder in the Open WebUI sidebar, then open Task boards again.';
  if (!folders.length) return;
  const list = element('ul', '', {class: 'wf-projects', 'aria-label': 'Project folders'});
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  for (const folder of folders) {
    const names = [folder.name];
    const seen = new Set([folder.id]);
    let parent = byId.get(folder.parent_id);
    while (parent && !seen.has(parent.id)) {
      names.unshift(parent.name);
      seen.add(parent.id);
      parent = byId.get(parent.parent_id);
    }
    const item = element('li');
    const button = element('button', names.join(' / '), {type: 'button'});
    button.addEventListener('click', () => openView(folder.id));
    item.append(button);
    list.append(item);
  }
  content.replaceChildren(list);
  list.querySelector('button')?.focus();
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
  const title = `${data.folder} · Task board`;
  if (heading.textContent !== title) heading.textContent = title;
  render(view, data);
  notice.textContent = message;
}

async function save(view, control, path, method, body, message) {
  if (view.busy) return false;
  view.busy = true;
  const controls = [...content.querySelectorAll('button, select')];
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
  const create = element('details');
  const form = element('form');
  const title = element('input', '', {id: 'wf-title', required: '', maxlength: '180'});
  const brief = element('textarea', '', {id: 'wf-brief', required: '', maxlength: '8000', rows: '3'});
  const agent = element('select', '', {id: 'wf-agent', required: ''});
  agent.append(element('option', 'Choose an agent', {value: ''}));
  for (const name of data.agents) agent.append(element('option', name, {value: name}));
  const submit = element('button', 'Create task', {type: 'submit'});
  const newTask = element('summary', 'New task', {id: 'wf-new-task'});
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
  create.append(newTask, form);
  actions.append(create);

  if (data.unfiled.length) {
    const add = element('details');
    const addSummary = element('summary', 'Add existing task', {id: 'wf-add-existing'});
    const existing = element('form');
    const select = element('select', '', {id: 'wf-existing', required: ''});
    select.append(element('option', 'Choose an unfiled task', {value: ''}));
    for (const task of data.unfiled) select.append(element('option', task.title, {value: task.id}));
    existing.append(element('label', 'Unfiled task', {for: select.id}), select,
      element('button', 'Add to board', {type: 'submit'}));
    existing.addEventListener('submit', (event) => {
      event.preventDefault();
      save(view, addSummary, `/tasks/${select.value}`, 'PUT', undefined, 'Task added to To Do.');
    });
    add.append(addSummary, existing);
    actions.append(add);
  }

  const columns = element('div', '', {class: 'wf-columns'});
  for (const [stage, label] of stages) {
    const cards = data.cards.filter((card) => card.stage === stage);
    const column = element('section', '', {class: 'wf-column', 'aria-labelledby': `wf-${stage}`});
    const title = element('h3', label, {id: `wf-${stage}`});
    title.append(element('span', cards.length.toString(), {class: 'wf-count'}));
    column.append(title);
    for (const card of cards) column.append(renderCard(view, card, data.task_url));
    if (!cards.length) column.append(element('p', 'No tasks', {class: 'wf-empty'}));
    columns.append(column);
  }
  content.replaceChildren(actions, columns);
}

function renderCard(view, card, taskUrl) {
  const item = element('article', '', {class: 'wf-card'});
  const details = element('details');
  details.append(element('summary', 'Brief'), element('p', card.brief));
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
  item.append(
    element('h4', card.title),
    element('p', card.agent, {class: 'wf-agent'}),
    details,
    move,
    element('a', 'Open task details', {href: taskUrl + card.id, target: '_blank', rel: 'noopener'}),
  );
  return item;
}
