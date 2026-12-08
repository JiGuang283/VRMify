# -*- coding: utf-8 -*-
"""材质：PMX 材质 → glTF 材质 + MToon（1.0 的 VRMC_materials_mtoon / 0.x 的 materialProperties）。

颜色按 MMD 的显示公式算，阴影色和明暗交界按 PMX 的 toon 渐变换算，VRM 1.0 的颜色因子写线性值；
透明模式看漫反射 alpha、贴图的 alpha 分布（只算材质的 UV 用到的部分）和材质表情。
"""
import io
import math
import os
import re

from formats import imgio, vrmio

ALPHA_GRID = 1024     # 统计 UV 覆盖区域的透明度时，贴图 alpha 缩到的最长边（像素）
_SKIN_MAT_RE = re.compile(r"(?<![a-z])skin(?![a-z])|皮肤|皮膚|肌", re.I)
_SKIN_TRANS_EXCL_RE = re.compile(r"transparent|shadow|透|影", re.I)
_EYE_ENVMAP_RE = re.compile(r"env(?:ironment)?[_ -]?map|matcap|sphere", re.I)
_EYE_NAME_RE = re.compile(r"eye|瞳|眼", re.I)
_INNER_MOUTH_RE = re.compile(r"口内|口腔|口中|口[^ ]*(?:裏|背面)|inner.?mouth|mouth.?inside", re.I)
_INNER_MOUTH_EXACT_RE = re.compile(r"口|mouth|teeth|tongue|歯|牙|舌", re.I)


def _is_inner_mouth(mat):
    """识别口腔内层/牙齿/舌头材质，防止自动新增描边将黑壳胀出嘴唇。"""
    n1 = (mat.get("name") or "").strip()
    n2 = (mat.get("name_en") or "").strip()
    if _INNER_MOUTH_RE.search(n1 + " " + n2):
        return True
    return any(_INNER_MOUTH_EXACT_RE.fullmatch(s) for s in (n1, n2) if s)


def _alpha_grid_channel(a, resample):
    """已提取的 alpha 单通道图 → 缩小到 ALPHA_GRID 以内（最近邻，不造出假的中间值）。"""
    k = ALPHA_GRID / max(a.size)
    if k < 1:
        return a.resize((max(1, round(a.width * k)), max(1, round(a.height * k))), resample)
    return a


def _alpha_grid(data):
    """贴图字节 → 缩小的 alpha 通道（Pillow 灰度图；最近邻缩小，不造出假的中间值）。
    没有 alpha、没装 Pillow 或解不开时为 None。"""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            if im.mode in ("RGBA", "LA", "PA"):
                a = im.getchannel("A")
            elif im.mode == "P" and "transparency" in im.info:
                a = im.convert("RGBA").getchannel("A")
            else:
                return None
        return _alpha_grid_channel(a, Image.NEAREST)
    except Exception:  # noqa: BLE001  解不开就按整张图的统计
        return None


def _lin(c):
    """sRGB（gamma）分量 → 线性分量。

    MMD 在 gamma 空间里算颜色（材质色、toon 贴图都是 sRGB 值，直接相乘）；glTF 的
    baseColorFactor 和 VRM 1.0 MToon 的各个颜色因子规定是线性值，引擎会按线性来乘
    贴图。以前把 gamma 值原样写进去：阴影色 0.8 实际显示成 sRGB 0.9，只暗 10%，
    在游戏的环境光下基本看不见（原生 VRoid 皮肤的阴影色 0.x 写 (0.97, 0.81, 0.86)，
    读进来是线性 (0.93, 0.63, 0.72)）。gamma 空间的乘法 a·b 对应线性的 lin(a)·lin(b)，
    所以换算后效果和 MMD 一致。VRM 0.x 的 materialProperties 本来就是 gamma 值，不用转。
    """
    c = max(0.0, min(1.0, c))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _lin_rgb(rgb):
    """颜色列表的 RGB 分量转线性，第 4 个（alpha）原样保留。"""
    return [round(_lin(v), 5) if i < 3 else v for i, v in enumerate(rgb)]


def _mmd_color(diffuse, ambient):
    """MMD 实际显示的材质颜色（RGBA）。

    MMD 默认着色器：颜色 = saturate(漫反射 × 光源色 + 环境色)，光源色默认
    154/255 ≈ 0.6；alpha 取漫反射 alpha。常见的「漫反射 1、环境色 0.5」算出来
    就是白色，但有的材质靠环境色调色（比如脸红：漫反射白、环境色偏红），
    只用漫反射会把颜色丢掉。
    """
    return [min(1.0, max(0.0, diffuse[k] * 0.6 + ambient[k]))
            for k in range(3)] + [diffuse[3]]


# MMD 共享 toon（toon01～toon06.bmp）的渐变：上半白、v=0.5 处硬切到下半的颜色。
# 取自 three.js MMDLoader 内嵌的 DEFAULT_TOON_TEXTURES；它的 toon07～10 是全白的
# 占位图，不可信，这几张当作「不知道」走默认阴影
_SHARED_TOON = {
    0: ((255, 255, 255), (205, 205, 205)),
    1: ((255, 255, 255), (245, 225, 225)),
    2: ((255, 255, 255), (154, 154, 154)),
    3: ((255, 255, 255), (248, 239, 235)),
    4: ((255, 255, 255), (254, 232, 223)),
    5: ((255, 237, 97), (195, 172, 3)),
}


def _toon_column(rows, w, h):
    """toon 贴图 → 从上（v=0，正对光）到下（v=1，背光 / 自阴影）的平均颜色（0～1）。"""
    xs = sorted({0, w // 4, w // 2, (3 * w) // 4, w - 1})
    return [tuple(sum(rows[y][x][k] for x in xs) / (255.0 * len(xs)) for k in range(3))
            for y in range(h)]


def _toon_column_info(data, max_pixels=4 << 20):
    """贴图字节 → (w, h, toon 垂直采样列)（与 _toon_column 数值一致）。
    装了 Pillow 时直接从 RGB 字节抽样 5 列，免构造 w×h 个逐像素元组。"""
    if not data:
        return None
    try:
        from PIL import Image
    except ImportError:
        Image = None
    if Image is not None:
        try:
            with Image.open(io.BytesIO(data)) as im:
                w, h = im.size
                if w <= 0 or h <= 0 or w * h > max_pixels:
                    return None
                if im.mode == "P" and "transparency" in im.info:
                    im = im.convert("RGBA")
                raw = im.convert("RGB").tobytes()
            xs = sorted({0, w // 4, w // 2, (3 * w) // 4, w - 1})
            denom = 255.0 * len(xs)
            stride = w * 3
            offs = [x * 3 for x in xs]
            out = []
            for y in range(h):
                base = y * stride
                r = g = b = 0
                for o in offs:
                    p = base + o
                    r += raw[p]
                    g += raw[p + 1]
                    b += raw[p + 2]
                out.append((r / denom, g / denom, b / denom))
            return w, h, out
        except Exception:  # noqa: BLE001
            pass
    img = vrmio.decode_rgba(data, max_pixels=max_pixels)
    return (img[0], img[1], _toon_column(img[2], img[0], img[1])) if img else None


def _toon_column_bytes(data, max_pixels=4 << 20):
    """贴图字节 → toon 垂直采样列（与 _toon_column 数值一致）。"""
    info = _toon_column_info(data, max_pixels=max_pixels)
    return info[2] if info else None


def _toon_shading(col):
    """MMD toon 渐变 → MToon 1.0 的 (亮部色, 阴影色, shadingShift, shadingToony)。

    MMD：颜色 ×= toon(v)，v = 0.5 − 0.5·N·L；自阴影（投影）里取最下端 toon(1)。
    MToon 1.0：shading = linearstep(−1+toony, 1−toony, N·L + shift) × 投影，
    颜色 = lerp(阴影色, 亮部色, shading)。所以
      亮部色 = toon 最上端，阴影色 = 最下端（投影里正好也是它），
      明暗交界在亮度降到一半的 v_mid 处：N·L = 1 − 2·v_mid → shift = 2·v_mid − 1，
      过渡宽度 Δv（亮度 10%→90%）对应 N·L 的 2·Δv → toony = 1 − Δv。
    星铁 / 鸣潮的皮肤 toon 在 v≈0.75 以后才变暗，换算出来 shift≈+0.6：脸上基本全亮、
    只有投影是粉色——和原生 VRoid 皮肤（0.x ShadeShift −1 / Toony 1）的效果一致。
    渐变几乎没有明暗差（纯白 toon）时阴影色 = 亮部色：MMD 里这种材质本来就没有阴影。
    """
    if not col:
        return None
    lum = [0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2] for c in col]
    top, bot = lum[0], lum[-1]
    if top - bot < 0.02:
        return col[0], col[0], 0.0, 0.9
    n = len(col)

    def first_below(level):
        for i, v in enumerate(lum):
            if v <= level:
                return i / max(1, n - 1)
        return 1.0

    v_mid = first_below(top - 0.5 * (top - bot))
    dv = first_below(top - 0.9 * (top - bot)) - first_below(top - 0.1 * (top - bot))
    shift = max(-1.0, min(1.0, 2.0 * v_mid - 1.0))
    toony = max(0.0, min(1.0, 1.0 - dv))
    return col[0], col[-1], shift, toony


def one_sided_layers(model, samples=300, inward_min=0.7, opposite_min=0.5):
    """PMX 里设计成单面、背后紧贴着一层反向表面的材质 → {材质序号: (朝里的比例, 法线相反的比例)}。

    两类：描边外壳（把脸 / 身体复制一份往外推、翻面、涂黑：单面时只在边缘露出一圈当轮廓线，叫
    「顔エッジ」「outline」之类）和内侧面（裙子、袖子里面另做一层翻过来的面显示里侧的贴图）。
    「所有材质双面」不能套到它们上：外壳会整片盖住脸和身体，内侧面会和外层重叠闪烁。

    名字靠不住，按几何判断，每个单面材质抽样最多 samples 个三角面：
      朝里   面的朝向（PMX 绕序的叉积）指向它所属骨骼那一段（主要权重的骨，骨头 → 骨尾）
      反向   离它最近的别的材质的顶点（模型高度的 3% 以内），顶点法线和这个面相反——外壳和它下面的表面、
             内侧面和外层都是这样；眼睛、嘴里朝里的面旁边是方向一致的眼白、牙齿，不算
    两项都过半（朝里 ≥ inward_min，反向 ≥ opposite_min，有效样本至少 20 个）的才算。
    """
    V, F, B = model["vertices"], model["faces"], model["bones"]
    mats = model["materials"]
    if not V or not B or not any(m["faces"] >= 3 and not (m["flag"] & 0x01) for m in mats):
        return {}
    v_compact = getattr(V, "is_compact", False)
    if v_compact:
        pnu = V.pnu
        wtype = V.wtype
        wb_arr = V.wbones
        ww_arr = V.wweights
        ys = pnu[1::8]
    else:
        ys = [v["pos"][1] for v in V]
    h = (max(ys) - min(ys)) or 1.0
    r, eps = 0.03 * h, 0.0003 * h
    tails = []
    for b in B:
        t = b.get("tail")
        if b.get("tail_kind") == 1 and isinstance(t, int) and 0 <= t < len(B):
            tails.append(B[t]["pos"])
        elif b.get("tail_kind") == 0 and t and not isinstance(t, int):
            tails.append(tuple(b["pos"][i] + t[i] for i in range(3)))
        else:
            tails.append(b["pos"])
    mat_of = [0] * len(V)
    k = 0
    for mi, m in enumerate(mats):
        for t in range(k, min(k + m["faces"], len(F))):
            mat_of[F[t]] = mi
        k += m["faces"]
    cell = r / 4                     # 细网格，由近到远一圈圈找：外壳离下面的表面通常只有零点几毫米
    grid = None                      # 惰性建格：仅在至少有一个单面材质确实朝里时才构建

    def nearest_other(p, mi):
        cx, cy, cz = int(p[0] // cell), int(p[1] // cell), int(p[2] // cell)
        best, bd = -1, r
        for ring in range(5):        # 第 ring 圈：切比雪夫距离正好是 ring 的格子
            if best >= 0 and bd <= (ring - 1) * cell:
                break
            rng = range(-ring, ring + 1)
            for dx in rng:
                for dy in rng:
                    for dz in rng:
                        if max(abs(dx), abs(dy), abs(dz)) != ring:
                            continue
                        for vi in grid.get((cx + dx, cy + dy, cz + dz), ()):
                            if mat_of[vi] != mi:
                                if v_compact:
                                    vo = vi * 8
                                    dd = math.sqrt((p[0] - pnu[vo]) ** 2 + (p[1] - pnu[vo + 1]) ** 2 + (p[2] - pnu[vo + 2]) ** 2)
                                else:
                                    q = V[vi]["pos"]
                                    dd = math.sqrt((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2)
                                if eps < dd < bd:
                                    best, bd = vi, dd
        return best

    nb = len(B)

    def bone_of(vi):
        if v_compact:
            wt = wtype[vi]
            w4 = vi * 4
            if wt == 2 or wt == 4:
                bi = max((ww_arr[w4], wb_arr[w4]), (ww_arr[w4 + 1], wb_arr[w4 + 1]),
                         (ww_arr[w4 + 2], wb_arr[w4 + 2]), (ww_arr[w4 + 3], wb_arr[w4 + 3]))[1]
            else:
                bi = wb_arr[w4]
            return bi if 0 <= bi < nb else -1
        v = V[vi]
        ws = list(v["wweights"]) or [1.0]
        bi = max(zip(ws, v["wbones"]))[1] if v["wbones"] else -1
        return bi if 0 <= bi < nb else -1

    out, k = {}, 0
    for mi, m in enumerate(mats):
        n = m["faces"] // 3
        start, k = k, k + m["faces"]
        if n < 1 or m["flag"] & 0x01:
            continue
        step = max(1, n // samples)
        tot, inward = 0, []          # 先只算朝里（便宜），不够的材质不用找邻居
        for t in range(start, start + n * 3, 3 * step):
            if t + 2 >= len(F):
                break
            f0, f1, f2 = F[t], F[t + 1], F[t + 2]
            if v_compact:
                o0, o1, o2 = f0 * 8, f1 * 8, f2 * 8
                a = (pnu[o0], pnu[o0 + 1], pnu[o0 + 2])
                b_ = (pnu[o1], pnu[o1 + 1], pnu[o1 + 2])
                c = (pnu[o2], pnu[o2 + 1], pnu[o2 + 2])
            else:
                a, b_, c = V[f0]["pos"], V[f1]["pos"], V[f2]["pos"]
            u = (b_[0] - a[0], b_[1] - a[1], b_[2] - a[2])
            w = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            fn = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
            ln = math.sqrt(fn[0] ** 2 + fn[1] ** 2 + fn[2] ** 2)
            bi = bone_of(f0)
            if ln < 1e-12 or bi < 0:
                continue
            p = ((a[0] + b_[0] + c[0]) / 3, (a[1] + b_[1] + c[1]) / 3, (a[2] + b_[2] + c[2]) / 3)
            s0, s1 = B[bi]["pos"], tails[bi]               # 骨头 → 骨尾上离 p 最近的点
            ab = (s1[0] - s0[0], s1[1] - s0[1], s1[2] - s0[2])
            ll = ab[0] ** 2 + ab[1] ** 2 + ab[2] ** 2
            f = 0.0 if ll < 1e-12 else max(0.0, min(1.0, sum((p[i] - s0[i]) * ab[i] for i in range(3)) / ll))
            d = tuple(p[i] - s0[i] - ab[i] * f for i in range(3))
            if math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2) < eps:
                continue
            tot += 1
            if fn[0] * d[0] + fn[1] * d[1] + fn[2] * d[2] < 0:
                inward.append((p, fn, ln))
        if tot < 20 or len(inward) < inward_min * tot:
            continue
        if grid is None:
            grid = {}
            if v_compact:
                for vi in range(V.count):
                    vo = vi * 8
                    ck = (int(pnu[vo] // cell), int(pnu[vo + 1] // cell), int(pnu[vo + 2] // cell))
                    bucket = grid.get(ck)
                    if bucket is None:
                        grid[ck] = [vi]
                    else:
                        bucket.append(vi)
            else:
                for vi, v in enumerate(V):
                    vp = v["pos"]
                    ck = (int(vp[0] // cell), int(vp[1] // cell), int(vp[2] // cell))
                    bucket = grid.get(ck)
                    if bucket is None:
                        grid[ck] = [vi]
                    else:
                        bucket.append(vi)
        opposite = 0
        for p, fn, ln in inward:
            q = nearest_other(p, mi)
            if q >= 0:
                if v_compact:
                    qo = q * 8
                    nq = (pnu[qo + 3], pnu[qo + 4], pnu[qo + 5])
                else:
                    nq = V[q]["normal"]
                lq = math.sqrt(nq[0] ** 2 + nq[1] ** 2 + nq[2] ** 2) or 1.0
                if (fn[0] * nq[0] + fn[1] * nq[1] + fn[2] * nq[2]) / (ln * lq) < -0.5:
                    opposite += 1
            if opposite >= opposite_min * tot:
                break
        if opposite >= opposite_min * tot:
            out[mi] = (len(inward) / tot, opposite / tot)
    return out


def _winding_sign(V, F, samples=200):
    """PMX 三角面叉积与顶点法线的一致符号（+1 = 标准 PMX 左手系朝外；-1 = 全局反向绕序）。"""
    nf = len(F) // 3
    if nf < 1:
        return 1.0
    step = max(1, nf // samples)
    ag = dis = 0
    if getattr(V, "is_compact", False):
        pnu = V.pnu
        for ti in range(0, nf, step):
            t = ti * 3
            oa, ob, oc = F[t] * 8, F[t + 1] * 8, F[t + 2] * 8
            ax, ay, az = pnu[oa], pnu[oa + 1], pnu[oa + 2]
            ux, uy, uz = pnu[ob] - ax, pnu[ob + 1] - ay, pnu[ob + 2] - az
            wx, wy, wz = pnu[oc] - ax, pnu[oc + 1] - ay, pnu[oc + 2] - az
            fnx = uy * wz - uz * wy
            fny = uz * wx - ux * wz
            fnz = ux * wy - uy * wx
            if fnx * fnx + fny * fny + fnz * fnz < 1e-12:
                continue
            vnx = pnu[oa + 3] + pnu[ob + 3] + pnu[oc + 3]
            vny = pnu[oa + 4] + pnu[ob + 4] + pnu[oc + 4]
            vnz = pnu[oa + 5] + pnu[ob + 5] + pnu[oc + 5]
            if fnx * vnx + fny * vny + fnz * vnz >= 0:
                ag += 1
            else:
                dis += 1
        return -1.0 if dis > ag else 1.0
    for ti in range(0, nf, step):
        t = ti * 3
        va, vb, vc = V[F[t]], V[F[t + 1]], V[F[t + 2]]
        a, b_, c = va["pos"], vb["pos"], vc["pos"]
        u = (b_[0] - a[0], b_[1] - a[1], b_[2] - a[2])
        w = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        fn = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        if fn[0] ** 2 + fn[1] ** 2 + fn[2] ** 2 < 1e-12:
            continue
        na, nb_, nc = va.get("normal"), vb.get("normal"), vc.get("normal")
        if not (na and nb_ and nc):
            continue
        vn = (na[0] + nb_[0] + nc[0], na[1] + nb_[1] + nc[1], na[2] + nb_[2] + nc[2])
        if fn[0] * vn[0] + fn[1] * vn[1] + fn[2] * vn[2] >= 0:
            ag += 1
        else:
            dis += 1
    return -1.0 if dis > ag else 1.0


def double_walled_blend(model, targets, pool=None, samples=300, ratio_min=0.5, scale=None):
    """自带内外双层表面的半透明（BLEND）材质 → {材质序号: 背面反向配对比例}。

    有厚度的半透明布料（如内外双层水手服、或复制翻面的双层壳）本身已同时包含外表面与内表面：
    在 VRM（BLEND、ZWrite=Off）下再开启 doubleSided（Cull Off），紧贴在外层背后的内层背面也会被画出来，
    按三角形顺序反盖到外层之上并产生灰白叠加斑块。关闭双面后正反两面仍各自完整，排序穿帮消失。
    单层薄纱 / 蕾丝 / 透明丝带以及紧贴不透明皮肤的丝袜背面没有配对的反向 BLEND 层，不受影响。
    """
    V, F, mats = model["vertices"], model["faces"], model["materials"]
    targets = [mi for mi in targets if 0 <= mi < len(mats) and mats[mi]["faces"] >= 3]
    if not V or not targets:
        return {}
    pool_set = set(targets) if pool is None else (set(pool) | set(targets))
    v_compact = getattr(V, "is_compact", False)
    pnu = V.pnu if v_compact else None
    ys = pnu[1::8] if v_compact else [v["pos"][1] for v in V]
    h = (max(ys) - min(ys)) or 1.0
    # 布料双层厚度上限：取 0.8% 身高与 1.0 cm（已知换算比例时）的较小值，防止超长鱼尾/翅膀拉大搜索半径
    r = min(0.008 * h, 0.01 / scale) if (scale and scale > 0) else 0.008 * h
    eps = min(0.0005 * h, 0.0008 / scale) if (scale and scale > 0) else 0.0005 * h
    r2 = r * r
    cell = r
    w_sign = _winding_sign(V, F)

    face_start = []
    k = 0
    for m in mats:
        face_start.append(k)
        k += m["faces"]

    sqrt = math.sqrt
    # 先收集目标材质的抽样面与其 27 邻域空间网格集合：pool_set 建格时按包围盒 + need_cells 剪枝，
    # 不落在任何查询邻域内的候选面/顶点完全跳过法线计算与哈希插入（结果 100% 等价）。
    sampled_by_mat = []
    need_cells = set()
    min_cx = min_cy = min_cz = 1 << 30
    max_cx = max_cy = max_cz = -(1 << 30)
    nF = len(F)
    for mi in targets:
        n = mats[mi]["faces"] // 3
        start = face_start[mi]
        step = max(1, n // samples)
        end = min(start + n * 3, nF) - 2
        s_faces = []
        if v_compact:
            for t in range(start, end, 3 * step):
                ia, ib, ic = F[t], F[t + 1], F[t + 2]
                oa, ob, oc = ia * 8, ib * 8, ic * 8
                ax, ay, az = pnu[oa], pnu[oa + 1], pnu[oa + 2]
                bx, by, bz = pnu[ob], pnu[ob + 1], pnu[ob + 2]
                cx_, cy_, cz_ = pnu[oc], pnu[oc + 1], pnu[oc + 2]
                ux, uy, uz = bx - ax, by - ay, bz - az
                wx, wy, wz = cx_ - ax, cy_ - ay, cz_ - az
                fnx = uy * wz - uz * wy
                fny = uz * wx - ux * wz
                fnz = ux * wy - uy * wx
                ln = sqrt(fnx * fnx + fny * fny + fnz * fnz)
                if ln < 1e-12:
                    continue
                s = w_sign / ln
                px = (ax + bx + cx_) / 3
                py = (ay + by + cy_) / 3
                pz = (az + bz + cz_) / 3
                cx, cy, cz = int(px // cell), int(py // cell), int(pz // cell)
                s_faces.append((px, py, pz, fnx * s, fny * s, fnz * s, ia, ib, ic, cx, cy, cz))
        else:
            for t in range(start, end, 3 * step):
                ia, ib, ic = F[t], F[t + 1], F[t + 2]
                a, b_, c = V[ia]["pos"], V[ib]["pos"], V[ic]["pos"]
                ux, uy, uz = b_[0] - a[0], b_[1] - a[1], b_[2] - a[2]
                wx, wy, wz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
                fnx = uy * wz - uz * wy
                fny = uz * wx - ux * wz
                fnz = ux * wy - uy * wx
                ln = sqrt(fnx * fnx + fny * fny + fnz * fnz)
                if ln < 1e-12:
                    continue
                s = w_sign / ln
                px = (a[0] + b_[0] + c[0]) / 3
                py = (a[1] + b_[1] + c[1]) / 3
                pz = (a[2] + b_[2] + c[2]) / 3
                cx, cy, cz = int(px // cell), int(py // cell), int(pz // cell)
                s_faces.append((px, py, pz, fnx * s, fny * s, fnz * s, ia, ib, ic, cx, cy, cz))
        if len(s_faces) < 20:
            continue
        sampled_by_mat.append((mi, s_faces))
        for _, _, _, _, _, _, _, _, _, cx, cy, cz in s_faces:
            if cx < min_cx:
                min_cx = cx
            if cx > max_cx:
                max_cx = cx
            if cy < min_cy:
                min_cy = cy
            if cy > max_cy:
                max_cy = cy
            if cz < min_cz:
                min_cz = cz
            if cz > max_cz:
                max_cz = cz
            for dx in (-1, 0, 1):
                ncx = cx + dx
                for dy in (-1, 0, 1):
                    ncy = cy + dy
                    need_cells.add((ncx, ncy, cz - 1))
                    need_cells.add((ncx, ncy, cz))
                    need_cells.add((ncx, ncy, cz + 1))
    if not sampled_by_mat:
        return {}

    bx0 = (min_cx - 1) * cell - 1e-6
    bx1 = (max_cx + 2) * cell + 1e-6
    by0 = (min_cy - 1) * cell - 1e-6
    by1 = (max_cy + 2) * cell + 1e-6
    bz0 = (min_cz - 1) * cell - 1e-6
    bz1 = (max_cz + 2) * cell + 1e-6

    # 同时索引候选用池（所有 BLEND 材质）中落在 need_cells 内的三角面心与顶点：
    # 拓扑一致的双层壳靠面心（大三角面也不会漏检），错位重拓扑的双层壳靠顶点兜底。
    grid = {}
    pool_verts = set()
    for mi in pool_set:
        if not (0 <= mi < len(mats)):
            continue
        start = face_start[mi]
        end_raw = min(start + mats[mi]["faces"], nF)
        end = end_raw - 2
        if end <= start:
            continue
        pool_verts.update(F[start:start + ((end_raw - start) // 3) * 3])
        if v_compact:
            for t in range(start, end, 3):
                ia, ib, ic = F[t], F[t + 1], F[t + 2]
                oa, ob, oc = ia * 8, ib * 8, ic * 8
                ax, bx, cx_ = pnu[oa], pnu[ob], pnu[oc]
                px = (ax + bx + cx_) / 3
                if bx0 <= px <= bx1:
                    ay, by, cy_ = pnu[oa + 1], pnu[ob + 1], pnu[oc + 1]
                    py = (ay + by + cy_) / 3
                    if by0 <= py <= by1:
                        az, bz, cz_ = pnu[oa + 2], pnu[ob + 2], pnu[oc + 2]
                        pz = (az + bz + cz_) / 3
                        if bz0 <= pz <= bz1:
                            ck = (int(px // cell), int(py // cell), int(pz // cell))
                            if ck in need_cells:
                                ux, uy, uz = bx - ax, by - ay, bz - az
                                wx, wy, wz = cx_ - ax, cy_ - ay, cz_ - az
                                fnx = uy * wz - uz * wy
                                fny = uz * wx - ux * wz
                                fnz = ux * wy - uy * wx
                                ln = sqrt(fnx * fnx + fny * fny + fnz * fnz)
                                if ln >= 1e-12:
                                    s = w_sign / ln
                                    bucket = grid.get(ck)
                                    item = (px, py, pz, fnx * s, fny * s, fnz * s, (ia, ib, ic))
                                    if bucket is None:
                                        grid[ck] = [item]
                                    else:
                                        bucket.append(item)
        else:
            for t in range(start, end, 3):
                ia, ib, ic = F[t], F[t + 1], F[t + 2]
                a, b_, c = V[ia]["pos"], V[ib]["pos"], V[ic]["pos"]
                px = (a[0] + b_[0] + c[0]) / 3
                if bx0 <= px <= bx1:
                    py = (a[1] + b_[1] + c[1]) / 3
                    if by0 <= py <= by1:
                        pz = (a[2] + b_[2] + c[2]) / 3
                        if bz0 <= pz <= bz1:
                            ck = (int(px // cell), int(py // cell), int(pz // cell))
                            if ck in need_cells:
                                ux, uy, uz = b_[0] - a[0], b_[1] - a[1], b_[2] - a[2]
                                wx, wy, wz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
                                fnx = uy * wz - uz * wy
                                fny = uz * wx - ux * wz
                                fnz = ux * wy - uy * wx
                                ln = sqrt(fnx * fnx + fny * fny + fnz * fnz)
                                if ln >= 1e-12:
                                    s = w_sign / ln
                                    bucket = grid.get(ck)
                                    item = (px, py, pz, fnx * s, fny * s, fnz * s, (ia, ib, ic))
                                    if bucket is None:
                                        grid[ck] = [item]
                                    else:
                                        bucket.append(item)
    if v_compact:
        for vi in pool_verts:
            vo = vi * 8
            vpx = pnu[vo]
            if vpx < bx0 or vpx > bx1:
                continue
            vpy = pnu[vo + 1]
            if vpy < by0 or vpy > by1:
                continue
            vpz = pnu[vo + 2]
            if vpz < bz0 or vpz > bz1:
                continue
            vck = (int(vpx // cell), int(vpy // cell), int(vpz // cell))
            if vck not in need_cells:
                continue
            vnx, vny, vnz = pnu[vo + 3], pnu[vo + 4], pnu[vo + 5]
            lv = sqrt(vnx * vnx + vny * vny + vnz * vnz)
            if lv < 1e-12:
                continue
            bucket = grid.get(vck)
            item = (vpx, vpy, vpz, vnx / lv, vny / lv, vnz / lv, (vi,))
            if bucket is None:
                grid[vck] = [item]
            else:
                bucket.append(item)
    else:
        for vi in pool_verts:
            vobj = V[vi]
            vp = vobj["pos"]
            vpx = vp[0]
            if vpx < bx0 or vpx > bx1:
                continue
            vpy = vp[1]
            if vpy < by0 or vpy > by1:
                continue
            vpz = vp[2]
            if vpz < bz0 or vpz > bz1:
                continue
            vck = (int(vpx // cell), int(vpy // cell), int(vpz // cell))
            if vck not in need_cells:
                continue
            vn = vobj.get("normal")
            if not vn:
                continue
            vnx, vny, vnz = vn
            lv = sqrt(vnx * vnx + vny * vny + vnz * vnz)
            if lv < 1e-12:
                continue
            bucket = grid.get(vck)
            item = (vpx, vpy, vpz, vnx / lv, vny / lv, vnz / lv, (vi,))
            if bucket is None:
                grid[vck] = [item]
            else:
                bucket.append(item)

    out = {}
    grid_get = grid.get
    for mi, s_faces in sampled_by_mat:
        tot = len(s_faces)
        paired = 0
        for px, py, pz, nx, ny, nz, ia, ib, ic, cx, cy, cz in s_faces:
            hit = False
            for dx in (-1, 0, 1):
                ncx = cx + dx
                for dy in (-1, 0, 1):
                    ncy = cy + dy
                    for dz in (-1, 0, 1):
                        bucket = grid_get((ncx, ncy, cz + dz))
                        if not bucket:
                            continue
                        for qx, qy, qz, nqx, nqy, nqz, qv in bucket:
                            if nx * nqx + ny * nqy + nz * nqz >= -0.7:
                                continue
                            if len(qv) == 1:
                                q0 = qv[0]
                                if q0 == ia or q0 == ib or q0 == ic:
                                    continue
                            else:
                                q0, q1, q2 = qv
                                if (q0 == ia or q0 == ib or q0 == ic
                                        or q1 == ia or q1 == ib or q1 == ic
                                        or q2 == ia or q2 == ib or q2 == ic):
                                    continue
                            dpx = px - qx
                            dpy = py - qy
                            dpz = pz - qz
                            if dpx * dpx + dpy * dpy + dpz * dpz > r2:
                                continue
                            # q 必须位于当前面的背面方向（-nrm 方向 → (p - q)·nrm >= 0），排除面对面的单层褶皱
                            depth = dpx * nx + dpy * ny + dpz * nz
                            if -eps <= depth <= r:
                                hit = True
                                break
                        if hit:
                            break
                    if hit:
                        break
                if hit:
                    break
            if hit:
                paired += 1
        if paired >= ratio_min * tot:
            out[mi] = paired / tot
    return out


def _morph_material(mat, ops, mi):
    """把材质表情作用到材质 mi 上，返回权重为 1 时的 (漫反射 RGBA, 环境色 RGB)。

    PMX 材质表情：运算 0 = 乘算（基础 × 值），1 = 加算（基础 + 值）；
    28 个值里 [0:4] 是漫反射 RGBA、[8:11] 是环境色。グループ里的比率按
    「基础 → 目标」线性插值（VRM 的 materialColorBinds 也是按权重插值）。
    没有作用到这个材质返回 None。
    """
    dif = list(mat["diffuse"])
    amb = list(mat["ambient"])
    hit = False
    for m, op, vals, rate in ops:
        if m != mi and m != -1:
            continue
        hit = True
        for cur, off, n in ((dif, 0, 4), (amb, 8, 3)):
            for k in range(n):
                v = vals[off + k]
                tgt = cur[k] * v if op == 0 else cur[k] + v
                cur[k] = min(1.0, max(0.0, cur[k] + (tgt - cur[k]) * rate))
    return (dif, amb) if hit else None


def dead_alpha0_materials(model, flat):
    """初始 alpha < 0.01 且没有任何材质表情能把它显示出来的材质序号集合。

    至少保留一个有面的非死材质，避免极端测试模型被全部裁空。
    """
    mats = model["materials"]
    with_faces = [mi for mi, m in enumerate(mats) if m["faces"] >= 3]
    cands = {mi for mi in with_faces if m_alpha(mats[mi]) < 0.01}
    if not cands:
        return set()
    alive = set()
    for f in flat:
        ops = f[2]
        if not ops:
            continue
        for mi in list(cands - alive):
            r = _morph_material(mats[mi], ops, mi)
            if r is not None and r[0][3] > 0.01:
                alive.add(mi)
    dead = cands - alive
    return dead if len(dead) < len(with_faces) else set()


def m_alpha(mat):
    dif = mat.get("diffuse")
    return dif[3] if dif and len(dif) >= 4 else 1.0


class MaterialBuilder:
    """逐个 PMX 材质生成 glTF 材质，贴图写进 gb（vrmio.GLBBuilder）。

    flat：_flatten_morphs 的结果——会把材质隐藏掉的材质表情决定该材质用 MASK。
    结果在 self.materials（glTF materials）和 self.props_0x（0.x 的 materialProperties）。
    """

    def __init__(self, model, base_dir, gb, is1, flat, outline=False, force_double_sided=False,
                 tex_opt=None, known_alpha=None, tex_files=None, opaque_tex=None, scale=None,
                 ignore_global_alpha_morph=None, prune_dead_alpha0=None, rules=None):
        if ignore_global_alpha_morph is None:
            ignore_global_alpha_morph = rules.ignore_global_alpha_morph if rules is not None else True
        if prune_dead_alpha0 is None:
            prune_dead_alpha0 = rules.prune_dead_alpha0 if rules is not None else True
        self.model = model
        self.scale = scale
        self.tex_opt = tex_opt           # textures.Optimizer：嵌入前缩小 / 转 JPEG（None = 原样）
        # {贴图文件的 normcase 绝对路径: png_alpha_stats 结果}：调用方已经统计过的（FBX 转换时解过）
        self.known_alpha = known_alpha or {}
        # 非 PMX 内存直通路径直传的源贴图路径表与「应按不透明处理」的贴图序号集合
        self.tex_files = tex_files or {}
        self.opaque_tex = set(opaque_tex or ())
        self._pre = {}                   # prefetch 提前读好的贴图：PMX 贴图序号 → _load 的结果
        self._toon_pre = {}              # prefetch 提前算好的自定义 toon：PMX 贴图序号 → _toon_shading 结果
        self.base_dir = base_dir
        self.finder = vrmio.TextureFinder(base_dir)
        self.tex_moved, self.tex_missing, self.tex_bad = set(), set(), set()   # 贴图路径：日志里汇报
        self.gb = gb
        self.is1 = is1
        self.outline = outline
        self.outline_width_mm = rules.outline_width_mm if rules is not None else None
        self.outline_skip_transparent = rules.outline_skip_transparent if rules is not None else False
        self.mat_overrides = tuple(rules.mat_overrides) if rules is not None else ()
        self._double_overridden = set()
        self.force_double_sided = force_double_sided
        self.dead_mats = dead_alpha0_materials(model, flat) if prune_dead_alpha0 else set()
        # 「所有材质双面」时仍保持单面的：描边外壳、内侧面（one_sided_layers）
        self.keep_one_sided = ({k: v for k, v in one_sided_layers(model).items() if k not in self.dead_mats}
                               if force_double_sided else {})
        self.blend_mats = {}             # PMX 材质序号 → glTF 材质序号（仅 BLEND 材质）
        self.double_walled = {}          # 自带内外双层表面的半透明材质（自动关双面，见 finalize）
        self.materials = []
        self.props_0x = []
        self.img_cache = {}
        self.tex_alpha = {}              # PMX 贴图 → png_alpha_stats 结果
        self.tex_grid = {}               # PMX 贴图 → _alpha_grid（只有整张图里有透明像素的贴图）
        self.alpha_by_uv = 0             # 按 UV 覆盖区域统计后不再算透明的材质数
        self.toon_cache = {}
        self.blend_rank = 0
        self.sph_skipped = 0
        self.morph_min_alpha = {}        # PMX 材质 → 材质表情能把 alpha 压到多低
        self.morph_max_alpha = {}        # PMX 材质 → 材质表情能把 alpha 抬到多高
        self.face_start = []             # PMX 材质 → 它的第一个面在 model["faces"] 里的位置
        k = 0
        for mat in model["materials"]:
            self.face_start.append(k)
            k += mat["faces"]
        for f in flat:
            ops = f[2]
            if not ops:
                continue
            ops_min = [o for o in ops if o[0] != -1] if ignore_global_alpha_morph else ops
            for mi_, mat in enumerate(model["materials"]):
                r = _morph_material(mat, ops, mi_)
                if r is not None:
                    self.morph_max_alpha[mi_] = max(self.morph_max_alpha.get(mi_, 0.0), r[0][3])
                    if not ignore_global_alpha_morph:
                        self.morph_min_alpha[mi_] = min(self.morph_min_alpha.get(mi_, 1.0), r[0][3])
                if ignore_global_alpha_morph and ops_min:
                    # 忽略作用全体材质（mat_idx == -1）的全局淡出表情（如 透過），
                    # 防止全身不透明身体/脸/头发材质被误升级为 MASK
                    r_min = _morph_material(mat, ops_min, mi_)
                    if r_min is not None:
                        self.morph_min_alpha[mi_] = min(self.morph_min_alpha.get(mi_, 1.0), r_min[0][3])

    def _find_info(self, idx):
        """PMX 贴图序号 → (磁盘上的文件路径, 'exact' | 'moved' | None)。优先用调用方直传的 tex_files。"""
        p = self.tex_files.get(idx)
        if p:
            return p, "exact"
        return self.finder.find(self.model["textures"][idx])

    def _find(self, idx):
        """PMX 贴图序号 → 磁盘上的文件路径（找不到为 None；查找规则见 vrmio.TextureFinder）。"""
        return self._find_info(idx)[0]

    def _load(self, idx):
        """PMX 贴图序号 → (原图数据, mime, 透明统计, 瘦身后的 (数据, mime), 缩小的 alpha)，读不了为 None。
        不改动 self 的状态，可以在线程里跑（见 prefetch）。"""
        c = self._find(idx)
        data, mime = vrmio.load_texture(c) if c else (None, None)
        if not data:
            return None
        if idx in self.opaque_tex:
            data, mime = imgio.strip_alpha_bytes(data, mime)
            slim = self.tex_opt.process(data, mime) if self.tex_opt is not None else (data, mime)
            return data, mime, None, slim, None
        # 透明度统计用原图（瘦身后可能已是 JPEG）；单次 Pillow 打开同时复用 alpha 统计、UV alpha 网格与瘦身
        key = os.path.normcase(os.path.abspath(c))
        has_known = key in self.known_alpha
        alpha = self.known_alpha[key] if has_known else None
        is_png = data[:8] == imgio.PNG_MAGIC
        need_alpha = not has_known and is_png
        need_opt = self.tex_opt is not None and self.tex_opt.active
        known_trans = has_known and bool(alpha and alpha[0] and alpha[1] >= alpha[0] * 0.001)
        grid = None
        slim = None
        pil_ok = False
        if need_alpha or need_opt or known_trans:
            try:
                from PIL import Image
            except ImportError:
                Image = None
            if Image is not None:
                try:
                    with Image.open(io.BytesIO(data)) as im:
                        a_chan = None
                        if im.mode in ("RGBA", "LA", "PA"):
                            a_chan = im.getchannel("A")
                        elif im.mode == "P" and "transparency" in im.info:
                            a_chan = im.convert("RGBA").getchannel("A")
                        if need_alpha:
                            if a_chan is not None:
                                h = a_chan.histogram()
                                alpha = (sum(h), sum(h[:250]), sum(h[11:245]))
                            else:
                                alpha = None
                            need_alpha = False
                        if alpha and alpha[0] and alpha[1] >= alpha[0] * 0.001 and a_chan is not None:
                            grid = _alpha_grid_channel(a_chan, Image.NEAREST)
                        if need_opt:
                            slim = self.tex_opt.process_image(im, data, mime, alpha_chan=a_chan)
                        pil_ok = True
                except Exception:  # noqa: BLE001  坏图或 Pillow 异常：回退到原有分步路径
                    pass
        if need_alpha:
            alpha = vrmio.png_alpha_stats(data)
        if not pil_ok and grid is None and alpha and alpha[0] and alpha[1] >= alpha[0] * 0.001:
            grid = _alpha_grid(data)
        if slim is None:
            slim = self.tex_opt.process(data, mime) if self.tex_opt is not None else (data, mime)
        return data, mime, alpha, slim, grid

    def _load_toon(self, idx):
        """PMX 自定义 toon 贴图序号 → _toon_shading 结果（无副作用，可并发预取）。"""
        path = self._find(idx)
        if not path:
            return None
        with open(path, "rb") as f:
            info = _toon_column_info(f.read())
        if not info:
            return None
        w, h, col = info
        r = _toon_shading(col)
        # 部分 MME 模型把眼部反射图（envmap/matcap/sphere）误放进 toon 槽：
        # 正方形贴图四周为黑边、中央有高光，按 toon 取上下两端会乘出全黑眼睛，回退为无 toon
        name = os.path.basename(path).lower()
        if (r and w == h and _EYE_ENVMAP_RE.search(name) and _EYE_NAME_RE.search(name)
                and max(r[0]) < 0.01 and max(r[1]) < 0.01
                and any(max(rgb) > 0.1 for rgb in col)):
            return None
        return r

    def _has_tex_path(self, idx):
        """贴图槽是否有非空路径（或调用方直传路径）；PMX 的空字符串占位槽视同无贴图。"""
        if idx is None or idx < 0 or idx >= len(self.model["textures"]):
            return False
        return idx in self.tex_files or bool((self.model["textures"][idx] or "").strip())

    def prefetch(self, threads=1):
        """材质要用的贴图（含自定义 toon）先一起读好：Pillow 解码 / 编码在 C 里跑、不占 GIL，
        几张图可以同时处理。结果留给 resolve_tex / toon_params，贴图写进 GLB 的顺序不变。"""
        want = []
        want_toon = []
        for mi_, mat in enumerate(self.model["materials"]):
            if mat["faces"] < 3 or mi_ in self.dead_mats:    # 无面或已裁剪的死隐藏材质不加载贴图
                continue
            for idx in (mat["tex"], mat["sph"] if mat["sph_mode"] == 2 else -1):
                if self._has_tex_path(idx) and idx not in want:
                    want.append(idx)
            if not mat["toon_flag"] and self._has_tex_path(mat["toon"]) and mat["toon"] not in want_toon:
                want_toon.append(mat["toon"])
        total = len(want) + len(want_toon)
        if threads < 2 or total < 2:
            return
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(min(threads, total)) as ex:
            f_tex = [(idx, ex.submit(self._load, idx)) for idx in want]
            f_toon = [(idx, ex.submit(self._load_toon, idx)) for idx in want_toon]
            for idx, fut in f_tex:
                self._pre[idx] = fut.result()
            for idx, fut in f_toon:
                self._toon_pre[idx] = fut.result()

    def resolve_tex(self, idx):
        """PMX 贴图序号 → glTF texture 序号（-1 = 没有 / 读不了）。"""
        if not self._has_tex_path(idx):
            return -1
        if idx in self.img_cache:
            return self.img_cache[idx]
        got = self._pre.pop(idx) if idx in self._pre else self._load(idx)
        rel = self.model["textures"][idx]
        path, how = self._find_info(idx)
        if path is None:
            self.tex_missing.add(rel)
        elif got is None:
            self.tex_bad.add(rel)
        elif how == "moved":
            self.tex_moved.add(rel)
        if got is None:
            self.img_cache[idx] = -1
            return -1
        data, mime, self.tex_alpha[idx], slim, grid = got
        if grid is not None:
            self.tex_grid[idx] = grid
        if self.tex_opt is not None:
            data, mime = self.tex_opt.account(data, slim)
        ti = self.gb.add_texture(self.gb.add_image(data, mime))
        self.img_cache[idx] = ti
        return ti

    def toon_params(self, mat):
        """材质的 toon 渐变 → (亮部色, 阴影色, shift, toony)（见 _toon_shading）；
        没有 toon、共享 toon07～10、贴图找不到或解不了时返回 None（走默认阴影）。"""
        if mat["toon_flag"]:
            key = ("shared", mat["toon"])
        elif self._has_tex_path(mat["toon"]):
            key = ("tex", mat["toon"])
        else:
            return None
        if key not in self.toon_cache:
            r = None
            if key[0] == "shared":
                st = _SHARED_TOON.get(key[1])
                if st:
                    t, b = [tuple(c / 255.0 for c in x) for x in st]
                    r = _toon_shading([t] * 16 + [b] * 16)
            else:
                idx = key[1]
                r = self._toon_pre.pop(idx) if idx in self._toon_pre else self._load_toon(idx)
            self.toon_cache[key] = r
        return self.toon_cache[key]

    def lit_shade(self, mat, color):
        """MMD 显示色（_mmd_color）→ MToon 的 (亮部 RGBA, 阴影 RGB, shift, toony)。"""
        tp = self.toon_params(mat)
        if tp is None:
            # 没有可用的 toon：实际几乎都是眼睛、高光、眉睫、嘴、表情贴片。按二次元的
            # 惯例（原生 VRoid 的眼睛、眉毛阴影色都是白）不画阴影，不然一进投影眼睛就发黑
            return list(color), list(color[:3]), 0.0, 0.9
        lit, dark, shift, toony = tp
        return ([color[k] * lit[k] for k in range(3)] + [color[3]],
                [color[k] * dark[k] for k in range(3)], shift, toony)

    def used_alpha(self, mi_, mat):
        """材质贴图的透明统计（同 png_alpha_stats），只算这个材质的 UV 覆盖到的部分。

        有的模型几个部件共用一张大图集，或者贴图右边还拼着用不到的半透明图层（同一张图
        u 0～1/3 是颜色，后面是别的通道）：按整张图统计，不透明的身体、衣服也被当成半透明，
        BLEND 的排序问题让部件在转动视角时消失、前后遮挡错乱。三角面按 UV 画到缩小的
        alpha 图上，只统计盖住的像素。整张图没有透明像素的贴图不用算。"""
        whole = self.tex_alpha.get(mat["tex"])
        grid = self.tex_grid.get(mat["tex"])
        if grid is None or mat["faces"] < 3:
            return whole
        from PIL import Image, ImageDraw
        w, h = grid.size
        mask = Image.new("L", (w, h), 0)
        draw_poly = ImageDraw.Draw(mask).polygon
        verts, faces = self.model["vertices"], self.model["faces"]
        floor = math.floor
        s = self.face_start[mi_]
        if getattr(verts, "is_compact", False):
            pnu = verts.pnu
            for t in range(s, s + mat["faces"] - 2, 3):
                o0 = faces[t] * 8
                o1 = faces[t + 1] * 8
                o2 = faces[t + 2] * 8
                u0, v0 = pnu[o0 + 6], pnu[o0 + 7]
                u1, v1 = pnu[o1 + 6], pnu[o1 + 7]
                u2, v2 = pnu[o2 + 6], pnu[o2 + 7]
                ou = floor(u0 if (u0 <= u1 and u0 <= u2) else (u1 if u1 <= u2 else u2))
                ov = floor(v0 if (v0 <= v1 and v0 <= v2) else (v1 if v1 <= v2 else v2))
                draw_poly((((u0 - ou) * w, (v0 - ov) * h),
                           ((u1 - ou) * w, (v1 - ov) * h),
                           ((u2 - ou) * w, (v2 - ov) * h)), fill=255)
        else:
            for t in range(s, s + mat["faces"] - 2, 3):
                u0, v0 = verts[faces[t]]["uv"]
                u1, v1 = verts[faces[t + 1]]["uv"]
                u2, v2 = verts[faces[t + 2]]["uv"]
                # 平铺（repeat）：整个三角形移到最小角所在的那一格
                ou = floor(u0 if (u0 <= u1 and u0 <= u2) else (u1 if u1 <= u2 else u2))
                ov = floor(v0 if (v0 <= v1 and v0 <= v2) else (v1 if v1 <= v2 else v2))
                draw_poly((((u0 - ou) * w, (v0 - ov) * h),
                           ((u1 - ou) * w, (v1 - ov) * h),
                           ((u2 - ou) * w, (v2 - ov) * h)), fill=255)
        hist = grid.histogram(mask=mask)
        st = (sum(hist), sum(hist[:250]), sum(hist[11:245]))
        # UV 全落在完全透明的地方：靠 UV 表情挪过去才显示的贴片（表情符号）、靠材质表情显示的部件，
        # 初始 UV 说明不了什么，按整张图
        return st if st[0] - st[1] + st[2] > 0 else whole

    @staticmethod
    def _see_through(st):
        return bool(st and st[0] and st[1] >= st[0] * 0.001)

    def alpha_mode(self, mi_, mat):
        """OPAQUE / MASK / BLEND。

        以前只看漫反射 alpha，贴图自带透明通道（头发高光层、瞳孔、
        镂空裙摆）的材质全被写成 OPAQUE，透明区域画成实心——
        实测头发被一层黑色盖住、眼睛一片黑。现在还看贴图的 alpha 分布：
          * 半透明像素占可见像素的比例低（只有抗锯齿边缘）→ MASK（裁剪，
            不需要排序，Unity 里最稳）
          * 比例高（柔和的叠加层、薄纱）→ BLEND
        材质表情会把它隐藏（alpha → 0）的不透明材质用 MASK，才能真的隐藏。
        """
        da = mat["diffuse"][3]
        morph_reveal = da <= 0.001 and self.morph_max_alpha.get(mi_, 0.0) > 0.5
        if 0.98 <= da < 0.999:
            skin_name = (mat.get("name") or "") + " " + (mat.get("name_en") or "")
            morph_alpha = self.morph_min_alpha.get(mi_, 1.0)
            if ((morph_alpha <= 0.001 or morph_alpha >= da - 1e-6)
                    and _SKIN_MAT_RE.search(skin_name)
                    and not _SKIN_TRANS_EXCL_RE.search(skin_name)):
                st = self.used_alpha(mi_, mat)
                if self._see_through(self.tex_alpha.get(mat["tex"])) and not self._see_through(st):
                    self.alpha_by_uv += 1
                # 近不透明皮肤（如 0.99）常仅用于 MMD 绘制排序；在 VRM 走 BLEND 会关深度写引发穿帮。
                # 贴图已加载且无透明像素、且无半透明过渡材质表情时转为 OPAQUE（有隐藏表情则 MASK）
                if mat["tex"] in self.tex_alpha and (st is None or (st[0] > 0 and st[1] == 0)):
                    return "MASK" if morph_alpha <= 0.001 else "OPAQUE"
            return "BLEND"
        if da < 0.999 and not morph_reveal:
            return "BLEND"
        st = self.used_alpha(mi_, mat)
        if self._see_through(self.tex_alpha.get(mat["tex"])) and not self._see_through(st):
            self.alpha_by_uv += 1
        if morph_reveal:
            # 默认隐藏、靠材质表情显示的部件（FBX 的替换网格：另一种手势 / 张嘴的头）：
            # 用 MASK，显示出来时就是普通的不透明材质，不用 BLEND 的排序
            if self._see_through(st) and st[2] >= (st[0] - st[1] + st[2]) * 0.3:
                return "BLEND"
            return "MASK"
        if self._see_through(st):
            n, trans, mid = st
            visible = n - trans + mid
            if visible <= 0 or mid >= visible * 0.3:
                return "BLEND"
            return "MASK"
        if self.morph_min_alpha.get(mi_, 1.0) < 0.5:
            return "MASK"
        return "OPAQUE"

    def _match_override(self, mat):
        """按顺序匹配 materials.overrides，合并命中的逐材质覆写字段。"""
        if not self.mat_overrides:
            return {}
        n1 = mat.get("name") or ""
        n2 = mat.get("name_en") or ""
        merged = {}
        for ov in self.mat_overrides:
            pat = ov["match"]
            if not (pat.search(n1) or pat.search(n2)):
                continue
            excl = ov.get("exclude")
            if excl is not None and (excl.search(n1) or excl.search(n2)):
                continue
            for k, v in ov.items():
                if k not in ("match", "exclude"):
                    merged[k] = v
        return merged

    def make(self, mi_, mat):
        """生成一个 glTF 材质，返回它在 self.materials 里的序号。"""
        ov = self._match_override(mat)
        ti = self.resolve_tex(mat["tex"])
        # 亮部 / 阴影色和明暗交界按 PMX 的 toon 渐变换算（MMD 的暗部和自阴影都取
        # toon 最下端的颜色）。以前一律「阴影 = 亮部 × 0.8」：灰色的阴影叠在浅色皮肤上
        # 几乎看不出来，星铁、鸣潮的脸又白又平；原生 VRoid 皮肤的阴影是粉色的
        diff, shade, shift, toony = self.lit_shade(mat, _mmd_color(mat["diffuse"], mat["ambient"]))
        if "shade_scale" in ov:
            s = ov["shade_scale"]
            shade = [min(1.0, max(0.0, diff[k] * s)) for k in range(3)]
        if "shade_shift" in ov:
            shift = ov["shade_shift"]
        if "shade_toony" in ov:
            toony = ov["shade_toony"]
        mode = ov["alpha_mode"] if "alpha_mode" in ov else self.alpha_mode(mi_, mat)
        if mode == "OPAQUE":
            diff[3] = 1.0
        if "double_sided" in ov:
            double = ov["double_sided"]
            self._double_overridden.add(mi_)
        else:
            double = bool(mat["flag"] & 0x01) or (self.force_double_sided and mi_ not in self.keep_one_sided)
        # 加算球面贴图（sph_mode 2）≈ MToon 的 matcap（同样是加算）；
        # 乘算（1）没有对应项，跳过
        si = -1
        if mat["sph_mode"] == 2:
            si = self.resolve_tex(mat["sph"])
        elif mat["sph_mode"] == 1 and self._has_tex_path(mat["sph"]):
            self.sph_skipped += 1
        rq = 0
        if mode == "BLEND":         # 半透明按 PMX 材质顺序排绘制顺序
            rq = min(9, self.blend_rank)
            self.blend_rank += 1
        authored_edge = bool(mat["flag"] & 0x10)
        if "outline_width_mm" in ov:
            edge_mm = ov["outline_width_mm"]
        elif self.outline_width_mm is not None:
            edge_mm = self.outline_width_mm
        else:
            edge_mm = mat["edge_size"]
        if "outline" in ov:
            if ov["outline"]:
                if edge_mm <= 0.0 and "outline_width_mm" not in ov and self.outline_width_mm is None:
                    edge_mm = 1.0
                edge = edge_mm > 0.0
            else:
                edge = False
        else:
            edge = (self.outline and authored_edge and edge_mm > 0.0
                    and mi_ not in self.keep_one_sided
                    and not (self.outline_skip_transparent and mode != "OPAQUE")
                    and not (_is_inner_mouth(mat) and not authored_edge))
        edge_color = ov["outline_color"] if "outline_color" in ov else mat["edge_color"][:3]
        # 材质名在模型内唯一：有的程序按材质名找材质，
        # PMX 允许重名，重名时只会找到第一个
        name = mat["name"] or ("mat%d" % mi_)
        used = {m["name"] for m in self.materials}
        k = 2
        while name in used:
            name = "%s_%d" % (mat["name"] or ("mat%d" % mi_), k)
            k += 1
        gmat = {
            "name": name,
            "pbrMetallicRoughness": {
                "baseColorFactor": _lin_rgb(diff),
                "metallicFactor": 0.0,
                "roughnessFactor": 0.9,
            },
            "doubleSided": double,
            "emissiveFactor": [0.0, 0.0, 0.0],
            "alphaMode": mode,
        }
        if mode == "MASK":
            gmat["alphaCutoff"] = 0.5
        if ti >= 0:
            gmat["pbrMetallicRoughness"]["baseColorTexture"] = {"index": ti}

        if self.is1:
            mt = {
                "specVersion": "1.0",
                "transparentWithZWrite": False,
                "renderQueueOffsetNumber": rq,
                "shadeColorFactor": _lin_rgb(shade),
                "shadingShiftFactor": round(shift, 4),
                "shadingToonyFactor": round(toony, 4),
                "giEqualizationFactor": 0.9,
                "matcapFactor": [1.0, 1.0, 1.0] if si >= 0 else [0.0, 0.0, 0.0],
                "parametricRimColorFactor": [0.0, 0.0, 0.0],
                "parametricRimFresnelPowerFactor": 5.0,
                "parametricRimLiftFactor": 0.0,
                "rimLightingMixFactor": 1.0,
                "outlineWidthMode": "worldCoordinates" if edge else "none",
                "outlineWidthFactor": (edge_mm * 0.001) if edge else 0.0,
                "outlineColorFactor": _lin_rgb(edge_color),
                "outlineLightingMixFactor": 1.0,
            }
            if ti >= 0:
                mt["shadeMultiplyTexture"] = {"index": ti}
            if si >= 0:
                mt["matcapTexture"] = {"index": si}
            gmat["extensions"] = {"VRMC_materials_mtoon": mt}
        else:
            blend = mode == "BLEND"
            mask = mode == "MASK"
            tex_props = {}
            if ti >= 0:
                tex_props["_MainTex"] = ti
                tex_props["_ShadeTexture"] = ti   # 以前没写，暗部只剩一块纯色
            if si >= 0:
                tex_props["_SphereAdd"] = si
            self.props_0x.append({
                "name": gmat["name"],
                "shader": "VRM/MToon",
                "renderQueue": (3000 + rq) if blend else (2450 if mask else 2000),
                "floatProperties": {
                    "_Cutoff": 0.5, "_BumpScale": 1.0,
                    # 0.x：smoothstep(shift, shift + 1 − toony, N·L)，换算成同样的交界和宽度
                    "_ReceiveShadowRate": 1.0,
                    "_ShadeShift": round(max(-1.0, min(1.0, -shift - (1.0 - toony))), 4),
                    "_ShadeToony": round(max(0.0, 2.0 * toony - 1.0), 4),
                    "_LightColorAttenuation": 0.0,
                    "_IndirectLightIntensity": 0.1, "_RimLightingMix": 0.0,
                    "_RimFresnelPower": 1.0, "_RimLift": 0.0,
                    # 0.x 世界坐标模式的线宽单位是厘米
                    "_OutlineWidth": (edge_mm * 0.1) if edge else 0.0,
                    "_OutlineScaledMaxDistance": 1.0,
                    "_OutlineLightingMix": 1.0, "_UvAnimScrollX": 0.0,
                    "_UvAnimScrollY": 0.0, "_UvAnimRotation": 0.0,
                    "_MToonVersion": 38.0, "_DebugMode": 0.0,
                    "_BlendMode": 2.0 if blend else (1.0 if mask else 0.0),
                    "_OutlineWidthMode": 1.0 if edge else 0.0,
                    "_OutlineColorMode": 0.0,
                    # Unity CullMode：0 Off / 1 Front / 2 Back。以前单面写成 1，
                    # 剔除的是正面
                    "_CullMode": 0.0 if double else 2.0,
                    "_OutlineCullMode": 1.0,
                    # 半透明：SrcAlpha / OneMinusSrcAlpha、不写深度。
                    # 以前透明材质也写 1/0/ZWrite=1，等于不透明
                    "_SrcBlend": 5.0 if blend else 1.0,
                    "_DstBlend": 10.0 if blend else 0.0,
                    "_ZWrite": 0.0 if blend else 1.0,
                    "_AlphaToMask": 0.0,
                },
                "vectorProperties": {
                    "_Color": [diff[0], diff[1], diff[2], diff[3]],
                    "_ShadeColor": shade + [1.0],
                    "_EmissionColor": [0.0, 0.0, 0.0, 1.0],
                    "_OutlineColor": list(edge_color[:3]) + [1.0],
                    "_RimColor": [0.0, 0.0, 0.0, 1.0],
                },
                "textureProperties": tex_props,
                "keywordMap": {"_NORMALMAP": False, "_ALPHATEST_ON": mask,
                               "_ALPHABLEND_ON": blend,
                               "_ALPHAPREMULTIPLY_ON": False,
                               "MTOON_OUTLINE_WIDTH_WORLD": edge,
                               "MTOON_OUTLINE_COLOR_FIXED": edge},
                "tagMap": {"RenderType": ("Transparent" if blend else
                                          "TransparentCutout" if mask
                                          else "Opaque")},
            })
        self.materials.append(gmat)
        gi = len(self.materials) - 1
        if mode == "BLEND":
            self.blend_mats[mi_] = gi
        return gi

    def finalize(self):
        """所有材质建完后收尾：检测自带内外双层表面的双面 BLEND 材质并关闭双面，避免内层盖住外层。"""
        targets = [mi for mi, gi in self.blend_mats.items()
                   if self.materials[gi]["doubleSided"] and mi not in self._double_overridden]
        if targets:
            self.double_walled = double_walled_blend(self.model, targets, pool=set(self.blend_mats), scale=self.scale)
            for mi in self.double_walled:
                gi = self.blend_mats[mi]
                self.materials[gi]["doubleSided"] = False
                if not self.is1 and gi < len(self.props_0x):
                    self.props_0x[gi]["floatProperties"]["_CullMode"] = 2.0
        self._pre.clear()
        self._toon_pre.clear()
        self.tex_grid.clear()

    def log_summary(self, log):
        modes = [m["alphaMode"] for m in self.materials]
        log("材质透明模式：不透明 %d · 裁剪（MASK）%d · 半透明（BLEND）%d"
            % (modes.count("OPAQUE"), modes.count("MASK"), modes.count("BLEND")))
        if self.alpha_by_uv:
            log("材质：%d 个材质的贴图有透明部分，但模型只用到不透明的区域，按不透明处理" % self.alpha_by_uv)
        if self.is1:
            nmc = sum(1 for m in self.materials if "matcapTexture" in
                      m["extensions"]["VRMC_materials_mtoon"])
        else:
            nmc = sum(1 for p in self.props_0x if "_SphereAdd" in p["textureProperties"])
        if nmc:
            log("材质：%d 个加算球面贴图转为 MToon 的 matcap" % nmc)
        if self.tex_opt is not None:
            if not self.tex_opt.active and (self.tex_opt.max_size or self.tex_opt.jpeg):
                log("贴图：未安装 Pillow，缩小贴图和 JPEG 存储未生效", "warn")
            elif self.tex_opt.summary():
                log(self.tex_opt.summary())
        if self.sph_skipped:
            log("材质：%d 个材质的乘算球面贴图（.sph）在 MToon 中没有对应项，已忽略"
                % self.sph_skipped, "warn")
        if self.keep_one_sided:
            names = [self.model["materials"][i]["name"] for i in sorted(self.keep_one_sided)]
            log("材质：%d 个材质是描边外壳或内侧面（%s），「所有材质双面」时仍保持单面，否则会盖住模型或重叠闪烁"
                % (len(names), "、".join(names[:6]) + ("…" if len(names) > 6 else "")))
        if self.double_walled:
            names = [self.model["materials"][i]["name"] for i in sorted(self.double_walled)]
            log("材质：%d 个半透明材质自带内外双层表面（%s），已关闭双面渲染，避免内层盖住外层"
                % (len(names), "、".join(names[:6]) + ("…" if len(names) > 6 else "")))
        if self.dead_mats:
            names = [self.model["materials"][i]["name"] or ("mat%d" % i) for i in sorted(self.dead_mats)]
            log("材质：跳过 %d 个不可见的隐藏材质（%s）（初始透明且无表情控制）"
                % (len(names), "、".join(names[:6]) + ("…" if len(names) > 6 else "")))

        def names(rels):
            rels = sorted(rels)
            return "、".join(r.replace("\\", "/").rsplit("/", 1)[-1] for r in rels[:6]) + ("…" if len(rels) > 6 else "")
        if self.tex_moved:
            log("贴图：%d 张不在模型记录的位置，已按文件名在模型文件夹里找到（%s）" % (len(self.tex_moved), names(self.tex_moved)))
        if self.tex_missing:
            log("贴图：%d 张找不到（%s），用到它们的材质只有底色。贴图要和模型放在一起：请加入整个文件夹或压缩包"
                % (len(self.tex_missing), names(self.tex_missing)), "warn")
        if self.tex_bad:
            log("贴图：%d 张读取失败（%s），用到它们的材质只有底色" % (len(self.tex_bad), names(self.tex_bad)), "warn")
