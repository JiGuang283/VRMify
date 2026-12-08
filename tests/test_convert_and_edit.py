# -*- coding: utf-8 -*-
"""端到端 PMX → VRM 转换、元信息、确定性、多线程、贴图瘦身与 vrm_edit 后处理测试。"""
import copy
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import pmx2vrm, vrm_edit
from convert.vrmconv import textures
from formats import pmxio, vrmio
from tests import synth
from tests._helpers import ConvertBase, schema_validators_state


class SchemaValidatorTest(unittest.TestCase):
    """官方 VRM JSON Schema 校验器可用性：未装 jsonschema 时显式报 skip，绝不静默假绿。"""

    def test_schema_validators_loaded(self):
        vals, why = schema_validators_state()
        if vals is None:
            if os.environ.get("CI") or os.environ.get("VRMIFY_REQUIRE_SCHEMA") == "1":
                self.fail("CI / 严格模式下官方 VRM Schema 校验器不可用：%s" % why)
            self.skipTest(why or "未加载官方 VRM JSON Schema 校验器")
        self.assertTrue({"VRMC_vrm", "VRMC_springBone", "VRMC_materials_mtoon", "VRM"} <= set(vals))


class ConvertTest(ConvertBase):
    """PMX → VRM 1.0 / 0.x 核心端到端转换测试。"""

    def test_vrm1(self):
        out = self.convert("v1")
        s = self.assertValid(out)
        self.assertEqual(s["spec"], "1.0")
        self.assertEqual(s["springs"], 1)
        g, _ = vrmio.read_glb(out)
        ex = g["extensions"]["VRMC_vrm"]["expressions"]
        self.assertEqual(set(ex["preset"]), {"blink", "aa", "happy"})
        self.assertEqual(ex["preset"]["happy"]["extras"]["source"], "にこり")
        self.assertIn("笑い", ex["custom"])
        self.assertIn("照れ", ex["custom"])
        self.assertFalse({"faceRed", "faceBlue", "hideHighlight", "tongue"} & set(ex["custom"]))

    def test_vrm0_lowercase_presets(self):
        out = self.convert("v0", spec="0.x")
        self.assertValid(out)
        g, _ = vrmio.read_glb(out)
        groups = g["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"]
        presets = [gr["presetName"] for gr in groups]
        self.assertTrue(all(p == p.lower() for p in presets), presets)
        self.assertEqual(presets.count("joy"), 1)
        self.assertIn("blink", presets)
        for m in g["meshes"]:
            for pr in m["primitives"]:
                self.assertEqual(pr["extras"]["targetNames"], m["extras"]["targetNames"])
        g1, _ = vrmio.read_glb(self.convert("v1n"))
        self.assertTrue(all("extras" not in pr for m in g1["meshes"] for pr in m["primitives"]))

    def test_meta(self):
        meta = {
            "title": "T", "author": "me", "avatar_permission": "onlyAuthor",
            "commercial_usage": "corporation", "allow_redistribution": True,
            "modification": "allowModification", "credit_notation": "unnecessary", "bogus": 1,
        }
        out = self.convert("meta", meta=meta)
        self.assertValid(out)
        m = vrmio.read_glb(out)[0]["extensions"]["VRMC_vrm"]["meta"]
        self.assertEqual((m["name"], m["authors"], m["avatarPermission"], m["commercialUsage"]),
                         ("T", ["me"], "onlyAuthor", "corporation"))
        self.assertTrue(m["allowRedistribution"])
        self.assertEqual((m["modification"], m["creditNotation"]), ("allowModification", "unnecessary"))

        out0 = self.convert("meta0", spec="0.x", meta=meta)
        m0 = vrmio.read_glb(out0)[0]["extensions"]["VRM"]["meta"]
        self.assertEqual((m0["allowedUserName"], m0["commercialUssageName"]), ("OnlyAuthor", "Allow"))
        self.assertEqual((m0["licenseName"], m0["otherLicenseUrl"]), ("Other", ""))

        m0_def = vrmio.read_glb(self.convert("meta0d", spec="0.x"))[0]["extensions"]["VRM"]["meta"]
        self.assertEqual(m0_def["licenseName"], "Redistribution_Prohibited")
        m0_url = vrmio.read_glb(self.convert("meta0u", spec="0.x", meta={"license_url": "https://example.com/l"}))[0]["extensions"]["VRM"]["meta"]
        self.assertEqual((m0_url["licenseName"], m0_url["otherLicenseUrl"]), ("Other", "https://example.com/l"))

    def test_sideways_model_is_turned(self):
        m = pmxio.read_pmx(self.pmx)
        m["rigid_bodies"], m["joints"] = [], []
        front = os.path.join(self.tmp, "src", "front.pmx")
        pmxio.write_pmx(m, front)

        turn = lambda v: (-v[2], v[1], v[0])
        for v in m["vertices"]:
            v["pos"], v["normal"] = turn(v["pos"]), turn(v["normal"])
        for b in m["bones"]:
            b["pos"] = turn(b["pos"])
        for mo in m["morphs"]:
            if mo["kind"] == 1:
                mo["offsets"] = [(i, turn(o)) for i, o in mo["offsets"]]
        side = os.path.join(self.tmp, "src", "side.pmx")
        pmxio.write_pmx(m, side)
        a, b = os.path.join(self.tmp, "front.vrm"), os.path.join(self.tmp, "side.vrm")
        pmx2vrm.convert(front, a)
        pmx2vrm.convert(side, b)
        ga, gb = vrmio.read_glb(a)[0], vrmio.read_glb(b)[0]
        ha = ga["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"]["leftHand"]["node"]
        hb = gb["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"]["leftHand"]["node"]
        wa, wb = vrmio.node_world_matrices(ga)[ha], vrmio.node_world_matrices(gb)[hb]
        for k in range(3):
            self.assertAlmostEqual(vrmio.world_translation(wa)[k], vrmio.world_translation(wb)[k], places=3)

    def test_deterministic_and_multithread_identical(self):
        a, b = self.convert("det_a"), self.convert("det_b")
        with open(a, "rb") as fa, open(b, "rb") as fb:
            self.assertEqual(fa.read(), fb.read())

        runs = [{}]
        if textures.available():
            runs.append({"tex_max": 32, "tex_jpeg": True})
        for k, kw in enumerate(runs):
            t1, t4 = self.convert("thr1_%d" % k, threads=1, **kw), self.convert("thr4_%d" % k, threads=4, **kw)
            with open(t1, "rb") as fa, open(t4, "rb") as fb:
                self.assertEqual(fa.read(), fb.read(), kw)

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_texture_slimming(self):
        big = synth.build(os.path.join(self.tmp, "big"), tex_size=1024)
        plain, small = os.path.join(self.tmp, "tex_plain.vrm"), os.path.join(self.tmp, "tex_small.vrm")
        pmx2vrm.convert(big, plain)
        pmx2vrm.convert(big, small, tex_max=256, tex_jpeg=True)
        self.assertValid(small)
        self.assertLess(os.path.getsize(small), os.path.getsize(plain))
        g, _ = vrmio.read_glb(small)
        self.assertEqual(sorted(i["mimeType"] for i in g["images"]), ["image/jpeg", "image/png"])
        hair = [m for m in g["materials"] if m["name"] == "髪"][0]
        self.assertEqual(hair["alphaMode"], "MASK")


class EditTest(ConvertBase):
    """vrm_edit：VRM 1.0 / 0.x 标题、缩略图、表情重绑、强度、物理调整与还原幂等。"""

    def setUp(self):
        self.v1 = self.convert("e1")
        self.v0 = self.convert("e0", spec="0.x")
        thumb = os.path.join(self.tmp, "thumb.png")
        with open(thumb, "wb") as f:
            f.write(synth._png(32, 32, alpha=False))
        self.edits = {
            "title": "改名", "thumbnail": thumb,
            "expressions": {"happy": "笑い", "joy": "笑い", "blink": "", "aa": "まばたき"},
            "spring": {"stiffness": 2.0, "gravity": 0.2, "chains": {}},
        }

    @staticmethod
    def _read(p):
        with open(p, "rb") as f:
            return f.read()

    def test_apply_restore_1(self):
        orig = self._read(self.v1)
        info = vrm_edit.describe(self.v1)
        self.assertEqual(info["assign"]["happy"], "にこり")
        self.assertEqual(len(info["springs"]), 1)
        vrm_edit.apply(self.v1, self.edits)
        self.assertValid(self.v1)
        g, _ = vrmio.read_glb(self.v1)
        v = g["extensions"]["VRMC_vrm"]
        self.assertEqual(v["meta"]["name"], "改名")
        self.assertIsInstance(v["meta"]["thumbnailImage"], int)
        self.assertNotIn("blink", v["expressions"]["preset"])
        self.assertEqual(v["expressions"]["preset"]["happy"]["extras"]["source"], "笑い")
        self.assertIn("にこり", v["expressions"]["custom"])
        j = g["extensions"]["VRMC_springBone"]["springs"][0]["joints"][0]
        base = info["springs"][0]["joints"][0]
        self.assertAlmostEqual(j["stiffness"], round(base["stiffness"] * 2, 4))
        self.assertAlmostEqual(j["gravityPower"], round(base["gravityPower"] + 0.2, 4))

        once = self._read(self.v1)
        vrm_edit.apply(self.v1, self.edits)
        self.assertEqual(self._read(self.v1), once)
        self.assertEqual(vrm_edit.describe(self.v1)["assign"], info["assign"])

        vrm_edit.apply(self.v1, {})
        g0, _ = vrmio.read_glb(self.v1)
        self.assertNotIn("extras", g0)
        self.assertEqual(len(self._read(self.v1)), len(orig))

    def test_intensity_vrm1_and_vrm0(self):
        def happy():
            g, _ = vrmio.read_glb(self.v1)
            return [b["weight"] for b in g["extensions"]["VRMC_vrm"]["expressions"]["preset"]["happy"]["morphTargetBinds"]]

        orig = happy()
        vrm_edit.apply(self.v1, {"intensity": {"happy": 0.5}})
        self.assertValid(self.v1)
        self.assertEqual(happy(), [round(w * 0.5, 4) for w in orig])
        vrm_edit.apply(self.v1, {"intensity": {"happy": 2.0}})
        self.assertEqual(happy(), [min(1.0, w * 2) for w in orig])
        vrm_edit.apply(self.v1, {"intensity": {"happy": 1.0}})
        self.assertEqual(happy(), orig)
        self.assertNotIn("extras", vrmio.read_glb(self.v1)[0])

        vrm_edit.apply(self.v0, {"intensity": {"joy": 0.5}})
        self.assertValid(self.v0)
        g0, _ = vrmio.read_glb(self.v0)
        joy = [gr for gr in g0["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"] if gr["presetName"] == "joy"]
        self.assertEqual([b["weight"] for b in joy[0]["binds"]], [50.0])
        vrm_edit.apply(self.v0, {})

    def test_chain_off(self):
        info = vrm_edit.describe(self.v1)
        key = info["springs"][0]["key"]
        vrm_edit.apply(self.v1, {"spring": {"chains": {key: {"off": True}}}})
        self.assertValid(self.v1)
        g, _ = vrmio.read_glb(self.v1)
        self.assertNotIn("VRMC_springBone", g["extensions"])
        self.assertNotIn("VRMC_springBone", g["extensionsUsed"])
        vrm_edit.apply(self.v1, {})
        self.assertIn("VRMC_springBone", vrmio.read_glb(self.v1)[0]["extensions"])

    def test_apply_restore_0_and_spring_0x(self):
        orig = vrmio.read_glb(self.v0)
        vrm_edit.apply(self.v0, self.edits)
        self.assertValid(self.v0)
        g, _ = vrmio.read_glb(self.v0)
        v = g["extensions"]["VRM"]
        self.assertEqual(v["meta"]["title"], "改名")
        self.assertIsInstance(v["meta"]["texture"], int)
        by = {gr["presetName"]: gr["name"] for gr in v["blendShapeMaster"]["blendShapeGroups"]}
        self.assertEqual(by["joy"], "笑い")
        self.assertNotIn("blink", by)
        vrm_edit.apply(self.v0, {})
        self.assertEqual(vrmio.read_glb(self.v0), orig)

        info = vrm_edit.describe(self.v0)
        self.assertEqual(info["spec"], "0.x")
        c = info["springs"][0]
        grp = vrmio.read_glb(self.v0)[0]["extensions"]["VRM"]["secondaryAnimation"]["boneGroups"][0]
        self.assertEqual(c["joints"][0]["node"], grp["bones"][0])
        self.assertGreaterEqual(len(c["joints"]), 2)
        self.assertEqual(c["joints"][0]["stiffness"], grp["stiffiness"])

        vrm_edit.apply(self.v0, {"spring": {"stiffness": 2.0, "drag": 0.5, "gravity": 0.2, "chains": {}}})
        self.assertValid(self.v0)
        new = vrmio.read_glb(self.v0)[0]["extensions"]["VRM"]["secondaryAnimation"]["boneGroups"][0]
        self.assertAlmostEqual(new["stiffiness"], round(grp["stiffiness"] * 2, 4))
        self.assertAlmostEqual(new["dragForce"], round(grp["dragForce"] * 0.5, 4))
        self.assertAlmostEqual(new["gravityPower"], round(grp["gravityPower"] + 0.2, 4))
        self.assertNotIn("stiffness", new)

        vrm_edit.apply(self.v0, {"spring": {"chains": {c["key"]: {"off": True}}}})
        self.assertValid(self.v0)
        self.assertEqual(vrmio.read_glb(self.v0)[0]["extensions"]["VRM"]["secondaryAnimation"]["boneGroups"], [])
        vrm_edit.apply(self.v0, {})
        self.assertEqual(vrmio.read_glb(self.v0), orig)

    def test_spring_0x_old_baseline(self):
        g, _ = vrmio.read_glb(self.v0)
        orig = copy.deepcopy(g["extensions"]["VRM"]["secondaryAnimation"])
        vrm_edit.apply(self.v0, {"title": "x"})
        g, b = vrmio.read_glb(self.v0)
        del g["extras"]["vrmconv_base"]["secondary"]
        vrmio.write_glb(g, b, self.v0)
        vrm_edit.apply(self.v0, {"spring": {"stiffness": 2.0}})
        vrm_edit.apply(self.v0, {})
        self.assertEqual(vrmio.read_glb(self.v0)[0]["extensions"]["VRM"]["secondaryAnimation"], orig)

    def test_is_empty(self):
        self.assertTrue(vrm_edit.is_empty({}))
        self.assertTrue(vrm_edit.is_empty({"spring": {"stiffness": 1.0, "chains": {"a": {}}}, "title": ""}))
        self.assertFalse(vrm_edit.is_empty({"spring": {"chains": {"a": {"off": True}}}}))

    def test_read_glb_json_matches_read_glb_without_reading_bin(self):
        g_full, _ = vrmio.read_glb(self.v1)
        g_fast = vrmio.read_glb_json(self.v1)
        self.assertEqual(g_fast, g_full)
        bad = os.path.join(self.tmp, "bad.glb")
        with open(bad, "wb") as f:
            f.write(b"NOT_GLB")
        with self.assertRaises(ValueError):
            vrmio.read_glb_json(bad)
        # 构造不含 JSON chunk 的最小 GLB（仅含 4 字节 BIN chunk）
        import struct
        no_json = os.path.join(self.tmp, "no_json.glb")
        with open(no_json, "wb") as f:
            f.write(struct.pack("<IIIII", vrmio.GLB_MAGIC, 2, 24, 4, vrmio.CHUNK_BIN) + b"\x00\x00\x00\x00")
        with self.assertRaises(ValueError):
            vrmio.read_glb_json(no_json)


if __name__ == "__main__":
    unittest.main()
