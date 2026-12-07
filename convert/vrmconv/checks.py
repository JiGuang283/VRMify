# -*- coding: utf-8 -*-
"""转换后的自检：只在日志里提示，不改输出。

  follow    网格在 MMD 里跟着哪些关节动、在 VRM 里还跟不跟（付与骨没处理到之类）
  odd_bones humanoid 骨位置明显不对：在身体另一侧、离父骨太远、离网格太远（多半是把模型外面的控制骨当成了 humanoid 骨）
"""
import math

from .humanoid import _clean_parents, _vrm_anchor

MIN_VERTS = 20           # 少于这么多顶点的不提示（个别顶点权重刷错很常见，看不出来）


def follow(bones, bs, raw_weights, vweights, tol=0.3):
    """→ [(顶点数, 骨, humanoid 骨位, MMD 里的跟随率, VRM 里的跟随率)]，按顶点数从多到少。

    MMD 里顶点跟某个关节转多少：按原始权重，累加每根骨沿父骨链和付与（按付与率）得到的该关节的旋转；
    VRM 里：按最终权重，累加祖先里有该关节的骨。差 tol 以上的顶点按「主要挂在哪根骨上」归类。
    hips 不比（MMD 的 上半身 不在 下半身 下，VRM 要求在，这是有意改的）。
    """
    n = len(bones)
    if not n:
        return []
    orig = _clean_parents(bones)
    slot = {i: h for h, i in bs.human_b.items() if h != "hips"}
    memo_l, memo_m = {}, {}

    def local(i, depth=0):          # 骨自己的旋转里有哪些关节：{骨位: 比例}
        if i in memo_l:
            return memo_l[i]
        out = {slot[i]: 1.0} if i in slot else {}
        ir = bones[i].get("inherit_rot")
        if ir and depth < 16 and 0 <= ir[0] < n and ir[0] != i:
            for h, r in local(ir[0], depth + 1).items():
                out[h] = out.get(h, 0.0) + ir[1] * r
        memo_l[i] = out
        return out

    order = sorted(range(n), key=lambda i: _depth(orig, i))     # 父在前（PMX 的骨序不一定是）
    for i in order:
        out = dict(memo_m.get(orig[i], {})) if orig[i] >= 0 else {}
        for h, r in local(i).items():
            out[h] = out.get(h, 0.0) + r
        memo_m[i] = out

    vrm = {}

    def vrm_of(b):
        if b not in vrm:
            s, k, seen = set(), b, set()
            while 0 <= k < n and k not in seen:
                if k in slot:
                    s.add(slot[k])
                seen.add(k)
                k = bs.parents[k]
            vrm[b] = s
        return vrm[b]

    # 只看可能不一致的骨上的顶点：MMD 的跟随和它（并入后）在 VRM 里的祖先不一样的
    odd = set()
    for b in range(n):
        want = memo_m[b]
        got = vrm_of(bs.alias.get(b, b))
        if any(abs(r - (1.0 if h in got else 0.0)) >= tol for h, r in want.items()) or \
                any(h not in want for h in got):
            odd.add(b)
    if not odd:
        return []
    found = {}
    for vi, wl in enumerate(raw_weights):
        if len(wl) == 1:
            if wl[0][0] not in odd:
                continue
        else:
            hit = False
            for b, _ in wl:
                if b in odd:
                    hit = True
                    break
            if not hit:
                continue
        want = {}
        for b, w in wl:
            for h, r in memo_m[b].items():
                want[h] = want.get(h, 0.0) + w * r
        got = {}
        for b, w in vweights[vi]:
            for h in vrm_of(b):
                got[h] = got.get(h, 0.0) + w
        for h, r in want.items():
            if r - got.get(h, 0.0) >= tol:
                main = max(wl, key=lambda t: t[1])[0]
                e = found.setdefault((main, h), [0, 0.0, 0.0])
                e[0] += 1
                e[1] += r
                e[2] += got.get(h, 0.0)
    return sorted(((c, b, h, sw / c, sg / c) for (b, h), (c, sw, sg) in found.items() if c >= MIN_VERTS),
                  key=lambda t: -t[0])


def _depth(parents, i):
    d, seen = 0, set()
    while 0 <= parents[i] < len(parents) and i not in seen:
        seen.add(i)
        i = parents[i]
        d += 1
    return d


def _vpos_height(vpos):
    """计算 vpos 的 Y 轴跨度（兼容 Vec3View 零分配快路与普通序列）。"""
    if not vpos:
        return 0.0
    if getattr(vpos, "is_vec3view", False):
        pnu = vpos.pnu
        ys = pnu[vpos.offset + 1::8]
        lo = min(ys)
        hi = max(ys)
        ov = vpos.overrides
        if not ov:
            return hi - lo
        # 若原极值顶点恰好被 T-pose 覆盖，回退精确扫全表；绝大多数情况（T-pose 只抬手）极值仍在头顶/脚底
        yoff = vpos.offset + 1
        touched = False
        for vi in ov:
            orig_y = pnu[vi * 8 + yoff]
            if orig_y <= lo or orig_y >= hi:
                touched = True
                break
        if not touched:
            for p in ov.values():
                py = p[1]
                if py < lo:
                    lo = py
                if py > hi:
                    hi = py
            return hi - lo
        lo = 1e30
        hi = -1e30
        ov_get = ov.get
        for k in range(vpos.count):
            hit = ov_get(k)
            py = hit[1] if hit is not None else pnu[k * 8 + yoff]
            if py < lo:
                lo = py
            if py > hi:
                hi = py
        return hi - lo
    ys = [p[1] for p in vpos]
    return max(ys) - min(ys)


def odd_bones(bs, bpos, vpos, far=0.1, seg=0.35, side=0.02, _height=None):
    """→ [(humanoid 骨位, 骨, 原因, 数值)]：位置明显不对的 humanoid 骨（PMX 坐标、T-pose 后，角色左边是 +X）。

    多半是模型外面的控制骨（调整用的「肩調整」之类）被当成了 humanoid 骨，动作时肩膀、手臂会被拉过去：
      side  左边的骨在身体右侧（或反过来）超过模型高度的 side 倍
      seg   离 humanoid 父骨位超过模型高度的 seg 倍（大腿、小腿最长也只有 1/4 左右）
      far   附近（模型高度的 far 倍以内）没有任何顶点：关节都在身体里，离皮肤顶多几厘米。用网格哈希，不逐点算
    数值：side / far 是模型高度的倍数，seg 是 (父骨位, 距离 / 模型高度)。
    """
    if not vpos or not bs.human_b:
        return []
    h = _vpos_height(vpos) if _height is None else _height
    if h <= 1e-6:
        return []
    cell = h * far / 2
    out = []
    need_far = []
    for slot_, i in bs.human_b.items():
        p = bpos[i]
        if (slot_.startswith("left") and p[0] < -side * h) or (slot_.startswith("right") and p[0] > side * h):
            out.append((slot_, i, "side", abs(p[0]) / h))
            continue
        par = _vrm_anchor(slot_, bs.human_b)
        if par and math.dist(p, bpos[bs.human_b[par]]) > seg * h:
            out.append((slot_, i, "seg", (par, math.dist(p, bpos[bs.human_b[par]]) / h)))
            continue
        need_far.append((len(out), slot_, i, int(p[0] // cell), int(p[1] // cell), int(p[2] // cell)))
        out.append(None)
    if need_far:
        # 先用 1/16 粗采样验证，绝大多数正常人形骨可立即命中；仅对未命中的极少数骨骼在对应包围盒内全量精确复核
        occ = {(int(p[0] // cell), int(p[1] // cell), int(p[2] // cell)) for p in vpos[::16]}
        miss = []
        for pos_idx, slot_, i, x, y, z in need_far:
            if not any((x + dx, y + dy, z + dz) in occ
                       for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2) for dz in (-2, -1, 0, 1, 2)):
                miss.append((pos_idx, slot_, i, x, y, z))
        if miss:
            bx0 = (min(m[3] for m in miss) - 2) * cell - 1e-6
            bx1 = (max(m[3] for m in miss) + 3) * cell + 1e-6
            by0 = (min(m[4] for m in miss) - 2) * cell - 1e-6
            by1 = (max(m[4] for m in miss) + 3) * cell + 1e-6
            bz0 = (min(m[5] for m in miss) - 2) * cell - 1e-6
            bz1 = (max(m[5] for m in miss) + 3) * cell + 1e-6
            occ_box = {(int(px // cell), int(py // cell), int(pz // cell))
                       for px, py, pz in vpos
                       if bx0 <= px <= bx1 and by0 <= py <= by1 and bz0 <= pz <= bz1}
            for pos_idx, slot_, i, x, y, z in miss:
                if not any((x + dx, y + dy, z + dz) in occ_box
                           for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2) for dz in (-2, -1, 0, 1, 2)):
                    out[pos_idx] = (slot_, i, "far", far)
    return [item for item in out if item is not None]


def report(bones, bs, raw_weights, vweights, bpos, vpos, scale, log):
    """跑两项检查，把问题写进日志（warn）。"""
    for c, b, h, want, got in follow(bones, bs, raw_weights, vweights)[:6]:
        log("自检：%d 个顶点主要挂在 %s 上，MMD 里跟着 %s 转 %d%%，VRM 里只跟 %d%%，动作时这部分会变形"
            % (c, bones[b]["name"], h, round(want * 100), round(got * 100)), "warn")
    height = _vpos_height(vpos)
    cm = height * scale * 100
    for h, i, why, v in odd_bones(bs, bpos, vpos, _height=height)[:6]:
        name = bones[i]["name"]
        if why == "side":
            log("自检：humanoid 骨 %s（%s）在身体的另一侧，可能对应错了骨骼，动作时这部分会被拉开" % (h, name), "warn")
        elif why == "seg":
            log("自检：humanoid 骨 %s（%s）离 %s 有 %d cm，可能对应错了骨骼，动作时这部分会被拉开"
                % (h, name, v[0], round(v[1] * cm)), "warn")
        else:
            log("自检：humanoid 骨 %s（%s）离网格超过 %d cm，可能对应错了骨骼，动作时这部分会被拉开"
                % (h, name, round(v * cm)), "warn")
