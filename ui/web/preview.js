// 3D preview (viewer-core.js), its toolbar and the side column (light / expressions / tune / info).
import { BONE_COLORS, Viewer } from '/viewer/viewer-core.js';
import { $, S, api, errText, esc, t, toast } from './core.js';
import { renderFile } from './files.js';
import { flushOpts, getOpt, previewOptsSig } from './options.js';
import { T, leaveTune, loadTune, modelOf, springParams } from './tune.js';
import { reportClientLog } from './run.js';

export const viewer = new Viewer($('pv'));
export let modelUrl = null;

// Foreground-first gate: background tasks (e.g. auto-thumbnails) wait until the main preview
// finishes loading and has painted its first frame, preventing dual WebGL / shader-compile contention.
let activeLoads = 0;
const idleWaiters = [];
function flushIdle() {
  if (activeLoads > 0 || !idleWaiters.length) return;
  requestAnimationFrame(() => {
    if (activeLoads > 0) return;
    while (idleWaiters.length) idleWaiters.shift()();
  });
}
export function waitPreviewIdle() {
  return activeLoads === 0 ? Promise.resolve() : new Promise((r) => idleWaiters.push(r));
}
export function currentPreviewInfo() {
  return { fid: S.current, url: modelUrl, model: S.pv.model, source: S.pv.source };
}

viewer.onLoad = (info) => {
  fillPreviewPanels(info);
  fillLegend();
  // reload after saving tune edits or refreshing preview keeps the camera normalized by model height
  if (S.keepView) {
    const h = viewer.height || 1;
    viewer.camera.position.copy(S.keepView.pos).multiplyScalar(h);
    viewer.controls.target.copy(S.keepView.tgt).multiplyScalar(h);
    viewer.controls.update();
    S.keepView = null;
  } else viewer.frame(document.querySelector('[data-frame].on').dataset.frame);
  if (T.fid === S.current && T.info && T.info.ready && T.dirty) viewer.setSpringParams(springParams());
};

export function showBusy(text) { $('pvBusy').hidden = !text; $('pvBusyText').textContent = text || ''; }

export function syncPreviewBar() {
  const pv = S.pv, active = !!pv.fid && pv.fid === S.current;
  const isPmx = active && pv.kind === 'pmx';
  const isTemp = active && pv.source === 'preview';
  const badge = $('pvBadge');
  if (isPmx) {
    badge.textContent = t(isTemp ? 'pvPmxTempBadge' : 'pvPmxBadge');
    badge.hidden = false;
  } else if (isTemp) {
    badge.textContent = t('pvTempBadge');
    badge.hidden = false;
  } else {
    badge.hidden = true;
  }
  const ref = $('pvRefresh');
  ref.hidden = !(active && pv.stale);
  ref.title = t('pvRefreshTip');
  const hideVrm = isPmx;
  $('motionSeg').hidden = hideVrm;
  $('pvSpring').closest('label').hidden = hideVrm;
  $('tuneBtn').hidden = hideVrm;
  if (hideVrm && openPanel() === 'tunePanel') showPanel(null);
}

export function syncPreviewStale() {
  if (S.pv.fid !== S.current || !S.pv.kind) return;
  const f = S.files.find((x) => x.id === S.current);
  if (!f || f.kind === 'vrm') return;
  const wantKind = getOpt('target') === 'pmx' ? 'pmx' : 'vrm';
  const kindMismatch = wantKind !== S.pv.kind;
  const optsMismatch = S.pv.source === 'preview' && !!S.pv.optsSig && S.pv.optsSig !== previewOptsSig();
  const stale = kindMismatch || optsMismatch;
  if (S.pv.stale !== stale) {
    S.pv.stale = stale;
    syncPreviewBar();
  }
}

function modelForRequest(id, o) {
  const f = S.files.find((x) => x.id === id);
  if (o.member && f && f.members) {
    const m = f.members.find((x) => x.rel === o.member || x.name === o.member);
    if (m) return m.name;
  }
  if (o.output !== undefined && f && f.outputs[o.output]) return modelOf(f.outputs[o.output].name);
  return id === S.current ? S.pv.model : null;
}

export async function previewFile(id, opts) {
  const o = typeof opts === 'number' ? { output: opts } : (opts || {});
  if (!leaveTune(id, modelForRequest(id, o))) return;
  const prev = S.current;
  const sameFile = (id === prev);
  S.current = id;
  if (!sameFile) {
    S.pv = { fid: id, member: o.member ?? null, source: null, kind: null, model: null, optsSig: null, stale: false };
    syncPreviewBar();
  } else if (o.member !== undefined) {
    S.pv.member = o.member;
  }
  if (!sameFile && prev) renderFile(prev);
  renderFile(id);
  // the tune panel opens with the preview once there is a VRM to tune, unless another panel is open
  if (!openPanel() && getOpt('target') !== 'pmx') S.autoTune = true;
  activeLoads++;
  try {
    await flushOpts();
    const reqSig = previewOptsSig();
    const body = { id };
    if (o.output !== undefined) body.output = o.output;
    if (o.member !== undefined && o.member !== null) body.member = o.member;
    if (o.forceTemp) body.force_temp = true;
    const r = await api('/api/preview', body);
    if (id !== S.current) return;
    if (r.url) {
      S.pendingKeepView = false;
      S.pendingOptsSig = null;
      await loadModel(r.url, r.name, !!o.keepView, { ...r, optsSig: reqSig });
    } else if (r.pending) {
      S.pendingKeepView = !!o.keepView;
      S.pendingOptsSig = reqSig;
      if (!sameFile) loadTune();
      const f = S.files.find((x) => x.id === id);
      showBusy(t(f && f.container && !f.members ? 'pvExtracting' : 'pvMaking'));
    } else if (r.error) {
      S.pendingKeepView = false;
      S.pendingOptsSig = null;
      if (!sameFile) loadTune();
      showBusy(null);
      toast(errText(r.error, r.error_en));
    }
  } finally {
    activeLoads--;
    flushIdle();
  }
}

let loadSeq = 0;
export async function loadModel(url, name, keepView, meta) {
  const seq = ++loadSeq;
  showBusy(t('pvLoading'));
  if (keepView && viewer.loaded) {
    const h = viewer.height || 1;
    S.keepView = { pos: viewer.camera.position.clone().divideScalar(h), tgt: viewer.controls.target.clone().divideScalar(h) };
  } else S.keepView = null;
  activeLoads++;
  try {
    const info = await viewer.loadUrl(url, name);
    if (!info || seq !== loadSeq) return;
    modelUrl = url;
    if (meta) {
      const source = meta.source || 'output';
      const kind = meta.kind || info.kind || 'vrm';
      const optsSig = meta.optsSig || previewOptsSig();
      const wantKind = getOpt('target') === 'pmx' ? 'pmx' : 'vrm';
      const f = S.files.find((x) => x.id === S.current);
      const canStale = !!(f && f.kind !== 'vrm');
      S.pv = {
        fid: S.current,
        member: 'member' in meta ? meta.member : null,
        source,
        kind,
        model: meta.model || modelOf(url) || modelOf(name),
        optsSig,
        stale: canStale && ((wantKind !== kind) || (source === 'preview' && !!optsSig && optsSig !== previewOptsSig())),
      };
      if (f && S.pv.member) f.active_member = S.pv.member;
    } else {
      syncPreviewStale();
    }
    $('pvEmpty').hidden = true;
    $('pvHint').hidden = false;
    $('pvTitle').textContent = name;
    $('pvTitle').title = name;
    syncPreviewBar();
    if (S.current) renderFile(S.current);
    if (!T.dirty && viewer.kind !== 'pmx') loadTune();         // the Tune panel shows VRM models only
  } catch (e) {
    if (seq !== loadSeq) return;
    const msg = e && e.message ? e.message : String(e);
    toast(t('pvFailed', { err: msg }));
    reportClientLog('logPreviewFail', { name: name || '', err: msg }, 'err', S.current);
  } finally {
    if (seq === loadSeq) showBusy(null);
    activeLoads--;
    flushIdle();
  }
}

// ---- side column: one panel at a time; the preview narrows instead of being covered
const PANELS = { lightPanel: 'lightBtn', exprPanel: 'exprBtn', tunePanel: 'tuneBtn', infoPanel: 'infoBtn' };
export const openPanel = () => Object.keys(PANELS).find((p) => !$(p).hidden) || null;
export function showPanel(id) {
  for (const [p, btn] of Object.entries(PANELS)) {
    $(p).hidden = p !== id;
    $(btn).classList.toggle('on', p === id);
    $(btn).setAttribute('aria-pressed', p === id);
  }
  $('side').hidden = !id;
  if (id !== 'tunePanel') viewer.highlightChain(null);
  $('splitSide').hidden = !id;
  $('side').classList.toggle('wide', id === 'tunePanel');
}
for (const [p, btn] of Object.entries(PANELS)) {
  $(btn).onclick = () => {
    S.autoTune = false;
    const open = $(p).hidden;
    showPanel(open ? p : null);
    if (open && p === 'tunePanel') loadTune();
  };
}

// ---- info + expression panels
export function fillPreviewPanels(info) {
  if (!info) return;
  let rows;
  if (info.kind === 'pmx') {
    const hText = info.heightUnits != null
      ? t('iHeightPmx', { u: info.heightUnits.toFixed(1), m: info.height.toFixed(2) })
      : info.height.toFixed(2) + ' m';
    rows = [[t('iFormat'), 'PMX'], [t('iHeight'), hText],
      [t('iTris'), info.triangles.toLocaleString()], [t('iMats'), info.materials], [t('iTex'), info.textures],
      [t('iExpr'), info.expressions.length]];
    if (info.bones) rows.splice(2, 0, [t('iBones'), t('iBonesPmx', { n: info.bones.total, ik: info.bones.ik || 0, u: info.bones.unused })]);
    if (info.rigidBodies || info.joints) rows.push([t('iPmxPhys'), t('iPmxPhysV', { rb: info.rigidBodies || 0, j: info.joints || 0 })]);
  } else {
    rows = [['VRM', info.spec], [t('iHeight'), info.height.toFixed(2) + ' m'], [t('iHumanoid'), info.humanBones],
      [t('iTris'), info.triangles.toLocaleString()], [t('iMats'), info.materials], [t('iTex'), info.textures],
      [t('iExpr'), info.expressions.length], ['SpringBone', info.springs ? t('iChains', { n: info.springs, j: info.joints }) : '—'],
      [t('iColliders'), info.colliders]];
    if (info.bones) rows.splice(2, 0, [t('iBones'), t('iBonesV', { n: info.bones.total, u: info.bones.unused })]);
  }
  $('infoList').innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  const box = $('exprList'); box.innerHTML = '';
  for (const e of info.expressions) {
    const row = document.createElement('div'); row.className = 'field'; row.dataset.name = e.name.toLowerCase();
    row.innerHTML = `<label title="${esc(e.name)}">${esc(e.name)}</label><input type="range" min="0" max="1" step="0.01" value="0" aria-label="${esc(e.name)}">`;
    row.querySelector('input').addEventListener('input', (ev) => viewer.setExpression(e.name, +ev.target.value));
    box.append(row);
  }
  filterExpr();
}
function filterExpr() {
  const q = $('exprFilter').value.trim().toLowerCase();
  for (const r of $('exprList').children) r.style.display = !q || r.dataset.name.includes(q) ? '' : 'none';
}
$('exprFilter').addEventListener('input', filterExpr);
$('exprReset').onclick = () => { viewer.resetExpressions(); $('exprList').querySelectorAll('input').forEach((i) => { i.value = 0; }); };

// ---- toolbar
const segClick = (id, attr, fn) => $(id).addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  $(id).querySelectorAll('button').forEach((x) => { x.classList.toggle('on', x === b); x.setAttribute('aria-pressed', x === b); });
  fn(b.getAttribute(attr));
});
segClick('frameSeg', 'data-frame', (k) => viewer.frame(k));
$('pvRefresh').onclick = () => {
  if (!S.current) return;
  const wantKind = getOpt('target') === 'pmx' ? 'pmx' : 'vrm';
  previewFile(S.current, { member: S.pv.member || S.pv.model || undefined, keepView: true, forceTemp: wantKind === S.pv.kind });
};
// R / Home: back to the selected framing (not while typing in a field)
document.addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest('input, textarea, select, [contenteditable]')) return;
  if (e.key === 'r' || e.key === 'R' || e.key === 'Home') { viewer.resetView(); e.preventDefault(); }
});
segClick('motionSeg', 'data-motion', (m) => viewer.setMotion(m));
segClick('bgSeg', 'data-bg', (c) => viewer.setBackground(c));
$('pvSpring').addEventListener('change', () => viewer.setSpring($('pvSpring').checked));

// ---- skeleton overlay: bones coloured by role, legend with counts, name + parent of the bone under the pointer
const BONE_KINDS = ['humanoid', 'ik', 'weighted', 'spring', 'control', 'unused'];
const kindLabel = (k) => t({ humanoid: 'bHumanoid', ik: 'bIk', weighted: 'bWeighted',
  spring: 'bSpring', control: 'bControl', unused: 'bUnused' }[k]);
function fillLegend() {
  const on = $('pvBones').checked && viewer.loaded;
  $('pvLegend').hidden = !on;
  $('pvTip').hidden = true;
  if (!on) return;
  const s = viewer.boneStats();
  $('pvLegend').innerHTML = BONE_KINDS.filter((k) => s[k]).map((k) =>
    `<div><i style="background:${BONE_COLORS[k]}"></i>${esc(kindLabel(k))}<b>${s[k]}</b></div>`).join('');
}
$('pvBones').addEventListener('change', () => { viewer.setBonesVisible($('pvBones').checked); fillLegend(); });
$('pv').addEventListener('pointermove', (e) => {
  if (!$('pvBones').checked || e.buttons) { $('pvTip').hidden = true; viewer.boneHover = -1; return; }
  const b = viewer.boneAt(e.clientX, e.clientY), tip = $('pvTip');
  tip.hidden = !b;
  if (!b) return;
  const r = $('pv').getBoundingClientRect();
  tip.innerHTML = `<div>${esc(b.name)}</div><div class="k">${esc(kindLabel(b.kind))} · ${esc(t('bParent', { p: b.parent || t('bRoot') }))}</div>`;
  tip.style.left = (e.clientX - r.left) + 'px'; tip.style.top = (e.clientY - r.top) + 'px';
});
$('pv').addEventListener('pointerleave', () => { $('pvTip').hidden = true; viewer.boneHover = -1; });

function updateLight() {
  viewer.setLight({ az: +$('lAz').value, el: +$('lEl').value, intensity: +$('lI').value, ambient: +$('lAmb').value, shadow: $('lShadow').checked });
  $('lAzV').textContent = $('lAz').value + '°'; $('lElV').textContent = $('lEl').value + '°';
  $('lIV').textContent = (+$('lI').value).toFixed(1); $('lAmbV').textContent = (+$('lAmb').value).toFixed(2);
}
['lAz', 'lEl', 'lI', 'lAmb', 'lShadow'].forEach((id) => $(id).addEventListener('input', updateLight));
updateLight();

$('shotBtn').onclick = async () => {
  if (!viewer.loaded) return;
  const r = await api('/api/snapshot', { name: (viewer.name || 'vrm').replace(/\.[^.]+$/, ''), data: viewer.snapshot(), model: modelUrl });
  if (r.path) toast(t('saved', { path: r.path }));
};
