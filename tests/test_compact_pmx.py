# -*- coding: utf-8 -*-
"""PMX 紧凑内存架构（VertexTable / Vec3View / 紧凑 primitive 与分阶段释放）回归测试。

默认随 `python -m unittest discover -s tests` 与 CI 运行；也支持按阶段单独执行：
    python tests/test_compact_pmx.py --stage 4d -v
"""
import argparse
import array
import copy
import gc
import hashlib
import math
import os
import struct
import sys
import tracemalloc
import unittest
import weakref
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import pipeline, pmx2vrm  # noqa: E402
from convert.vrmconv import (  # noqa: E402
    autophys, checks, expressions, materials, mesh, morphbake, skeleton, textures,
)
from formats import fbxout, pmxio, vrmio  # noqa: E402
from tests import _synth_formats, synth  # noqa: E402
from tests._helpers import TempDirMixin, ensure_test_data_dir, validators  # noqa: E402
from tools.qa import check_vrm  # noqa: E402

ensure_test_data_dir()


# ============================================================ 合成测试夹具 ====
def _pmx_str(s, enc=0):
    raw = (s or "").encode("utf-16-le" if enc == 0 else "utf-8")
    return struct.pack("<i", len(raw)) + raw


def build_raw_pmx(path, bi=2, vi=2, add_uv=3, include_unknown_wtype=False, zero_verts=False):
    """直接按 PMX 2.0 字节布局写出 6 顶点（或 0 顶点）二进制 PMX，返回 (path, offsets)。

    支持任意宽度组合 bi ∈ {1,2,4}、vi ∈ {1,2,4}、add_uv ∈ {0..4}、负骨索引 -1 与非法 wtype，
    并记录第一个代表性顶点的逐字段字节偏移，供逐点位截断矩阵使用。
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    bfmt = {1: "b", 2: "h", 4: "i"}[bi]
    vfmt = {1: "B", 2: "H", 4: "I"}[vi]
    buf = bytearray()
    buf += b"PMX " + struct.pack("<fB", 2.0, 8)
    buf += struct.pack("<8B", 0, add_uv, vi, 1, 1, bi, 1, 1)
    for txt in ("RawPmx", "RawPmxEn", "", ""):
        buf += _pmx_str(txt, 0)

    specs = [] if zero_verts else [
        (0, [0], [], None),                                           # v0: BDEF1
        (1, [0, 1], [0.35], None),                                    # v1: BDEF2
        (2, [0, 1, 2, -1], [0.5, 0.25, 0.25, 0.0], None),             # v2: BDEF4 + 负骨索引 -1
        (3, [1, 2], [0.6], ((0.1, 0.2, 0.3), (0.4, 0.5, 0.6), (0.7, 0.8, 0.9))),  # v3: SDEF
        (4, [0, 1, 2, 0], [0.4, 0.3, 0.2, 0.1], None),                # v4: QDEF
        (99 if include_unknown_wtype else 0, [-1], [], None),         # v5: 未知 wtype 或 BDEF1(-1)
    ]
    buf += struct.pack("<i", len(specs))
    offsets = {}
    for idx, (wt, wb, ww, sdef) in enumerate(specs):
        v_start = len(buf)
        buf += struct.pack("<8f", idx * 0.5, idx * 1.25 + 0.5, -0.25 * idx,
                           0.0, 1.0, 0.0, (idx % 3) * 0.25, 0.5)
        if idx == 0:
            offsets["pnu_mid"] = v_start + 16
        for k in range(add_uv):
            au_start = len(buf)
            buf += struct.pack("<4f", float(k + 1), 0.1 * idx, 0.2, 1.0)
            if idx == 0 and k == 0:
                offsets["add_uv_mid"] = au_start + 8
        wt_pos = len(buf)
        buf += struct.pack("<B", wt)
        if idx == 0:
            offsets["wt_byte"] = wt_pos
        w_start = len(buf)
        if wt == 0 or wt not in (0, 1, 2, 3, 4):
            buf += struct.pack("<" + bfmt, wb[0])
            if idx == 0:
                offsets["bdef1_mid"] = w_start
        elif wt == 1:
            buf += struct.pack("<2" + bfmt + "f", wb[0], wb[1], ww[0])
            offsets["bdef2_mid"] = w_start + bi
        elif wt in (2, 4):
            buf += struct.pack("<4" + bfmt + "4f", wb[0], wb[1], wb[2], wb[3],
                               ww[0], ww[1], ww[2], ww[3])
            if wt == 2:
                offsets["bdef4_mid"] = w_start + 2 * bi + 4
        elif wt == 3:
            c_, r0, r1 = sdef
            buf += struct.pack("<2" + bfmt + "10f", wb[0], wb[1], ww[0], *c_, *r0, *r1)
            offsets["sdef_mid"] = w_start + 2 * bi + 16
        edge_pos = len(buf)
        buf += struct.pack("<f", 1.0 + 0.25 * idx)
        if idx == len(specs) - 1:
            offsets["edge_mid"] = edge_pos + 2

    # faces（3 个索引 = 1 个三角面；0 顶点时 0 面）
    faces = [] if zero_verts else [0, 1, 2, 2, 3, 4]
    buf += struct.pack("<i", len(faces))
    if faces:
        buf += struct.pack("<%d%s" % (len(faces), vfmt), *faces)
    # textures (0)
    buf += struct.pack("<i", 0)
    # materials (1 项或 0 项)
    if zero_verts:
        buf += struct.pack("<i", 0)
    else:
        buf += struct.pack("<i", 1)
        buf += _pmx_str("m0", 0) + _pmx_str("m0", 0)
        buf += struct.pack("<4f3ff3fB4ffbbBB", 1.0, 1.0, 1.0, 1.0,
                           0.0, 0.0, 0.0, 5.0, 0.5, 0.5, 0.5, 0x0F,
                           0.0, 0.0, 0.0, 1.0, 0.0, -1, -1, 0, 0)
        buf += struct.pack("<b", -1) + _pmx_str("", 0) + struct.pack("<i", len(faces))
    # bones (3 根)
    buf += struct.pack("<i", 3)
    for b_i in range(3):
        buf += _pmx_str("b%d" % b_i, 0) + _pmx_str("b%d" % b_i, 0)
        buf += struct.pack("<3f" + bfmt + "iH3f", float(b_i), float(b_i), 0.0,
                           b_i - 1, 0, 0x001E, 0.0, 1.0, 0.0)
    # morphs / frames / rigid_bodies / joints (全 0)
    buf += struct.pack("<4i", 0, 0, 0, 0)

    with open(path, "wb") as f:
        f.write(buf)
    return path, offsets


def _sheet(z, flip, nx=4, ny=4, x0=0.0, y0=8.0, w=2.0, h=2.0, bone=0):
    verts, faces = [], []
    nrm = (0.0, 0.0, -1.0 if flip else 1.0)
    for iy in range(ny + 1):
        for ix in range(nx + 1):
            verts.append({
                "pos": (x0 + w * ix / nx, y0 + h * iy / ny, z),
                "normal": nrm,
                "uv": (0.05 + 0.35 * ix / nx, 0.1 + 0.8 * iy / ny),
                "add_uv": [(0.1, 0.2, 0.3, 1.0)] * 3,
                "wtype": 0, "wbones": [bone], "wweights": [], "sdef": None, "edge": 0.0,
            })
    for iy in range(ny):
        for ix in range(nx):
            a = iy * (nx + 1) + ix
            b, c, e = a + 1, a + (nx + 1), a + (nx + 2)
            for tri in ((a, b, c), (b, e, c)):
                faces.extend(tri[::-1] if flip else tri)
    return verts, faces


def _sphere(center, radius, bone, flip, n=8):
    verts, faces = [], []
    for i in range(n + 1):
        th = math.pi * i / n
        for j in range(2 * n):
            ph = math.pi * j / n
            d = (math.sin(th) * math.cos(ph), math.cos(th), math.sin(th) * math.sin(ph))
            verts.append({
                "pos": tuple(center[k] + radius * d[k] for k in range(3)),
                "normal": tuple(-x if flip else x for x in d),
                "uv": (0.15, 0.5),
                "add_uv": [(0.0, 0.0, 0.0, 1.0)] * 3,
                "wtype": 0, "wbones": [bone], "wweights": [], "sdef": None, "edge": 0.0,
            })
    for i in range(n):
        for j in range(2 * n):
            a, b = i * 2 * n + j, i * 2 * n + (j + 1) % (2 * n)
            c, e = a + 2 * n, b + 2 * n
            for tri in ((a, b, c), (b, e, c)):
                faces.extend(tri[::-1] if flip else tri)
    return verts, faces


def _rotate_model_y(model, quarter):
    """把 PMX 模型绕 Y 轴按 quarter*90° 逆向预旋转（令 fix_facing 需正转 quarter*90° 还原）。"""
    # fix_facing 按 (x*c + z*s, y, -x*s + z*c) 旋转，故预旋转取 -quarter
    t = -quarter * math.pi / 2
    c, s = round(math.cos(t)), round(math.sin(t))
    rot = lambda v: (v[0] * c + v[2] * s, v[1], -v[0] * s + v[2] * c)
    for v in model["vertices"]:
        v["pos"] = rot(v["pos"])
        v["normal"] = rot(v["normal"])
        if v.get("sdef"):
            v["sdef"] = tuple(rot(p) for p in v["sdef"])
    for b in model["bones"]:
        b["pos"] = rot(b["pos"])
        if b.get("tail_kind") == 0 and isinstance(b.get("tail"), (list, tuple)):
            b["tail"] = rot(b["tail"])
        if b.get("fixed_axis"):
            b["fixed_axis"] = rot(b["fixed_axis"])
        if b.get("local_axis"):
            b["local_axis"] = tuple(rot(a) for a in b["local_axis"])
    for mo in model.get("morphs") or []:
        if mo["kind"] == 1:
            mo["offsets"] = [(i, rot(o)) for i, o in mo["offsets"]]
        elif mo["kind"] == 2:
            mo["offsets"] = [(i, rot(tr), q) for i, tr, q in mo["offsets"]]


def build_rich_pmx(folder, name="rich", facing_quarter=0, with_physics=True):
    """构造全特性合成 PMX：5 种 wtype、负骨索引 -1、add_uv=3、A-pose、单面描边壳、双层半透明、
    混合透明贴图、眼骨/高光/UV/骨骼/单眼眨眼表情，以及可选侧身朝向与无物理自合成。"""
    src = synth.build(folder, name, eyes=True)
    m = pmxio.read_pmx(src)
    bidx = {b["name"]: i for i, b in enumerate(m["bones"])}
    m["add_uv"] = 3
    for vi, v in enumerate(m["vertices"]):
        v["add_uv"] = [(0.1 * (k + 1), 0.2, 0.3, 1.0) for k in range(3)]
        b0 = v["wbones"][0]
        par = m["bones"][b0]["parent"]
        b1 = par if par >= 0 else b0
        mod = vi % 5
        if mod == 1:
            v.update(wtype=1, wbones=[b0, b1], wweights=[0.75], sdef=None)
        elif mod == 2:
            v.update(wtype=2, wbones=[b0, b1, b0, -1], wweights=[0.6, 0.25, 0.15, 0.0], sdef=None)
        elif mod == 3:
            p = v["pos"]
            v.update(wtype=3, wbones=[b0, b1], wweights=[0.7],
                     sdef=(p, (p[0] + 0.1, p[1], p[2]), (p[0] - 0.1, p[1], p[2])))
        elif mod == 4:
            v.update(wtype=4, wbones=[b0, b1, b0, b1], wweights=[0.5, 0.2, 0.2, 0.1], sdef=None)

    # 写一张左半不透明、右半半透明的混合图集，供 used_alpha 覆盖判定
    atlas_rel = "tex/atlas_mix.png"
    atlas_path = os.path.join(folder, atlas_rel)
    os.makedirs(os.path.dirname(atlas_path), exist_ok=True)
    rows = [bytes(c for x in range(32) for c in (190, 150, 130, 255 if x < 16 else 128)) for _ in range(32)]
    with open(atlas_path, "wb") as f:
        f.write(vrmio.encode_png(32, 32, rows))
    atlas_ti = len(m["textures"])
    m["textures"].append(atlas_rel)

    def append_mat(mname, parts, diffuse=(1.0, 1.0, 1.0, 1.0), flag=0x01, tex=-1):
        f0 = len(m["faces"])
        for vs, fs in parts:
            base = len(m["vertices"])
            m["vertices"].extend(vs)
            m["faces"].extend(base + x for x in fs)
        mat = dict(m["materials"][0], name=mname, name_en=mname,
                   diffuse=diffuse, flag=flag, tex=tex, faces=len(m["faces"]) - f0)
        m["materials"].append(mat)
        return len(m["materials"]) - 1

    # 1) 单面描边外壳（包围一个内球）：触发 one_sided_layers
    head_b = bidx["頭"]
    append_mat("内球", [_sphere((3.5, 14.5, 0.0), 0.7, head_b, False)], flag=0x00, tex=atlas_ti)
    append_mat("描边壳", [_sphere((3.5, 14.5, 0.0), 0.74, head_b, True)], flag=0x00)
    # 2) 双层半透明布料（间距 0.04 PMX 单位）：触发 double_walled_blend
    chest_b = bidx["上半身"]
    append_mat("双层纱", [_sheet(0.04, False, x0=-3.0, y0=10.0, bone=chest_b),
                         _sheet(0.0, True, x0=-3.0, y0=10.0, bone=chest_b)],
               diffuse=(1.0, 1.0, 1.0, 0.6), flag=0x01)
    # 3) 独立高光材质：触发 expressions._collapse_morph
    append_mat("目ハイライト", [_sheet(-0.9, False, nx=1, ny=1, x0=0.2, y0=15.0, w=0.2, h=0.2, bone=head_b)],
               flag=0x01)

    # 4) 左右单眼眨眼表情：触发 _wink_sides_idx
    hv = 5 * 8
    l_vs = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] > 0]
    r_vs = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] < 0]
    m["morphs"].append({"name": "ウィンク", "name_en": "wink_l", "panel": 2, "kind": 1,
                        "offsets": [(v, (0.0, -0.12, 0.0)) for v in l_vs]})
    m["morphs"].append({"name": "ウィンク右", "name_en": "wink_r", "panel": 2, "kind": 1,
                        "offsets": [(v, (0.0, -0.12, 0.0)) for v in r_vs]})

    if not with_physics or facing_quarter:
        m["rigid_bodies"], m["joints"] = [], []
        # 给头发末梢骨挂带 BDEF2 权重的顶点，专门覆盖 autophys._leaf_tails 的 BDEF2 语义
        h_tip = len(m["bones"])
        m["bones"].append({
            "name": "hair_leaf_test", "name_en": "hair_leaf_test",
            "pos": (0.0, 14.2, 1.1), "parent": head_b, "layer": 0, "flag": 0x001E,
            "tail_kind": 0, "tail": (0.0, -0.05, 0.0),
            "inherit_rot": None, "inherit_mov": None, "fixed_axis": None,
            "local_axis": None, "external": None, "ik": None,
        })
        leaf_vs, leaf_fs = _sheet(1.15, False, nx=1, ny=1, x0=-0.2, y0=12.6, w=0.4, h=1.0, bone=h_tip)
        for lv in leaf_vs:
            lv.update(wtype=1, wbones=[h_tip, head_b], wweights=[0.85])
        append_mat("发梢测试", [(leaf_vs, leaf_fs)], flag=0x01)

    if facing_quarter:
        _rotate_model_y(m, facing_quarter)

    out_pmx = os.path.join(folder, "%s_q%d_%s.pmx" % (name, facing_quarter, "phys" if with_physics else "nophys"))
    pmxio.write_pmx(m, out_pmx)
    return out_pmx


def build_scale_pmx(path, n_verts=12000):
    """写出万级顶点 + add_uv=3 的 PMX，供 tracemalloc 紧凑内存分配守卫使用。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    buf = bytearray()
    buf += b"PMX " + struct.pack("<fB", 2.0, 8)
    buf += struct.pack("<8B", 0, 3, 2, 1, 1, 2, 1, 1)
    for txt in ("ScalePmx", "ScalePmx", "", ""):
        buf += _pmx_str(txt, 0)
    buf += struct.pack("<i", n_verts)
    pnu = struct.pack("<8f", 0.5, 10.0, -0.3, 0.0, 1.0, 0.0, 0.25, 0.5)
    au3 = struct.pack("<12f", *(0.1,) * 12)
    rec0 = pnu + au3 + struct.pack("<Bhf", 0, 0, 1.0)
    rec1 = pnu + au3 + struct.pack("<B2h2f", 1, 0, 1, 0.6, 1.0)
    rec2 = pnu + au3 + struct.pack("<B4h5f", 2, 0, 1, 2, 0, 0.4, 0.3, 0.2, 0.1, 1.0)
    recs = (rec0, rec1, rec2)
    for i in range(n_verts):
        buf += recs[i % 3]
    buf += struct.pack("<i3H", 3, 0, 1, 2)
    buf += struct.pack("<i", 0)    # textures
    buf += struct.pack("<i", 1)
    buf += _pmx_str("m0", 0) + _pmx_str("m0", 0)
    buf += struct.pack("<4f3ff3fB4ffbbBBb", 1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 5.0,
                       0.5, 0.5, 0.5, 0x0F, 0.0, 0.0, 0.0, 1.0, 0.0, -1, -1, 0, 0, -1)
    buf += _pmx_str("", 0) + struct.pack("<i", 3)
    buf += struct.pack("<i", 3)
    for b_i in range(3):
        buf += _pmx_str("b%d" % b_i, 0) + _pmx_str("b%d" % b_i, 0)
        buf += struct.pack("<3fhiH3f", 0.0, float(b_i), 0.0, b_i - 1, 0, 0x001E, 0.0, 1.0, 0.0)
    buf += struct.pack("<4i", 0, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(buf)
    return path


def _glb_fingerprint(path):
    g, b = vrmio.read_glb(path)
    return g, hashlib.sha256(b).hexdigest(), len(b)


def _assert_vrm_valid(tc, path):
    errs, _, summ = check_vrm.check(path, validators())
    tc.assertEqual(errs, [], errs)
    return summ


# ============================================================ Stage pre =======
class StagePreBaselineTest(TempDirMixin, unittest.TestCase):
    """改造前黑盒护栏：fix_facing 4 向、外部 model 只读隔离、VRM 1.0/0.x 双路径字节级等价。"""

    def test_raw_fixture_sanity(self):
        tmp = self.make_tempdir("p4_raw_")
        for bi in (1, 2, 4):
            for vi in (1, 2, 4):
                p, offs = build_raw_pmx(os.path.join(tmp, "r_%d_%d.pmx" % (bi, vi)), bi=bi, vi=vi, add_uv=3)
                m = pmxio.read_pmx(p)
                self.assertEqual(m["consumed"], m["filesize"])
                self.assertEqual(len(m["vertices"]), 6)
                self.assertEqual(m["vertices"][2]["wbones"][3], -1)
                self.assertIn("edge_mid", offs)

    def test_fix_facing_all_four_orientations(self):
        tmp = self.make_tempdir("p4_face_")
        p0 = build_rich_pmx(os.path.join(tmp, "q0"), "face", facing_quarter=0, with_physics=False)
        ref = pmxio.read_pmx(p0)
        self.assertEqual(skeleton.fix_facing(ref, None), 0)

        for q, want_deg in ((1, 90), (2, 180), (3, 270)):
            pq = build_rich_pmx(os.path.join(tmp, "q%d" % q), "face", facing_quarter=q, with_physics=False)
            mq = pmxio.read_pmx(pq)
            logs = []
            deg = skeleton.fix_facing(mq, lambda s, t=None: logs.append(s))
            self.assertEqual(deg, want_deg, q)
            self.assertTrue(logs)
            for a, b in zip(mq["vertices"], ref["vertices"]):
                for k in range(3):
                    self.assertAlmostEqual(a["pos"][k], b["pos"][k], places=4)
                    self.assertAlmostEqual(a["normal"][k], b["normal"][k], places=4)
            for ba, bb in zip(mq["bones"], ref["bones"]):
                for k in range(3):
                    self.assertAlmostEqual(ba["pos"][k], bb["pos"][k], places=4)
            out = os.path.join(tmp, "face_q%d.vrm" % q)
            pmx2vrm.convert(pq, out)
            _assert_vrm_valid(self, out)

    def test_external_model_not_mutated_or_cleared(self):
        tmp = self.make_tempdir("p4_extm_")
        pmx = build_rich_pmx(os.path.join(tmp, "src"), "extm")
        m = pmxio.read_pmx(pmx)
        nv, nf, nmat, nm = len(m["vertices"]), len(m["faces"]), len(m["materials"]), len(m["morphs"])
        v0_snap = copy.deepcopy(m["vertices"][0])
        out = os.path.join(tmp, "extm.vrm")
        pmx2vrm.convert(pmx, out, model=m)
        _assert_vrm_valid(self, out)
        # add_extras 可能向 model["morphs"] 末尾追加 hideHighlight，但绝不得清空 vertices/faces/materials/morphs
        self.assertEqual((len(m["vertices"]), len(m["faces"]), len(m["materials"])), (nv, nf, nmat))
        self.assertGreaterEqual(len(m["morphs"]), nm)
        self.assertEqual(m["vertices"][0], v0_snap)

    def test_e2e_model_vs_path_byte_identical_vrm1_and_vrm0(self):
        """外部传入传统 list[dict] model vs 直接传 pmx_path：JSON 0 差异且 BIN SHA256 100% 相同。"""
        tmp = self.make_tempdir("p4_e2e_")
        pmx = build_rich_pmx(os.path.join(tmp, "src"), "rich", with_physics=True)
        for spec in ("1.0", "0.x"):
            for tag, extra_kw in (("default", {}), ("slim_ds", {"tex_max": 64, "tex_jpeg": True, "force_double_sided": True})):
                if extra_kw.get("tex_jpeg") and not textures.available():
                    continue
                m_legacy = pmxio.read_pmx(pmx)
                out_a = os.path.join(tmp, "a_%s_%s.vrm" % (spec, tag))
                out_b = os.path.join(tmp, "b_%s_%s.vrm" % (spec, tag))
                pmx2vrm.convert(pmx, out_a, spec=spec, model=m_legacy, **extra_kw)
                pmx2vrm.convert(pmx, out_b, spec=spec, **extra_kw)
                _assert_vrm_valid(self, out_a)
                _assert_vrm_valid(self, out_b)
                ga, ha, la = _glb_fingerprint(out_a)
                gb, hb, lb = _glb_fingerprint(out_b)
                self.assertEqual(ga, gb, "JSON diff on spec=%s %s" % (spec, tag))
                self.assertEqual((ha, la), (hb, lb), "BIN SHA256 diff on spec=%s %s" % (spec, tag))


# ============================================================ Stage 4A ========
class Stage4AVertexTableTest(TempDirMixin, unittest.TestCase):
    """Step 4A 门禁：pmxio.VertexTable 与 read_pmx(..., compact=True) 契约、截断矩阵、大端兜底与内存守卫。"""

    def test_compact_vertex_table_matches_legacy_all_widths(self):
        tmp = self.make_tempdir("p4a_vt_")
        for bi in (1, 2, 4):
            for vi in (1, 2, 4):
                for add_uv in (0, 3):
                    p, _ = build_raw_pmx(os.path.join(tmp, "w_%d_%d_%d.pmx" % (bi, vi, add_uv)),
                                         bi=bi, vi=vi, add_uv=add_uv, include_unknown_wtype=True)
                    leg = pmxio.read_pmx(p, compact=False)
                    cmp = pmxio.read_pmx(p, compact=True)
                    vt = cmp["vertices"]
                    self.assertTrue(getattr(vt, "is_compact", False))
                    self.assertEqual(vt.count, len(leg["vertices"]))
                    self.assertEqual(vt.bi, bi)
                    self.assertEqual(len(vt), len(leg["vertices"]))
                    self.assertTrue(bool(vt))
                    self.assertIsInstance(cmp["faces"], array.array)
                    self.assertEqual(list(cmp["faces"]), leg["faces"])
                    # 逐顶点 + 负索引 + 迭代器逐字段等价（除声明跳过的 add_uv/sdef/edge）
                    iter_items = list(vt)
                    self.assertEqual(len(iter_items), len(vt))
                    for i, lv in enumerate(leg["vertices"]):
                        cv = vt[i]
                        self.assertEqual(cv, iter_items[i])
                        self.assertEqual(cv["pos"], lv["pos"])
                        self.assertEqual(cv["normal"], lv["normal"])
                        self.assertEqual(cv["uv"], lv["uv"])
                        self.assertEqual(cv["wtype"], lv["wtype"])
                        self.assertEqual(cv["wbones"], lv["wbones"])
                        self.assertEqual(cv["wweights"], lv["wweights"])
                        self.assertEqual(cv["add_uv"], [])
                        self.assertIsNone(cv["sdef"])
                        self.assertEqual(cv["edge"], 0.0)
                    self.assertEqual(vt[-1], vt[len(vt) - 1])

        # 0 顶点空 PMX
        p0, _ = build_raw_pmx(os.path.join(tmp, "empty.pmx"), zero_verts=True)
        cmp0 = pmxio.read_pmx(p0, compact=True)
        self.assertTrue(getattr(cmp0["vertices"], "is_compact", False))
        self.assertEqual(len(cmp0["vertices"]), 0)
        self.assertFalse(bool(cmp0["vertices"]))
        self.assertEqual(list(cmp0["faces"]), [])

    def test_compact_truncation_matrix_raises_value_error(self):
        tmp = self.make_tempdir("p4a_trunc_")
        p, offs = build_raw_pmx(os.path.join(tmp, "full.pmx"), bi=2, vi=2, add_uv=3)
        with open(p, "rb") as f:
            raw = f.read()
        for label, cut in offs.items():
            bad = os.path.join(tmp, "trunc_%s.pmx" % label)
            with open(bad, "wb") as f:
                f.write(raw[:cut])
            with self.assertRaises(ValueError, msg="truncation at %s (%d)" % (label, cut)):
                pmxio.read_pmx(bad, compact=True)

        # 超大 nvert 的损坏文件必须在预分配前立即报 ValueError，不得触发巨额内存分配/OOM
        huge = os.path.join(tmp, "huge_nvert.pmx")
        buf = b"PMX " + struct.pack("<fB8B4ii", 2.0, 8, 0, 0, 2, 1, 1, 2, 1, 1, 0, 0, 0, 0, 0x7FFFFFFF)
        with open(huge, "wb") as f:
            f.write(buf)
        with self.assertRaises(ValueError):
            pmxio.read_pmx(huge, compact=True)

    def test_compact_rotate_y_90_atomicity(self):
        tmp = self.make_tempdir("p4a_rot_")
        p, _ = build_raw_pmx(os.path.join(tmp, "rot.pmx"), bi=2, vi=2, add_uv=0)
        for q in (1, 2, 3):
            t = q * math.pi / 2
            c, s = round(math.cos(t)), round(math.sin(t))
            leg = pmxio.read_pmx(p, compact=False)
            cmp = pmxio.read_pmx(p, compact=True)
            cmp["vertices"].rotate_y_90(c, s)
            for lv, cv in zip(leg["vertices"], cmp["vertices"]):
                for field in ("pos", "normal"):
                    x, y, z = lv[field]
                    want = (x * c + z * s, y, -x * s + z * c)
                    for a, b in zip(cv[field], want):
                        self.assertAlmostEqual(a, b, places=6)

    def test_compact_big_endian_fallback_equivalence(self):
        tmp = self.make_tempdir("p4a_be_")
        p, _ = build_raw_pmx(os.path.join(tmp, "be.pmx"), bi=2, vi=2, add_uv=3)
        le = pmxio.read_pmx(p, compact=True)
        with mock.patch.object(sys, "byteorder", "big"):
            be = pmxio.read_pmx(p, compact=True)
        self.assertEqual(list(le["vertices"]), list(be["vertices"]))
        self.assertEqual(list(le["faces"]), list(be["faces"]))

    def test_compact_tracemalloc_memory_guard_and_gc(self):
        tmp = self.make_tempdir("p4a_mem_")
        p = build_scale_pmx(os.path.join(tmp, "scale_12k.pmx"), n_verts=12000)

        def measure(compact):
            gc.collect()
            tracemalloc.start()
            try:
                m = pmxio.read_pmx(p, compact=compact)
                cur, peak = tracemalloc.get_traced_memory()
                return cur, peak, m
            finally:
                tracemalloc.stop()

        cur_leg, peak_leg, m_leg = measure(False)
        del m_leg
        cur_cmp, peak_cmp, m_cmp = measure(True)
        self.assertLess(cur_cmp, cur_leg * 0.20, "compact cur=%d vs legacy=%d" % (cur_cmp, cur_leg))
        self.assertLess(peak_cmp, peak_leg * 0.35, "compact peak=%d vs legacy=%d" % (peak_cmp, peak_leg))

        # 验证 VertexTable 无循环引用，删除后立刻回收
        ref = weakref.ref(m_cmp["vertices"])
        del m_cmp
        gc.collect()
        self.assertIsNone(ref(), "VertexTable 存在残留强引用或循环引用")


# ============================================================ Stage 4B ========
class Stage4BHotPathsTest(TempDirMixin, unittest.TestCase):
    """Step 4B 门禁：Vec3View 精度与零分配 + 14 处列式快路逐函数双输入对拍 + 端到端字节一致。"""

    def test_vec3view_protocol_precision_and_zero_alloc(self):
        tmp = self.make_tempdir("p4b_v3_")
        pmx = build_rich_pmx(os.path.join(tmp, "src"), "v3")
        leg = pmxio.read_pmx(pmx, compact=False)
        cmp = pmxio.read_pmx(pmx, compact=True)

        raw_l = mesh.vertex_weights(leg["vertices"], len(leg["bones"]), {})
        raw_c = mesh.vertex_weights(cmp["vertices"], len(cmp["bones"]), {})
        bs = skeleton.prepare_bones(leg["bones"], True, lambda *a: None)
        vw_l = mesh.vertex_weights(leg["vertices"], len(leg["bones"]), bs.alias, base=raw_l)
        vw_c = mesh.vertex_weights(cmp["vertices"], len(cmp["bones"]), bs.alias, base=raw_c)

        # 1) tpose=False：Vec3View overrides 为空
        _, _, vp_no, vn_no, vm_no = skeleton.apply_tpose(cmp["vertices"], cmp["bones"], bs, vw_c, False, lambda *a: None)
        self.assertTrue(getattr(vp_no, "is_vec3view", False))
        self.assertTrue(getattr(vn_no, "is_vec3view", False))
        self.assertEqual(len(vp_no.overrides), 0)
        self.assertIsNone(vm_no)

        # 2) tpose=True：float64 精确一致、序列与切片协议完整
        _, bpos_l, vp_l, vn_l, vm_l = skeleton.apply_tpose(leg["vertices"], leg["bones"], bs, vw_l, True, lambda *a: None)
        _, bpos_c, vp_c, vn_c, vm_c = skeleton.apply_tpose(cmp["vertices"], cmp["bones"], bs, vw_c, True, lambda *a: None)
        self.assertTrue(getattr(vp_c, "is_vec3view", False))
        self.assertGreater(len(vp_c.overrides), 0)
        self.assertEqual(bpos_l, bpos_c)
        self.assertEqual(len(vp_c), len(vp_l))
        self.assertTrue(bool(vp_c))
        self.assertEqual(list(vp_c), vp_l)
        self.assertEqual(list(vn_c), vn_l)
        self.assertEqual(vp_c[-1], vp_l[-1])
        self.assertEqual(vp_c[::16], vp_l[::16])
        self.assertEqual(vm_c, vm_l)

    def test_hot_paths_differential_compact_vs_legacy(self):
        """对全仓 14 处列式快路函数做 compact=True vs compact=False 逐函数精确对拍。"""
        tmp = self.make_tempdir("p4b_diff_")
        pmx_phys = build_rich_pmx(os.path.join(tmp, "phys"), "diff_p", with_physics=True)
        pmx_noph = build_rich_pmx(os.path.join(tmp, "noph"), "diff_np", with_physics=False)
        pmx_side = build_rich_pmx(os.path.join(tmp, "side"), "diff_s", facing_quarter=1, with_physics=False)

        ml = pmxio.read_pmx(pmx_phys, compact=False)
        mc = pmxio.read_pmx(pmx_phys, compact=True)
        nb = len(ml["bones"])

        # 1) mesh.vertex_weights（基础 + alias + base 复用）
        rw_l = mesh.vertex_weights(ml["vertices"], nb, {})
        rw_c = mesh.vertex_weights(mc["vertices"], nb, {})
        self.assertEqual(rw_c, rw_l)
        bs = skeleton.prepare_bones(ml["bones"], True, lambda *a: None)
        vw_l = mesh.vertex_weights(ml["vertices"], nb, bs.alias, base=rw_l)
        vw_c = mesh.vertex_weights(mc["vertices"], nb, bs.alias, base=rw_c)
        self.assertEqual(vw_c, vw_l)

        # 2) mesh.mirror_mismatches
        self.assertEqual(
            mesh.mirror_mismatches(mc["vertices"], rw_c, vw_c, bs.human_b, min_count=1),
            mesh.mirror_mismatches(ml["vertices"], rw_l, vw_l, bs.human_b, min_count=1),
        )

        # 3) skeleton.apply_tpose + pmxio.detect_winding + checks.odd_bones
        _, bpos_l, vp_l, vn_l, _ = skeleton.apply_tpose(ml["vertices"], ml["bones"], bs, vw_l, True, lambda *a: None)
        _, bpos_c, vp_c, vn_c, _ = skeleton.apply_tpose(mc["vertices"], mc["bones"], bs, vw_c, True, lambda *a: None)
        self.assertEqual(pmxio.detect_winding(vp_c, vn_c, mc["faces"]),
                         pmxio.detect_winding(vp_l, vn_l, ml["faces"]))
        self.assertEqual(checks.odd_bones(bs, bpos_c, vp_c), checks.odd_bones(bs, bpos_l, vp_l))

        # 4) materials: _winding_sign, one_sided_layers, double_walled_blend, used_alpha
        self.assertEqual(materials._winding_sign(mc["vertices"], mc["faces"]),
                         materials._winding_sign(ml["vertices"], ml["faces"]))
        self.assertEqual(materials.one_sided_layers(mc), materials.one_sided_layers(ml))
        blend_i = [i for i, mt in enumerate(ml["materials"]) if mt["diffuse"][3] < 0.99]
        self.assertTrue(blend_i)
        self.assertEqual(materials.double_walled_blend(mc, blend_i, scale=0.08),
                         materials.double_walled_blend(ml, blend_i, scale=0.08))
        if textures.available():
            m_dir = os.path.dirname(pmx_phys)
            mb_l = materials.MaterialBuilder(ml, m_dir, vrmio.GLBBuilder(), True, [])
            mb_c = materials.MaterialBuilder(mc, m_dir, vrmio.GLBBuilder(), True, [])
            for ti in range(len(ml["textures"])):
                mb_l.resolve_tex(ti)
                mb_c.resolve_tex(ti)
            for mi_, mat in enumerate(ml["materials"]):
                self.assertEqual(mb_c.used_alpha(mi_, mat), mb_l.used_alpha(mi_, mat), mat["name"])

        # 5) morphbake: eye_look_range, BoneBaker.deltas, uv_binds
        eyes = (bs.human_b.get("leftEye"), bs.human_b.get("rightEye"))
        self.assertEqual(morphbake.eye_look_range(mc, vw_c, bs.parents, eyes),
                         morphbake.eye_look_range(ml, vw_l, bs.parents, eyes))
        gaze_offs = morphbake.gaze_offsets(eyes[0], eyes[1])
        self.assertEqual(morphbake.BoneBaker(mc).deltas(gaze_offs[0][1]),
                         morphbake.BoneBaker(ml).deltas(gaze_offs[0][1]))
        uv_mo = next(mo for mo in ml["morphs"] if mo["kind"] == 3)
        uv_dict = {vi: (o[0], o[1]) for vi, o in uv_mo["offsets"]}
        self.assertEqual(morphbake.uv_binds(mc, uv_dict), morphbake.uv_binds(ml, uv_dict))

        # 6) expressions: _wink_sides_idx, _collapse_morph
        flat_l = expressions._flatten_morphs(ml["morphs"], ml, [], weights=rw_l, human_b=bs.human_b, alias=bs.alias)
        flat_c = expressions._flatten_morphs(mc["morphs"], mc, [], weights=rw_c, human_b=bs.human_b, alias=bs.alias)
        self.assertEqual(expressions._wink_sides_idx(flat_c, mc["vertices"]),
                         expressions._wink_sides_idx(flat_l, ml["vertices"]))
        hl_idx = [i for i, mt in enumerate(ml["materials"]) if mt["name"] == "目ハイライト"]
        self.assertTrue(hl_idx)
        self.assertEqual(expressions._collapse_morph(mc, hl_idx), expressions._collapse_morph(ml, hl_idx))

        # 7) skeleton.fix_facing（侧身模型 compact vs legacy）
        ms_l = pmxio.read_pmx(pmx_side, compact=False)
        ms_c = pmxio.read_pmx(pmx_side, compact=True)
        self.assertEqual(skeleton.fix_facing(ms_c, None), skeleton.fix_facing(ms_l, None))
        for va, vb in zip(ms_c["vertices"], ms_l["vertices"]):
            self.assertEqual((va["pos"], va["normal"]), (vb["pos"], vb["normal"]))

        # 8) autophys.synthesize（含 BDEF2 _leaf_tails）
        mn_l = pmxio.read_pmx(pmx_noph, compact=False)
        mn_c = pmxio.read_pmx(pmx_noph, compact=True)
        bs_n = skeleton.prepare_bones(mn_l["bones"], True, lambda *a: None)
        res_l = autophys.synthesize(mn_l, bs_n.parents, bs_n.alias, bs_n.human_b)
        res_c = autophys.synthesize(mn_c, bs_n.parents, bs_n.alias, bs_n.human_b)
        self.assertEqual(res_c, res_l)
        self.assertEqual(mn_c["rigid_bodies"], mn_l["rigid_bodies"])
        self.assertEqual(mn_c["bones"][-1]["tail"], mn_l["bones"][-1]["tail"])

        # 9) pipeline.not_an_avatar（路径直读走 compact）
        self.assertIsNone(pipeline.not_an_avatar(pmx_phys))
        self.assertIsNone(pipeline.not_an_avatar(mc))

    def test_e2e_compact_path_and_facing_byte_identical(self):
        """验证 pmx2vrm.convert(path) 真实触发 compact=True 且侧身/正身均逐字节等价于 legacy。"""
        tmp = self.make_tempdir("p4b_e2e_")
        pmx_side = build_rich_pmx(os.path.join(tmp, "side"), "side", facing_quarter=1, with_physics=False)
        m_leg = pmxio.read_pmx(pmx_side, compact=False)
        out_leg = os.path.join(tmp, "leg.vrm")
        out_cmp = os.path.join(tmp, "cmp.vrm")
        pmx2vrm.convert(pmx_side, out_leg, model=m_leg)

        seen_compact = []
        orig_read = pmxio.read_pmx

        def spy_read(path, *a, **kw):
            seen_compact.append(kw.get("compact", False))
            return orig_read(path, *a, **kw)

        with mock.patch.object(pmxio, "read_pmx", side_effect=spy_read):
            pmx2vrm.convert(pmx_side, out_cmp)

        self.assertIn(True, seen_compact, "pmx2vrm.convert 未开启 read_pmx(..., compact=True)")
        _assert_vrm_valid(self, out_cmp)
        ga, ha, la = _glb_fingerprint(out_leg)
        gb, hb, lb = _glb_fingerprint(out_cmp)
        self.assertEqual(ga, gb)
        self.assertEqual((ha, la), (hb, lb))


# ============================================================ Stage 4C ========
class Stage4CCompactPrimsAndReleaseTest(TempDirMixin, unittest.TestCase):
    """Step 4C 门禁：add_accessor(bounds=...)、prims 紧凑数组、write_accessors(release=True) 与分阶段释放。"""

    def test_add_accessor_bounds_and_array_zero_copy(self):
        vals_f = [0.1, -0.2, 0.3, 1.4, 2.5, -3.6]
        # 构造一个在 float32 下会舍入、在 float64 bounds 下保持精确的极值
        lo64 = [0.10000000149011612, -0.20000000298023224, -3.5999999046325684]
        hi64 = [1.399999976158142, 2.5, 0.30000001192092896]
        gb_list = vrmio.GLBBuilder()
        gb_arr = vrmio.GLBBuilder()
        gb_list.add_accessor(vals_f, vrmio.FLOAT, "VEC3", 34962, bounds=(lo64, hi64))
        gb_arr.add_accessor(array.array("f", vals_f), vrmio.FLOAT, "VEC3", 34962, bounds=(lo64, hi64))
        self.assertEqual(bytes(gb_arr.bin), bytes(gb_list.bin))
        self.assertEqual(gb_arr.accessors[0]["min"], lo64)
        self.assertEqual(gb_arr.accessors[0]["max"], hi64)

        # uint16 & uint32 array.array 零拷贝一致
        for arr_code, ct, ts, data in (
            ("H", vrmio.UNSIGNED_SHORT, "VEC4", [0, 1, 2, 3, 4, 5, 6, 7]),
            ("I", vrmio.UNSIGNED_INT, "SCALAR", [0, 1, 2, 2, 3, 0]),
        ):
            g1, g2 = vrmio.GLBBuilder(), vrmio.GLBBuilder()
            g1.add_accessor(data, ct, ts, minmax=(ts != "SCALAR"))
            g2.add_accessor(array.array(arr_code, data), ct, ts, minmax=(ts != "SCALAR"))
            self.assertEqual(bytes(g2.bin), bytes(g1.bin))
            self.assertEqual(g2.accessors[0], g1.accessors[0])

        # 0 长度空数组不崩
        g0 = vrmio.GLBBuilder()
        g0.add_accessor(array.array("f"), vrmio.FLOAT, "VEC3", bounds=None)
        self.assertEqual(g0.accessors[0]["count"], 0)
        self.assertNotIn("min", g0.accessors[0])

    def test_build_primitives_compact_arrays_and_release_mode(self):
        tmp = self.make_tempdir("p4c_prim_")
        pmx = build_rich_pmx(os.path.join(tmp, "src"), "prim")
        m = pmxio.read_pmx(pmx, compact=True)
        bs = skeleton.prepare_bones(m["bones"], True, lambda *a: None)
        vw = mesh.vertex_weights(m["vertices"], len(m["bones"]), bs.alias)
        _, _, vpos, vnrm, _ = skeleton.apply_tpose(m["vertices"], m["bones"], bs, vw, True, lambda *a: None)
        xf = lambda p: (-p[0] * 0.08, p[1] * 0.08, -p[2] * 0.08)
        xfd = lambda d: (-d[0], d[1], -d[2])

        prims_keep, _ = mesh.build_primitives(m, xf, xfd, vpos, vnrm, vw, False, lambda mi, mt: mi)
        prims_rel, _ = mesh.build_primitives(m, xf, xfd, vpos, vnrm, vw, False, lambda mi, mt: mi)
        self.assertTrue(prims_keep)
        if sys.byteorder == "little":
            p0 = prims_keep[0]
            for k, tc in (("pos", "f"), ("nrm", "f"), ("uv", "f"), ("jn", "H"), ("wt", "f"), ("idxs", "I")):
                self.assertIsInstance(p0[k], array.array, k)
                self.assertEqual(p0[k].typecode, tc, k)
            self.assertIn("bounds", p0)

        gb_keep, gb_rel = vrmio.GLBBuilder(), vrmio.GLBBuilder()
        mesh.write_accessors(gb_keep, prims_keep, release=False)
        mesh.write_accessors(gb_rel, prims_rel, release=True)
        self.assertEqual(gb_rel.accessors, gb_keep.accessors)
        self.assertEqual(bytes(gb_rel.bin), bytes(gb_keep.bin))

        geom_keys = ("pos", "nrm", "uv", "jn", "wt", "idxs", "bounds")
        for k in geom_keys:
            self.assertIn(k, prims_keep[0])
            self.assertNotIn(k, prims_rel[0])

    def test_staged_release_and_no_reference_leak(self):
        tmp = self.make_tempdir("p4c_rel_")
        pmx = build_rich_pmx(os.path.join(tmp, "src"), "rel")
        m = pmxio.read_pmx(pmx, compact=True)
        mb = materials.MaterialBuilder(m, os.path.dirname(pmx), vrmio.GLBBuilder(), True, [])
        mb.prefetch(2)
        for i, mt in enumerate(m["materials"]):
            mb.make(i, mt)
        mb.finalize()
        self.assertEqual(len(mb._pre), 0)
        self.assertEqual(len(mb._toon_pre), 0)
        self.assertEqual(len(mb.tex_grid), 0)

        # 验证 Vec3View 与 VertexTable 均无循环引用
        bs = skeleton.prepare_bones(m["bones"], True, lambda *a: None)
        vw = mesh.vertex_weights(m["vertices"], len(m["bones"]), bs.alias)
        _, _, vpos, vnrm, _ = skeleton.apply_tpose(m["vertices"], m["bones"], bs, vw, True, lambda *a: None)
        ref_vt = weakref.ref(m["vertices"])
        ref_vp = weakref.ref(vpos)
        del vpos, vnrm, mb, m
        gc.collect()
        self.assertIsNone(ref_vp())
        self.assertIsNone(ref_vt())


# ============================================================ Stage 4D ========
class Stage4DRecalibrationAndCompatTest(TempDirMixin, unittest.TestCase):
    """Step 4D 门禁：重标定后 _model_gb() 合理性与非 PMX 转换器向后兼容。"""

    def test_memory_estimate_recalibrated_invariants(self):
        tmp = self.make_tempdir("p4d_mem_")
        ests = []
        for mb in (1, 7, 16):
            p = os.path.join(tmp, "m_%d.pmx" % mb)
            with open(p, "wb") as f:
                f.truncate(mb << 20)
            ests.append(pipeline.memory_estimate(p))
        # 单调递增、保留进程基线（>0.05 GB）且 16 MB 模型显著低于旧估算（0.15 + 16*35/1024 ≈ 0.70 GB）
        self.assertLess(ests[0], ests[1])
        self.assertLess(ests[1], ests[2])
        self.assertGreater(ests[0], 0.05)
        self.assertLess(ests[2], 0.55, "16 MB PMX memory_estimate 未体现 Phase 4 降内存重标定：%s" % ests)

    def test_non_pmx_list_dict_converters_unbroken(self):
        tmp = self.make_tempdir("p4d_fmt_")
        pmx_en = synth.build(os.path.join(tmp, "fbx_src"), "SynthEn", english=True)
        fbx = os.path.join(tmp, "fbx", "SynthEn.fbx")
        os.makedirs(os.path.dirname(fbx), exist_ok=True)
        fbxout.export_pmx(pmx_en, fbx, log=lambda *a, **k: None)
        psk = _synth_formats.write_psk(os.path.join(tmp, "psk", "h.psk"))
        ue = _synth_formats.write_uemodel(os.path.join(tmp, "ue", "h.uemodel"), version=10)
        xps = _synth_formats.write_xps(os.path.join(tmp, "xps", "h.xps"))
        for kind, src in (("fbx", fbx), ("psk", psk), ("uemodel", ue), ("xps", xps)):
            outs = pipeline.convert_file(src, {}, out_dir=os.path.join(tmp, "out_" + kind))
            self.assertEqual(len(outs), 1, kind)
            _assert_vrm_valid(self, outs[0])


# ============================================================ 阶段分发 CLI ====
_STAGES = [
    ("pre", StagePreBaselineTest),
    ("4a", Stage4AVertexTableTest),
    ("4b", Stage4BHotPathsTest),
    ("4c", Stage4CCompactPrimsAndReleaseTest),
    ("4d", Stage4DRecalibrationAndCompatTest),
]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Phase 4 PMX 紧凑内存架构专项测试套件")
    ap.add_argument("--stage", default="all", choices=["pre", "4a", "4b", "4c", "4d", "all"],
                    help="运行到指定阶段（含前序全部阶段；默认 all）")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("-k", dest="pattern", default=None, help="只运行名字匹配子串的用例")
    args = ap.parse_args(argv)

    order = [k for k, _ in _STAGES]
    cutoff = len(order) - 1 if args.stage == "all" else order.index(args.stage)
    loader = unittest.TestLoader()
    if args.pattern:
        loader.testNamePatterns = ["*%s*" % args.pattern]
    suite = unittest.TestSuite()
    for _, cls in _STAGES[:cutoff + 1]:
        suite.addTests(loader.loadTestsFromTestCase(cls))
    runner = unittest.TextTestRunner(verbosity=2 if args.verbose else 1)
    res = runner.run(suite)
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
