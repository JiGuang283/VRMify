# -*- coding: utf-8 -*-
"""骨骼与姿态单元测试：humanoid 映射、付与合并与拆权重、T-pose 手指拇指、剪枝与自检。"""
import copy
import math
import os
import sys
import unittest
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import pmx2vrm
from convert.vrmconv import checks, humanoid, mesh, skeleton
from formats import pmxio, vrmio
from tests import synth
from tests._helpers import ConvertBase, bone_weights, node_world_pos


def _grant_bone(name, parent, pos, grant=None):
    return {
        "name": name, "parent": parent, "pos": pos,
        "inherit_rot": (grant, 1.0) if grant is not None else None,
        "inherit_mov": None,
    }


class BoneNameMappingTest(unittest.TestCase):
    """英文 / MMD / Unity 骨骼命名识别与优先级。"""

    def test_conventions(self):
        cases = {
            "Character1_Hips": ("slot", "hips"), "Character1_Spine1": ("slot", "chest"),
            "Character1_LeftUpLeg": ("slot", "leftUpperLeg"), "Character1_LeftLeg": ("slot", "leftLowerLeg"),
            "Chr_RightForeArm": ("slot", "rightLowerArm"), "mixamorig:LeftHand": ("slot", "leftHand"),
            "J_Bip_C_UpperChest": ("slot", "upperChest"), "J_Bip_L_UpperArm": ("slot", "leftUpperArm"),
            "thigh.L": ("slot", "leftUpperLeg"), "Bip001 R Calf": ("slot", "rightLowerLeg"),
            "Bip001 Pelvis": ("slot", "hips"), "Eye_R": ("slot", "rightEye"),
            "Character1_LeftHandThumb1": ("finger", ("left", "Thumb", 0)),
            "Character1_RightHandIndex3": ("finger", ("right", "Index", 3)),
        }
        for name, want in cases.items():
            self.assertEqual(humanoid._en_bone(name), want, name)

    def test_not_humanoid(self):
        for name in (
            "J_L_HairTail_00", "skirt_L_01", "Pai_L", "J_Mune_root_00", "Root", "H02_L",
            "Character1_RightHandPinky4", "J_L_Sode_A00",
        ):
            self.assertIsNone(humanoid._en_bone(name), name)

    def test_leg_without_upleg(self):
        names = ["Hips", "Spine", "Leg_L", "Knee_L", "Foot_L"]
        human = humanoid._map_humanoid([{"name": n, "name_en": n} for n in names], True, {})
        self.assertEqual(human.get("leftUpperLeg"), 2)
        self.assertEqual(human.get("leftLowerLeg"), 3)

    def test_unity_finger_names(self):
        self.assertEqual(humanoid._en_bone("Index Proximal.L"), ("finger", ("left", "Index", 1)))
        self.assertEqual(humanoid._en_bone("Little Distal.R"), ("finger", ("right", "Little", 3)))
        self.assertEqual(humanoid._en_bone("Thumb Proximal.L"), ("finger", ("left", "Thumb", 0)))
        self.assertEqual(humanoid._en_bone("Thumb Intermediate.L"), ("finger", ("left", "Thumb", 1)))
        self.assertEqual(humanoid._en_bone("J_Bip_L_ThumbProximal", True), ("finger", ("left", "Thumb", 1)))
        self.assertEqual(humanoid._en_bone("J_Bip_L_ThumbMetacarpal", True), ("finger", ("left", "Thumb", 0)))
        names = ["Hips", "Spine", "Chest", "Neck", "Head", "Upper_arm.L", "Lower_arm.L", "Hand.L"] + [
            "%s %s.L" % (f, s)
            for f in ("Thumb", "Index", "Middle", "Ring", "Little")
            for s in ("Proximal", "Intermediate", "Distal")
        ]
        human = humanoid._map_humanoid([{"name": n, "name_en": n} for n in names], True, {})
        self.assertEqual(names[human["leftThumbMetacarpal"]], "Thumb Proximal.L")
        self.assertEqual(names[human["leftThumbDistal"]], "Thumb Distal.L")
        self.assertEqual(names[human["leftIndexProximal"]], "Index Proximal.L")
        self.assertEqual(names[human["leftLittleDistal"]], "Little Distal.L")

    def test_mmd_names_win_over_english_and_earlier_name_en(self):
        bones = [{"name": "下半身", "name_en": ""}, {"name": "Hips", "name_en": ""}]
        self.assertEqual(humanoid._map_humanoid(bones, True, {})["hips"], 0)

        ctrl_bones = [
            {"name": "左肩調整", "name_en": "L_Shoulder"}, {"name": "上半身3", "name_en": ""},
            {"name": "左肩", "name_en": "L_Shoulder"}, {"name": "右肩調整", "name_en": "R_Shoulder"},
        ]
        human = humanoid._map_humanoid(ctrl_bones, True, {})
        self.assertEqual(human["leftShoulder"], 2)
        self.assertEqual(human["rightShoulder"], 3)

    def test_ue_xps_clavicle_hip_spine_and_common_ancestor_hips(self):
        """UE/XPS 命名：L_Clavicle+L_Shoulder 拆成肩+上臂、L_Hip 判大腿、无 Spine 的 Spine1..N 与公共祖先 hips。"""
        bones = [
            {"name": "センター", "name_en": "", "parent": -1},      # 0: 腿与脊椎公共祖先 → hips
            {"name": "Spine1", "name_en": "", "parent": 0},         # 1 → spine
            {"name": "Spine2", "name_en": "", "parent": 1},         # 2
            {"name": "Spine3", "name_en": "", "parent": 2},         # 3 → chest (len=4 -> idx 2)
            {"name": "Spine4", "name_en": "", "parent": 3},         # 4 → upperChest
            {"name": "Neck", "name_en": "", "parent": 4},           # 5
            {"name": "Head", "name_en": "", "parent": 5},           # 6
            {"name": "L_Clavicle", "name_en": "", "parent": 4},     # 7 → leftShoulder
            {"name": "L_Shoulder", "name_en": "", "parent": 7},     # 8 → leftUpperArm
            {"name": "R_Clavicle", "name_en": "", "parent": 4},     # 9 → rightShoulder
            {"name": "R_Shoulder", "name_en": "", "parent": 9},     # 10 → rightUpperArm
            {"name": "L_Hip", "name_en": "", "parent": 0},          # 11 → leftUpperLeg
            {"name": "R_Hip", "name_en": "", "parent": 0},          # 12 → rightUpperLeg
        ]
        human = humanoid._map_humanoid(bones, True, {})
        self.assertEqual(human.get("hips"), 0)
        self.assertEqual(human.get("spine"), 1)
        self.assertEqual(human.get("chest"), 3)
        self.assertEqual(human.get("upperChest"), 4)
        self.assertEqual(human.get("leftShoulder"), 7)
        self.assertEqual(human.get("leftUpperArm"), 8)
        self.assertEqual(human.get("rightShoulder"), 9)
        self.assertEqual(human.get("rightUpperArm"), 10)
        self.assertEqual(human.get("leftUpperLeg"), 11)
        self.assertEqual(human.get("rightUpperLeg"), 12)

        # 两节 Spine1 + Spine2（无 Spine）→ spine=Spine1, chest=Spine2, 无 upperChest
        two_spine = [
            {"name": "Hips", "name_en": "", "parent": -1},
            {"name": "Spine1", "name_en": "", "parent": 0},
            {"name": "Spine2", "name_en": "", "parent": 1},
        ]
        h2 = humanoid._map_humanoid(two_spine, True, {})
        self.assertEqual(h2.get("spine"), 1)
        self.assertEqual(h2.get("chest"), 2)
        self.assertNotIn("upperChest", h2)


class PartialAppendAndChecksTest(unittest.TestCase):
    """按比例跟随关节的付与骨拆权重，以及骨骼自检告警。"""

    def rig(self, rate=0.5, physics=False):
        bones = [
            _grant_bone("下半身", -1, (0, 11, 0)), _grant_bone("左足", 0, (1, 10, 0)),
            _grant_bone("左ひざ", 1, (1, 6, 0)), _grant_bone("左足首", 2, (1, 1, 0)),
            _grant_bone("左ひざ補助", 1, (1, 6, -0.5)),
        ]
        bones[4]["inherit_rot"] = (2, rate)
        bs = SimpleNamespace(
            parents=[-1, 0, 1, 2, 1], alias={},
            human_b={"hips": 0, "leftUpperLeg": 1, "leftLowerLeg": 2, "leftFoot": 3},
        )
        rbs = [{"bone": 4, "mode": 1}] if physics else []
        weights = [[(4, 1.0)]] * 30 + [[(4, 0.6), (1, 0.4)]] * 10 + [[(2, 1.0)]]
        return bones, bs, rbs, weights

    def test_split_partial(self):
        bones, bs, rbs, w = self.rig()
        out = skeleton.split_partial(bones, bs, w, rbs, lambda *a: None)
        self.assertEqual(sorted(out[0]), [(2, 0.5), (4, 0.5)])
        self.assertEqual(sorted((b, round(x, 6)) for b, x in out[30]), [(1, 0.4), (2, 0.3), (4, 0.3)])
        self.assertEqual(out[40], [(2, 1.0)])

        bones, bs, rbs, w = self.rig(physics=True)
        self.assertIs(skeleton.split_partial(bones, bs, w, rbs, lambda *a: None), w)
        bones, bs, rbs, w = self.rig(rate=-0.5)
        self.assertIs(skeleton.split_partial(bones, bs, w, rbs, lambda *a: None), w)
        bones, bs, rbs, w = self.rig(rate=1.0)
        self.assertEqual(skeleton.split_partial(bones, bs, w, rbs, lambda *a: None)[0], [(2, 1.0)])
        bones[4]["pos"] = (1, 6, -6)
        self.assertIs(skeleton.split_partial(bones, bs, w, rbs, lambda *a: None), w)

    def test_follow_check(self):
        bones, bs, rbs, w = self.rig()
        found = checks.follow(bones, bs, w, w)
        self.assertEqual([(c, b, h) for c, b, h, _, _ in found], [(40, 4, "leftLowerLeg")])
        self.assertAlmostEqual(found[0][3], 0.5 * (30 + 0.6 * 10) / 40)
        self.assertEqual(found[0][4], 0.0)
        out = skeleton.split_partial(bones, bs, w, rbs, lambda *a: None)
        self.assertEqual(checks.follow(bones, bs, w, out), [])

    def test_odd_bones_check(self):
        vpos = [(x * 0.1, y * 0.5, 0.0) for x in range(-30, 31) for y in range(0, 41)]
        bpos = [(0, 10, 0), (0, 14, 0), (1, 15, 0), (-1, 15, 0), (2.5, 15, 0), (-8, 15, 0), (2.9, 1, 0)]
        human = {
            "hips": 0, "spine": 1, "leftShoulder": 2, "rightShoulder": 3,
            "leftUpperArm": 4, "rightUpperArm": 5, "leftLowerArm": 6,
        }
        found = checks.odd_bones(SimpleNamespace(human_b=human), bpos, vpos)
        self.assertEqual([(h, why) for h, _, why, _ in found], [("rightUpperArm", "far"), ("leftLowerArm", "seg")])
        bpos[2] = (-9.7, 16, 0)
        found = checks.odd_bones(SimpleNamespace(human_b=human), bpos, vpos)
        self.assertEqual(found[0][:3], ("leftShoulder", 2, "side"))


class LegAndAppendAliasTest(ConvertBase):
    """D 骨合并、脚趾选骨、左右镜像权重不对称、眼骨付与代理保留。"""

    def leg(self, ankle_d_offset):
        b = _grant_bone
        return [
            b("腰", -1, (0, 10, 0)), b("左足", 0, (1, 10, 0)), b("左ひざ", 1, (1, 6, 0)), b("左足首", 2, (1, 1, 0)),
            b("左足D", 0, (1, 10, 0), 1), b("左ひざD", 4, (1, 6, 0), 2), b("左足首D", 5, (1, 1, ankle_d_offset), 3),
            b("左足先EX", 6, (1, 0.3, -0.8)), b("左つま先", 3, (1, 0.2, -1.2)),
            b("両目", 0, (0, 15, -1)), b("左目", 0, (0.3, 15, -0.2), 9),
        ]

    def test_append_aliases(self):
        for off, merged in ((0.0, True), (0.3, True), (2.0, True), (3.0, False)):
            bones = self.leg(off)
            alias = humanoid._append_aliases(bones, humanoid._clean_parents(bones), eps=0.01)
            self.assertEqual(alias.get(4), 1)
            self.assertEqual(alias.get(5), 2)
            self.assertEqual(alias.get(6), 3 if merged else None, off)
            self.assertNotIn(10, alias)

    def test_thigh_d_beside_parent_and_same_chain(self):
        b = _grant_bone
        bones = [
            b("下半身", -1, (0, 11, 0)), b("腰キャンセル左", 0, (1.1, 10, -0.4)),
            b("左足", 1, (1, 10, 0)), b("左ひざ", 2, (1, 6, 0)), b("左足D", 1, (1.1, 10, -0.4), 2),
        ]
        alias = humanoid._append_aliases(bones, humanoid._clean_parents(bones), eps=0.01)
        self.assertEqual(alias.get(4), 2)

        bones2 = [
            b("全ての親", -1, (0, 0, 0)), b("下半身", 0, (0, 11, 0)), b("腰キャンセル左", 1, (1, 10, 0)),
            b("左足", 2, (1, 10, 0)), b("左ひざ", 3, (1, 6, 0)), b("左足D", 1, (1.1, 10, -0.4), 3),
            b("剣", 0, (1.3, 10, -0.4), 3),
        ]
        bones2[2]["inherit_rot"] = (1, -1.0)
        alias2 = humanoid._append_aliases(bones2, humanoid._clean_parents(bones2), eps=0.01)
        self.assertEqual(alias2.get(5), 3)
        self.assertNotIn(6, alias2)

    def test_toes_pick(self):
        bones = self.leg(0.3)
        alias = humanoid._append_aliases(bones, humanoid._clean_parents(bones), eps=0.01)
        human = {"leftToes": 8}
        humanoid._pick_toes(bones, human, alias, set())
        self.assertEqual(human["leftToes"], 7)

        no_ex = [dict(b, name="左足先" if b["name"] == "左足先EX" else b["name"]) for b in bones]
        human = {"leftToes": 8}
        humanoid._pick_toes(no_ex, human, alias, set())
        self.assertEqual(human["leftToes"], 8)
        humanoid._pick_toes(no_ex, human, alias, {8})
        self.assertNotIn("leftToes", human)

    def test_mirror_mismatch(self):
        human = {"leftUpperLeg": 1, "rightUpperLeg": 2, "leftLowerLeg": 3, "rightLowerLeg": 4}
        verts, weights = [], []
        for k in range(30):
            verts += [{"pos": (-1.0, 1.0 + k * 0.01, 0.0)}, {"pos": (1.0, 1.0 + k * 0.01, 0.0)}]
            weights += [[(2, 0.8), (4, 0.1)], [(3, 0.8), (1, 0.1)]]
        for k in range(30):
            verts += [{"pos": (-2.0, 1.0 + k * 0.01, 0.0)}, {"pos": (2.0, 1.0 + k * 0.01, 0.0)}]
            weights += [[(4, 1.0)], [(3, 1.0)]]
        self.assertEqual(mesh.mirror_mismatches(verts, weights, weights, human), [(30, 2, "UpperLeg", 3, "LowerLeg")])
        self.assertEqual(mesh.mirror_mismatches(verts[60:], weights[60:], weights[60:], human), [])

    def test_alias_preserves_eye_humanoid_slot(self):
        """左目/右目 100% 付与到 左目lim/右目lim 时保留眼骨槽位并生成视线表情；同时指同一骨（両目）时拒绝传递。"""
        b = _grant_bone
        bones = [
            b("頭", -1, (0, 15, 0)),
            b("左目lim", 0, (0.3, 15, -0.2)),
            b("右目lim", 0, (-0.3, 15, -0.2)),
            b("左目", 0, (0.3, 15, -0.2), 1),
            b("右目", 0, (-0.3, 15, -0.2), 2),
        ]
        alias = humanoid._append_aliases(bones, humanoid._clean_parents(bones), eps=0.01)
        self.assertEqual(alias, {3: 1, 4: 2})
        hm = humanoid._map_humanoid(bones, True, alias)
        self.assertEqual(hm.get("leftEye"), 1)
        self.assertEqual(hm.get("rightEye"), 2)

        bad_bones = [
            b("頭", -1, (0, 15, 0)),
            b("両目", 0, (0, 15, -0.2)),
            b("左目", 0, (0, 15, -0.2), 1),
            b("右目", 0, (0, 15, -0.2), 1),
        ]
        bad_alias = humanoid._append_aliases(bad_bones, humanoid._clean_parents(bad_bones), eps=0.01)
        bad_hm = humanoid._map_humanoid(bad_bones, True, bad_alias)
        self.assertNotIn("leftEye", bad_hm)
        self.assertNotIn("rightEye", bad_hm)

        src = synth.build(os.path.join(self.tmp, "eyelim"), "眼代理", eyes=True)
        m = pmxio.read_pmx(src)
        head = next(i for i, x in enumerate(m["bones"]) if x["name"] == "頭")
        for side in ("左", "右"):
            ei = next(i for i, x in enumerate(m["bones"]) if x["name"] == side + "目")
            lim_i = len(m["bones"])
            lim = copy.deepcopy(m["bones"][ei])
            lim.update(name=side + "目lim", name_en="", parent=head, inherit_rot=None, inherit_mov=None)
            m["bones"].append(lim)
            m["bones"][ei]["flag"] |= 0x0100
            m["bones"][ei]["inherit_rot"] = (lim_i, 1.0)
        pmx_path = os.path.join(self.tmp, "eyelim", "lim.pmx")
        pmxio.write_pmx(m, pmx_path)
        out = os.path.join(self.tmp, "eyelim.vrm")
        pmx2vrm.convert(pmx_path, out)
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        hb = g["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"]
        self.assertEqual(g["nodes"][hb["leftEye"]["node"]]["name"], "左目lim")
        self.assertEqual(g["nodes"][hb["rightEye"]["node"]]["name"], "右目lim")
        ex = g["extensions"]["VRMC_vrm"]["expressions"]["preset"]
        for k in ("lookUp", "lookDown", "lookLeft", "lookRight"):
            self.assertIn(k, ex)

    def test_coincident_arm_control_chain_preserves_humanoid(self):
        """E2：同位 FK/IK 控制骨驱动映射人形臂骨时，人形骨不被反吞，保持正确槽位与 T-pose。"""
        b = _grant_bone
        for side, sign in (("左", 1), ("右", -1)):
            bones = [
                b("上半身", -1, (0, 12, 0)),
                b(side + "肩", 0, (sign, 15, 0)),
                b(side + "腕f", 1, (2 * sign, 15, 0)),
                b(side + "ひじf", 2, (4 * sign, 13, 0)),
                b(side + "腕", 1, (2 * sign, 15, 0), 2),
                b(side + "ひじ", 4, (4 * sign, 13, 0), 3),
                b(side + "手首", 5, (6 * sign, 11, 0)),
            ]
            bs = skeleton.prepare_bones(bones, True, lambda *a: None, {4, 5, 6})
            prefix = "left" if sign == 1 else "right"
            self.assertEqual(bs.human_b[prefix + "UpperArm"], 4)
            self.assertEqual(bs.human_b[prefix + "LowerArm"], 5)
            self.assertNotIn(4, bs.alias)
            self.assertNotIn(5, bs.alias)
            _, positions, _, _, _ = skeleton.apply_tpose([], bones, bs, [], True, lambda *a: None)
            for i in (4, 5, 6):
                self.assertAlmostEqual(positions[i][1], 15.0)

        # 英文人形骨同样受保护
        en_bones = [
            b("Spine", -1, (0, 12, 0)),
            b("LeftArm_FK", 0, (2, 15, 0)),
            b("LeftArm", 0, (2, 15, 0), 1),
        ]
        bs_en = skeleton.prepare_bones(en_bones, True, lambda *a: None, {2})
        self.assertEqual(bs_en.human_b.get("leftUpperArm"), 2)
        self.assertNotIn(2, bs_en.alias)

    def test_default_json_extra_en_limb_and_eye_aliases(self):
        """default.json 补充的 armupper/legfoot 与 EyeBallRoot_Lf/Rt_Joint 在 name 和 name_en 下均可命中。"""
        b = _grant_bone
        bones = [
            b("Hips", -1, (0, 10, 0)),
            b("L_ArmUpper", 0, (1, 14, 0)),
            b("L_ArmLower", 1, (2, 14, 0)),
            b("R_LegUpper", 0, (-1, 9, 0)),
            b("R_LegLower", 3, (-1, 5, 0)),
            b("R_LegFoot", 4, (-1, 1, 0)),
            b("EyeBallRoot_Lf_Joint", 0, (0.3, 16, -0.2)),
            dict(b("右眼球", 0, (-0.3, 16, -0.2)), name_en="EyeBallRoot_Rt_Joint"),
        ]
        hm = humanoid._map_humanoid(bones, True, {})
        self.assertEqual(hm.get("leftUpperArm"), 1)
        self.assertEqual(hm.get("leftLowerArm"), 2)
        self.assertEqual(hm.get("rightUpperLeg"), 3)
        self.assertEqual(hm.get("rightLowerLeg"), 4)
        self.assertEqual(hm.get("rightFoot"), 5)
        self.assertEqual(hm.get("leftEye"), 6)
        self.assertEqual(hm.get("rightEye"), 7)

    def test_cascade_partial_grants(self):
        """E3a：串联辅助骨逐层正付与同一关节（0.5 + 0.5 → 1.0）累加分配；异源/物理/超 1.0/平移付与安全回退。"""
        b = _grant_bone
        def rig(p_rate=0.5, c_rate=0.5):
            bones = [
                b("下半身", -1, (0, 10, 0)),
                b("左足", 0, (1, 10, 0)),
                b("左ひざ", 1, (1, 6, 0)),
                b("左足首", 2, (1, 1, 0)),
                dict(b("左ひざ補助", 1, (1, 6, -0.3)), inherit_rot=(2, p_rate)),
                dict(b("左すね補助", 4, (1, 5.5, -0.3)), inherit_rot=(2, c_rate)),
            ]
            bs = SimpleNamespace(parents=[-1, 0, 1, 2, 1, 4], alias={},
                                 human_b={"hips": 0, "leftUpperLeg": 1, "leftLowerLeg": 2, "leftFoot": 3},
                                 ik_follow={})
            return bones, bs, [], [[(5, 1.0)], [(4, 1.0)], [(2, 1.0)]]

        bones, bs, rbs, w = rig()
        out = skeleton.split_partial(bones, bs, w, rbs, lambda *_: None)
        self.assertEqual(out[0], [(2, 1.0)])
        self.assertEqual(dict(out[1]), {2: 0.5, 4: 0.5})

        for reason in ("other_source", "physics", "over_one", "movement"):
            bones, bs, rbs, w = rig()
            if reason == "other_source":
                bones[4]["inherit_rot"] = (3, 0.5)
            elif reason == "physics":
                rbs = [{"bone": 4, "mode": 1}]
            elif reason == "over_one":
                bones[4]["inherit_rot"] = (2, 0.8)
            elif reason == "movement":
                bones[4]["inherit_mov"] = (2, 0.5)
            out = skeleton.split_partial(bones, bs, w, rbs, lambda *_: None)
            self.assertEqual(dict(out[0]), {2: 0.5, 5: 0.5}, reason)

    def test_attach_full_knee_grants(self):
        """E3b：累计 100% 且下游带物理的膝部辅助骨改挂膝盖，严格门控拒绝非满额/偏远/无物理/人形子骨等情况。"""
        def fixture():
            bones = [
                {"name": n, "pos": p, "parent": par, "inherit_rot": None, "inherit_mov": None}
                for n, par, p in (
                    ("下半身", -1, (0, 1.0, 0)),
                    ("左足", 0, (0.1, 1.0, 0)),
                    ("左ひざ", 1, (0.1, 0.6, 0)),
                    ("左足首", 2, (0.1, 0.1, 0)),
                    ("左ひざD", 1, (0.1, 0.6, 0)),
                    ("左ひざD1", 1, (0.1, 0.62, 0)),
                    ("左ひざD2", 5, (0.1, 0.59, 0)),
                    ("shoe_ribbon", 6, (0.1, 0.15, 0)),
                    ("kneecap", 5, (0.1, 0.63, 0)),
                )
            ]
            bones[4]["inherit_rot"] = (2, 1.0)
            bones[5]["inherit_rot"] = (4, 0.55)
            bones[6]["inherit_rot"] = (4, 0.45)
            parents = [b["parent"] for b in bones]
            order, remap = humanoid._topo_bones(parents)
            bs = SimpleNamespace(
                parents=parents, alias={4: 2},
                human_b={"hips": 0, "leftUpperLeg": 1, "leftLowerLeg": 2, "leftFoot": 3},
                order=order, remap=remap, ik_follow={},
            )
            return bones, bs, {5, 6, 7, 8}, [{"bone": 7, "mode": 1}]

        bones, bs, weighted, rbs = fixture()
        logs = []
        changed = skeleton.attach_full_knee_grants(bones, bs, weighted, rbs, logs.append)
        self.assertEqual(changed, {6: 2})
        self.assertEqual(bs.parents[6], 2)
        self.assertEqual(bs.parents[5], 1)
        self.assertEqual(bs.parents[7], 6)
        self.assertTrue(logs)

        for case in ("sum", "distant", "translation", "physical_self", "no_physics", "wrong_target", "humanoid_child", "unweighted"):
            bones, bs, weighted, rbs = fixture()
            if case == "sum":
                bones[6]["inherit_rot"] = (4, 0.35)
            elif case == "distant":
                bones[6]["pos"] = (0.1, 0.3, 0)
            elif case == "translation":
                bones[5]["inherit_mov"] = (2, 0.55)
            elif case == "physical_self":
                rbs.append({"bone": 6, "mode": 1})
            elif case == "no_physics":
                rbs = []
            elif case == "wrong_target":
                bones[5]["inherit_rot"] = (3, 0.55)
                bones[6]["inherit_rot"] = (3, 0.45)
            elif case == "humanoid_child":
                bs.parents[3] = 6
            elif case == "unweighted":
                weighted.remove(6)
            self.assertEqual(skeleton.attach_full_knee_grants(bones, bs, weighted, rbs, lambda *_: None), {}, case)

    def test_waist_skirt_reparent_and_weight_remap(self):
        """E4a：hips 祖先上的「腰」控制骨将其裙摆子骨改挂 hips，并将蒙皮权重迁到 hips。"""
        b = _grant_bone
        bones = [
            b("全ての親", -1, (0, 0, 0)),
            b("腰", 0, (0, 10, 0)),
            b("裙子含胯", 1, (0, 9.8, 0)),
            b("下半身", 2, (0, 9.5, 0)),
            b("上半身", 1, (0, 11, 0)),
            b("スカート前1", 1, (0, 9.2, -0.5)),
            b("アクセサリ", 1, (0, 9.8, 0.5)),
        ]
        bs = skeleton.prepare_bones(bones, True, lambda *_: None, weighted={1, 3, 5})
        self.assertEqual(bs.parents[5], 3)    # 裙摆改挂 hips
        self.assertEqual(bs.parents[6], 1)    # 非裙摆不动
        self.assertEqual(bs.parents[2], 1)    # 祖先含 hips 人形骨的裙名骨不误改挂

        w = [[(1, 0.6), (3, 0.4)], [(1, 1.0)], [(5, 1.0)]]
        logs = []
        w2 = skeleton.remap_waist_weights(bones, bs, w, logs.append)
        self.assertEqual(w2[0], [(3, 1.0)])
        self.assertEqual(w2[1], [(3, 1.0)])
        self.assertEqual(w2[2], [(5, 1.0)])
        self.assertEqual(w[0], [(1, 0.6), (3, 0.4)])   # 不原地篡改调用方权重列表
        self.assertTrue(logs)

    def test_weighted_foot_ik_alias_and_limb_ik_helpers(self):
        """E4b/E4c：带权重脚踝重合 2-link 足部 IK 并入 Foot；同轴单节肢体跟随 IK 改为层级跟随并供 split_partial 识别。"""
        b = _grant_bone
        bones = [
            b("下半身", -1, (0, 10, 0)),
            b("左足", 0, (1, 10, 0)),
            b("左ひざ", 1, (1, 6, 0)),
            b("左足首", 2, (1, 1, 0)),
            dict(b("左足ＩＫ", 0, (1, 1, 0)), ik={"target": 3, "links": [{"bone": 2}, {"bone": 1}]}),
            b("靴飾り", 4, (1, 0.5, -0.5)),
            # 上臂 + 同轴单节上臂跟随 IK + 偏离控制骨（应忽略）
            b("上半身", 0, (0, 12, 0)),
            b("左肩", 6, (1, 14, 0)),
            b("左腕", 7, (2, 14, 0)),
            b("左ひじ", 8, (4, 14, 0)),
            b("左腕IK補助", 7, (2, 14, 0)),
            b("左腕IK補助先", 10, (4, 14, 0)),
            dict(b("左腕IK目標", 8, (4, 14, 0)), ik={"target": 11, "links": [{"bone": 10}]}),
            # 跟着 左腕IK補助 旋转 0.5 的局部辅助骨
            dict(b("左袖補助", 7, (2.5, 14, 0)), inherit_rot=(10, 0.5)),
        ]
        bs = skeleton.prepare_bones(bones, True, lambda *_: None, weighted={1, 2, 3, 4, 8, 10, 13})
        # E4b: 带权重的 左足ＩＫ 并入 左足首，子骨 靴飾り 改挂 左足首
        self.assertEqual(bs.alias.get(4), 3)
        self.assertEqual(bs.parents[5], 3)
        # E4c: 同轴单节 IK 辅助骨 左腕IK補助 改为挂在 左腕 下，并记入 ik_follow
        self.assertEqual(bs.parents[10], 8)
        self.assertEqual(bs.ik_follow.get(10), 8)
        # E3 + E4c 协同：inherit_rot 指向 左腕IK補助 的局部辅助骨也能经 ik_follow 拆给 左腕
        w = skeleton.split_partial(bones, bs, [[(13, 1.0)]], [], lambda *_: None)
        self.assertEqual(dict(w[0]), {8: 0.5, 13: 0.5})


class SkeletonHierarchyTest(ConvertBase):
    """下半身/上半身重合下移、chest/upperChest 按层级分配、占位骨与唯一材质名。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        m = pmxio.read_pmx(synth.build(os.path.join(cls.tmp, "mmd"), "MMD骨架"))
        idx = {b["name"]: i for i, b in enumerate(m["bones"])}
        m["bones"][idx["下半身"]]["pos"] = m["bones"][idx["上半身"]]["pos"]
        for b in m["bones"]:
            if b["parent"] == idx["上半身2"]:
                b["parent"] = idx["上半身"]
        m["bones"][idx["上半身2"]]["name"] = "未使用"
        m["bones"][idx["上半身2"]]["parent"] = idx["上半身"]
        cls.pmx = os.path.join(cls.tmp, "mmd", "MMD骨架.pmx")
        pmxio.write_pmx(m, cls.pmx)

    def test_material_names_unique(self):
        m = pmxio.read_pmx(self.pmx)
        for mat in m["materials"]:
            mat["name"] = "体"
        pmx = os.path.join(self.tmp, "mmd", "同名材质.pmx")
        pmxio.write_pmx(m, pmx)
        out = os.path.join(self.tmp, "dup.vrm")
        pmx2vrm.convert(pmx, out)
        self.assertValid(out)
        names = [x["name"] for x in vrmio.read_glb(out)[0]["materials"]]
        self.assertEqual(names, ["体", "体_2"])

    def test_upper_chest_by_hierarchy(self):
        m = pmxio.read_pmx(synth.build(os.path.join(self.tmp, "uc"), "上半身3"))
        idx = {b["name"]: i for i, b in enumerate(m["bones"])}
        m["bones"].append({
            "name": "上半身3", "name_en": "", "pos": (0, 12.2, 0), "parent": idx["上半身"],
            "layer": 0, "flag": 0x0001 | 0x0002 | 0x0008 | 0x0010, "tail": idx["上半身2"],
        })
        m["bones"][idx["上半身2"]]["parent"] = len(m["bones"]) - 1
        pmx = os.path.join(self.tmp, "uc", "上半身3.pmx")
        pmxio.write_pmx(m, pmx)
        out, logs = os.path.join(self.tmp, "uc.vrm"), []
        pmx2vrm.convert(pmx, out, log=lambda s, t=None: logs.append(s))
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        hb = g["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"]
        self.assertEqual(g["nodes"][hb["chest"]["node"]]["name"], "上半身3")
        self.assertEqual(g["nodes"][hb["upperChest"]["node"]]["name"], "上半身2")
        self.assertFalse([s for s in logs if "无法修正" in s], logs)

    def test_hips_lowered_and_inverse_bind_matrices(self):
        out = self.convert("mmd1")
        self.assertValid(out)
        g, b = vrmio.read_glb(out)
        hb = {k: v["node"] for k, v in g["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"].items()}
        hips, spine, leg = (node_world_pos(g, hb[k]) for k in ("hips", "spine", "leftUpperLeg"))
        self.assertGreater(spine[1] - hips[1], 0.3 * (spine[1] - leg[1]))
        self.assertGreater(hips[1], leg[1])
        self.assertIn("chest", hb)
        self.assertIn("neck", hb)
        skin = g["skins"][0]
        ibm = vrmio.read_accessor(g, b, skin["inverseBindMatrices"])
        for k, j in enumerate(skin["joints"]):
            w = node_world_pos(g, j)
            for a in range(3):
                self.assertAlmostEqual(-ibm[16 * k + 12 + a], w[a], places=5)


class PruneBonesTest(ConvertBase):
    """不起作用的骨（IK、末端骨）去掉；collapse_bones 时无权重中间骨一并去掉且蒙皮/世界坐标不变。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        m = pmxio.read_pmx(cls.pmx)
        B = m["bones"]
        idx = {b["name"]: i for i, b in enumerate(B)}
        for v in m["vertices"]:
            v["wbones"] = [idx["下半身"] if b == idx["センター"] else b for b in v["wbones"]]
        B.append({"name": "全ての親", "name_en": "", "pos": (0, 0, 0), "parent": -1, "layer": 0, "flag": 0x001F, "tail": -1})
        B[idx["センター"]]["parent"] = len(B) - 1
        B.append({"name": "左足ＩＫ", "name_en": "", "pos": (0.9, 1.2, 0), "parent": len(B) - 1, "layer": 0, "flag": 0x001F, "tail": -1})
        B.append({"name": "左手先", "name_en": "", "pos": (5.5, 12, 0), "parent": idx["左手首"], "layer": 0,
                  "flag": 0x0001 | 0x0002 | 0x0008 | 0x0010, "tail": -1})
        cls.pmx = os.path.join(cls.tmp, "src", "prune.pmx")
        pmxio.write_pmx(m, cls.pmx)

    def test_prune_and_collapse(self):
        out = self.convert("prune", collapse_bones=False)
        self.assertValid(out)
        g, b = vrmio.read_glb(out)
        names = [n["name"] for n in g["nodes"]]
        self.assertNotIn("左足ＩＫ", names)
        self.assertNotIn("左手先", names)
        self.assertIn("全ての親", names)
        self.assertIn("センター", names)
        J = g["skins"][0]["joints"]
        self.assertEqual(len(J), len(set(J)))

        out2 = self.convert("collapse", collapse_bones=True)
        self.assertValid(out2)
        g2, b2 = vrmio.read_glb(out2)
        names2 = [n["name"] for n in g2["nodes"]]
        self.assertFalse({"全ての親", "センター", "左足ＩＫ"} & set(names2))
        hips = g2["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"]["hips"]["node"]
        root = g2["scenes"][0]["nodes"][0]
        self.assertIn(hips, g2["nodes"][root]["children"])
        self.assertEqual(bone_weights(g, b), bone_weights(g2, b2))
        w1 = {g["nodes"][j]["name"]: node_world_pos(g, j) for j in J}
        for j in g2["skins"][0]["joints"]:
            nm = g2["nodes"][j]["name"]
            for a, c in zip(node_world_pos(g2, j), w1[nm]):
                self.assertAlmostEqual(a, c, places=5)


def add_hands(m, thumb="3"):
    """给合成模型加四指与拇指（支持 3 节、2 节远端、2 节近端三种拇指结构）。"""
    B = m["bones"]
    idx = {b["name"]: i for i, b in enumerate(B)}

    def bone(name, parent, pos):
        idx[name] = len(B)
        B.append({
            "name": name, "name_en": "", "pos": tuple(pos), "parent": idx[parent], "layer": 0,
            "flag": 0x0001 | 0x0002 | 0x0008 | 0x0010, "tail": -1,
        })
        f = synth._box(m, pos, 0.06, idx[name])
        m["faces"] += f
        m["materials"].append(dict(m["materials"][0], name="手_" + name, faces=len(f)))

    for s, sx in (("左", 1), ("右", -1)):
        w = B[idx[s + "手首"]]["pos"]
        e = B[idx[s + "ひじ"]]["pos"]
        fwd = [w[k] - e[k] for k in range(3)]
        n = math.sqrt(sum(x * x for x in fwd))
        fwd = [x / n for x in fwd]
        down = [-fwd[1] * sx, fwd[0] * sx, 0.0]
        if down[1] > 0:
            down = [-x for x in down]
        across = [0.3 * down[k] for k in range(3)]
        across[2] += 1.0

        def walk(start, offs, curls, side_off):
            p = [start[k] + side_off * across[k] for k in range(3)]
            out = []
            for L, c in zip(offs, curls):
                cr = math.radians(c)
                d = [math.cos(cr) * fwd[j] + math.sin(cr) * down[j] for j in range(3)]
                p = [p[j] + L * d[j] for j in range(3)]
                out.append(list(p))
            return out

        base = [w[k] + 0.55 * fwd[k] for k in range(3)]
        for f, z in (("人指", -0.25), ("中指", -0.08), ("薬指", 0.08), ("小指", 0.25)):
            pts = walk(base, (0.0, 0.3, 0.25, 0.2), (0, 15, 30, 45), z)
            parent = s + "手首"
            for k, nm in enumerate(("１", "２", "３", "先")):
                bone(s + f + nm, parent, pts[k])
                parent = s + f + nm
        tb = [w[k] + 0.1 * fwd[k] - 0.25 * across[k] for k in range(3)]
        names = {"3": ("０", "１", "２", "先"), "2far": ("１", "２", "先"), "2near": ("１", "２", "先")}[thumb]
        lens = {"3": (0.0, 0.3, 0.25, 0.2), "2far": (0.3, 0.25, 0.2), "2near": (0.0, 0.25, 0.2)}[thumb]
        p = list(tb)
        parent = s + "手首"
        for nm, L in zip(names, lens):
            p = [p[j] + L * (0.8 * fwd[j] - 0.6 * across[j]) for j in range(3)]
            bone(s + "親指" + nm, parent, p)
            parent = s + "親指" + nm
    return m


class HandTPoseTest(ConvertBase):
    """手、四指、拇指摆成 VRM T-pose，及两节拇指槽位判定。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.src = {}
        for kind in ("3", "2far", "2near"):
            m = add_hands(pmxio.read_pmx(cls.pmx), kind)
            cls.src[kind] = os.path.join(cls.tmp, "src", "hand_%s.pmx" % kind)
            pmxio.write_pmx(m, cls.src[kind])

    def conv(self, kind, spec, **kw):
        out = os.path.join(self.tmp, "hand_%s_%s_%d.vrm" % (kind, spec, len(kw)))
        pmx2vrm.convert(self.src[kind], out, spec=spec, **kw)
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        if spec == "1.0":
            hb = {k: v["node"] for k, v in g["extensions"]["VRMC_vrm"]["humanoid"]["humanBones"].items()}
        else:
            hb = {x["bone"]: x["node"] for x in g["extensions"]["VRM"]["humanoid"]["humanBones"]}
        return g, hb

    @staticmethod
    def angle(a, b):
        c = sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x * x for x in a) * sum(x * x for x in b))
        return math.degrees(math.acos(max(-1.0, min(1.0, c))))

    def test_spec_pose(self):
        for spec in ("1.0", "0.x"):
            g, hb = self.conv("3", spec)
            P = {k: node_world_pos(g, n) for k, n in hb.items()}
            front = 1.0 if spec == "1.0" else -1.0
            for side in ("left", "right"):
                sx = (1.0 if side == "left" else -1.0) * (1.0 if spec == "1.0" else -1.0)
                X, T = (sx, 0, 0), (sx, 0, front)
                seg = lambda a, b: [P[side + b][k] - P[side + a][k] for k in range(3)]   # noqa: E731
                self.assertLess(self.angle(seg("UpperArm", "LowerArm"), X), 0.5)
                self.assertLess(self.angle(seg("Hand", "MiddleProximal"), X), 0.5, (spec, side))
                for f in ("Index", "Middle", "Ring", "Little"):
                    self.assertLess(self.angle(seg(f + "Proximal", f + "Intermediate"), X), 0.5)
                    self.assertLess(self.angle(seg(f + "Intermediate", f + "Distal"), X), 0.5)
                th = ("ThumbMetacarpal", "ThumbProximal", "ThumbDistal") if spec == "1.0" else (
                    "ThumbProximal", "ThumbIntermediate", "ThumbDistal")
                self.assertLess(self.angle(seg(th[0], th[1]), T), 0.5, (spec, side))
                self.assertLess(self.angle(seg(th[1], th[2]), T), 0.5)
                self.assertAlmostEqual(P[side + "IndexProximal"][1], P[side + "LittleProximal"][1], places=3)
                self.assertGreater((P[side + "IndexProximal"][2] - P[side + "LittleProximal"][2]) * front, 0)

    def test_keep_pose(self):
        g, hb = self.conv("3", "1.0", tpose=False)
        P = {k: node_world_pos(g, n) for k, n in hb.items()}
        d = [P["leftIndexDistal"][k] - P["leftIndexIntermediate"][k] for k in range(3)]
        self.assertGreater(self.angle(d, (1, 0, 0)), 20)

    def test_two_segment_thumb(self):
        names = lambda g, hb: {k: g["nodes"][n]["name"] for k, n in hb.items() if "leftThumb" in k}  # noqa: E731
        g, hb = self.conv("2far", "1.0")
        self.assertEqual(names(g, hb), {"leftThumbProximal": "左親指１", "leftThumbDistal": "左親指２"})
        g, hb = self.conv("2far", "0.x")
        self.assertEqual(names(g, hb), {
            "leftThumbProximal": "vrm_leftThumbProximal",
            "leftThumbIntermediate": "左親指１", "leftThumbDistal": "左親指２",
        })
        self.assertIn(hb["leftThumbIntermediate"], g["nodes"][hb["leftThumbProximal"]]["children"])
        g, hb = self.conv("2near", "1.0")
        self.assertEqual(names(g, hb), {"leftThumbMetacarpal": "左親指１", "leftThumbProximal": "左親指２"})
        g, hb = self.conv("2near", "0.x")
        self.assertEqual(names(g, hb), {"leftThumbProximal": "左親指１", "leftThumbIntermediate": "左親指２"})

    def test_lower_hips_guard_normal_vs_coincident(self):
        """hips 已低于 spine（≥10% 高度差）时保持原位；与 spine 重合时自动下移到骨盆 43% 处。"""
        bones = [{"name": n} for n in ("hips", "spine", "leftUpperLeg", "rightUpperLeg")]
        bs = SimpleNamespace(order=[0, 1, 2, 3], remap=[0, 1, 2, 3], parents=[-1, 0, 0, 0])
        human = {"hips": 0, "spine": 1, "leftUpperLeg": 2, "rightUpperLeg": 3}

        # 正常骨架：leg_y=0.85, spine_y=1.05, gap=0.20, hips_y=1.00 (距 spine 5cm = 25% gap >= 10%)
        bpos_ok = [(0.0, 1.00, 0.0), (0.0, 1.05, 0.0), (0.1, 0.85, 0.0), (-0.1, 0.85, 0.0)]
        tree_ok = skeleton.NodeTree(bones, bs, bpos_ok, lambda p: p)
        logs_ok = []
        tree_ok.lower_hips(human, lambda m, t=None: logs_ok.append(m))
        self.assertAlmostEqual(tree_ok.wpos[0][1], 1.00, places=6)
        self.assertEqual(logs_ok, [])

        # MMD 重合骨架：hips_y=1.048 (距 spine 2mm = 1% gap < 10%) → 下移到 0.85 + 0.43 * 0.20 = 0.936
        bpos_mmd = [(0.0, 1.048, 0.0), (0.0, 1.05, 0.0), (0.1, 0.85, 0.0), (-0.1, 0.85, 0.0)]
        tree_mmd = skeleton.NodeTree(bones, bs, bpos_mmd, lambda p: p)
        logs_mmd = []
        tree_mmd.lower_hips(human, lambda m, t=None: logs_mmd.append(m))
        self.assertAlmostEqual(tree_mmd.wpos[0][1], 0.85 + 0.43 * 0.20, places=6)
        self.assertTrue(logs_mmd)

    def test_fix_facing_rotates_side_and_back_models_and_skips_with_rigid_bodies(self):
        """skeleton.fix_facing：无物理的侧身(±90°)/背对(180°)模型绕 Y 转正；有刚体或已朝前返回 0。"""
        base = pmxio.read_pmx(self.pmx)
        # 带刚体的原生 PMX 不动
        self.assertEqual(skeleton.fix_facing(copy.deepcopy(base), None), 0)
        # 去掉刚体，正朝前返回 0
        base["rigid_bodies"], base["joints"] = [], []
        self.assertEqual(skeleton.fix_facing(copy.deepcopy(base), None), 0)

        for q, want_deg in ((1, 90), (2, 180), (3, 270)):
            m = copy.deepcopy(base)
            t = -q * math.pi / 2
            c, s = round(math.cos(t)), round(math.sin(t))
            rot = lambda v: (v[0] * c + v[2] * s, v[1], -v[0] * s + v[2] * c)
            for v in m["vertices"]:
                v["pos"] = rot(v["pos"])
                v["normal"] = rot(v["normal"])
            for b in m["bones"]:
                b["pos"] = rot(b["pos"])
            for mo in m["morphs"]:
                if mo["kind"] == 1:
                    mo["offsets"] = [(i, rot(o)) for i, o in mo["offsets"]]
            logs = []
            deg = skeleton.fix_facing(m, lambda msg, tag=None: logs.append(msg))
            self.assertEqual(deg, want_deg, q)
            self.assertTrue(logs)
            for va, vb in zip(m["vertices"], base["vertices"]):
                for k in range(3):
                    self.assertAlmostEqual(va["pos"][k], vb["pos"][k], places=4)
                    self.assertAlmostEqual(va["normal"][k], vb["normal"][k], places=4)
            for ba, bb in zip(m["bones"], base["bones"]):
                for k in range(3):
                    self.assertAlmostEqual(ba["pos"][k], bb["pos"][k], places=4)


if __name__ == "__main__":
    unittest.main()
