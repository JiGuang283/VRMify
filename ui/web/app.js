// VRMify UI entry. Talks to ui/server.py over HTTP (same API in the pywebview window and a browser).
//   core.js     shared state, i18n, api
//   files.js    file list          options.js  conversion settings
//   run.js      run bar + log      preview.js  3D preview, toolbar, side column
//   tune.js     tune panel (per-model adjustments written into the VRM)
//   layout.js   drag handles for the column widths
import { $, S, api, errText, esc, pick, t, toast } from './core.js';
import { consumePwRetry, openPwModal, renderFile, renderFiles } from './files.js';
import { applyOptsToForm, renderOutFolder, setOnOptsChange, syncDependents } from './options.js';
import { appendLog, relocalizeLog, renderStatus, resetLogDom } from './run.js';
import { applyLayout } from './layout.js';
import { fillPreviewPanels, loadModel, previewFile, showBusy, syncPreviewBar, syncPreviewStale, viewer } from './preview.js';
import { T, applyAutoThumb, loadTune, renderTune } from './tune.js';
import { queueThumb, setOnThumb } from './thumbs.js';
import { renderRulesModal, syncRulesBtn } from './rules.js';

function applyLang() {
  document.documentElement.lang = S.lang === 'en' ? 'en' : 'zh-CN';
  document.querySelectorAll('[data-i18n]').forEach((e) => { e.textContent = t(e.dataset.i18n); });
  document.querySelectorAll('[data-i18n-ph]').forEach((e) => { e.placeholder = t(e.dataset.i18nPh); });
  document.querySelectorAll('[data-i18n-title]').forEach((e) => { e.title = t(e.dataset.i18nTitle); });
  document.querySelectorAll('[data-lang]').forEach((b) => b.classList.toggle('on', b.dataset.lang === S.lang));
  $('fileList').dataset.empty = t('empty');
  if ($('pwToggle')) $('pwToggle').textContent = t($('pwInput').type === 'password' ? 'pwShow' : 'pwHide');
  renderModeNote();
  renderFiles(); renderStatus(); renderOutFolder(); syncDependents(); relocalizeLog();
  syncPreviewBar();
  fillPreviewPanels(viewer.info);
  if (!$('tunePanel').hidden) renderTune();
  syncRulesBtn();
  renderRulesModal();
}
setOnOptsChange(syncPreviewStale);
// why the app runs in the browser instead of its own window (ui/app.py), with what still works there
function renderModeNote() {
  const n = S.modeNote, box = $('modeNote');
  box.hidden = S.native || !n;
  if (box.hidden) return;
  const link = n.kind === 'no_webview2'
    ? ` <a href="https://developer.microsoft.com/microsoft-edge/webview2/" target="_blank" rel="noopener">${esc(t('getWebView2'))}</a>` : '';
  box.innerHTML = `<b>${esc(t('browserMode'))}</b> ${esc(pick(n.zh, n.en))}${link} ${esc(t('browserModeHint', { log: n.log }))}`;
}

document.querySelectorAll('[data-lang]').forEach((b) => b.addEventListener('click', () => {
  S.lang = b.dataset.lang; applyLang(); api('/api/options', { lang: S.lang });
}));

async function loadState() {
  const st = await api('/api/state');
  Object.assign(S, { files: st.files, opts: st.opts, lang: st.lang, busy: st.busy, seq: st.seq, native: st.native,
    version: st.version || '', features: st.features || {}, appOut: st.app_out || '', ui: st.ui || {},
    modeNote: st.mode_note || null, rules: st.rules || { show: false, active: 0, sig: '' } });
  if (S.current && !S.files.some((f) => f.id === S.current)) {
    S.current = null;
    S.pv = { fid: null, member: null, source: null, kind: null, model: null, optsSig: null, stale: false };
  }
  applyLayout();
  $('ver').textContent = st.version ? 'v' + st.version : '';
  applyOptsToForm();
  resetLogDom();
  for (const lg of st.logs || []) appendLog(lg.msg, lg.tag, lg.file, lg.en, lg.ts);
  applyLang();
}

// refresh only the file list on remove/clear without overwriting S.seq or replaying logs
async function refreshFiles() {
  const st = await api('/api/state');
  S.files = st.files;
  if (S.current && !S.files.some((f) => f.id === S.current)) {
    S.current = null;
    S.pv = { fid: null, member: null, source: null, kind: null, model: null, optsSig: null, stale: false };
  }
  renderFiles();
  renderStatus();
}

function handleEvent(ev) {
  if (ev.type === 'log') appendLog(ev.msg, ev.tag, ev.file, ev.en, ev.ts);
  else if (ev.type === 'file') {
    const i = S.files.findIndex((f) => f.id === ev.file.id);
    const was = i >= 0 ? S.files[i].status : null;
    if (i >= 0) S.files[i] = ev.file; else S.files.push(ev.file);
    renderFile(ev.file.id);
    // a file just finished converting → open it in the preview: the first one of each run (unless the Tune
    // panel has unsaved changes for the model on screen), and the one already on screen (show the real output)
    if (ev.file.status === 'done' && was === 'running') { consumePwRetry(ev.file.id); queueThumb(ev.file); }
    if (ev.file.status === 'error' && was === 'running' && ev.file.need_password === 'wrong') {
      const retry = consumePwRetry(ev.file.id);
      if (retry) openPwModal(ev.file.id, retry, true);
    }
    if (ev.file.status === 'done' && was !== 'done' && ev.file.outputs.some((o) => o.url || o.previewable)) {
      const first = !S.autoOpened && !(T.dirty && T.fid === S.current && ev.file.id !== S.current);
      if (first) S.autoOpened = true;
      if (first || ev.file.id === S.current) {
        const same = ev.file.id === S.current;
        previewFile(ev.file.id, same ? { member: S.pv.member ?? undefined, keepView: true } : undefined);
      }
    }
  } else if (ev.type === 'files') refreshFiles();
  else if (ev.type === 'members') {
    const f = S.files.find((x) => x.id === ev.file);
    if (f && ev.members) { consumePwRetry(ev.file); f.members = ev.members; renderFile(ev.file); }
    else if (ev.need_password && ev.file === S.current) { showBusy(null); openPwModal(ev.file, 'preview', ev.need_password === 'wrong'); }
    else if (ev.error && ev.file === S.current) { showBusy(null); toast(t('pvFailed', { err: errText(ev.error, ev.error_en) })); }
  } else if (ev.type === 'busy') {
    S.busy = ev.busy;
    if (ev.busy) S.autoOpened = false;
    else {
      S.progress = null; S.result = { done: ev.done, failed: ev.failed, skipped: ev.skipped || 0 };
      if (!ev.done && ev.failed === 1 && $('pwModal').hidden) {
        const locked = S.files.filter((x) => x.status === 'error' && x.need_password === 'need');
        if (locked.length === 1) openPwModal(locked[0].id, 'convert', false);
      }
    }
    renderStatus();
  } else if (ev.type === 'progress') { S.progress = ev; renderStatus(); }
  else if (ev.type === 'preview_busy') {
    if (ev.file === S.current) showBusy(t(ev.stage === 'extract' ? 'pvExtracting' : 'pvMaking'));
  } else if (ev.type === 'preview') {
    if (ev.file !== S.current) return;
    const keep = S.pendingKeepView, optsSig = S.pendingOptsSig;
    S.pendingKeepView = false; S.pendingOptsSig = null;
    if (ev.need_password) {
      consumePwRetry(ev.file);
      showBusy(null);
      openPwModal(ev.file, 'preview', ev.need_password === 'wrong');
    } else if (ev.error) { showBusy(null); toast(t('pvFailed', { err: errText(ev.error, ev.error_en) })); }
    else { consumePwRetry(ev.file); loadModel(ev.url, ev.name, keep, { ...ev, optsSig }); }
  }
}

// an automatic thumbnail was written: update Tune panel thumbnail in-place without re-fetching /api/tune
setOnThumb((id, model, url) => applyAutoThumb(id, model, url));

async function pollEvents() {
  for (;;) {
    try {
      const r = await api('/api/events?after=' + S.seq);
      for (const ev of r.events) { S.seq = Math.max(S.seq, ev.seq); handleEvent(ev); }
    } catch (e) { await new Promise((res) => setTimeout(res, 1500)); }
  }
}

await loadState();
pollEvents();
window.__app = { S, T, viewer, previewFile };
