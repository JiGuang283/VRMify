# -*- coding: utf-8 -*-
"""表情与烘焙单元测试：命名识别、情绪组合、跨面板同名隔离、单眼眨眼、骨骼/UV/视线烘焙与补充表情。"""
import copy
import json
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import pmx2vrm, vrm_edit
from convert.vrmconv import expressions, mesh, morphbake
from formats import pmxio, vrmio
from tests import synth
from tests._helpers import ConvertBase, bind_names, morph_deltas


class ExpressionNameTest(unittest.TestCase):
    """英文 / ARKit / 中文 / 单眼眨眼命名识别与 Lookup 规则。"""

    def test_presets_and_non_presets(self):
        cases = {
            "MTH_A": "aa", "Fcl_MTH_E": "ee", "vrc.v_oh": "oh", "EYE_DEF_C": "blink",
            "Fcl_EYE_Close_L": "blinkLeft", "Blink_R": "blinkRight", "Fcl_ALL_Joy": "happy",
            "Head_02_MouthOpen": "aa", "happy": "happy",
        }
        for name, want in cases.items():
            self.assertEqual(expressions._preset_en(name, True), want, name)
        self.assertEqual(expressions._preset_en("Fcl_ALL_Joy", False), "joy")
        self.assertEqual(expressions._preset_en("vrc.blink_left", False), "blink_l")
        for name in ("MTH_SMILE1", "Fcl_BRW_Angry", "Key 1", "eye_a", "Basis", "EYE_SMILE1"):
            self.assertIsNone(expressions._preset_en(name, True), name)

    def test_lookup_and_arkit_parts(self):
        lk = expressions.Lookup(["怒りA", "キリッ", "eyeBlink_L", "EyeBlink_R", "上L", "にこり２"])
        self.assertEqual(lk.get("怒り"), "怒りA")
        self.assertEqual(lk.get("ｷﾘｯ"), "キリッ")
        self.assertEqual(lk.get("にこり2"), "にこり２")
        self.assertEqual(lk.all(("eyeBlinkLeft", "eyeBlinkRight")), ("eyeBlink_L", "EyeBlink_R"))
        self.assertIsNone(lk.get("上"))
        self.assertIsNone(lk.all(("eyeBlinkLeft", "eyeWideRight")))

        lk2 = expressions.Lookup(["Fcl_BRW_Angry", "Fcl_EYE_Joy", "Mouth_Laugh1", "Mouth_Smile1", "Eye_Smile_L", "Fcl_ALL_Sorrow"])
        self.assertEqual(expressions._en_part(lk2, "angry", 1), "Fcl_BRW_Angry")
        self.assertEqual(expressions._en_part(lk2, "happy", 2), "Fcl_EYE_Joy")
        self.assertEqual(expressions._en_part(lk2, "happy", 3), "Mouth_Smile1")
        self.assertIsNone(expressions._en_part(lk2, "sad", 1))

        names = ["browDownLeft", "browDownRight", "eyeSquintLeft", "eyeSquintRight",
                 "mouthFrownLeft", "mouthFrownRight", "browInnerUp"]
        deltas = {n: {k: (0.0, 0.1, 0.0)} for k, n in enumerate(names)}
        r = expressions.combo_recipes(deltas, {})
        self.assertEqual(r["angry"], [
            ("browDownLeft", 0.5, 1), ("browDownRight", 0.5, 1),
            ("eyeSquintLeft", 0.3, 2), ("eyeSquintRight", 0.3, 2),
            ("mouthFrownLeft", 0.4, 3), ("mouthFrownRight", 0.4, 3),
        ])
        self.assertEqual([n for n, _, _ in r["sad"]], ["browInnerUp", "mouthFrownLeft", "mouthFrownRight"])

    def test_blink_side_names(self):
        for n in ("まばたきL", "まばたきR", "まばたき_L", "瞬き右", "blink_L", "eyeBlinkLeft", "左眨眼"):
            self.assertEqual(expressions._wink_rank(n), 0, n)
        for n in ("まばたき", "瞬き", "まばたきLR"):
            self.assertIsNone(expressions._wink_rank(n), n)


class MorphBakeTest(ConvertBase):
    """骨骼表情 / 视线表情拆场烘焙，UV 表情转贴图偏移，及 lookAt 角度估算与调整。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pmx = synth.build(os.path.join(cls.tmp, "eyes"), "眼モデル", eyes=True)

    def test_vrm1_bake(self):
        out = self.convert("eyes1")
        self.assertValid(out)
        g, b = vrmio.read_glb(out)
        ex = g["extensions"]["VRMC_vrm"]["expressions"]
        for k in ("lookUp", "lookDown", "lookLeft", "lookRight"):
            self.assertIn(k, ex["preset"])
        left = morph_deltas(g, b, "lookLeft")
        self.assertEqual(len(left), 16)
        self.assertTrue(all(d[0] > 0 for _, d in left))
        self.assertTrue(all(d[1] > 0 for _, d in morph_deltas(g, b, "lookUp")))
        cross = morph_deltas(g, b, "寄り目")
        self.assertEqual(len(cross), 16)
        self.assertTrue(all((p[0] > 0) == (d[0] < 0) for p, d in cross))
        self.assertEqual(len(morph_deltas(g, b, "見開く")), 16 + 4)
        tt = ex["custom"]["怒マーク"]["textureTransformBinds"]
        self.assertEqual(len(tt), 1)
        self.assertEqual(g["materials"][tt[0]["material"]]["name"], "漫符")
        self.assertEqual([round(x, 4) for x in tt[0]["scale"] + tt[0]["offset"]], [1, 1, 0.5, 0.25])
        self.assertNotIn("morphTargetBinds", ex["custom"]["怒マーク"])

    def test_vrm0_bake(self):
        out = self.convert("eyes0", spec="0.x")
        self.assertValid(out)
        groups = vrmio.read_glb(out)[0]["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"]
        by = {x["name"]: x for x in groups}
        self.assertEqual(by["lookLeft"]["presetName"], "lookleft")
        mv = by["怒マーク"]["materialValues"]
        self.assertEqual(mv[0]["propertyName"], "_MainTex_ST")
        self.assertEqual([round(x, 4) for x in mv[0]["targetValue"]], [1, 1, 0.5, -0.25])

    def test_look_range_from_eye_geometry(self):
        out = self.convert("eyes_look")
        g, _ = vrmio.read_glb(out)
        la = g["extensions"]["VRMC_vrm"]["lookAt"]
        h = la["rangeMapHorizontalOuter"]["outputScale"]
        self.assertTrue(8.0 <= h <= 20.0, h)
        self.assertNotEqual(h, 10.0)
        self.assertEqual(la["rangeMapHorizontalInner"]["outputScale"], h)
        self.assertAlmostEqual(la["rangeMapVerticalDown"]["outputScale"], h * 0.7, places=1)
        self.assertAlmostEqual(la["rangeMapVerticalUp"]["outputScale"], h * 0.5, places=1)

        m = pmxio.read_pmx(self.pmx)
        parents = [b["parent"] for b in m["bones"]]
        idx = {b["name"]: i for i, b in enumerate(m["bones"])}
        eyes = [idx["左目"], idx["右目"]]
        look, note = morphbake.eye_look_range(m, [[] for _ in m["vertices"]], parents, eyes)
        self.assertIsNone(look)
        self.assertIn("10°", note)
        whole = [[(idx["左目"], 1.0)] for _ in m["vertices"]]
        look, note = morphbake.eye_look_range(m, whole, parents, eyes)
        self.assertIsNone(look)
        self.assertTrue(note)
        look, _ = morphbake.eye_look_range(m, mesh.vertex_weights(m["vertices"], len(m["bones"]), {}), parents, eyes)
        self.assertIsNotNone(look)

    def test_tune_look_and_gaze_fields(self):
        out = self.convert("eyes_tune")
        info = vrm_edit.describe(out)
        orig = info["look"]
        self.assertTrue(8.0 <= orig["h"] <= 20.0)
        g = vrmio.read_glb(out)[0]
        ex = g["extensions"]["VRMC_vrm"]["expressions"]
        self.assertNotIn("lookLeftRight_depth", ex.get("custom", {}))
        binds = ex["preset"]["lookLeft"]["morphTargetBinds"]
        self.assertEqual([n for n, _ in bind_names(g, binds)], ["lookLeft", "lookLeftRight_depth"])
        self.assertEqual([b["weight"] for b in binds], list(morphbake.gaze_weights(orig["h"], "h")))

        vrm_edit.apply(out, {"lookAt": {"h": 25, "down": 5, "up": 0}})
        self.assertValid(out)
        g2 = vrmio.read_glb(out)[0]
        la = g2["extensions"]["VRMC_vrm"]["lookAt"]
        self.assertEqual([la[k]["outputScale"] for k in (
            "rangeMapHorizontalInner", "rangeMapHorizontalOuter", "rangeMapVerticalDown", "rangeMapVerticalUp"
        )], [25, 25, 5, 0])
        ex2 = g2["extensions"]["VRMC_vrm"]["expressions"]["preset"]
        self.assertEqual([b["weight"] for b in ex2["lookRight"]["morphTargetBinds"]], list(morphbake.gaze_weights(25, "h")))
        self.assertEqual([b["weight"] for b in ex2["lookDown"]["morphTargetBinds"]], list(morphbake.gaze_weights(5, "v")))
        self.assertEqual(vrm_edit.describe(out)["look"], orig)

        vrm_edit.apply(out, {})
        g3 = vrmio.read_glb(out)[0]
        self.assertEqual(g3["extensions"]["VRMC_vrm"]["lookAt"]["rangeMapHorizontalOuter"]["outputScale"], orig["h"])
        self.assertEqual([b["weight"] for b in g3["extensions"]["VRMC_vrm"]["expressions"]["preset"]["lookLeft"]["morphTargetBinds"]],
                         list(morphbake.gaze_weights(orig["h"], "h")))

    def test_gaze_fields_exact(self):
        m = pmxio.read_pmx(self.pmx)
        idx = {b["name"]: i for i, b in enumerate(m["bones"])}
        eyes = (idx["左目"], idx["右目"])
        flat = [(n, morphbake.BoneBaker(m).deltas(o), [], {}) for n, o in morphbake.gaze_offsets(
            *eyes, {"lookLeft": 40.0, "lookRight": 40.0, "lookUp": 30.0, "lookDown": 30.0})]
        split = morphbake.split_gaze(flat, {"lookLeft", "lookRight", "lookUp", "lookDown"})
        self.assertEqual(split["lookDown"], ("lookDown", "lookUpDown_depth", "v"))
        field = {n: d for n, d, _, _ in flat}
        for p, deg in (("lookLeft", 13.0), ("lookDown", 7.5), ("lookRight", 40.0)):
            tan, depth, axis = split[p]
            wt, wd = morphbake.gaze_weights(deg, axis)
            direct = morphbake.BoneBaker(m).deltas(dict(morphbake.gaze_offsets(
                *eyes, {"lookLeft": deg, "lookRight": deg, "lookUp": deg, "lookDown": deg}))[p])
            for v, d in direct.items():
                t, z = field[tan].get(v, (0, 0, 0)), field[depth].get(v, (0, 0, 0))
                for k in range(3):
                    self.assertAlmostEqual(t[k] * wt + z[k] * wd, d[k], places=5)

    def test_no_gaze_and_plain_model(self):
        out = self.convert("eyes_nogaze", gaze=False)
        ex = vrmio.read_glb(out)[0]["extensions"]["VRMC_vrm"]["expressions"]
        self.assertNotIn("lookLeft", ex["preset"])
        self.assertIn("寄り目", ex["custom"])

        pmx = synth.build(os.path.join(self.tmp, "plain"))
        out2 = os.path.join(self.tmp, "plain.vrm")
        pmx2vrm.convert(pmx, out2)
        self.assertNotIn("lookLeft", vrmio.read_glb(out2)[0]["extensions"]["VRMC_vrm"]["expressions"]["preset"])


class ExtraExprTest(ConvertBase):
    """补充的自定义表情：hideHighlight（关掉眼睛高光）、tongue（吐舌）。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        m = pmxio.read_pmx(synth.build(os.path.join(cls.tmp, "hl"), "高光モデル", eyes=True))
        for mat in m["materials"]:
            if mat["name"] == "目":
                mat["name"] = "目光"
        head = next(i for i, b in enumerate(m["bones"]) if b["name"] == "頭")
        vs = [i for i, v in enumerate(m["vertices"]) if v["wbones"] == [head]][:4]
        m["morphs"].append({"name": "ぺろっ", "name_en": "tongue", "panel": 3, "kind": 1,
                            "offsets": [(i, (0.0, -0.1, 0.0)) for i in vs]})
        cls.pmx = os.path.join(cls.tmp, "hl", "高光モデル.pmx")
        pmxio.write_pmx(m, cls.pmx)

    def test_generated_and_toggle(self):
        out = self.convert("hl1")
        self.assertValid(out)
        g, b = vrmio.read_glb(out)
        cu = g["extensions"]["VRMC_vrm"]["expressions"]["custom"]
        self.assertIn("hideHighlight", cu)
        self.assertIn("tongue", cu)
        self.assertEqual(len(morph_deltas(g, b, "tongue")), 4)
        hl = morph_deltas(g, b, "hideHighlight")
        self.assertEqual(len(hl), 16)
        ends = {tuple(round(p[k] + d[k], 5) for k in range(3)) for p, d in hl}
        self.assertEqual(len(ends), 2)

        g0 = vrmio.read_glb(self.convert("hl0", spec="0.x"))[0]
        names = [gr["name"] for gr in g0["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"]]
        self.assertIn("hideHighlight", names)
        self.assertIn("tongue", names)

        off = vrmio.read_glb(self.convert("hl_off", extra_expr=False))[0]
        self.assertFalse({"hideHighlight", "tongue"} & set(off["extensions"]["VRMC_vrm"]["expressions"]["custom"]))

    def test_own_morphs_first_and_material_names(self):
        m = pmxio.read_pmx(self.pmx)
        mi = [i for i, x in enumerate(m["materials"]) if x["name"] == "目光"][0]
        m["materials"][mi]["name"] = "eye"
        zero = [0.0] * 28
        for nm in ("eye hi1 off", "eye hi2 off"):
            m["morphs"].append({"name": nm, "name_en": nm, "panel": 4, "kind": 8, "offsets": [(mi, 0, zero)]})
        m["morphs"].append({"name": "eye hi change", "name_en": "", "panel": 4, "kind": 8, "offsets": [(mi, 0, zero)]})
        added = expressions.add_extras(m, lambda *a: None)
        self.assertEqual(added, ["hideHighlight", "tongue"])
        hl = m["morphs"][-2]
        self.assertEqual(hl["kind"], 0)
        self.assertEqual([m["morphs"][i]["name"] for i, _ in hl["offsets"]], ["eye hi1 off", "eye hi2 off"])
        self.assertEqual(expressions._highlight_materials(m), [])
        self.assertEqual(expressions.add_extras(m, lambda *a: None), [])

        mats = lambda *names: {"materials": [{"name": n, "faces": 3} for n in names], "textures": []}
        self.assertEqual(expressions._highlight_materials(mats(
            "目光", "ハイライト", "MI_Eye hi", "eye hi1", "MI_Eye1+hi2", "eye+hi", "目hl", "hi", "hi+", "Eyes+",
        )), list(range(10)))
        self.assertEqual(expressions._highlight_materials(mats("髪高光", "目", "白目", "hip", "Chihiro", "shirt")), [])


class ComboAndNamingTest(ConvertBase):
    """情绪预设组合眉/眼/嘴、按顶点定位单眼眨眼、ARKit/中文命名。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        m = pmxio.read_pmx(synth.build(os.path.join(cls.tmp, "combo"), "組合モデル"))
        hv = 5 * 8
        for name, panel, vs in (
            ("怒り", 1, (0, 1)), ("怒り目", 2, (0, 1, 2)), ("ｷﾘｯ", 2, (2, 3)),
            ("∧", 3, (4, 5)), ("喜び", 2, (2, 3)), ("上", 1, (6,)), ("びっくり", 2, (7,)),
        ):
            m["morphs"].append({
                "name": name, "name_en": name, "panel": panel, "kind": 1,
                "offsets": [(hv + k, (0.0, 0.05 * panel, 0.0)) for k in vs],
            })
        left = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] > 0]
        right = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] < 0]
        for name, vs in (("ウィンク２", left), ("ウィンク", right), ("ウィンク右", left)):
            m["morphs"].append({
                "name": name, "name_en": name, "panel": 2, "kind": 1,
                "offsets": [(v, (0.0, -0.01, 0.0)) for v in vs],
            })
        cls.pmx = os.path.join(cls.tmp, "combo", "組合モデル.pmx")
        pmxio.write_pmx(m, cls.pmx)

    def test_combo_vrm1_vrm0_off_and_tune(self):
        out = self.convert("combo1")
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        ex = g["extensions"]["VRMC_vrm"]["expressions"]
        self.assertEqual(bind_names(g, ex["preset"]["angry"]["morphTargetBinds"]), [("怒り", 0.5), ("ｷﾘｯ", 0.3), ("∧", 0.3)])
        self.assertEqual(ex["preset"]["angry"]["extras"]["source"], "怒り+ｷﾘｯ+∧")
        self.assertIn("怒り", ex["custom"])
        self.assertNotIn("overrideBlink", ex["preset"]["angry"])
        self.assertEqual(ex["preset"]["happy"]["overrideBlink"], "blend")
        self.assertEqual(bind_names(g, ex["preset"]["happy"]["morphTargetBinds"]), [("上", 0.3), ("喜び", 1.0)])
        self.assertIn("にこり", ex["custom"])
        self.assertNotIn("sad", ex["preset"])
        # 单眼眨眼按顶点侧定左右，无「２」后缀优先
        self.assertEqual(bind_names(g, ex["preset"]["blinkRight"]["morphTargetBinds"]), [("ウィンク", 1.0)])
        self.assertEqual(bind_names(g, ex["preset"]["blinkLeft"]["morphTargetBinds"]), [("ウィンク右", 1.0)])
        self.assertIn("ウィンク２", ex["custom"])

        out0 = self.convert("combo0", spec="0.x")
        self.assertValid(out0)
        groups = vrmio.read_glb(out0)[0]["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"]
        by = {x["name"]: x for x in groups}
        self.assertEqual(by["怒り+ｷﾘｯ+∧"]["presetName"], "angry")
        self.assertEqual([b["weight"] for b in by["怒り+ｷﾘｯ+∧"]["binds"]], [50, 30, 30])
        self.assertEqual(by["怒り"]["presetName"], "unknown")
        self.assertEqual(by["Surprised"]["presetName"], "unknown")
        self.assertEqual([b["weight"] for b in by["Surprised"]["binds"]], [70, 100])
        self.assertNotIn("surprised", {x["presetName"] for x in groups})

        out_off = self.convert("combo_off", combo_expr=False)
        g_off = vrmio.read_glb(out_off)[0]
        self.assertEqual(bind_names(g_off, g_off["extensions"]["VRMC_vrm"]["expressions"]["preset"]["angry"]["morphTargetBinds"]),
                         [("怒り", 1.0)])

        out_ed = self.convert("combo_edit")
        self.assertEqual(vrm_edit.describe(out_ed)["assign"]["angry"], "怒り+ｷﾘｯ+∧")
        vrm_edit.apply(out_ed, {"expressions": {"angry": "怒り"}})
        self.assertValid(out_ed)
        g_ed = vrmio.read_glb(out_ed)[0]
        ex_ed = g_ed["extensions"]["VRMC_vrm"]["expressions"]
        self.assertEqual(bind_names(g_ed, ex_ed["preset"]["angry"]["morphTargetBinds"]), [("怒り", 1.0)])
        self.assertIn("怒り+ｷﾘｯ+∧", ex_ed["custom"])

    def test_arkit_and_chinese_naming(self):
        m = pmxio.read_pmx(synth.build(os.path.join(self.tmp, "arkit"), "ARKitモデル"))
        hv = 5 * 8
        left = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] > 0]
        right = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] < 0]
        rename = {"まばたき": "眨眼", "あ": "啊2", "にこり": "Mouth_Smile1", "笑い": "Mouth_Laugh1"}
        for mo in m["morphs"]:
            mo["name"] = rename.get(mo["name"], mo["name"])
            mo["panel"] = 4
        for name, vs in (
            ("eyeBlinkLeft", right), ("eyeBlinkRight", left), ("eyeWideLeft", left[:2]),
            ("eyeWideRight", right[:2]), ("browInnerUp", left[2:3] + right[2:3]),
            ("browOuterUpLeft", left[3:4]), ("browOuterUpRight", right[3:4]),
            ("jawOpen", left[:1] + right[:1]), ("mouthPucker", left[1:2] + right[1:2]),
        ):
            m["morphs"].append({
                "name": name, "name_en": name, "panel": 4, "kind": 1,
                "offsets": [(v, (0.0, -0.01, 0.001)) for v in vs],
            })
        pmx_p = os.path.join(self.tmp, "arkit", "ARKitモデル.pmx")
        pmxio.write_pmx(m, pmx_p)
        out = os.path.join(self.tmp, "arkit.vrm")
        pmx2vrm.convert(pmx_p, out)
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        pre = g["extensions"]["VRMC_vrm"]["expressions"]["preset"]
        binds = lambda p: bind_names(g, pre[p]["morphTargetBinds"])
        self.assertEqual(binds("blink"), [("眨眼", 1.0)])
        self.assertEqual(binds("aa"), [("啊2", 1.0)])
        self.assertEqual(binds("ou"), [("mouthPucker", 1.0)])
        self.assertEqual(binds("blinkLeft"), [("eyeBlinkRight", 1.0)])
        self.assertEqual(binds("blinkRight"), [("eyeBlinkLeft", 1.0)])
        self.assertEqual(sorted(n for n, _ in binds("surprised")),
                         sorted(["browInnerUp", "browOuterUpLeft", "browOuterUpRight", "eyeWideLeft", "eyeWideRight"]))


class ExpressionEdgeCasesTest(ConvertBase):
    """L1 位移加权眨眼、同名跨面板表情不串位、调姿骨骼表情过滤与自定义视线规则。"""

    def test_wink_displacement_weighted_and_duplicate_morph_pick(self):
        src = synth.build(os.path.join(self.tmp, "wink_dup"), "加权眨眼")
        m = pmxio.read_pmx(src)
        hv = 5 * 8
        left_vs = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] > 0]
        right_vs = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] < 0]
        wink_l = [(v, (0.0, -0.1, 0.0)) for v in left_vs] + [(v, (0.0, 1e-5, 0.0)) for v in right_vs[:2]]
        wink_r = [(v, (0.0, -0.1, 0.0)) for v in right_vs] + [(v, (0.0, 1e-5, 0.0)) for v in left_vs[:2]]
        m["morphs"].append({"name": "ウィンク", "name_en": "wink", "panel": 2, "kind": 1, "offsets": wink_l})
        m["morphs"].append({"name": "ウィンク右", "name_en": "wink_r", "panel": 2, "kind": 1, "offsets": wink_r})
        m["morphs"].append({"name": "上", "name_en": "up", "panel": 1, "kind": 1, "offsets": [(hv + 0, (0.0, 0.05, 0.0))]})
        m["morphs"].append({"name": "びっくり", "name_en": "sur1", "panel": 2, "kind": 1, "offsets": [(hv + 2, (0.0, 0.002, 0.0))]})
        m["morphs"].append({"name": "びっくり", "name_en": "sur2", "panel": 2, "kind": 1, "offsets": [(hv + 2, (0.0, 0.25, 0.0))]})
        zero = [0.0] * 28
        m["morphs"].append({"name": "eye hi off", "name_en": "", "panel": 4, "kind": 8, "offsets": [(0, 0, zero)]})
        m["morphs"].append({"name": "eye hi off", "name_en": "", "panel": 4, "kind": 8, "offsets": [(0, 0, zero)]})
        pmx_path = os.path.join(self.tmp, "wink_dup", "wd.pmx")
        pmxio.write_pmx(m, pmx_path)
        out = os.path.join(self.tmp, "wink_dup.vrm")
        pmx2vrm.convert(pmx_path, out)
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        ex = g["extensions"]["VRMC_vrm"]["expressions"]
        self.assertEqual(bind_names(g, ex["preset"]["blinkLeft"]["morphTargetBinds"]), [("ウィンク", 1.0)])
        self.assertEqual(bind_names(g, ex["preset"]["blinkRight"]["morphTargetBinds"]), [("ウィンク右", 1.0)])
        self.assertEqual(bind_names(g, ex["preset"]["surprised"]["morphTargetBinds"]), [("上", 0.7), ("びっくり_2", 1.0)])
        # 同名同偏移的两个关高光表情去重：add_extras 生成的组合仅引用 1 项，VRM 输出不重复绑定
        m_dup = copy.deepcopy(m)
        expressions.add_extras(m_dup, lambda *a: None)
        hl_mo = next(mo for mo in m_dup["morphs"] if mo["name"] == "hideHighlight")
        self.assertEqual(len(hl_mo["offsets"]), 1)
        hl_binds = ex["custom"]["hideHighlight"]["materialColorBinds"]
        self.assertEqual({b["type"] for b in hl_binds}, {"color", "shadeColor"})
        self.assertEqual(len(hl_binds), 2)

    def test_duplicate_morph_cross_panel_combos_and_wink_isolation(self):
        src = synth.build(os.path.join(self.tmp, "dup_panel"), "跨面板同名")
        m = pmxio.read_pmx(src)
        hv = 5 * 8
        left_vs = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] > 0]
        right_vs = [hv + k for k in range(8) if m["vertices"][hv + k]["pos"][0] < 0]
        m["morphs"].append({"name": "悲しむ", "name_en": "sad_brow", "panel": 1, "kind": 1, "offsets": [(hv + 0, (0.0, 0.02, 0.0))]})
        m["morphs"].append({"name": "悲しむ", "name_en": "sad_eye", "panel": 2, "kind": 1, "offsets": [(hv + 1, (0.0, -0.25, 0.0))]})
        m["morphs"].append({"name": "口角下げ", "name_en": "sad_mouth", "panel": 3, "kind": 1, "offsets": [(hv + 2, (0.0, -0.05, 0.0))]})
        sym = [(v, (0.0, 0.30, 0.0)) for v in left_vs[:2] + right_vs[:2]]
        real_left = [(v, (0.0, -0.08, 0.0)) for v in left_vs]
        m["morphs"].append({"name": "ウィンク", "name_en": "fake_wink", "panel": 1, "kind": 1, "offsets": sym})
        m["morphs"].append({"name": "ウィンク", "name_en": "real_wink", "panel": 2, "kind": 1, "offsets": real_left})
        pmx_path = os.path.join(self.tmp, "dup_panel", "dp.pmx")
        pmxio.write_pmx(m, pmx_path)
        out = os.path.join(self.tmp, "dup_panel.vrm")
        pmx2vrm.convert(pmx_path, out)
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        ex = g["extensions"]["VRMC_vrm"]["expressions"]["preset"]
        self.assertEqual(bind_names(g, ex["sad"]["morphTargetBinds"]), [("悲しむ", 1.0), ("悲しむ_2", 0.6), ("口角下げ", 0.5)])
        self.assertEqual(bind_names(g, ex["blinkLeft"]["morphTargetBinds"]), [("ウィンク_2", 1.0)])

    def test_pose_bone_morph_filtered_keeps_eye_and_accessory(self):
        src = synth.build(os.path.join(self.tmp, "pose_bm"), "调姿过滤", eyes=True)
        m = pmxio.read_pmx(src)
        bidx = {b["name"]: i for i, b in enumerate(m["bones"])}
        acc_i = len(m["bones"])
        head_i = bidx["頭"]
        acc_bone = copy.deepcopy(m["bones"][head_i])
        acc_bone.update(name="墨鏡", name_en="glasses", parent=head_i)
        m["bones"].append(acc_bone)
        for v in m["vertices"][5 * 8:5 * 8 + 4]:
            v.update(wbones=[acc_i], wtype=0, wweights=[])
        q = (0.0, 0.0, 0.2588, 0.9659)
        m["morphs"].append({"name": "T-Pose", "name_en": "T-Pose", "panel": 4, "kind": 2,
                            "offsets": [(bidx["左腕"], (0, 0, 0), q), (bidx["右腕"], (0, 0, 0), q)]})
        m["morphs"].append({"name": "ElbowBlend", "name_en": "ElbowBlend", "panel": 4, "kind": 2,
                            "offsets": [(bidx["左ひじ"], (0, 0, 0), q)]})
        m["morphs"].append({"name": "戴墨鏡", "name_en": "wear_glasses", "panel": 4, "kind": 2,
                            "offsets": [(acc_i, (0.0, -0.2, 0.0), (0, 0, 0, 1))]})
        pmx_path = os.path.join(self.tmp, "pose_bm", "pose.pmx")
        pmxio.write_pmx(m, pmx_path)
        out = os.path.join(self.tmp, "pose_bm.vrm")
        pmx2vrm.convert(pmx_path, out)
        self.assertValid(out)
        g, b = vrmio.read_glb(out)
        custom = g["extensions"]["VRMC_vrm"]["expressions"]["custom"]
        self.assertNotIn("T-Pose", custom)
        self.assertNotIn("ElbowBlend", custom)
        self.assertIn("寄り目", custom)
        self.assertIn("戴墨鏡", custom)
        self.assertEqual(len(morph_deltas(g, b, "戴墨鏡")), 4)

    def test_eyebrow_up_down_not_mapped_to_gaze_presets(self):
        """眉毛表情「上」「下」不得误映射到 VRM 视线预设 lookUp / lookDown（1.0 与 0.x 均如此）。"""
        src = synth.build(os.path.join(self.tmp, "brow_ud"), "眉上下", eyes=True)
        m = pmxio.read_pmx(src)
        hv = 5 * 8
        m["morphs"].append({"name": "上", "name_en": "brow_up", "panel": 1, "kind": 1,
                            "offsets": [(hv + 0, (0.0, 0.06, 0.0))]})
        m["morphs"].append({"name": "下", "name_en": "brow_down", "panel": 1, "kind": 1,
                            "offsets": [(hv + 1, (0.0, -0.06, 0.0))]})
        pmx_path = os.path.join(self.tmp, "brow_ud", "ud.pmx")
        pmxio.write_pmx(m, pmx_path)

        out1 = os.path.join(self.tmp, "brow_ud_1.vrm")
        pmx2vrm.convert(pmx_path, out1, spec="1.0", gaze=False)
        self.assertValid(out1)
        ex1 = vrmio.read_glb(out1)[0]["extensions"]["VRMC_vrm"]["expressions"]
        self.assertNotIn("lookUp", ex1["preset"])
        self.assertNotIn("lookDown", ex1["preset"])
        self.assertIn("上", ex1["custom"])
        self.assertIn("下", ex1["custom"])

        out0 = os.path.join(self.tmp, "brow_ud_0.vrm")
        pmx2vrm.convert(pmx_path, out0, spec="0.x", gaze=False)
        self.assertValid(out0)
        groups0 = vrmio.read_glb(out0)[0]["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"]
        presets0 = {gr["presetName"] for gr in groups0}
        self.assertNotIn("lookup", presets0)
        self.assertNotIn("lookdown", presets0)
        self.assertTrue({"上", "下"} <= {gr["name"] for gr in groups0})

    def test_pose_bone_morph_ignores_zero_offset_and_gaze_uses_custom_rules(self):
        human_b = {"leftUpperArm": 1, "head": 2}
        q = (0.0, 0.0, 0.2588, 0.9659)
        mo_with_zero = {"kind": 2, "panel": 4, "offsets": [(1, (0, 0, 0), q), (2, (0, 0, 0), (0, 0, 0, 1))]}
        mo_all_zero = {"kind": 2, "panel": 4, "offsets": [(1, (0, 0, 0), (0, 0, 0, 1))]}
        self.assertTrue(morphbake.is_pose_bone_morph(mo_with_zero, human_b))
        self.assertFalse(morphbake.is_pose_bone_morph(mo_all_zero, human_b))

        src = synth.build(os.path.join(self.tmp, "gaze_rule"), "视线规则", eyes=True)
        m = pmxio.read_pmx(src)
        m["morphs"].append({"name": "自定义左看", "name_en": "", "panel": 2, "kind": 1,
                            "offsets": [(5 * 8, (0.05, 0.0, 0.0))]})
        pmx_path = os.path.join(self.tmp, "gaze_rule", "gr.pmx")
        pmxio.write_pmx(m, pmx_path)
        rule_p = os.path.join(self.tmp, "gaze_rule", "rule.json")
        with open(rule_p, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "expressions": {"preset_1_0": {"自定义左看": "lookLeft"}}}, fh)
        out = os.path.join(self.tmp, "gaze_rule.vrm")
        pmx2vrm.convert(pmx_path, out, rules=rule_p)
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        ex = g["extensions"]["VRMC_vrm"]["expressions"]["preset"]
        self.assertEqual(bind_names(g, ex["lookLeft"]["morphTargetBinds"]), [("自定义左看", 1.0)])
        # lookLeft 已由自定义规则提供，不再额外烘焙 lookLeft morph target
        all_targets = [t for msh in g["meshes"] for t in (msh.get("extras") or {}).get("targetNames") or []]
        self.assertNotIn("lookLeft", all_targets)
        self.assertIn("lookRight", all_targets)


if __name__ == "__main__":
    unittest.main()
