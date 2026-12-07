# -*- coding: utf-8 -*-
"""材质与网格单元测试：透明模式/UV覆盖、死alpha=0裁剪、单面描边壳、双层半透明布料、按表情分网格、权重快路。"""
import math
import os
import random
import sys
import unittest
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


if __name__ == "__main__":
    unittest.main()
