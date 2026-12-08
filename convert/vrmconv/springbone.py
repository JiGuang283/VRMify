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
from collections import Counter, deque
from dataclasses import dataclass, field, replace
import math
import re
import unicodedata

from convert import rules as _rules_mod
from .mathutil import _I3, _m3mul, _m3vec


FLAT_MIN = 8                                  # 平铺的物理骨至少几根才按关节连链
_SKIRT_BRANCH_MIN_LEN = 0.012                 # 裙摆主链分叉末节放宽后的最小链长（m）
_REACH_MARGIN = 0.05                          # Guard 5c 跨区不可达碰撞体裁剪的垂直可达余量（m）
_GRAVITY_ZERO_EPS = 0.005                     # Guard 3 反算重力低于此死区直接归零
_NARROW_JOINT_MIN_DEG = 0.01                  # Guard 4 窄限位非零角度下界（度）
_NARROW_JOINT_SPRING_EPS = 1e-4               # Guard 4 旋转弹簧刚度判零阈值
_SHRINK_LEG_MARGIN = 0.005                    # 静止重叠时缩小大腿碰撞体的额外安全余量（m）
_SHRINK_LEG_MIN_RADIUS = 0.02                 # 缩小大腿碰撞体后允许保留的最小半径（m）
_SHRINK_LEG_MIN_RATIO = 0.4                   # 缩小大腿碰撞体后允许保留的最小半径比例
_HIT_CLEARANCE_RATIO = 0.9                    # 静止贴体单节 hitRadius 退让比例
_HIT_MIN_RADIUS = 0.002                       # 单节 hitRadius 安全下限（m）
_TORSO = {"hips", "spine", "chest", "upperChest"}
_HEAD = {"head", "neck", "jaw", "leftEye", "rightEye"}
_ARM_PARTS = ("Shoulder", "Arm", "Hand", "Thumb", "Index", "Middle", "Ring", "Little")
_LEG_PARTS = ("Leg", "Foot", "Toes")
_MASK_SPLIT_KINDS = ("skirt", "ribbon", "tail_cape")
_KIND_ORDER = ("skirt", "ribbon", "tail_cape", "hair", "bust", "arm", "leg")
_KIND_LABEL = {
    "skirt": "裙摆 %d",
    "ribbon": "飘带 %d",
    "tail_cape": "尾/披风 %d",
    "hair": "头发 %d",
    "bust": "胸 %d",
    "arm": "手臂 %d",
    "leg": "腿部 %d",
}


# --------------------------------------------------------------- 策略与配置 --
@dataclass(frozen=True)
class SpringPolicy:
    """单类物理链的标定参数。

    * 硬度按「每帧回正角度」换算：stiffness = omega × 节长 × 60，再夹在 [stiff_min, stiff_max] 内，
      并由 omega_max 限制短节受 stiff_min 拉高后的最大回正角速度。
    """
    omega: float                              # 每帧回正角速度（rad/帧）
    drag: float                               # 阻尼（dragForce）
    gravity: float                            # 重力（gravityPower）
    seg_min: float                            # 抽稀最小节长（m）：短于此值的中间骨刚性跟随上一关节
    hit_min: float                            # 关节碰撞半径下限（m）
    min_len: float                            # 链总长下限（m）：过短只高频颤动，不做 SpringBone
    hit_max: float = 0.05                     # 关节碰撞半径上限（m）
    stiff_min: float = 0.8
    stiff_max: float = 10.0
    omega_max: float = None
    collide: bool = True                      # 是否参与碰撞体检测


@dataclass(frozen=True)
class SpringGuards:
    """底层物理不变量护栏与碰撞行为开关（单一真值源来自 convert/rules/default.json）。"""
    max_osc_hz: float = 8.0                   # Guard 1：three-vrm 球面归一化方程在 60fps 下的最大自由振荡频率（Hz）；None 关闭
    hit_len_ratio: float = 0.72               # Guard 2：单节碰撞半径 <= seg_len * hit_len_ratio（防球比骨长引发弹跳）
    short_skirt_len: float = 0.10             # 短裙饰阈值（m）：< 此长度的短裙边降刚度缩球；None 关闭
    short_skirt_omega: float = 0.60           # 短裙饰软化后的最大回正角速度上限
    short_skirt_drag: float = 0.75            # 短裙饰软化后的阻尼下限
    short_skirt_omega_max: float = 0.90       # 短裙饰软化后的 omega_max 上限；None 沿用策略值
    short_skirt_hit_ratio: float = 0.50       # 短裙饰软化后的碰撞半径/节长上限；None 沿用 hit_len_ratio
    gravity_rest_budget: float = 0.015        # Guard 3：单链理论静止重力下坠预算（m）；None 关闭
    bust_max_len: float = 0.18                # 胸骨几何判定链长上限（m）
    bust_max_bones: int = 3                   # 胸骨几何判定原始物理骨数上限
    narrow_joint_deg: float = 10.0            # Guard 4：PMX 窄限位短饰品角度上限（度）；None 关闭
    narrow_joint_max_bones: int = 2           # 仅对 <= 此骨数的短半刚性饰品提高阻尼，不误伤长发/裙摆
    narrow_joint_drag: float = 0.80           # 窄限位短饰品阻尼下限
    long_chain_joints: int = 10               # Guard 5a：超长链有效节数门槛；None 关闭
    long_chain_drag: float = 0.72             # 超长链中下段阻尼下限
    shrink_leg_col_kinds: tuple = ("skirt", "ribbon", "tail_cape")
    prune_unreachable_colliders: bool = True  # Guard 5c：按几何可达性保守裁剪跨区不可达碰撞体
    hair_arm_collide: bool = True             # 头部链是否碰手臂（和 VRoid 一致，放下手臂不穿发）
    shrink_leg_col: bool = True               # 贴腿裙摆/飘带静止重叠时缩小大腿碰撞体而非直接丢弃
    leg_proxy: bool = True                    # 裙摆 × 腿部胶囊按裙片法线平移代理，避免腿把相邻链劈开
    leg_proxy_max: float = 1.0                # 代理平移上限（倍腿半径）


def _policy_from_dict(p, base=None):
    def _v(k, default):
        return p[k] if k in p else (getattr(base, k) if base is not None else default)

    om_max = _v("omega_max", None)
    return SpringPolicy(
        omega=float(_v("omega", 0.15)),
        drag=float(_v("drag", 0.64)),
        gravity=float(_v("gravity", 0.0)),
        seg_min=float(_v("seg_min", 0.12)),
        hit_min=float(_v("hit_min", 0.01)),
        min_len=float(_v("min_len", 0.05)),
        hit_max=float(_v("hit_max", 0.05)),
        stiff_min=float(_v("stiff_min", 0.8)),
        stiff_max=float(_v("stiff_max", 10.0)),
        omega_max=None if om_max is None else float(om_max),
        collide=bool(_v("collide", True)),
    )


def _guards_from_dict(raw_g, base=None):
    b = SpringGuards() if base is None else base
    raw_g = raw_g or {}

    def _opt_float(k):
        v = raw_g[k] if k in raw_g else getattr(b, k)
        return None if v is None else float(v)

    def _opt_int(k):
        v = raw_g[k] if k in raw_g else getattr(b, k)
        return None if v is None else int(v)

    def _req_float(k):
        return float(raw_g[k] if k in raw_g else getattr(b, k))

    def _req_int(k):
        return int(raw_g[k] if k in raw_g else getattr(b, k))

    def _req_bool(k):
        return bool(raw_g[k] if k in raw_g else getattr(b, k))

    sk_kinds = raw_g["shrink_leg_col_kinds"] if "shrink_leg_col_kinds" in raw_g else b.shrink_leg_col_kinds
    return SpringGuards(
        max_osc_hz=_opt_float("max_osc_hz"),
        hit_len_ratio=_opt_float("hit_len_ratio"),
        short_skirt_len=_opt_float("short_skirt_len"),
        short_skirt_omega=_req_float("short_skirt_omega"),
        short_skirt_drag=_req_float("short_skirt_drag"),
        short_skirt_omega_max=_opt_float("short_skirt_omega_max"),
        short_skirt_hit_ratio=_opt_float("short_skirt_hit_ratio"),
        gravity_rest_budget=_opt_float("gravity_rest_budget"),
        bust_max_len=_req_float("bust_max_len"),
        bust_max_bones=_req_int("bust_max_bones"),
        narrow_joint_deg=_opt_float("narrow_joint_deg"),
        narrow_joint_max_bones=_req_int("narrow_joint_max_bones"),
        narrow_joint_drag=_req_float("narrow_joint_drag"),
        long_chain_joints=_opt_int("long_chain_joints"),
        long_chain_drag=_req_float("long_chain_drag"),
        shrink_leg_col_kinds=tuple(sk_kinds) if sk_kinds is not None else (),
        prune_unreachable_colliders=_req_bool("prune_unreachable_colliders"),
        hair_arm_collide=_req_bool("hair_arm_collide"),
        shrink_leg_col=_req_bool("shrink_leg_col"),
        leg_proxy=_req_bool("leg_proxy"),
        leg_proxy_max=_req_float("leg_proxy_max"),
    )


# 单一数据源：默认分类正则、七类策略表与护栏全部直接派生自 convert/rules/default.json
#   hair      — 头发及未垂过胯部的上半身小摆件（经 55 模型实测标定，兼顾长发柔顺与短碎发不抖）
#   bust      — 胸部物理骨（高阻尼不碰撞，避免走路翻折）
#   skirt     — 真正围腿裙摆（保留 5 cm 节距与 4 cm 碰撞球防大腿穿模）
#   ribbon    — 丝带/腰带/背带/蝴蝶结/飘带/腰包/怀表（独立软策略，不吃裙摆高硬度）
#   tail_cape — 尾巴/披风/翅膀（零重力防斜伸长链静止下坠）
#   arm       — 手臂袖子/花边/吊坠（5.5 cm 下限救活袖口花边，高阻尼不碰撞）
#   leg       — 腿/脚上鞋带/蝴蝶结/腿饰（强过阻尼不碰撞，走路自然摆动且跑步不甩飞）
_DEF_RULES = _rules_mod.default_ruleset()
DEFAULT_CLASSIFY = dict(_DEF_RULES.phys_classify)
DEFAULT_POLICIES = {k: _policy_from_dict(v) for k, v in _DEF_RULES.phys_policies.items()}
DEFAULT_GUARDS = _guards_from_dict(_DEF_RULES.phys_guards)


def _apply_legacy_opts(cfg, opts):
    """把旧的扁平标量参数（spring_opts / from_legacy）叠在已有 SpringConfig 上，不丢弃规则层。"""
    if not opts:
        return cfg
    policies = dict(cfg.policies)
    hair = policies["hair"]
    skirt = policies["skirt"]
    arm = policies["arm"]
    leg = policies["leg"]

    h_kw = {}
    if "omega" in opts:
        h_kw["omega"] = float(opts["omega"])
    if "drag" in opts:
        h_kw["drag"] = float(opts["drag"])
    if "gravity" in opts:
        h_kw["gravity"] = float(opts["gravity"])
    if "seg_min" in opts:
        h_kw["seg_min"] = float(opts["seg_min"])
    if "min_chain_len" in opts:
        h_kw["min_len"] = float(opts["min_chain_len"])
    if "stiff_min" in opts:
        h_kw["stiff_min"] = float(opts["stiff_min"])
    if "stiff_max" in opts:
        h_kw["stiff_max"] = float(opts["stiff_max"])
    if "omega_max" in opts:
        h_kw["omega_max"] = None if opts["omega_max"] is None else float(opts["omega_max"])
    if h_kw:
        hair = replace(hair, **h_kw)

    s_kw = {}
    if "omega_lower" in opts:
        s_kw["omega"] = float(opts["omega_lower"])
    if "drag_lower" in opts:
        s_kw["drag"] = float(opts["drag_lower"])
    if "gravity_lower" in opts:
        s_kw["gravity"] = float(opts["gravity_lower"])
    if "seg_min_lower" in opts:
        s_kw["seg_min"] = float(opts["seg_min_lower"])
    if "hit_min_lower" in opts:
        s_kw["hit_min"] = float(opts["hit_min_lower"])
    if "min_chain_len" in opts:
        s_kw["min_len"] = float(opts["min_chain_len"])
    if "stiff_min" in opts and float(opts["stiff_min"]) != DEFAULT_POLICIES["hair"].stiff_min:
        s_kw["stiff_min"] = float(opts["stiff_min"])
    if "stiff_max" in opts:
        s_kw["stiff_max"] = float(opts["stiff_max"])
    if "omega_max_lower" in opts:
        s_kw["omega_max"] = None if opts["omega_max_lower"] is None else float(opts["omega_max_lower"])
    if s_kw:
        skirt = replace(skirt, **s_kw)

    a_kw = {}
    if "omega_limb" in opts:
        a_kw["omega"] = hair.omega if opts["omega_limb"] is None else float(opts["omega_limb"])
    if "drag_limb" in opts:
        a_kw["drag"] = hair.drag if opts["drag_limb"] is None else float(opts["drag_limb"])
    if "gravity_limb" in opts:
        a_kw["gravity"] = hair.gravity if opts["gravity_limb"] is None else float(opts["gravity_limb"])
    elif "gravity" in opts:
        a_kw["gravity"] = hair.gravity
    if "seg_min" in opts and float(opts["seg_min"]) != DEFAULT_POLICIES["hair"].seg_min:
        a_kw["seg_min"] = float(opts["seg_min"])
    if "min_chain_len" in opts or "limb_min_len" in opts:
        mc = float(opts.get("min_chain_len", hair.min_len))
        lm = float(opts.get("limb_min_len", arm.min_len))
        a_kw["min_len"] = max(mc, lm)
    if "stiff_min" in opts and float(opts["stiff_min"]) != DEFAULT_POLICIES["hair"].stiff_min:
        a_kw["stiff_min"] = float(opts["stiff_min"])
    if "stiff_max" in opts:
        a_kw["stiff_max"] = float(opts["stiff_max"])
    if "omega_max" in opts:
        a_kw["omega_max"] = None if opts["omega_max"] is None else float(opts["omega_max"])
    if "limb_collide" in opts:
        a_kw["collide"] = bool(opts["limb_collide"])
    if a_kw:
        arm = replace(arm, **a_kw)

    l_kw = {}
    if "omega" in opts and float(opts["omega"]) != DEFAULT_POLICIES["hair"].omega:
        l_kw["omega"] = float(opts["omega"])
    if "drag" in opts and float(opts["drag"]) != DEFAULT_POLICIES["hair"].drag:
        l_kw["drag"] = float(opts["drag"])
    if "gravity" in opts:
        l_kw["gravity"] = float(opts["gravity"])
    if "seg_min" in opts and float(opts["seg_min"]) != DEFAULT_POLICIES["hair"].seg_min:
        l_kw["seg_min"] = float(opts["seg_min"])
    if "min_chain_len" in opts or "limb_min_len" in opts:
        mc = float(opts.get("min_chain_len", hair.min_len))
        if "limb_min_len" in opts:
            l_kw["min_len"] = max(mc, float(opts["limb_min_len"]))
        else:
            l_kw["min_len"] = max(mc, leg.min_len)
    if "stiff_min" in opts and float(opts["stiff_min"]) != DEFAULT_POLICIES["hair"].stiff_min:
        l_kw["stiff_min"] = float(opts["stiff_min"])
    if "stiff_max" in opts and float(opts["stiff_max"]) != DEFAULT_POLICIES["hair"].stiff_max:
        l_kw["stiff_max"] = float(opts["stiff_max"])
    if "omega_max" in opts and opts["omega_max"] != DEFAULT_POLICIES["hair"].omega_max:
        l_kw["omega_max"] = None if opts["omega_max"] is None else float(opts["omega_max"])
    if l_kw:
        leg = replace(leg, **l_kw)

    policies.update({"hair": hair, "skirt": skirt, "arm": arm, "leg": leg})
    return replace(
        cfg,
        include_lower=bool(opts.get("include_lower", cfg.include_lower)),
        stiffness_mul=float(opts.get("stiffness_mul", cfg.stiffness_mul)),
        hair_arm_collide=bool(opts.get("hair_arm_collide", cfg.hair_arm_collide)),
        shrink_leg_col=bool(opts.get("shrink_leg_col", cfg.shrink_leg_col)),
        leg_proxy=bool(opts.get("leg_proxy", cfg.leg_proxy)),
        leg_proxy_max=float(opts.get("leg_proxy_max", cfg.leg_proxy_max)),
        leg_proxy_grid=float(opts.get("leg_proxy_grid", cfg.leg_proxy_grid)),
        policies=policies,
    )


@dataclass(frozen=True)
class SpringConfig:
    """SpringBone 构建配置：全局/关系开关 + 七类策略表 + 分类正则 + 五条护栏。"""
    include_lower: bool = True                # 是否转换裙摆类（skirt）
    stiffness_mul: float = 1.0                # 硬度整体倍率（界面滑块 / CLI --spring-stiffness）
    hair_arm_collide: bool = DEFAULT_GUARDS.hair_arm_collide
    shrink_leg_col: bool = DEFAULT_GUARDS.shrink_leg_col
    leg_proxy: bool = DEFAULT_GUARDS.leg_proxy
    leg_proxy_max: float = DEFAULT_GUARDS.leg_proxy_max
    leg_proxy_grid: float = 0.005             # 代理平移去重网格（m，内部数值量化步长）
    policies: dict = field(default_factory=lambda: dict(DEFAULT_POLICIES))
    classify: dict = field(default_factory=lambda: dict(DEFAULT_CLASSIFY))
    guards: SpringGuards = field(default_factory=lambda: DEFAULT_GUARDS)
    chain_overrides: tuple = ()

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
        """从 RuleSet 构造 SpringConfig；仅当调用方显式给出 gravity / spring_opts 时叠加覆盖规则值。"""
        policies = dict(DEFAULT_POLICIES)
        raw_pols = (rules.phys_policies if rules is not None else None) or {}
        for kind, p in raw_pols.items():
            if not isinstance(p, dict):
                continue
            base = policies.get(kind, DEFAULT_POLICIES["hair"])
            policies[kind] = _policy_from_dict(p, base=base)
        if gravity is not None:
            for k in ("hair", "arm", "leg", "ribbon", "tail_cape"):
                if k in policies:
                    policies[k] = replace(policies[k], gravity=float(gravity))
        if gravity_lower is not None and "skirt" in policies:
            policies["skirt"] = replace(policies["skirt"], gravity=float(gravity_lower))

        classify = dict(DEFAULT_CLASSIFY)
        if rules is not None and rules.phys_classify:
            classify.update(rules.phys_classify)

        raw_g = (rules.phys_guards if rules is not None else None) or {}
        guards = _guards_from_dict(raw_g, base=DEFAULT_GUARDS)
        chain_overrides = (tuple(rules.phys_chain_overrides)
                           if (rules is not None and rules.phys_chain_overrides) else ())
        cfg = cls(
            include_lower=include_lower,
            stiffness_mul=stiffness_mul,
            hair_arm_collide=guards.hair_arm_collide,
            shrink_leg_col=guards.shrink_leg_col,
            leg_proxy=guards.leg_proxy,
            leg_proxy_max=guards.leg_proxy_max,
            policies=policies,
            classify=classify,
            guards=guards,
            chain_overrides=chain_overrides,
        )
        if spring_opts:
            # 保留旧参数扫描入口，并将显式参数叠在 rules 结果之上（不再丢弃 rules）
            kw = dict(spring_opts)
            if gravity is not None:
                kw.setdefault("gravity", gravity)
            if gravity_lower is not None:
                kw.setdefault("gravity_lower", gravity_lower)
            cfg = _apply_legacy_opts(cfg, kw)
        return cfg

    @classmethod
    def from_legacy(cls, *, include_lower=True, stiffness_mul=1.0, **kw):
        """兼容旧的扁平标量参数（统一走 from_rules + _apply_legacy_opts，单一构造路径）。"""
        return cls.from_rules(None, include_lower=include_lower, stiffness_mul=stiffness_mul, spring_opts=kw)


@dataclass
class _Chain:
    """拆链后的原始物理骨链（尚未抽稀和挂载碰撞体）。"""
    bones: list
    kind: str                                 # "hair"|"bust"|"skirt"|"ribbon"|"tail_cape"|"arm"|"leg"
    anchor: str                               # 最近的 humanoid 祖先骨位名，没有为空串
    limb: tuple                               # (side, "arm"|"leg") 或 None
    flat_group: int                           # 若链内包含平铺连链骨，记其平铺父骨号，否则 None
    override: dict = field(default_factory=dict)  # 命中的 physics.chain_overrides 合并结果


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
    next_node: int = None                     # 掩码切链时紧随本段末节的下游首节点（保持父子连接）
    center: object = None                     # 单链自定义 center（int 节点号或 "root"，None 用全局默认）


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
    by_kind: Counter = field(default_factory=Counter)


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


def _collider_role_bucket(role):
    """碰撞体挂载骨位 → 6 区域桶名（head / torso / arm / hand / leg / foot），未知为空串。"""
    if not role:
        return ""
    if role in _HEAD:
        return "head"
    if role in _TORSO:
        return "torso"
    if any(k in role for k in ("Hand", "Thumb", "Index", "Middle", "Ring", "Little")):
        return "hand"
    if any(k in role for k in ("Shoulder", "Arm")):
        return "arm"
    if any(k in role for k in ("Foot", "Toes")):
        return "foot"
    if "Leg" in role:
        return "leg"
    return ""


def _match_chain_overrides(chain_bones, bones, overrides):
    """按顺序匹配 physics.chain_overrides（逐骨比对 name / name_en），返回合并后的覆写字典。"""
    if not overrides or bones is None:
        return {}
    names = []
    for b in chain_bones:
        if 0 <= b < len(bones):
            for k in ("name", "name_en"):
                s = bones[b].get(k) or ""
                if s:
                    names.append(s)
    if not names:
        return {}
    merged = {}
    for ov in overrides:
        pat = ov["match"]
        if not any(pat.search(s) for s in names):
            continue
        excl = ov.get("exclude")
        if excl is not None and any(excl.search(s) for s in names):
            continue
        for k, v in ov.items():
            if k not in ("match", "exclude"):
                merged[k] = v
    return merged


def _resolve_chain_center(center_spec, root_bone, flat_group, bones, parents, link, alias, human_b, bone_node, log):
    """解析 chain_overrides.center；严格校验为链首祖先节点，不满足时记警告并忽略。"""
    if not center_spec:
        return None
    if center_spec == "root":
        return "root"
    nb = len(bones)

    def eff_parent(b):
        if flat_group is not None and b in link and parents[b] == flat_group:
            p = link[b]
        else:
            p = parents[b]
        return alias.get(p, p) if p in alias else p

    c_bone = None
    if center_spec == "parent":
        p = eff_parent(root_bone)
        if 0 <= p < nb:
            c_bone = p
    elif human_b and center_spec in human_b:
        c_bone = human_b[center_spec]
    else:
        for i, b in enumerate(bones):
            if b.get("name") == center_spec or b.get("name_en") == center_spec:
                c_bone = alias.get(i, i)
                if i not in alias:
                    break
    valid = False
    if c_bone is not None and c_bone != root_bone and 0 <= c_bone < nb:
        cur = eff_parent(root_bone)
        seen = {root_bone}
        while 0 <= cur < nb and cur not in seen:
            if cur == c_bone:
                valid = True
                break
            seen.add(cur)
            cur = eff_parent(cur)
    c_node = bone_node(c_bone) if valid else None
    if c_node is None:
        if log:
            log("SpringBone 规则：%s 的 center=%s 不是链首祖先节点，已忽略"
                % (bones[root_bone]["name"] or ("bone%d" % root_bone), center_spec), "warn")
        return None
    return c_node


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
    anchor: str = ""                          # 所在骨或其最近 humanoid 祖先骨位名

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
    def from_rigid_bodies(cls, rbs, nb, alias, glob, scale, xf, bone_node, node_pos, vrm_of, parents=None):
        def nearest_role(b):
            cur = b
            seen = set()
            while 0 <= cur < nb and cur not in seen:
                if cur in vrm_of:
                    return vrm_of[cur]
                if parents is None:
                    break
                seen.add(cur)
                cur = parents[cur]
            return ""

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
            role = vrm_of.get(b, "")
            items.append(_Collider(node=node, shape=shape, group=rb["group"], mask=rb["mask"],
                                   world_a=p0, world_b=p1, radius=rad,
                                   role=role, anchor=role or nearest_role(b)))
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
                world_a=src.world_a, world_b=src.world_b, radius=rq, role=src.role, anchor=src.anchor,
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
                world_b=wb, radius=src.radius, role=src.role, anchor=src.anchor,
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
        if getattr(vnrm, "is_vec3view", False):
            pnu = vnrm.pnu
            off = vnrm.offset
            ov_get = vnrm.overrides.get
            for vi, wl in enumerate(vweights):
                for b, w in wl:
                    if b in want and w > 0.3:
                        n = ov_get(vi)
                        if n is None:
                            o = vi * 8 + off
                            n = (pnu[o], pnu[o + 1], pnu[o + 2])
                        x, y, z = xf_dir(n)
                        c = cov.setdefault(b, [0.0] * 6)
                        for k, v in enumerate((x * x, y * y, z * z, x * y, x * z, y * z)):
                            c[k] += w * v
        else:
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


def _chain_name_text(bones, chain_bones):
    """取链根骨的中英文名并做 NFKC 归一化（统一全/半角片假名，如 ﾘﾎﾞﾝ → リボン）。"""
    if not bones or not chain_bones:
        return ""
    b0 = bones[chain_bones[0]]
    return unicodedata.normalize("NFKC", (b0.get("name") or "") + " " + (b0.get("name_en") or ""))


def _classify_chain(chain_bones, anc, limb, bpos, hips_y, is_flat=False,
                    bones=None, chain_len_m=None, classify=None, guards=None):
    """7 类混合分类器：先 NFKC 归一化骨名，再按拓扑 + 语义 + 几何严格优先级归类。

    1. 头部/颈部（anc in _HEAD）→ "hair"（保护头部马尾/耳羽/发带/头铃）
    2. 腿部/胯部软组织骨（ふくらはぎ / 太もも / 尻肉 / 臀肉，排除 ribbon）→ "skip"；其余四肢 → "arm" / "leg"
    3. 躯干且命中 sleeve → "arm"（挂在 chest/shoulder 的袖子）
    4. 躯干且命中 bust（排除 ribbon）+ 几何门控（长度 <= bust_max_len 且骨数 <= bust_max_bones）→ "bust"
    5. 命中 tail_cape → "tail_cape"
    6. 命中 ribbon → "ribbon"（复合名如 DressBow / DressBelt / 裙帶 优先于 skirt）
    7. 挂 hips 或垂过 hips_y → "skirt"
    8. 兜底 → "hair"
    """
    cls_re = DEFAULT_CLASSIFY if classify is None else classify
    g = DEFAULT_GUARDS if guards is None else guards
    txt = _chain_name_text(bones, chain_bones) if bones is not None else ""

    def _hit(key):
        pat = cls_re.get(key)
        return bool(txt and pat is not None and pat.search(txt))

    if anc in _HEAD:
        return "hair"
    if ((limb is not None and limb[1] == "leg") or anc == "hips") and _hit("soft_tissue") and not _hit("ribbon"):
        return "skip"
    if limb is not None:
        return limb[1]
    if anc in _TORSO and _hit("sleeve"):
        return "arm"
    if anc in _TORSO and _hit("bust") and not _hit("ribbon"):
        if len(chain_bones) <= g.bust_max_bones and (chain_len_m is None or chain_len_m <= g.bust_max_len):
            return "bust"
    if _hit("tail_cape"):
        return "tail_cape"
    if _hit("ribbon"):
        return "ribbon"
    if anc == "hips" or ((anc in _TORSO or (not anc and is_flat)) and hips_y is not None
                         and min(bpos[b][1] for b in chain_bones) < hips_y):
        return "skirt"
    return "hair"


def _est_chain_len_m(chain_bones, bones, bpos, parents, children, dyn, human_set, alias, up_fn, link, glob, scale):
    """不依赖场景树节点估算单条链长度（米），供分类器几何门控使用。"""
    last = chain_bones[-1]
    real = [c for c in children[last] if c not in dyn and c not in human_set and c not in alias]
    tpos_pmx = bpos[real[0]] if real else _tail_pos(last, bones, bpos, parents, up_fn, link, glob)
    raw = math.dist(bpos[last], tpos_pmx) + sum(
        math.dist(bpos[a], bpos[b]) for a, b in zip(chain_bones, chain_bones[1:]))
    return raw * scale


def _discover_chains(nb, dyn, parents, link, bpos, human_b, vrm_of, include_lower,
                     bones=None, children=None, glob=None, scale=1.0,
                     human_set=None, alias=None, cfg=None):
    """按物理父子 / 关节连链拆出所有链并分类，返回 (chains, skipped_lower, up_fn)。"""
    def up(b):
        p = parents[b]
        return p if p in dyn else link.get(b, -1)

    dkids = [[] for _ in range(nb)]
    for c in dyn:
        u = up(c)
        if u >= 0:
            dkids[u].append(c)

    if children is None and bones is not None:
        children = [[] for _ in range(nb)]
        for i, p in enumerate(parents):
            if 0 <= p < nb:
                children[p].append(i)
    hset = set(human_b.values()) if human_set is None else human_set
    aset = set() if alias is None else alias
    classify = cfg.classify if cfg is not None else DEFAULT_CLASSIFY
    guards = cfg.guards if cfg is not None else DEFAULT_GUARDS
    policies = cfg.policies if cfg is not None else DEFAULT_POLICIES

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
        ov = _match_chain_overrides(chain_bones, bones, cfg.chain_overrides if cfg is not None else ())
        if ov.get("enabled") is False:
            continue
        clen = (_est_chain_len_m(chain_bones, bones, bpos, parents, children, dyn, hset, aset, up, link, glob, scale)
                if bones is not None else None)
        kind = _classify_chain(chain_bones, anc, limb, bpos, hips_y, is_flat=flat_group is not None,
                               bones=bones, chain_len_m=clen, classify=classify, guards=guards)
        if "kind" in ov:
            kind = ov["kind"]
        elif kind == "skip":
            continue
        if kind not in policies:
            kind = "hair"
        if kind == "skirt" and not include_lower:
            skipped_lower += 1
            continue
        chains.append(_Chain(bones=chain_bones, kind=kind, anchor=anc, limb=limb, flat_group=flat_group,
                             override=ov))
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


def _collision_runs(signatures):
    """按连续相同的碰撞体掩码签名将链切分为半开区间 [(lo, hi), ...]。"""
    if not signatures:
        return []
    starts = [0] + [i for i in range(1, len(signatures)) if signatures[i] != signatures[i - 1]]
    return list(zip(starts, starts[1:] + [len(signatures)]))


def _decimate_chain(chain_bones, pos, tpos, seg_min, mask_fn=None):
    """按 seg_min 抽稀链骨：离上一关节不到 seg_min 且碰撞掩码相同的中间骨刚性跟随上一关节。
    返回 (保留的关节骨列表, 各节包含的原始骨切片列表)。"""
    kept_idx = [0]
    prev_sig = mask_fn(chain_bones[0]) if mask_fn is not None else None
    for i in range(1, len(chain_bones)):
        d = math.dist(pos[chain_bones[i]], pos[chain_bones[kept_idx[-1]]])
        sig = mask_fn(chain_bones[i]) if mask_fn is not None else None
        if d >= seg_min or (sig != prev_sig and d > 1e-5):
            kept_idx.append(i)
            prev_sig = sig
    if len(kept_idx) > 1 and math.dist(pos[chain_bones[kept_idx[-1]]], tpos) < seg_min * 0.5:
        if mask_fn is None or mask_fn(chain_bones[kept_idx[-1]]) == mask_fn(chain_bones[kept_idx[-2]]):
            kept_idx.pop()                        # 最后一节太短且掩码未变：并进上一节
    kept = [chain_bones[i] for i in kept_idx]
    bounds = kept_idx + [len(chain_bones)]
    segs = [chain_bones[bounds[i]:bounds[i + 1]] for i in range(len(kept))]
    return kept, segs


def _build_joint_limits(rbs, joints, alias=None):
    """解析 PMX Joint 的旋转限位与弹簧刚度：bone → [(peer_bone, max_span_deg, spring_rot_mag)]（双向索引并按 alias 归一）。"""
    out = {}
    nrb = len(rbs)
    al = alias or {}
    for jt in joints or ():
        ra, rb_ = jt.get("rb_a", -1), jt.get("rb_b", -1)
        if not (0 <= ra < nrb and 0 <= rb_ < nrb):
            continue
        ba = al.get(rbs[ra]["bone"], rbs[ra]["bone"])
        bb = al.get(rbs[rb_]["bone"], rbs[rb_]["bone"])
        if ba < 0 or bb < 0 or ba == bb:
            continue
        rmin = jt.get("rot_min") or (0.0, 0.0, 0.0)
        rmax = jt.get("rot_max") or (0.0, 0.0, 0.0)
        srot = jt.get("spring_rot") or (0.0, 0.0, 0.0)
        span_deg = math.degrees(max(abs(rmax[k] - rmin[k]) for k in range(3)))
        srot_mag = max(abs(x) for x in srot)
        out.setdefault(bb, []).append((ba, span_deg, srot_mag))
        out.setdefault(ba, []).append((bb, span_deg, srot_mag))
    return out


def _is_narrow_joint_chain(chain_bones, parents, up_fn, joint_limits, guards, alias=None):
    """Guard 4：判断是否为短且全纵向关节极窄限位（0 < span <= narrow_joint_deg 且无旋转弹簧）的半刚性饰品。"""
    if not joint_limits or guards.narrow_joint_deg is None or len(chain_bones) > guards.narrow_joint_max_bones:
        return False
    al = alias or {}
    spans = []
    for i, b in enumerate(chain_bones):
        pb = up_fn(b) if i > 0 else parents[b]
        pb_key = al.get(pb, pb)
        b_key = al.get(b, b)
        for peer, sp_deg, sr_mag in joint_limits.get(b_key, ()):
            if peer == pb_key:
                spans.append((sp_deg, sr_mag))
    if not spans:
        return False
    return all(_NARROW_JOINT_MIN_DEG < sp <= guards.narrow_joint_deg and sr < _NARROW_JOINT_SPRING_EPS
               for sp, sr in spans)


def _cap_chain_gravity(pts, joints, g_policy, budget):
    """Guard 3：按 three-vrm 静平衡解析静下坠预算反算单链安全重力上限，避免斜伸长链静止塌陷。"""
    if g_policy <= 0.0 or budget is None:
        return g_policy
    coeff = 0.0
    acc_ang = 0.0
    for i, jt in enumerate(joints):
        p0, p1 = pts[i], pts[i + 1]
        L = math.dist(p0, p1)
        if L < 1e-6:
            continue
        st = max(jt["stiffness"], 1e-4)
        cos_down = -(p1[1] - p0[1]) / L
        sin_t = 1.0 if cos_down < 0.0 else math.sqrt(max(0.0, 1.0 - cos_down * cos_down))
        acc_ang += sin_t / st
        coeff += L * acc_ang
    if coeff <= 1e-9 or g_policy * coeff <= budget:
        return g_policy
    g_eff = budget / coeff
    return 0.0 if g_eff < _GRAVITY_ZERO_EPS else round(g_eff, 4)


def _max_omega_for_hz(drag, max_osc_hz):
    """three-vrm 球面归一化小角递推 (1+ω)θ_{t+1} - (2-d)θ_t + (1-d)θ_{t-1} = 0
    在 60fps 下对应自由振荡频率上限 max_osc_hz 的最大允许角速度 ω_cap(d)。"""
    c = math.cos(2.0 * math.pi * max_osc_hz / 60.0)
    denom = max(1e-6, 4.0 * c * c * max(1e-4, 1.0 - drag))
    return max(0.05, ((2.0 - drag) ** 2) / denom - 1.0)


def _segment_joint(seg_bones, length, policy, stiffness_mul, dyn, rbs, scale,
                   guards=None, drag_override=None, hit_ratio_override=None):
    """按类别策略与 Guard 1/2 计算单节 SpringBone 关节参数（不含 node）。"""
    g = DEFAULT_GUARDS if guards is None else guards
    drag = policy.drag if drag_override is None else drag_override
    s = max(policy.omega * length * 60.0, policy.stiff_min)
    if policy.omega_max is not None:
        s = min(s, policy.omega_max * length * 60.0)
    s = min(s, policy.stiff_max) * stiffness_mul
    # Guard 1：乘完 stiffness_mul 之后按 three-vrm 球面归一化方程的自由振荡频率上限封顶
    if g.max_osc_hz is not None and length > 1e-6:
        om_cap = _max_omega_for_hz(drag, g.max_osc_hz)
        s = min(s, om_cap * length * 60.0)
    stiff = round(max(0.0, s), 4)
    rad = max(_rigid_shape(rbs[dyn[b]], None)[1] for b in seg_bones) * scale
    rad = min(policy.hit_max, max(policy.hit_min, rad))
    # Guard 2：单节碰撞球半径受单节长度上限约束，杜绝短节球比骨长引发表面弹跳共振
    ratio = g.hit_len_ratio if hit_ratio_override is None else hit_ratio_override
    if ratio is not None and length > 1e-6:
        rad = min(rad, max(_HIT_MIN_RADIUS, length * ratio))
    return {
        "hitRadius": round(rad, 5),
        "stiffness": stiff,
        "gravityPower": policy.gravity,
        "gravityDir": [0.0, -1.0, 0.0],
        "dragForce": round(drag, 4),
    }


def _plan_chain(chain, cfg, bones, rbs, dyn, parents, children, human_set, alias,
                bpos, glob, scale, xf, bone_node, node_pos, up_fn, link,
                bank, cloth_normals, hips_pos, stats, joint_limits=None, hips_y_vrm=None,
                kept_base_by_bone=None, human_b=None, log=None):
    """单条物理链的纯计算规划（抽稀、硬度、五条护栏、按碰撞掩码切链、碰撞筛选、腿部代理与半径收缩）。返回 list[_ChainPlan]。"""
    policy = cfg.policies[chain.kind]
    guards = cfg.guards
    ov = chain.override or {}
    chain_bones = chain.bones
    orig_root = chain_bones[0]
    pin = ov.get("pin_roots", 0)
    if pin > 0:
        if pin >= len(chain_bones):
            return []
        chain_bones = chain_bones[pin:]
    if any(bone_node(b) is None for b in chain_bones):
        return []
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
    # 过短的链只会高频颤动，不做 SpringBone；
    # 但从裙摆主链末端分叉出来的裙边短节放宽至 1.2 cm，避免裙边一格软一格硬
    length = math.dist(pos[last], tpos) + sum(
        math.dist(pos[a], pos[b]) for a, b in zip(chain_bones, chain_bones[1:]))
    min_len = (min(policy.min_len, _SKIRT_BRANCH_MIN_LEN)
               if (chain.kind == "skirt" and up_fn(orig_root) >= 0) else policy.min_len)
    if length < min_len:
        stats.tiny += 1
        return []

    # 极短裙边/腰侧短裙饰（< short_skirt_len，如 7.7 cm 2 节裙饰）降刚度提阻尼缩球，不套用大长裙高硬度
    hit_ratio_ov = None
    if chain.kind == "skirt" and guards.short_skirt_len and length < guards.short_skirt_len:
        ss_om_max = guards.short_skirt_omega_max
        if policy.omega_max is not None and ss_om_max is not None:
            ss_om_max = min(policy.omega_max, ss_om_max)
        elif ss_om_max is None:
            ss_om_max = policy.omega_max
        policy = replace(
            policy,
            omega=min(policy.omega, guards.short_skirt_omega),
            drag=max(policy.drag, guards.short_skirt_drag),
            omega_max=ss_om_max,
        )
        if guards.short_skirt_hit_ratio is not None:
            hit_ratio_ov = (min(guards.hit_len_ratio, guards.short_skirt_hit_ratio)
                            if guards.hit_len_ratio is not None else guards.short_skirt_hit_ratio)

    # 逐链规则覆写（在短裙自动软化之后叠加，仍受 Guard 1/2/3 数学稳定性护栏保护）
    pol_kw = {k: ov[k] for k in ("omega", "drag", "gravity", "hit_max", "collide") if k in ov}
    if "omega" in pol_kw and policy.omega_max is not None and pol_kw["omega"] > policy.omega_max:
        pol_kw["omega_max"] = pol_kw["omega"]
    if "hit_max" in pol_kw and pol_kw["hit_max"] < policy.hit_min:
        pol_kw["hit_min"] = pol_kw["hit_max"]
    if pol_kw:
        policy = replace(policy, **pol_kw)

    excl_roles = ov.get("exclude_collider_roles") or ()
    on_head = chain.anchor in _HEAD
    is_lower_anchor = chain.anchor == "hips" or (chain.limb is not None and chain.limb[1] == "leg")
    split_by_mask = policy.collide and chain.kind in _MASK_SPLIT_KINDS
    mask_cache = {}
    if split_by_mask:
        def mask_fn(b):
            sig = mask_cache.get(b)
            if sig is None:
                raw_ids = bank.mask_ids(rbs[dyn[b]])
                # 忽略下装不可达的 head/neck 掩码差异，避免无意义切碎整片裙摆
                if guards.prune_unreachable_colliders and is_lower_anchor:
                    raw_ids = [ci for ci in raw_ids
                               if (bank.items[ci].anchor or bank.items[ci].role) not in ("head", "neck")]
                if excl_roles:
                    raw_ids = [ci for ci in raw_ids
                               if _collider_role_bucket(bank.items[ci].anchor or bank.items[ci].role) not in excl_roles]
                sig = tuple(raw_ids)
                mask_cache[b] = sig
            return sig
    else:
        mask_fn = None

    kept, segs = _decimate_chain(chain_bones, pos, tpos, policy.seg_min, mask_fn=mask_fn)
    stats.joints_mmd += len(chain_bones)
    stats.joints_vrm += len(kept)

    narrow_drag = _is_narrow_joint_chain(chain_bones, parents, up_fn, joint_limits, guards, alias=alias)
    long_chain = guards.long_chain_joints is not None and len(kept) >= guards.long_chain_joints
    half_idx = len(kept) // 2

    pts = [pos[b] for b in kept] + [tpos]
    joints = []
    for i, b in enumerate(kept):
        drag_i = policy.drag
        if "drag" not in ov:
            if narrow_drag:
                drag_i = max(drag_i, guards.narrow_joint_drag)
            if long_chain and i >= half_idx:
                drag_i = max(drag_i, guards.long_chain_drag)
        jt = _segment_joint(segs[i], math.dist(pts[i], pts[i + 1]), policy, cfg.stiffness_mul,
                            dyn, rbs, scale, guards=guards, drag_override=drag_i,
                            hit_ratio_override=hit_ratio_ov)
        jt["node"] = bone_node(b)
        joints.append(jt)

    # Guard 3：解析静下坠预算限幅单链重力
    g_eff = _cap_chain_gravity(pts, joints, policy.gravity, guards.gravity_rest_budget)
    if g_eff != policy.gravity:
        for jt in joints:
            jt["gravityPower"] = g_eff

    tail_joint = dict(joints[-1])
    tail_joint["node"] = tail_node
    joints.append(tail_joint)

    # VRM 按整条链挂碰撞组、PMX 按单根刚体配掩码：对衣摆类在掩码变化边界切分子链（仅共享起止端节点，不重复模拟）；
    # 头部发束保持单链，避免首节屏蔽头碰撞把次节推进头部内部引发高频弹跳
    if split_by_mask:
        signatures = [mask_fn(b) for b in kept]
        runs = _collision_runs(signatures)
    else:
        root_sig = tuple(bank.mask_ids(rbs[dyn[chain_bones[0]]])) if policy.collide else ()
        signatures = [root_sig] * len(kept)
        runs = [(0, len(kept))]
    bounds = [0]
    for seg in segs:
        bounds.append(bounds[-1] + len(seg))

    parent_dyn = -1 if pin > 0 else up_fn(chain_bones[0])
    parent_kept = (kept_base_by_bone.get(parent_dyn)
                   if (kept_base_by_bone is not None and parent_dyn >= 0) else None)
    chain_center = _resolve_chain_center(
        ov.get("center"), chain_bones[0], chain.flat_group,
        bones, parents, link, alias, human_b, bone_node, log)
    run_dropped_overlap = set()
    whole_normal = None
    if chain.kind == "skirt" and cloth_normals:
        mid = pts[len(pts) // 2]
        whole_normal = cloth_normals.normal_for(chain_bones, (mid[0] - hips_pos[0] + 1e-3, 0.0, mid[2] - hips_pos[2]))
    plans = []

    for run_i, (lo, hi) in enumerate(runs):
        run_bones = chain_bones[bounds[lo]:bounds[hi]]
        run_pts = pts[lo:hi + 1]
        run_joints = [dict(j) for j in joints[lo:hi + 1]]
        run_len = sum(math.dist(run_pts[k], run_pts[k + 1]) for k in range(len(run_pts) - 1))
        root_y = run_pts[0][1]
        min_y_reach = root_y - run_len - _REACH_MARGIN
        max_y_reach = root_y + run_len + _REACH_MARGIN

        normal = whole_normal

        ids = []
        run_kept = set()
        candidates = signatures[lo] if policy.collide else ()
        for base_ci in candidates:
            if run_i == 0 and parent_kept is not None and base_ci not in parent_kept:
                # 父动态链未避让该碰撞体（掩码未开或静止重叠已舍弃），分叉子链同步跳过，避免被父链推进内部猛弹撕裂
                continue
            if run_i > 0 and base_ci in run_dropped_overlap:
                # 同链上游段因静止重叠舍弃了该碰撞体，下游掩码续段同步跳过；但上游段本就未在掩码内的碰撞体正常放行
                continue
            ci = base_ci
            col = bank.items[ci]
            col_role = col.anchor or col.role
            if excl_roles and _collider_role_bucket(col_role) in excl_roles:
                continue
            if chain.limb and _limb_of(col_role) == chain.limb:
                continue
            if on_head and not cfg.hair_arm_collide and (_limb_of(col_role) or ("", ""))[1] == "arm":
                continue
            # Guard 5c：保守几何跨区不可达裁剪（短发不碰腿，下装不碰头颈；过膝长发完整保留腿部碰撞体）
            if guards.prune_unreachable_colliders and col_role:
                if on_head and hips_y_vrm is not None and min_y_reach > hips_y_vrm:
                    if any(k in col_role for k in _LEG_PARTS):
                        continue
                elif is_lower_anchor and col_role in ("head", "neck"):
                    col_ymin = (min(col.world_a[1], col.world_b[1]) if col.world_b is not None else col.world_a[1]) - col.radius
                    if max_y_reach < col_ymin:
                        continue
            proxied = False
            if normal and ("UpperLeg" in col_role or "LowerLeg" in col_role) and col.is_capsule:
                t = _ClothNormals.leg_proxy_shift(col, run_pts[1:], normal, cfg.leg_proxy_max)
                if t:
                    ci = bank.moved(ci, t, cfg.leg_proxy_grid)
                    col = bank.items[ci]
                    proxied = True
            # 只看各节尾端（run_pts[1:]）：SpringBone 在尾端位置按 hitRadius 检测，链根钉在父骨上不会被推
            minc = min(bank.clearance(pt, ci) for pt in run_pts[1:])
            if minc > 0.0:
                ids.append(ci)
                run_kept.add(base_ci)
                if proxied:
                    stats.proxy += 1
                continue
            # Guard 5b：贴腿的短裙 / 垂胯飘带 / 尾披风静止重叠时，缩小大腿碰撞体而非直接舍弃
            r0 = col.radius
            r1 = r0 + minc - _SHRINK_LEG_MARGIN
            if (cfg.shrink_leg_col and chain.kind in guards.shrink_leg_col_kinds
                    and "UpperLeg" in col_role and r1 >= max(_SHRINK_LEG_MIN_RADIUS, r0 * _SHRINK_LEG_MIN_RATIO)):
                ids.append(bank.shrunk(ci, r1))
                run_kept.add(base_ci)
                if proxied:
                    stats.proxy += 1
            else:
                stats.dropped += 1
                run_dropped_overlap.add(base_ci)

        if kept_base_by_bone is not None:
            for b in run_bones:
                kept_base_by_bone[b] = run_kept

        # 只缩静止时确实贴着碰撞体的那几节（按最近碰撞体一次收缩，与碰撞体遍历顺序无关）
        if ids:
            for i, jt in enumerate(run_joints[:-1]):
                min_c = min(bank.clearance(run_pts[i + 1], ci) for ci in ids)
                if min_c < jt["hitRadius"]:
                    jt["hitRadius"] = round(max(_HIT_MIN_RADIUS, min_c * _HIT_CLEARANCE_RATIO), 5)
                    stats.shrunk += 1
        run_joints[-1]["hitRadius"] = run_joints[-2]["hitRadius"]
        if chain.kind == "skirt":
            stats.lower += 1
        stats.by_kind[chain.kind] += 1

        is_last_run = hi == len(kept)
        if is_last_run:
            run_last_bone = last
            run_tail_node = tail_node
            run_virtual_name = virtual_name
            run_next_node = None
        else:
            # VRM 1.0 规范禁止同一节点出现在多条 spring.joints 中：为上游切分段配独立虚拟尾节点
            # （位于下游首节点同坐标处），同时通过 next_node 保持下游首节点挂在上游末节下
            run_last_bone = kept[hi - 1]
            run_next_node = run_joints[-1]["node"]
            run_joints[-1]["node"] = None
            run_tail_node = None
            run_virtual_name = (bones[run_last_bone]["name"] or "bone") + "_split_tail"
        plans.append(_ChainPlan(
            name=bones[run_bones[0]]["name"] or "",
            kind=chain.kind,
            last_bone=run_last_bone,
            joints=run_joints,
            tail_node=run_tail_node,
            tail_pos=run_pts[-1],
            virtual_tail_name=run_virtual_name,
            collider_ids=ids,
            flat_group=chain.flat_group,
            next_node=run_next_node,
            center=chain_center,
        ))

    return plans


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
    parts = [_KIND_LABEL[k] % stats.by_kind[k] for k in _KIND_ORDER if stats.by_kind.get(k)]
    log("SpringBone：%d 条链（%s）· 碰撞体 %d · 碰撞组 %d"
        % (n_springs, "、".join(parts), n_cols, n_groups))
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
            if plan.next_node is None:
                stats.virtual += 1
        # 相邻关节改成直接父子（世界位置不变，被跳过的中间骨仍挂在原处、刚性跟随）。
        # 规范允许关节隔代，但 three-vrm 取「子关节相对它直接父节点的位置」当静止方向，
        # 隔代时链在拐弯处（前裙片转到侧裙片）第一帧就被转开，实测末端偏 24 cm
        if set_parent is not None:
            for a_, b_ in zip(joints, joints[1:]):
                if a_["node"] is not None and b_["node"] is not None:
                    set_parent(b_["node"], a_["node"])
            if plan.next_node is not None:
                last_n = bone_node(plan.last_bone)
                if last_n is not None:
                    set_parent(plan.next_node, last_n)
        sp = {"name": plan.name or ("spring%d" % len(springs)), "joints": joints}
        if plan.center is not None:
            sp["center"] = plan.center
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
        nb, dyn, parents, link, bpos, human_b, vrm_of, cfg.include_lower,
        bones=bones, children=children, glob=glob, scale=scale,
        human_set=human_set, alias=alias, cfg=cfg)

    bank = _ColliderBank.from_rigid_bodies(
        rbs, nb, alias, glob, scale, xf, bone_node, node_pos, vrm_of, parents=parents)
    cloth_normals = _ClothNormals.from_cloth(cloth if cfg.leg_proxy else None, chains)
    hips_pos = xf(bpos[human_b["hips"]]) if "hips" in human_b else (0.0, 0.0, 0.0)
    hips_y_vrm = hips_pos[1] if "hips" in human_b else None
    joint_limits = _build_joint_limits(rbs, joints, alias=alias)

    stats = _Stats(skipped_lower=skipped_lower)
    kept_base_by_bone = {}
    plans = []
    for chain in chains:
        plans.extend(_plan_chain(
            chain, cfg, bones, rbs, dyn, parents, children, human_set, alias,
            bpos, glob, scale, xf, bone_node, node_pos, up_fn, link,
            bank, cloth_normals, hips_pos, stats,
            joint_limits=joint_limits, hips_y_vrm=hips_y_vrm,
            kept_base_by_bone=kept_base_by_bone, human_b=human_b, log=log,
        ))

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
                   seg_min=0.12, seg_min_lower=0.05, omega=0.15, omega_lower=1.20,
                   drag=0.64, drag_lower=0.68, hit_min_lower=0.04,
                   hair_arm_collide=True, stiff_min=1.45, limb_collide=False,
                   gravity_limb=None, omega_max=1.10, min_chain_len=0.05,
                   drag_limb=0.72, omega_max_lower=1.35, limb_min_len=0.055,
                   stiff_max=10.0, shrink_leg_col=True, omega_limb=0.35,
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
