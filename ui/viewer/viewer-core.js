// Reusable VRM viewer: three.js + three-vrm (the same SpringBone / MToon implementation as UniVRM
// and the QA harness). No UI of its own — pages wire their controls to the Viewer API.
//
//   const v = new Viewer(containerElement);
//   await v.loadUrl(url, name)  |  await v.loadBuffer(arrayBuffer, name)
//   v.setMotion('walk'); v.setLight({ az: 35, el: 40, intensity: 1.4, ambient: 0.6, shadow: true });
//   v.frame('face'); v.setExpression('happy', 1); v.snapshot() → PNG data URL
//   v.setSpringParams([{ node, stiffness, gravityPower, dragForce, enabled }])  live SpringBone tuning
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { VRMLoaderPlugin, VRMUtils } from '@pixiv/three-vrm';

// skeleton overlay colours by bone role (see Viewer.bones)
export const BONE_COLORS = { humanoid: '#ffb020', ik: '#ffb020', weighted: '#4fc3f7', spring: '#ff6fb5', control: '#b0b8c4', unused: '#ff4040' };

// Same pose model as tools/qa/harness/motions.mjs (normalized humanoid bones, radians, 60 fps).
const smooth = (x) => x * x * (3 - 2 * x);
function gait(f, freq, thigh, knee, bob, armSwing) {
  const ph = f / 60 * Math.PI * 2 * freq, s = Math.sin(ph);
  return { bob: -bob * Math.cos(2 * ph), yaw: 0.08 * s, roll: 0.04 * Math.sin(2 * ph), spineYaw: -0.1 * s,
    lLeg: -thigh * s, rLeg: thigh * s,
    lKnee: 0.1 + knee * Math.max(0, Math.sin(ph + 0.9)), rKnee: 0.1 + knee * Math.max(0, Math.sin(ph + 0.9 + Math.PI)),
    armDown: 0.7, armSwingL: armSwing * s, armSwingR: -armSwing * s };
}
// relaxed hand for the preview (degrees per segment, proximal → distal; thumb: metacarpal → distal)
const RELAX = { Thumb: [12, 10, 8], Index: [10, 15, 10], Middle: [12, 18, 12], Ring: [15, 20, 13], Little: [18, 22, 15] };
const THUMB_IN = 25;               // the thumb's first segment also turns in toward the index finger (rest: 45° out)
const RELAX_ENTRIES = Object.entries(RELAX);
const RELAX_SIDES = [['left', 1], ['right', -1]];
const SEGS_THUMB = ['Metacarpal', 'Proximal', 'Distal'];
const SEGS_OTHER = ['Proximal', 'Intermediate', 'Distal'];

// Preallocated scratch math objects to avoid per-frame GC churn in hot 60fps loops
const _V_DOWN = new THREE.Vector3(0, -1, 0);
const _V_YAXIS = new THREE.Vector3();
const _V_DIR = new THREE.Vector3();
const _V_AX = new THREE.Vector3();
const _V_TMP1 = new THREE.Vector3();
const _V_TMP2 = new THREE.Vector3();
const _V_D = new THREE.Vector3();
const _V_U = new THREE.Vector3();
const _V_V = new THREE.Vector3();
const _Q_1 = new THREE.Quaternion();
const _Q_2 = new THREE.Quaternion();
const _Q_3 = new THREE.Quaternion();

export const MOTIONS = {
  tpose: () => ({}),
  idle: (f) => ({ armDown: 0.7, yaw: Math.sin(f / 60 * Math.PI * 2 * 0.25) * 0.05, bob: Math.sin(f / 60 * Math.PI * 2 * 0.3) * 0.004 }),
  walk: (f) => gait(f, 0.9, 0.45, 0.9, 0.025, 0.35),
  run: (f) => gait(f, 1.4, 0.8, 1.6, 0.05, 0.7),
  legRaise: (f) => { const c = f % 240, k = c < 40 ? smooth(c / 40) : c < 100 ? 1 : c < 140 ? smooth(1 - (c - 100) / 40) : 0;
    return { armDown: 0.7, lLeg: -1.2 * k, lKnee: 1.0 * k }; },
  turn: (f) => ({ armDown: 0.7, yaw: Math.sin(f / 60 * Math.PI * 2 * 0.6) * 0.8 }),
};

export class Viewer {
  // loop: false → no render loop of its own (offscreen use: load, frame, snapshot); pixelRatio overrides the screen's;
  // shadows: false skips the 2048px shadow map & floor mesh (used by background thumbnail viewer)
  constructor(container, { background = '#8a8f98', loop = true, pixelRatio = null, shadows = true } = {}) {
    this.container = container;
    this.vrm = null;
    this.root = null;
    this._kind = null;
    this._morphMeshes = [];
    this.name = '';
    this.info = null;
    this.height = 1.6; this.headY = 1.45; this.chestY = 1.2;
    this.motion = 'idle'; this.t = 0; this.acc = 0; this.speed = 1; this.paused = false;
    this.springOn = true; this.springManager = null;
    this._shadows = !!shadows;
    this.light = { az: 35, el: 40, intensity: 1.4, ambient: 0.6, shadow: this._shadows };
    this.onLoad = null;
    this._loadGen = 0;
    this._dirty = true;
    this._boneHover = -1;
    this._rafId = 0;
    this._compiling = false;
    this._disposed = false;

    const r = this.renderer = new THREE.WebGLRenderer({ antialias: true });
    r.setPixelRatio(pixelRatio || Math.min(2, window.devicePixelRatio || 1));
    r.shadowMap.enabled = this._shadows;
    if (this._shadows) r.shadowMap.type = THREE.PCFSoftShadowMap;
    r.domElement.style.display = 'block';
    r.domElement.style.width = '100%';
    r.domElement.style.height = '100%';
    container.prepend(r.domElement);

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(background);
    this.camera = new THREE.PerspectiveCamera(30, 1, 0.02, 100);
    this.camera.position.set(0, 1.2, 4);
    this.controls = new OrbitControls(this.camera, r.domElement);
    this.controls.target.set(0, 0.9, 0);
    this.controls.enableDamping = true;
    this.controls.zoomToCursor = true;            // the wheel zooms toward the point under the pointer
    this.controls.minDistance = 0.03;
    this.controls.addEventListener('change', () => this.markDirty());
    // double-click: that point of the model (or the bone under the pointer) becomes the orbit centre;
    // on the empty background it goes back to the last framing (resetView)
    r.domElement.addEventListener('dblclick', (e) => {
      const p = this.pointAt(e.clientX, e.clientY);
      if (p) this.focusOn(p);
      else this.resetView();
    });

    this.ambient = new THREE.AmbientLight(0xffffff, 0.6);
    this.sun = new THREE.DirectionalLight(0xffffff, 1.4);
    this.sun.castShadow = this._shadows;
    if (this._shadows) {
      this.sun.shadow.mapSize.set(2048, 2048);
      this.sun.shadow.bias = -0.0003;
      this.sun.shadow.normalBias = 0.003;
    }
    this.scene.add(this.ambient, this.sun, this.sun.target);
    if (this._shadows) {
      this.floor = new THREE.Mesh(new THREE.CircleGeometry(1.2, 48), new THREE.ShadowMaterial({ opacity: 0.25 }));
      this.floor.rotation.x = -Math.PI / 2;
      this.floor.receiveShadow = true;
      this.scene.add(this.floor);
    } else {
      this.floor = null;
    }

    this.loader = new GLTFLoader();
    this.loader.register((p) => new VRMLoaderPlugin(p));

    this._ro = new ResizeObserver(() => this.resize());
    this._ro.observe(container);
    this.resize();
    this._fitShadow();
    this.clock = new THREE.Clock();
    this._onVisibility = () => {
      if (!document.hidden) {
        this.clock.getDelta();
        this.markDirty();
      }
    };
    if (loop) {
      document.addEventListener('visibilitychange', this._onVisibility);
      const tick = () => {
        if (this._disposed) return;
        this._rafId = requestAnimationFrame(tick);
        this._tick();
      };
      this._rafId = requestAnimationFrame(tick);
    }
  }

  markDirty() { this._dirty = true; }

  get boneHover() { return this._boneHover; }
  set boneHover(v) {
    if (this._boneHover !== v) {
      this._boneHover = v;
      this.markDirty();
    }
  }

  dispose() {
    if (this._disposed) return;
    this._disposed = true;
    if (this._rafId) { cancelAnimationFrame(this._rafId); this._rafId = 0; }
    if (this._onVisibility) document.removeEventListener('visibilitychange', this._onVisibility);
    if (this._ro) { this._ro.disconnect(); this._ro = null; }
    this.clear();
    this.controls.dispose();
    if (this.floor) {
      this.floor.geometry.dispose();
      this.floor.material.dispose();
    }
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }

  resize() {
    const w = Math.max(1, this.container.clientWidth), h = Math.max(1, this.container.clientHeight);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.markDirty();
  }

  get loaded() { return !!this.root; }
  get kind() { return this._kind; }

  // ------------------------------------------------------------ loading --
  async loadUrl(url, name) {
    const gen = ++this._loadGen;
    const r = await fetch(url);
    if (gen !== this._loadGen) return null;
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const buf = await r.arrayBuffer();
    if (gen !== this._loadGen) return null;
    return this._loadBuffer(buf, name || url.split('/').pop(), gen);
  }

  async loadBuffer(buf, name) { return this._loadBuffer(buf, name, ++this._loadGen); }

  async _loadBuffer(buf, name, gen) {
    const gltf = await this.loader.parseAsync(buf, '');
    if (gen !== this._loadGen) {
      const scene = gltf.userData?.vrm ? gltf.userData.vrm.scene : gltf.scene;
      if (scene) VRMUtils.deepDispose(scene);
      return null;
    }
    const v = gltf.userData && gltf.userData.vrm;
    if (v) {
      this._setModel(gltf, v, name);
    } else if (gltf.scene) {
      this._setGlb(gltf, name);
    } else {
      throw new Error('not a valid 3D model');
    }
    // Use KHR_parallel_shader_compile (when supported) so MToon + shadow shaders compile off the
    // main thread in parallel before the first render tick, avoiding a multi-second synchronous stall.
    if (typeof this.renderer.compileAsync === 'function') {
      this._compiling = true;
      try {
        await this.renderer.compileAsync(this.scene, this.camera);
      } finally {
        this._compiling = false;
      }
      if (gen !== this._loadGen) return null;
      this.markDirty();
    }
    return this.info;
  }

  clear() {
    if (this.root) { this.scene.remove(this.root); VRMUtils.deepDispose(this.root); }
    this.vrm = null; this.root = null; this._kind = null; this._morphMeshes = [];
    this.info = null; this.springManager = null; this.name = ''; this.gltf = null;
    this._jointsByNode = null; this._removedJoints = new Set();
    if (this._boneGfx) this.setBonesVisible(false, true);
    this.highlightChain(null);
    this._byNode = null;
    this._boneList = null; this._bonePos = null; this._boneHover = -1;
    this.markDirty();
  }

  _restBounds(root) {
    // Compute rest-pose bounds strictly from base POSITION attributes (never g.boundingBox, which
    // Three.js inflates with all morph target deltas such as wing-fold / hidden accessories).
    root.updateMatrixWorld(true);
    const box = new THREE.Box3(), tmp = new THREE.Box3();
    root.traverse((o) => {
      if (!o.isMesh || !o.geometry) return;
      const pos = o.geometry.attributes && o.geometry.attributes.position;
      if (pos && pos.count > 0) {
        tmp.setFromBufferAttribute(pos).applyMatrix4(o.matrixWorld);
        box.union(tmp);
      }
    });
    return box.isEmpty() ? new THREE.Box3().setFromObject(root) : box;
  }

  _setModel(gltf, v, name) {
    this.clear();
    const gen = gltf.parser?.json?.asset?.generator || '';
    if (!gen.startsWith('VRMify')) VRMUtils.removeUnnecessaryVertices(gltf.scene);
    VRMUtils.combineSkeletons(gltf.scene);
    if (v.meta && v.meta.metaVersion === '0') VRMUtils.rotateVRM0(v);
    v.scene.traverse((o) => {
      if (o.isMesh) { o.castShadow = this._shadows; o.receiveShadow = this._shadows; o.frustumCulled = false; }
    });
    this.scene.add(v.scene);
    this.vrm = v; this.root = v.scene; this._kind = 'vrm'; this.name = name; this.gltf = gltf;
    this.springManager = v.springBoneManager || null;
    if (!this.springOn) v.springBoneManager = undefined;
    v.humanoid.resetNormalizedPose();
    v.update(0);
    const box = this._restBounds(v.scene);
    this.height = Math.max(0.3, box.max.y - box.min.y);
    // 道具之类又宽又扁的模型：取景距离按最大边长算，不然镜头会怼到模型里
    const sz = box.getSize(new THREE.Vector3());
    this.extent = Math.max(this.height, sz.x, sz.z);
    this.centerY = (box.min.y + box.max.y) / 2;
    const head = v.humanoid.getNormalizedBoneNode('head');
    const chest = v.humanoid.getNormalizedBoneNode('chest') || v.humanoid.getNormalizedBoneNode('spine');
    const p = new THREE.Vector3();
    this.headY = head ? head.getWorldPosition(p).y + 0.06 * this.height / 1.6 : this.height * 0.9;
    this.chestY = chest ? chest.getWorldPosition(p).y : this.height * 0.7;
    this._fitShadow();
    this.t = 0;
    this._applyMotion(0);
    if (this.springManager) this.springManager.reset();
    this.info = this._info(gltf, v);
    if (this.showBones) this.setBonesVisible(true);
    this.markDirty();
    if (this.onLoad) this.onLoad(this.info);
  }

  _info(gltf, v) {
    const json = gltf.parser.json;
    let tris = 0;
    for (const m of json.meshes || []) for (const pr of m.primitives) {
      const a = json.accessors[pr.indices != null ? pr.indices : pr.attributes.POSITION];
      tris += a.count / 3;
    }
    const sb = json.extensions && json.extensions.VRMC_springBone;
    const sa = json.extensions && json.extensions.VRM && json.extensions.VRM.secondaryAnimation;
    const em = v.expressionManager;
    const presets = new Set(em ? Object.values(em.presetExpressionMap || {}).map((e) => e.expressionName) : []);
    return {
      kind: 'vrm',
      name: (v.meta && (v.meta.name || v.meta.title)) || this.name,
      spec: v.meta && v.meta.metaVersion === '0' ? '0.x' : '1.0',
      height: this.height,
      humanBones: Object.keys(v.humanoid.humanBones).length,
      triangles: Math.round(tris),
      materials: (json.materials || []).length,
      textures: (json.images || []).length,
      springs: sb ? sb.springs.length : (sa ? sa.boneGroups.length : 0),
      joints: sb ? sb.springs.reduce((a, s) => a + s.joints.length, 0) : (sa ? sa.boneGroups.reduce((a, g) => a + g.bones.length, 0) : 0),
      colliders: sb ? (sb.colliders || []).length : 0,
      expressions: em ? em.expressions.map((e) => ({ name: e.expressionName, preset: presets.has(e.expressionName) }))
        .sort((a, b) => (b.preset - a.preset)) : [],
      bones: this.boneStats(),
    };
  }

  _setGlb(gltf, name) {
    this.clear();
    const root = gltf.scene;
    const json = gltf.parser?.json || {};
    const pmx = json.asset?.extras?.pmx || null;
    const morphMeshes = [];
    root.traverse((o) => {
      if (o.isMesh) {
        o.castShadow = this._shadows;
        o.receiveShadow = this._shadows;
        o.frustumCulled = false;
        if (o.morphTargetDictionary && o.morphTargetInfluences) morphMeshes.push(o);
      }
    });
    this.scene.add(root);
    this.root = root;
    this._kind = pmx ? 'pmx' : 'glb';
    this.name = name;
    this.gltf = gltf;
    this._morphMeshes = morphMeshes;
    const box = this._restBounds(root);
    this.height = Math.max(0.3, box.max.y - box.min.y);
    const sz = box.getSize(new THREE.Vector3());
    this.extent = Math.max(this.height, sz.x, sz.z);
    this.centerY = (box.min.y + box.max.y) / 2;
    const byNode = this._nodes();
    const headObj = pmx && pmx.headNode != null ? byNode.get(pmx.headNode) : null;
    const p = new THREE.Vector3();
    this.headY = headObj ? headObj.getWorldPosition(p).y + 0.06 * this.height / 1.6 : box.min.y + this.height * 0.88;
    this.chestY = box.min.y + this.height * 0.68;
    this._fitShadow();
    this.t = 0;
    this.info = this._infoGlb(gltf, pmx);
    if (this.showBones) this.setBonesVisible(true);
    this.markDirty();
    if (this.onLoad) this.onLoad(this.info);
  }

  _infoGlb(gltf, pmx) {
    const json = gltf.parser.json;
    let tris = 0;
    for (const m of json.meshes || []) for (const pr of m.primitives) {
      const a = json.accessors[pr.indices != null ? pr.indices : pr.attributes.POSITION];
      tris += a.count / 3;
    }
    const exprSet = new Set();
    for (const m of this._morphMeshes) {
      for (const n of Object.keys(m.morphTargetDictionary || {})) exprSet.add(n);
    }
    return {
      kind: this._kind,
      name: (pmx && pmx.name) || this.name,
      spec: 'PMX',
      height: this.height,
      heightUnits: pmx && pmx.heightUnits != null ? pmx.heightUnits : null,
      humanBones: 0,
      triangles: Math.round(tris),
      materials: (json.materials || []).length,
      textures: (json.images || []).length,
      springs: 0,
      joints: pmx ? (pmx.joints || 0) : 0,
      rigidBodies: pmx ? (pmx.rigidBodies || 0) : 0,
      colliders: 0,
      expressions: [...exprSet].map((n) => ({ name: n, preset: false })),
      bones: this.boneStats(),
    };
  }

  // ------------------------------------------------------------- camera --
  _framePreset(kind) {
    const H = this.height, c = this.chestY, h = this.headY, E = this.extent || H, cy = this.centerY ?? H * 0.52;
    const presets = {
      body: [[0, cy + E * 0.03, E * 2.4], [0, cy, 0]],
      upper: [[0, c + 0.05, H * 1.1], [0, c + 0.03, 0]],
      face: [[0, h, H * 0.42], [0, h - 0.01, 0]],
      back: [[0, cy + E * 0.08, -E * 2.2], [0, cy + E * 0.03, 0]],
    };
    return presets[kind] || presets.body;
  }

  frame(kind) {
    this.frameKind = kind;
    const [pos, tgt] = this._framePreset(kind);
    this._focus = null;
    this.camera.position.set(...pos); this.controls.target.set(...tgt); this.controls.update();
    this.markDirty();
  }

  // the point of the model under the pointer (client coordinates): a bone of the skeleton overlay when one is
  // within a few pixels, else the first surface hit (skinned and morphed as shown). null when nothing is there
  pointAt(x, y) {
    if (!this.loaded) return null;
    const b = this._boneGfx ? this.boneAt(x, y, 8) : null;
    if (b) return this._bonePos[b.index].clone();
    const r = this.renderer.domElement.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2((x - r.left) / r.width * 2 - 1, -(y - r.top) / r.height * 2 + 1), this.camera);
    const hit = ray.intersectObject(this.root, true).find((h) => h.object.isMesh);
    return hit ? hit.point.clone() : null;
  }

  // back to the last framing preset (frame), undoing orbit / pan / zoom / double-click focus
  resetView() { if (this.loaded) this.frame(this.frameKind || 'body'); }

  // move the orbit centre to p (world), keeping the viewing direction and distance; eased over ~0.3 s
  focusOn(p) {
    this._focus = { from: this.controls.target.clone(), to: p.clone(), t: 0 };
    this.markDirty();
  }

  // the orbit centre onto a SpringBone chain (its joint nodes), a little closer when far away
  focusChain(nodes) {
    const byNode = this.vrm ? this._nodes() : null;
    if (!byNode || !nodes || !nodes.length) return;
    this.scene.updateMatrixWorld();
    const c = new THREE.Vector3(), p = new THREE.Vector3(), box = new THREE.Box3();
    let n = 0;
    for (const i of nodes) {
      const o = byNode.get(i);
      if (!o) continue;
      p.setFromMatrixPosition(o.matrixWorld); c.add(p); box.expandByPoint(p); n++;
    }
    if (!n) return;
    c.divideScalar(n);
    const size = Math.max(0.15, box.getSize(p).length());
    const off = this.camera.position.clone().sub(this.controls.target);
    if (off.length() > size * 3) this.camera.position.copy(this.controls.target).add(off.setLength(size * 3));
    this.focusOn(c);
  }

  _stepFocus(dt) {
    const f = this._focus;
    f.t = Math.min(1, f.t + dt / 0.3);
    const k = 1 - Math.pow(1 - f.t, 3);
    _V_TMP1.copy(f.from).lerp(f.to, k);
    _V_TMP2.copy(_V_TMP1).sub(this.controls.target);
    this.controls.target.add(_V_TMP2);
    this.camera.position.add(_V_TMP2);
    this.markDirty();
    if (f.t >= 1) this._focus = null;
  }

  // ------------------------------------------------------------- lights --
  setLight(opts) {
    Object.assign(this.light, opts);
    const L = this.light, H = this.height;
    const az = THREE.MathUtils.degToRad(L.az), el = THREE.MathUtils.degToRad(L.el);
    const d = H * 2.5, cy = H * 0.55;
    this.sun.position.set(Math.sin(az) * Math.cos(el) * d, cy + Math.sin(el) * d, Math.cos(az) * Math.cos(el) * d);
    this.sun.target.position.set(0, cy, 0);
    this.sun.intensity = L.intensity;
    this.ambient.intensity = L.ambient;
    this.sun.castShadow = this._shadows && !!L.shadow;
    this.markDirty();
  }

  _fitShadow() {
    if (this._shadows) {
      const c = this.sun.shadow.camera, r = this.height * 0.75;
      c.left = -r; c.right = r; c.top = r; c.bottom = -r; c.near = 0.1; c.far = this.height * 6;
      c.updateProjectionMatrix();
      if (this.floor) this.floor.scale.setScalar(this.height / 1.6);
      this.sun.shadow.bias = -0.0003;
      this.sun.shadow.normalBias = 0.003 * this.height / 1.6;
    }
    this.setLight({});
  }

  setBackground(color) { this.scene.background = new THREE.Color(color); this.markDirty(); }

  // ------------------------------------------------------------ motion --
  setMotion(m) {
    if (!Object.hasOwn(MOTIONS, m)) return;
    this.motion = m; this.t = 0;
    // A pose jump must not retain the previous motion's spring velocities.
    if (this.vrm) {
      this._applyMotion(0);
      this.resetPhysics();
    } else {
      this.markDirty();
    }
  }
  setSpeed(s) { this.speed = s; this.markDirty(); }
  setPaused(p) {
    this.paused = p;
    if (!p) this.clock.getDelta();
    this.markDirty();
  }
  setSpring(on) {
    this.springOn = on;
    if (!this.vrm) return;
    this.vrm.springBoneManager = on ? this.springManager : undefined;
    if (on) this.resetPhysics();
    else this.markDirty();
  }
  resetPhysics() {
    // Synchronize normalized animation bones before resetting world-space tails,
    // then rebuild cached world matrices (including non-spring intervening bones)
    // and reset once more to clear any stale or NaN tail states.
    if (this.vrm) this.vrm.humanoid.update();
    if (this.springManager) {
      this.springManager.reset();
      if (this.vrm) this.vrm.scene.updateMatrixWorld(true);
      this.springManager.reset();
    }
    this.markDirty();
  }

  // glTF node index → SpringBone joint (three-vrm keeps no spring/chain grouping, the file does)
  _joints() {
    if (this._jointsByNode || !this.springManager || !this.gltf) return this._jointsByNode || new Map();
    const m = new Map(), assoc = this.gltf.parser.associations;
    for (const j of this.springManager.joints) {
      const a = assoc.get(j.bone);
      if (a && a.nodes != null) m.set(a.nodes, j);
    }
    return (this._jointsByNode = m);
  }

  setSpringParams(list) {
    const m = this._joints(), mgr = this.springManager;
    if (!mgr) return;
    let changed = false;
    for (const p of list) {
      const j = m.get(p.node);
      if (!j) continue;
      if (j.settings.stiffness !== p.stiffness || j.settings.gravityPower !== p.gravityPower || j.settings.dragForce !== p.dragForce) {
        changed = true;
      }
      Object.assign(j.settings, { stiffness: p.stiffness, gravityPower: p.gravityPower, dragForce: p.dragForce });
      if (p.enabled === false && !this._removedJoints.has(j)) { mgr.deleteJoint(j); this._removedJoints.add(j); }
      else if (p.enabled !== false && this._removedJoints.has(j)) { mgr.addJoint(j); this._removedJoints.delete(j); changed = true; }
    }
    if (changed) this.resetPhysics();
    else this.markDirty();
  }

  _applyMotion(f) {
    const v = this.vrm;
    if (!v) return;
    const p = MOTIONS[this.motion](f), n = (b) => v.humanoid.getNormalizedBoneNode(b);
    // three-vrm 里 VRM 0.x 的 normalized 骨（rotateVRM0 之后）X、Z 轴转向和 1.0 相反：
    // 不取反的话 0.x 模型放下手臂时手臂往上抬、腿往后摆
    const s = v.meta && v.meta.metaVersion === '0' ? -1 : 1;
    const set = (b, x, y, z) => { const o = n(b); if (o) o.rotation.set(x * s, y, z * s); };
    set('hips', 0, p.yaw || 0, p.roll || 0);
    set('spine', 0, p.spineYaw || 0, 0);
    v.scene.position.y = (p.bob || 0) * this.height / 1.6;
    set('leftUpperLeg', p.lLeg || 0, 0, 0); set('rightUpperLeg', p.rLeg || 0, 0, 0);
    set('leftLowerLeg', p.lKnee || 0, 0, 0); set('rightLowerLeg', p.rKnee || 0, 0, 0);
    const a = 1.22 * Math.min(1, (p.armDown || 0) / 0.7);
    set('leftUpperArm', p.armSwingL || 0, 0, -a); set('rightUpperArm', p.armSwingR || 0, 0, a);
    set('leftLowerArm', 0, p.armSwingL ? -0.3 : 0, 0); set('rightLowerArm', 0, p.armSwingR ? 0.3 : 0, 0);
    this._relaxHands(n, s, a / 1.22);
  }

  // Relaxed hands (preview only): the VRM rest pose has straight fingers and the thumb out at 45°, so with the
  // arms down the hands would look stiff. Each segment bends toward the palm (−Y at rest) by RELAX degrees × k
  // (k follows the arms: 0 in T-pose). Axis = rest direction × down; s flips X/Z for VRM 0.x like set() above
  _relaxHands(n, s, k) {
    for (let si = 0; si < RELAX_SIDES.length; si++) {
      const side = RELAX_SIDES[si][0], sx = RELAX_SIDES[si][1];
      _V_YAXIS.set(0, sx, 0);
      _Q_1.setFromAxisAngle(_V_YAXIS, THREE.MathUtils.degToRad(THUMB_IN * k));
      for (let fi = 0; fi < RELAX_ENTRIES.length; fi++) {
        const f = RELAX_ENTRIES[fi][0], degs = RELAX_ENTRIES[fi][1];
        const isThumb = f === 'Thumb';
        if (isThumb) _V_DIR.set(sx, 0, 1).normalize();
        else _V_DIR.set(sx, 0, 0);
        _V_AX.crossVectors(_V_DIR, _V_DOWN).normalize();
        _V_AX.set(_V_AX.x * s, _V_AX.y, _V_AX.z * s);
        const segs = isThumb ? SEGS_THUMB : SEGS_OTHER;
        for (let i = 0; i < segs.length; i++) {
          const o = n(side + f + segs[i]);
          if (!o) continue;
          _Q_2.setFromAxisAngle(_V_AX, THREE.MathUtils.degToRad(degs[i] * k));
          if (isThumb && i === 0) {
            _Q_3.copy(_Q_1).multiply(_Q_2);
            o.quaternion.copy(_Q_3);
          } else {
            o.quaternion.copy(_Q_2);
          }
        }
      }
    }
  }

  // -------------------------------------------------------- expressions --
  setExpression(name, value) {
    if (this.vrm && this.vrm.expressionManager) {
      this.vrm.expressionManager.setValue(name, value);
      if (this.paused) this.vrm.update(0);
      this.markDirty();
    } else if (this._morphMeshes.length) {
      for (const m of this._morphMeshes) {
        const idx = m.morphTargetDictionary[name];
        if (idx !== undefined) m.morphTargetInfluences[idx] = value;
      }
      this.markDirty();
    }
  }
  resetExpressions() {
    if (this.vrm && this.vrm.expressionManager) {
      this.vrm.expressionManager.resetValues();
      if (this.paused) this.vrm.update(0);
      this.markDirty();
    } else if (this._morphMeshes.length) {
      for (const m of this._morphMeshes) m.morphTargetInfluences.fill(0);
      this.markDirty();
    }
  }

  // eye gaze preview: yaw / pitch in degrees as VRM lookAt takes them (±90 = the far end of the range).
  // ranges = { h, down, up } overrides the max eye angles (the tune panel previews manual values);
  // null restores the model's own. setLook(null) hands the eyes back to the normal update.
  setLook(yaw, pitch, ranges) {
    const la = this.vrm && this.vrm.lookAt, ap = la && la.applier;
    if (!ap || !ap.applyYawPitch || !ap.rangeMapHorizontalInner) return false;
    const maps = { h: ['rangeMapHorizontalInner', 'rangeMapHorizontalOuter'], down: ['rangeMapVerticalDown'], up: ['rangeMapVerticalUp'] };
    if (!ap._origScale) ap._origScale = Object.fromEntries(Object.values(maps).flat().map((k) => [k, ap[k].outputScale]));
    for (const [k, names] of Object.entries(maps)) {
      for (const n of names) ap[n].outputScale = ranges && ranges[k] != null ? ranges[k] : ap._origScale[n];
    }
    if (yaw === null) {
      la.autoUpdate = true; ap.applyYawPitch(0, 0);
      if (this.paused) this.vrm.update(0);
      this.markDirty();
      return true;
    }
    la.autoUpdate = false;
    ap.applyYawPitch(yaw, pitch);
    if (this.paused) this.vrm.update(0);
    this.markDirty();
    return true;
  }

  // ------------------------------------------------------------- bones --
  // Every bone of the loaded model and its role:
  //   humanoid  humanoid bone
  //   weighted  moves vertices
  //   spring    SpringBone joint / collider
  //   control   moves nothing itself, but bones below it do
  //   unused    none of the above: an empty node
  // → [{ obj, name, parent (index or -1), kind }], cached per model
  bones() {
    if (this._boneList) return this._boneList;
    let objs = [], kind = new Map(), mark = (o, k) => { if (o && !kind.has(o)) kind.set(o, k); };
    const skinned = [];
    if (this.root && this.gltf) {
      const json = this.gltf.parser.json, byNode = this._nodes(), ext = json.extensions || {};
      const roots = new Set((json.scenes || [])[json.scene || 0]?.nodes || []);
      (json.nodes || []).forEach((n, i) => { if (n.mesh == null && !roots.has(i) && byNode.get(i)) objs.push(byNode.get(i)); });
      const node = (i) => byNode.get(i);
      if (this.vrm) {
        const hb = ext.VRMC_vrm ? Object.values(ext.VRMC_vrm.humanoid.humanBones).map((b) => b.node)
          : ext.VRM ? ext.VRM.humanoid.humanBones.map((b) => b.node) : [];
        hb.forEach((i) => mark(node(i), 'humanoid'));
        const sb = ext.VRMC_springBone, sa = ext.VRM && ext.VRM.secondaryAnimation;
        if (sb) {
          for (const s of sb.springs || []) for (const j of s.joints) mark(node(j.node), 'spring');
          for (const c of sb.colliders || []) mark(node(c.node), 'spring');
        }
        if (sa) {
          for (const g of sa.boneGroups || []) for (const r of g.bones || []) node(r)?.traverse((o) => mark(o, 'spring'));
          for (const g of sa.colliderGroups || []) mark(node(g.node), 'spring');
        }
      } else {
        const pmx = json.asset?.extras?.pmx;
        if (pmx && Array.isArray(pmx.ikBones)) pmx.ikBones.forEach((i) => mark(node(i), 'ik'));
      }
      this.root.traverse((o) => { if (o.isSkinnedMesh) skinned.push(o); });
    }
    for (const m of skinned) {
      const si = m.geometry.attributes.skinIndex, sw = m.geometry.attributes.skinWeight, bs = m.skeleton.bones;
      if (!si || !sw) continue;
      const hit = new Uint8Array(bs.length);
      for (let k = 0; k < sw.array.length; k++) if (sw.array[k] > 0) hit[si.array[k]] = 1;
      hit.forEach((h, i) => { if (h) mark(bs[i], 'weighted'); });
    }
    const index = new Map(objs.map((o, i) => [o, i]));
    const list = objs.map((o) => {
      let p = o.parent;
      while (p && !index.has(p)) p = p.parent;
      return { obj: o, name: o.name, parent: p ? index.get(p) : -1, kind: kind.get(o) || null };
    });
    // control: no role of its own, but something below has one
    for (const b of list) {
      if (!b.kind || b.kind === 'control') continue;
      for (let p = b.parent; p >= 0 && !list[p].kind; p = list[p].parent) list[p].kind = 'control';
    }
    for (const b of list) b.kind = b.kind || 'unused';
    return (this._boneList = list);
  }

  // glTF node index → Object3D
  _nodes() {
    if (this._byNode) return this._byNode;
    const m = new Map();
    for (const [o, a] of this.gltf.parser.associations) if (o.isObject3D && a && a.nodes != null && !m.has(a.nodes)) m.set(a.nodes, o);
    return (this._byNode = m);
  }

  // one SpringBone chain (VRM 1.0), picked by its joint nodes: the chain, each joint's hit radius and the
  // colliders it collides with, drawn over the model and following it. null clears it.
  highlightChain(nodes) {
    if (this._chainGfx) {
      this.scene.remove(this._chainGfx);
      this._chainGfx.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); });
      this._chainGfx = null;
      this.markDirty();
    }
    const sb = this.vrm && this.gltf.parser.json.extensions?.VRMC_springBone;
    if (!nodes || !nodes.length || !sb) return;
    const spring = (sb.springs || []).find((sp) => sp.joints[0] && sp.joints[0].node === nodes[0]);
    if (!spring) return;
    const byNode = this._nodes(), over = { depthTest: false, depthWrite: false, transparent: true };
    const g = new THREE.Group(), items = [];
    // a ball = three great circles (a full wireframe sphere hides the model under dozens of colliders)
    const ring = [];
    for (let k = 0; k < 3; k++) {
      for (let i = 0; i < 32; i++) {
        for (const a of [i / 32 * Math.PI * 2, (i + 1) / 32 * Math.PI * 2]) {
          const c = Math.cos(a), s = Math.sin(a);
          ring.push(k === 0 ? [c, s, 0] : k === 1 ? [c, 0, s] : [0, c, s]);
        }
      }
    }
    const ringGeo = new THREE.BufferGeometry().setFromPoints(ring.map((q) => new THREE.Vector3(...q)));
    const sphere = (color, opacity) => new THREE.LineSegments(ringGeo, new THREE.LineBasicMaterial({ ...over, color, opacity }));
    // the chain: a line through the joints and a sphere of hitRadius on each
    const js = spring.joints.map((j) => ({ obj: byNode.get(j.node), r: j.hitRadius || 0 })).filter((j) => j.obj);
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(js.map(() => new THREE.Vector3())),
      new THREE.LineBasicMaterial({ ...over, color: 0xffe14d }));
    g.add(line);
    for (const j of js) {
      const m = sphere(0xffe14d, 0.9);
      g.add(m);
      items.push({ mesh: m, obj: j.obj, offset: new THREE.Vector3(), r: Math.max(j.r, 0.004) });
    }
    // its colliders: sphere = one ball; capsule = balls at both ends joined by lines
    const ids = new Set((spring.colliderGroups || []).flatMap((gi) => (sb.colliderGroups || [])[gi]?.colliders || []));
    const caps = [];
    for (const ci of ids) {
      const c = sb.colliders[ci], obj = byNode.get(c.node);
      if (!obj) continue;
      const sh = c.shape.sphere || c.shape.capsule;
      const off = new THREE.Vector3(...(sh.offset || [0, 0, 0]));
      const a = sphere(0x40e0ff, 0.5); g.add(a);
      items.push({ mesh: a, obj, offset: off, r: sh.radius });
      if (c.shape.capsule) {
        const tail = new THREE.Vector3(...(sh.tail || [0, 0, 0]));
        const b = sphere(0x40e0ff, 0.5); g.add(b);
        items.push({ mesh: b, obj, offset: tail, r: sh.radius });
        const l = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(Array.from({ length: 8 }, () => new THREE.Vector3())),
          new THREE.LineBasicMaterial({ ...over, color: 0x40e0ff, opacity: 0.6 }));
        g.add(l);
        caps.push({ line: l, a: items[items.length - 2], b: items[items.length - 1] });
      }
    }
    g.children.forEach((o) => { o.renderOrder = 1000; o.frustumCulled = false; });
    this._chainGfx = g;
    this._chain = { line, joints: js, items, caps };
    this.scene.add(g);
    this._updateChain();
    this.markDirty();
  }

  _updateChain() {
    const { line, joints, items, caps } = this._chain;
    const lp = line.geometry.attributes.position;
    for (let i = 0; i < joints.length; i++) {
      _V_TMP1.setFromMatrixPosition(joints[i].obj.matrixWorld);
      lp.setXYZ(i, _V_TMP1.x, _V_TMP1.y, _V_TMP1.z);
    }
    lp.needsUpdate = true;
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      it.mesh.position.copy(it.offset).applyMatrix4(it.obj.matrixWorld);
      it.mesh.scale.setScalar(it.r);
    }
    // capsule sides: four lines between the end balls, offset by the radius across the axis
    for (let i = 0; i < caps.length; i++) {
      const c = caps[i];
      const A = c.a.mesh.position, B = c.b.mesh.position, r = c.a.r, cp = c.line.geometry.attributes.position;
      _V_D.subVectors(B, A).normalize();
      _V_U.set(Math.abs(_V_D.y) < 0.9 ? 0 : 1, Math.abs(_V_D.y) < 0.9 ? 1 : 0, 0).cross(_V_D).normalize();
      _V_V.crossVectors(_V_D, _V_U);
      const ux = _V_U.x * r, uy = _V_U.y * r, uz = _V_U.z * r;
      const vx = _V_V.x * r, vy = _V_V.y * r, vz = _V_V.z * r;
      cp.setXYZ(0, A.x + ux, A.y + uy, A.z + uz); cp.setXYZ(1, B.x + ux, B.y + uy, B.z + uz);
      cp.setXYZ(2, A.x + vx, A.y + vy, A.z + vz); cp.setXYZ(3, B.x + vx, B.y + vy, B.z + vz);
      cp.setXYZ(4, A.x - ux, A.y - uy, A.z - uz); cp.setXYZ(5, B.x - ux, B.y - uy, B.z - uz);
      cp.setXYZ(6, A.x - vx, A.y - vy, A.z - vz); cp.setXYZ(7, B.x - vx, B.y - vy, B.z - vz);
      cp.needsUpdate = true;
    }
  }

  // bone counts by role (the info panel)
  boneStats() {
    const s = { total: 0, humanoid: 0, ik: 0, weighted: 0, spring: 0, control: 0, unused: 0 };
    for (const b of this.bones()) { s.total++; s[b.kind]++; }
    return s;
  }

  // skeleton overlay: a line to the parent and a dot per bone, coloured by role, drawn over the model
  setBonesVisible(on, keep = false) {
    if (!keep) this.showBones = on;
    if (this._boneGfx) { this.scene.remove(this._boneGfx); this._boneGfx.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); }); this._boneGfx = null; this.markDirty(); }
    if (!on || !this.loaded) return;
    const list = this.bones(), n = list.length;
    const col = (k) => new THREE.Color(BONE_COLORS[k]);
    const lines = new THREE.BufferGeometry(), dots = new THREE.BufferGeometry();
    const lc = new Float32Array(n * 6), dc = new Float32Array(n * 3);
    list.forEach((b, i) => {
      const c = col(b.kind);
      c.toArray(dc, i * 3); c.toArray(lc, i * 6); c.toArray(lc, i * 6 + 3);
    });
    lines.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 6), 3));
    lines.setAttribute('color', new THREE.BufferAttribute(lc, 3));
    dots.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3));
    dots.setAttribute('color', new THREE.BufferAttribute(dc, 3));
    const over = { depthTest: false, depthWrite: false, transparent: true, vertexColors: true };
    const g = new THREE.Group();
    g.add(new THREE.LineSegments(lines, new THREE.LineBasicMaterial({ ...over, opacity: 0.85 })));
    g.add(new THREE.Points(dots, new THREE.PointsMaterial({ ...over, size: 5, sizeAttenuation: false })));
    const hl = new THREE.BufferGeometry();
    hl.setAttribute('position', new THREE.BufferAttribute(new Float32Array(3), 3));
    const hp = new THREE.Points(hl, new THREE.PointsMaterial({ depthTest: false, transparent: true, size: 11, sizeAttenuation: false, color: 0xffffff }));
    hp.visible = false;
    g.add(hp);
    g.children.forEach((o) => { o.renderOrder = 999; o.frustumCulled = false; });
    this._boneGfx = g;
    this.scene.add(g);
    this._updateBones();
    this.markDirty();
  }

  _updateBones() {
    const g = this._boneGfx;
    if (!g) return;
    const list = this.bones(), [ls, ds, hp] = g.children;
    const lp = ls.geometry.attributes.position, dp = ds.geometry.attributes.position;
    this._bonePos = this._bonePos || list.map(() => new THREE.Vector3());
    for (let i = 0; i < list.length; i++) this._bonePos[i].setFromMatrixPosition(list[i].obj.matrixWorld);
    for (let i = 0; i < list.length; i++) {
      const b = list[i], p = this._bonePos[i], q = b.parent >= 0 ? this._bonePos[b.parent] : p;
      dp.setXYZ(i, p.x, p.y, p.z);
      lp.setXYZ(i * 2, p.x, p.y, p.z); lp.setXYZ(i * 2 + 1, q.x, q.y, q.z);
    }
    lp.needsUpdate = dp.needsUpdate = true;
    hp.visible = this._boneHover != null && this._boneHover >= 0;
    if (hp.visible) {
      const bp = this._bonePos[this._boneHover];
      hp.geometry.attributes.position.setXYZ(0, bp.x, bp.y, bp.z);
      hp.geometry.attributes.position.needsUpdate = true;
    }
  }

  // bone under the pointer (client coordinates), within `px` pixels → { index, name, kind, parent } or null;
  // highlights it in the overlay
  boneAt(x, y, px = 10) {
    if (!this._boneGfx || !this._bonePos) return null;
    const r = this.renderer.domElement.getBoundingClientRect();
    let best = -1, bd = px * px, bz = Infinity;
    for (let i = 0; i < this._bonePos.length; i++) {
      _V_TMP1.copy(this._bonePos[i]).project(this.camera);
      if (_V_TMP1.z > 1) continue;
      const dx = (_V_TMP1.x + 1) / 2 * r.width + r.left - x, dy = (1 - _V_TMP1.y) / 2 * r.height + r.top - y, d = dx * dx + dy * dy;
      if (d < bd - 1e-6 || (Math.abs(d - bd) < 1e-6 && _V_TMP1.z < bz)) { best = i; bd = d; bz = _V_TMP1.z; }
    }
    this.boneHover = best;
    if (best < 0) return null;
    const list = this.bones(), b = list[best];
    return { index: best, name: b.name, kind: b.kind, parent: b.parent >= 0 ? list[b.parent].name : null };
  }

  hasActiveExpressions() {
    const em = this.vrm && this.vrm.expressionManager;
    if (em && em.expressions) return em.expressions.some((e) => (em.getValue(e.expressionName) || 0) > 1e-3);
    return this._morphMeshes.some((m) => m.morphTargetInfluences.some((v) => Math.abs(v) > 1e-3));
  }

  snapshot() { this.renderer.render(this.scene, this.camera); return this.renderer.domElement.toDataURL('image/png'); }

  // centre square of the current view, scaled to size×size (VRM thumbnails are square)
  snapshotSquare(size = 1024) {
    const gfx = [this._boneGfx, this._chainGfx].filter(Boolean);   // a thumbnail never shows the overlays
    const vis = gfx.map((o) => o.visible);
    gfx.forEach((o) => { o.visible = false; });
    try {
      this.renderer.render(this.scene, this.camera);
      const src = this.renderer.domElement, s = Math.min(src.width, src.height);
      const c = document.createElement('canvas'); c.width = c.height = size;
      c.getContext('2d').drawImage(src, (src.width - s) / 2, (src.height - s) / 2, s, s, 0, 0, size, size);
      return c.toDataURL('image/png');
    } finally {
      gfx.forEach((o, i) => { o.visible = vis[i]; });
      if (vis.some(Boolean)) this.renderer.render(this.scene, this.camera);
    }
  }

  // Render a square preset view (e.g. 'face') using this Viewer's existing WebGL context and compiled shaders,
  // restoring the main camera render synchronously before returning (zero flicker, zero duplicate load).
  capturePreset(kind = 'face', size = 512) {
    if (!this.loaded) return null;
    const src = this.renderer.domElement;
    const s = Math.min(src.width, src.height);
    if (s < 256) return null;
    const [pos, tgt] = this._framePreset(kind);
    const aspect = src.width / src.height;
    const fov = aspect < 1
      ? 2 * Math.atan(Math.tan(THREE.MathUtils.degToRad(30) / 2) / aspect) * THREE.MathUtils.RAD2DEG
      : 30;
    const cam = new THREE.PerspectiveCamera(fov, aspect, 0.02, 100);
    cam.position.set(...pos);
    cam.lookAt(...tgt);
    cam.updateMatrixWorld();
    const gfx = [this._boneGfx, this._chainGfx].filter(Boolean);
    const vis = gfx.map((o) => o.visible);
    gfx.forEach((o) => { o.visible = false; });
    try {
      this.renderer.render(this.scene, cam);
      const c = document.createElement('canvas'); c.width = c.height = size;
      c.getContext('2d').drawImage(src, (src.width - s) / 2, (src.height - s) / 2, s, s, 0, 0, size, size);
      return c.toDataURL('image/png');
    } finally {
      gfx.forEach((o, i) => { o.visible = vis[i]; });
      this.renderer.render(this.scene, this.camera);
    }
  }

  // --------------------------------------------------------------- loop --
  _tick() {
    const dt = Math.min(0.1, this.clock.getDelta());
    if (document.hidden || this._compiling) return;
    let needRender = this._dirty;
    if (this.vrm && !this.paused) {
      // motion advances on a 60 Hz grid (like the QA harness); physics steps with real time
      this.acc += dt * this.speed * 60;
      const steps = Math.floor(this.acc);
      this.acc -= steps;
      this.t += steps;
      this._applyMotion(this.t);
      this.vrm.update(dt * this.speed);
      needRender = true;
    }
    if (this._focus) {
      this._stepFocus(dt);
      needRender = true;
    }
    if (this.controls.update()) needRender = true;
    if (!needRender) return;
    this._dirty = false;
    if (this._boneGfx || this._chainGfx) this.scene.updateMatrixWorld();
    if (this._boneGfx) this._updateBones();
    if (this._chainGfx) this._updateChain();
    this.renderer.render(this.scene, this.camera);
  }
}
