# -*- coding: utf-8 -*-
"""convert/vrmconv/springbone.py 纯计算管线、策略表、碰撞体仓库与副作用隔离的单元测试。"""
import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from convert.vrmconv import springbone as sb  # noqa: E402


def _bone(name, parent, pos, tail=(0.0, 0.0, 0.0), tail_kind=0):
    return {"name": name, "name_en": "", "parent": parent, "pos": tuple(pos),
            "tail_kind": tail_kind, "tail": tail}


def _rb(bone, pos, mode=1, shape=0, size=(0.3, 0.0, 0.0), group=1, mask=0xFFFF, rot=(0.0, 0.0, 0.0)):
    return {"name": "rb_%d" % bone, "name_en": "", "bone": bone, "group": group, "mask": mask,
            "shape": shape, "size": size, "pos": tuple(pos), "rot": rot,
            "mass": 1.0, "move_damp": 0.5, "rot_damp": 0.5, "repulsion": 0.0, "friction": 0.5, "mode": mode}


def _joint(ra, rb):
    return {"name": "j_%d_%d" % (ra, rb), "name_en": "", "type": 0, "rb_a": ra, "rb_b": rb}


class PolicyConfigTest(unittest.TestCase):
    def test_from_legacy_defaults_match_policy_table(self):
        cfg = sb.SpringConfig.from_legacy()
        self.assertEqual(cfg.policies, sb.DEFAULT_POLICIES)
        self.assertTrue(cfg.include_lower)
        self.assertEqual(cfg.stiffness_mul, 1.0)
        self.assertTrue(cfg.leg_proxy)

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
        self.assertEqual(cfg.policies["arm"].omega, 0.2)         # omega_limb=None 回退到 omega
        self.assertEqual(cfg.policies["arm"].drag, 0.8)
        self.assertEqual(cfg.policies["arm"].gravity, 0.05)      # gravity_limb=None 回退到 gravity
        self.assertEqual(cfg.policies["arm"].min_len, 0.15)      # max(min_chain_len, limb_min_len)
        self.assertEqual(cfg.policies["leg"].min_len, 0.15)
        self.assertTrue(cfg.policies["arm"].collide)
        self.assertFalse(cfg.leg_proxy)


class FlatLinkAndDiscoveryTest(unittest.TestCase):
    def _flat_skirt_data(self, cols=8, rows=3, mixed=False, root_y=9.8, base_rad=1.2, drad=0.4, dy=1.2, tilt=0.0):
        # 0: hips, 1: skirt_root; 下面 rows × cols 根全部直接挂在 1 下
        bones = [_bone("hips", -1, (0.0, 10.0, 0.0)), _bone("skirt_root", 0, (0.0, root_y, 0.0))]
        parents = [-1, 0]
        rbs = []
        rbi = {}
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
            # 组里放一根正常父子骨：整组不按关节连链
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
        self.assertEqual(len(link), 16)                          # 后两圈 2 × 8 根各自连到上一圈同列
        for c in range(8):
            self.assertEqual(link[rbs[rbi[(1, c)]]["bone"]], rbs[rbi[(0, c)]]["bone"])
            self.assertEqual(link[rbs[rbi[(2, c)]]["bone"]], rbs[rbi[(1, c)]]["bone"])

        _, parents_m, children_m, bpos_m, rbs_m, joints_m, dyn_m, _ = self._flat_skirt_data(mixed=True)
        self.assertEqual(sb._link_flat_bones(dyn_m, parents_m, children_m, bpos_m, rbs_m, joints_m), {})

    def test_link_flat_bones_low_parent_and_wide_waist(self):
        """低父骨（如 全ての親 y=0）与同高宽腰围父骨下，平铺裙摆纵向链仍应全连，且微斜顶圈横向不误连。"""
        for kw in (dict(root_y=0.0, tilt=0.4),
                   dict(root_y=9.5, base_rad=3.0, drad=0.0, dy=1.0, tilt=0.2)):
            _, parents, children, bpos, rbs, joints, dyn, rbi = self._flat_skirt_data(cols=8, rows=3, **kw)
            link = sb._link_flat_bones(dyn, parents, children, bpos, rbs, joints)
            self.assertEqual(len(link), 16, kw)
            for c in range(8):
                self.assertNotIn(rbs[rbi[(0, c)]]["bone"], link, kw)
                self.assertEqual(link[rbs[rbi[(1, c)]]["bone"]], rbs[rbi[(0, c)]]["bone"], kw)
                self.assertEqual(link[rbs[rbi[(2, c)]]["bone"]], rbs[rbi[(1, c)]]["bone"], kw)

    def test_discover_chains_classification_and_branching(self):
        # 0 hips(y=10), 1 spine(y=12), 2 head(y=15), 3 leftUpperArm(y=14), 4 leftUpperLeg(y=9.5)
        # 5->6->7(主分支更深) 与 5->8(短分支) 挂在 head 下 → hair
        # 9->10 挂在 spine 下但 10 垂到 y=8 < hips_y → skirt
        # 11->12 挂在 spine 下、最低 y=11 >= hips_y → hair
        # 13 挂在 leftUpperArm 下 → arm；14 挂在 leftUpperLeg 下 → leg
        parents = [-1, 0, 1, 1, 0, 2, 5, 6, 5, 1, 9, 1, 11, 3, 4]
        bpos = [(0, 10, 0), (0, 12, 0), (0, 15, 0), (2, 14, 0), (1, 9.5, 0),
                (0, 15, 1), (0, 13, 1), (0, 11, 1), (0, 14, 1.5),
                (0, 12, 1), (0, 8, 1),
                (0, 12, -1), (0, 11, -1),
                (2.5, 13, 0), (1.2, 8.5, 0)]
        human_b = {"hips": 0, "spine": 1, "head": 2, "leftUpperArm": 3, "leftUpperLeg": 4}
        vrm_of = {v: k for k, v in human_b.items()}
        dyn = {b: b for b in range(5, 15)}

        chains, skipped, _ = sb._discover_chains(len(parents), dyn, parents, {}, bpos, human_b, vrm_of, True)
        self.assertEqual(skipped, 0)
        by_root = {c.bones[0]: c for c in chains}
        self.assertEqual(by_root[5].bones, [5, 6, 7])            # 更深的子树优先
        self.assertEqual(by_root[8].bones, [8])
        self.assertEqual(by_root[5].kind, "hair")
        self.assertEqual(by_root[9].kind, "skirt")               # 挂躯干但垂过胯部 → skirt
        self.assertEqual(by_root[11].kind, "hair")
        self.assertEqual(by_root[13].kind, "arm")
        self.assertEqual(by_root[14].kind, "leg")

        chains_no_skirt, skipped2, _ = sb._discover_chains(
            len(parents), dyn, parents, {}, bpos, human_b, vrm_of, False)
        self.assertEqual(skipped2, 1)
        self.assertNotIn(9, {c.bones[0] for c in chains_no_skirt})

    def test_low_anchor_flat_skirt_classified_as_skirt(self):
        """平铺裙骨挂在非 humanoid 根骨（全ての親，anc==''）下且垂到胯部以下时，应归类为 skirt。"""
        bones, parents, children, bpos, rbs, joints, dyn, _ = self._flat_skirt_data(cols=8, rows=3, root_y=0.0)
        # 0: 全ての親(未进 human_b), 1: skirt_root 挂在 0 下, 2: hips(仅用于提供 hips_y)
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
        """裙摆 1→2 分叉末节（约 2.5 cm）不被当作短链丢弃，且等深分叉时主链优先走正下方更近的子骨。"""
        # 0: hips(y=10); 主链 1(y=9.5)->2(y=8.5)->分叉 3(斜向 6cm) 与 4(正下方 2.5cm);
        # 另挂一个独立 2.5cm 根短链 5（不是分叉）用于确认独立短链仍被跳过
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
        self.assertIn("sk3_diag", names)           # 分叉短节（2.5 cm）保留
        self.assertNotIn("tiny_root", names)       # 独立短根链（2.5 cm）仍跳过
        self.assertIn("sk3_straight_tail", added)  # 主链走正下方更近的 sk3_straight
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
        m2 = bank.moved(1, (0.012, 0.0, 0.0), 0.005)             # 同样取整到 0.01 → 共用
        self.assertEqual(m1, m2)
        s1 = bank.shrunk(m1, 0.123)                              # 向下取 5mm → 0.120
        s2 = bank.shrunk(m1, 0.124)
        self.assertEqual(s1, s2)
        self.assertAlmostEqual(bank.items[s1].radius, 0.12, places=6)

        # 只引用 s1，不引用 m1 和原始 c0：export 必须保序留下 c0、c1，并删掉未被引用的 m1
        self.assertEqual(bank.groups_for([s1]), [0])
        cols, grps = bank.export()
        self.assertEqual(len(cols), 3)                           # c0, c1, s1
        self.assertEqual(cols[0]["node"], 1)
        self.assertEqual(cols[1]["node"], 2)
        self.assertEqual(grps, [{"name": "pmx_collision_0", "colliders": [2]}])

    def test_decimate_chain_and_trailing_merge(self):
        # 节点沿 -Y：0(0.00), 1(-0.05 跳过), 2(-0.14 保留), 3(-0.27 保留), tpos(-0.30 距 3 仅 0.03 < 0.06 → 合并 3)
        chain_bones = [10, 11, 12, 13]
        pos = {10: (0.0, 0.0, 0.0), 11: (0.0, -0.05, 0.0), 12: (0.0, -0.14, 0.0), 13: (0.0, -0.27, 0.0)}
        kept, segs = sb._decimate_chain(chain_bones, pos, (0.0, -0.30, 0.0), seg_min=0.12)
        self.assertEqual(kept, [10, 12])
        self.assertEqual(segs, [[10, 11], [12, 13]])


class BugFixRegressionTest(unittest.TestCase):
    def test_hit_radius_shrink_is_order_independent_and_counts_joints_once(self):
        # 2 节链：根 (0, 1.0, 0) → 尾 (0, 0.8, 0)；初始 hitRadius 应为 0.045 (skirt)
        # 两个球碰撞体距尾端的间隙分别为 0.030 与 0.028（差在 10% 以内，旧循环会依赖顺序）
        def run_with_order(col_rbs):
            bones = [_bone("hips", -1, (0.0, 1.0, 0.0)), _bone("sk0", 0, (0.0, 1.0, 0.0), tail=(0.0, -0.2, 0.0))]
            rbs = [_rb(1, (0.0, 1.0, 0.0), mode=1, size=(0.045, 0.0, 0.0))] + col_rbs
            model = {"bones": bones, "rigid_bodies": rbs, "joints": []}
            logs = []
            added = []
            ext = sb.build_springs(
                model, [-1, 0], {}, {"hips": 0}, None, [b["pos"] for b in bones], 1.0, lambda p: p,
                lambda b: b, lambda n: bones[n]["pos"],
                lambda name, par, pos: (added.append((name, par, pos)), 2)[1],
                cfg=sb.SpringConfig(leg_proxy=False), log=lambda m, t=None: logs.append(m),
            )
            return ext["springs"][0]["joints"][0]["hitRadius"], logs

        col_a = _rb(0, (0.130, 0.8, 0.0), mode=0, size=(0.100, 0.0, 0.0), group=0)   # clearance = 0.030
        col_b = _rb(0, (-0.128, 0.8, 0.0), mode=0, size=(0.100, 0.0, 0.0), group=0)  # clearance = 0.028
        r_ab, logs_ab = run_with_order([col_a, col_b])
        r_ba, logs_ba = run_with_order([col_b, col_a])
        self.assertEqual(r_ab, round(0.028 * 0.9, 5))
        self.assertEqual(r_ab, r_ba)
        self.assertTrue(any("缩小 1 个节点的碰撞半径" in m for m in logs_ab), logs_ab)
        self.assertTrue(any("缩小 1 个节点的碰撞半径" in m for m in logs_ba), logs_ba)

    def test_include_lower_false_does_not_mutate_flat_skirt_tree(self):
        # 只有平铺裙摆的模型在 include_lower=False 时返回 None，且绝不能调用 set_parent 或 add_node
        bones, parents, _, bpos, rbs, joints, _, _ = FlatLinkAndDiscoveryTest()._flat_skirt_data(cols=8, rows=3)
        model = {"bones": bones, "rigid_bodies": rbs, "joints": joints}
        reparented, added, logs = [], [], []
        ext = sb.build_springs(
            model, parents, {}, {"hips": 0}, None, bpos, 0.08, lambda p: tuple(x * 0.08 for x in p),
            lambda b: b, lambda n: tuple(x * 0.08 for x in bpos[n]),
            lambda name, par, pos: (added.append((name, par, pos)), len(bones) + len(added))[1],
            cfg=sb.SpringConfig(include_lower=False),
            set_parent=lambda child, par: reparented.append((child, par)),
            log=lambda m, t=None: logs.append(m),
        )
        self.assertIsNone(ext)
        self.assertEqual(reparented, [])
        self.assertEqual(added, [])
        self.assertTrue(any("没有可输出的链" in m for m in logs), logs)
        self.assertFalse(any("改挂成父子" in m for m in logs), logs)

    def test_count_cross_joints_ignores_same_bone_rigid_bodies(self):
        rbs = [_rb(2, (0, 0, 0), mode=1), _rb(2, (0, 0, 0), mode=1), _rb(3, (0, 0, 0), mode=1)]
        dyn = {2: 0, 3: 2}
        joints = [_joint(0, 1), _joint(0, 2)]                    # 0-1 同骨不算；0-2 跨链算 1 个
        self.assertEqual(sb._count_cross_joints(joints, rbs, dyn, 4, lambda b: -1), 1)

    def test_dropped_proxied_leg_collider_not_counted_as_proxy(self):
        # 腿胶囊离裙链极近（静止重叠）且 shrink_leg_col=False → 平移后依然被丢弃，proxy 计数应为 0
        bones = [
            _bone("hips", -1, (0.0, 1.0, 0.0)),
            _bone("leftUpperLeg", 0, (0.1, 0.9, 0.0)),
            _bone("sk0", 0, (0.05, 0.95, 0.12)),
            _bone("sk1", 2, (0.05, 0.75, 0.12), tail=(0.0, -0.15, 0.0)),
        ]
        # 腿胶囊半径 0.25，覆盖裙链尾端 (0.05, 0.75, 0.12) → minc < 0，且 shrink_leg_col=False 会丢弃
        rbs = [
            _rb(1, (0.1, 0.75, 0.0), mode=0, shape=2, size=(0.25, 0.6, 0.0), group=0),
            _rb(2, (0.05, 0.95, 0.12), mode=1, size=(0.03, 0.0, 0.0)),
            _rb(3, (0.05, 0.75, 0.12), mode=1, size=(0.03, 0.0, 0.0)),
        ]
        model = {"bones": bones, "rigid_bodies": rbs, "joints": []}
        cloth = ([(0.0, 0.0, 1.0)] * 4, [[(2, 1.0)], [(2, 1.0)], [(3, 1.0)], [(3, 1.0)]], lambda n: n)
        logs = []
        added = []
        ext = sb.build_springs(
            model, [-1, 0, 0, 2], {}, {"hips": 0, "leftUpperLeg": 1}, None,
            [b["pos"] for b in bones], 1.0, lambda p: p,
            lambda b: b, lambda n: bones[n]["pos"],
            lambda name, par, pos: (added.append(name), 4)[1],
            cfg=sb.SpringConfig(shrink_leg_col=False, leg_proxy=True),
            cloth=cloth, log=lambda m, t=None: logs.append(m),
        )
        self.assertIsNotNone(ext)
        self.assertFalse(any("按裙片朝向修正" in m for m in logs), logs)
        self.assertTrue(any("取消 1 处链与碰撞体的碰撞" in m for m in logs), logs)


if __name__ == "__main__":
    unittest.main()
