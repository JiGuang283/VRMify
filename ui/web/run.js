// Run bar (start / stop / progress) and the log.
import { $, S, api, pick, t, toast } from './core.js';
import { syncStartButton } from './files.js';
import { flushOpts } from './options.js';
import { T, saveTune } from './tune.js';

$('start').onclick = async () => {
  await flushOpts();
  if (T.dirty && T.fid) await saveTune(T.edits);     // unsaved tune edits go into this conversion
  const r = await api('/api/convert', {});
  if (!r.started) toast(t('nothing'));
  S.result = null; S.logErrors = 0; renderBadge();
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

function flushLog() {
  logRaf = 0;
  if (!logQueue.length) return;
  const log = $('log');
  const frag = document.createDocumentFragment();
  for (let i = 0; i < logQueue.length; i++) frag.append(logQueue[i]);
  logQueue = [];
  log.append(frag);
  while (log.childElementCount > 3000) log.firstElementChild.remove();
  log.scrollTop = log.scrollHeight;
}

// fid: the file this line belongs to. When several files convert at once their lines interleave, so a short
// "· name" line marks each switch (a file's own first line "→ name" already says it)
// en: the English version of the line (null when there is none); both are kept so a language switch can redo the log
export function appendLog(msg, tag, fid, en) {
  if (fid && fid !== lastFile && !msg.startsWith('→')) {
    const f = S.files.find((x) => x.id === fid);
    if (f) { const h = document.createElement('div'); h.className = 'file-mark'; h.textContent = '· ' + f.name; logQueue.push(h); }
  }
  lastFile = fid || lastFile;
  const line = document.createElement('div');
  if (tag) line.className = tag;
  line.dataset.zh = msg;
  if (en) line.dataset.en = en;
  line.textContent = pick(msg, en);
  logQueue.push(line);
  if (tag === 'err') { S.logErrors++; renderBadge(); }
  if (!logRaf) logRaf = requestAnimationFrame(flushLog);
}
// after a language switch
export function relocalizeLog() {
  for (const line of $('log').children) if (line.dataset.zh !== undefined) line.textContent = pick(line.dataset.zh, line.dataset.en);
  for (const line of logQueue) if (line.dataset.zh !== undefined) line.textContent = pick(line.dataset.zh, line.dataset.en);
}
function renderBadge() { $('logBadge').hidden = !S.logErrors; $('logBadge').textContent = S.logErrors; }
$('logToggle').onclick = () => {
  const open = $('log').hidden;
  $('log').hidden = !open; $('logCard').classList.toggle('open', open);
  $('logToggle').setAttribute('aria-expanded', open);
  if (open) flushLog();
};
$('clearLog').onclick = () => {
  if (logRaf) { cancelAnimationFrame(logRaf); logRaf = 0; }
  logQueue = [];
  lastFile = null;
  $('log').innerHTML = ''; S.logErrors = 0; renderBadge();
};
