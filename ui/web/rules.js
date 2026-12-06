// Hidden-by-default conversion rules manager modal (zero UI footprint for ordinary users).
// Revealed automatically when <DATA_DIR>/rules/ contains .json files, or via Alt+Shift+R,
// --rules-ui launch flag, or clicking the topbar version 5 times.
import { $, S, api, esc, t, toast } from './core.js';
import { flushOpts } from './options.js';
import { previewFile, syncPreviewStale } from './preview.js';

let rulesData = null;

function applyRulesState(data) {
  if (!data) return;
  rulesData = data;
  S.rules = {
    show: !!data.show_entry,
    active: data.active || 0,
    sig: data.sig || '',
  };
  if (S.opts) {
    S.opts.rules = S.opts.rules || { disabled: [] };
    S.opts.rules.disabled = (data.files || []).filter((f) => !f.enabled).map((f) => f.file);
  }
  syncRulesBtn();
  syncPreviewStale();
}

export function syncRulesBtn() {
  const btn = $('rulesBtn');
  if (!btn) return;
  const r = S.rules || { show: false, active: 0 };
  btn.hidden = !r.show;
  const badge = $('rulesBadge');
  if (badge) {
    badge.hidden = !(r.active > 0);
    badge.textContent = r.active > 0 ? String(r.active) : '';
  }
}

function sectionTag(sec) {
  return t('ruleSec_' + sec);
}

export function renderRulesModal() {
  const modal = $('rulesModal');
  if (!modal || modal.hidden || !rulesData) return;
  const d = rulesData;
  $('rulesDir').textContent = d.dir || '';
  $('rulesDir').title = d.dir || '';

  const list = $('rulesList');
  const rows = [];
  // Pinned read-only built-in baseline
  rows.push(`
    <li class="rule-row builtin">
      <label class="rule-main">
        <input type="checkbox" checked disabled>
        <span class="rule-name">
          <b>${esc(d.builtin?.file || 'default.json')}</b>
          <span class="rule-sub">${esc(t('rulesBuiltinName'))}</span>
        </span>
      </label>
      <div class="rule-tags">
        <span class="chip rule-ok">${esc(t('rulesBuiltinTag'))}</span>
      </div>
    </li>
  `);

  for (const f of d.files || []) {
    const stem = f.file.replace(/\.json$/i, '');
    const sub = f.name && f.name !== stem ? f.name : '';
    const statusCls = !f.ok ? 'rule-err-chip' : (f.enabled ? 'rule-ok' : 'rule-off');
    const statusText = !f.ok ? t('rulesStatusErr') : (f.enabled ? t('rulesStatusOn') : t('rulesStatusOff'));
    const tags = (f.sections || []).map((s) => `<span class="chip">${esc(sectionTag(s))}</span>`);
    if (f.conditional) tags.push(`<span class="chip rule-cond">${esc(t('rulesConditional'))}</span>`);
    const errs = !f.ok && f.errors && f.errors.length
      ? `<div class="rule-err">${esc(f.errors.join('；'))}</div>` : '';
    const desc = f.ok && f.description ? `<div class="rule-desc">${esc(f.description)}</div>` : '';
    rows.push(`
      <li class="rule-row${f.enabled && f.ok ? '' : ' dim-row'}">
        <div class="rule-top">
          <label class="rule-main">
            <input type="checkbox" data-rule-file="${esc(f.file)}" ${f.enabled ? 'checked' : ''}>
            <span class="rule-name">
              <b title="${esc(f.file)}">${esc(f.file)}</b>
              ${sub ? `<span class="rule-sub">${esc(sub)}</span>` : ''}
            </span>
          </label>
          <div class="rule-tags">
            <span class="chip ${statusCls}">${esc(statusText)}</span>
            ${tags.join('')}
          </div>
        </div>
        ${desc}${errs}
      </li>
    `);
  }
  list.innerHTML = rows.join('');
  list.querySelectorAll('input[data-rule-file]').forEach((cb) => {
    cb.addEventListener('change', async () => {
      await flushOpts();
      const disabled = [];
      list.querySelectorAll('input[data-rule-file]').forEach((el) => {
        if (!el.checked) disabled.push(el.dataset.ruleFile);
      });
      const res = await api('/api/rules/select', { disabled });
      applyRulesState(res);
      renderRulesModal();
    });
  });

  $('rulesEmpty').hidden = (d.files || []).length > 0;
  $('rulesSummary').textContent = d.active > 0
    ? t('rulesActiveCount', { n: d.active }) : t('rulesDefaultOnly');
  $('rulesHideBtn').hidden = !(d.manual_ui && !d.has_custom && !d.cli_ui);

  const curFile = S.files.find((x) => x.id === S.current);
  const canRefresh = !!(curFile && curFile.kind !== 'vrm');
  $('rulesRefreshPv').hidden = !canRefresh;
}

export async function openRulesModal() {
  const res = await api('/api/rules');
  applyRulesState(res);
  $('rulesModal').hidden = false;
  renderRulesModal();
}

export function closeRulesModal() {
  const modal = $('rulesModal');
  if (modal) modal.hidden = true;
}

$('rulesBtn').onclick = () => openRulesModal();
$('rulesClose').onclick = closeRulesModal;
$('rulesCloseBtn').onclick = closeRulesModal;
$('rulesModal').addEventListener('click', (e) => { if (e.target === $('rulesModal')) closeRulesModal(); });

$('rulesOpenDir').onclick = async () => {
  const res = await api('/api/rules/open', {});
  applyRulesState(res);
  renderRulesModal();
  if (!res.opened) toast(t('rulesOpenFailed'));
};

$('rulesReload').onclick = async () => {
  const res = await api('/api/rules/reload', {});
  applyRulesState(res);
  renderRulesModal();
  toast(t('rulesReloaded'));
};

$('rulesRefreshPv').onclick = () => {
  if (!S.current) return;
  closeRulesModal();
  previewFile(S.current, { member: S.pv.member || S.pv.model || undefined, keepView: true, forceTemp: true });
};

$('rulesHideBtn').onclick = async () => {
  S.ui = { ...(S.ui || {}), rules_ui: false };
  await api('/api/options', { ui: { rules_ui: false } });
  const res = await api('/api/rules');
  applyRulesState(res);
  closeRulesModal();
  toast(t(res.show_entry ? 'rulesEntryStillShown' : 'rulesEntryHidden'));
};

// Power-user unlock: click topbar version 5 times within 2.5 s to toggle the Rules button
let verClicks = 0, verTimer = null;
$('ver').addEventListener('click', async () => {
  verClicks += 1;
  clearTimeout(verTimer);
  verTimer = setTimeout(() => { verClicks = 0; }, 2500);
  if (verClicks < 5) return;
  verClicks = 0;
  const next = !(S.ui && S.ui.rules_ui);
  S.ui = { ...(S.ui || {}), rules_ui: next };
  await api('/api/options', { ui: { rules_ui: next } });
  const res = await api('/api/rules');
  applyRulesState(res);
  if (next) {
    toast(t('rulesEntryShown'));
    openRulesModal();
  } else {
    closeRulesModal();
    toast(t(res.show_entry ? 'rulesEntryStillShown' : 'rulesEntryHidden'));
  }
});

// Power-user shortcut: Alt+Shift+R (conflict-free across Chrome / Edge / Firefox / Safari / WebView2)
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !$('rulesModal').hidden) {
    closeRulesModal();
    return;
  }
  if (e.altKey && e.shiftKey && !e.ctrlKey && !e.metaKey && (e.code === 'KeyR' || e.key === 'r' || e.key === 'R')) {
    e.preventDefault();
    if ($('rulesModal').hidden) openRulesModal();
    else closeRulesModal();
  }
});
