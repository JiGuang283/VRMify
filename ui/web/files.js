// File list: add / remove, per-file status, multi-model archive directory and outputs, drag & drop.
import { $, S, api, errText, esc, pick, t, toast } from './core.js';
import { modelUrl, previewFile } from './preview.js';
import { modelOf } from './tune.js';

const fmtSize = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB';

let pwCtx = null;          // { fid, action: 'preview' | 'convert' }
let pwPending = null;      // { fid, action } — remembers last submitted password to re-prompt on wrong password

export function consumePwRetry(fid) {
  if (pwPending && pwPending.fid === fid) {
    const act = pwPending.action;
    pwPending = null;
    return act;
  }
  return null;
}

export function openPwModal(fid, action = 'preview', wrong = false) {
  const f = S.files.find((x) => x.id === fid);
  if (!f) return;
  pwCtx = { fid, action };
  $('pwFile').textContent = f.name;
  $('pwFile').title = f.path;
  const inp = $('pwInput');
  inp.value = '';
  inp.type = 'password';
  $('pwToggle').textContent = t('pwShow');
  const err = $('pwErr');
  err.hidden = !wrong;
  err.textContent = wrong ? t('pwWrong') : '';
  const lockedCount = S.files.filter((x) => x.need_password).length;
  $('pwAllRow').hidden = lockedCount <= 1;
  $('pwAll').checked = false;
  $('pwModal').hidden = false;
  requestAnimationFrame(() => inp.focus());
}

export function closePwModal() {
  $('pwModal').hidden = true;
  $('pwInput').value = '';
  pwCtx = null;
}

$('pwClose').onclick = closePwModal;
$('pwCancel').onclick = closePwModal;
$('pwModal').addEventListener('click', (e) => { if (e.target === $('pwModal')) closePwModal(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('pwModal').hidden) closePwModal(); });
$('pwToggle').onclick = () => {
  const inp = $('pwInput');
  const show = inp.type === 'password';
  inp.type = show ? 'text' : 'password';
  $('pwToggle').textContent = t(show ? 'pwHide' : 'pwShow');
  inp.focus();
};
$('pwForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!pwCtx) return;
  const { fid, action } = pwCtx;
  const password = $('pwInput').value;
  if (!password) {
    $('pwErr').hidden = false;
    $('pwErr').textContent = t('pwPlaceholder');
    $('pwInput').focus();
    return;
  }
  const all = !$('pwAllRow').hidden && $('pwAll').checked;
  const r = await api('/api/archive/password', { id: fid, password, all });
  closePwModal();
  if (r.error) return toast(errText(r.error, r.error_en));
  pwPending = { fid, action };
  if (action === 'convert') {
    if (S.busy) toast(t('pwSavedToast'));
    else api('/api/convert', { ids: r.ids || [fid] });
  } else {
    previewFile(fid);
  }
});

const rowById = new Map();

export function syncStartButton() {
  $('drop').classList.toggle('compact', S.files.length > 0);
  $('drop').firstElementChild.textContent = t(S.files.length ? 'dropHintShort' : 'dropHint');
  const conv = S.files.filter((f) => f.kind !== 'vrm' && f.status !== 'running');
  const todo = conv.filter((f) => f.status === 'pending' || f.status === 'error').length;
  const n = todo || conv.length;                     // nothing left to convert → the button converts everything again
  $('startLabel').textContent = t(todo || !n ? 'start' : 'restart');
  $('startCount').textContent = n ? `(${n})` : '';
  $('start').disabled = S.busy || !n;
}

function buildFileRow(f) {
  const li = document.createElement('li');
  li.className = 'file' + (f.id === S.current ? ' current' : '');
  li.dataset.fid = f.id;
  const btn = (act, icon, key) => `<button class="icon" data-act="${act}" title="${esc(t(key))}" aria-label="${esc(t(key))}">${icon}</button>`;
  const chipCls = f.need_password && f.status !== 'running' && f.status !== 'done' ? 'locked' : f.status;
  li.innerHTML = `<div class="row1"><span class="kind">${f.kind}</span>
    <span class="name" title="${esc(f.path)} · ${fmtSize(f.size)}">${esc(f.name)}</span>
    ${f.tuned ? `<span class="chip tuned" title="${esc(t('tuned'))}">✎</span>` : ''}<span class="chip ${chipCls}">${t('st_' + chipCls)}</span>
    ${btn('preview', '👁', 'preview')}${btn('reveal', '📂', 'reveal')}${btn('remove', '✕', 'remove')}</div>`;

  const multi = Array.isArray(f.members) && f.members.length >= 2;
  let extraOuts = f.outputs;
  if (multi) {
    const outByName = new Map(f.outputs.map((o) => [modelOf(o.name), o]));
    const memberNames = new Set(f.members.map((m) => m.name));
    extraOuts = f.outputs.filter((o) => !memberNames.has(modelOf(o.name)));
    const baseCounts = {};
    for (const m of f.members) {
      const b = m.rel.split('/').pop();
      baseCounts[b] = (baseCounts[b] || 0) + 1;
    }
    const open = f.id in S.expanded ? S.expanded[f.id] : (f.members.length <= 6);
    const wrap = document.createElement('div'); wrap.className = 'members';
    wrap.innerHTML = `<div class="members-head" data-act="toggle-members"><span>${open ? '▾' : '▸'}</span><span>${esc(t('archiveModels', { n: f.members.length }))}</span></div>`;
    if (open) {
      const list = document.createElement('div'); list.className = 'members-list';
      for (const m of f.members) {
        const out = outByName.get(m.name);
        const base = m.rel.split('/').pop();
        const label = baseCounts[base] > 1 ? m.rel : base;
        const active = f.id === S.current && (S.pv.member === m.rel || (!S.pv.member && S.pv.model === m.name));
        const skipped = f.status === 'done' && !out;
        const row = document.createElement('div');
        row.className = 'member' + (active ? ' active' : '') + (skipped ? ' skipped' : '');
        row.dataset.member = m.rel;
        row.title = out ? out.path : `${m.rel} · ${fmtSize(m.size)}`;
        row.innerHTML = (out ? '<span class="m-dot"></span>' : '') +
          `<span class="m-name">${esc(label)}</span>` +
          `<span class="m-meta">${skipped ? esc(t('memberSkipped')) : fmtSize(m.size)}</span>`;
        list.append(row);
      }
      wrap.append(list);
    }
    li.append(wrap);
  }
  if (extraOuts.length) {
    const d = document.createElement('div'); d.className = 'outs';
    d.innerHTML = t('outputs') + '：' + extraOuts.map((o) => {
      const k = f.outputs.indexOf(o);
      const active = f.id === S.current && (o.url ? o.url === modelUrl : S.pv.model === modelOf(o.name));
      return `<a data-out="${k}" class="${active ? 'active' : ''}" title="${esc(o.path)}">${esc(o.name)}</a>`;
    }).join('');
    li.append(d);
  }
  if (f.need_password && f.status !== 'running' && f.status !== 'done') {
    const row = document.createElement('div'); row.className = 'pw-row';
    row.innerHTML = `<span class="err">${esc(t(f.need_password === 'wrong' ? 'pwWrong' : 'pwNeed'))}</span>` +
      `<button class="btn small" data-act="unlock">${esc(t('pwEnterBtn'))}</button>`;
    li.append(row);
  } else if (f.error) { const d = document.createElement('div'); d.className = 'err'; d.textContent = pick(f.error, f.error_en); li.append(d); }
  if (f.status === 'skipped') { const d = document.createElement('div'); d.className = 'note'; d.textContent = t('skippedNote'); li.append(d); }
  li.addEventListener('click', (e) => {
    const actEl = e.target.closest('[data-act]');
    const act = actEl ? actEl.dataset.act : undefined;
    const memEl = e.target.closest('[data-member]');
    const outEl = e.target.closest('[data-out]');
    if (act === 'toggle-members') {
      const cur = f.id in S.expanded ? S.expanded[f.id] : (f.members.length <= 6);
      S.expanded[f.id] = !cur; renderFile(f.id);
    } else if (act === 'unlock') {
      openPwModal(f.id, f.status === 'error' ? 'convert' : 'preview', f.need_password === 'wrong');
    } else if (act === 'remove') api('/api/remove', { ids: [f.id] });
    else if (act === 'reveal') {
      const activeOut = f.id === S.current && S.pv.model && f.outputs.find((o) => modelOf(o.name) === S.pv.model);
      const p = activeOut ? activeOut.path : (f.outputs.length ? f.outputs[f.outputs.length - 1].path : f.path);
      api('/api/open', { path: p });
    } else if (memEl) {
      previewFile(f.id, { member: memEl.dataset.member });
    } else if (outEl) {
      const k = +outEl.dataset.out, o = f.outputs[k];
      if (o.previewable || o.url) previewFile(f.id, { output: k });
      else api('/api/open', { path: o.path });
    } else previewFile(f.id);
  });
  return li;
}

export function renderFile(fid) {
  const ul = $('fileList');
  const f = S.files.find((x) => x.id === fid);
  const oldLi = rowById.get(fid);
  if (!f) {
    if (oldLi) { oldLi.remove(); rowById.delete(fid); }
    syncStartButton();
    return;
  }
  const li = buildFileRow(f);
  if (oldLi && oldLi.parentNode === ul) {
    oldLi.replaceWith(li);
  } else {
    ul.append(li);
  }
  rowById.set(fid, li);
  syncStartButton();
}

export function renderFiles() {
  const ul = $('fileList');
  rowById.clear();
  const frag = document.createDocumentFragment();
  for (const f of S.files) {
    const li = buildFileRow(f);
    rowById.set(f.id, li);
    frag.append(li);
  }
  ul.replaceChildren(frag);
  syncStartButton();
}

// In the pywebview window files come with their paths: the native dialog (/api/pick) and the backend's own drop
// handler (ui/app.py). A plain browser never shows the page a path, so there the files are uploaded to the local
// program instead (into a temp folder, folders keep their structure so a PMX still finds its textures) and added
// from there (/api/upload, /api/upload/done).
const pickFiles = () => (S.native ? api('/api/pick', { folder: false }) : $('upFiles').click());
$('addFiles').onclick = pickFiles;
$('drop').onclick = pickFiles;
$('addFolder').onclick = () => (S.native ? api('/api/pick', { folder: true }) : $('upFolder').click());
$('clearFiles').onclick = () => api('/api/clear', {});

// a group = what ends up in one upload folder: one dropped / picked folder, or all loose files of one drop / pick
// (together, so a PMX dropped with its textures finds them). key: same content → same folder on every upload.
async function groupKey(files) {
  const s = files.map((x) => `${x.rel}|${x.file.size}|${x.file.lastModified}`).sort().join('\n');
  const h = await crypto.subtle.digest('SHA-1', new TextEncoder().encode(s));
  return [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

async function upload(groups) {
  groups = groups.filter((g) => g.files.length);
  const total = groups.reduce((n, g) => n + g.files.length, 0);
  if (!total) return;
  let done = 0, failed = 0;
  const items = [];
  for (const g of groups) {
    const key = await groupKey(g.files);
    for (const x of g.files) {
      toast(t('uploading', { i: ++done, n: total, name: x.file.name }));
      try {
        const r = await (await fetch(`/api/upload?key=${encodeURIComponent(key)}&path=${encodeURIComponent(x.rel)}`,
          { method: 'POST', body: x.file })).json();
        if (r.error) failed++;
      } catch (e) { failed++; }
    }
    items.push({ key, roots: g.roots });
  }
  const r = await api('/api/upload/done', { items });
  toast(failed ? t('uploadFailed', { n: failed }) : t('uploaded', { n: (r.added || []).length }));
}

// files from <input type=file>: loose files are one group; with webkitdirectory each file carries its folder path
function fromInput(list) {
  const loose = { roots: [], files: [] }, dirs = {};
  for (const file of list) {
    const rel = file.webkitRelativePath || file.name, top = rel.split('/')[0];
    if (rel === file.name) { loose.files.push({ file, rel }); loose.roots.push(file.name); continue; }
    (dirs[top] ||= { roots: [top], files: [] }).files.push({ file, rel });
  }
  return [loose, ...Object.values(dirs)];
}
for (const id of ['upFiles', 'upFolder']) {
  $(id).addEventListener('change', (e) => { const g = fromInput(e.target.files); e.target.value = ''; upload(g); });
}

// dropped items: folders are walked with the entries API (readEntries returns at most 100 at a time)
const entryFile = (en) => new Promise((res, rej) => en.file(res, rej));
async function walk(entry, prefix, out) {
  if (entry.isFile) { out.push({ file: await entryFile(entry), rel: prefix + entry.name }); return; }
  const reader = entry.createReader();
  for (;;) {
    const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
    if (!batch.length) break;
    for (const en of batch) await walk(en, prefix + entry.name + '/', out);
  }
}
async function fromDrop(dt) {
  // entries have to be taken while the drop event is running; reading them can wait
  const got = [...(dt.items || [])].filter((it) => it.kind === 'file')
    .map((it) => ({ entry: it.webkitGetAsEntry ? it.webkitGetAsEntry() : null, file: it.getAsFile() }));
  const loose = { roots: [], files: [] }, groups = [loose];
  for (const { entry, file } of got) {
    if (entry && entry.isDirectory) {
      const g = { roots: [entry.name], files: [] };
      await walk(entry, '', g.files);
      groups.push(g);
    } else if (file) { loose.files.push({ file, rel: file.name }); loose.roots.push(file.name); }
  }
  return groups;
}

let dragDepth = 0;
window.addEventListener('dragenter', (e) => { e.preventDefault(); dragDepth++; document.body.classList.add('dragging'); });
window.addEventListener('dragleave', () => { if (--dragDepth <= 0) { dragDepth = 0; document.body.classList.remove('dragging'); } });
window.addEventListener('dragover', (e) => e.preventDefault());
window.addEventListener('drop', (e) => {
  e.preventDefault(); dragDepth = 0; document.body.classList.remove('dragging');
  if (!S.native && e.dataTransfer) fromDrop(e.dataTransfer).then(upload);
});
