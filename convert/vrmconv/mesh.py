# -*- coding: utf-8 -*-
"""网格：顶点权重整理、按材质切成 glTF primitive、写 accessor、按表情分成几个网格。"""
import array
import heapq
import math
import re
import struct
import sys

from formats import vrmio

_PACK2F = struct.Struct("<2f").pack_into
_PACK3F = struct.Struct("<3f").pack_into
_PACK4F = struct.Struct("<4f").pack_into
_PACK4H = struct.Struct("<4H").pack_into
_UNPACK8F = struct.Struct("<8f").unpack_from
_COMPACT_PRIM_OK = (sys.byteorder == "little"
                    and array.array("f").itemsize == 4
                    and array.array("H").itemsize == 2
                    and array.array("I").itemsize == 4)


def _weights_of(v, nb, alias):
    """一个顶点的 [(PMX 骨, 权重)]（见 vertex_weights）。"""
    wt = v["wtype"]
    wb_raw = v["wbones"]
    if wt == 0:
        if wb_raw and 0 <= wb_raw[0] < nb:
            b0 = wb_raw[0]
        else:
            b0 = 0
            for x in wb_raw:
                if 0 <= x < nb:
                    b0 = x
                    break
        if alias:
            b0 = alias.get(b0, b0)
        return [(b0, 1.0)]
    if wt == 1 or wt == 3:                 # BDEF2 / SDEF（SDEF 退化成线性混合）
        # 和下面的通用算法结果完全相同，只是不建字典、不排序（顶点大多是这种）
        if len(wb_raw) >= 2 and 0 <= wb_raw[0] < nb and 0 <= wb_raw[1] < nb:
            a, b = wb_raw[0], wb_raw[1]
        else:
            bs = [x for x in wb_raw if 0 <= x < nb]
            if not bs:
                a = b = 0
            else:
                a = bs[0]
                b = bs[1] if len(bs) > 1 else a
        if alias:
            a = alias.get(a, a)
            b = alias.get(b, b)
        ww = v["wweights"]
        w0 = ww[0] if ww else 1.0
        wa = w0 if w0 > 0.0 else 0.0
        wb = 1.0 - w0
        if wb <= 0.0:
            wb = 0.0
        if a == b:
            return [(a, 1.0)]
        if wb > wa:
            a, b, wa, wb = b, a, wb, wa
        tot = wa + wb
        if tot <= 1e-9:
            return [(a, 1.0)]
        return [(a, wa / tot), (b, wb / tot)]
    # BDEF4 / QDEF
    ww = v["wweights"]
    if (len(wb_raw) >= 4 and len(ww) >= 4
            and 0 <= wb_raw[0] < nb and 0 <= wb_raw[1] < nb
            and 0 <= wb_raw[2] < nb and 0 <= wb_raw[3] < nb):
        b0, b1, b2, b3 = wb_raw[0], wb_raw[1], wb_raw[2], wb_raw[3]
        w0, w1, w2, w3 = ww[0], ww[1], ww[2], ww[3]
        if sum((w0, w1, w2, w3)) <= 1e-9:
            if alias:
                b0 = alias.get(b0, b0)
            return [(b0, 1.0)]
        if alias:
            ag = alias.get
            b0 = ag(b0, b0)
            b1 = ag(b1, b1)
            b2 = ag(b2, b2)
            b3 = ag(b3, b3)
        if w0 <= 0.0:
            w0 = 0.0
        if w1 <= 0.0:
            w1 = 0.0
        if w2 <= 0.0:
            w2 = 0.0
        if w3 <= 0.0:
            w3 = 0.0
        if b0 != b1 and b0 != b2 and b0 != b3 and b1 != b2 and b1 != b3 and b2 != b3:
            # 稳定 4 元素降序插入排序（用 sum(tuple) 保持与 Python 3.12 sum() 逐比特一致）
            if w1 > w0:
                b0, w0, b1, w1 = b1, w1, b0, w0
            if w2 > w1:
                b1, w1, b2, w2 = b2, w2, b1, w1
                if w1 > w0:
                    b0, w0, b1, w1 = b1, w1, b0, w0
            if w3 > w2:
                b2, w2, b3, w3 = b3, w3, b2, w2
                if w2 > w1:
                    b1, w1, b2, w2 = b2, w2, b1, w1
                    if w1 > w0:
                        b0, w0, b1, w1 = b1, w1, b0, w0
            tot = sum((w0, w1, w2, w3))
            if tot <= 1e-9:
                return [(b0, 1.0)]
            return [(b0, w0 / tot), (b1, w1 / tot), (b2, w2 / tot), (b3, w3 / tot)]
        acc = {b0: w0}
        acc[b1] = acc.get(b1, 0.0) + w1
        acc[b2] = acc.get(b2, 0.0) + w2
        acc[b3] = acc.get(b3, 0.0) + w3
        nacc = len(acc)
        if nacc == 1:
            return [(b0, 1.0)]
        if nacc == 2:
            (ka, va), (kb, vb) = acc.items()
            if vb > va:
                ka, va, kb, vb = kb, vb, ka, va
            tot = va + vb
            return [(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot)]
        (ka, va), (kb, vb), (kc, vc) = acc.items()
        if vb > va:
            ka, va, kb, vb = kb, vb, ka, va
        if vc > vb:
            kb, vb, kc, vc = kc, vc, kb, vb
            if vb > va:
                ka, va, kb, vb = kb, vb, ka, va
        tot = sum((va, vb, vc))
        return [(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot), (kc, vc / tot)]
    else:
        bs = [x for x in wb_raw if 0 <= x < nb]
        if not bs:
            bs = [0]
        ws = list(ww) + [0.0] * 4
        nbs = len(bs)
        wl = [(bs[k] if k < nbs else bs[0], ws[k]) for k in range(4)]
        if wl[0][1] + wl[1][1] + wl[2][1] + wl[3][1] <= 1e-9:
            wl = [(bs[0], 1.0)]
        acc = {}
        if alias:
            ag = alias.get
            for b_, w in wl:
                b_ = ag(b_, b_)
                acc[b_] = acc.get(b_, 0.0) + (w if w > 0.0 else 0.0)
        else:
            for b_, w in wl:
                acc[b_] = acc.get(b_, 0.0) + (w if w > 0.0 else 0.0)
        b0 = bs[0]
    wl = sorted(acc.items(), key=lambda x: -x[1])[:4]
    tot = sum(w for _, w in wl)
    if tot <= 1e-9:
        return [(wl[0][0] if wl else b0, 1.0)]
    return [(b_, w / tot) for b_, w in wl]


def _weights_of_compact(wt, wb, ww, o4, nb, alias):
    """VertexTable 单顶点 [(PMX 骨, 权重)]，与 _weights_of 语义逐比特等价。"""
    if wt == 0:
        b0 = wb[o4]
        if not (0 <= b0 < nb):
            b0 = 0
        if alias:
            b0 = alias.get(b0, b0)
        return [(b0, 1.0)]
    if wt == 1 or wt == 3:
        b0, b1 = wb[o4], wb[o4 + 1]
        if 0 <= b0 < nb and 0 <= b1 < nb:
            a, b = b0, b1
        elif 0 <= b0 < nb:
            a = b = b0
        elif 0 <= b1 < nb:
            a = b = b1
        else:
            a = b = 0
        if alias:
            a = alias.get(a, a)
            b = alias.get(b, b)
        w0 = ww[o4]
        wa = w0 if w0 > 0.0 else 0.0
        wb_ = 1.0 - w0
        if wb_ <= 0.0:
            wb_ = 0.0
        if a == b:
            return [(a, 1.0)]
        if wb_ > wa:
            a, b, wa, wb_ = b, a, wb_, wa
        tot = wa + wb_
        if tot <= 1e-9:
            return [(a, 1.0)]
        return [(a, wa / tot), (b, wb_ / tot)]
    if wt == 2 or wt == 4:
        b0, b1, b2, b3 = wb[o4], wb[o4 + 1], wb[o4 + 2], wb[o4 + 3]
        w0, w1, w2, w3 = ww[o4], ww[o4 + 1], ww[o4 + 2], ww[o4 + 3]
        if 0 <= b0 < nb and 0 <= b1 < nb and 0 <= b2 < nb and 0 <= b3 < nb:
            if sum((w0, w1, w2, w3)) <= 1e-9:
                if alias:
                    b0 = alias.get(b0, b0)
                return [(b0, 1.0)]
            if alias:
                ag = alias.get
                b0 = ag(b0, b0)
                b1 = ag(b1, b1)
                b2 = ag(b2, b2)
                b3 = ag(b3, b3)
            if w0 <= 0.0:
                w0 = 0.0
            if w1 <= 0.0:
                w1 = 0.0
            if w2 <= 0.0:
                w2 = 0.0
            if w3 <= 0.0:
                w3 = 0.0
            if b0 != b1 and b0 != b2 and b0 != b3 and b1 != b2 and b1 != b3 and b2 != b3:
                if w1 > w0:
                    b0, w0, b1, w1 = b1, w1, b0, w0
                if w2 > w1:
                    b1, w1, b2, w2 = b2, w2, b1, w1
                    if w1 > w0:
                        b0, w0, b1, w1 = b1, w1, b0, w0
                if w3 > w2:
                    b2, w2, b3, w3 = b3, w3, b2, w2
                    if w2 > w1:
                        b1, w1, b2, w2 = b2, w2, b1, w1
                        if w1 > w0:
                            b0, w0, b1, w1 = b1, w1, b0, w0
                tot = sum((w0, w1, w2, w3))
                if tot <= 1e-9:
                    return [(b0, 1.0)]
                return [(b0, w0 / tot), (b1, w1 / tot), (b2, w2 / tot), (b3, w3 / tot)]
            acc = {b0: w0}
            acc[b1] = acc.get(b1, 0.0) + w1
            acc[b2] = acc.get(b2, 0.0) + w2
            acc[b3] = acc.get(b3, 0.0) + w3
            nacc = len(acc)
            if nacc == 1:
                return [(b0, 1.0)]
            if nacc == 2:
                (ka, va), (kb, vb) = acc.items()
                if vb > va:
                    ka, va, kb, vb = kb, vb, ka, va
                tot = va + vb
                return [(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot)]
            (ka, va), (kb, vb), (kc, vc) = acc.items()
            if vb > va:
                ka, va, kb, vb = kb, vb, ka, va
            if vc > vb:
                kb, vb, kc, vc = kc, vc, kb, vb
                if vb > va:
                    ka, va, kb, vb = kb, vb, ka, va
            tot = sum((va, vb, vc))
            return [(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot), (kc, vc / tot)]
        bs = [x for x in (b0, b1, b2, b3) if 0 <= x < nb]
        if not bs:
            bs = [0]
        nbs = len(bs)
        wl = [(bs[0], w0), (bs[1] if 1 < nbs else bs[0], w1),
              (bs[2] if 2 < nbs else bs[0], w2), (bs[3] if 3 < nbs else bs[0], w3)]
        if w0 + w1 + w2 + w3 <= 1e-9:
            wl = [(bs[0], 1.0)]
        acc = {}
        if alias:
            ag = alias.get
            for b_, w in wl:
                b_ = ag(b_, b_)
                acc[b_] = acc.get(b_, 0.0) + (w if w > 0.0 else 0.0)
        else:
            for b_, w in wl:
                acc[b_] = acc.get(b_, 0.0) + (w if w > 0.0 else 0.0)
        wl = sorted(acc.items(), key=lambda x: -x[1])[:4]
        tot = sum(w for _, w in wl)
        if tot <= 1e-9:
            return [(wl[0][0] if wl else bs[0], 1.0)]
        return [(b_, w / tot) for b_, w in wl]
    # 未知 wtype（legacy 读为 wbones=[b0], wweights=[] → 归一化为 [(b0, 1.0)]）
    b0 = wb[o4]
    if not (0 <= b0 < nb):
        b0 = 0
    if alias:
        b0 = alias.get(b0, b0)
    return [(b0, 1.0)]


def vertex_weights(verts, nb, alias, base=None):
    """逐顶点 [(PMX 骨, 权重)]：已归一、已按付与别名合并、最多 4 个。

    base：同一批顶点不带别名（alias={}）的结果。给了就只重算挂在别名骨上的顶点——网格要带别名的、
    骨骼表情烘焙要不带的，两份不用各从头算一遍。
    """
    if not nb:
        return [[(0, 1.0)] for _ in range(len(verts))]
    if getattr(verts, "is_compact", False):
        nvert = verts.count
        wtype = verts.wtype
        wb = verts.wbones
        ww = verts.wweights
        if base is not None and 0 not in alias:
            if not alias:
                return base
            out = list(base)
            for i in range(nvert):
                wt = wtype[i]
                o4 = i * 4
                if wt == 2 or wt == 4:
                    hit = (wb[o4] in alias or wb[o4 + 1] in alias
                           or wb[o4 + 2] in alias or wb[o4 + 3] in alias)
                elif wt == 1 or wt == 3:
                    hit = wb[o4] in alias or wb[o4 + 1] in alias
                else:
                    hit = wb[o4] in alias
                if hit:
                    out[i] = _weights_of_compact(wt, wb, ww, o4, nb, alias)
            return out
        if not alias:
            out = []
            app = out.append
            fsum = sum
            for i in range(nvert):
                wt = wtype[i]
                o4 = i * 4
                if wt == 2 or wt == 4:
                    b0, b1, b2, b3 = wb[o4], wb[o4 + 1], wb[o4 + 2], wb[o4 + 3]
                    if 0 <= b0 < nb and 0 <= b1 < nb and 0 <= b2 < nb and 0 <= b3 < nb:
                        w0, w1, w2, w3 = ww[o4], ww[o4 + 1], ww[o4 + 2], ww[o4 + 3]
                        if fsum((w0, w1, w2, w3)) <= 1e-9:
                            app([(b0, 1.0)])
                            continue
                        if w0 <= 0.0:
                            w0 = 0.0
                        if w1 <= 0.0:
                            w1 = 0.0
                        if w2 <= 0.0:
                            w2 = 0.0
                        if w3 <= 0.0:
                            w3 = 0.0
                        if b0 != b1 and b0 != b2 and b0 != b3 and b1 != b2 and b1 != b3 and b2 != b3:
                            if w1 > w0:
                                b0, w0, b1, w1 = b1, w1, b0, w0
                            if w2 > w1:
                                b1, w1, b2, w2 = b2, w2, b1, w1
                                if w1 > w0:
                                    b0, w0, b1, w1 = b1, w1, b0, w0
                            if w3 > w2:
                                b2, w2, b3, w3 = b3, w3, b2, w2
                                if w2 > w1:
                                    b1, w1, b2, w2 = b2, w2, b1, w1
                                    if w1 > w0:
                                        b0, w0, b1, w1 = b1, w1, b0, w0
                            tot = fsum((w0, w1, w2, w3))
                            if tot <= 1e-9:
                                app([(b0, 1.0)])
                            else:
                                app([(b0, w0 / tot), (b1, w1 / tot), (b2, w2 / tot), (b3, w3 / tot)])
                        else:
                            acc = {b0: w0}
                            acc[b1] = acc.get(b1, 0.0) + w1
                            acc[b2] = acc.get(b2, 0.0) + w2
                            acc[b3] = acc.get(b3, 0.0) + w3
                            nacc = len(acc)
                            if nacc == 1:
                                app([(b0, 1.0)])
                            elif nacc == 2:
                                (ka, va), (kb, vb) = acc.items()
                                if vb > va:
                                    ka, va, kb, vb = kb, vb, ka, va
                                tot = va + vb
                                app([(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot)])
                            else:
                                (ka, va), (kb, vb), (kc, vc) = acc.items()
                                if vb > va:
                                    ka, va, kb, vb = kb, vb, ka, va
                                if vc > vb:
                                    kb, vb, kc, vc = kc, vc, kb, vb
                                    if vb > va:
                                        ka, va, kb, vb = kb, vb, ka, va
                                tot = fsum((va, vb, vc))
                                app([(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot), (kc, vc / tot)])
                    else:
                        app(_weights_of_compact(wt, wb, ww, o4, nb, alias))
                elif wt == 1 or wt == 3:
                    a, b = wb[o4], wb[o4 + 1]
                    if 0 <= a < nb and 0 <= b < nb:
                        w0 = ww[o4]
                        wa = w0 if w0 > 0.0 else 0.0
                        wb_ = 1.0 - w0
                        if wb_ <= 0.0:
                            wb_ = 0.0
                        if a == b:
                            app([(a, 1.0)])
                        else:
                            if wb_ > wa:
                                a, b, wa, wb_ = b, a, wb_, wa
                            tot = wa + wb_
                            if tot <= 1e-9:
                                app([(a, 1.0)])
                            else:
                                app([(a, wa / tot), (b, wb_ / tot)])
                    else:
                        app(_weights_of_compact(wt, wb, ww, o4, nb, alias))
                elif wt == 0:
                    b0 = wb[o4]
                    app([(b0 if 0 <= b0 < nb else 0, 1.0)])
                else:
                    app(_weights_of_compact(wt, wb, ww, o4, nb, alias))
            return out
        return [_weights_of_compact(wtype[i], wb, ww, i * 4, nb, alias) for i in range(nvert)]
    if base is not None and 0 not in alias:          # 没有有效骨的顶点算到骨 0 上
        if not alias:
            return base
        out = list(base)
        for i, v in enumerate(verts):
            for b in v["wbones"]:
                if b in alias:
                    out[i] = _weights_of(v, nb, alias)
                    break
        return out
    if not alias:
        out = []
        app = out.append
        fsum = sum
        for v in verts:
            wt = v["wtype"]
            wb_raw = v["wbones"]
            if wt == 2 or wt == 4:
                ww = v["wweights"]
                if (len(wb_raw) >= 4 and len(ww) >= 4
                        and 0 <= wb_raw[0] < nb and 0 <= wb_raw[1] < nb
                        and 0 <= wb_raw[2] < nb and 0 <= wb_raw[3] < nb):
                    b0, b1, b2, b3 = wb_raw[0], wb_raw[1], wb_raw[2], wb_raw[3]
                    w0, w1, w2, w3 = ww[0], ww[1], ww[2], ww[3]
                    if fsum((w0, w1, w2, w3)) <= 1e-9:
                        app([(b0, 1.0)])
                        continue
                    if w0 <= 0.0:
                        w0 = 0.0
                    if w1 <= 0.0:
                        w1 = 0.0
                    if w2 <= 0.0:
                        w2 = 0.0
                    if w3 <= 0.0:
                        w3 = 0.0
                    if b0 != b1 and b0 != b2 and b0 != b3 and b1 != b2 and b1 != b3 and b2 != b3:
                        if w1 > w0:
                            b0, w0, b1, w1 = b1, w1, b0, w0
                        if w2 > w1:
                            b1, w1, b2, w2 = b2, w2, b1, w1
                            if w1 > w0:
                                b0, w0, b1, w1 = b1, w1, b0, w0
                        if w3 > w2:
                            b2, w2, b3, w3 = b3, w3, b2, w2
                            if w2 > w1:
                                b1, w1, b2, w2 = b2, w2, b1, w1
                                if w1 > w0:
                                    b0, w0, b1, w1 = b1, w1, b0, w0
                        tot = fsum((w0, w1, w2, w3))
                        if tot <= 1e-9:
                            app([(b0, 1.0)])
                        else:
                            app([(b0, w0 / tot), (b1, w1 / tot), (b2, w2 / tot), (b3, w3 / tot)])
                    else:
                        acc = {b0: w0}
                        acc[b1] = acc.get(b1, 0.0) + w1
                        acc[b2] = acc.get(b2, 0.0) + w2
                        acc[b3] = acc.get(b3, 0.0) + w3
                        nacc = len(acc)
                        if nacc == 1:
                            app([(b0, 1.0)])
                        elif nacc == 2:
                            (ka, va), (kb, vb) = acc.items()
                            if vb > va:
                                ka, va, kb, vb = kb, vb, ka, va
                            tot = va + vb
                            app([(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot)])
                        else:
                            (ka, va), (kb, vb), (kc, vc) = acc.items()
                            if vb > va:
                                ka, va, kb, vb = kb, vb, ka, va
                            if vc > vb:
                                kb, vb, kc, vc = kc, vc, kb, vb
                                if vb > va:
                                    ka, va, kb, vb = kb, vb, ka, va
                            tot = fsum((va, vb, vc))
                            app([(ka, 1.0)] if tot <= 1e-9 else [(ka, va / tot), (kb, vb / tot), (kc, vc / tot)])
                else:
                    app(_weights_of(v, nb, alias))
            elif wt == 1 or wt == 3:
                if len(wb_raw) >= 2 and 0 <= wb_raw[0] < nb and 0 <= wb_raw[1] < nb:
                    a, b = wb_raw[0], wb_raw[1]
                    ww = v["wweights"]
                    w0 = ww[0] if ww else 1.0
                    wa = w0 if w0 > 0.0 else 0.0
                    wb = 1.0 - w0
                    if wb <= 0.0:
                        wb = 0.0
                    if a == b:
                        app([(a, 1.0)])
                    else:
                        if wb > wa:
                            a, b, wa, wb = b, a, wb, wa
                        tot = wa + wb
                        if tot <= 1e-9:
                            app([(a, 1.0)])
                        else:
                            app([(a, wa / tot), (b, wb / tot)])
                else:
                    app(_weights_of(v, nb, alias))
            elif wt == 0:
                if wb_raw and 0 <= wb_raw[0] < nb:
                    app([(wb_raw[0], 1.0)])
                else:
                    app(_weights_of(v, nb, alias))
            else:
                app(_weights_of(v, nb, alias))
        return out
    return [_weights_of(v, nb, alias) for v in verts]


_FACE_MAT_RE = re.compile(
    r"(?:^|[^a-z])(?:face|brow|eyelash|eyelid)(?:[^a-z]|$)|顔|眉|まつげ|睫|脸|面部", re.I)
_HAIR_BONE_RE = re.compile(r"hair|髪|髮|发", re.I)


def repair_face_weights(model, bs, weights, log=None):
    """修复脸部材质上误绑到远端低位头发骨的顶点权重（归回 head）。

    仅针对同时满足以下条件的顶点：
      * 仅属于脸/眉/睫毛材质（不与头发或身体材质共享顶点）；
      * 静止 Y 坐标高于颈骨；
      * 绑在映射 head 的头发后代骨上，且该头发骨枢轴显著低于颈骨。
    保留眼/睫毛骨、正常发片和局部面部控制骨。兼容紧凑 VertexTable 与列表顶点。
    """
    bones = model["bones"]
    head, neck = bs.human_b.get("head"), bs.human_b.get("neck")
    if head is None or neck is None:
        return weights
    neck_y = bones[neck]["pos"][1]
    margin = max(math.dist(bones[head]["pos"], bones[neck]["pos"]) * 0.5, 1e-6)
    human_vals = set(bs.human_b.values())
    bad = set()
    nb = len(bones)
    for i, bone in enumerate(bones):
        if i in human_vals or i in bs.alias or bone["pos"][1] >= neck_y - margin:
            continue
        if not _HAIR_BONE_RE.search(bone.get("name") or ""):
            continue
        anc, seen = i, set()
        while 0 <= anc < nb and anc not in seen:
            if anc == head:
                bad.add(i)
                break
            seen.add(anc)
            anc = bs.parents[anc]
    if not bad:
        return weights
    faces = model["faces"]
    facial, other, offset = set(), set(), 0
    for mat in model["materials"]:
        ids = faces[offset:offset + mat["faces"]]
        offset += mat["faces"]
        name = (mat.get("name") or "") + " " + (mat.get("name_en") or "")
        (facial if _FACE_MAT_RE.search(name) else other).update(ids)
    candidates = facial - other
    if not candidates:
        return weights
    verts = model["vertices"]
    nvert = len(verts)
    compact = getattr(verts, "is_compact", False)
    pnu = verts.pnu if compact else None
    out = None
    changed = 0
    for i in candidates:
        if not (0 <= i < nvert):
            continue
        vy = pnu[i * 8 + 1] if compact else verts[i]["pos"][1]
        if vy < neck_y or not any(b in bad and w > 0.0 for b, w in weights[i]):
            continue
        if out is None:
            out = list(weights)
        merged = {}
        for b, w in weights[i]:
            dst = head if b in bad else b
            merged[dst] = merged.get(dst, 0.0) + w
        out[i] = sorted(merged.items(), key=lambda x: -x[1])
        changed += 1
    if changed and log:
        log("面部权重修复：%d 个顶点从远离面部的头发骨改为跟随头部" % changed)
    return out if out is not None else weights


LIMB_PART = {"Shoulder": "肩", "UpperArm": "上臂", "LowerArm": "前臂", "Hand": "手",
             "UpperLeg": "大腿", "LowerLeg": "小腿", "Foot": "脚", "Toes": "脚趾"}


def mirror_mismatches(verts, raw_weights, vweights, human, min_count=20):
    """左右对称位置的顶点绑在四肢的不同部位上（一边大腿、一边小腿之类）→
    [(顶点对数, 右侧骨, 右侧部位, 左侧骨, 左侧部位)]（骨是 PMX 索引，部位是 humanoid 骨位去掉 left / right）。

    多半是模型镜像权重时弄错了：在 MMD 里同样会变形（膝盖一弯，绑在大腿上的鞋子就被扯开），
    转换器不改模型，只在日志里提示。PMX 坐标里角色的左边是 +X。只算两边都主要（≥ 0.5）挂在
    四肢的 humanoid 骨上、而且各自几乎不挂对面那个部位（< 0.2）的顶点对，关节处正常的混合权重不算。
    """
    part = {}
    for s, b in human.items():
        for side in ("left", "right"):
            if s.startswith(side):
                part[b] = s[len(side):]
    if not part:
        return []
    part_get = part.get
    rnd = round

    # 先筛右侧四肢主权重顶点并记录查询键与包围盒，避免对 80% 非四肢顶点做 round()
    right_cands = []
    need_keys = set()
    xmin = ymin = zmin = 1e30
    xmax = ymax = zmax = -1e30
    v_compact = getattr(verts, "is_compact", False)
    if v_compact:
        pnu = verts.pnu
        nvert = verts.count
        for i in range(nvert):
            o = i * 8
            x = pnu[o]
            if x >= -1e-4:
                continue
            vw = vweights[i]
            n = len(vw)
            if n == 1:
                br, wr = vw[0]
            elif n == 2:
                br, wr = vw[0] if vw[0][1] >= vw[1][1] else vw[1]
            else:
                br, wr = vw[0]
                for tb, tw in vw[1:]:
                    if tw > wr:
                        br, wr = tb, tw
            if wr < 0.5:
                continue
            pr = part_get(br)
            if not pr:
                continue
            y, z = pnu[o + 1], pnu[o + 2]
            mx = -x
            if mx < xmin:
                xmin = mx
            if mx > xmax:
                xmax = mx
            if y < ymin:
                ymin = y
            if y > ymax:
                ymax = y
            if z < zmin:
                zmin = z
            if z > zmax:
                zmax = z
            k = (rnd(mx, 3), rnd(y, 3), rnd(z, 3))
            right_cands.append((i, pr, k))
            need_keys.add(k)
    else:
        for i, v in enumerate(verts):
            x, y, z = v["pos"]
            if x >= -1e-4:
                continue
            vw = vweights[i]
            n = len(vw)
            if n == 1:
                br, wr = vw[0]
            elif n == 2:
                br, wr = vw[0] if vw[0][1] >= vw[1][1] else vw[1]
            else:
                br, wr = vw[0]
                for tb, tw in vw[1:]:
                    if tw > wr:
                        br, wr = tb, tw
            if wr < 0.5:
                continue
            pr = part_get(br)
            if not pr:
                continue
            mx = -x
            if mx < xmin:
                xmin = mx
            if mx > xmax:
                xmax = mx
            if y < ymin:
                ymin = y
            if y > ymax:
                ymax = y
            if z < zmin:
                zmin = z
            if z > zmax:
                zmax = z
            k = (rnd(mx, 3), rnd(y, 3), rnd(z, 3))
            right_cands.append((i, pr, k))
            need_keys.add(k)
    if not right_cands:
        return []

    # 包围盒加 0.002 裕量后只索引命中 need_keys 的左侧顶点（保留与原逻辑一致的最后覆盖语义）
    xmin -= 0.002
    xmax += 0.002
    ymin -= 0.002
    ymax += 0.002
    zmin -= 0.002
    zmax += 0.002
    left = {}
    if v_compact:
        for j in range(nvert):
            o = j * 8
            x = pnu[o]
            if x <= 1e-4 or x < xmin or x > xmax:
                continue
            y = pnu[o + 1]
            if y < ymin or y > ymax:
                continue
            z = pnu[o + 2]
            if z < zmin or z > zmax:
                continue
            k = (rnd(x, 3), rnd(y, 3), rnd(z, 3))
            if k in need_keys:
                left[k] = j
    else:
        for j, v in enumerate(verts):
            x, y, z = v["pos"]
            if x <= 1e-4 or x < xmin or x > xmax or y < ymin or y > ymax or z < zmin or z > zmax:
                continue
            k = (rnd(x, 3), rnd(y, 3), rnd(z, 3))
            if k in need_keys:
                left[k] = j

    groups = {}
    left_get = left.get
    for i, pr, k in right_cands:
        j = left_get(k)
        if j is None:
            continue
        vwj = vweights[j]
        n = len(vwj)
        if n == 1:
            bl, wl = vwj[0]
        elif n == 2:
            bl, wl = vwj[0] if vwj[0][1] >= vwj[1][1] else vwj[1]
        else:
            bl, wl = vwj[0]
            for tb, tw in vwj[1:]:
                if tw > wl:
                    bl, wl = tb, tw
        if wl < 0.5:
            continue
        pl = part_get(bl)
        if not pl or pr == pl:
            continue
        # 检查两边是否几乎不挂对面部位（< 0.2）
        s_i = 0.0
        for b, w in vweights[i]:
            if part_get(b) == pl:
                s_i += w
        if s_i >= 0.2:
            continue
        s_j = 0.0
        for b, w in vwj:
            if part_get(b) == pr:
                s_j += w
        if s_j >= 0.2:
            continue
        rwi = raw_weights[i]
        nr = len(rwi)
        if nr == 1:
            rb = rwi[0][0]
        elif nr == 2:
            rb = rwi[0][0] if rwi[0][1] >= rwi[1][1] else rwi[1][0]
        else:
            rb, rw = rwi[0]
            for tb, tw in rwi[1:]:
                if tw > rw:
                    rb, rw = tb, tw
        rwj = raw_weights[j]
        nl = len(rwj)
        if nl == 1:
            lb = rwj[0][0]
        elif nl == 2:
            lb = rwj[0][0] if rwj[0][1] >= rwj[1][1] else rwj[1][0]
        else:
            lb, lw = rwj[0]
            for tb, tw in rwj[1:]:
                if tw > lw:
                    lb, lw = tb, tw
        gk = (rb, pr, lb, pl)
        groups[gk] = groups.get(gk, 0) + 1
    return sorted(((n,) + k for k, n in groups.items() if n >= min_count), reverse=True)


def build_primitives(model, xf, xf_dir, vpos, vnrm, vweights, reverse_winding, make_material,
                     skip_mats=None, joint_slot=None):
    """按 PMX 材质切网格。make_material(PMX 材质号, 材质) → glTF 材质号（只给有面的材质调用）。

    skip_mats：跳过导出的 PMX 材质序号集合（如初始 alpha=0 且无表情控制的死隐藏材质）。
    joint_slot：可选 {PMX 骨序号: skin.joints 位置}；传入时直接写入重映射后的 JOINTS_0，省去后续 remap_joints 遍历。
    返回 (prims, mat_gidx)：prims 每项含 local（PMX 顶点 → 本 primitive 顶点）、顶点数据、
    索引和 glTF 材质号；mat_gidx：PMX 材质号 → glTF 材质号（0 面或跳过的材质不在里面）。
    """
    verts = model["vertices"]
    faces = model["faces"]
    v_compact = getattr(verts, "is_compact", False)
    v_pnu = verts.pnu if v_compact else None
    p_view = getattr(vpos, "is_vec3view", False)
    p_pnu = vpos.pnu if p_view else None
    p_off = vpos.offset if p_view else 0
    p_ov_get = vpos.overrides.get if p_view else None
    n_view = getattr(vnrm, "is_vec3view", False)
    n_pnu = vnrm.pnu if n_view else None
    n_off = vnrm.offset if n_view else 0
    n_ov_get = vnrm.overrides.get if n_view else None
    sqrt = math.sqrt
    # 若 xf / xf_dir 为纯对角线性变换（主链路恒成立），提取系数内联乘法以省去数十万次闭包调用
    _e0 = xf((0.0, 0.0, 0.0))
    _ex = xf((1.0, 0.0, 0.0))
    _ey = xf((0.0, 1.0, 0.0))
    _ez = xf((0.0, 0.0, 1.0))
    diag_xf = (_e0 == (0.0, 0.0, 0.0)
               and _ex[1] == 0.0 and _ex[2] == 0.0
               and _ey[0] == 0.0 and _ey[2] == 0.0
               and _ez[0] == 0.0 and _ez[1] == 0.0)
    sx, sy, sz = _ex[0], _ey[1], _ez[2]
    _d0 = xf_dir((0.0, 0.0, 0.0))
    _dxv = xf_dir((1.0, 0.0, 0.0))
    _dyv = xf_dir((0.0, 1.0, 0.0))
    _dzv = xf_dir((0.0, 0.0, 1.0))
    diag_dir = (_d0 == (0.0, 0.0, 0.0)
                and _dxv[1] == 0.0 and _dxv[2] == 0.0
                and _dyv[0] == 0.0 and _dyv[2] == 0.0
                and _dzv[0] == 0.0 and _dzv[1] == 0.0)
    dx, dy, dz = _dxv[0], _dyv[1], _dzv[2]
    slot_get = joint_slot.get if joint_slot is not None else None
    use_compact_arr = _COMPACT_PRIM_OK and sys.byteorder == "little"
    # VertexTable + Vec3View 共用同一块小端 float32 pnu 时，用单次 Struct("<8f").unpack_from 替代 8 次 memoryview 索引
    shared_pnu_raw = None
    if (use_compact_arr and v_compact and p_view and n_view
            and p_pnu is v_pnu and n_pnu is v_pnu and p_off == 0 and n_off == 3):
        try:
            shared_pnu_raw = memoryview(v_pnu).cast("B")
        except TypeError:
            shared_pnu_raw = None

    prims = []
    mat_gidx = {}
    cursor = 0
    for mi_, mat in enumerate(model["materials"]):
        cnt = mat["faces"]
        if skip_mats and mi_ in skip_mats:
            cursor += cnt
            continue
        tri_count = cnt // 3
        end3 = cursor + tri_count * 3
        cursor += cnt
        if tri_count <= 0:
            continue

        if use_compact_arr:
            mat_faces = faces[cursor - cnt:end3]
            if not mat_faces:
                continue
            # dict.fromkeys 在 C 侧严格保持首次出现顺序（与按三角 a,b,c 顺序 add_vert 完全一致）
            uniq = list(dict.fromkeys(mat_faces))
            vcount = len(uniq)
            local = dict(zip(uniq, range(vcount)))
            idxs = array.array("I", map(local.__getitem__, mat_faces))
            if reverse_winding:
                idxs[0::3], idxs[2::3] = idxs[2::3], idxs[0::3]

            pos_b = bytearray(vcount * 12)
            nrm_b = bytearray(vcount * 12)
            uv_b = bytearray(vcount * 8)
            jn_b = bytearray(vcount * 8)
            wt_b = bytearray(vcount * 16)
            pack2f = _PACK2F
            pack3f = _PACK3F
            pack4f = _PACK4F
            pack4h = _PACK4H
            inf = float("inf")
            px_lo = py_lo = pz_lo = inf
            px_hi = py_hi = pz_hi = -inf
            nx_lo = ny_lo = nz_lo = inf
            nx_hi = ny_hi = nz_hi = -inf
            u_lo = v_lo = inf
            u_hi = v_hi = -inf
            w0_lo = w1_lo = w2_lo = w3_lo = inf
            w0_hi = w1_hi = w2_hi = w3_hi = -inf
            o8 = o12 = o16 = 0
            u8f = _UNPACK8F

            for vi in uniq:
                if shared_pnu_raw is not None:
                    px, py, pz, nx0, ny0, nz0, u0, v0 = u8f(shared_pnu_raw, vi * 32)
                    p_hit = p_ov_get(vi)
                    if p_hit is not None:
                        px, py, pz = p_hit
                    n_hit = n_ov_get(vi)
                    if n_hit is not None:
                        nx0, ny0, nz0 = n_hit
                else:
                    if p_view:
                        p = p_ov_get(vi)
                        if p is not None:
                            px, py, pz = p
                        else:
                            po = vi * 8 + p_off
                            px, py, pz = p_pnu[po], p_pnu[po + 1], p_pnu[po + 2]
                    else:
                        px, py, pz = vpos[vi]
                    if n_view:
                        n = n_ov_get(vi)
                        if n is not None:
                            nx0, ny0, nz0 = n
                        else:
                            no = vi * 8 + n_off
                            nx0, ny0, nz0 = n_pnu[no], n_pnu[no + 1], n_pnu[no + 2]
                    else:
                        nx0, ny0, nz0 = vnrm[vi]
                    if v_compact:
                        vo = vi * 8
                        u0, v0 = v_pnu[vo + 6], v_pnu[vo + 7]
                    else:
                        u0, v0 = verts[vi]["uv"]

                if diag_xf:
                    tx, ty, tz = px * sx, py * sy, pz * sz
                else:
                    tx, ty, tz = xf((px, py, pz))
                pack3f(pos_b, o12, tx, ty, tz)
                if tx < px_lo:
                    px_lo = tx
                if tx > px_hi:
                    px_hi = tx
                if ty < py_lo:
                    py_lo = ty
                if ty > py_hi:
                    py_hi = ty
                if tz < pz_lo:
                    pz_lo = tz
                if tz > pz_hi:
                    pz_hi = tz

                if diag_dir:
                    nx, ny, nz = nx0 * dx, ny0 * dy, nz0 * dz
                else:
                    nx, ny, nz = xf_dir((nx0, ny0, nz0))
                ln = sqrt(nx * nx + ny * ny + nz * nz) or 1.0
                nx /= ln
                ny /= ln
                nz /= ln
                pack3f(nrm_b, o12, nx, ny, nz)
                if nx < nx_lo:
                    nx_lo = nx
                if nx > nx_hi:
                    nx_hi = nx
                if ny < ny_lo:
                    ny_lo = ny
                if ny > ny_hi:
                    ny_hi = ny
                if nz < nz_lo:
                    nz_lo = nz
                if nz > nz_hi:
                    nz_hi = nz

                pack2f(uv_b, o8, u0, v0)
                if u0 < u_lo:
                    u_lo = u0
                if u0 > u_hi:
                    u_hi = u0
                if v0 < v_lo:
                    v_lo = v0
                if v0 > v_hi:
                    v_hi = v0

                wl = vweights[vi]
                nwl = len(wl)
                b0, w0 = wl[0]
                if slot_get is not None:
                    s0 = slot_get(b0, 0)
                    if nwl == 1:
                        pack4h(jn_b, o8, s0, s0, s0, s0)
                        w1 = w2 = w3 = 0.0
                    elif nwl == 2:
                        b1, w1 = wl[1]
                        pack4h(jn_b, o8, s0, slot_get(b1, s0), s0, s0)
                        w2 = w3 = 0.0
                    elif nwl == 3:
                        b1, w1 = wl[1]
                        b2, w2 = wl[2]
                        pack4h(jn_b, o8, s0, slot_get(b1, s0), slot_get(b2, s0), s0)
                        w3 = 0.0
                    else:
                        b1, w1 = wl[1]
                        b2, w2 = wl[2]
                        b3, w3 = wl[3]
                        pack4h(jn_b, o8, s0, slot_get(b1, s0), slot_get(b2, s0), slot_get(b3, s0))
                else:
                    if nwl == 1:
                        pack4h(jn_b, o8, b0, b0, b0, b0)
                        w1 = w2 = w3 = 0.0
                    elif nwl == 2:
                        b1, w1 = wl[1]
                        pack4h(jn_b, o8, b0, b1, b0, b0)
                        w2 = w3 = 0.0
                    elif nwl == 3:
                        b1, w1 = wl[1]
                        b2, w2 = wl[2]
                        pack4h(jn_b, o8, b0, b1, b2, b0)
                        w3 = 0.0
                    else:
                        b1, w1 = wl[1]
                        b2, w2 = wl[2]
                        b3, w3 = wl[3]
                        pack4h(jn_b, o8, b0, b1, b2, b3)
                pack4f(wt_b, o16, w0, w1, w2, w3)
                if w0 < w0_lo:
                    w0_lo = w0
                if w0 > w0_hi:
                    w0_hi = w0
                if w1 < w1_lo:
                    w1_lo = w1
                if w1 > w1_hi:
                    w1_hi = w1
                if w2 < w2_lo:
                    w2_lo = w2
                if w2 > w2_hi:
                    w2_hi = w2
                if w3 < w3_lo:
                    w3_lo = w3
                if w3 > w3_hi:
                    w3_hi = w3
                o8 += 8
                o12 += 12
                o16 += 16

            positions = array.array("f")
            positions.frombytes(pos_b)
            del pos_b
            normals = array.array("f")
            normals.frombytes(nrm_b)
            del nrm_b
            uvs = array.array("f")
            uvs.frombytes(uv_b)
            del uv_b
            joints = array.array("H")
            joints.frombytes(jn_b)
            del jn_b
            weights = array.array("f")
            weights.frombytes(wt_b)
            del wt_b
            mat_gidx[mi_] = make_material(mi_, mat)
            prims.append({
                "local": local, "vcount": vcount,
                "idxs": idxs, "pos": positions, "nrm": normals,
                "uv": uvs, "jn": joints, "wt": weights,
                "bounds": {
                    "pos": ([px_lo, py_lo, pz_lo], [px_hi, py_hi, pz_hi]),
                    "nrm": ([nx_lo, ny_lo, nz_lo], [nx_hi, ny_hi, nz_hi]),
                    "uv": ([u_lo, v_lo], [u_hi, v_hi]),
                    "wt": ([w0_lo, w1_lo, w2_lo, w3_lo], [w0_hi, w1_hi, w2_hi, w3_hi]),
                },
                "mat": mat_gidx[mi_], "mat_name": mat.get("name") or "", "tmap": {},
            })
            continue

        positions, normals, uvs, joints, weights = [], [], [], [], []
        local = {}
        idxs = []
        loc_get = local.get
        pos_ext = positions.extend
        nrm_ext = normals.extend
        uv_ext = uvs.extend
        j_ext = joints.extend
        w_ext = weights.extend
        idxs_ext = idxs.extend

        def add_vert(vi):
            j = len(local)
            local[vi] = j
            if p_view:
                p = p_ov_get(vi)
                if p is not None:
                    px, py, pz = p
                else:
                    po = vi * 8 + p_off
                    px, py, pz = p_pnu[po], p_pnu[po + 1], p_pnu[po + 2]
            else:
                px, py, pz = vpos[vi]
            if diag_xf:
                pos_ext((px * sx, py * sy, pz * sz))
            else:
                pos_ext(xf((px, py, pz)))
            if n_view:
                n = n_ov_get(vi)
                if n is not None:
                    nx0, ny0, nz0 = n
                else:
                    no = vi * 8 + n_off
                    nx0, ny0, nz0 = n_pnu[no], n_pnu[no + 1], n_pnu[no + 2]
            else:
                nx0, ny0, nz0 = vnrm[vi]
            if diag_dir:
                nx, ny, nz = nx0 * dx, ny0 * dy, nz0 * dz
            else:
                nx, ny, nz = xf_dir((nx0, ny0, nz0))
            ln = sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nrm_ext((nx / ln, ny / ln, nz / ln))
            if v_compact:
                vo = vi * 8
                uv_ext((v_pnu[vo + 6], v_pnu[vo + 7]))
            else:
                uv_ext(verts[vi]["uv"])
            # JOINTS_0 存 skin.joints 数组下标：若调用方已传 joint_slot 则一步映射，
            # 否则暂存 PMX 骨序号供后续 remap_joints 转换。
            wl = vweights[vi]
            nwl = len(wl)
            b0, w0 = wl[0]
            if slot_get is not None:
                s0 = slot_get(b0, 0)
                if nwl == 1:
                    j_ext((s0, s0, s0, s0))
                    w_ext((w0, 0.0, 0.0, 0.0))
                elif nwl == 2:
                    b1, w1 = wl[1]
                    j_ext((s0, slot_get(b1, s0), s0, s0))
                    w_ext((w0, w1, 0.0, 0.0))
                elif nwl == 3:
                    b1, w1 = wl[1]
                    b2, w2 = wl[2]
                    j_ext((s0, slot_get(b1, s0), slot_get(b2, s0), s0))
                    w_ext((w0, w1, w2, 0.0))
                else:
                    b1, w1 = wl[1]
                    b2, w2 = wl[2]
                    b3, w3 = wl[3]
                    j_ext((s0, slot_get(b1, s0), slot_get(b2, s0), slot_get(b3, s0)))
                    w_ext((w0, w1, w2, w3))
            else:
                if nwl == 1:
                    j_ext((b0, b0, b0, b0))
                    w_ext((w0, 0.0, 0.0, 0.0))
                elif nwl == 2:
                    b1, w1 = wl[1]
                    j_ext((b0, b1, b0, b0))
                    w_ext((w0, w1, 0.0, 0.0))
                elif nwl == 3:
                    b1, w1 = wl[1]
                    b2, w2 = wl[2]
                    j_ext((b0, b1, b2, b0))
                    w_ext((w0, w1, w2, 0.0))
                else:
                    b1, w1 = wl[1]
                    b2, w2 = wl[2]
                    b3, w3 = wl[3]
                    j_ext((b0, b1, b2, b3))
                    w_ext((w0, w1, w2, w3))
            return j

        start = cursor - cnt
        if reverse_winding:
            for t in range(start, end3, 3):
                a = faces[t]
                b = faces[t + 1]
                c = faces[t + 2]
                ia = loc_get(a)
                if ia is None:
                    ia = add_vert(a)
                ib = loc_get(b)
                if ib is None:
                    ib = add_vert(b)
                ic = loc_get(c)
                if ic is None:
                    ic = add_vert(c)
                idxs_ext((ic, ib, ia))
        else:
            for t in range(start, end3, 3):
                a = faces[t]
                b = faces[t + 1]
                c = faces[t + 2]
                ia = loc_get(a)
                if ia is None:
                    ia = add_vert(a)
                ib = loc_get(b)
                if ib is None:
                    ib = add_vert(b)
                ic = loc_get(c)
                if ic is None:
                    ic = add_vert(c)
                idxs_ext((ia, ib, ic))

        if not idxs:
            continue
        # 以前 primitive 直接用 PMX 材质号，PMX 里有 0 面材质时
        # 后面的材质会整体错一位；现在用实际写出的 glTF 材质号
        mat_gidx[mi_] = make_material(mi_, mat)
        prims.append({"local": local, "vcount": len(local),
                      "idxs": idxs, "pos": positions, "nrm": normals,
                      "uv": uvs, "jn": joints, "wt": weights,
                      "mat": mat_gidx[mi_], "mat_name": mat.get("name") or "", "tmap": {}})
    return prims, mat_gidx


def remap_joints(prims, slot):
    """JOINTS_0 里的 PMX 骨序号 → skin.joints 里的位置（slot：PMX 骨 → 位置）。

    不在 slot 里的骨（去掉的节点）只会以权重 0 出现（凑满 4 个的占位），换成本顶点第一根骨。
    """
    for pr in prims:
        jn = pr["jn"]
        for k in range(0, len(jn), 4):
            first = slot.get(jn[k], 0)
            for q in range(k, k + 4):
                jn[q] = slot.get(jn[q], first)


def write_accessors(gb, prims, release=False):
    """顶点属性和索引写进 GLB，结果放在 pr["acc"] / pr["indices"]。
    release=True 时每写完一个 primitive 立即释放原始几何数组与 bounds，降低峰值内存。"""
    for pr in prims:
        b = pr.get("bounds") or {}
        pr["acc"] = {
            "POSITION": gb.add_accessor(pr["pos"], vrmio.FLOAT, "VEC3", 34962, bounds=b.get("pos")),
            "NORMAL": gb.add_accessor(pr["nrm"], vrmio.FLOAT, "VEC3", 34962, bounds=b.get("nrm")),
            "TEXCOORD_0": gb.add_accessor(pr["uv"], vrmio.FLOAT, "VEC2", 34962, bounds=b.get("uv")),
            "JOINTS_0": gb.add_accessor(pr["jn"], vrmio.UNSIGNED_SHORT, "VEC4", 34962),
            "WEIGHTS_0": gb.add_accessor(pr["wt"], vrmio.FLOAT, "VEC4", 34962, bounds=b.get("wt")),
        }
        pr["indices"] = gb.add_accessor(pr["idxs"], vrmio.UNSIGNED_INT,
                                        "SCALAR", 34963, minmax=False)
        if release:
            for k in ("pos", "nrm", "uv", "jn", "wt", "idxs", "bounds"):
                pr.pop(k, None)


# 多分一个网格折合多少「顶点 × morph target」：省下的不到这么多（密集存储约 1.2 MB）就不分
MESH_COST = 100000
MAX_MESHES = 8


def group_meshes(prims, n_targets):
    """按表情把 primitive 分成几个网格 → [(primitive 序号列表, 全局 morph target 序号列表)]，按首个 primitive 排。

    glTF 要求同一个网格里每个 primitive 带同样的 morph target，读取端（three.js、Unity）又多半按
    「顶点数 × target 数」展开成密集数组：全塞在一个网格里时，身体、衣服也要陪着脸带上全部表情
    （13 万顶点 × 180 个表情 ≈ 270 MB）。这里像 VRoid 的 Face / Body / Hair 那样分开：从「target 集合
    相同的放一起」开始，每次合并代价最小的两组（代价 = 网格顶点数 × target 数），直到再合并多出的
    比 MESH_COST 多、且网格数不超过 MAX_MESHES。哪个 primitive 都没动到的 target 放进 target 最多的网格，
    让表情还能引用它。
    """
    by_set = {}
    for i, pr in enumerate(prims):
        by_set.setdefault(frozenset(pr["tmap"]), []).append(i)
    groups = {}                      # id → [target 集合, 顶点数, primitive 序号]
    for k, (ts, ids) in enumerate(by_set.items()):
        groups[k] = [ts, sum(prims[i]["vcount"] for i in ids), ids]

    def extra(a, b):
        ta, va, _ = groups[a]
        tb, vb, _ = groups[b]
        return (va + vb) * len(ta | tb) - va * len(ta) - vb * len(tb)

    heap = [(extra(a, b), a, b) for a in groups for b in groups if a < b]
    heapq.heapify(heap)
    nxt = len(groups)
    while heap and len(groups) > 1:
        d, a, b = heapq.heappop(heap)
        if a not in groups or b not in groups:
            continue
        if d > MESH_COST and len(groups) <= MAX_MESHES:
            break
        ta, va, ia = groups.pop(a)
        tb, vb, ib = groups.pop(b)
        groups[nxt] = [ta | tb, va + vb, sorted(ia + ib)]
        for c in list(groups):
            if c != nxt:
                heapq.heappush(heap, (extra(c, nxt), c, nxt))
        nxt += 1
    out = sorted(([ids, set(ts)] for ts, _, ids in groups.values()), key=lambda g: g[0][0])
    used = set().union(*(ts for _, ts in out))
    orphans = set(range(n_targets)) - used
    if orphans:
        max(out, key=lambda g: len(g[1]))[1].update(orphans)
    return [(ids, sorted(ts)) for ids, ts in out]


def _zero_target(gb, pr, sparse):
    """这个 primitive 上的全零 morph target（同一个 primitive 共用一个）。"""
    if "zero" not in pr:
        if sparse:                   # 稀疏 accessor 至少要一项
            pr["zero"] = gb.add_sparse_accessor(pr["vcount"], [], [], "VEC3")
        else:
            pr["zero"] = gb.add_accessor([0.0] * (pr["vcount"] * 3), vrmio.FLOAT, "VEC3", 34962)
    return pr["zero"]


def build_meshes(gb, prims, groups, target_names, name, sparse=True, prim_names=False):
    """group_meshes 的分组 → (glTF meshes, where)。where[全局 target 序号] = [(网格号, 网格内序号)]。

    prim_names：morph target 名也写进每个 primitive 的 extras（VRM 0.x：UniVRM 自己导出时两处都写，
    老版本的读取端只看 primitive，读不到时 BlendShape 名变成编号）。"""
    meshes = []
    where = [[] for _ in target_names]
    for mi, (ids, slots) in enumerate(groups):
        m = {"name": name if len(groups) == 1 else _mesh_name(prims, ids, name), "primitives": []}
        for i in ids:
            pr = prims[i]
            p = {"attributes": pr["acc"], "indices": pr["indices"], "material": pr["mat"]}
            if slots:
                p["targets"] = [{"POSITION": pr["tmap"][s] if s in pr["tmap"] else _zero_target(gb, pr, sparse)}
                                for s in slots]
                if prim_names:
                    p["extras"] = {"targetNames": [target_names[s] for s in slots]}
            m["primitives"].append(p)
        if slots:
            m["extras"] = {"targetNames": [target_names[s] for s in slots]}
        for j, s in enumerate(slots):
            where[s].append((mi, j))
        meshes.append(m)
    used = set()
    for m in meshes:                 # 网格名会成为 Unity 里的物体名，别重
        base, k = m["name"], 2
        while m["name"] in used:
            m["name"] = "%s_%d" % (base, k)
            k += 1
        used.add(m["name"])
    return meshes, where


def _mesh_name(prims, ids, name):
    """几个网格时按里面最大的 primitive 的材质起名（在 Unity 的层级里一眼能认出是哪一块）。"""
    big = max(ids, key=lambda i: prims[i]["vcount"])
    return prims[big].get("mat_name") or name


def remap_binds(expr, where, mesh_nodes, is1):
    """表情绑定里的全局 morph target 序号 → 各网格里的（一个 target 分在几个网格时拆成几个绑定）。

    1.0 的 node 是网格节点（mesh_nodes[网格号]），0.x 的 mesh 是网格号。哪个网格都没有的 target
    （group_meshes 已经避免）就丢掉这个绑定。
    """
    if is1:
        for grp in (expr["preset"], expr["custom"]):
            for obj in grp.values():
                if "morphTargetBinds" not in obj:
                    continue
                obj["morphTargetBinds"] = [{"node": mesh_nodes[m], "index": j, "weight": b["weight"]}
                                           for b in obj["morphTargetBinds"] for m, j in where[b["index"]]]
                if not obj["morphTargetBinds"]:
                    del obj["morphTargetBinds"]
    else:
        for g in expr["blend_groups"]:
            g["binds"] = [{"mesh": m, "index": j, "weight": b["weight"]}
                          for b in g["binds"] for m, j in where[b["index"]]]
