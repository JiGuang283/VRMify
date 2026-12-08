# -*- coding: utf-8 -*-
"""材质与网格单元测试：透明模式/UV覆盖、死alpha=0裁剪、单面描边壳、双层半透明布料、按表情分网格、权重快路。"""
import copy
import math
import os
import random
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import logtext, pmx2vrm
from convert.vrmconv import materials, mesh, textures
from formats import pmxio, vrmio
from tests import synth
from tests._helpers import ConvertBase, TempDirMixin, bind_names


def _png(alpha_of, size=64):
    rows = [bytes(v for x in range(size) for v in (200, 120, 90, alpha_of(x, y))) for y in range(size)]
    return vrmio.encode_png(size, size, rows)


class MaterialAlphaAndPruneTest(ConvertBase):
    """UV 覆盖判透明、全局淡出表情忽略、空贴图槽忽略、死 alpha=0 隐藏材质裁剪。"""

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_only_covered_uv_area_counts(self):
        tmp = self.make_tempdir("vrmify_cov_")
        with open(os.path.join(tmp, "atlas.png"), "wb") as f:
            f.write(_png(lambda x, y: 255 if x < 32 else 128 if x < 48 else 0))

        def quad(u0, u1):
            return [{"uv": (u, v)} for u, v in ((u0, 0.1), (u1, 0.1), (u1, 0.9), (u0, 0.9))]

        verts = quad(0.05, 0.45) + quad(0.55, 0.70) + quad(0.80, 0.95)
        faces = [k for q in range(3) for k in (4 * q, 4 * q + 1, 4 * q + 2, 4 * q, 4 * q + 2, 4 * q + 3)]
        mats = [{"name": n, "diffuse": [1.0, 1.0, 1.0, 1.0], "tex": 0, "faces": 6} for n in ("body", "veil", "emote")]
        model = {"vertices": verts, "faces": faces, "materials": mats, "textures": ["atlas.png"]}
        mb = materials.MaterialBuilder(model, tmp, vrmio.GLBBuilder(), True, [])
        mb.resolve_tex(0)
        self.assertEqual([mb.alpha_mode(i, m) for i, m in enumerate(mats)], ["OPAQUE", "BLEND", "BLEND"])
        self.assertEqual(mb.alpha_by_uv, 1)

    def test_global_alpha_morph_and_empty_texture(self):
        """全局 mat_idx=-1 淡出表情不迫使全身不透明材质变 MASK；空贴图槽 "" 不报缺贴图警告。"""
        src = synth.build(os.path.join(self.tmp, "glob_a"), "全局淡出", eyes=True)
        m = pmxio.read_pmx(src)
        empty_ti = len(m["textures"])
        m["textures"].append("")
        m["materials"][0]["tex"] = empty_ti
        fade_vals = [1.0, 1.0, 1.0, 0.0] + [1.0] * 24
        m["morphs"].append({"name": "透過", "name_en": "fade", "panel": 4, "kind": 8, "offsets": [(-1, 0, fade_vals)]})
        m["morphs"].append({"name": "hide_m1", "name_en": "hide_m1", "panel": 4, "kind": 8, "offsets": [(1, 0, fade_vals)]})
        pmx_path = os.path.join(self.tmp, "glob_a", "glob.pmx")
        pmxio.write_pmx(m, pmx_path)
        out = os.path.join(self.tmp, "glob_a.vrm")
        logs = []
        pmx2vrm.convert(pmx_path, out, log=lambda s, t=None: logs.append((t, s)))
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        by_name = {mat["name"]: mat["alphaMode"] for mat in g["materials"]}
        self.assertEqual(by_name[m["materials"][0]["name"]], "OPAQUE")
        self.assertEqual(by_name[m["materials"][1]["name"]], "MASK")
        self.assertFalse(any(t == "warn" and "贴图" in msg for t, msg in logs), logs)

    def test_prune_dead_alpha0_materials(self):
        """初始 alpha=0 且无表情控制的死隐藏材质裁剪；有表情显示的初始 alpha=0 材质保留。"""
        src = synth.build(os.path.join(self.tmp, "dead_a0"), "隐藏裁剪", eyes=True)
        m = pmxio.read_pmx(src)
        dead_ti = len(m["textures"])
        m["textures"].append("nonexistent_dead_tex.png")
        m["materials"][1]["name"] = "高光2"
        m["materials"][1]["diffuse"] = (*m["materials"][1]["diffuse"][:3], 0.0)
        m["materials"][1]["tex"] = dead_ti
        m["materials"][2]["diffuse"] = (*m["materials"][2]["diffuse"][:3], 0.0)
        show_vals = [0.0, 0.0, 0.0, 1.0] + [0.0] * 24
        m["morphs"].append({"name": "show_m2", "name_en": "show_m2", "panel": 4, "kind": 8, "offsets": [(2, 1, show_vals)]})
        pmx_path = os.path.join(self.tmp, "dead_a0", "dead.pmx")
        pmxio.write_pmx(m, pmx_path)
        out = os.path.join(self.tmp, "dead_a0.vrm")
        logs = []
        pmx2vrm.convert(pmx_path, out, log=lambda s, t=None: logs.append((t, s)))
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        mat_names = [mat["name"] for mat in g["materials"]]
        self.assertNotIn("高光2", mat_names)
        self.assertIn(m["materials"][2]["name"], mat_names)
        self.assertNotIn("hideHighlight", g["extensions"]["VRMC_vrm"]["expressions"]["custom"])
        self.assertFalse(any("nonexistent_dead_tex" in s for _, s in logs), logs)

    def test_zero_face_material_no_toon_and_empty_schema_fields(self):
        """零面材质不导致后续图元材质错位；无 toon 材质走平涂阴影；无表情与空 meta.references 过官方 Schema。"""
        src = synth.build(os.path.join(self.tmp, "zface"), "零面测试", eyes=True)
        m = pmxio.read_pmx(src)
        # 在材质列表中间插入一个 0 面材质，并将第 0 个材质设为无 toon（toon_flag=0, toon=-1）
        m["materials"][0]["toon_flag"] = 0
        m["materials"][0]["toon"] = -1
        zero_mat = dict(m["materials"][1], name="空材质", name_en="empty", faces=0)
        m["materials"].insert(1, zero_mat)
        m["morphs"] = []
        pmx_path = os.path.join(self.tmp, "zface", "zface.pmx")
        pmxio.write_pmx(m, pmx_path)

        for spec in ("1.0", "0.x"):
            out = os.path.join(self.tmp, "zface_%s.vrm" % spec)
            pmx2vrm.convert(pmx_path, out, spec=spec, gaze=False, extra_expr=False,
                            meta={"name": "零面", "authors": ["tester"], "references": []})
            self.assertValid(out)
            g = vrmio.read_glb(out)[0]
            mat_names = [mat["name"] for mat in g["materials"]]
            self.assertNotIn("空材质", mat_names)
            prim_mats = [mat_names[pr["material"]] for ms in g["meshes"] for pr in ms["primitives"]]
            want_nonempty = [mt["name"] for mt in m["materials"] if mt["faces"] > 0]
            self.assertEqual(sorted(prim_mats), sorted(want_nonempty))
            if spec == "1.0":
                mat0 = next(mt for mt in g["materials"] if mt["name"] == m["materials"][0]["name"])
                base_rgb = mat0["pbrMetallicRoughness"]["baseColorFactor"][:3]
                shade_rgb = mat0["extensions"]["VRMC_materials_mtoon"]["shadeColorFactor"]
                for a, b in zip(base_rgb, shade_rgb):
                    self.assertAlmostEqual(a, b, places=5)
                vrm_ext = g["extensions"]["VRMC_vrm"]
                self.assertNotIn("references", vrm_ext["meta"])
                for grp in (vrm_ext.get("expressions", {}).get("preset", {}),
                            vrm_ext.get("expressions", {}).get("custom", {})):
                    for ex in grp.values():
                        if "morphTargetBinds" in ex:
                            self.assertTrue(len(ex["morphTargetBinds"]) > 0)


class OneSidedLayerTest(unittest.TestCase):
    """「所有材质双面」时描边外壳保持单面，以及双层半透明布料自动关双面。"""

    @staticmethod
    def sphere(center, radius, bone, flip, n=12):
        verts, faces = [], []
        for i in range(n + 1):
            th = math.pi * i / n
            for j in range(2 * n):
                ph = math.pi * j / n
                d = (math.sin(th) * math.cos(ph), math.cos(th), math.sin(th) * math.sin(ph))
                verts.append({
                    "pos": tuple(center[k] + radius * d[k] for k in range(3)),
                    "normal": tuple(-x if flip else x for x in d), "wbones": [bone], "wweights": [],
                })
        for i in range(n):
            for j in range(2 * n):
                a, b = i * 2 * n + j, i * 2 * n + (j + 1) % (2 * n)
                c, e = a + 2 * n, b + 2 * n
                for tri in ((a, b, c), (b, e, c)):
                    faces.extend(tri[::-1] if flip else tri)
        return verts, faces

    def test_hull(self):
        model = {
            "vertices": [], "faces": [], "materials": [],
            "bones": [
                {"name": "頭", "pos": (0, 10, 0), "tail_kind": 0, "tail": (0, 0.1, 0)},
                {"name": "玉", "pos": (5, 0, 0), "tail_kind": 0, "tail": (0, 0.1, 0)},
            ],
        }
        for name, center, radius, bone, flip in (
            ("顔", (0, 10, 0), 1.0, 0, False),
            ("顔エッジ", (0, 10, 0), 1.02, 0, True),
            ("裏返し", (5, 0, 0), 1.0, 1, True),
        ):
            v, f = self.sphere(center, radius, bone, flip)
            base = len(model["vertices"])
            model["vertices"] += v
            model["faces"] += [base + x for x in f]
            model["materials"].append({"name": name, "flag": 0, "faces": len(f)})
        self.assertEqual(sorted(materials.one_sided_layers(model)), [1])
        model["materials"][1]["flag"] = 1
        self.assertEqual(materials.one_sided_layers(model), {})

    @staticmethod
    def sheet(z, flip, nx=6, ny=6, x0=0.0, y0=10.0, w=2.0, h=2.0):
        verts, faces = [], []
        nrm = (0.0, 0.0, -1.0 if flip else 1.0)
        for iy in range(ny + 1):
            for ix in range(nx + 1):
                verts.append({
                    "pos": (x0 + w * ix / nx, y0 + h * iy / ny, z),
                    "normal": nrm, "uv": (ix / nx, iy / ny), "wbones": [0], "wweights": [],
                })
        for iy in range(ny):
            for ix in range(nx):
                a = iy * (nx + 1) + ix
                b = a + 1
                c = a + (nx + 1)
                e = c + 1
                for tri in ((a, b, c), (b, e, c)):
                    faces.extend(tri[::-1] if flip else tri)
        return verts, faces

    def test_double_walled_blend(self):
        def mat_def(name, alpha, flag=1):
            return {
                "name": name, "name_en": name, "diffuse": (1.0, 1.0, 1.0, alpha),
                "specular": (0.0, 0.0, 0.0), "shininess": 5.0, "ambient": (0.5, 0.5, 0.5),
                "flag": flag, "edge_color": (0.0, 0.0, 0.0, 1.0), "edge_size": 0.0,
                "tex": -1, "sph": -1, "sph_mode": 0, "toon_flag": 1, "toon": 10, "memo": "", "faces": 0,
            }

        model = {
            "vertices": [], "faces": [], "textures": [], "materials": [],
            "bones": [{"name": "頭", "pos": (0, 10, 0), "tail_kind": 0, "tail": (0, 0.1, 0)}],
        }

        def add_mat(name, alpha, parts, flag=1):
            f0 = len(model["faces"])
            for v, f in parts:
                base = len(model["vertices"])
                model["vertices"] += v
                model["faces"] += [base + x for x in f]
            m = mat_def(name, alpha, flag)
            m["faces"] = len(model["faces"]) - f0
            model["materials"].append(m)

        add_mat("身体_锚点", 1.0, [self.sheet(0.0, False, nx=2, ny=2, x0=-10.0, y0=0.0, w=1.0, h=20.0)], flag=0)
        add_mat("水手服2", 0.6, [self.sheet(0.05, False, x0=0.0), self.sheet(0.0, True, x0=0.0)], flag=1)
        add_mat("零厚双层", 0.6, [self.sheet(0.0, False, x0=4.0), self.sheet(0.0, True, x0=4.0)], flag=1)
        add_mat("单层薄纱", 0.5, [self.sheet(0.0, False, x0=8.0)], flag=1)
        add_mat("面对面褶皱", 0.5, [self.sheet(0.0, False, x0=12.0), self.sheet(0.05, True, x0=12.0)], flag=1)
        add_mat("皮肤", 1.0, [self.sheet(0.0, False, x0=16.0)], flag=0)
        add_mat("丝袜", 0.6, [self.sheet(0.02, False, x0=16.0)], flag=1)
        add_mat("分体_外", 0.6, [self.sheet(0.04, False, x0=20.0)], flag=1)
        add_mat("分体_内", 0.6, [self.sheet(0.0, True, x0=20.0)], flag=0)

        for is1 in (True, False):
            mb = materials.MaterialBuilder(model, ".", vrmio.GLBBuilder(), is1, [], force_double_sided=False)
            for i, m in enumerate(model["materials"]):
                mb.make(i, m)
            mb.finalize()
            by = {m["name"]: (idx, m) for idx, m in enumerate(mb.materials)}
            self.assertFalse(by["水手服2"][1]["doubleSided"])
            self.assertFalse(by["零厚双层"][1]["doubleSided"])
            self.assertFalse(by["分体_外"][1]["doubleSided"])
            self.assertTrue(by["单层薄纱"][1]["doubleSided"])
            self.assertTrue(by["面对面褶皱"][1]["doubleSided"])
            self.assertTrue(by["丝袜"][1]["doubleSided"])
            if not is1:
                self.assertEqual(mb.props_0x[by["水手服2"][0]]["floatProperties"]["_CullMode"], 2.0)
                self.assertEqual(mb.props_0x[by["单层薄纱"][0]]["floatProperties"]["_CullMode"], 0.0)
            logs = []
            mb.log_summary(lambda msg, tag=None: logs.append(msg))
            hit = [x for x in logs if "水手服2" in x]
            self.assertEqual(len(hit), 1, logs)
            self.assertIsNotNone(logtext.to_en(hit[0]))

        for m in model["materials"]:
            m["flag"] = 0
        mb_f = materials.MaterialBuilder(model, ".", vrmio.GLBBuilder(), True, [], force_double_sided=True)
        for i, m in enumerate(model["materials"]):
            mb_f.make(i, m)
        mb_f.finalize()
        by_f = {m["name"]: m for m in mb_f.materials}
        for name in ("水手服2", "零厚双层", "分体_外", "分体_内"):
            self.assertFalse(by_f[name]["doubleSided"], name)
        for name in ("单层薄纱", "面对面褶皱", "丝袜"):
            self.assertTrue(by_f[name]["doubleSided"], name)

    def test_double_walled_blend_caps_radius_on_tall_model(self):
        """超高模型（如带大翅膀/长鱼尾）下，双层搜索半径封顶在 min(0.8% H, 1.0 cm)，不误杀间距 >1 cm 的透明片。"""
        model = {"vertices": [], "faces": [], "materials": []}

        def add_mat(name, parts):
            f0 = len(model["faces"])
            for v, f in parts:
                base = len(model["vertices"])
                model["vertices"] += v
                model["faces"] += [base + x for x in f]
            model["materials"].append({"name": name, "faces": len(model["faces"]) - f0})

        # 身高 H = 200 PMX 单位，配合 scale=0.01（即 1 PMX 单位 = 1 cm，200 单位 = 2.0 m）：
        # 未封顶时 0.8% H = 1.6 cm；封顶后为 min(1.6, 1.0) = 1.0 cm。
        add_mat("tall_anchor", [self.sheet(0.0, False, nx=2, ny=2, x0=-50.0, y0=0.0, w=2.0, h=200.0)])
        # 间距 1.3 cm（> 1.0 cm 封顶，< 1.6 cm 未封顶）
        add_mat("wide_gap", [self.sheet(1.3, False, nx=4, ny=4, x0=0.0, w=2.0, h=2.0),
                             self.sheet(0.0, True, nx=4, ny=4, x0=0.0, w=2.0, h=2.0)])
        # 间距 0.5 cm（< 1.0 cm 封顶）
        add_mat("thin_double", [self.sheet(0.5, False, nx=4, ny=4, x0=10.0, w=2.0, h=2.0),
                                self.sheet(0.0, True, nx=4, ny=4, x0=10.0, w=2.0, h=2.0)])

        capped = materials.double_walled_blend(model, [1, 2], scale=0.01)
        self.assertNotIn(1, capped)
        self.assertIn(2, capped)
        uncapped = materials.double_walled_blend(model, [1, 2], scale=None)
        self.assertIn(1, uncapped)
        self.assertIn(2, uncapped)


class SplitMeshTest(ConvertBase):
    """按表情分网格：与单网格输出逐材质顶点属性、偏移和绑定一致。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pmx = synth.build(os.path.join(cls.tmp, "eyes"), "眼モデル", eyes=True)

    def convert_with(self, name, cost, **kw):
        with mock.patch.object(mesh, "MESH_COST", cost):
            return self.convert(name, **kw)

    @staticmethod
    def by_material(g, b):
        out = {}
        for m in g["meshes"]:
            names = (m.get("extras") or {}).get("targetNames") or []
            for pr in m["primitives"]:
                attrs = {k: vrmio.read_accessor(g, b, a) for k, a in pr["attributes"].items()}
                attrs["indices"] = vrmio.read_accessor(g, b, pr["indices"])
                targets = {}
                for t, n in zip(pr.get("targets", []), names):
                    d = list(vrmio.read_accessor(g, b, t["POSITION"]))
                    if any(d):
                        targets[n] = d
                out[pr["material"]] = (attrs, targets)
        return out

    def check_same(self, one, split, is1):
        self.assertValid(split)
        ga, ba = vrmio.read_glb(one)
        gb, bb = vrmio.read_glb(split)
        self.assertEqual(len(ga["meshes"]), 1)
        self.assertGreater(len(gb["meshes"]), 1)
        self.assertEqual(self.by_material(ga, ba), self.by_material(gb, bb))
        for m in gb["meshes"]:
            n = len((m.get("extras") or {}).get("targetNames") or [])
            self.assertEqual({len(pr.get("targets", [])) for pr in m["primitives"]}, {n})
        if is1:
            ea, eb = (g["extensions"]["VRMC_vrm"]["expressions"] for g in (ga, gb))
            for grp in ("preset", "custom"):
                self.assertEqual(set(ea[grp]), set(eb[grp]))
                for k, x in ea[grp].items():
                    y = eb[grp][k]
                    self.assertEqual(sorted(bind_names(ga, x.get("morphTargetBinds", []))),
                                     sorted(bind_names(gb, y.get("morphTargetBinds", []))), k)
            nodes = [n["mesh"] for n in gb["nodes"] if "mesh" in n]
            self.assertEqual(sorted(nodes), list(range(len(gb["meshes"]))))
            self.assertEqual(len(gb["extensions"]["VRMC_vrm"]["firstPerson"]["meshAnnotations"]), len(gb["meshes"]))
        else:
            ea, eb = (g["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"] for g in (ga, gb))
            self.assertEqual([x["name"] for x in ea], [x["name"] for x in eb])
            for x, y in zip(ea, eb):
                self.assertEqual(sorted(bind_names(ga, x["binds"], False)), sorted(bind_names(gb, y["binds"], False)))
            self.assertEqual(len(gb["extensions"]["VRM"]["firstPerson"]["meshAnnotations"]), len(gb["meshes"]))
        return gb

    def test_vrm1_split(self):
        g = self.check_same(self.convert_with("one1", 10 ** 12), self.convert_with("split1", 0), True)
        self.assertTrue(any("extras" not in m for m in g["meshes"]))

    def test_vrm0_split(self):
        self.check_same(self.convert_with("one0", 10 ** 12, spec="0.x"),
                        self.convert_with("split0", 0, spec="0.x"), False)

    def test_tune_look_split(self):
        from convert import vrm_edit
        from convert.vrmconv import morphbake
        out = self.convert_with("split_tune", 0)
        vrm_edit.apply(out, {"lookAt": {"h": 30}})
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        wt, wd = morphbake.gaze_weights(30, "h")
        binds = g["extensions"]["VRMC_vrm"]["expressions"]["preset"]["lookLeft"]["morphTargetBinds"]
        self.assertEqual(sorted(bind_names(g, binds)), sorted([("lookLeft", wt), ("lookLeftRight_depth", wd)]))


class GroupMeshesAndWeightsTest(TempDirMixin, unittest.TestCase):
    """mesh.group_meshes 策略与 mesh.vertex_weights 快速分支一致性。"""

    def test_group_meshes(self):
        pr = lambda v, ts: {"vcount": v, "tmap": dict.fromkeys(ts, 0)}
        prims = [pr(1000, (0, 1, 2)), pr(1000, (0, 1, 2)), pr(50000, ()), pr(50000, (5,)), pr(10, (3,))]
        self.assertEqual(mesh.group_meshes(prims, 6), [([0, 1, 4], [0, 1, 2, 3, 4]), ([2, 3], [5])])
        with mock.patch.object(mesh, "MESH_COST", 0):
            self.assertEqual(mesh.group_meshes(prims, 6),
                             [([0, 1], [0, 1, 2, 4]), ([2], []), ([3], [5]), ([4], [3])])
        self.assertEqual(mesh.group_meshes([pr(5, ())], 0), [([0], [])])

    @staticmethod
    def _reference_weights(v, nb, alias):
        bs = [x for x in v["wbones"] if 0 <= x < nb] or [0]
        wt = v["wtype"]
        if wt == 0:
            wl = [(bs[0], 1.0)]
        elif wt in (1, 3):
            w0 = v["wweights"][0] if v["wweights"] else 1.0
            wl = [(bs[0], w0), (bs[1] if len(bs) > 1 else bs[0], 1.0 - w0)]
        else:
            ws = list(v["wweights"]) + [0.0] * 4
            wl = [(bs[k] if k < len(bs) else bs[0], ws[k]) for k in range(4)]
            if sum(x[1] for x in wl) <= 1e-9:
                wl = [(bs[0], 1.0)]
        acc = {}
        for b, w in wl:
            b = alias.get(b, b)
            acc[b] = acc.get(b, 0.0) + max(0.0, w)
        wl = sorted(acc.items(), key=lambda x: -x[1])[:4]
        tot = sum(w for _, w in wl)
        if tot <= 1e-9:
            return [(wl[0][0] if wl else bs[0], 1.0)]
        return [(b, w / tot) for b, w in wl]

    def test_vertex_weights_cases_and_random(self):
        vw = lambda wt, bs, ws, alias=None: mesh.vertex_weights([{"wtype": wt, "wbones": bs, "wweights": ws}], 4, alias or {})[0]
        self.assertEqual(vw(0, [2], []), [(2, 1.0)])
        self.assertEqual(vw(1, [1, 2], [0.25]), [(2, 0.75), (1, 0.25)])
        self.assertEqual(vw(1, [1, 2], [1.0]), [(1, 1.0), (2, 0.0)])
        self.assertEqual(vw(1, [1, 2], [0.5]), [(1, 0.5), (2, 0.5)])
        self.assertEqual(vw(1, [1, 2], [0.25], {2: 1}), [(1, 1.0)])
        self.assertEqual(vw(1, [9, 2], [0.25]), [(2, 1.0)])
        self.assertEqual(vw(2, [1, 2, 3, 0], [0.5, 0.25, 0.25, 0.0]), [(1, 0.5), (2, 0.25), (3, 0.25), (0, 0.0)])

        rnd = random.Random(7)
        vals = [0.0, -0.0, 1.0, 0.5, 0.3, 0.7, -0.2, 1.2, 1e-12, 0.1, 0.9]
        verts = []
        for _ in range(5000):
            wt = rnd.choice([0, 1, 2, 3, 4])
            n = {0: 0, 1: 1, 2: 4, 3: 1, 4: 4}[wt]
            verts.append({
                "wtype": wt,
                "wbones": [rnd.choice([-1, 0, 1, 2, 3, 5, 9]) for _ in range(rnd.randint(0, 4))],
                "wweights": [rnd.choice(vals) for _ in range(rnd.choice([n, 0]))],
            })
        base = mesh.vertex_weights(verts, 6, {})
        for alias in ({}, {2: 1}, {3: 0, 5: 2}, {0: 1}, {1: 2, 2: 3}):
            want = [self._reference_weights(v, 6, alias) for v in verts]
            self.assertEqual(mesh.vertex_weights(verts, 6, alias), want, alias)
            self.assertEqual(mesh.vertex_weights(verts, 6, alias, base=base), want, alias)


class PhaseA1MaterialsAndMeshTest(ConvertBase):
    """Phase A1 专项：孤立顶点缩放(E1)、面部远端头发权重修复(E5)、皮肤近不透明/眼部envmap/口腔描边保护(E6)。"""

    def test_orphan_vertices_ignored_for_scale_compact_and_legacy(self):
        """E1：未被任何三角面引用的离群孤立顶点不污染身高 scale，且 compact/legacy 缩放一致。"""
        src = synth.build(os.path.join(self.tmp, "orphan_base"), "孤立顶点")
        m = pmxio.read_pmx(src)
        base_out = os.path.join(self.tmp, "orphan_clean.vrm")
        pmx2vrm.convert(src, base_out)
        g_clean = vrmio.read_glb(base_out)[0]

        orphan = copy.deepcopy(m["vertices"][0])
        orphan["pos"] = (0.0, 5000.0, 0.0)
        m["vertices"].append(orphan)
        pmx_path = os.path.join(self.tmp, "orphan_base", "with_orphan.pmx")
        pmxio.write_pmx(m, pmx_path)

        out_compact = os.path.join(self.tmp, "orphan_compact.vrm")
        pmx2vrm.convert(pmx_path, out_compact)
        g_compact = vrmio.read_glb(out_compact)[0]

        m_legacy = pmxio.read_pmx(pmx_path, compact=False)
        out_legacy = os.path.join(self.tmp, "orphan_legacy.vrm")
        pmx2vrm.convert(pmx_path, out_legacy, model=m_legacy)
        g_legacy = vrmio.read_glb(out_legacy)[0]

        # 节点位置与原无孤立顶点模型保持一致（不被 5000 单位压扁成几毫米）
        self.assertEqual(g_compact["nodes"], g_clean["nodes"])
        self.assertEqual(g_legacy["nodes"], g_clean["nodes"])

    def test_repair_face_weights_compact_and_legacy(self):
        """E5：脸部材质上高于颈骨却误绑低位远端头发骨的顶点归回 head，保留眼/睫毛/发片/共享面，且兼容紧凑顶点。"""
        src = synth.build(os.path.join(self.tmp, "face_w"), "脸权重")
        m_disk = pmxio.read_pmx(src)
        # 构造最小合成模型测试 legacy 与 compact 双路径
        bones = [
            {"name": n, "pos": p}
            for n, p in (
                ("neck", (0.0, 10.0, 0.0)),
                ("head", (0.0, 11.0, 0.0)),
                ("eye", (0.3, 12.0, 0.0)),
                ("右髪3", (0.0, 1.0, 1.0)),
                ("local hair", (0.0, 11.0, 1.0)),
                ("lash", (0.0, 12.0, 0.0)),
            )
        ]
        base_verts = [{"pos": (0.0, 12.0, 0.0), "normal": (0.0, 0.0, -1.0), "uv": (0.0, 0.0),
                       "wtype": 0, "wbones": [3], "wweights": []} for _ in range(6)]
        model = {
            "bones": bones,
            "vertices": copy.deepcopy(base_verts),
            "faces": [0, 1, 2, 3, 4, 5],
            "materials": [{"name": "mat_mod_face", "name_en": "", "faces": 3},
                          {"name": "hair", "name_en": "", "faces": 3}],
        }
        bs = SimpleNamespace(human_b={"neck": 0, "head": 1, "leftEye": 2}, alias={}, parents=[-1, 0, 1, 1, 1, 1])
        weights = [[(3, 0.4), (2, 0.35), (5, 0.25)], [(3, 1.0)], [(4, 1.0)], [(3, 1.0)], [(3, 1.0)], [(3, 1.0)]]
        logs = []
        out = mesh.repair_face_weights(model, bs, weights, logs.append)
        self.assertEqual(dict(out[0]), {1: 0.4, 2: 0.35, 5: 0.25})
        self.assertEqual(out[1], [(1, 1.0)])
        self.assertEqual(out[2:], weights[2:])
        self.assertTrue(logs)

        # 边界拒绝条件：低于颈骨 / 非头后代 / 脸发共享顶点 / 缺 head
        for cond in ("below", "unrelated", "shared", "missing_head"):
            mc = copy.deepcopy(model)
            bsc = copy.deepcopy(bs)
            if cond == "below":
                mc["vertices"][0]["pos"] = (0.0, 9.0, 0.0)
            elif cond == "unrelated":
                bsc.parents[3] = -1
            elif cond == "shared":
                mc["faces"][3] = 0
            elif cond == "missing_head":
                del bsc.human_b["head"]
            out_c = mesh.repair_face_weights(mc, bsc, weights, lambda *_: None)
            self.assertEqual(out_c[0], weights[0], cond)

        # 紧凑 VertexTable 路径验证（通过真实 PMX 落盘读回 compact=True）
        m_disk["bones"].append(copy.deepcopy(m_disk["bones"][0]))
        head_i = next(i for i, b in enumerate(m_disk["bones"]) if b["name"] == "頭")
        neck_i = next(i for i, b in enumerate(m_disk["bones"]) if b["name"] == "首")
        bad_hair_i = len(m_disk["bones"]) - 1
        m_disk["bones"][bad_hair_i].update(name="後ろ髪3", name_en="", parent=head_i, pos=(0.0, 1.0, 1.0),
                                           inherit_rot=None, inherit_mov=None)
        face_mi = next((i for i, mt in enumerate(m_disk["materials"]) if "顔" in mt["name"] or "face" in mt["name"].lower()), 0)
        m_disk["materials"][face_mi]["name"] = "Face"
        f0 = sum(mt["faces"] for mt in m_disk["materials"][:face_mi])
        v0 = m_disk["faces"][f0]
        m_disk["vertices"][v0]["pos"] = (0.0, m_disk["bones"][head_i]["pos"][1] + 0.5, -0.5)
        m_disk["vertices"][v0]["wtype"] = 0
        m_disk["vertices"][v0]["wbones"] = [bad_hair_i]
        m_disk["vertices"][v0]["wweights"] = []
        pmx_p = os.path.join(self.tmp, "face_w", "bad_face.pmx")
        pmxio.write_pmx(m_disk, pmx_p)
        mc = pmxio.read_pmx(pmx_p, compact=True)
        ml = pmxio.read_pmx(pmx_p, compact=False)
        self.assertTrue(getattr(mc["vertices"], "is_compact", False))
        bs_real = SimpleNamespace(human_b={"head": head_i, "neck": neck_i}, alias={},
                                  parents=[b["parent"] for b in mc["bones"]])
        wc = mesh.vertex_weights(mc["vertices"], len(mc["bones"]), {})
        wl = mesh.vertex_weights(ml["vertices"], len(ml["bones"]), {})
        rc = mesh.repair_face_weights(mc, bs_real, wc, lambda *_: None)
        rl = mesh.repair_face_weights(ml, bs_real, wl, lambda *_: None)
        self.assertEqual(rc, rl)
        self.assertEqual(rc[v0], [(head_i, 1.0)])

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_near_opaque_skin_and_morph_guard(self):
        """E6a：近不透明皮肤（0.98~0.999）无透明贴图且无半透明表情时转 OPAQUE（全隐表情转 MASK），有半透明表情保持 BLEND。"""
        tmp = self.make_tempdir("vrmify_skin_")
        from PIL import Image
        # 1) 全不透明 RGBA PNG；2) 纯 RGB PNG（无 alpha 通道，tex_alpha[idx]=None）；3) 带透明像素 RGBA PNG
        with open(os.path.join(tmp, "opaque_rgba.png"), "wb") as f:
            f.write(_png(lambda x, y: 255, size=16))
        Image.new("RGB", (16, 16), (240, 210, 195)).save(os.path.join(tmp, "opaque_rgb.png"))
        with open(os.path.join(tmp, "trans_rgba.png"), "wb") as f:
            f.write(_png(lambda x, y: 0 if x < 8 else 255, size=16))

        def make_mat(name, alpha, tex):
            return {"name": name, "name_en": "", "diffuse": (1.0, 0.9, 0.85, alpha),
                    "specular": (0, 0, 0), "spec_pow": 1, "ambient": (0.4, 0.4, 0.4),
                    "flag": 0, "edge_color": (0, 0, 0, 1), "edge_size": 0.0,
                    "tex": tex, "sph": -1, "sph_mode": 0, "toon_flag": 0, "toon": -1,
                    "memo": "", "faces": 3}

        model = {
            "textures": ["opaque_rgba.png", "opaque_rgb.png", "trans_rgba.png"],
            "vertices": [{"pos": (0, 0, 0), "normal": (0, 0, -1), "uv": (0.1, 0.1)},
                         {"pos": (1, 0, 0), "normal": (0, 0, -1), "uv": (0.9, 0.1)},
                         {"pos": (0, 1, 0), "normal": (0, 0, -1), "uv": (0.1, 0.9)}],
            "faces": [0, 1, 2] * 6,
            "bones": [],
            "materials": [
                make_mat("肌_RGBA", 0.99, 0),            # 0: 全不透明 RGBA 皮肤 → OPAQUE
                make_mat("Skin_RGB", 0.99, 1),           # 1: 纯 RGB 皮肤 → OPAQUE
                make_mat("皮肤_全隐", 0.99, 0),           # 2: 带 alpha→0 表情 → MASK
                make_mat("皮肤_半隐", 0.99, 0),           # 3: 带 alpha→0.5 表情 → BLEND
                make_mat("皮肤_透明贴图", 0.99, 2),       # 4: 贴图含透明像素 → BLEND
                make_mat("肌影", 0.99, 0),               # 5: 名字含「影」排除 → BLEND
            ],
            "morphs": [],
        }
        # 材质表情格式：(name, name_en, ops)，其中 op = (mat_idx, op_mode, vals_28, rate)
        op_hide = (2, 0, (1.0, 1.0, 1.0, 0.0) + (1.0,) * 24, 1.0)
        op_half = (3, 0, (1.0, 1.0, 1.0, 0.5) + (1.0,) * 24, 1.0)
        flat = [("hide_skin", "", [op_hide]), ("fade_skin", "", [op_half])]

        gb = vrmio.GLBBuilder()
        mb = materials.MaterialBuilder(model, tmp, gb, True, flat)
        modes = []
        alphas = []
        for mi, mat in enumerate(model["materials"]):
            idx = mb.make(mi, mat)
            modes.append(mb.materials[idx]["alphaMode"])
            alphas.append(mb.materials[idx]["pbrMetallicRoughness"]["baseColorFactor"][3])
        self.assertEqual(modes, ["OPAQUE", "OPAQUE", "MASK", "BLEND", "BLEND", "BLEND"])
        self.assertEqual(alphas[0], 1.0)
        self.assertEqual(alphas[1], 1.0)

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_eye_envmap_in_toon_slot_fallback(self):
        """E6b：眼部正方形 envmap/matcap 误放在 toon 槽（上下黑边、中间亮）时回退为无 toon，普通 toon 保留。"""
        tmp = self.make_tempdir("vrmify_eye_toon_")
        from PIL import Image
        # 正方形眼部 envmap：上下边界全黑，中央偏亮
        im_env = Image.new("RGB", (32, 32), (0, 0, 0))
        for y in range(10, 22):
            for x in range(10, 22):
                im_env.putpixel((x, y), (220, 220, 255))
        im_env.save(os.path.join(tmp, "eye_envmap.png"))
        # 普通渐变 toon：上白下粉
        im_toon = Image.new("RGB", (32, 32), (255, 255, 255))
        for y in range(16, 32):
            for x in range(32):
                im_toon.putpixel((x, y), (220, 180, 180))
        im_toon.save(os.path.join(tmp, "skin_toon.png"))

        model = {"textures": ["eye_envmap.png", "skin_toon.png"], "vertices": [], "faces": [], "bones": [], "materials": [], "morphs": []}
        mb = materials.MaterialBuilder(model, tmp, vrmio.GLBBuilder(), True, [])
        self.assertIsNone(mb.toon_params({"toon_flag": 0, "toon": 0}))
        tp = mb.toon_params({"toon_flag": 0, "toon": 1})
        self.assertIsNotNone(tp)
        self.assertGreater(tp[0][0], 0.95)

    def test_inner_mouth_and_keep_one_sided_outline_protection(self):
        """E6c：口腔内层识别准确；已识别的单面描边外壳不叠加第二层 MToon 描边。"""
        for name in ("口内", "口腔", "口", "teeth", "tongue", "inner_mouth", "口裏"):
            self.assertTrue(materials._is_inner_mouth({"name": name, "name_en": ""}), name)
        for name in ("顔", "Face", "Hair", "口紅", "袖口"):
            self.assertFalse(materials._is_inner_mouth({"name": name, "name_en": ""}), name)

        mat = {"name": "outline_shell", "name_en": "", "diffuse": (0.1, 0.1, 0.1, 1.0),
               "specular": (0, 0, 0), "spec_pow": 1, "ambient": (0.0, 0.0, 0.0),
               "flag": 0x10, "edge_color": (0, 0, 0, 1), "edge_size": 1.0,
               "tex": -1, "sph": -1, "sph_mode": 0, "toon_flag": 0, "toon": -1, "memo": "", "faces": 3}
        model = {"textures": [], "vertices": [], "faces": [], "bones": [], "materials": [mat], "morphs": []}
        mb = materials.MaterialBuilder(model, self.tmp, vrmio.GLBBuilder(), True, [], outline=True)
        mb.keep_one_sided = {0: (1.0, 1.0)}
        gi = mb.make(0, mat)
        mt = mb.materials[gi]["extensions"]["VRMC_materials_mtoon"]
        self.assertEqual(mt["outlineWidthMode"], "none")


if __name__ == "__main__":
    unittest.main()
