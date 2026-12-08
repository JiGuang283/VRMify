# -*- coding: utf-8 -*-
"""SpringBone（VRM 1.0 / 0.x / autophys）全量单元测试：策略、7 类分类、5 条护栏、碰撞体仓库与端到端物理。"""
import math
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import pmx2vrm, rules as rules_mod
from convert.vrmconv import springbone as sb, springbone_v0
from formats import pmxio, vrmio
from tests import synth
from tests._helpers import ConvertBase, bone_weights


def _bone(name, parent, pos, tail=(0.0, 0.0, 0.0), tail_kind=0):
    return {
        "name": name, "name_en": "", "parent": parent, "pos": tuple(pos),
        "tail_kind": tail_kind, "tail": tail,
    }


def _rb(bone, pos, mode=1, shape=0, size=(0.3, 0.0, 0.0), group=1, mask=0xFFFF, rot=(0.0, 0.0, 0.0)):
    return {
        "name": "rb_%d" % bone, "name_en": "", "bone": bone, "group": group, "mask": mask,
        "shape": shape, "size": size, "pos": tuple(pos), "rot": rot,
        "mass": 1.0, "move_damp": 0.5, "rot_damp": 0.5, "repulsion": 0.0, "friction": 0.5, "mode": mode,
    }


def _joint(ra, rb):
    return {"name": "j_%d_%d" % (ra, rb), "name_en": "", "type": 0, "rb_a": ra, "rb_b": rb}


def _add_skirt(m):
    """给合成模型添加左腿后裙（两条链分在腿轴两侧）与左腿胶囊碰撞体。"""
    idx = {b["name"]: i for i, b in enumerate(m["bones"])}
    z, ys = 1.5, (10.6, 9.0, 7.4, 5.8)
    cols = {"A": 0.35, "B": 1.45}
    for c, x in cols.items():
        parent = idx["下半身"]
        for k, y in enumerate(ys):
            idx["後裙%s%d" % (c, k)] = len(m["bones"])
            m["bones"].append({
                "name": "後裙%s%d" % (c, k), "name_en": "", "pos": (x, y, z),
                "parent": parent, "layer": 0, "flag": 0x0001 | 0x0002 | 0x0008 | 0x0010, "tail": -1,
            })
            parent = idx["後裙%s%d" % (c, k)]
    v0, xs = len(m["vertices"]), [0.2 + 0.2 * i for i in range(8)]
    for y in ys:
        for x in xs:
            c = "A" if x < 0.9 else "B"
            k = min(range(3), key=lambda k: abs(ys[k] - y))
            m["vertices"].append({
                "pos": (x, y, z), "normal": (0, 0, 1), "uv": (0, 0), "wtype": 0,
                "wbones": [idx["後裙%s%d" % (c, k)]], "wweights": [1.0], "edge": 0.0,
            })
    faces = []
    for r in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            a, b = v0 + r * len(xs) + i, v0 + (r + 1) * len(xs) + i
            faces += [a, b, b + 1, a, b + 1, a + 1]
    m["faces"] += faces
    m["materials"].append(dict(m["materials"][0], name="裙", faces=len(faces)))

    def rb(nm, bone, pos, mode, shape=0, size=(0.3, 0, 0)):
        return {
            "name": nm, "name_en": nm, "bone": idx[bone], "group": 0 if mode == 0 else 2, "mask": 0xFFFF,
            "shape": shape, "size": size, "pos": pos, "rot": (0, 0, 0), "mass": 1.0, "move_damp": 0.5,
            "rot_damp": 0.5, "repulsion": 0.0, "friction": 0.5, "mode": mode,
        }

    m["rigid_bodies"].append(rb("左足", "左足", (0.9, 8.25, 0), 0, shape=2, size=(0.6, 3.5, 0)))
    for c, x in cols.items():
        for k in range(3):
            m["rigid_bodies"].append(rb("後裙%s%d" % (c, k), "後裙%s%d" % (c, k), (x, ys[k], z), 1))


class PolicyConfigTest(unittest.TestCase):
    def test_from_legacy_overrides_and_fallbacks(self):
        cfg = sb.SpringConfig.from_legacy(
            omega=0.2, omega_lower=1.5, omega_limb=None,
            drag=0.5, drag_limb=0.8,
            gravity=0.05, gravity_lower=0.2, gravity_limb=None,
            min_chain_len=0.15, limb_min_len=0.10,
            limb_collide=True, leg_proxy=False,
        )
        self.assertEqual(cfg.policies["hair"].omega, 0.2)
        self.assertEqual(cfg.policies["skirt"].omega, 1.5)
        self.assertEqual(cfg.policies["arm"].omega, 0.2)
        self.assertEqual(cfg.policies["arm"].drag, 0.8)
        self.assertEqual(cfg.policies["arm"].gravity, 0.05)
        self.assertEqual(cfg.policies["arm"].min_len, 0.15)
        self.assertEqual(cfg.policies["leg"].min_len, 0.15)
        self.assertTrue(cfg.policies["arm"].collide)
        self.assertFalse(cfg.leg_proxy)


class FlatLinkAndDiscoveryTest(unittest.TestCase):
    def _flat_skirt_data(self, cols=8, rows=3, mixed=False, root_y=9.8, base_rad=1.2, drad=0.4, dy=1.2, tilt=0.0):
        bones = [_bone("hips", -1, (0.0, 10.0, 0.0)), _bone("skirt_root", 0, (0.0, root_y, 0.0))]
        parents = [-1, 0]
        rbs, rbi = [], {}
        for r in range(rows):
            for c in range(cols):
                a = 2.0 * math.pi * c / cols
                rad, y = base_rad + drad * r, 9.5 - dy * r + tilt * math.cos(a)
                bi = len(bones)
                bones.append(_bone("sk_%d_%d" % (r, c), 1, (rad * math.sin(a), y, rad * math.cos(a))))
                parents.append(1)
                rbi[(r, c)] = len(rbs)
                rbs.append(_rb(bi, bones[bi]["pos"], mode=1))
        if mixed:
            parents[rbs[rbi[(1, 0)]]["bone"]] = rbs[rbi[(0, 0)]]["bone"]
        joints = []
        for r in range(rows):
            for c in range(cols):
                if r > 0:
                    joints.append(_joint(rbi[(r - 1, c)], rbi[(r, c)]))
                joints.append(_joint(rbi[(r, c)], rbi[(r, (c + 1) % cols)]))
        bpos = [b["pos"] for b in bones]
        dyn = {rb["bone"]: i for i, rb in enumerate(rbs)}
        children = [[] for _ in bones]
        for i, p in enumerate(parents):
            if p >= 0:
                children[p].append(i)
        return bones, parents, children, bpos, rbs, joints, dyn, rbi

    def test_link_flat_bones_vertical_only_and_skips_mixed(self):
        _, parents, children, bpos, rbs, joints, dyn, rbi = self._flat_skirt_data(cols=8, rows=3, mixed=False)
        link = sb._link_flat_bones(dyn, parents, children, bpos, rbs, joints)
        self.assertEqual(len(link), 16)
        for c in range(8):
            self.assertEqual(link[rbs[rbi[(1, c)]]["bone"]], rbs[rbi[(0, c)]]["bone"])
            self.assertEqual(link[rbs[rbi[(2, c)]]["bone"]], rbs[rbi[(1, c)]]["bone"])

        _, parents_m, children_m, bpos_m, rbs_m, joints_m, dyn_m, _ = self._flat_skirt_data(mixed=True)
        self.assertEqual(sb._link_flat_bones(dyn_m, parents_m, children_m, bpos_m, rbs_m, joints_m), {})

    def test_link_flat_bones_low_parent_and_wide_waist(self):
        for kw in (dict(root_y=0.0, tilt=0.4), dict(root_y=9.5, base_rad=3.0, drad=0.0, dy=1.0, tilt=0.2)):
            _, parents, children, bpos, rbs, joints, dyn, rbi = self._flat_skirt_data(cols=8, rows=3, **kw)
            link = sb._link_flat_bones(dyn, parents, children, bpos, rbs, joints)
            self.assertEqual(len(link), 16, kw)
            for c in range(8):
                self.assertNotIn(rbs[rbi[(0, c)]]["bone"], link, kw)
                self.assertEqual(link[rbs[rbi[(1, c)]]["bone"]], rbs[rbi[(0, c)]]["bone"], kw)
                self.assertEqual(link[rbs[rbi[(2, c)]]["bone"]], rbs[rbi[(1, c)]]["bone"], kw)

    def test_discover_chains_classification_and_branching(self):
        parents = [-1, 0, 1, 1, 0, 2, 5, 6, 5, 1, 9, 1, 11, 3, 4]
        bpos = [
            (0, 10, 0), (0, 12, 0), (0, 15, 0), (2, 14, 0), (1, 9.5, 0),
            (0, 15, 1), (0, 13, 1), (0, 11, 1), (0, 14, 1.5),
            (0, 12, 1), (0, 8, 1),
            (0, 12, -1), (0, 11, -1),
            (2.5, 13, 0), (1.2, 8.5, 0),
        ]
        human_b = {"hips": 0, "spine": 1, "head": 2, "leftUpperArm": 3, "leftUpperLeg": 4}
        vrm_of = {v: k for k, v in human_b.items()}
        dyn = {b: b for b in range(5, 15)}

        chains, skipped, _ = sb._discover_chains(len(parents), dyn, parents, {}, bpos, human_b, vrm_of, True)
        self.assertEqual(skipped, 0)
        by_root = {c.bones[0]: c for c in chains}
        self.assertEqual(by_root[5].bones, [5, 6, 7])
        self.assertEqual(by_root[8].bones, [8])
        self.assertEqual(by_root[5].kind, "hair")
        self.assertEqual(by_root[9].kind, "skirt")
        self.assertEqual(by_root[11].kind, "hair")
        self.assertEqual(by_root[13].kind, "arm")
        self.assertEqual(by_root[14].kind, "leg")

        chains_no_skirt, skipped2, _ = sb._discover_chains(len(parents), dyn, parents, {}, bpos, human_b, vrm_of, False)
        self.assertEqual(skipped2, 1)
        self.assertNotIn(9, {c.bones[0] for c in chains_no_skirt})

    def test_low_anchor_flat_skirt_classified_as_skirt(self):
        bones, parents, children, bpos, rbs, joints, dyn, _ = self._flat_skirt_data(cols=8, rows=3, root_y=0.0)
        hips_idx = len(bones)
        bones.append(_bone("hips", 0, (0.0, 10.0, 0.0)))
        parents.append(0)
        bpos.append((0.0, 10.0, 0.0))
        children.append([])
        children[0].append(hips_idx)
        link = sb._link_flat_bones(dyn, parents, children, bpos, rbs, joints)
        human_b = {"hips": hips_idx}
        vrm_of = {hips_idx: "hips"}
        chains, skipped, _ = sb._discover_chains(len(parents), dyn, parents, link, bpos, human_b, vrm_of, True)
        self.assertEqual(len(chains), 8)
        self.assertTrue(all(c.kind == "skirt" and c.anchor == "" for c in chains))
        chains_off, skipped_off, _ = sb._discover_chains(len(parents), dyn, parents, link, bpos, human_b, vrm_of, False)
        self.assertEqual((len(chains_off), skipped_off), (0, 8))

    def test_branched_skirt_hem_tips_kept_and_closest_child_preferred(self):
        bones = [
            _bone("hips", -1, (0.0, 10.0, 0.0)),
            _bone("sk1", 0, (1.0, 9.5, 0.0)),
            _bone("sk2", 1, (1.0, 8.5, 0.0)),
            _bone("sk3_diag", 2, (1.6, 8.1, 0.0), tail=(0.15, -0.2, 0.0)),
            _bone("sk3_straight", 2, (1.0, 8.2, 0.0), tail=(0.0, -0.25, 0.0)),
            _bone("tiny_root", 0, (-1.0, 9.5, 0.0), tail=(0.0, -0.25, 0.0)),
        ]
        parents = [b["parent"] for b in bones]
        bpos = [b["pos"] for b in bones]
        rbs = [_rb(i, b["pos"], mode=1) for i, b in enumerate(bones) if i >= 1]
        model = {"bones": bones, "rigid_bodies": rbs, "joints": []}
        nodes_pos = [(p[0] * 0.1, p[1] * 0.1, p[2] * 0.1) for p in bpos]
        added = []
        ext = sb.build_springs(
            model, parents, set(), {"hips": 0}, None, bpos, 0.1,
            lambda p: (p[0] * 0.1, p[1] * 0.1, p[2] * 0.1),
            lambda b: b, lambda n: nodes_pos[n],
            lambda nm, p, pos: (added.append(nm), nodes_pos.append(pos), len(nodes_pos) - 1)[2],
            cfg=sb.SpringConfig(), set_parent=lambda c, p: None,
        )
        names = [sp["name"] for sp in ext["springs"]]
        self.assertIn("sk1", names)
        self.assertIn("sk3_diag", names)
        self.assertNotIn("tiny_root", names)
        self.assertIn("sk3_straight_tail", added)
        self.assertNotIn("sk3_straight", names)


class ColliderBankAndDecimationTest(unittest.TestCase):
    def test_collider_bank_ops_and_compact_preserves_base_order(self):
        c0 = sb._Collider(node=1, shape={"sphere": {"offset": [0.0, 0.0, 0.0], "radius": 0.1}},
                          group=0, mask=0b010, world_a=(0.0, 0.0, 0.0), world_b=None, radius=0.1, role="head")
        c1 = sb._Collider(node=2, shape={"capsule": {"offset": [0.0, 0.0, 0.0], "tail": [0.0, 1.0, 0.0], "radius": 0.2}},
                          group=1, mask=0b111, world_a=(0.0, 0.0, 0.0), world_b=(0.0, 1.0, 0.0), radius=0.2,
                          role="leftUpperLeg")
        bank = sb._ColliderBank([c0, c1])
        self.assertEqual(bank.mask_ids({"group": 1, "mask": 0b011}), [0, 1])
        self.assertEqual(bank.mask_ids({"group": 2, "mask": 0b011}), [1])
        self.assertAlmostEqual(bank.clearance((0.3, 0.5, 0.0), 1), 0.1, places=6)

        m1 = bank.moved(1, (0.011, 0.0, 0.0), 0.005)
        m2 = bank.moved(1, (0.012, 0.0, 0.0), 0.005)
        self.assertEqual(m1, m2)
        s1 = bank.shrunk(m1, 0.123)
        s2 = bank.shrunk(m1, 0.124)
        self.assertEqual(s1, s2)
        self.assertAlmostEqual(bank.items[s1].radius, 0.12, places=6)

        self.assertEqual(bank.groups_for([s1]), [0])
        cols, grps = bank.export()
        self.assertEqual(len(cols), 3)
        self.assertEqual(cols[0]["node"], 1)
        self.assertEqual(cols[1]["node"], 2)
        self.assertEqual(grps, [{"name": "pmx_collision_0", "colliders": [2]}])

    def test_decimate_chain_and_trailing_merge(self):
        chain_bones = [10, 11, 12, 13]
        pos = {10: (0.0, 0.0, 0.0), 11: (0.0, -0.05, 0.0), 12: (0.0, -0.14, 0.0), 13: (0.0, -0.27, 0.0)}
        kept, segs = sb._decimate_chain(chain_bones, pos, (0.0, -0.30, 0.0), seg_min=0.12)
        self.assertEqual(kept, [10, 12])
        self.assertEqual(segs, [[10, 11], [12, 13]])


class PlanningIsolationRegressionTest(unittest.TestCase):
    def test_hit_radius_shrink_is_order_independent(self):
        def run_with_order(col_rbs):
            bones = [_bone("hips", -1, (0.0, 1.0, 0.0)), _bone("sk0", 0, (0.0, 1.0, 0.0), tail=(0.0, -0.2, 0.0))]
            rbs = [_rb(1, (0.0, 1.0, 0.0), mode=1, size=(0.045, 0.0, 0.0))] + col_rbs
            model = {"bones": bones, "rigid_bodies": rbs, "joints": []}
            ext = sb.build_springs(
                model, [-1, 0], {}, {"hips": 0}, None, [b["pos"] for b in bones], 1.0, lambda p: p,
                lambda b: b, lambda n: bones[n]["pos"],
                lambda name, par, pos: 2,
                cfg=sb.SpringConfig(leg_proxy=False),
            )
            return ext["springs"][0]["joints"][0]["hitRadius"]

        col_a = _rb(0, (0.130, 0.8, 0.0), mode=0, size=(0.100, 0.0, 0.0), group=0)
        col_b = _rb(0, (-0.128, 0.8, 0.0), mode=0, size=(0.100, 0.0, 0.0), group=0)
        r_ab = run_with_order([col_a, col_b])
        r_ba = run_with_order([col_b, col_a])
        self.assertEqual(r_ab, round(0.028 * 0.9, 5))
        self.assertEqual(r_ab, r_ba)

    def test_include_lower_false_does_not_mutate_flat_skirt_tree(self):
        bones, parents, _, bpos, rbs, joints, _, _ = FlatLinkAndDiscoveryTest()._flat_skirt_data(cols=8, rows=3)
        model = {"bones": bones, "rigid_bodies": rbs, "joints": joints}
        reparented, added = [], []
        ext = sb.build_springs(
            model, parents, {}, {"hips": 0}, None, bpos, 0.08, lambda p: tuple(x * 0.08 for x in p),
            lambda b: b, lambda n: tuple(x * 0.08 for x in bpos[n]),
            lambda name, par, pos: (added.append((name, par, pos)), len(bones) + len(added))[1],
            cfg=sb.SpringConfig(include_lower=False),
            set_parent=lambda child, par: reparented.append((child, par)),
        )
        self.assertIsNone(ext)
        self.assertEqual(reparented, [])
        self.assertEqual(added, [])

    def test_count_cross_joints_ignores_same_bone_rigid_bodies(self):
        rbs = [_rb(2, (0, 0, 0), mode=1), _rb(2, (0, 0, 0), mode=1), _rb(3, (0, 0, 0), mode=1)]
        dyn = {2: 0, 3: 2}
        joints = [_joint(0, 1), _joint(0, 2)]
        self.assertEqual(sb._count_cross_joints(joints, rbs, dyn, 4, lambda b: -1), 1)

    def test_dropped_proxied_leg_collider_not_counted_as_proxy(self):
        bones = [
            _bone("hips", -1, (0.0, 1.0, 0.0)),
            _bone("leftUpperLeg", 0, (0.1, 0.9, 0.0)),
            _bone("sk0", 0, (0.05, 0.95, 0.12)),
            _bone("sk1", 2, (0.05, 0.75, 0.12), tail=(0.0, -0.15, 0.0)),
        ]
        rbs = [
            _rb(1, (0.1, 0.75, 0.0), mode=0, shape=2, size=(0.25, 0.6, 0.0), group=0),
            _rb(2, (0.05, 0.95, 0.12), mode=1, size=(0.03, 0.0, 0.0)),
            _rb(3, (0.05, 0.75, 0.12), mode=1, size=(0.03, 0.0, 0.0)),
        ]
        model = {"bones": bones, "rigid_bodies": rbs, "joints": []}
        cloth = ([(0.0, 0.0, 1.0)] * 4, [[(2, 1.0)], [(2, 1.0)], [(3, 1.0)], [(3, 1.0)]], lambda n: n)
        logs = []
        ext = sb.build_springs(
            model, [-1, 0, 0, 2], {}, {"hips": 0, "leftUpperLeg": 1}, None,
            [b["pos"] for b in bones], 1.0, lambda p: p,
            lambda b: b, lambda n: bones[n]["pos"],
            lambda name, par, pos: 4,
            cfg=sb.SpringConfig(shrink_leg_col=False, leg_proxy=True),
            cloth=cloth, log=lambda m, t=None: logs.append(m),
        )
        self.assertIsNotNone(ext)
        self.assertEqual(ext["springs"][0].get("colliderGroups", []), [])
        self.assertFalse(any("按裙片朝向修正" in m for m in logs), logs)


class SevenClassAndGuardsTest(unittest.TestCase):
    def test_seven_class_nfkc_priority_and_gates(self):
        bones = [
            _bone("hips", -1, (0, 10, 0)),
            _bone("chest", 0, (0, 13, 0)),
            _bone("head", 1, (0, 16, 0)),
            _bone("leftUpperArm", 1, (2, 14, 0)),
            _bone("leftLowerLeg", 0, (1, 5, 0)),
            _bone("Ctr_L_Pigtail_01", 2, (0, 16, -1), tail=(0, -2, 0)),
            _bone("Head_bell_01", 2, (0, 16, 1), tail=(0, -1, 0)),
            _bone("左袖子_0_6", 1, (1, 13, 0), tail=(0, -3, 0)),
            _bone("HairBowD_0", 1, (0, 13, -1), tail=(0, -1, 0)),
            _bone("左胸", 1, (0.5, 13, 0.5), tail=(0, 0, 1.3)),
            _bone("左胸ﾘﾎﾞﾝ", 1, (0.5, 13, 0.6), tail=(0, -1, 0)),
            _bone("左胸上2", 1, (-0.5, 13, 0.5), tail=(0, -0.5, 0)),
            _bone("chest_sub1", 11, (-0.5, 12.5, 0.5)),
            _bone("chest_sub2", 12, (-0.5, 12.0, 0.5)),
            _bone("chest_sub3", 13, (-0.5, 11.5, 0.5), tail=(0, -0.5, 0)),
            _bone("LeftDressBowA_0_1", 0, (0, 9.5, -1), tail=(0, -3, 0)),
            _bone("pfd_0_1", 0, (0, 9.5, -1.2), tail=(0, -4, 0)),
            _bone("Dress_0_0", 0, (0, 9.5, 1), tail=(0, -4, 0)),
            _bone("左鞋带1", 4, (1, 3, 0.5), tail=(0, -0.9, 0)),
            _bone("左ふくらはぎ", 4, (1, 4, -0.3), tail=(0, -0.8, 0)),
        ]
        parents = [b["parent"] for b in bones]
        bpos = [b["pos"] for b in bones]
        human_b = {"hips": 0, "chest": 1, "head": 2, "leftUpperArm": 3, "leftLowerLeg": 4}
        vrm_of = {v: k for k, v in human_b.items()}
        dyn = {b: b for b in range(5, len(bones))}
        chains, skipped, _ = sb._discover_chains(
            len(bones), dyn, parents, {}, bpos, human_b, vrm_of, True,
            bones=bones, scale=0.1, cfg=sb.SpringConfig(),
        )
        self.assertEqual(skipped, 0)
        by = {c.bones[0]: c.kind for c in chains}
        expected = {
            5: "hair", 6: "hair", 7: "arm", 8: "ribbon", 9: "bust", 10: "ribbon",
            11: "hair", 15: "ribbon", 16: "tail_cape", 17: "skirt", 18: "leg",
        }
        for idx, kind in expected.items():
            self.assertEqual(by[idx], kind, idx)
        self.assertNotIn(19, by)

    def test_guard1_verlet_cap_guard2_hit_ratio_and_short_skirt_softening(self):
        # 1) 独立按 three-vrm 球面归一化方程计算 8Hz 上限，不调用被测函数自身做自证
        c8 = math.cos(2.0 * math.pi * 8.0 / 60.0)
        analytic_cap = lambda d: ((2.0 - d) ** 2) / (4.0 * c8 * c8 * (1.0 - d)) - 1.0
        self.assertAlmostEqual(sb._max_omega_for_hz(0.80, 8.0), analytic_cap(0.80), places=6)
        self.assertGreater(sb._max_omega_for_hz(0.96, 8.0), sb._max_omega_for_hz(0.80, 8.0))
        self.assertGreater(sb._max_omega_for_hz(0.80, 8.0), sb._max_omega_for_hz(0.64, 8.0))

        pol = sb.DEFAULT_POLICIES["hair"]
        guards = sb.SpringGuards(max_osc_hz=8.0, hit_len_ratio=0.72)
        rbs = [_rb(1, (0, 0, 0), mode=1, size=(0.05, 0, 0))]
        jt = sb._segment_joint([1], 0.04, pol, stiffness_mul=5.0, dyn={1: 0}, rbs=rbs, scale=1.0, guards=guards)
        expected_stiff = analytic_cap(pol.drag) * 0.04 * 60.0
        self.assertAlmostEqual(jt["stiffness"], round(expected_stiff, 4), places=3)

        jt_off = sb._segment_joint([1], 0.04, pol, stiffness_mul=5.0, dyn={1: 0}, rbs=rbs, scale=1.0,
                                   guards=sb.SpringGuards(max_osc_hz=None, hit_len_ratio=None))
        self.assertGreater(jt_off["stiffness"], jt["stiffness"])
        self.assertAlmostEqual(jt_off["hitRadius"], 0.05, places=5)
        self.assertAlmostEqual(jt["hitRadius"], round(0.04 * 0.72, 5), places=5)

        # 2) 短裙饰软化与 short_skirt_len=None 关闭
        bones = [
            _bone("hips", -1, (0.0, 1.0, 0.0)),
            _bone("Dress_05_1", 0, (0.1, 0.95, 0.0)),
            _bone("Dress_05_2", 1, (0.1, 0.899, 0.0), tail=(0.0, -0.026, 0.0)),
        ]
        rbs2 = [_rb(1, bones[1]["pos"], mode=1, size=(0.045, 0, 0)),
                _rb(2, bones[2]["pos"], mode=1, size=(0.045, 0, 0))]
        model = {"bones": bones, "rigid_bodies": rbs2, "joints": []}
        npos = [b["pos"] for b in bones]
        ext = sb.build_springs(
            model, [-1, 0, 1], {}, {"hips": 0}, None, npos, 1.0, lambda p: p,
            lambda b: b, lambda n: npos[n],
            lambda nm, p, pos: (npos.append(pos), len(npos) - 1)[1],
            cfg=sb.SpringConfig(),
        )
        js = ext["springs"][0]["joints"]
        self.assertEqual(len(js) - 1, 2)
        self.assertGreaterEqual(js[0]["dragForce"], 0.75)
        self.assertLessEqual(js[1]["hitRadius"], round(0.026 * 0.50, 5) + 1e-5)

        npos_off = [b["pos"] for b in bones]
        ext_off = sb.build_springs(
            model, [-1, 0, 1], {}, {"hips": 0}, None, npos_off, 1.0, lambda p: p,
            lambda b: b, lambda n: npos_off[n],
            lambda nm, p, pos: (npos_off.append(pos), len(npos_off) - 1)[1],
            cfg=sb.SpringConfig(guards=sb.SpringGuards(short_skirt_len=None)),
        )
        self.assertAlmostEqual(ext_off["springs"][0]["joints"][0]["dragForce"],
                               sb.DEFAULT_POLICIES["skirt"].drag, places=4)

        # 3) spring_opts 叠加在 rules 之上，不丢弃自定义规则的其他策略与护栏
        rs = rules_mod.RuleSet(rules_mod.merge_data(rules_mod.default_raw(), {
            "physics": {
                "policies": {"ribbon": {"drag": 0.77}},
                "guards": {"max_osc_hz": 6.5, "hair_arm_collide": False},
            },
        }))
        cfg_ov = sb.SpringConfig.from_rules(rs, spring_opts={"omega": 0.25})
        self.assertAlmostEqual(cfg_ov.policies["hair"].omega, 0.25)
        self.assertAlmostEqual(cfg_ov.policies["ribbon"].drag, 0.77)
        self.assertAlmostEqual(cfg_ov.guards.max_osc_hz, 6.5)
        self.assertFalse(cfg_ov.hair_arm_collide)

    def test_hips_soft_tissue_english_boundaries_and_joint_limits_alias(self):
        bones = [
            _bone("hips", -1, (0, 10, 0)),
            _bone("chest", 0, (0, 13, 0)),
            _bone("尻肉_L", 0, (0.5, 9.5, -0.5), tail=(0, -0.8, 0)),
            _bone("Skirt_Swing_01", 0, (0, 9.5, 1.0), tail=(0, -3, 0)),
            _bone("Skirt_Detail_01", 0, (0, 9.5, 1.2), tail=(0, -3, 0)),
            _bone("Belly_Cloth_01", 0, (0, 9.5, 1.4), tail=(0, -3, 0)),
            _bone("Panties_01", 0, (0, 9.5, 1.6), tail=(0, -3, 0)),
            _bone("Bone_BowknotC01_L", 0, (0, 9.5, -1.0), tail=(0, -2, 0)),
            _bone("DressTie_1", 0, (0, 9.5, -1.2), tail=(0, -2, 0)),
            _bone("Ctr_Skin_Bag_01", 0, (0, 9.5, -1.4), tail=(0, -2, 0)),
            _bone("UpLace_01", 0, (0, 9.5, -1.6), tail=(0, -2, 0)),
            _bone("Ctr_L_Skin_FLace_01", 0, (0, 9.5, -1.7), tail=(0, -2, 0)),
            _bone("Tail_01", 0, (0, 9.5, -1.8), tail=(0, -4, 0)),
        ]
        parents = [b["parent"] for b in bones]
        bpos = [b["pos"] for b in bones]
        human_b = {"hips": 0, "chest": 1}
        vrm_of = {0: "hips", 1: "chest"}
        dyn = {b: b for b in range(2, len(bones))}
        chains, _, _ = sb._discover_chains(
            len(bones), dyn, parents, {}, bpos, human_b, vrm_of, True,
            bones=bones, scale=0.1, cfg=sb.SpringConfig(),
        )
        by = {c.bones[0]: c.kind for c in chains}
        self.assertNotIn(2, by)
        for idx in (3, 4, 5, 6):
            self.assertEqual(by[idx], "skirt", idx)
        for idx in (7, 8, 9, 10, 11):
            self.assertEqual(by[idx], "ribbon", idx)
        self.assertEqual(by[12], "tail_cape")

        rbs = [_rb(10, (0, 0, 0), mode=0), _rb(2, (0, 0, 0), mode=1)]
        rad3 = math.radians(3.0)
        jts = [{"rb_a": 1, "rb_b": 0, "rot_min": (-rad3, 0, 0), "rot_max": (rad3, 0, 0), "spring_rot": (0, 0, 0)}]
        jl = sb._build_joint_limits(rbs, jts, alias={10: 0})
        self.assertTrue(sb._is_narrow_joint_chain([2], [-1, 0, 10], lambda b: -1, jl, sb.DEFAULT_GUARDS, alias={10: 0}))

    def test_guard3_analytical_gravity_rest_budget(self):
        pts = [(0.08 * i, 1.0, 0.0) for i in range(11)]
        joints = [{"stiffness": 1.0} for _ in range(10)]
        self.assertEqual(sb._cap_chain_gravity(pts, joints, 0.02, 0.015), 0.0)
        pts_v = [(0.0, 1.0 - 0.1 * i, 0.0) for i in range(4)]
        joints_v = [{"stiffness": 4.0} for _ in range(3)]
        self.assertAlmostEqual(sb._cap_chain_gravity(pts_v, joints_v, 0.10, 0.015), 0.10, places=5)

    def test_guard4_narrow_joint_drag_and_guard5_long_chain_drag(self):
        bones = [
            _bone("hips", -1, (0, 2.0, 0)),
            _bone("pin1", 0, (0.2, 1.9, 0)), _bone("pin2", 1, (0.2, 1.8, 0), tail=(0, -0.08, 0)),
            _bone("long1", 0, (-0.2, 1.9, 0)), _bone("long2", 3, (-0.2, 1.8, 0)),
            _bone("long3", 4, (-0.2, 1.7, 0)), _bone("long4", 5, (-0.2, 1.6, 0), tail=(0, -0.1, 0)),
        ]
        rbs = [_rb(0, (0, 2.0, 0), mode=0)] + [_rb(i, bones[i]["pos"], mode=1, size=(0.02, 0, 0)) for i in range(1, 7)]
        rad3 = math.radians(3.0)
        _nj = lambda a, b: {
            "name": "j", "name_en": "", "type": 0, "rb_a": a, "rb_b": b,
            "rot_min": (-rad3, -rad3, -rad3), "rot_max": (rad3, rad3, rad3), "spring_rot": (0.0, 0.0, 0.0),
        }
        joints = [_nj(0, 1), _nj(1, 2), _nj(0, 3), _nj(3, 4), _nj(4, 5), _nj(5, 6)]
        npos = [b["pos"] for b in bones]
        ext = sb.build_springs(
            {"bones": bones, "rigid_bodies": rbs, "joints": joints},
            [b["parent"] for b in bones], {}, {"hips": 0}, None, npos, 1.0, lambda p: p,
            lambda b: b, lambda n: npos[n],
            lambda nm, p, pos: (npos.append(pos), len(npos) - 1)[1],
            cfg=sb.SpringConfig(),
        )
        by = {sp["name"]: sp for sp in ext["springs"]}
        self.assertGreaterEqual(by["pin1"]["joints"][0]["dragForce"], 0.80)
        self.assertLess(by["long1"]["joints"][0]["dragForce"], 0.80)

        bones_l = [_bone("hips", -1, (0, 2.0, 0))]
        for i in range(12):
            bones_l.append(_bone("sk_%d" % i, i, (0, 1.9 - 0.07 * i, 0), tail=(0, -0.07, 0)))
        rbs_l = [_rb(i, bones_l[i]["pos"], mode=1, size=(0.02, 0, 0)) for i in range(1, 13)]
        npos_l = [b["pos"] for b in bones_l]
        ext_l = sb.build_springs(
            {"bones": bones_l, "rigid_bodies": rbs_l, "joints": []},
            [b["parent"] for b in bones_l], {}, {"hips": 0}, None, npos_l, 1.0, lambda p: p,
            lambda b: b, lambda n: npos_l[n],
            lambda nm, p, pos: (npos_l.append(pos), len(npos_l) - 1)[1],
            cfg=sb.SpringConfig(),
        )
        js_l = ext_l["springs"][0]["joints"]
        self.assertEqual(len(js_l) - 1, 12)
        self.assertLess(js_l[0]["dragForce"], 0.72)
        self.assertGreaterEqual(js_l[6]["dragForce"], 0.72)

    def test_guard5_ribbon_shrink_leg_col_prune_unreachable_and_parent_kept(self):
        bones = [
            _bone("hips", -1, (0.0, 1.0, 0.0)),
            _bone("head", 0, (0.0, 1.6, 0.0)),
            _bone("leftUpperLeg", 0, (0.1, 0.9, 0.0)),
            _bone("leg_helper", 2, (0.1, 0.7, 0.0)),
            _bone("bang_short", 1, (0.0, 1.6, 0.12), tail=(0.0, -0.08, 0.0)),
            _bone("long_hair_0", 1, (0.0, 1.6, -0.15)),
            _bone("long_hair_1", 5, (0.0, 1.1, -0.15), tail=(0.0, -0.45, 0.0)),
            _bone("LeftDressBow_0", 0, (0.1, 0.95, 0.10), tail=(0.0, -0.20, 0.0)),
            _bone("main_h0", 1, (-0.15, 1.6, -0.15)),
            _bone("main_h1", 8, (-0.15, 1.4, -0.15)),
            _bone("main_h2", 9, (-0.15, 1.2, -0.15)),
            _bone("main_h3", 10, (-0.15, 1.0, -0.15), tail=(0.0, -0.15, 0.0)),
            _bone("branch_h", 9, (-0.15, 1.35, -0.22), tail=(0.0, -0.10, 0.0)),
        ]
        rbs = [
            _rb(3, (0.1, 0.75, 0.0), mode=0, shape=2, size=(0.14, 0.4, 0.0), group=0),
            _rb(1, (0.0, 1.6, 0.0), mode=0, shape=0, size=(0.08, 0.0, 0.0), group=0),
            _rb(4, bones[4]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(5, bones[5]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(6, bones[6]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(7, bones[7]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(8, bones[8]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFE),
            _rb(9, bones[9]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF),
            _rb(10, bones[10]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF),
            _rb(11, bones[11]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF),
            _rb(12, bones[12]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF),
        ]
        npos = [b["pos"] for b in bones]
        ext = sb.build_springs(
            {"bones": bones, "rigid_bodies": rbs, "joints": []},
            [b["parent"] for b in bones], {}, {"hips": 0, "head": 1, "leftUpperLeg": 2},
            None, npos, 1.0, lambda p: p, lambda b: b, lambda n: npos[n],
            lambda nm, p, pos: (npos.append(pos), len(npos) - 1)[1],
            cfg=sb.SpringConfig(leg_proxy=False),
        )
        cgs = ext.get("colliderGroups", [])
        cols = ext.get("colliders", [])

        def col_nodes(sp_name):
            sp = next(s for s in ext["springs"] if s["name"] == sp_name)
            return [cols[ci]["node"] for g in sp.get("colliderGroups", ()) for ci in cgs[g]["colliders"]]

        self.assertNotIn(3, col_nodes("bang_short"))
        self.assertIn(1, col_nodes("bang_short"))
        self.assertIn(3, col_nodes("long_hair_0"))
        self.assertIn(3, col_nodes("LeftDressBow_0"))
        self.assertTrue(any(c["node"] == 3 and c["shape"]["capsule"]["radius"] < 0.14 for c in cols))
        self.assertEqual(col_nodes("main_h0"), [])
        self.assertEqual(col_nodes("branch_h"), [])


class AutoSpringAndSkirtEndToEndTest(ConvertBase):
    """无刚体自动补物理、裙摆腿部法线代理平移、平铺裙端到端（VRM 1.0 & 0.x）。"""

    def test_auto_spring(self):
        m = pmxio.read_pmx(self.pmx)
        m["rigid_bodies"], m["joints"] = [], []
        bare = os.path.join(self.tmp, "src", "nophys.pmx")
        pmxio.write_pmx(m, bare)
        out = os.path.join(self.tmp, "auto.vrm")
        pmx2vrm.convert(bare, out)
        s = self.assertValid(out)
        self.assertEqual(s["springs"], 1)
        self.assertGreaterEqual(s["colliders"], 5)
        out2 = os.path.join(self.tmp, "noauto.vrm")
        pmx2vrm.convert(bare, out2, auto_spring=False)
        self.assertNotIn("VRMC_springBone", vrmio.read_glb(out2)[0]["extensions"])

    def test_autophys_skips_face_when_hair_exists_and_covers_clothes(self):
        """autophys：存在显式头发骨时跳过头下五官/表情骨，同时覆盖裙摆/袖子/飘带/尾巴；无头发骨时兜底头下非五官骨。"""
        from convert.vrmconv import autophys

        def _b(name, parent, pos):
            return {"name": name, "name_en": name, "parent": parent, "pos": pos,
                    "tail_kind": 0, "tail": (0.0, -0.5, 0.0), "flag": 0x1E}

        bones = [
            _b("Hips", -1, (0, 10, 0)), _b("Spine", 0, (0, 11.5, 0)), _b("Chest", 1, (0, 13, 0)),
            _b("Head", 2, (0, 15.5, 0)),
            _b("hair_front", 3, (0, 15.6, -0.8)),
            _b("lip_upper", 3, (0, 15.1, -0.7)),
            _b("eyelid_L", 3, (0.3, 15.6, -0.7)),
            _b("custom_face_ctrl", 3, (0.1, 15.2, -0.6)),
            _b("skirt_front_01", 0, (0, 9.2, -0.8)),
            _b("sleeve_L_01", 2, (2.0, 13.0, 0.0)),
            _b("ribbon_back_01", 2, (0, 12.5, 1.0)),
            _b("tail_01", 0, (0, 9.8, 1.0)),
            _b("breast_L", 2, (0.5, 13.0, -0.6)),
        ]
        human_b = {"hips": 0, "spine": 1, "chest": 2, "head": 3}
        parents = [b["parent"] for b in bones]
        m = {"bones": bones, "vertices": [{"pos": (0, 0, 0)}, {"pos": (0, 17, 0)}], "rigid_bodies": []}
        n_dyn, n_col = autophys.synthesize(m, parents, {}, human_b)
        dyn_bones = {bones[rb["bone"]]["name"] for rb in m["rigid_bodies"] if rb["mode"] == 1}
        self.assertEqual(dyn_bones, {"hair_front", "skirt_front_01", "sleeve_L_01", "ribbon_back_01", "tail_01"})
        self.assertEqual(n_dyn, 5)
        self.assertGreaterEqual(n_col, 3)

        # 无任何头发命名骨时（如 Query 酱 H01_Front）：头下非五官骨自动兜底，五官骨仍跳过
        bones2 = [
            _b("Hips", -1, (0, 10, 0)), _b("Head", 0, (0, 15.5, 0)),
            _b("H01_Front", 1, (0, 15.6, -0.8)),
            _b("jaw", 1, (0, 15.0, -0.6)),
            _b("eyelid_R", 1, (-0.3, 15.6, -0.7)),
        ]
        m2 = {"bones": bones2, "vertices": [{"pos": (0, 0, 0)}, {"pos": (0, 17, 0)}], "rigid_bodies": []}
        autophys.synthesize(m2, [b["parent"] for b in bones2], {}, {"hips": 0, "head": 1})
        dyn2 = {bones2[rb["bone"]]["name"] for rb in m2["rigid_bodies"] if rb["mode"] == 1}
        self.assertEqual(dyn2, {"H01_Front"})

    def test_skirt_leg_proxy_shift_and_off(self):
        m = pmxio.read_pmx(self.pmx)
        _add_skirt(m)
        src = os.path.join(self.tmp, "src", "skirt.pmx")
        pmxio.write_pmx(m, src)

        def leg_shifts(out):
            g = vrmio.read_glb(out)[0]
            ext = g["extensions"]["VRMC_springBone"]
            leg = next(i for i, n in enumerate(g["nodes"]) if n.get("name") == "左足")
            caps = {i: c["shape"]["capsule"] for i, c in enumerate(ext["colliders"])
                    if c["node"] == leg and "capsule" in c["shape"]}
            orig = caps[min(caps)]
            res = {}
            for sp in ext["springs"]:
                if not sp["name"].startswith("後裙"):
                    continue
                ids = [i for gi in sp.get("colliderGroups", []) for i in ext["colliderGroups"][gi]["colliders"] if i in caps]
                self.assertEqual(len(ids), 1)
                res[sp["name"][2]] = [caps[ids[0]]["offset"][k] - orig["offset"][k] for k in range(3)]
            return res

        out_on = os.path.join(self.tmp, "skirt_on.vrm")
        pmx2vrm.convert(src, out_on)
        self.assertValid(out_on)
        d = leg_shifts(out_on)
        self.assertLess(d["A"][0], -0.03)
        self.assertGreater(d["B"][0], 0.03)
        for c in "AB":
            self.assertLess(abs(d[c][2]), 0.015)
            self.assertAlmostEqual(d[c][1], 0.0, places=6)

        out_off = os.path.join(self.tmp, "skirt_off.vrm")
        pmx2vrm.convert(src, out_off, spring_opts={"leg_proxy": False})
        for c in "AB":
            self.assertEqual(leg_shifts(out_off)[c], [0.0, 0.0, 0.0])

    def test_flat_skirt_end_to_end_vrm1_and_vrm0(self):
        """平铺裙摆（4圈×8列全挂ｽｶｰﾄ親）端到端在 VRM 1.0 和 0.x 均正确改挂成链并输出物理。"""
        cols, rows = 8, 4
        m = pmxio.read_pmx(self.pmx)
        B = m["bones"]
        idx = {b["name"]: i for i, b in enumerate(B)}
        flag = 0x0001 | 0x0002 | 0x0008 | 0x0010
        idx["ｽｶｰﾄ親"] = len(B)
        B.append({"name": "ｽｶｰﾄ親", "name_en": "", "pos": (0, 10.8, 0), "parent": idx["下半身"],
                  "layer": 0, "flag": flag, "tail": -1})
        rbi = {}
        for r in range(rows):
            for c in range(cols):
                a = 2 * math.pi * c / cols
                rad, y = 1.3 + 0.5 * r, 10.6 - 1.3 * r
                pos = (rad * math.sin(a), y, rad * math.cos(a))
                n = "ｽｶｰﾄ%d_%d" % (r, c)
                idx[n] = len(B)
                B.append({"name": n, "name_en": "", "pos": pos, "parent": idx["ｽｶｰﾄ親"],
                          "layer": 0, "flag": flag & ~0x0001, "tail": (0.0, 0.05, 0.03)})
                f = synth._box(m, pos, 0.2, idx[n])
                m["faces"] += f
                m["materials"].append(dict(m["materials"][0], name="裙_" + n, faces=len(f)))
                rbi[n] = len(m["rigid_bodies"])
                m["rigid_bodies"].append({
                    "name": n, "name_en": n, "bone": idx[n], "group": 0 if r == 0 else 3, "mask": 0xFFFF,
                    "shape": 0, "size": (0.3, 0, 0), "pos": pos, "rot": (0, 0, 0), "mass": 1.0,
                    "move_damp": 0.5, "rot_damp": 0.5, "repulsion": 0.0, "friction": 0.5, "mode": 0 if r == 0 else 1,
                })
        for r in range(1, rows):
            for c in range(cols):
                for nm, a_k, b_k in (
                    ("ｽｶｰﾄ↓_%d_%d" % (r, c), "ｽｶｰﾄ%d_%d" % (r - 1, c), "ｽｶｰﾄ%d_%d" % (r, c)),
                    ("ｽｶｰﾄ→_%d_%d" % (r, c), "ｽｶｰﾄ%d_%d" % (r, c), "ｽｶｰﾄ%d_%d" % (r, (c + 1) % cols)),
                ):
                    m["joints"].append({
                        "name": nm, "name_en": nm, "type": 0, "rb_a": rbi[a_k], "rb_b": rbi[b_k],
                        "pos": (0, 0, 0), "rot": (0, 0, 0), "move_min": (0, 0, 0), "move_max": (0, 0, 0),
                        "rot_min": (-0.5, -0.5, -0.5), "rot_max": (0.5, 0.5, 0.5),
                        "spring_move": (0, 0, 0), "spring_rot": (10, 10, 10),
                    })
        src = os.path.join(self.tmp, "src", "flat_skirt.pmx")
        pmxio.write_pmx(m, src)

        out1 = os.path.join(self.tmp, "flat_1.vrm")
        pmx2vrm.convert(src, out1, spec="1.0")
        self.assertValid(out1)
        g = vrmio.read_glb(out1)[0]
        n = g["nodes"]
        par = {ch: i for i, x in enumerate(n) for ch in x.get("children", [])}
        name = {x["name"]: i for i, x in enumerate(n)}
        for c in range(cols):
            for r in (2, 3):
                self.assertEqual(n[par[name["ｽｶｰﾄ%d_%d" % (r, c)]]]["name"], "ｽｶｰﾄ%d_%d" % (r - 1, c))
        springs = {s["name"]: [n[j["node"]]["name"] for j in s["joints"]]
                   for s in g["extensions"]["VRMC_springBone"]["springs"]}
        for c in range(cols):
            js = springs["ｽｶｰﾄ1_%d" % c]
            self.assertEqual(js[:3], ["ｽｶｰﾄ%d_%d" % (r, c) for r in (1, 2, 3)])
            self.assertLess(n[name[js[-1]]]["translation"][1], 0, js[-1])

        out0 = os.path.join(self.tmp, "flat_0.vrm")
        pmx2vrm.convert(src, out0, spec="0.x")
        self.assertValid(out0)
        g0 = vrmio.read_glb(out0)[0]
        roots = {g0["nodes"][r]["name"] for grp in g0["extensions"]["VRM"]["secondaryAnimation"]["boneGroups"]
                 for r in grp["bones"]}
        self.assertTrue({"ｽｶｰﾄ1_%d" % c for c in range(cols)} <= roots, roots)


class SpringV0Test(ConvertBase):
    """VRM 0.x secondaryAnimation：子树折叠、分叉并组、胶囊转球串与关闭开关。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        m = pmxio.read_pmx(cls.pmx)
        _add_skirt(m)
        B = m["bones"]
        idx = {b["name"]: i for i, b in enumerate(B)}

        def bone(name, parent, pos):
            idx[name] = len(B)
            B.append({
                "name": name, "name_en": "", "pos": pos, "parent": idx[parent],
                "layer": 0, "flag": 0x0001 | 0x0002 | 0x0008 | 0x0010, "tail": -1,
            })

        bone("髪2b", "髪2", (0, 15.0, 1.25))
        B[idx["髪3"]]["parent"] = idx["髪2b"]
        bone("髪飾り", "髪3", (0, 13.0, 1.9))
        bone("髪B", "髪2", (1.0, 14.6, 1.3))
        bone("髪B先", "髪B", (1.2, 12.8, 1.4))
        for name in ("髪2b", "髪飾り", "髪B"):
            f = synth._box(m, B[idx[name]]["pos"], 0.2, idx[name])
            m["faces"] += f
            m["materials"].append(dict(m["materials"][1], name="髪_" + name, faces=len(f)))
        rbi = {r["name"]: i for i, r in enumerate(m["rigid_bodies"])}
        rb0 = m["rigid_bodies"][rbi["髪2"]]
        for name in ("髪2b", "髪B"):
            m["rigid_bodies"].append(dict(rb0, name=name, name_en=name, bone=idx[name], pos=B[idx[name]]["pos"]))
            rbi[name] = len(m["rigid_bodies"]) - 1
        j0 = m["joints"][0]
        m["joints"] += [
            dict(j0, name="髪2-2b", rb_a=rbi["髪2"], rb_b=rbi["髪2b"]),
            dict(j0, name="髪2-B", rb_a=rbi["髪2"], rb_b=rbi["髪B"]),
        ]
        cls.pmx = os.path.join(cls.tmp, "src", "spring0.pmx")
        pmxio.write_pmx(m, cls.pmx)
        cls.v0 = os.path.join(cls.tmp, "s0.vrm")
        pmx2vrm.convert(cls.pmx, cls.v0, spec="0.x")
        cls.v1 = os.path.join(cls.tmp, "s1.vrm")
        pmx2vrm.convert(cls.pmx, cls.v1)

    @staticmethod
    def _node(g, name):
        return next(i for i, n in enumerate(g["nodes"]) if n.get("name") == name)

    def test_groups_and_folded_weights_and_colliders(self):
        s = self.assertValid(self.v0)
        g, b0 = vrmio.read_glb(self.v0)
        sa = g["extensions"]["VRM"]["secondaryAnimation"]
        roots = {g["nodes"][r]["name"] for grp in sa["boneGroups"] for r in grp["bones"]}
        self.assertEqual(roots, {"髪2", "後裙A0", "後裙B0"})
        self.assertEqual(s["springs"], 3)
        for grp in sa["boneGroups"]:
            self.assertIn("stiffiness", grp)
            self.assertNotIn("stiffness", grp)
            self.assertEqual(grp["center"], g["scenes"][0]["nodes"][0])
            self.assertEqual(grp["gravityDir"], {"x": 0.0, "y": -1.0, "z": 0.0})
        names = {n["name"] for n in g["nodes"]}
        self.assertFalse({"髪2b", "髪飾り"} & names)
        self.assertIn("髪先", names)
        h2 = self._node(g, "髪2")
        self.assertEqual(g["nodes"][h2]["children"][0], self._node(g, "髪3"))
        self.assertIn(self._node(g, "髪B"), g["nodes"][h2]["children"])

        g1, b1 = vrmio.read_glb(self.v1)
        w1, w0 = bone_weights(g1, b1), bone_weights(g, b0)
        self.assertAlmostEqual(w0["髪2"], w1["髪2"] + w1["髪2b"], places=3)
        self.assertAlmostEqual(w0["髪3"], w1["髪3"] + w1["髪飾り"] + w1["髪先"], places=3)
        self.assertNotIn("髪先", w0)
        self.assertAlmostEqual(w0["髪B"], w1["髪B"], places=3)
        self.assertAlmostEqual(sum(w0.values()), sum(w1.values()), places=2)
        self.assertIn("髪2b", {n["name"] for n in g1["nodes"]})

        leg = self._node(g, "左足")
        legs = [c for c in sa["colliderGroups"] if c["node"] == leg]
        self.assertTrue(legs)
        for c in legs:
            self.assertGreaterEqual(len(c["colliders"]), 3)
        for grp in sa["boneGroups"]:
            if g["nodes"][grp["bones"][0]]["name"].startswith("後裙"):
                self.assertTrue(any(sa["colliderGroups"][i]["node"] == leg for i in grp["colliderGroups"]))

    def test_to_secondary_shapes(self):
        nodes = [
            {"name": "root", "translation": [0, 0, 0], "children": [1, 3]},
            {"name": "a", "translation": [0, 1, 0], "children": [2]},
            {"name": "b", "translation": [0, -0.2, 0]},
            {"name": "leg", "translation": [0.1, 0.5, 0]},
        ]
        j = {"stiffness": 1.0, "gravityPower": 0.0, "dragForce": 0.4, "hitRadius": 0.05}
        ext = {
            "springs": [{"name": "s", "joints": [dict(j, node=1), dict(j, node=2)], "colliderGroups": [0]}],
            "colliders": [
                {"node": 3, "shape": {"capsule": {"offset": [0, 0, 0.1], "tail": [0, 0.2, 0.1], "radius": 0.05}}},
                {"node": 0, "shape": {"sphere": {"offset": [0, 0.8, 0], "radius": 0.08}}},
            ],
            "colliderGroups": [{"colliders": [0, 1]}],
        }
        sa = springbone_v0.to_secondary(ext, nodes, center=0)
        cap = sa["colliderGroups"][0]
        self.assertEqual(len(cap["colliders"]), 5)
        self.assertEqual([c["offset"]["z"] for c in cap["colliders"]], [-0.1] * 5)
        self.assertEqual([c["offset"]["y"] for c in cap["colliders"]], [0.0, 0.05, 0.1, 0.15, 0.2])
        self.assertEqual(len(sa["colliderGroups"]), 1)
        grp = sa["boneGroups"][0]
        self.assertEqual((grp["bones"], grp["colliderGroups"], grp["center"]), ([1], [0], 0))
        self.assertEqual(grp["stiffiness"], 1.0)

    def test_spring_off(self):
        out = self.convert("s0off", spec="0.x", spring=False)
        g, _ = vrmio.read_glb(out)
        self.assertEqual(g["extensions"]["VRM"]["secondaryAnimation"]["boneGroups"], [])
        self.assertIn("髪2b", {n["name"] for n in g["nodes"]})

    def test_v0_7class_and_custom_short_skirt_rule_schema(self):
        """VRM 0.x 端到端 7 类物理 + 自定义规则（含 short_skirt_* 覆写）通过官方 VRM 0.0 Schema 且生效。"""
        from convert import rules as _rules
        m = pmxio.read_pmx(self.pmx)
        B = m["bones"]
        idx = {b["name"]: i for i, b in enumerate(B)}
        rbi = {r["name"]: i for i, r in enumerate(m["rigid_bodies"])}
        rb_t = m["rigid_bodies"][rbi["髪2"]]
        j_t = m["joints"][0]

        def add_chain(prefix, parent_name, p0, p1):
            b0 = len(B)
            B.append({"name": prefix + "0", "name_en": prefix + "0", "pos": p0, "parent": idx[parent_name],
                      "layer": 0, "flag": 0x001F, "tail_kind": 1, "tail": b0 + 1})
            B.append({"name": prefix + "1", "name_en": prefix + "1", "pos": p1, "parent": b0,
                      "layer": 0, "flag": 0x001E, "tail_kind": 0, "tail": (0, -0.5, 0)})
            idx[prefix + "0"], idx[prefix + "1"] = b0, b0 + 1
            for nm in (prefix + "0", prefix + "1"):
                f = synth._box(m, B[idx[nm]]["pos"], 0.15, idx[nm])
                m["faces"] += f
                m["materials"].append(dict(m["materials"][1], name="m_" + nm, faces=len(f)))
            r0 = len(m["rigid_bodies"])
            m["rigid_bodies"].append(dict(rb_t, name=prefix + "0", name_en=prefix + "0", bone=b0, pos=p0))
            m["rigid_bodies"].append(dict(rb_t, name=prefix + "1", name_en=prefix + "1", bone=b0 + 1, pos=p1))
            m["joints"].append(dict(j_t, name="j_" + prefix, rb_a=r0, rb_b=r0 + 1))

        # 短裙（链长 ~0.08m < 0.25m）、飘带、袖子、尾巴、胸
        add_chain("短裙_", "下半身", (0.5, 9.5, -0.6), (0.5, 9.0, -0.6))
        add_chain("リボン_", "上半身", (0.0, 12.5, 1.0), (0.0, 11.2, 1.2))
        add_chain("袖_", "左腕", (3.0, 13.0, 0.0), (3.2, 11.6, 0.0))
        add_chain("尻尾_", "下半身", (0.0, 9.8, 1.0), (0.0, 8.6, 2.2))
        add_chain("胸_", "上半身", (0.5, 13.0, -0.7), (0.5, 12.6, -1.0))

        src7 = os.path.join(self.tmp, "src", "seven_v0.pmx")
        pmxio.write_pmx(m, src7)
        rs = _rules.RuleSet(_rules.merge_data(_rules.default_raw(), {
            "version": 1,
            "physics": {"guards": {"short_skirt_drag": 0.91, "short_skirt_omega": 0.45}},
        }))
        out = os.path.join(self.tmp, "seven_v0.vrm")
        pmx2vrm.convert(src7, out, spec="0.x", rules=rs)
        self.assertValid(out)
        g = vrmio.read_glb(out)[0]
        sa = g["extensions"]["VRM"]["secondaryAnimation"]
        by_root = {g["nodes"][b]["name"]: grp for grp in sa["boneGroups"] for b in grp["bones"]}
        for expected in ("髪2", "短裙_0", "リボン_0", "袖_0", "尻尾_0"):
            self.assertIn(expected, by_root, sorted(by_root))
        self.assertGreaterEqual(by_root["短裙_0"]["dragForce"], 0.90)


class MaskSplitChainTest(ConvertBase):
    """E7：按 PMX 刚体碰撞掩码边界切分 SpringBone 链（含抽稀保留、与父子重叠解耦及 VRM 0.x 自动合并）。"""

    def test_collision_runs_and_decimate_mask_boundary(self):
        self.assertEqual(sb._collision_runs([]), [])
        self.assertEqual(sb._collision_runs([(1,), (1,), (1,)]), [(0, 3)])
        self.assertEqual(sb._collision_runs([(), (1, 2), (1, 2), (2,)]), [(0, 1), (1, 3), (3, 4)])

        chain_bones = [0, 1, 2, 3]
        pos = {0: (0.0, 0.0, 0.0), 1: (0.0, -0.04, 0.0), 2: (0.0, -0.08, 0.0), 3: (0.0, -0.18, 0.0)}
        masks = {0: (), 1: (10,), 2: (10,), 3: (20,)}
        # 1 距离 0 仅 4 cm (< 12 cm)，因掩码变化必须保留；3 距离尾端仅 2 cm (< 6 cm)，因掩码变化不可被尾端合并
        kept, segs = sb._decimate_chain(chain_bones, pos, (0.0, -0.20, 0.0), seg_min=0.12, mask_fn=masks.get)
        self.assertEqual(kept, [0, 1, 3])
        self.assertEqual(segs, [[0], [1, 2], [3]])

    def test_build_springs_splits_at_collider_mask_boundary_v1_and_v0(self):
        m = pmxio.read_pmx(self.pmx)
        B = m["bones"]
        idx = {b["name"]: i for i, b in enumerate(B)}
        rbi = {r["name"]: i for i, r in enumerate(m["rigid_bodies"])}
        hips_i = idx["下半身"]
        leg_i = idx["左足"]

        # 放一个干净的左腿碰撞体在 group=2（不与裙片静止重叠）与一个静止重叠的胯部碰撞体在 group=3
        rb_col = dict(m["rigid_bodies"][rbi["髪2"]], mode=0, shape=0, rot=(0.0, 0.0, 0.0), mask=0xFFFF)
        m["rigid_bodies"].append(dict(rb_col, name="左腿碰撞", name_en="leg_col", bone=leg_i,
                                      group=2, size=(0.4, 0.0, 0.0), pos=(1.0, 7.0, 0.0)))
        m["rigid_bodies"].append(dict(rb_col, name="重叠碰撞", name_en="overlap_col", bone=hips_i,
                                      group=3, size=(1.5, 0.0, 0.0), pos=(1.0, 8.2, -1.2)))

        # 3 节裙摆链：第 0 节掩码屏蔽 group 2（只含重叠碰撞 group 3），第 1/2 节掩码同时允许 group 2 与 group 3
        b0 = len(B)
        coords = [(1.0, 9.2, -1.2), (1.0, 8.2, -1.2), (1.0, 7.0, -1.2)]
        for k, p in enumerate(coords):
            B.append({
                "name": "掩码裙_%d" % k, "name_en": "mask_skirt_%d" % k, "pos": p,
                "parent": hips_i if k == 0 else b0 + k - 1,
                "layer": 0, "flag": 0x001E, "tail_kind": 0, "tail": (0.0, -1.0, 0.0),
            })
            f = synth._box(m, p, 0.15, b0 + k)
            m["faces"] += f
            m["materials"].append(dict(m["materials"][1], name="ms_%d" % k, faces=len(f)))
        rb_tmpl = m["rigid_bodies"][rbi["髪2"]]
        rb_start = len(m["rigid_bodies"])
        for k, p in enumerate(coords):
            mask = (1 << 3) if k == 0 else ((1 << 2) | (1 << 3))
            m["rigid_bodies"].append(dict(rb_tmpl, name="掩码裙_%d" % k, name_en="mask_skirt_%d" % k,
                                          bone=b0 + k, group=4, mask=mask, pos=p))
        j0 = m["joints"][0]
        m["joints"] += [
            dict(j0, name="ms_0_1", rb_a=rb_start, rb_b=rb_start + 1),
            dict(j0, name="ms_1_2", rb_a=rb_start + 1, rb_b=rb_start + 2),
        ]
        src = os.path.join(self.tmp, "src", "mask_split.pmx")
        os.makedirs(os.path.dirname(src), exist_ok=True)
        pmxio.write_pmx(m, src)

        # VRM 1.0：按掩码切为两段（上游配独立虚拟尾节点，符合 VRM 1.0 禁止跨链重用节点的规范，
        # 且下游首节点 掩码裙_1 仍直接挂在 掩码裙_0 下）；第 0 段无碰撞体（group 3 重叠被舍弃），
        # 第 1 段应保留 group 2（不被第 0 段空掩码误过滤），同时跳过上游因重叠舍弃的 group 3
        out1 = os.path.join(self.tmp, "mask_split_1.vrm")
        pmx2vrm.convert(src, out1, spec="1.0")
        self.assertValid(out1)
        g1 = vrmio.read_glb(out1)[0]
        ext1 = g1["extensions"]["VRMC_springBone"]
        by_name = {sp["name"]: sp for sp in ext1["springs"]}
        self.assertIn("掩码裙_0", by_name)
        self.assertIn("掩码裙_1", by_name)
        s0, s1 = by_name["掩码裙_0"], by_name["掩码裙_1"]
        n0 = s0["joints"][0]["node"]
        n0_tail = s0["joints"][-1]["node"]
        n1 = s1["joints"][0]["node"]
        self.assertNotEqual(n0_tail, n1)
        self.assertEqual(g1["nodes"][n1]["name"], "掩码裙_1")
        self.assertIn(n1, g1["nodes"][n0].get("children", []))
        self.assertIn(n0_tail, g1["nodes"][n0].get("children", []))
        self.assertEqual(g1["nodes"][n0_tail]["translation"], g1["nodes"][n1]["translation"])
        self.assertFalse(s0.get("colliderGroups"))
        self.assertTrue(s1.get("colliderGroups"))
        cgs = ext1["colliderGroups"]
        cols = ext1["colliders"]
        s1_col_nodes = {g1["nodes"][cols[ci]["node"]]["name"]
                        for cg in s1["colliderGroups"] for ci in cgs[cg]["colliders"]}
        self.assertIn("左足", s1_col_nodes)
        self.assertNotIn("下半身", s1_col_nodes)

        # VRM 0.x：同一拓扑链的两段自动合并回 1 个根在 掩码裙_0 的 boneGroup，且清理切分虚拟尾节点
        out0 = os.path.join(self.tmp, "mask_split_0.vrm")
        pmx2vrm.convert(src, out0, spec="0.x")
        self.assertValid(out0)
        g0 = vrmio.read_glb(out0)[0]
        roots0 = [g0["nodes"][b]["name"] for grp in g0["extensions"]["VRM"]["secondaryAnimation"]["boneGroups"]
                  for b in grp["bones"]]
        self.assertIn("掩码裙_0", roots0)
        self.assertNotIn("掩码裙_1", roots0)
        self.assertFalse(any(nd.get("name", "").endswith("_split_tail") for nd in g0["nodes"]))


if __name__ == "__main__":
    unittest.main()
