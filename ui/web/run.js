// Run bar (start / stop / progress) and the log.
import { $, S, api, pick, t, tBoth, toast } from './core.js';
import { syncStartButton } from './files.js';
import { flushOpts } from './options.js';
import { T, saveTune } from './tune.js';

$('start').onclick = async () => {
  await flushOpts();
  if (T.dirty && T.fid) await saveTune(T.edits);     // unsaved tune edits go into this conversion
  const r = await api('/api/convert', {});
  if (!r.started) { toast(t('nothing')); return; }
  S.result = null; S.logErrors = 0; S.logWarns = 0; renderBadge();
};
$('stop').onclick = () => api('/api/stop', {});
// after a run: show where the results went (the newest output, selected in the file manager)
const lastOutput = () => [...S.files].reverse().flatMap((f) => f.outputs.slice(-1))[0];
$('openOut').onclick = () => { const o = lastOutput(); if (o) api('/api/open', { path: o.path }); };

export function renderStatus() {
  $('start').hidden = S.busy; $('stop').hidden = !S.busy;
  let s = t('idle'), pct = 0;
  if (S.busy && S.progress) {
    s = t('converting', { i: S.progress.index + 1, n: S.progress.total, name: S.progress.name });
    pct = S.progress.index / S.progress.total * 100;
  } else if (S.result) { s = t(S.result.skipped ? 'finishedSkip' : 'finished', S.result); pct = 100; }
  $('status').textContent = s;
  $('openOut').hidden = S.busy || !lastOutput();
  $('progressFill').style.width = pct + '%';
  syncStartButton();
}

let lastFile = null;
let logQueue = [];
let logRaf = 0;
let issuesOnly = false;

function syncEmptyIssues() {
  const log = $('log');
  const open = $('logCard').classList.contains('open');
  const hasIssue = !!log.querySelector('.warn, .err') || logQueue.some((el) => el.classList.contains('warn') || el.classList.contains('err'));
  const empty = open && issuesOnly && !hasIssue;
  log.classList.toggle('no-issues', empty);
  $('logEmptyIssues').hidden = !empty;
}

function flushLog() {
  logRaf = 0;
  if (!logQueue.length) { syncEmptyIssues(); return; }
  const log = $('log');
  const frag = document.createDocumentFragment();
  for (let i = 0; i < logQueue.length; i++) frag.append(logQueue[i]);
  logQueue = [];
  log.append(frag);
  while (log.childElementCount > 3000) log.firstElementChild.remove();
  log.scrollTop = log.scrollHeight;
  syncEmptyIssues();
}

function formatLineText(zh, en, tag, ts) {
  const body = pick(zh, en);
  return tag === 'run' && ts ? `${ts} · ${body}` : body;
}

export function resetLogDom() {
  if (logRaf) { cancelAnimationFrame(logRaf); logRaf = 0; }
  logQueue = [];
  lastFile = null;
  $('log').innerHTML = '';
  S.logErrors = 0;
  S.logWarns = 0;
  renderBadge();
  syncEmptyIssues();
}

// fid: the file this line belongs to. When several files convert at once their lines interleave, so a short
// "· name" line marks each switch (a file's own first line "→ name" already says it)
// en: the English version of the line (null when there is none); both are kept so a language switch can redo the log
export function appendLog(msg, tag, fid, en, ts) {
  if (tag === 'run') lastFile = null;
  const f = fid ? S.files.find((x) => x.id === fid) : null;
  if (fid && fid !== lastFile && !msg.startsWith('→') && !msg.startsWith('[预览] →')) {
    if (f) { const h = document.createElement('div'); h.className = 'file-mark'; h.textContent = '· ' + f.name; logQueue.push(h); }
  }
  lastFile = fid || lastFile;
  const line = document.createElement('div');
  if (tag) line.className = tag;
  line.dataset.zh = msg;
  if (en) line.dataset.en = en;
  if (ts) { line.dataset.ts = ts; line.title = ts; }
  if ((tag === 'warn' || tag === 'err') && f && !msg.startsWith('[')) line.dataset.fname = f.name;
  line.textContent = formatLineText(msg, en, tag, ts);
  logQueue.push(line);
  if (tag === 'err') { S.logErrors++; renderBadge(); }
  else if (tag === 'warn') { S.logWarns++; renderBadge(); }
  if (!logRaf) logRaf = requestAnimationFrame(flushLog);
}

// report frontend-only failures (3D preview / WebGL / auto-thumbnail) to the backend so they persist in vrmify.log
export function reportClientLog(key, args, tag = 'warn', fid = null) {
  const { zh, en } = tBoth(key, args);
  api('/api/logs/client', { msg: zh, en, tag, file: fid }).catch(() => {
    const d = new Date();
    const ts = [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':');
    appendLog(zh, tag, fid, en, ts);
  });
}

// after a language switch
export function relocalizeLog() {
  const redo = (line) => {
    if (line.dataset.zh === undefined) return;
    const tag = line.classList.contains('run') ? 'run' : null;
    line.textContent = formatLineText(line.dataset.zh, line.dataset.en, tag, line.dataset.ts);
  };
  for (const line of $('log').children) redo(line);
  for (const line of logQueue) redo(line);
}

function renderBadge() {
  $('logBadge').hidden = !S.logErrors; $('logBadge').textContent = S.logErrors;
  $('logWarnBadge').hidden = !S.logWarns; $('logWarnBadge').textContent = S.logWarns;
}

$('logToggle').onclick = () => {
  const open = $('log').hidden;
  $('log').hidden = !open;
  $('logBar').hidden = !open;
  $('logCard').classList.toggle('open', open);
  $('logToggle').setAttribute('aria-expanded', open);
  if (open) flushLog();
  else $('logEmptyIssues').hidden = true;
};

$('logIssuesOnly').onclick = () => {
  issuesOnly = !issuesOnly;
  $('logIssuesOnly').classList.toggle('on', issuesOnly);
  $('logIssuesOnly').setAttribute('aria-pressed', issuesOnly);
  $('log').classList.toggle('only-issues', issuesOnly);
  syncEmptyIssues();
};

$('logCopy').onclick = async () => {
  flushLog();
  const rows = [];
  for (const line of $('log').children) {
    const text = line.textContent || '';
    if (!text) continue;
    const ts = line.dataset.ts;
    rows.push(ts && !line.classList.contains('run') ? `[${ts}] ${text}` : text);
  }
  if (!rows.length) { toast(t('logCopyEmpty')); return; }
  const head = `VRMify${S.version ? ' v' + S.version : ''} · ${new Date().toLocaleString()}`;
  const payload = head + '\n' + rows.join('\n');
  let ok = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(payload);
      ok = true;
    }
  } catch { /* fallback below */ }
  if (!ok) {
    try {
      const ta = document.createElement('textarea');
      ta.value = payload;
      ta.style.cssText = 'position:fixed;left:-9999px;top:0';
      document.body.append(ta);
      ta.select();
      ok = document.execCommand('copy');
      ta.remove();
    } catch { ok = false; }
  }
  toast(t(ok ? 'logCopied' : 'logCopyFailed'));
};

$('logOpenFile').onclick = async () => {
  try {
    const r = await api('/api/logs/open', {});
    if (!r.ok) toast(t('logOpenFailed'));
  } catch { toast(t('logOpenFailed')); }
};

$('clearLog').onclick = () => {
  resetLogDom();
  api('/api/logs/clear', {}).catch(() => {});
};
