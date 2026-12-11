// Conversion rules manager modal: accessible directly from the bottom of the Convert settings tab
// (and via Alt+Shift+R or the topbar badge when custom .json rules exist).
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
  const r = S.rules || { show: false, active: 0 };
  const btn = $('rulesBtn');
  if (btn) {
    btn.hidden = !r.show;
    const badge = $('rulesBadge');
    if (badge) {
      badge.hidden = !(r.active > 0);
      badge.textContent = r.active > 0 ? String(r.active) : '';
    }
  }
  const inline = $('rulesInlineState');
  if (inline) {
    inline.textContent = r.active > 0 ? t('rulesInlineActive', { n: r.active }) : t('rulesInlineDefault');
    inline.classList.toggle('active', r.active > 0);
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
$('rulesManageBtn').onclick = () => openRulesModal();
$('rulesClose').onclick = closeRulesModal;
$('rulesCloseBtn').onclick = closeRulesModal;
$('rulesModal').addEventListener('click', (e) => { if (e.target === $('rulesModal')) closeRulesModal(); });

$('rulesImportBtn').onclick = () => $('rulesImportFile').click();
$('rulesImportFile').addEventListener('change', async (e) => {
  const files = Array.from(e.target.files || []);
  e.target.value = '';
  if (!files.length) return;
  const items = [];
  for (const f of files) {
    try {
      items.push({ name: f.name, content: await f.text() });
    } catch (err) {
      toast(t('rulesImportFailed', { err: err.message || String(err) }));
      return;
    }
  }
  await flushOpts();
  const res = await api('/api/rules/import', { items });
  if (res.error) {
    toast(t('rulesImportFailed', { err: res.error }));
    return;
  }
  applyRulesState(res);
  renderRulesModal();
  const okN = (res.imported || []).length;
  const failed = res.failed || [];
  if (okN && !failed.length) {
    toast(t('rulesImported', { n: okN }));
  } else if (okN && failed.length) {
    const firstErr = `${failed[0].file}: ${(failed[0].errors || [])[0] || ''}`;
    toast(t('rulesImportPartial', { ok: okN, bad: failed.length, err: firstErr }));
  } else if (failed.length) {
    const firstErr = `${failed[0].file}: ${(failed[0].errors || [])[0] || ''}`;
    toast(t('rulesImportFailed', { err: firstErr }));
  }
});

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
