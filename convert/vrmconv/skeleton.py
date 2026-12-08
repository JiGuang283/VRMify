# -*- coding: utf-8 -*-
"""骨骼预处理和 glTF 节点树。

  fix_facing     模型侧着 / 背对时绕 Y 轴转正（Unreal 的 psk / uemodel 常见）
  prepare_bones  付与骨合并、humanoid 映射与层级修正、拓扑排序（PMX 坐标）
  apply_tpose    A-pose → T-pose：骨骼位置和顶点一起重摆
  NodeTree       骨骼 → glTF 节点（先记父节点 + 世界坐标，最后统一换算 translation，
                 所以补占位骨、SpringBone 改挂父节点都可以随意改）
"""
import math
import re
from types import SimpleNamespace

from .humanoid import (REQUIRED_0X, REQUIRED_1_0, _HIPS_Y, _SYNTH, _append_aliases,
                       _bone_len, _clean_parents, _fix_humanoid_hierarchy, _is_ancestor, _map_humanoid, _pick_toes, _reparent,
                       _topo_bones, _tpose_globals, _vrm_anchor)
from .mathutil import _I3, _m3vec

_WAIST_SKIRT_RE = re.compile(r"skirt|スカート|裙|裾|suso|腰チェーン", re.I)
_SLEEVE_HELPER_RE = re.compile(r"袖|sleeve", re.I)


def fix_facing(model, log, rules=None):
    """PMX 约定左手在 +X、脸朝 -Z。从 humanoid 的左右肩 / 胯算出左右方向，不在 X 轴上时
    绕 Y 轴转最近的 90° 倍数（Unreal 的前方是另一根轴，psk / uemodel 转来的模型常常侧着；
    xps / FBX 偶尔背对）。侧着的模型做 T-pose 时会把向前伸的手臂当成下垂的再转 90°。

    只在没有物理刚体时转（刚体的欧拉角不好跟着转，原生 PMX 本来就是正的）。返回转的角度。
    """
    bones = model["bones"]
    if model.get("rigid_bodies"):
        return 0
    human = _map_humanoid(bones, True, {}, rules=rules)
    pairs = [(human[a], human[b]) for a, b in (("leftUpperArm", "rightUpperArm"), ("leftUpperLeg", "rightUpperLeg"),
                                                ("leftShoulder", "rightShoulder")) if a in human and b in human]
    if not pairs:
        return 0
    sx = sum(bones[l]["pos"][0] - bones[r]["pos"][0] for l, r in pairs)
    sz = sum(bones[l]["pos"][2] - bones[r]["pos"][2] for l, r in pairs)
    if math.hypot(sx, sz) < 1e-6:
        return 0
    quarter = round(math.atan2(sz, sx) / (math.pi / 2)) % 4      # 0 = 已经是正的
    if quarter == 0:
        return 0
    t = quarter * math.pi / 2
    c, s = round(math.cos(t)), round(math.sin(t))

    def rot(v):                       # 把「左」方向转到 +X：x' = x·c + z·s，z' = −x·s + z·c
        return (v[0] * c + v[2] * s, v[1], -v[0] * s + v[2] * c)

    verts = model.get("vertices")
    if getattr(verts, "is_compact", False):
        verts.rotate_y_90(c, s)
    else:
        for v in verts or []:
            v["pos"] = rot(v["pos"])
            v["normal"] = rot(v["normal"])
            if v.get("sdef"):
                v["sdef"] = [rot(p) for p in v["sdef"]]
    for b in bones:
        b["pos"] = rot(b["pos"])
        if b.get("tail_kind") == 0 and b.get("tail") is not None and not isinstance(b["tail"], int):
            b["tail"] = rot(b["tail"])
        if b.get("fixed_axis"):
            b["fixed_axis"] = rot(b["fixed_axis"])
        if b.get("local_axis"):
            b["local_axis"] = tuple(rot(a) for a in b["local_axis"])
    for mo in model.get("morphs") or []:
        if mo["kind"] == 1:
            mo["offsets"] = [(i, rot(o)) for i, o in mo["offsets"]]
        elif mo["kind"] == 2:
            mo["offsets"] = [(i, rot(t_), q_) for i, t_, q_ in mo["offsets"]]   # 骨骼表情的平移
    deg = quarter * 90
    if log:
        log("朝向：模型%s，已绕 Y 轴旋转 %d° 校正（左右肩 / 胯不在 X 轴上）"
            % ("背向前方" if quarter == 2 else "朝向侧面", deg), "warn")
    return deg


def prepare_bones(bones, is1, log, weighted=(), rules=None):
    """→ SimpleNamespace(parents, alias, required, human_b, order, remap)。

    1) 付与 100% 的骨（足D 等）并入付与親：权重与子骨都转过去
    2) humanoid 映射 + 层级修正（上半身 挂到 下半身 下等）；脚趾按 _pick_toes 选
    weighted：挂了网格的骨（PMX 骨索引），选脚趾时用。
    """
    nb = len(bones)
    parents = _clean_parents(bones)
    alias = _append_aliases(bones, parents, eps=0.01, rules=rules)
    if alias:
        for i, dst in alias.items():
            for c in range(nb):
                if parents[c] == i:
                    _reparent(parents, c, dst)
        log("付与骨合并：%d 根（%s）→ 权重并入付与親"
            % (len(alias), "、".join(bones[i]["name"] for i in
                                    list(alias)[:6]) +
               ("…" if len(alias) > 6 else "")))
        off = [bones[i]["name"] for i, s in alias.items() if math.dist(bones[i]["pos"], bones[s]["pos"]) > 0.01]
        if off:
            log("付与骨合并：%s 与付与親的位置略有偏差，合并后绕付与親的位置转动" % "、".join(off))
    # 1.0 规范里 chest / neck 可选，但不少程序、动作数据默认有（比如按躯干关节生成布娃娃），
    # 缺的话和 0.x 一样补占位骨
    required = REQUIRED_0X
    wset = set(weighted)
    human_b = _map_humanoid(bones, is1, alias, rules=rules)
    _alias_weighted_foot_ik(bones, parents, human_b, wset, alias, log)
    _pick_toes(bones, human_b, alias, wset)
    _fix_humanoid_hierarchy(human_b, parents, bones, set(required), log)
    _attach_waist_skirts(bones, parents, human_b, log)
    ik_follow = _attach_limb_ik_helpers(bones, parents, human_b, log)
    _apply_rule_reparent(bones, parents, alias, human_b, rules, log)
    order, remap = _topo_bones(parents)
    return SimpleNamespace(parents=parents, alias=alias, required=required,
                           human_b=human_b, order=order, remap=remap, ik_follow=ik_follow)


def _apply_rule_reparent(bones, parents, alias, human_b, rules, log):
    """按 rules.bone_reparent 调整非人形辅助骨的父骨骼（禁止改动人形骨及其祖先，自动防环）。"""
    items = getattr(rules, "bone_reparent", None) if rules is not None else None
    if not items:
        return
    nb = len(bones)
    protected = set()
    for h in human_b.values():
        cur = h
        while 0 <= cur < nb and cur not in protected:
            protected.add(cur)
            cur = parents[cur]

    changed = set()
    for rule in items:
        to = rule["to"]
        dst = human_b.get(to)
        if dst is None:
            for i, b in enumerate(bones):
                if b.get("name") == to or b.get("name_en") == to:
                    dst = alias.get(i, i)
                    if i not in alias:
                        break
        if dst is None or not (0 <= dst < nb):
            continue
        pat = rule["match"]
        excl = rule.get("exclude")
        for i, b in enumerate(bones):
            if i in protected or i in alias or i == dst or parents[i] == dst:
                continue
            n1 = b.get("name") or ""
            n2 = b.get("name_en") or ""
            if not (pat.search(n1) or pat.search(n2)):
                continue
            if excl is not None and (excl.search(n1) or excl.search(n2)):
                continue
            if _reparent(parents, i, dst):
                changed.add(i)
    if changed and log:
        log("规则改挂：%d 根非人形骨已按规则调整父骨骼" % len(changed))


def _alias_weighted_foot_ik(bones, parents, human, weighted, alias, log):
    """带权重且与脚踝重合的 2-link 足部 IK 控制骨并入对应 Foot，防止 VRM 无 IK 求解器导致鞋/脚部滞留。"""
    changed = {}
    human_vals = set(human.values())
    nb = len(bones)
    for side in ("left", "right"):
        foot, knee, thigh = (human.get(side + role) for role in ("Foot", "LowerLeg", "UpperLeg"))
        if any(i is None for i in (foot, knee, thigh)):
            continue
        tolerance = max(1e-6, math.dist(bones[foot]["pos"], bones[knee]["pos"]) * 0.001)
        for i in weighted:
            if not (0 <= i < nb) or i in human_vals or i in alias:
                continue
            ik = bones[i].get("ik")
            if not ik or ik.get("target") != foot:
                continue
            links = ik.get("links") or ()
            if len(links) != 2 or {x["bone"] for x in links} != {knee, thigh}:
                continue
            if math.dist(bones[i]["pos"], bones[foot]["pos"]) > tolerance:
                continue
            if _is_ancestor(parents, i, foot):
                continue
            alias[i] = foot
            changed[i] = foot
            for child in range(nb):
                if parents[child] == i:
                    _reparent(parents, child, foot)
    if changed and log:
        log("脚部 IK 权重修复：%d 根带权重的控制骨并入对应脚踝" % len(changed))
    return changed


def _attach_waist_skirts(bones, parents, human, log):
    """MMD 里直接挂在「腰」控制骨下（且「腰」位于 hips 之上）的裙摆/衣摆根骨改挂到 hips，保留静止位置并跟随腰部转动。"""
    hips = human.get("hips")
    if hips is None:
        return
    roles = set(human.values())
    changed = []
    for i, bone in enumerate(bones):
        p = parents[i]
        if i in roles or p < 0 or bones[p]["name"] != "腰":
            continue
        if p == hips or not _is_ancestor(parents, p, hips):
            continue
        if not _WAIST_SKIRT_RE.search(bone.get("name") or ""):
            continue
        if any(_is_ancestor(parents, i, h) for h in roles):
            continue
        if _reparent(parents, i, hips):
            changed.append(bone["name"])
    if changed and log:
        log("裙摆挂点：%d 条裙摆/衣摆从腰控制骨改挂到 hips，保留静止位置并跟随腰部转动" % len(changed))


def _attach_limb_ik_helpers(bones, parents, human, log):
    """同轴单节肢体跟随 IK 辅助骨改为父子层级跟随（不碰带限位/固定轴/多节通用 IK），返回 {helper: driver}。"""
    nb = len(bones)
    roles = {v: k for k, v in human.items()}
    allowed = {side + limb for side in ("left", "right")
               for limb in ("Shoulder", "UpperArm", "LowerArm", "Hand", "UpperLeg")}
    follow = {}

    def anchor(i):
        seen = set()
        while 0 <= i < nb and i not in seen:
            if i in roles:
                return i
            seen.add(i)
            i = parents[i]
        return -1

    # 由近端到远端迭代（肩 → 上臂 → 前臂），消除源骨序依赖
    for _ in range(3):
        changed = False
        for goal, bone in enumerate(bones):
            ik = bone.get("ik")
            if not ik or len(ik.get("links") or ()) != 1:
                continue
            link = ik["links"][0]
            helper, tip = link["bone"], ik["target"]
            if not (0 <= helper < nb and 0 <= tip < nb):
                continue
            if helper in roles or helper in follow or parents[tip] != helper:
                continue
            if link.get("min") is not None or link.get("max") is not None:
                continue
            if any(bones[helper].get(k) for k in ("inherit_rot", "inherit_mov", "fixed_axis")):
                continue
            length = math.dist(bones[helper]["pos"], bones[tip]["pos"])
            if length < 1e-6:
                continue
            driver = anchor(parents[goal])
            seen = set()
            while driver >= 0 and driver not in seen:
                seen.add(driver)
                role = roles.get(driver)
                if role in allowed:
                    leg = role.endswith("UpperLeg")
                    pivot_ok = math.dist(bones[helper]["pos"], bones[driver]["pos"]) <= max(1e-6, length * (0.03 if leg else 0.001))
                    tip_ok = math.dist(bones[tip]["pos"], bone["pos"]) <= max(1e-6, length * (0.08 if leg else 0.001))
                    # 贴合袖骨可能与手臂存在轻微静止偏移，仍由单节 IK 指向手臂目标：同向共线时允许小偏移改挂
                    if (not pivot_ok or not tip_ok) and role.endswith(("Shoulder", "UpperArm", "LowerArm")) \
                            and _SLEEVE_HELPER_RE.search(bones[helper].get("name") or ""):
                        a = [bones[tip]["pos"][k] - bones[helper]["pos"][k] for k in range(3)]
                        z = [bone["pos"][k] - bones[helper]["pos"][k] for k in range(3)]
                        goal_len = math.sqrt(sum(v * v for v in z))
                        if goal_len > 1e-6 and sum(a[k] * z[k] for k in range(3)) / (length * goal_len) >= 0.995:
                            pivot_ok = math.dist(bones[helper]["pos"], bones[driver]["pos"]) <= length * 0.15
                            tip_ok = math.dist(bones[tip]["pos"], bone["pos"]) <= length * 0.05
                    # 短瞄准杆式单节跟随 IK：枢轴重合且前向射线同向
                    if pivot_ok and not tip_ok and role.endswith(("UpperArm", "LowerArm", "Hand")):
                        origin = bones[helper]["pos"]
                        a = [bones[tip]["pos"][k] - origin[k] for k in range(3)]
                        z = [bone["pos"][k] - origin[k] for k in range(3)]
                        goal_len = math.sqrt(sum(v * v for v in z))
                        if goal_len > 1e-6 and 0.2 <= length / goal_len <= 2.0:
                            tip_ok = sum(a[k] * z[k] for k in range(3)) / (length * goal_len) >= 0.9995
                    if pivot_ok and tip_ok:
                        if parents[helper] == driver:
                            follow[helper] = driver
                        elif (anchor(parents[helper]) == anchor(parents[driver])
                              and not any(_is_ancestor(parents, helper, h) for h in roles)
                              and _reparent(parents, helper, driver)):
                            follow[helper] = driver
                            changed = True
                        if helper in follow:
                            break
                driver = anchor(parents[driver])
        if not changed:
            break
    if follow and log:
        log("肢体辅助 IK：%d 根辅助骨改为跟随对应关节" % len(follow))
    return follow


def remap_waist_weights(bones, bs, vweights, log):
    """将位于 hips 祖先链上的「腰」控制骨蒙皮权重转给 hips（保留 raw_weights 供骨骼表情烘焙）。"""
    hips = bs.human_b.get("hips")
    if hips is None:
        return vweights
    human_vals = set(bs.human_b.values())
    controls = {i for i, b in enumerate(bones) if b["name"] == "腰" and i != hips
                and i not in human_vals and _is_ancestor(bs.parents, i, hips)}
    if not controls:
        return vweights
    out = None
    count = 0
    for vi, weights in enumerate(vweights):
        if not any(b in controls and w > 0.0 for b, w in weights):
            continue
        if out is None:
            out = list(vweights)
        acc = {}
        for b, w in weights:
            dst = hips if b in controls else b
            acc[dst] = acc.get(dst, 0.0) + w
        out[vi] = sorted(acc.items(), key=lambda item: -item[1])
        count += 1
    if count and log:
        log("腰部蒙皮：%d 个顶点的腰控制骨权重转移到 hips，保持初始位置" % count)
    return out if out is not None else vweights


def attach_full_knee_grants(bones, bs, weighted, rigid_bodies, log):
    """将串联正付与累计达 100%（如 0.55 + 0.45）且下游带物理分支的静态小腿辅助骨直接改挂到膝骨。

    split_partial 会主动跳过含物理分支的子树，若不改挂则小腿被冻结在大腿下。改挂后保留静止坐标、
    保留前序半付与辅助骨，同时末端鞋饰/腿饰物理正常挂载并跟随膝盖转动。
    """
    nb = len(bones)
    phys = {rb.get("bone") for rb in rigid_bodies or () if rb.get("mode") in (1, 2)}
    if not phys or not nb:
        return {}
    human = set(bs.human_b.values())
    targets = {v for k, v in bs.human_b.items() if k in ("leftLowerLeg", "rightLowerLeg")}
    if not targets:
        return {}
    parents = bs.parents
    original = list(parents)

    def source(i):
        seen = set()
        while i in bs.alias and i not in seen:
            seen.add(i)
            i = bs.alias[i]
        return i

    def physics_below(i):
        for dynamic in phys:
            p, seen = dynamic, set()
            while 0 <= p < nb and p not in seen:
                if p == i:
                    return True
                if p in human:
                    break
                seen.add(p)
                p = original[p]
        return False

    plan = {}
    for i, bone in enumerate(bones):
        grant = bone.get("inherit_rot")
        if i not in weighted or i in human or i in bs.alias or i in phys or not grant:
            continue
        target = source(grant[0])
        if target not in targets or target in phys:
            continue
        length = _bone_len(bones, original, target)
        if length < 1e-6:
            continue
        p, seen, rate, count = i, set(), 0.0, 0
        while 0 <= p < nb and p not in human and p not in seen:
            seen.add(p)
            b = bones[p]
            ir = b.get("inherit_rot")
            if (p in phys or not ir or source(ir[0]) != target or not (0.05 <= ir[1] < 0.999)
                    or any(b.get(k) for k in ("inherit_mov", "fixed_axis", "ik"))
                    or math.dist(b["pos"], bones[target]["pos"]) > length * 0.1):
                break
            rate += ir[1]
            count += 1
            p = original[p]
        if (count < 2 or abs(rate - 1.0) > 1e-5 or p != original[target]
                or not physics_below(i) or any(_is_ancestor(original, i, h) for h in human)):
            continue
        plan[i] = target

    changed = {}
    for i, target in plan.items():
        if _reparent(parents, i, target):
            changed[i] = target
    if changed:
        bs.full_grant_follow = changed
        bs.order, bs.remap = _topo_bones(parents)
        if log:
            log("膝部累计付与：%d 根累计 100%% 的小腿辅助骨改为跟随膝盖，保留末端配饰物理" % len(changed))
    return changed


def split_partial(bones, bs, vweights, rigid_bodies, log):
    """按比例跟随关节的付与骨（ひざ補助 跟 ひざ 转 0.5、尻 跟 足 转 0.5 之类）→ 新的逐顶点权重。

    这些骨让关节弯曲时保持体积：MMD 里绕自己的位置转关节角度的一部分。VRM 没有付与，原样导出时它们
    只跟父骨走，关节一弯这部分就瘪下去。这里把它（和它下面的骨）上的权重按付与率拆开：付与率那份给
    关节骨，其余留在原骨上，线性混合出来约等于转了一部分角度（误差约为不拆的一半到四分之一）。
    静止姿势不变，在 T-pose 之后做（T-pose 里这些骨已按付与率跟转）。

    只拆：付与親（并入后）是 humanoid 骨、付与率在 0.05～1 之间、和关节骨跟着同一根 humanoid 骨移动
    （见 humanoid._append_aliases）、自己和下面的骨都不带物理刚体的。付与率 1 却没能并入付与親的
    （偏差超过半节骨长）在偏差不超过一节骨长时整份转过去；再远的不动——它的顶点要是都在自己的转动点
    附近，改绕关节转反而比不动偏得多，留给自检在日志里提示。
    """
    n = len(bones)
    if not n:
        return vweights
    hum = set(bs.human_b.values())
    phys = {rb.get("bone") for rb in rigid_bodies or () if rb.get("mode") in (1, 2)}
    kids = [[] for _ in range(n)]
    for c, p in enumerate(bs.parents):
        if 0 <= p < n and p != c:
            kids[p].append(c)

    def anchor(i):
        seen = set()
        while 0 <= i < n and i not in seen:
            if i in hum:
                return i
            seen.add(i)
            i = bs.parents[i]
        return -1

    def subtree(i):                  # 到下一根 humanoid 骨为止
        out, todo = {i}, [i]
        while todo:
            for c in kids[todo.pop()]:
                if c not in hum and c not in out:
                    out.add(c)
                    todo.append(c)
        return out

    ik_follow = getattr(bs, "ik_follow", None) or {}
    plan, names = {}, []
    for i, b in enumerate(bones):
        ir = b.get("inherit_rot")
        if not ir or i in hum or i in bs.alias or not (0 <= ir[0] < n) or not (0.05 <= ir[1] <= 1.0001):
            continue
        s = bs.alias.get(ir[0], ir[0])
        s = ik_follow.get(s, s)
        if s not in hum or _is_ancestor(bs.parents, i, s) or _is_ancestor(bs.parents, s, i):
            continue
        if anchor(bs.parents[i]) != anchor(bs.parents[s]):
            continue
        # 串联辅助骨逐层叠加同一关节的正付与（如 0.5 + 0.5 → 1.0），超出 1.0 时回退单层付与率
        rate = ir[1]
        parent, seen = bs.parents[i], {i}
        while 0 <= parent < n and parent not in seen and parent not in hum and parent not in bs.alias:
            seen.add(parent)
            if parent in phys or bones[parent].get("inherit_mov") or bones[parent].get("fixed_axis"):
                break
            prior = bones[parent].get("inherit_rot")
            if prior:
                target = bs.alias.get(prior[0], prior[0])
                target = ik_follow.get(target, target)
                if target != s or not (0.05 <= prior[1] <= 1.0001):
                    break
                rate += prior[1]
            parent = bs.parents[parent]
        if rate > 1.0001:
            rate = ir[1]
        rate = min(1.0, rate)
        if rate >= 0.999 and math.dist(b["pos"], bones[s]["pos"]) > max(
                math.dist(bones[bs.parents[s]]["pos"], bones[s]["pos"]) if bs.parents[s] >= 0 else 0.0,
                _bone_len(bones, bs.parents, s)):
            continue                 # 100% 跟随却离关节一节骨长以上：绕关节转可能比不动还偏，留给自检提示
        sub = subtree(i)
        if phys.intersection(sub):
            continue
        for k in sub:
            if k == i or not bones[k].get("inherit_rot"):
                plan.setdefault(k, (s, rate))
        names.append(bones[i]["name"])
    if not plan:
        return vweights
    out, nv = list(vweights), 0
    for vi, wl in enumerate(vweights):
        if not any(b in plan for b, _ in wl):
            continue
        acc = {}
        for b, w in wl:
            if b in plan:
                s, r = plan[b]
                acc[s] = acc.get(s, 0.0) + w * r
                if r < 1.0:
                    acc[b] = acc.get(b, 0.0) + w * (1.0 - r)
            else:
                acc[b] = acc.get(b, 0.0) + w
        top = sorted(acc.items(), key=lambda t: -t[1])[:4]
        tot = sum(w for _, w in top) or 1.0
        out[vi] = [(b, w / tot) for b, w in top]
        nv += 1
    if nv:
        log("付与骨：%d 根按比例跟随关节的骨（%s）→ 权重按付与率分给关节骨，共 %d 个顶点"
            % (len(names), "、".join(names[:6]) + ("…" if len(names) > 6 else ""), nv))
    return out


class Vec3View:
    """基于 VertexTable.pnu 的只读/稀疏 float64 覆盖 3D 向量视图（未动顶点零拷贝，变动顶点保留 float64）。"""

    __slots__ = ("pnu", "offset", "count", "overrides", "__weakref__")
    is_vec3view = True

    def __init__(self, pnu, offset, count, overrides=None):
        self.pnu = pnu
        self.offset = offset
        self.count = count
        self.overrides = overrides if overrides is not None else {}

    def __len__(self):
        return self.count

    def __bool__(self):
        return self.count > 0

    def __getitem__(self, i):
        if isinstance(i, slice):
            pnu = self.pnu
            off = self.offset
            ov = self.overrides
            if ov:
                return [ov[k] if k in ov else (pnu[k * 8 + off], pnu[k * 8 + off + 1], pnu[k * 8 + off + 2])
                        for k in range(*i.indices(self.count))]
            return [(pnu[k * 8 + off], pnu[k * 8 + off + 1], pnu[k * 8 + off + 2])
                    for k in range(*i.indices(self.count))]
        if i < 0:
            i += self.count
        if i < 0 or i >= self.count:
            raise IndexError(i)
        hit = self.overrides.get(i)
        if hit is not None:
            return hit
        o = i * 8 + self.offset
        pnu = self.pnu
        return (pnu[o], pnu[o + 1], pnu[o + 2])

    def __iter__(self):
        pnu = self.pnu
        off = self.offset
        ov = self.overrides
        if ov:
            ov_get = ov.get
            for k in range(self.count):
                hit = ov_get(k)
                if hit is not None:
                    yield hit
                else:
                    o = k * 8 + off
                    yield (pnu[o], pnu[o + 1], pnu[o + 2])
        else:
            for o in range(off, self.count * 8 + off, 8):
                yield (pnu[o], pnu[o + 1], pnu[o + 2])


def apply_tpose(verts, bones, bs, vweights, tpose, log):
    """A-pose → T-pose（线性混合蒙皮），返回 (glob, bpos, vpos, vnrm, vmat)。

    glob：每根骨的 T-pose 全局变换（没做 T-pose 时为 None）；vmat：每个顶点的混合旋转，
    表情偏移要跟着转（没动的顶点为 None）。都是 PMX 坐标。
    """
    nb = len(bones)
    vmat = None
    bpos = [b["pos"] for b in bones]
    glob = _tpose_globals(bones, bs.parents, bs.order, bs.human_b, log) \
        if (tpose and nb) else None
    if getattr(verts, "is_compact", False):
        pnu = verts.pnu
        nvert = verts.count
        ov_pos = {}
        ov_nrm = {}
        if glob:
            bpos = []
            for i in range(nb):
                m, t = glob[i]
                q = _m3vec(m, bones[i]["pos"])
                bpos.append((q[0] + t[0], q[1] + t[1], q[2] + t[2]))
            vmat = [None] * nvert
            moved = {b for b, (m, _) in glob.items() if m is not _I3}
            if moved:
                for vi, wl in enumerate(vweights):
                    if len(wl) == 1:
                        b0, w0 = wl[0]
                        if b0 not in moved:
                            continue
                        gm, gt = glob[b0]
                        if w0 == 1.0:
                            m0, m1, m2, m3, m4, m5, m6, m7, m8 = gm
                            t0, t1, t2 = gt
                            m = gm
                        else:
                            m0 = gm[0] * w0
                            m1 = gm[1] * w0
                            m2 = gm[2] * w0
                            m3 = gm[3] * w0
                            m4 = gm[4] * w0
                            m5 = gm[5] * w0
                            m6 = gm[6] * w0
                            m7 = gm[7] * w0
                            m8 = gm[8] * w0
                            t0 = gt[0] * w0
                            t1 = gt[1] * w0
                            t2 = gt[2] * w0
                            m = (m0, m1, m2, m3, m4, m5, m6, m7, m8)
                    else:
                        hit = False
                        for b_, _ in wl:
                            if b_ in moved:
                                hit = True
                                break
                        if not hit:
                            continue
                        m0 = m1 = m2 = m3 = m4 = m5 = m6 = m7 = m8 = 0.0
                        t0 = t1 = t2 = 0.0
                        for b_, w in wl:
                            gm, gt = glob[b_]
                            m0 += gm[0] * w
                            m1 += gm[1] * w
                            m2 += gm[2] * w
                            m3 += gm[3] * w
                            m4 += gm[4] * w
                            m5 += gm[5] * w
                            m6 += gm[6] * w
                            m7 += gm[7] * w
                            m8 += gm[8] * w
                            t0 += gt[0] * w
                            t1 += gt[1] * w
                            t2 += gt[2] * w
                        m = (m0, m1, m2, m3, m4, m5, m6, m7, m8)
                    o = vi * 8
                    px, py, pz = pnu[o], pnu[o + 1], pnu[o + 2]
                    ov_pos[vi] = (m0 * px + m1 * py + m2 * pz + t0,
                                  m3 * px + m4 * py + m5 * pz + t1,
                                  m6 * px + m7 * py + m8 * pz + t2)
                    nx, ny, nz = pnu[o + 3], pnu[o + 4], pnu[o + 5]
                    ov_nrm[vi] = (m0 * nx + m1 * ny + m2 * nz,
                                  m3 * nx + m4 * ny + m5 * nz,
                                  m6 * nx + m7 * ny + m8 * nz)
                    vmat[vi] = m
        return glob, bpos, Vec3View(pnu, 0, nvert, ov_pos), Vec3View(pnu, 3, nvert, ov_nrm), vmat

    vpos = [v["pos"] for v in verts]
    vnrm = [v["normal"] for v in verts]
    if glob:
        bpos = []
        for i in range(nb):
            m, t = glob[i]
            q = _m3vec(m, bones[i]["pos"])
            bpos.append((q[0] + t[0], q[1] + t[1], q[2] + t[2]))
        vmat = [None] * len(verts)
        moved = {b for b, (m, _) in glob.items() if m is not _I3}
        if moved:
            for vi, wl in enumerate(vweights):
                if len(wl) == 1:
                    b0, w0 = wl[0]
                    if b0 not in moved:
                        continue
                    gm, gt = glob[b0]
                    if w0 == 1.0:
                        m0, m1, m2, m3, m4, m5, m6, m7, m8 = gm
                        t0, t1, t2 = gt
                        m = gm
                    else:
                        m0 = gm[0] * w0
                        m1 = gm[1] * w0
                        m2 = gm[2] * w0
                        m3 = gm[3] * w0
                        m4 = gm[4] * w0
                        m5 = gm[5] * w0
                        m6 = gm[6] * w0
                        m7 = gm[7] * w0
                        m8 = gm[8] * w0
                        t0 = gt[0] * w0
                        t1 = gt[1] * w0
                        t2 = gt[2] * w0
                        m = (m0, m1, m2, m3, m4, m5, m6, m7, m8)
                else:
                    hit = False
                    for b_, _ in wl:
                        if b_ in moved:
                            hit = True
                            break
                    if not hit:
                        continue
                    m0 = m1 = m2 = m3 = m4 = m5 = m6 = m7 = m8 = 0.0
                    t0 = t1 = t2 = 0.0
                    for b_, w in wl:
                        gm, gt = glob[b_]
                        m0 += gm[0] * w
                        m1 += gm[1] * w
                        m2 += gm[2] * w
                        m3 += gm[3] * w
                        m4 += gm[4] * w
                        m5 += gm[5] * w
                        m6 += gm[6] * w
                        m7 += gm[7] * w
                        m8 += gm[8] * w
                        t0 += gt[0] * w
                        t1 += gt[1] * w
                        t2 += gt[2] * w
                    m = (m0, m1, m2, m3, m4, m5, m6, m7, m8)
                px, py, pz = vpos[vi]
                vpos[vi] = (m0 * px + m1 * py + m2 * pz + t0,
                            m3 * px + m4 * py + m5 * pz + t1,
                            m6 * px + m7 * py + m8 * pz + t2)
                nx, ny, nz = vnrm[vi]
                vnrm[vi] = (m0 * nx + m1 * ny + m2 * nz,
                            m3 * nx + m4 * ny + m5 * nz,
                            m6 * nx + m7 * ny + m8 * nz)
                vmat[vi] = m
    return glob, bpos, vpos, vnrm, vmat


class NodeTree:
    """glTF 节点：名字、父节点、世界坐标（VRM 坐标）。骨骼按拓扑序排在最前面。"""

    def __init__(self, bones, bs, bpos, xf):
        self.names = []
        self.parent = []
        self.wpos = []
        self._remap = bs.remap
        self._of_bone = [0] * len(bones)
        self._name_set = None
        for new_i, old_i in enumerate(bs.order):
            par = bs.parents[old_i]
            self._of_bone[new_i] = len(self.names)
            self.names.append(bones[old_i]["name"] or ("bone%d" % old_i))
            self.parent.append(self._of_bone[bs.remap[par]]
                               if (par >= 0 and bs.remap[par] < new_i) else None)
            self.wpos.append(xf(bpos[old_i]))
        if not bones:                                  # 极端情况：没有骨骼
            self.names.append("root_bone")
            self.parent.append(None)
            self.wpos.append((0.0, 0.0, 0.0))

    def bone_node(self, pmx_index):
        """PMX 骨骼序号 → 节点序号。"""
        if 0 <= pmx_index < len(self._of_bone):
            return self._of_bone[self._remap[pmx_index]]
        return None

    def node_pos(self, n):
        return self.wpos[n]

    def is_ancestor(self, a, b):
        seen = set()
        while b is not None and b not in seen:
            if b == a:
                return True
            seen.add(b)
            b = self.parent[b]
        return False

    def add_node(self, name, parent, pos):
        """新增一个节点（重名时加 _2、_3 …），返回序号。"""
        if self._name_set is None:
            self._name_set = set(self.names)
        nm, k = name, 2
        while nm in self._name_set:
            nm = "%s_%d" % (name, k)
            k += 1
        self._name_set.add(nm)
        self.names.append(nm)
        self.parent.append(parent)
        self.wpos.append(pos)
        return len(self.names) - 1

    def set_parent(self, node, parent):
        self.parent[node] = parent

    def humanoid(self, human_b, required, unit, log, roots=()):
        """humanoid 骨位 → 节点；缺失的必需骨位补占位骨（vrm_*）。

        roots：另外要补的骨位（0.x 的两节拇指缺掌根那节 ThumbProximal 时补一个，插在手和第二节之间）。

        unit(左, 上, 前) → 当前规范下的方向向量（1.0 左 +X 前 +Z；0.x 反过来）。
        """
        human = {k: self.bone_node(v) for k, v in human_b.items()}
        req = set(required)

        def ensure(name):
            if name in human:
                return human[name]
            pname = _vrm_anchor(name, set(human) | req)
            pnode = ensure(pname) if pname else None
            # 已有的、规范上应挂在本骨位下的 humanoid 骨（比如缺 spine 时的 chest）
            kids = [human[h] for h in list(human)
                    if _vrm_anchor(h, set(human) | {name}) == name
                    and not (pnode is not None and
                             self.is_ancestor(human[h], pnode))]
            if kids:
                kc = [sum(self.wpos[k][j] for k in kids) / len(kids) for j in range(3)]
                if pnode is not None:
                    pos = tuple((self.wpos[pnode][j] + kc[j]) * 0.5 for j in range(3))
                else:
                    pos = tuple(kc)
            else:
                off = _SYNTH.get(name, (0.0, 0.05, 0.0))
                d = unit(off[0], off[1], off[2])
                if pnode is None:
                    pos = (0.0, _HIPS_Y, 0.0) if name == "hips" else d
                else:
                    pos = tuple(self.wpos[pnode][j] + d[j] for j in range(3))
            idx = len(self.names)
            self.names.append("vrm_" + name)
            self.parent.append(pnode)
            self.wpos.append(pos)
            for k in kids:
                self.parent[k] = idx
            human[name] = idx
            return idx

        for r in required:
            if r not in human:
                ensure(r)
                log("骨骼：模型缺少 %s，已生成占位骨骼" % r, "warn")
        added = [r for r in roots if r not in human]
        for r in added:
            ensure(r)
        if added:
            log("骨骼：拇指只有两节（%s），已在手腕和第二节之间补上掌根那节，0.x 和 1.0 的拇指各节对应一致"
                % "、".join(added))
        return human

    def lower_hips(self, human, log):
        """hips 放到骨盆（大腿根往上一点），不和 spine 重合。

        MMD 的「下半身」「上半身」从腰部同一点出发，映射成 hips / spine 后两者几乎重合（0~5 mm），
        hips 也比大腿根高出一截。按 hips → spine 的距离生成躯干碰撞体的程序（游戏布娃娃）会
        得到长度为 0 的一段。VRoid 的 hips 在大腿根往上约 43%（到 spine 的高度差）处。
        只改节点位置：子节点的局部偏移、逆绑定矩阵都按世界坐标算，网格和权重不受影响。
        """
        if not all(k in human for k in ("hips", "spine", "leftUpperLeg", "rightUpperLeg")):
            return
        h, s = human["hips"], human["spine"]
        leg_y = (self.wpos[human["leftUpperLeg"]][1] + self.wpos[human["rightUpperLeg"]][1]) * 0.5
        gap = self.wpos[s][1] - leg_y
        # MMD 模型实测 0~5 mm（不到高度差的 5%）；正常绑定的 FBX 等 hips 本来就在骨盆，
        # 离 spine 有高度差的 20% 以上，不动
        if gap <= 0.02 or self.wpos[s][1] - self.wpos[h][1] >= 0.1 * gap:
            return
        old = self.wpos[h]
        self.wpos[h] = (old[0], leg_y + 0.43 * gap, old[2])
        log("hips：已移至骨盆，下移 %.1f cm（原与 spine 相距 %.1f mm）"
            % ((old[1] - self.wpos[h][1]) * 100, abs(self.wpos[s][1] - old[1]) * 1000))

    def prune(self, core, collapse=False):
        """只留 core 里的节点和连接它们所需的祖先，其余（IK、合并掉的付与骨、末端骨等）删掉。

        collapse：祖先也不留——没有权重的中间节点（MMD 的 全ての親 / センター / グルーブ / 腰 / 肩P 之类）
        一并去掉，子节点挂到最近的保留祖先上，层级像 VRoid（Root > Hips）。
        节点位置是世界坐标，删掉中间节点不改变其余节点的位置。返回 旧序号 → 新序号（删掉的不在里面）。
        """
        keep = set(core)
        if not collapse:
            for n in core:
                p = self.parent[n]
                while p is not None and p not in keep:
                    keep.add(p)
                    p = self.parent[p]
        order = [i for i in range(len(self.names)) if i in keep]
        new = {o: k for k, o in enumerate(order)}

        def up(i):
            p = self.parent[i]
            while p is not None and p not in new:
                p = self.parent[p]
            return None if p is None else new[p]

        self.parent = [up(i) for i in order]
        self.names = [self.names[i] for i in order]
        self.wpos = [self.wpos[i] for i in order]
        self._of_bone = [new.get(n) for n in self._of_bone]
        self._name_set = None
        return new

    def gltf_nodes(self):
        """→ (glTF nodes 列表, 没有父节点的节点序号)。translation 按父节点换算成局部值。"""
        nodes = []
        top = []
        for i, nm in enumerate(self.names):
            p = self.parent[i]
            base = self.wpos[p] if p is not None else (0.0, 0.0, 0.0)
            nodes.append({"name": nm,
                          "translation": [self.wpos[i][j] - base[j] for j in range(3)]})
        for i, p in enumerate(self.parent):
            if p is not None:
                nodes[p].setdefault("children", []).append(i)
            else:
                top.append(i)
        return nodes, top
