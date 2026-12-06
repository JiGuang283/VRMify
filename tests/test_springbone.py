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


class SevenClassAndGuardsTest(unittest.TestCase):
    def test_seven_class_nfkc_priority_and_gates(self):
        # 0 hips(y=10), 1 chest(y=13), 2 head(y=16), 3 leftUpperArm(y=14), 4 leftLowerLeg(y=5)
        bones = [
            _bone("hips", -1, (0, 10, 0)),
            _bone("chest", 0, (0, 13, 0)),
            _bone("head", 1, (0, 16, 0)),
            _bone("leftUpperArm", 1, (2, 14, 0)),
            _bone("leftLowerLeg", 0, (1, 5, 0)),
            _bone("Ctr_L_Pigtail_01", 2, (0, 16, -1), tail=(0, -2, 0)),     # 5: head 下马尾 → hair
            _bone("Head_bell_01", 2, (0, 16, 1), tail=(0, -1, 0)),          # 6: head 下头铃 → hair
            _bone("左袖子_0_6", 1, (1, 13, 0), tail=(0, -3, 0)),             # 7: chest 下袖子 → arm
            _bone("HairBowD_0", 1, (0, 13, -1), tail=(0, -1, 0)),           # 8: wd_ 需左边界 → ribbon 而非 arm
            _bone("左胸", 1, (0.5, 13, 0.5), tail=(0, 0, 1.3)),              # 9: 1骨 13cm <= 18cm → bust
            _bone("左胸ﾘﾎﾞﾝ", 1, (0.5, 13, 0.6), tail=(0, -1, 0)),           # 10: 半角 NFKC 命中 ribbon → ribbon
            _bone("左胸上2", 1, (-0.5, 13, 0.5), tail=(0, -0.5, 0)),         # 11..14: 4骨 > bust_max_bones → 拒 bust
            _bone("chest_sub1", 11, (-0.5, 12.5, 0.5)),
            _bone("chest_sub2", 12, (-0.5, 12.0, 0.5)),
            _bone("chest_sub3", 13, (-0.5, 11.5, 0.5), tail=(0, -0.5, 0)),
            _bone("LeftDressBowA_0_1", 0, (0, 9.5, -1), tail=(0, -3, 0)),   # 15: ribbon 优先于 skirt
            _bone("pfd_0_1", 0, (0, 9.5, -1.2), tail=(0, -4, 0)),           # 16: tail_cape
            _bone("Dress_0_0", 0, (0, 9.5, 1), tail=(0, -4, 0)),            # 17: skirt
            _bone("左鞋带1", 4, (1, 3, 0.5), tail=(0, -0.9, 0)),             # 18: leg
            _bone("左ふくらはぎ", 4, (1, 4, -0.3), tail=(0, -0.8, 0)),        # 19: 腿部软组织 → skip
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
        self.assertEqual(by[5], "hair")
        self.assertEqual(by[6], "hair")
        self.assertEqual(by[7], "arm")
        self.assertEqual(by[8], "ribbon")
        self.assertEqual(by[9], "bust")
        self.assertEqual(by[10], "ribbon")
        self.assertEqual(by[11], "hair")
        self.assertEqual(by[15], "ribbon")
        self.assertEqual(by[16], "tail_cape")
        self.assertEqual(by[17], "skirt")
        self.assertEqual(by[18], "leg")
        self.assertNotIn(19, by)

    def test_guard1_verlet_cap_guard2_hit_ratio_and_short_skirt_softening(self):
        # 1) 5x 滑块倍率下，Guard 1 按球面归一化方程 max_osc_hz=8.0 封顶，且随 drag 单调放宽，None 可关闭
        self.assertGreater(sb._max_omega_for_hz(0.96, 8.0), sb._max_omega_for_hz(0.80, 8.0))
        self.assertGreater(sb._max_omega_for_hz(0.80, 8.0), sb._max_omega_for_hz(0.64, 8.0))
        pol = sb.DEFAULT_POLICIES["hair"]
        guards = sb.SpringGuards(max_osc_hz=8.0, hit_len_ratio=0.72)
        rbs = [_rb(1, (0, 0, 0), mode=1, size=(0.05, 0, 0))]
        jt = sb._segment_joint([1], 0.04, pol, stiffness_mul=5.0, dyn={1: 0}, rbs=rbs, scale=1.0, guards=guards)
        max_stiff = sb._max_omega_for_hz(pol.drag, 8.0) * 0.04 * 60.0
        self.assertAlmostEqual(jt["stiffness"], round(max_stiff, 4), places=3)
        # Guard 1 传 None 关闭时，stiffness 不再被 max_osc_hz 截断
        jt_off = sb._segment_joint([1], 0.04, pol, stiffness_mul=5.0, dyn={1: 0}, rbs=rbs, scale=1.0,
                                   guards=sb.SpringGuards(max_osc_hz=None, hit_len_ratio=None))
        self.assertGreater(jt_off["stiffness"], jt["stiffness"])
        self.assertAlmostEqual(jt_off["hitRadius"], 0.05, places=5)
        # Guard 2：4 cm 节的碰撞半径被限制在 0.04 * 0.72 = 0.0288（不大于节长）
        self.assertAlmostEqual(jt["hitRadius"], round(0.04 * 0.72, 5), places=5)

        # 2) 短裙饰（总长 7.7 cm < short_skirt_len=0.10）自动按配置降刚度提阻尼缩球；short_skirt_len=None 可关闭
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
        from convert import rules as rules_mod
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
        """hips 下尻肉/臀肉应跳过；英文短词边界防误伤 Skirt_Swing/Detail/Belly/Panties 同时保留真实命名；
        _build_joint_limits 支持反向刚体序与 alias 归一。"""
        bones = [
            _bone("hips", -1, (0, 10, 0)),
            _bone("chest", 0, (0, 13, 0)),
            _bone("尻肉_L", 0, (0.5, 9.5, -0.5), tail=(0, -0.8, 0)),            # 2: hips 软组织 → skip
            _bone("Skirt_Swing_01", 0, (0, 9.5, 1.0), tail=(0, -3, 0)),         # 3: 防误判 tail_cape → skirt
            _bone("Skirt_Detail_01", 0, (0, 9.5, 1.2), tail=(0, -3, 0)),        # 4: 防误判 tail_cape → skirt
            _bone("Belly_Cloth_01", 0, (0, 9.5, 1.4), tail=(0, -3, 0)),         # 5: 防误判 ribbon → skirt
            _bone("Panties_01", 0, (0, 9.5, 1.6), tail=(0, -3, 0)),             # 6: 防误判 ribbon → skirt
            _bone("Bone_BowknotC01_L", 0, (0, 9.5, -1.0), tail=(0, -2, 0)),     # 7: 蝴蝶结 → ribbon
            _bone("DressTie_1", 0, (0, 9.5, -1.2), tail=(0, -2, 0)),            # 8: 驼峰 Tie → ribbon
            _bone("Ctr_Skin_Bag_01", 0, (0, 9.5, -1.4), tail=(0, -2, 0)),       # 9: Bag → ribbon
            _bone("UpLace_01", 0, (0, 9.5, -1.6), tail=(0, -2, 0)),             # 10: 驼峰 Lace → ribbon
            _bone("Ctr_L_Skin_FLace_01", 0, (0, 9.5, -1.7), tail=(0, -2, 0)),   # 11: 大写前缀 FLace → ribbon
            _bone("Tail_01", 0, (0, 9.5, -1.8), tail=(0, -4, 0)),               # 12: Tail → tail_cape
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
        self.assertEqual(by[3], "skirt")
        self.assertEqual(by[4], "skirt")
        self.assertEqual(by[5], "skirt")
        self.assertEqual(by[6], "skirt")
        self.assertEqual(by[7], "ribbon")
        self.assertEqual(by[8], "ribbon")
        self.assertEqual(by[9], "ribbon")
        self.assertEqual(by[10], "ribbon")
        self.assertEqual(by[11], "ribbon")
        self.assertEqual(by[12], "tail_cape")

        # 反向刚体序 (rb_a=子骨, rb_b=父骨的 alias 骨) 同样触发 Guard 4 窄限位高阻尼
        rbs = [_rb(10, (0, 0, 0), mode=0), _rb(2, (0, 0, 0), mode=1)]
        rad3 = math.radians(3.0)
        jts = [{"rb_a": 1, "rb_b": 0, "rot_min": (-rad3, 0, 0), "rot_max": (rad3, 0, 0), "spring_rot": (0, 0, 0)}]
        jl = sb._build_joint_limits(rbs, jts, alias={10: 0})
        self.assertTrue(sb._is_narrow_joint_chain([2], [-1, 0, 10], lambda b: -1, jl, sb.DEFAULT_GUARDS, alias={10: 0}))

    def test_guard3_analytical_gravity_rest_budget(self):
        # 水平伸出的 10 节长飘带（每节 0.08 m, stiff=1.0）：g=0.02 理论下坠 >> 1.5 cm → 应被压到 0
        pts = [(0.08 * i, 1.0, 0.0) for i in range(11)]
        joints = [{"stiffness": 1.0} for _ in range(10)]
        self.assertEqual(sb._cap_chain_gravity(pts, joints, 0.02, 0.015), 0.0)
        # 竖直向下短裙：sin(theta)=0 → 完整保留原策略重力 0.10
        pts_v = [(0.0, 1.0 - 0.1 * i, 0.0) for i in range(4)]
        joints_v = [{"stiffness": 4.0} for _ in range(3)]
        self.assertAlmostEqual(sb._cap_chain_gravity(pts_v, joints_v, 0.10, 0.015), 0.10, places=5)

    def test_guard4_narrow_joint_drag_and_guard5_long_chain_drag(self):
        # 0 hips, 1..2 窄限位 2 骨短链（span=6deg, spring_rot=0）, 3..6 窄限位 4 骨长链（不误伤）
        bones = [_bone("hips", -1, (0, 2.0, 0)),
                 _bone("pin1", 0, (0.2, 1.9, 0)), _bone("pin2", 1, (0.2, 1.8, 0), tail=(0, -0.08, 0)),
                 _bone("long1", 0, (-0.2, 1.9, 0)), _bone("long2", 3, (-0.2, 1.8, 0)),
                 _bone("long3", 4, (-0.2, 1.7, 0)), _bone("long4", 5, (-0.2, 1.6, 0), tail=(0, -0.1, 0))]
        rbs = [_rb(0, (0, 2.0, 0), mode=0)] + [_rb(i, bones[i]["pos"], mode=1, size=(0.02, 0, 0)) for i in range(1, 7)]
        rad3 = math.radians(3.0)
        def _nj(a, b):
            return {"name": "j", "name_en": "", "type": 0, "rb_a": a, "rb_b": b,
                    "rot_min": (-rad3, -rad3, -rad3), "rot_max": (rad3, rad3, rad3), "spring_rot": (0.0, 0.0, 0.0)}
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

        # 12 节超长链：后半段阻尼提高至 long_chain_drag=0.72，前半段保持策略默认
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
        # 0 hips(y=1.0), 1 head(y=1.6), 2 leftUpperLeg(y=0.9), 3 leg_helper(par=2)
        # 4: 短刘海(y=1.6->1.5, 够不到 hips_y=1.0) → 应裁剪挂在 leg_helper 下的腿部碰撞体
        # 5->6: 过膝长发(y=1.6->0.7, 垂过 hips_y) → 应保留腿部碰撞体
        # 7: 垂胯丝带 ribbon(y=0.95->0.75, 静止重叠大腿胶囊) → shrink_leg_col 缩小大腿碰撞体而非丢弃
        # 8->9(主链, mask 关掉 group 0) + 10(挂在 9 下的分叉子链, mask 开 group 0) → 子链不带回父链未保留的碰撞体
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
        # col0: 挂在 leg_helper(3) 下的大腿胶囊(group=0), r=0.14 刚好与 LeftDressBow_0(z=0.10) 轻微重叠(r1≈0.095>=0.056)
        rbs = [
            _rb(3, (0.1, 0.75, 0.0), mode=0, shape=2, size=(0.14, 0.4, 0.0), group=0),
            _rb(1, (0.0, 1.6, 0.0), mode=0, shape=0, size=(0.08, 0.0, 0.0), group=0),
            _rb(4, bones[4]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(5, bones[5]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(6, bones[6]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(7, bones[7]["pos"], mode=1, size=(0.02, 0, 0), group=1),
            _rb(8, bones[8]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFE),   # 主链根关 group 0
            _rb(9, bones[9]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF),
            _rb(10, bones[10]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF),
            _rb(11, bones[11]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF),
            _rb(12, bones[12]["pos"], mode=1, size=(0.02, 0, 0), group=1, mask=0xFFFF), # 分叉子链开 group 0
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

        # 短刘海不碰腿(node 3)，但保留头(node 1)
        self.assertNotIn(3, col_nodes("bang_short"))
        self.assertIn(1, col_nodes("bang_short"))
        # 过膝长发保留腿(node 3)
        self.assertIn(3, col_nodes("long_hair_0"))
        # 垂胯丝带 ribbon 保留缩小后的大腿碰撞体(node 3)，且生成了缩小副本
        self.assertIn(3, col_nodes("LeftDressBow_0"))
        self.assertTrue(any(c["node"] == 3 and c["shape"]["capsule"]["radius"] < 0.14 for c in cols))
        # 父链 main_h0 关掉了 group 0 → 分叉子链 branch_h 同步不带回 group 0 碰撞体
        self.assertEqual(col_nodes("main_h0"), [])
        self.assertEqual(col_nodes("branch_h"), [])


if __name__ == "__main__":
    unittest.main()
