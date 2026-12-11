// Automatic VRM thumbnails: when a file finishes converting, each of its VRMs gets a face-framed thumbnail
// written via /api/tune/thumb (option vrm.auto_thumb; manual thumbnails are never overwritten).
// Priority rule: always yield to foreground preview loading, and reuse the main viewer's already-loaded WebGL
// context when the target model is on screen (zero duplicate fetch, parse, texture decode, or shader compile).
import { Viewer } from '/viewer/viewer-core.js';
import { api } from './core.js';
import { getOpt } from './options.js';
import { currentPreviewInfo, viewer, waitPreviewIdle } from './preview.js';
import { reportClientLog } from './run.js';
import { modelOf } from './tune.js';

const IDLE_MS = 5000;
const THUMB_SIZE = 512;
let tv = null, tvBox = null, idleTimer = 0, running = false;
const queue = [];
export let onThumb = null;                      // (file id, model, thumbnailUrl) → called after a thumbnail was written
export function setOnThumb(fn) { onThumb = fn; }

function disposeThumbViewer() {
  if (idleTimer) { clearTimeout(idleTimer); idleTimer = 0; }
  if (tv) { tv.dispose(); tv = null; }
  if (tvBox) { tvBox.remove(); tvBox = null; }
}

function thumbViewer() {
  if (idleTimer) { clearTimeout(idleTimer); idleTimer = 0; }
  if (!tv) {
    const box = document.createElement('div');
    box.style.cssText = `position:fixed;left:-20000px;top:0;width:${THUMB_SIZE}px;height:${THUMB_SIZE}px;pointer-events:none`;
    box.setAttribute('aria-hidden', 'true');
    document.body.append(box);
    tvBox = box;
    tv = new Viewer(box, { loop: false, pixelRatio: 1, shadows: false });
  }
  return tv;
}

// a file entry that just went from running to done: one thumbnail for each of its VRMs (an archive can hold several)
export function queueThumb(entry) {
  if (!getOpt('vrm.auto_thumb')) return;
  for (const o of (entry.outputs || []).filter((x) => x.url)) {
    const model = modelOf(o.name);
    if (!queue.some((q) => q.id === entry.id && q.model === model)) queue.push({ id: entry.id, url: o.url, name: o.name, model });
  }
  if (queue.length && !running) run();
}

async function run() {
  running = true;
  try {
    // Let handleEvent's synchronous previewFile() claim the foreground load gate first
    await new Promise((r) => setTimeout(r, 0));
    while (queue.length) {
      await waitPreviewIdle();
      const job = queue.shift();
      try {
        let data = null;
        const cur = currentPreviewInfo();
        if (viewer.loaded && cur.fid === job.id && cur.url === job.url
            && viewer.motion === 'idle' && !viewer.hasActiveExpressions()) {
          data = viewer.capturePreset('face', THUMB_SIZE);
        }
        if (!data) {
          const v = thumbViewer();
          v.setBackground(viewer.scene.background);
          v.setLight({ ...viewer.light, shadow: false });
          await v.loadUrl(job.url, job.name);
          if (v.vrm) v.vrm.update(0);
          v.frame('face');
          data = v.snapshotSquare(THUMB_SIZE);
          v.clear();
        }
        const r = await api('/api/tune/thumb', { id: job.id, data, auto: true, model: job.model });
        if (r.ok && !r.skipped && onThumb) onThumb(job.id, job.model, r.thumbnail || null);
      } catch (e) {
        console.warn('auto thumbnail failed', job.name, e);
        reportClientLog('logThumbFail', { name: job.name, err: e && e.message ? e.message : String(e) }, 'warn', job.id);
      }
    }
  } finally {
    running = false;
    if (tv && !queue.length) {
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => { if (!running && !queue.length) disposeThumbViewer(); }, IDLE_MS);
    }
  }
}
