# -*- coding: utf-8 -*-
"""PMX 刚体物理 → VRMC_springBone（VRM 1.0）。

目标是「表现和原生 VRM 一致」，标定参数按 VRoid / VRM 官方示例模型
（AvatarSample_B、VRM1_Constraint_Twist_Sample、Seed-san、Alicia）
在同一套动作下的实测表现校准（见 docs/pmx-to-vrm.md）。

管线分两层：
  1. 纯计算（零场景树副作用，可独立单测）：
     _link_flat_bones → _discover_chains → _ColliderBank / _ClothNormals → _plan_chain
  2. 副作用收口：
     _emit_springs 仅在确实有可输出链时统一改写节点父子关系、创建虚拟尾节点并汇总日志。
"""
from collections import deque
from dataclasses import dataclass, field, replace
import math

from .mathutil import _I3, _m3mul, _m3vec


FLAT_MIN = 8                                  # 平铺的物理骨至少几根才按关节连链
_TORSO = {"hips", "spine", "chest", "upperChest"}
_HEAD = {"head", "neck", "jaw", "leftEye", "rightEye"}
_ARM_PARTS = ("Shoulder", "Arm", "Hand", "Thumb", "Index", "Middle", "Ring", "Little")
_LEG_PARTS = ("Leg", "Foot", "Toes")


# --------------------------------------------------------------- 策略与配置 --
@dataclass(frozen=True)
class SpringPolicy:
    """单类物理链的标定参数。

    * 硬度按「每帧回正角度」换算：stiffness 的单位是每秒移动的米数，不随节长缩放，
      同样的值在短节上力量大得多。stiffness = omega × 节长 × 60，再夹在
      [stiff_min, stiff_max] 内。
    * stiff_min=2.0：原生模型硬度基本在 0.5～4、和节长无关；只按角度换算的话
      3 cm 的胸部物理骨硬度只有 0.25，走路时整个翻过去。
    * stiff_max=10.0：翅膀、长飘带的最后一节很长，按角度换算会到 50 以上，
      每帧拉过头再被惯性甩回造成高频抖动。
    * dragForce 都是 0.6。
    """
    omega: float                              # 每帧回正角速度（rad/帧）
    drag: float                               # 阻尼（dragForce）
    gravity: float                            # 重力（gravityPower）
    seg_min: float                            # 抽稀最小节长（m）：短于此值的中间骨刚性跟随上一关节
    hit_min: float                            # 关节碰撞半径下限（m）
    min_len: float                            # 链总长下限（m）：过短只高频颤动，不做 SpringBone
    hit_max: float = 0.05                     # 关节碰撞半径上限（m）
    stiff_min: float = 2.0
    stiff_max: float = 10.0
    omega_max: float = None
    collide: bool = True                      # 是否参与碰撞体检测


# 四类互斥链的默认标定表：
#   hair  — 头发及躯干上不垂至胯下的链：原生发束 3～7 节（每节 7～15 cm）、ω≈0.1～0.25、无重力（防拉垂发型）
#   skirt — 挂在 hips 上或挂在躯干上垂至胯下的链：保留 5 cm 密集节防大腿穿模、ω=2.0 撑住长裙、重力 0.1 令裙片回落
#   arm   — 挂在手臂上的链（袖子、手肘吊坠）：手臂摆速最快，ω=0.5 降颤动至 1/3～1/4；短于 12 cm 跳过；
#           默认不碰撞（T-pose 下跟着手臂转，放下后静止方向指向身体，碰撞会卡在另一侧来回翻）
#   leg   — 挂在腿/脚上的配饰（鞋带、腿环、脚踝蝴蝶结）：按 12 cm 门槛跳过短配饰，保留碰撞但避开同侧腿
DEFAULT_POLICIES = {
    "hair": SpringPolicy(omega=0.15, drag=0.6, gravity=0.0, seg_min=0.12, hit_min=0.01, min_len=0.05),
    "skirt": SpringPolicy(omega=2.0, drag=0.6, gravity=0.1, seg_min=0.05, hit_min=0.045, min_len=0.05),
    "arm": SpringPolicy(omega=0.5, drag=0.6, gravity=0.0, seg_min=0.12, hit_min=0.01, min_len=0.12, collide=False),
    "leg": SpringPolicy(omega=0.15, drag=0.6, gravity=0.0, seg_min=0.12, hit_min=0.01, min_len=0.12),
}


@dataclass(frozen=True)
class SpringConfig:
    """SpringBone 构建配置：全局/关系开关 + 按类别索引的策略表。"""
    include_lower: bool = True                # 是否转换裙摆类（skirt）
    stiffness_mul: float = 1.0                # 硬度整体倍率（界面滑块 / CLI --spring-stiffness）
    hair_arm_collide: bool = True             # 头部链是否碰手臂（和 VRoid 一致，放下手臂不穿发）
    shrink_leg_col: bool = True               # 贴腿短裙静止重叠时缩小大腿碰撞体而非直接丢弃
    leg_proxy: bool = True                    # 裙摆 × 腿部胶囊按裙片法线平移代理，避免腿把相邻链劈开
    leg_proxy_max: float = 1.0                # 代理平移上限（倍腿半径）
    leg_proxy_grid: float = 0.005             # 代理平移去重网格（m）
    policies: dict = field(default_factory=lambda: dict(DEFAULT_POLICIES))

    @classmethod
    def from_rules(
        cls,
        rules=None,
        *,
        include_lower=True,
        stiffness_mul=1.0,
        gravity=None,
        gravity_lower=None,
        spring_opts=None,
    ):
        """从 RuleSet 构造 SpringConfig；仅当调用方显式给出 gravity / spring_opts 时覆盖规则值。"""
        if spring_opts:
            # 保留旧的参数扫描（spring_opts）入口兼容；同时把显式重力透传下去
            kw = dict(spring_opts)
            if gravity is not None:
                kw.setdefault("gravity", gravity)
            if gravity_lower is not None:
                kw.setdefault("gravity_lower", gravity_lower)
            return cls.from_legacy(include_lower=include_lower, stiffness_mul=stiffness_mul, **kw)
        policies = dict(DEFAULT_POLICIES)
        raw_pols = (rules.phys_policies if rules is not None else None) or {}
        for kind, p in raw_pols.items():
            if not isinstance(p, dict):
                continue
            base = policies.get(kind, DEFAULT_POLICIES["hair"])
            policies[kind] = SpringPolicy(
                omega=float(p.get("omega", base.omega)),
                drag=float(p.get("drag", base.drag)),
                gravity=float(p.get("gravity", base.gravity)),
                seg_min=float(p.get("seg_min", base.seg_min)),
                hit_min=float(p.get("hit_min", base.hit_min)),
                min_len=float(p.get("min_len", base.min_len)),
                hit_max=float(p.get("hit_max", base.hit_max)),
                stiff_min=float(p.get("stiff_min", base.stiff_min)),
                stiff_max=float(p.get("stiff_max", base.stiff_max)),
                omega_max=None if p.get("omega_max", base.omega_max) is None else float(p.get("omega_max", base.omega_max)),
                collide=bool(p.get("collide", base.collide)),
            )
        if gravity is not None:
            for k in ("hair", "arm", "leg"):
                if k in policies:
                    policies[k] = replace(policies[k], gravity=float(gravity))
        if gravity_lower is not None and "skirt" in policies:
            policies["skirt"] = replace(policies["skirt"], gravity=float(gravity_lower))
        return cls(include_lower=include_lower, stiffness_mul=stiffness_mul, policies=policies)

    @classmethod
    def from_legacy(
        cls,
        *,
        include_lower=True,
        stiffness_mul=1.0,
        gravity=0.0,
        gravity_lower=0.1,
        seg_min=0.12,
        seg_min_lower=0.05,
        omega=0.15,
        omega_lower=2.0,
        drag=0.6,
        drag_lower=0.6,
        hit_min_lower=0.045,
        hair_arm_collide=True,
        stiff_min=2.0,
        limb_collide=False,
        gravity_limb=None,
        omega_max=None,
        min_chain_len=0.05,
        drag_limb=None,
        omega_max_lower=None,
        limb_min_len=0.12,
        stiff_max=10.0,
        shrink_leg_col=True,
        omega_limb=0.5,
        leg_proxy=True,
        leg_proxy_max=1.0,
        leg_proxy_grid=0.005,
    ):
        """兼容旧的 26 个扁平标量参数（供 pmx2vrm.py / spring_opts 参数扫描复用）。"""
        limb_min = max(min_chain_len, limb_min_len)
        policies = {
            "hair": SpringPolicy(
                omega=omega, drag=drag, gravity=gravity,
                seg_min=seg_min, hit_min=0.01, min_len=min_chain_len,
                stiff_min=stiff_min, stiff_max=stiff_max, omega_max=omega_max,
                collide=True,
            ),
            "skirt": SpringPolicy(
                omega=omega_lower, drag=drag_lower, gravity=gravity_lower,
                seg_min=seg_min_lower, hit_min=hit_min_lower, min_len=min_chain_len,
                stiff_min=stiff_min, stiff_max=stiff_max, omega_max=omega_max_lower,
                collide=True,
            ),
            "arm": SpringPolicy(
                omega=omega if omega_limb is None else omega_limb,
                drag=drag if drag_limb is None else drag_limb,
                gravity=gravity if gravity_limb is None else gravity_limb,
                seg_min=seg_min, hit_min=0.01, min_len=limb_min,
                stiff_min=stiff_min, stiff_max=stiff_max, omega_max=omega_max,
                collide=limb_collide,
            ),
            "leg": SpringPolicy(
                omega=omega, drag=drag, gravity=gravity,
                seg_min=seg_min, hit_min=0.01, min_len=limb_min,
                stiff_min=stiff_min, stiff_max=stiff_max, omega_max=omega_max,
                collide=True,
            ),
        }
        return cls(
            include_lower=include_lower,
            stiffness_mul=stiffness_mul,
            hair_arm_collide=hair_arm_collide,
            shrink_leg_col=shrink_leg_col,
            leg_proxy=leg_proxy,
            leg_proxy_max=leg_proxy_max,
            leg_proxy_grid=leg_proxy_grid,
            policies=policies,
        )


@dataclass
class _Chain:
    """拆链后的原始物理骨链（尚未抽稀和挂载碰撞体）。"""
    bones: list
    kind: str                                 # "hair" | "skirt" | "arm" | "leg"
    anchor: str                               # 最近的 humanoid 祖先骨位名，没有为空串
    limb: tuple                               # (side, "arm"|"leg") 或 None
    flat_group: int                           # 若链内包含平铺连链骨，记其平铺父骨号，否则 None


@dataclass
class _ChainPlan:
    """单条物理链的纯计算规划结果（不含任何场景树写操作）。"""
    name: str
    kind: str
    last_bone: int
    joints: list                              # 含尾关节；虚拟尾关节的 node 暂为 None
    tail_node: int                            # 已有真实子骨节点号；需要新建虚拟尾节点时为 None
    tail_pos: tuple                           # VRM 坐标下的尾端位置
    virtual_tail_name: str                    # 需要新建虚拟尾节点时的节点名
    collider_ids: list                        # 指向 _ColliderBank 的碰撞体索引
    flat_group: int                           # 所属平铺父骨组（没有为 None）


@dataclass
class _Stats:
    """单次 SpringBone 转换的日志统计。"""
    skipped_lower: int = 0
    linked: int = 0
    tiny: int = 0
    joints_mmd: int = 0
    joints_vrm: int = 0
    virtual: int = 0
    dropped: int = 0
    shrunk: int = 0
    proxy: int = 0
    lower: int = 0


# --------------------------------------------------------------- 几何小工具 --
def _limb_of(role):
    """humanoid 骨位 → (侧, "arm"/"leg")；不是四肢返回 None。"""
    for side in ("left", "right"):
        if role and role.startswith(side):
            if any(k in role for k in _ARM_PARTS):
                return side, "arm"
            if any(k in role for k in _LEG_PARTS):
                return side, "leg"
    return None


def _euler_yxz(r):
    """PMX 刚体旋转（弧度，DirectX 的 Yaw-Pitch-Roll）→ 3x3 矩阵 Ry·Rx·Rz。"""
    cx, sx = math.cos(r[0]), math.sin(r[0])
    cy, sy = math.cos(r[1]), math.sin(r[1])
    cz, sz = math.cos(r[2]), math.sin(r[2])
    rx = (1.0, 0.0, 0.0, 0.0, cx, -sx, 0.0, sx, cx)
    ry = (cy, 0.0, sy, 0.0, 1.0, 0.0, -sy, 0.0, cy)
    rz = (cz, -sz, 0.0, sz, cz, 0.0, 0.0, 0.0, 1.0)
    return _m3mul(_m3mul(ry, rx), rz)


def _rigid_shape(rb, glob):
    """刚体 → (中心, 半径, 半长轴向量)，都在 PMX 坐标（T-pose 之后）。

    球：半长轴为 0；胶囊：沿局部 Y，size = (半径, 圆柱长度)；
    盒：近似成沿最长轴的胶囊，半径取另外两轴半长的平均。
    """
    rot = _euler_yxz(rb["rot"])
    sx, sy, sz = rb["size"]
    shape = rb["shape"]
    if shape == 0:
        r, half = sx, (0.0, 0.0, 0.0)
    elif shape == 2:
        ax = (rot[1], rot[4], rot[7])
        r = sx
        half = tuple(ax[k] * sy * 0.5 for k in range(3))
    else:
        ext = (sx, sy, sz)
        k = max(range(3), key=lambda i: ext[i])
        others = [ext[i] for i in range(3) if i != k]
        r = sum(others) / 2.0
        ax = (rot[k], rot[3 + k], rot[6 + k])
        hl = max(0.0, ext[k] - r)
        half = tuple(ax[j] * hl for j in range(3))
    c = rb["pos"]
    g = glob.get(rb["bone"]) if glob else None
    if g:
        m, t = g
        q = _m3vec(m, c)
        c = (q[0] + t[0], q[1] + t[1], q[2] + t[2])
        half = _m3vec(m, half)
    return c, r, half


def _closest_on_segment(pt, a, b):
    """点 pt 到线段 ab 的最近点。"""
    ab0, ab1, ab2 = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    l2 = ab0 * ab0 + ab1 * ab1 + ab2 * ab2
    if l2 == 0.0:
        return a
    t = ((pt[0] - a[0]) * ab0 + (pt[1] - a[1]) * ab1 + (pt[2] - a[2]) * ab2) / l2
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (a[0] + ab0 * t, a[1] + ab1 * t, a[2] + ab2 * t)


# --------------------------------------------------------------- 碰撞体仓库 --
@dataclass(frozen=True)
class _Collider:
    """单个 VRM 碰撞体及其元数据（避免多条平行数组手工同步）。"""
    node: int
    shape: dict
    group: int
    mask: int
    world_a: tuple                            # VRM 世界坐标：球心或胶囊起点
    world_b: tuple                            # 胶囊终点；球体为 None
    radius: float                             # VRM 单位半径
    role: str                                 # 所在骨的 humanoid 骨位名（没有为空串）

    @property
    def is_capsule(self):
        return self.world_b is not None


class _ColliderBank:
    """管理基础 PMX 碰撞体、平移/缩小衍生副本以及碰撞组去重压缩。"""

    def __init__(self, items):
        self.items = list(items)
        self.n_base = len(self.items)         # 0..n_base-1 为原始 PMX 碰撞体，始终保序留存
        self._shrunk_cache = {}
        self._moved_cache = {}
        self._group_cache = {}
        self.groups = []

    @classmethod
    def from_rigid_bodies(cls, rbs, nb, alias, glob, scale, xf, bone_node, node_pos, vrm_of):
        items = []
        for rb in rbs:
            b = rb["bone"]
            if rb["mode"] != 0 or not (0 <= b < nb):
                continue
            b = alias.get(b, b)               # 挂在 足D 上的刚体改挂到 足
            node = bone_node(b)
            if node is None:
                continue
            c, r, half = _rigid_shape(rb, glob)
            base = node_pos(node)
            rad = r * scale
            if sum(x * x for x in half) < 1e-12:
                p0 = xf(c)
                shape = {"sphere": {"offset": [p0[k] - base[k] for k in range(3)], "radius": rad}}
                p1 = None
            else:
                p0 = xf(tuple(c[k] - half[k] for k in range(3)))
                p1 = xf(tuple(c[k] + half[k] for k in range(3)))
                shape = {"capsule": {"offset": [p0[k] - base[k] for k in range(3)],
                                     "radius": rad,
                                     "tail": [p1[k] - base[k] for k in range(3)]}}
            items.append(_Collider(node=node, shape=shape, group=rb["group"], mask=rb["mask"],
                                   world_a=p0, world_b=p1, radius=rad, role=vrm_of.get(b, "")))
        return cls(items)

    def mask_ids(self, rb):
        """按 PMX 碰撞组/掩码，返回该动态刚体可碰撞的原始碰撞体索引（双方掩码都允许）。"""
        g, m = rb["group"], rb["mask"]
        return [i for i, c in enumerate(self.items[:self.n_base])
                if (m >> c.group) & 1 and (c.mask >> g) & 1]

    def clearance(self, pt, ci):
        """点到碰撞体表面的距离（负数 = 在碰撞体内部）。"""
        c = self.items[ci]
        q = c.world_a if c.world_b is None else _closest_on_segment(pt, c.world_a, c.world_b)
        return math.dist(pt, q) - c.radius

    def shrunk(self, ci, r):
        """碰撞体 ci 的缩小半径副本（同节点、同位置），相近半径共用一个。
        半径向下取到 5 mm 的整数倍：向上取整会吃掉让开静止裙片的余量。"""
        rq = math.floor(r * 200.0) / 200.0
        key = (ci, rq)
        if key not in self._shrunk_cache:
            src = self.items[ci]
            shape = {k: dict(v) for k, v in src.shape.items()}
            for v in shape.values():
                v["radius"] = rq
            self.items.append(_Collider(
                node=src.node, shape=shape, group=src.group, mask=src.mask,
                world_a=src.world_a, world_b=src.world_b, radius=rq, role=src.role,
            ))
            self._shrunk_cache[key] = len(self.items) - 1
        return self._shrunk_cache[key]

    def moved(self, ci, t, grid):
        """碰撞体 ci 平移 t（VRM 坐标）的副本，挂在同一节点上；平移量按 grid 取整共用。"""
        tq = tuple(round(x / grid) * grid for x in t)
        key = (ci, tq)
        if key not in self._moved_cache:
            src = self.items[ci]
            shape = {k: dict(v) for k, v in src.shape.items()}
            for v in shape.values():
                for f in ("offset", "tail"):
                    if f in v:
                        v[f] = [v[f][k] + tq[k] for k in range(3)]
            wb = None if src.world_b is None else tuple(src.world_b[k] + tq[k] for k in range(3))
            self.items.append(_Collider(
                node=src.node, shape=shape, group=src.group, mask=src.mask,
                world_a=tuple(src.world_a[k] + tq[k] for k in range(3)),
                world_b=wb, radius=src.radius, role=src.role,
            ))
            self._moved_cache[key] = len(self.items) - 1
        return self._moved_cache[key]

    def groups_for(self, ids):
        """碰撞体集合 → colliderGroups 索引列表（相同集合共用一个组）。"""
        key = tuple(sorted(ids))
        if not key:
            return []
        if key not in self._group_cache:
            self._group_cache[key] = len(self.groups)
            self.groups.append({"name": "pmx_collision_%d" % len(self.groups),
                                "colliders": list(key)})
        return [self._group_cache[key]]

    def export(self):
        """裁剪未被引用的衍生副本并重排 colliderGroups 序号；原始 PMX 碰撞体始终保序留存。"""
        used = {ci for g in self.groups for ci in g["colliders"]}
        keep = [ci for ci in range(len(self.items)) if ci < self.n_base or ci in used]
        remap = {ci: k for k, ci in enumerate(keep)}
        colliders = [{"node": self.items[ci].node, "shape": self.items[ci].shape} for ci in keep]
        groups = [{"name": g["name"], "colliders": [remap[ci] for ci in g["colliders"]]}
                  for g in self.groups]
        return colliders, groups


# ----------------------------------------------------------- 裙片法线与代理 --
class _ClothNormals:
    """挂在裙摆链上的顶点法线主方向估计（单双面都行：n 和 -n 贡献相同）。"""

    def __init__(self, cov):
        self._cov = cov                       # 骨 → Σ w·n·nᵀ（VRM 坐标，6 个分量）

    @classmethod
    def from_cloth(cls, cloth, chains):
        cov = {}
        if not cloth:
            return cls(cov)
        vnrm, vweights, xf_dir = cloth
        want = {b for ch in chains if ch.kind == "skirt" for b in ch.bones}
        if not want:
            return cls(cov)
        for n, wl in zip(vnrm, vweights):
            for b, w in wl:
                if b in want and w > 0.3:
                    x, y, z = xf_dir(n)
                    c = cov.setdefault(b, [0.0] * 6)
                    for k, v in enumerate((x * x, y * y, z * z, x * y, x * z, y * z)):
                        c[k] += w * v
        return cls(cov)

    def __bool__(self):
        return bool(self._cov)

    def normal_for(self, chain_bones, guess):
        """链上裙片的水平法线（单位向量，方向未定）；顶点太少或裙片接近水平时 None。"""
        c = [0.0] * 6
        for b in chain_bones:
            for k, v in enumerate(self._cov.get(b, ())):
                c[k] += v
        if c[0] + c[1] + c[2] < 1.0:
            return None
        m = (c[0], c[3], c[4], c[3], c[1], c[5], c[4], c[5], c[2])
        v = guess
        for _ in range(30):                   # 幂迭代求主特征向量
            v = _m3vec(m, v)
            s = math.sqrt(sum(x * x for x in v)) or 1.0
            v = tuple(x / s for x in v)
        h = math.hypot(v[0], v[2])
        if h < 0.6:
            return None
        return (v[0] / h, 0.0, v[2] / h)

    @staticmethod
    def leg_proxy_shift(col, pts, normal, max_ratio):
        """裙摆链 × 腿部胶囊：把腿平移到「静止时从裙片法线方向正对这条链」的位置。

        SpringBone 把关节沿「腿轴 → 关节」的方向推出去。腿正好落在两条相邻链之间时
        （大腿后摆碰后裙片），两条链被推向相反的两侧，裙子从中间劈开——MMD 里链间的
        横向关节会把它们拉在一起，整片往后推。这里给每条链单独一份平移过的腿：
        静止时离链的距离不变，但接触方向变成裙片法线，被推时整片沿法线方向走。
        平移量不超过腿半径 × max_ratio，不然真正的腿会从让出来的那一侧穿过裙子。"""
        a, b, r = col.world_a, col.world_b, col.radius
        best = None
        for q in pts:
            l_ = _closest_on_segment(q, a, b)
            d = math.dist(q, l_)
            if best is None or d < best[0]:
                best = (d, q, l_)
        _, q, l_ = best
        vh = (q[0] - l_[0], 0.0, q[2] - l_[2])
        m = math.hypot(vh[0], vh[2])
        if m < 1e-6:
            return None
        n = normal if normal[0] * vh[0] + normal[2] * vh[2] >= 0 else tuple(-x for x in normal)
        t = [vh[k] - n[k] * m for k in range(3)]
        tl = math.hypot(t[0], t[2])
        cap = r * max_ratio
        if tl > cap:
            t = [x * cap / tl for x in t]
        return t if min(tl, cap) >= 0.005 else None


# --------------------------------------------------------------- 纯计算管线 --
def _link_flat_bones(dyn, parents, children, bpos, rbs, joints):
    """平铺物理骨按刚体关节推断链上一节（纯函数，不修改场景树）。

    有的模型（裙摆最常见）把物理骨直接挂在同一个父骨下，链的上下关系只在刚体间的关节里。
    只处理整组平铺的父骨（至少 FLAT_MIN 根且组内无任何物理子骨）：组里只要有正常的
    父子链就不碰，以免误连翅膀、袖片或裙链根之间的横向关节。
    对每根平铺骨，在关节连着的同组、明显更高且更靠近父骨的物理骨里取最接近竖直的一根。
    """
    nb = len(parents)
    groups = {}
    for b in dyn:
        if parents[b] not in dyn:
            groups.setdefault(parents[b], []).append(b)
    flat = {p for p, bs in groups.items()
            if len(bs) >= FLAT_MIN and not any(c in dyn for b in bs for c in children[b])}
    if not flat:
        return {}

    best = {}
    for j in joints:
        ra, rb_ = j["rb_a"], j["rb_b"]
        if not (0 <= ra < len(rbs) and 0 <= rb_ < len(rbs)):
            continue
        a, b = rbs[ra]["bone"], rbs[rb_]["bone"]
        for lo, hi in ((a, b), (b, a)):
            # 两根都在同一个平铺组里（裙边和垂在上面的飘带也常用关节连着，不是一条链）
            if lo not in dyn or hi not in dyn or lo == hi or parents[lo] not in flat \
                    or parents[hi] != parents[lo]:
                continue
            d = math.dist(bpos[lo], bpos[hi])
            if d < 1e-6 or bpos[hi][1] - bpos[lo][1] < 0.2 * d:
                continue
            # 竖直倾角 ≥30°（up_ ≥ 0.5）的关节本身就沿裙摆向下，无论父骨在上方、齐平还是下方
            # （如挂在脚底的 全ての親、或宽腰围 下半身）都直接放行；偏平斜向关节（11.5°～30°）
            # 只在父骨位于上方且沿链明显远离父骨时接受，以放行大外张蓬松裙并拒绝同圈微斜横向关节。
            pp = parents[lo]
            up_ = (bpos[hi][1] - bpos[lo][1]) / d
            if up_ < 0.5:
                if not (0 <= pp < nb and bpos[pp][1] > bpos[hi][1] + 0.1 * d
                        and math.dist(bpos[lo], bpos[pp]) - math.dist(bpos[hi], bpos[pp]) >= 0.25 * d):
                    continue
            if lo not in best or (up_, -d) > best[lo][0]:
                best[lo] = ((up_, -d), hi)

    link = {k: v[1] for k, v in best.items()}
    for b in list(link):                      # 防御性破环
        seen, p = {b}, link[b]
        while p >= 0 and p not in seen:
            seen.add(p)
            p = parents[p] if parents[p] in dyn else link.get(p, -1)
        if p >= 0:
            del link[b]
    return link


def _classify_chain(chain_bones, anc, limb, bpos, hips_y, is_flat=False):
    """归类单条物理链 → "skirt" | "arm" | "leg" | "hair"。

    * 裙摆类（skirt）= 挂在 hips 上，或挂在躯干上、垂到胯部以下的链（侧面裙片、腰后飘带），
      或平铺关节连链（is_flat）挂在非 humanoid 根骨（如 全ての親 / センター）下且垂到胯部以下。
    * 挂在腿/脚上的是腿部配饰（leg：鞋带、腿环、脚踝蝴蝶结），不按裙摆高硬度处理。
    * 挂在手臂上的是手臂配饰（arm：袖子、手肘吊坠）。
    """
    if anc == "hips" or ((anc in _TORSO or (not anc and is_flat)) and hips_y is not None
                         and min(bpos[b][1] for b in chain_bones) < hips_y):
        return "skirt"
    if limb:
        return limb[1]
    return "hair"


def _discover_chains(nb, dyn, parents, link, bpos, human_b, vrm_of, include_lower):
    """按物理父子 / 关节连链拆出所有链并分类，返回 (chains, skipped_lower, up_fn)。"""
    def up(b):
        p = parents[b]
        return p if p in dyn else link.get(b, -1)

    dkids = [[] for _ in range(nb)]
    for c in dyn:
        u = up(c)
        if u >= 0:
            dkids[u].append(c)

    def anchor(b):
        p = parents[b]
        seen = set()
        while p >= 0 and p not in seen:
            if p in vrm_of:
                return vrm_of[p]
            seen.add(p)
            p = parents[p]
        return ""

    depth_memo = {}

    def dyn_depth(b):
        if b not in depth_memo:
            depth_memo[b] = 1 + max([dyn_depth(c) for c in dkids[b]] or [0])
        return depth_memo[b]

    hips_y = bpos[human_b["hips"]][1] if "hips" in human_b else None
    pending = deque(b for b in range(nb) if b in dyn and up(b) < 0)
    chains = []
    used = set()
    skipped_lower = 0
    while pending:
        r = pending.popleft()
        if r in used:
            continue
        chain_bones = [r]
        used.add(r)
        cur = r
        while True:
            kids = sorted([c for c in dkids[cur] if c not in used],
                          key=lambda c: (-dyn_depth(c), math.dist(bpos[cur], bpos[c])))
            if not kids:
                break
            pending.extend(kids[1:])
            cur = kids[0]
            chain_bones.append(cur)
            used.add(cur)
        anc = anchor(r)
        limb = _limb_of(anc)
        flat_group = parents[r] if any(b in link for b in chain_bones) else None
        kind = _classify_chain(chain_bones, anc, limb, bpos, hips_y, is_flat=flat_group is not None)
        if kind == "skirt" and not include_lower:
            skipped_lower += 1
            continue
        chains.append(_Chain(bones=chain_bones, kind=kind, anchor=anc, limb=limb, flat_group=flat_group))
    return chains, skipped_lower, up


def _tail_pos(b, bones, bpos, parents, up_fn, link, glob):
    """链尾没有可用子骨时，造一个 tail 的位置（PMX 坐标）。"""
    nb = len(bones)
    bb = bones[b]
    lin = glob[b][0] if glob else _I3
    u = up_fn(b)
    p = u if u >= 0 else parents[b]

    def usable(q):
        # 按关节连成的链（link）：这类骨的 PMX tail 常是随手留的几毫米、方向也不对，
        # 比上一节短得多或者拐了 60° 以上的不用，沿上一节延长
        if b not in link:
            return True
        prev = [bpos[b][k] - bpos[p][k] for k in range(3)]
        v = [q[k] - bpos[b][k] for k in range(3)]
        lp, lv = math.sqrt(sum(x * x for x in prev)), math.sqrt(sum(x * x for x in v))
        return lv >= 0.25 * lp and sum(x * y for x, y in zip(prev, v)) >= 0.5 * lp * lv

    if bb["tail_kind"] == 0:
        off = bb["tail"]
        if sum(x * x for x in off) > 1e-8:
            o = _m3vec(lin, off)
            q = tuple(bpos[b][k] + o[k] for k in range(3))
            if usable(q):
                return q
    elif 0 <= bb["tail"] < nb and bb["tail"] != b:
        q = bpos[bb["tail"]]
        if sum((q[k] - bpos[b][k]) ** 2 for k in range(3)) > 1e-8 and usable(q):
            return q
    if p >= 0:
        d = [bpos[b][k] - bpos[p][k] for k in range(3)]
        if sum(x * x for x in d) > 1e-8:
            return tuple(bpos[b][k] + d[k] * 0.5 for k in range(3))
    return (bpos[b][0], bpos[b][1] - 0.5, bpos[b][2])


def _decimate_chain(chain_bones, pos, tpos, seg_min):
    """按 seg_min 抽稀链骨：离上一关节不到 seg_min 的中间骨刚性跟随上一关节。
    返回 (保留的关节骨列表, 各节包含的原始骨切片列表)。"""
    kept_idx = [0]
    for i in range(1, len(chain_bones)):
        if math.dist(pos[chain_bones[i]], pos[chain_bones[kept_idx[-1]]]) >= seg_min:
            kept_idx.append(i)
    if len(kept_idx) > 1 and math.dist(pos[chain_bones[kept_idx[-1]]], tpos) < seg_min * 0.5:
        kept_idx.pop()                        # 最后一节太短：并进上一节
    kept = [chain_bones[i] for i in kept_idx]
    bounds = kept_idx + [len(chain_bones)]
    segs = [chain_bones[bounds[i]:bounds[i + 1]] for i in range(len(kept))]
    return kept, segs


def _segment_joint(seg_bones, length, policy, stiffness_mul, dyn, rbs, scale):
    """按类别策略计算单节 SpringBone 关节参数（不含 node）。"""
    s = max(policy.omega * length * 60.0, policy.stiff_min)
    if policy.omega_max is not None:
        s = min(s, policy.omega_max * length * 60.0)
    stiff = round(min(s, policy.stiff_max) * stiffness_mul, 4)
    rad = max(_rigid_shape(rbs[dyn[b]], None)[1] for b in seg_bones) * scale
    rad = min(policy.hit_max, max(policy.hit_min, rad))
    return {
        "hitRadius": round(rad, 5),
        "stiffness": stiff,
        "gravityPower": policy.gravity,
        "gravityDir": [0.0, -1.0, 0.0],
        "dragForce": policy.drag,
    }


def _plan_chain(chain, cfg, bones, rbs, dyn, parents, children, human_set, alias,
                bpos, glob, scale, xf, bone_node, node_pos, up_fn, link,
                bank, cloth_normals, hips_pos, stats):
    """单条物理链的纯计算规划（抽稀、硬度、碰撞筛选、腿部代理与半径收缩）。返回 _ChainPlan 或 None。"""
    policy = cfg.policies[chain.kind]
    chain_bones = chain.bones
    if any(bone_node(b) is None for b in chain_bones):
        return None
    last = chain_bones[-1]
    real = [c for c in children[last]
            if c not in dyn and c not in human_set and c not in alias and bone_node(c) is not None]
    if real:
        tail_node = bone_node(real[0])
        tpos = node_pos(tail_node)
        virtual_name = None
    else:
        tail_node = None
        tpos = xf(_tail_pos(last, bones, bpos, parents, up_fn, link, glob))
        virtual_name = (bones[last]["name"] or "bone") + "_tail"

    pos = {b: xf(bpos[b]) for b in chain_bones}
    # 过短的链（3 cm 的胸部物理骨、四肢短配饰）只会高频颤动，不做 SpringBone；
    # 但从裙摆主链末端分叉出来的裙边短节（如 1→2 分叉的裙底末圈）放宽至 1.2 cm，避免裙边一格软一格硬
    length = math.dist(pos[last], tpos) + sum(
        math.dist(pos[a], pos[b]) for a, b in zip(chain_bones, chain_bones[1:]))
    min_len = min(policy.min_len, 0.012) if (chain.kind == "skirt" and up_fn(chain_bones[0]) >= 0) else policy.min_len
    if length < min_len:
        stats.tiny += 1
        return None

    kept, segs = _decimate_chain(chain_bones, pos, tpos, policy.seg_min)
    stats.joints_mmd += len(chain_bones)
    stats.joints_vrm += len(kept)

    pts = [pos[b] for b in kept] + [tpos]
    joints = []
    for i, b in enumerate(kept):
        jt = _segment_joint(segs[i], math.dist(pts[i], pts[i + 1]), policy, cfg.stiffness_mul, dyn, rbs, scale)
        jt["node"] = bone_node(b)
        joints.append(jt)
    tail_joint = dict(joints[-1])
    tail_joint["node"] = tail_node
    joints.append(tail_joint)

    # 碰撞体筛选：按 PMX 掩码，再处理同侧四肢 / 头部-手臂 / 裙摆腿部代理 / 静止重叠退让
    on_head = chain.anchor in _HEAD
    normal = None
    if chain.kind == "skirt" and cloth_normals:
        mid = pts[len(pts) // 2]
        normal = cloth_normals.normal_for(chain_bones, (mid[0] - hips_pos[0] + 1e-3, 0.0, mid[2] - hips_pos[2]))

    ids = []
    candidates = bank.mask_ids(rbs[dyn[chain_bones[0]]]) if policy.collide else []
    for ci in candidates:
        col = bank.items[ci]
        if chain.limb and _limb_of(col.role) == chain.limb:
            continue
        if on_head and not cfg.hair_arm_collide and (_limb_of(col.role) or ("", ""))[1] == "arm":
            continue
        proxied = False
        if normal and ("UpperLeg" in col.role or "LowerLeg" in col.role) and col.is_capsule:
            t = _ClothNormals.leg_proxy_shift(col, pts[1:], normal, cfg.leg_proxy_max)
            if t:
                ci = bank.moved(ci, t, cfg.leg_proxy_grid)
                col = bank.items[ci]
                proxied = True
        # 只看各节尾端（pts[1:]）：SpringBone 在尾端位置按 hitRadius 检测，链根钉在父骨上不会被推
        minc = min(bank.clearance(pt, ci) for pt in pts[1:])
        if minc > 0.0:
            ids.append(ci)
            if proxied:
                stats.proxy += 1
            continue
        # 贴腿的短裙：PMX 的大腿刚体常比腿粗，静止时裙片就在里面。给这条链另配一个缩小到刚好
        # 让开静止裙片的同位置碰撞体，而不是整个舍弃（实测穗穗走路穿腿率从 4.2% 降到 1.7%）
        r0 = col.radius
        r1 = r0 + minc - 0.005
        if cfg.shrink_leg_col and chain.kind == "skirt" and "UpperLeg" in col.role and r1 >= max(0.02, r0 * 0.4):
            ids.append(bank.shrunk(ci, r1))
            if proxied:
                stats.proxy += 1
        else:
            stats.dropped += 1

    # 只缩静止时确实贴着碰撞体的那几节（按最近碰撞体一次收缩，与碰撞体遍历顺序无关；
    # 否则贴着胯部的那几节在开始模拟时会被推开，长裙从根部被撬开）
    if ids:
        for i, jt in enumerate(joints[:-1]):
            min_c = min(bank.clearance(pts[i + 1], ci) for ci in ids)
            if min_c < jt["hitRadius"]:
                jt["hitRadius"] = round(max(0.002, min_c * 0.9), 5)
                stats.shrunk += 1
    joints[-1]["hitRadius"] = joints[-2]["hitRadius"]
    if chain.kind == "skirt":
        stats.lower += 1

    return _ChainPlan(
        name=bones[chain_bones[0]]["name"] or "",
        kind=chain.kind,
        last_bone=last,
        joints=joints,
        tail_node=tail_node,
        tail_pos=tpos,
        virtual_tail_name=virtual_name,
        collider_ids=ids,
        flat_group=chain.flat_group,
    )


# ----------------------------------------------------------- 副作用收口与日志 --
def _count_cross_joints(joints, rbs, dyn, nb, up_fn):
    """统计无法在 SpringBone 中表达的链间横向关节数（排除同骨双刚体）。"""
    cross = 0
    for j in joints:
        a, b = j["rb_a"], j["rb_b"]
        if 0 <= a < len(rbs) and 0 <= b < len(rbs):
            ba, bb = rbs[a]["bone"], rbs[b]["bone"]
            if ba != bb and ba in dyn and bb in dyn and 0 <= ba < nb and 0 <= bb < nb \
                    and up_fn(bb) != ba and up_fn(ba) != bb:
                cross += 1
    return cross


def _log_summary(log, cfg, stats, n_springs, n_cols, n_groups, cross):
    if not log:
        return
    p_hair = cfg.policies["hair"]
    p_skirt = cfg.policies["skirt"]
    p_arm = cfg.policies["arm"]
    log("SpringBone：%d 条链（裙摆类 %d、头发等 %d）· 碰撞体 %d · 碰撞组 %d"
        % (n_springs, stats.lower, n_springs - stats.lower, n_cols, n_groups))
    if stats.skipped_lower:
        log("SpringBone：按设置跳过 %d 条下半身物理链（裙摆等）" % stats.skipped_lower)
    if stats.linked:
        log("SpringBone：%d 根物理骨在骨骼层级上没有连成链（直接挂在同一个父骨下），已按刚体之间的关节"
            "连成链并改挂成父子" % stats.linked)
    if stats.tiny:
        log("SpringBone：%d 条短链（不足 %.0f cm，四肢上不足 %.0f cm）不转换，以免末端高频抖动"
            % (stats.tiny, p_hair.min_len * 100, p_arm.min_len * 100))
    log("SpringBone：MMD 物理骨 %d 根 → SpringBone 关节 %d 个（头发等每节至少 %.0f cm、"
        "裙摆至少 %.0f cm，中间的骨骼刚性跟随）"
        % (stats.joints_mmd, stats.joints_vrm, p_hair.seg_min * 100, p_skirt.seg_min * 100))
    if stats.virtual:
        log("SpringBone：%d 条链的末端没有子骨骼，已补充末端节点" % stats.virtual)
    fixes = []
    if stats.dropped:
        fixes.append("取消 %d 处链与碰撞体的碰撞" % stats.dropped)
    if stats.shrunk:
        fixes.append("缩小 %d 个节点的碰撞半径" % stats.shrunk)
    if fixes:
        log("SpringBone：静止姿势下与碰撞体重叠，已" + "、".join(fixes))
    if cross:
        log("SpringBone：%d 个链间横向关节（裙摆等）无法表达，已舍弃%s"
            % (cross, "；已按裙片朝向修正 %d 处裙摆与腿的碰撞方向，减少裙片被腿分开"
               % stats.proxy if stats.proxy else ""), "warn")
    elif stats.proxy:
        log("SpringBone：已按裙片朝向修正 %d 处裙摆与腿的碰撞方向" % stats.proxy)


def _emit_springs(plans, link, parents, bone_node, add_node, set_parent, bank, stats):
    """副作用收口：仅在确实有输出链时改挂父子关系、创建虚拟尾节点并组装 VRMC_springBone。"""
    # 有输出链的平铺父骨组整片改挂成父子：组内没转换的短链（最下面一圈分叉的一节等）
    # 也得跟着上一节走，不然裙边被撕开；被整个跳过的平铺组（如关闭裙摆物理）不碰节点树
    active_flat = {p.flat_group for p in plans if p.flat_group is not None}
    if set_parent is not None and active_flat:
        for b, a in link.items():
            if parents[b] in active_flat:
                nb_node, na_node = bone_node(b), bone_node(a)
                if nb_node is not None and na_node is not None:
                    set_parent(nb_node, na_node)
                    stats.linked += 1

    springs = []
    for plan in plans:
        joints = plan.joints
        if plan.tail_node is None:
            tnode = add_node(plan.virtual_tail_name, bone_node(plan.last_bone), plan.tail_pos)
            joints[-1]["node"] = tnode
            stats.virtual += 1
        # 相邻关节改成直接父子（世界位置不变，被跳过的中间骨仍挂在原处、刚性跟随）。
        # 规范允许关节隔代，但 three-vrm 取「子关节相对它直接父节点的位置」当静止方向，
        # 隔代时链在拐弯处（前裙片转到侧裙片）第一帧就被转开，实测末端偏 24 cm
        if set_parent is not None:
            for a_, b_ in zip(joints, joints[1:]):
                if a_["node"] is not None and b_["node"] is not None:
                    set_parent(b_["node"], a_["node"])
        sp = {"name": plan.name or ("spring%d" % len(springs)), "joints": joints}
        cg = bank.groups_for(plan.collider_ids)
        if cg:
            sp["colliderGroups"] = cg
        springs.append(sp)

    colliders, collider_groups = bank.export()
    ext = {"specVersion": "1.0", "springs": springs}
    if colliders:
        ext["colliders"] = colliders
    if collider_groups:
        ext["colliderGroups"] = collider_groups
    return ext, len(colliders), len(collider_groups)


# -------------------------------------------------------------------- 入口 --
def build_springs(model, parents, alias, human_b, glob, bpos, scale, xf,
                  bone_node, node_pos, add_node, cfg=None,
                  set_parent=None, cloth=None, log=None):
    """PMX 刚体物理 → VRMC_springBone（VRM 1.0）。返回扩展 dict 或 None。"""
    cfg = cfg or SpringConfig()
    bones = model["bones"]
    rbs = model.get("rigid_bodies") or []
    joints = model.get("joints") or []
    nb = len(bones)
    if not rbs or not nb:
        return None

    human_set = set(human_b.values())
    vrm_of = {v: k for k, v in human_b.items()}

    dyn = {}                                  # 骨 → 动态刚体序号
    for ri, rb in enumerate(rbs):
        b = rb["bone"]
        if rb["mode"] in (1, 2) and 0 <= b < nb and b not in alias \
                and b not in human_set and b not in dyn:
            dyn[b] = ri
    if not dyn:
        return None

    children = [[] for _ in range(nb)]
    for i, p in enumerate(parents):
        if 0 <= p < nb:
            children[p].append(i)

    link = _link_flat_bones(dyn, parents, children, bpos, rbs, joints) if set_parent is not None else {}
    chains, skipped_lower, up_fn = _discover_chains(
        nb, dyn, parents, link, bpos, human_b, vrm_of, cfg.include_lower)

    bank = _ColliderBank.from_rigid_bodies(rbs, nb, alias, glob, scale, xf, bone_node, node_pos, vrm_of)
    cloth_normals = _ClothNormals.from_cloth(cloth if cfg.leg_proxy else None, chains)
    hips_pos = xf(bpos[human_b["hips"]]) if "hips" in human_b else (0.0, 0.0, 0.0)

    stats = _Stats(skipped_lower=skipped_lower)
    plans = []
    for chain in chains:
        plan = _plan_chain(
            chain, cfg, bones, rbs, dyn, parents, children, human_set, alias,
            bpos, glob, scale, xf, bone_node, node_pos, up_fn, link,
            bank, cloth_normals, hips_pos, stats,
        )
        if plan is not None:
            plans.append(plan)

    if not plans:
        if log and stats.skipped_lower:
            log("SpringBone：按设置跳过 %d 条下半身物理链，没有可输出的链" % stats.skipped_lower)
        return None

    ext, n_cols, n_groups = _emit_springs(plans, link, parents, bone_node, add_node, set_parent, bank, stats)
    cross = _count_cross_joints(joints, rbs, dyn, nb, up_fn)
    _log_summary(log, cfg, stats, len(ext["springs"]), n_cols, n_groups, cross)
    return ext


def _build_springs(model, parents, alias, human_b, glob, bpos, scale, xf,
                   bone_node, node_pos, add_node, include_lower=True,
                   stiffness_mul=1.0, gravity=0.0, gravity_lower=0.1,
                   seg_min=0.12, seg_min_lower=0.05, omega=0.15, omega_lower=2.0,
                   drag=0.6, drag_lower=0.6, hit_min_lower=0.045,
                   hair_arm_collide=True, stiff_min=2.0, limb_collide=False,
                   gravity_limb=None, omega_max=None, min_chain_len=0.05,
                   drag_limb=None, omega_max_lower=None, limb_min_len=0.12,
                   stiff_max=10.0, shrink_leg_col=True, omega_limb=0.5,
                   set_parent=None, cloth=None, leg_proxy=True, leg_proxy_max=1.0, leg_proxy_grid=0.005,
                   log=None):
    """向后兼容包装：把旧的扁平关键字参数转成 SpringConfig 后调用 build_springs。"""
    cfg = SpringConfig.from_legacy(
        include_lower=include_lower, stiffness_mul=stiffness_mul,
        gravity=gravity, gravity_lower=gravity_lower,
        seg_min=seg_min, seg_min_lower=seg_min_lower,
        omega=omega, omega_lower=omega_lower,
        drag=drag, drag_lower=drag_lower, hit_min_lower=hit_min_lower,
        hair_arm_collide=hair_arm_collide, stiff_min=stiff_min,
        limb_collide=limb_collide, gravity_limb=gravity_limb,
        omega_max=omega_max, min_chain_len=min_chain_len,
        drag_limb=drag_limb, omega_max_lower=omega_max_lower,
        limb_min_len=limb_min_len, stiff_max=stiff_max,
        shrink_leg_col=shrink_leg_col, omega_limb=omega_limb,
        leg_proxy=leg_proxy, leg_proxy_max=leg_proxy_max, leg_proxy_grid=leg_proxy_grid,
    )
    return build_springs(model, parents, alias, human_b, glob, bpos, scale, xf,
                         bone_node, node_pos, add_node, cfg=cfg,
                         set_parent=set_parent, cloth=cloth, log=log)
