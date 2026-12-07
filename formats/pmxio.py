# -*- coding: utf-8 -*-
"""pmxio.py - 完整的 PMX 2.0 / 2.1 读写（纯 Python 标准库）。

读进模型的全部内容（含表情 offset、骨骼 IK/付与/轴限制、刚体、关节），并且能原样写回。
PMX → VRM 和各格式 → PMX 的转换都基于它。

数据结构（dict）：
    model = {
      "version", "enc", "add_uv",
      "name", "name_en", "comment", "comment_en",
      "vertices": [ {"pos":(3), "normal":(3), "uv":(2), "add_uv":[(4)...],
                      "wtype":0..4, "wbones":[int..], "wweights":[float..],
                      "sdef":(C,R0,R1) 或 None,
                      "edge":float} ],
      "faces":   [v0, v1, v2, ...],          # 展平
      "textures":["相对路径", ...],
      "materials":[ {"name","name_en","diffuse":(4),"specular":(3),"shininess",
                     "ambient":(3),"flag","edge_color":(4),"edge_size",
                     "tex","sph","sph_mode","toon_flag","toon","memo","faces"} ],
      "bones":   [ {"name","name_en","pos":(3),"parent","layer","flag",
                     "tail_kind":0/1,"tail":(3)或int,
                     "inherit_rot":(bone,ratio)或None,
                     "inherit_mov":(bone,ratio)或None,
                     "fixed_axis":(3)或None,
                     "local_axis":(X,Z)或None,
                     "external":int 或 None,
                     "ik":{...}或None} ],
      "morphs":  [ {"name","name_en","panel","kind","offsets":[...]} ],
      "frames":  [ {"name","name_en","special","items":[(type,index)]} ],
      "rigid_bodies":[...],
      "joints":[...],
    }
"""
import array
import os
import struct
import sys

_DBG = bool(os.environ.get("PMXIO_DEBUG"))

FLOAT = "f"
WEIGHT_BONES = {0: 1, 1: 2, 2: 4, 3: 2, 4: 4}
WEIGHT_FLOATS = {0: 0, 1: 1, 2: 4, 3: 1, 4: 4}

# PMX 头部的文本编码取值：0 = UTF-16LE，1 = UTF-8。
# MMD 本体只认 0（原版提示「エンコード方式がUTF16のPMXファイルしか読み込めません」，
# 汉化版误译成「不能载入编码为UTF16的PMX文件」，其实意思正好相反）。
# PMX Editor / mmd_tools 也都默认写 0，所以输出一律用 UTF-16LE。
ENC_UTF16 = 0
ENC_UTF8 = 1
MMD_ENC = ENC_UTF16


# ------------------------------------------------------------------ reader --
class _R:
    def __init__(self, d):
        self.d = d
        self.p = 0
        self.enc = 1
        # 当前解析到的段落/条目，仅用于出错时给出能定位的信息
        self.sec = "头部"

    def _fail(self, what):
        return "PMX 解析错位（段落：%s）：" % self.sec

    def _need(self, n, what):
        if self.p + n > len(self.d):
            raise ValueError(
                self._fail(what)
                + "读取「%s」时越过文件末尾（偏移 %d / 文件 %d 字节）。"
                  "可能是某一段的结构与写入程序不一致，请反馈此模型文件。"
                % (what, self.p, len(self.d)))

    def i32(self, what="int"):
        self._need(4, what)
        v = struct.unpack_from("<i", self.d, self.p)[0]
        self.p += 4
        return v

    def u8(self, what="byte"):
        self._need(1, what)
        v = self.d[self.p]
        self.p += 1
        return v

    def f32(self, what="float"):
        self._need(4, what)
        v = struct.unpack_from("<f", self.d, self.p)[0]
        self.p += 4
        return v

    def text(self, what="text"):
        self._need(4, what)
        n = self.i32(what)
        if n < 0 or self.p + n > len(self.d):
            raise ValueError(
                self._fail(what)
                + "「%s」长度 %d 超出文件剩余字节（偏移 %d / %d）。"
                % (what, n, self.p, len(self.d)))
        s = self.d[self.p:self.p + n]
        self.p += n
        return s.decode("utf-16-le" if self.enc == 0 else "utf-8", "replace")

    def idx(self, size, signed=True, what="index"):
        self._need(size, what)
        if size == 1:
            v = struct.unpack_from("<b" if signed else "<B", self.d, self.p)[0]
            self.p += 1
        elif size == 2:
            v = struct.unpack_from("<h" if signed else "<H", self.d, self.p)[0]
            self.p += 2
        else:
            v = self.i32()
            if not signed:
                v &= 0xFFFFFFFF
        return v


_IDX = {1: "b", 2: "h", 4: "i"}                 # 索引宽度 → struct 格式（有符号；面的顶点索引用大写 = 无符号）
_ARR = {1: "B", 2: "H", 4: "I"}                 # 无符号索引宽度 → array.array 类型码


class VertexTable:
    """PMX 顶点的紧凑列式只读/转正存储（供 pmx2vrm 转换链路使用，节省 ~97% 顶点内存）。

    内部以连续缓冲区存 pos/normal/uv（交错 float32，步长 8）、wtype（uint8）、
    wbones（按原 PMX 骨索引宽度 bi 存有符号 4 槽）、wweights（float32 4 槽）；
    不保存 VRM 转换不消费的 add_uv / sdef / edge 字段。
    同时实现完整序列协议与按需字典视图，兼容所有传统 list[dict] 冷路径消费者。
    """

    __slots__ = ("count", "bi", "pnu", "wtype", "wbones", "wweights", "__weakref__")
    is_compact = True

    def __init__(self, count, bi, pnu, wtype, wbones, wweights):
        self.count = count
        self.bi = bi
        self.pnu = pnu
        self.wtype = wtype
        self.wbones = wbones
        self.wweights = wweights

    def __len__(self):
        return self.count

    def __bool__(self):
        return self.count > 0

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(self.count))]
        if i < 0:
            i += self.count
        if i < 0 or i >= self.count:
            raise IndexError(i)
        o = i * 8
        pnu = self.pnu
        wt = self.wtype[i]
        w4 = i * 4
        wb = self.wbones
        ww = self.wweights
        if wt == 2 or wt == 4:
            wbs = [wb[w4], wb[w4 + 1], wb[w4 + 2], wb[w4 + 3]]
            wws = [ww[w4], ww[w4 + 1], ww[w4 + 2], ww[w4 + 3]]
        elif wt == 1 or wt == 3:
            wbs = [wb[w4], wb[w4 + 1]]
            wws = [ww[w4]]
        else:
            wbs = [wb[w4]]
            wws = []
        return {
            "pos": (pnu[o], pnu[o + 1], pnu[o + 2]),
            "normal": (pnu[o + 3], pnu[o + 4], pnu[o + 5]),
            "uv": (pnu[o + 6], pnu[o + 7]),
            "add_uv": [],
            "wtype": wt,
            "wbones": wbs,
            "wweights": wws,
            "sdef": None,
            "edge": 0.0,
        }

    def __iter__(self):
        for i in range(self.count):
            yield self[i]

    def rotate_y_90(self, c, s):
        """绕 Y 轴原地旋转 90° 倍数（c, s ∈ {-1, 0, 1}），同步更新 pos 与 normal。"""
        pnu = self.pnu
        for o in range(0, self.count * 8, 8):
            x, z = pnu[o], pnu[o + 2]
            pnu[o] = x * c + z * s
            pnu[o + 2] = -x * s + z * c
            nx, nz = pnu[o + 3], pnu[o + 5]
            pnu[o + 3] = nx * c + nz * s
            pnu[o + 5] = -nx * s + nz * c


def read_pmx_textures(path):
    """仅读取 PMX 的模型名与贴图路径列表，跳过顶点 / 面及后续段落，返回 (name, textures)。

    专用于 ZIP 文件名编码校正等只需贴图表与模型名的场景，零顶点对象分配。
    """
    with open(path, "rb") as f:
        d = f.read()
    if d[:4] != b"PMX ":
        raise ValueError("不是 PMX 文件：%s" % path)
    r = _R(d)
    r.p = 8
    gc = r.u8()
    g = [r.u8() for _ in range(gc)]
    while len(g) < 8:
        g.append(1)
    enc, add_uv, vi, _ti, _mi, bi, _moi, _ri = g[:8]
    r.enc = enc
    name = r.text()
    r.text()                                         # name_en
    r.text()                                         # comment
    r.text()                                         # comment_en

    # 仅按权重类型累加顶点字节跨度，不解包浮点、不建 dict
    r.sec = "顶点"
    nvert = r.i32("vertex count")
    dlen = len(d)
    if nvert < 0:
        r._need(dlen + 1, "vertex count")
    head_size = (8 + 4 * add_uv) * 4
    s0 = head_size + 1 + bi + 4                      # BDEF1 (+ 默认回退)
    s1 = head_size + 1 + 2 * bi + 8                  # BDEF2
    s2 = head_size + 1 + 4 * bi + 20                 # BDEF4 / QDEF
    s3 = head_size + 1 + 2 * bi + 44                 # SDEF
    steps = (s0, s1, s2, s3, s2)
    p = r.p
    for _ in range(nvert):
        wp = p + head_size
        if wp >= dlen:
            r.p = p
            r._need(head_size + 1, "vertex")
        wt = d[wp]
        p += steps[wt] if wt < 5 else s0
    if p > dlen:
        r.p = p
        r._need(0, "vertex")
    r.p = p

    r.sec = "面"
    nface = r.i32("face count")
    if nface < 0:
        r._need(dlen + 1, "faces")
    r._need(nface * vi, "faces")
    r.p += nface * vi

    r.sec = "贴图"
    textures = [r.text() for _ in range(r.i32("texture count"))]
    return name, textures


def _read_vertices_compact(d, p, nvert, add_uv, bi, r):
    """compact=True 顶点段解析：小端走原始字节块直拷（零浮点装箱），大端回退 struct 解包。"""
    dlen = len(d)
    bfmt = _IDX[bi]
    vi_ = 0
    head_skip = 32 + 16 * add_uv
    if nvert < 0:
        r.sec = "顶点"
        r.p = p
        r._need(dlen + 1, "vertex")
    if nvert == 0:
        pnu = memoryview(bytearray(0)).cast("f")
        wt_buf = bytearray(0)
        wb = memoryview(bytearray(0)).cast(bfmt)
        ww = memoryview(bytearray(0)).cast("f")
        return VertexTable(0, bi, pnu, wt_buf, wb, ww), p
    # 预分配前先校验文件剩余字节数能容纳最短顶点记录（BDEF1），避免损坏的超大 nvert 触发 OOM
    min_rec = head_skip + 1 + bi + 4
    if nvert * min_rec > dlen - p:
        r.sec = "顶点"
        r.p = p
        r._need(nvert * min_rec, "vertex")
    try:
        if sys.byteorder == "little":
            pnu_buf = bytearray(nvert * 32)
            wt_buf = bytearray(nvert)
            wb_buf = bytearray(nvert * 4 * bi)
            ww_buf = bytearray(nvert * 16)
            pnu_mv = memoryview(pnu_buf)
            wb_mv = memoryview(wb_buf)
            ww_mv = memoryview(ww_buf)
            mv = memoryview(d)
            b1, b2, b4 = bi, 2 * bi, 4 * bi
            sz0 = bi + 4
            sz1 = 2 * bi + 8
            sz2 = 4 * bi + 20
            sz3 = 2 * bi + 44
            o32 = owb = oww = 0
            for vi_ in range(nvert):
                pnu_mv[o32:o32 + 32] = mv[p:p + 32]
                p += head_skip
                wt = d[p]
                wt_buf[vi_] = wt
                p += 1
                if wt == 2 or wt == 4:
                    wb_mv[owb:owb + b4] = mv[p:p + b4]
                    ww_mv[oww:oww + 16] = mv[p + b4:p + b4 + 16]
                    p += sz2
                elif wt == 1:
                    wb_mv[owb:owb + b2] = mv[p:p + b2]
                    ww_mv[oww:oww + 4] = mv[p + b2:p + b2 + 4]
                    p += sz1
                elif wt == 0:
                    wb_mv[owb:owb + b1] = mv[p:p + b1]
                    p += sz0
                elif wt == 3:
                    wb_mv[owb:owb + b2] = mv[p:p + b2]
                    ww_mv[oww:oww + 4] = mv[p + b2:p + b2 + 4]
                    p += sz3
                else:
                    wb_mv[owb:owb + b1] = mv[p:p + b1]
                    p += sz0
                if p > dlen:
                    raise IndexError
                o32 += 32
                owb += b4
                oww += 16
            pnu = pnu_mv.cast("f")
            wb = wb_mv.cast(bfmt)
            ww = ww_mv.cast("f")
            return VertexTable(nvert, bi, pnu, wt_buf, wb, ww), p
        # 大端平台回退：struct 解包写入本机字节序 array.array
        pnu_arr = array.array("f", [0.0]) * (nvert * 8)
        wt_buf = bytearray(nvert)
        wb_arr = array.array(bfmt, [0]) * (nvert * 4)
        ww_arr = array.array("f", [0.0]) * (nvert * 4)
        u_head = struct.Struct("<8f").unpack_from
        st0 = struct.Struct("<%sf" % bfmt)
        st1 = struct.Struct("<2%s2f" % bfmt)
        st2 = struct.Struct("<4%s5f" % bfmt)
        st3 = struct.Struct("<2%s11f" % bfmt)
        u0, sz0 = st0.unpack_from, st0.size
        u1, sz1 = st1.unpack_from, st1.size
        u2, sz2 = st2.unpack_from, st2.size
        u3, sz3 = st3.unpack_from, st3.size
        o8 = o4 = 0
        for vi_ in range(nvert):
            h = u_head(d, p)
            pnu_arr[o8] = h[0]
            pnu_arr[o8 + 1] = h[1]
            pnu_arr[o8 + 2] = h[2]
            pnu_arr[o8 + 3] = h[3]
            pnu_arr[o8 + 4] = h[4]
            pnu_arr[o8 + 5] = h[5]
            pnu_arr[o8 + 6] = h[6]
            pnu_arr[o8 + 7] = h[7]
            p += head_skip
            wt = d[p]
            wt_buf[vi_] = wt
            p += 1
            if wt == 2 or wt == 4:
                v = u2(d, p)
                p += sz2
                wb_arr[o4] = v[0]
                wb_arr[o4 + 1] = v[1]
                wb_arr[o4 + 2] = v[2]
                wb_arr[o4 + 3] = v[3]
                ww_arr[o4] = v[4]
                ww_arr[o4 + 1] = v[5]
                ww_arr[o4 + 2] = v[6]
                ww_arr[o4 + 3] = v[7]
            elif wt == 1:
                v = u1(d, p)
                p += sz1
                wb_arr[o4] = v[0]
                wb_arr[o4 + 1] = v[1]
                ww_arr[o4] = v[2]
            elif wt == 0:
                v = u0(d, p)
                p += sz0
                wb_arr[o4] = v[0]
            elif wt == 3:
                v = u3(d, p)
                p += sz3
                wb_arr[o4] = v[0]
                wb_arr[o4 + 1] = v[1]
                ww_arr[o4] = v[2]
            else:
                v = u0(d, p)
                p += sz0
                wb_arr[o4] = v[0]
            o8 += 8
            o4 += 4
        return VertexTable(nvert, bi, pnu_arr, wt_buf, wb_arr, ww_arr), p
    except (IndexError, ValueError, struct.error):
        r.sec = "顶点[%d]" % vi_
        r.p = p
        r._need(dlen + 1, "vertex")


def read_pmx(path, compact=False):
    with open(path, "rb") as f:
        d = f.read()
    if d[:4] != b"PMX ":
        raise ValueError("不是 PMX 文件：%s" % path)
    version = struct.unpack_from("<f", d, 4)[0]
    r = _R(d)
    r.p = 8
    gc = r.u8()
    g = [r.u8() for _ in range(gc)]
    while len(g) < 8:
        g.append(1)
    enc, add_uv, vi, ti, mi, bi, moi, ri = g[:8]
    r.enc = enc
    m = {"version": version, "enc": enc, "add_uv": add_uv,
         "sizes": (vi, ti, mi, bi, moi, ri)}
    m["name"] = r.text()
    m["name_en"] = r.text()
    m["comment"] = r.text()
    m["comment_en"] = r.text()

    # ---- vertices
    r.sec = "顶点"
    nvert = r.i32("vertex count")
    dlen = len(d)
    if compact:
        m["vertices"], r.p = _read_vertices_compact(d, r.p, nvert, add_uv, bi, r)
    else:
        verts = []
        v_append = verts.append
        bfmt = _IDX[bi]
        p = r.p
        vi_ = 0
        nf_h = 8 + 4 * add_uv
        wt_off = nf_h * 4
        st0 = struct.Struct("<%dfx%sf" % (nf_h, bfmt))
        st1 = struct.Struct("<%dfx2%s2f" % (nf_h, bfmt))
        st2 = struct.Struct("<%dfx4%s5f" % (nf_h, bfmt))
        st3 = struct.Struct("<%dfx2%s11f" % (nf_h, bfmt))
        u0, sz0 = st0.unpack_from, st0.size
        u1, sz1 = st1.unpack_from, st1.size
        u2, sz2 = st2.unpack_from, st2.size
        u3, sz3 = st3.unpack_from, st3.size
        try:
            if add_uv == 0:
                for vi_ in range(nvert):
                    wt = d[p + 32]
                    if wt == 1:
                        v = u1(d, p)
                        p += sz1
                        v_append({"pos": v[0:3], "normal": v[3:6], "uv": v[6:8], "add_uv": [],
                                  "wtype": 1, "wbones": [v[8], v[9]], "wweights": [v[10]],
                                  "sdef": None, "edge": v[11]})
                    elif wt == 2 or wt == 4:
                        v = u2(d, p)
                        p += sz2
                        v_append({"pos": v[0:3], "normal": v[3:6], "uv": v[6:8], "add_uv": [],
                                  "wtype": wt, "wbones": [v[8], v[9], v[10], v[11]],
                                  "wweights": [v[12], v[13], v[14], v[15]],
                                  "sdef": None, "edge": v[16]})
                    elif wt == 0:
                        v = u0(d, p)
                        p += sz0
                        v_append({"pos": v[0:3], "normal": v[3:6], "uv": v[6:8], "add_uv": [],
                                  "wtype": 0, "wbones": [v[8]], "wweights": [],
                                  "sdef": None, "edge": v[9]})
                    elif wt == 3:
                        v = u3(d, p)
                        p += sz3
                        v_append({"pos": v[0:3], "normal": v[3:6], "uv": v[6:8], "add_uv": [],
                                  "wtype": 3, "wbones": [v[8], v[9]], "wweights": [v[10]],
                                  "sdef": (v[11:14], v[14:17], v[17:20]), "edge": v[20]})
                    else:
                        v = u0(d, p)
                        p += sz0
                        v_append({"pos": v[0:3], "normal": v[3:6], "uv": v[6:8], "add_uv": [],
                                  "wtype": wt, "wbones": [v[8]], "wweights": [],
                                  "sdef": None, "edge": v[9]})
            else:
                k0 = nf_h
                k1, k2, k3, k4 = k0 + 1, k0 + 2, k0 + 3, k0 + 4
                k5, k6, k7, k8 = k0 + 5, k0 + 6, k0 + 7, k0 + 8
                k9, k12 = k0 + 9, k0 + 12
                au_ranges = tuple((8 + 4 * k, 12 + 4 * k) for k in range(add_uv)) if add_uv > 4 else ()
                for vi_ in range(nvert):
                    wt = d[p + wt_off]
                    if wt == 2 or wt == 4:
                        v = u2(d, p)
                        p += sz2
                        wb = [v[k0], v[k1], v[k2], v[k3]]
                        ww = [v[k4], v[k5], v[k6], v[k7]]
                        sdef = None
                        edge = v[k8]
                    elif wt == 1:
                        v = u1(d, p)
                        p += sz1
                        wb = [v[k0], v[k1]]
                        ww = [v[k2]]
                        sdef = None
                        edge = v[k3]
                    elif wt == 0:
                        v = u0(d, p)
                        p += sz0
                        wb = [v[k0]]
                        ww = []
                        sdef = None
                        edge = v[k1]
                    elif wt == 3:
                        v = u3(d, p)
                        p += sz3
                        wb = [v[k0], v[k1]]
                        ww = [v[k2]]
                        sdef = (v[k3:k6], v[k6:k9], v[k9:k12])
                        edge = v[k12]
                    else:
                        v = u0(d, p)
                        p += sz0
                        wb = [v[k0]]
                        ww = []
                        sdef = None
                        edge = v[k1]
                    if add_uv == 1:
                        au = [v[8:12]]
                    elif add_uv == 2:
                        au = [v[8:12], v[12:16]]
                    elif add_uv == 3:
                        au = [v[8:12], v[12:16], v[16:20]]
                    elif add_uv == 4:
                        au = [v[8:12], v[12:16], v[16:20], v[20:24]]
                    else:
                        au = [v[a:b] for a, b in au_ranges]
                    v_append({"pos": v[0:3], "normal": v[3:6], "uv": v[6:8], "add_uv": au,
                              "wtype": wt, "wbones": wb, "wweights": ww,
                              "sdef": sdef, "edge": edge})
        except (IndexError, struct.error):
            r.sec = "顶点[%d]" % vi_
            r.p = p
            r._need(dlen + 1, "vertex")
        r.p = p
        m["vertices"] = verts

    # ---- faces（小端用 array.array 直接解，免构造中间大 tuple；compact=True 直接保留 array.array）
    r.sec = "面"
    nface = r.i32("face count")
    if nface < 0:
        r._need(dlen + 1, "faces")
    r._need(nface * vi, "faces")
    mv = memoryview(d)
    if nface == 0:
        m["faces"] = array.array(_ARR[vi]) if compact else []
    elif sys.byteorder == "little":
        arr = array.array(_ARR[vi])
        if arr.itemsize == vi:
            arr.frombytes(mv[r.p:r.p + nface * vi])
            m["faces"] = arr if compact else arr.tolist()
        else:
            vals = struct.unpack_from("<%d%s" % (nface, _IDX[vi].upper()), d, r.p)
            m["faces"] = array.array(_ARR[vi], vals) if compact else list(vals)
    else:
        vals = struct.unpack_from("<%d%s" % (nface, _IDX[vi].upper()), d, r.p)
        m["faces"] = array.array(_ARR[vi], vals) if compact else list(vals)
    r.p += nface * vi

    # ---- textures
    r.sec = "贴图"
    m["textures"] = [r.text() for _ in range(r.i32())]

    # ---- materials
    r.sec = "材质"
    mats = []
    for mi_ in range(r.i32("material count")):
        r.sec = "材质[%d]" % mi_
        mm = {}
        mm["name"] = r.text()
        mm["name_en"] = r.text()
        mm["diffuse"] = (r.f32(), r.f32(), r.f32(), r.f32())
        mm["specular"] = (r.f32(), r.f32(), r.f32())
        mm["shininess"] = r.f32()
        mm["ambient"] = (r.f32(), r.f32(), r.f32())
        mm["flag"] = r.u8()
        mm["edge_color"] = (r.f32(), r.f32(), r.f32(), r.f32())
        mm["edge_size"] = r.f32()
        mm["tex"] = r.idx(ti)
        mm["sph"] = r.idx(ti)
        mm["sph_mode"] = r.u8()
        mm["toon_flag"] = r.u8()
        # toon 的宽度**取决于 flag**，两个方向别搞反（PMX 规范 + mmd_tools 的
        # `is_shared_toon_texture` 都这么写）：
        #   flag = 1 → 共享/内建 toon（MMD 的 Data/toon01.bmp..toon10.bmp），
        #              字段是**1 字节编号**，**编号 0 对应 toon01.bmp**
        #              （mmd_tools: `"toon%02d.bmp" % (shared_toon_texture + 1)`；
        #                MMD 的 Data 目录里并没有 toon00.bmp）
        #   flag = 0 → 本模型纹理表里的贴图，字段是**纹理索引宽度（ti）**，
        #              **-1 = なし（不使用 toon）** ← 「不使用」只能这么写
        # mmd_tools: `if is_shared: self.toon_texture = fs.readSignedByte()
        #             else:      self.toon_texture = fs.readTextureIndex()`
        mm["toon"] = r.idx(ti) if mm["toon_flag"] == 0 else r.u8()
        mm["memo"] = r.text()
        mm["faces"] = r.i32()
        mats.append(mm)
    m["materials"] = mats

    # ---- bones
    r.sec = "骨骼"
    bones = []
    for bi_ in range(r.i32("bone count")):
        r.sec = "骨骼[%d]" % bi_
        b = {}
        b["name"] = r.text()
        b["name_en"] = r.text()
        b["pos"] = (r.f32(), r.f32(), r.f32())
        b["parent"] = r.idx(bi)
        b["layer"] = r.i32()
        r._need(2, "flag")
        flag = struct.unpack_from("<H", d, r.p)[0]
        r.p += 2
        b["flag"] = flag
        b["tail_kind"] = 1 if flag & 0x0001 else 0
        b["tail"] = r.idx(bi) if (flag & 0x0001) else (r.f32(), r.f32(), r.f32())
        b["inherit_rot"] = None
        b["inherit_mov"] = None
        b["fixed_axis"] = None
        b["local_axis"] = None
        b["external"] = None
        b["ik"] = None
        if flag & 0x0100 or flag & 0x0200:
            # PMX 仕様：付与親/付与率は「共通の 1 組」しか書かれない——
            # 付与回転(0x0100)と付与移動(0x0200)が同時でも 1 組だけ。
            # 按两个 flag 各读一遍会多读 6 字节，从第一根双付与骨开始整体错位
            # （实测小食Taberu：センター flag=0x031E 只有一组 (3, 1.0)）。
            gparent = r.idx(bi)
            grate = r.f32()
            if flag & 0x0100:
                b["inherit_rot"] = (gparent, grate)
            if flag & 0x0200:
                b["inherit_mov"] = (gparent, grate)
        if flag & 0x0400:
            b["fixed_axis"] = (r.f32(), r.f32(), r.f32())
        if flag & 0x0800:
            b["local_axis"] = ((r.f32(), r.f32(), r.f32()),
                               (r.f32(), r.f32(), r.f32()))
        if flag & 0x2000:
            # 外部親変形：只有 4 字节的 Key，后面没有索引字节
            b["external"] = r.i32()
        if flag & 0x0020:
            ik = {}
            ik["target"] = r.idx(bi)
            ik["iterations"] = r.i32()
            ik["limit_angle"] = r.f32()
            links = []
            for _ in range(r.i32()):
                lb = r.idx(bi)
                has = r.u8()
                if has:
                    links.append({"bone": lb,
                                  "min": (r.f32(), r.f32(), r.f32()),
                                  "max": (r.f32(), r.f32(), r.f32())})
                else:
                    links.append({"bone": lb, "min": None, "max": None})
            ik["links"] = links
            b["ik"] = ik
        bones.append(b)
    m["bones"] = bones

    # ---- morphs
    r.sec = "表情"
    if _DBG:
        print("[dbg] morphs start p=%d" % r.p)
    morphs = []
    # 顶点 / UV 表情的偏移是定长记录（无符号顶点索引 + 3 / 4 个 float），整段一次解
    vert_st = struct.Struct("<%s3f" % _IDX[vi].upper())
    uv_st = struct.Struct("<%s4f" % _IDX[vi].upper())
    for mo_ in range(r.i32("morph count")):
        r.sec = "表情[%d]" % mo_
        mo = {}
        mo["name"] = r.text()
        mo["name_en"] = r.text()
        mo["panel"] = r.u8()
        kind = r.u8()
        mo["kind"] = kind
        n = r.i32()
        offs = []
        if kind == 1 or kind in (3, 4, 5, 6, 7):     # 顶点：3 个偏移；UV / 追加UV：4 个
            st = vert_st if kind == 1 else uv_st
            size = max(n, 0) * st.size
            r._need(size, "morph offsets")
            if kind == 1:
                offs = [(o0, (o1, o2, o3)) for o0, o1, o2, o3 in st.iter_unpack(mv[r.p:r.p + size])]
            else:
                offs = [(o0, (o1, o2, o3, o4)) for o0, o1, o2, o3, o4 in st.iter_unpack(mv[r.p:r.p + size])]
            r.p += size
            n = 0
        for _ in range(n):
            if kind == 2:                            # 骨骼
                offs.append((r.idx(bi),
                             (r.f32(), r.f32(), r.f32()),
                             (r.f32(), r.f32(), r.f32(), r.f32())))
            elif kind == 8:                          # 材质
                mat_i = r.idx(mi)
                op = r.u8()
                vals = [r.f32() for _ in range(28)]
                offs.append((mat_i, op, vals))
            elif kind == 0 or kind == 9:             # グループ / フリップ
                offs.append((r.idx(moi), r.f32()))
            elif kind == 10:                         # インパルス
                if _DBG:
                    print("[dbg] impulse morph %r n=%d @p=%d" % (mo["name"], n, r.p))
                # 剛体Index, ローカルフラグ(1byte), 移動速度(3), 回転トルク(3)
                offs.append((r.idx(ri), r.u8(),
                             (r.f32(), r.f32(), r.f32()),
                             (r.f32(), r.f32(), r.f32())))
            else:
                raise ValueError("未知的 PMX 表情类型 %d" % kind)
        mo["offsets"] = offs
        morphs.append(mo)
    m["morphs"] = morphs

    # ---- display frames
    r.sec = "表示枠"
    frames = []
    for fr_ in range(r.i32("frame count")):
        r.sec = "表示枠[%d]" % fr_
        if _DBG:
            print("[dbg] frame at p=%d" % r.p)
        fr = {}
        fr["name"] = r.text()
        fr["name_en"] = r.text()
        fr["special"] = r.u8()
        items = []
        for _ in range(r.i32()):
            t = r.u8()
            # 要素対象：0 = ボーン（ボーンIndex幅）, 1 = モーフ（モーフIndex幅）
            items.append((t, r.idx(bi) if t == 0 else r.idx(moi)))
        fr["items"] = items
        frames.append(fr)
    m["frames"] = frames

    # ---- rigid bodies
    r.sec = "刚体"
    if _DBG:
        print("[dbg] after frames p=%d (nframes=%d)" % (r.p, len(frames)))
    rbs = []
    for rb_ in range(r.i32("rigid body count")):
        r.sec = "刚体[%d]" % rb_
        rb = {}
        rb["name"] = r.text()
        rb["name_en"] = r.text()
        rb["bone"] = r.idx(bi)
        rb["group"] = r.u8()
        r._need(2, "mask")
        rb["mask"] = struct.unpack_from("<H", d, r.p)[0]
        r.p += 2
        rb["shape"] = r.u8()
        rb["size"] = (r.f32(), r.f32(), r.f32())
        rb["pos"] = (r.f32(), r.f32(), r.f32())
        rb["rot"] = (r.f32(), r.f32(), r.f32())
        rb["mass"] = r.f32()
        rb["move_damp"] = r.f32()
        rb["rot_damp"] = r.f32()
        rb["repulsion"] = r.f32()
        rb["friction"] = r.f32()
        rb["mode"] = r.u8()
        rbs.append(rb)
    m["rigid_bodies"] = rbs

    # ---- joints
    r.sec = "关节"
    jts = []
    for jt_ in range(r.i32("joint count")):
        r.sec = "关节[%d]" % jt_
        j = {}
        j["name"] = r.text()
        j["name_en"] = r.text()
        j["type"] = r.u8()
        j["rb_a"] = r.idx(ri)
        j["rb_b"] = r.idx(ri)
        j["pos"] = (r.f32(), r.f32(), r.f32())
        j["rot"] = (r.f32(), r.f32(), r.f32())
        j["move_min"] = (r.f32(), r.f32(), r.f32())
        j["move_max"] = (r.f32(), r.f32(), r.f32())
        # PMX 2.0 关节是 8 个 vec3：位置/旋转/移动下限/移动上限/
        #                        旋转下限/旋转上限/移动弹簧/旋转弹簧
        j["rot_min"] = (r.f32(), r.f32(), r.f32())
        j["rot_max"] = (r.f32(), r.f32(), r.f32())
        j["spring_move"] = (r.f32(), r.f32(), r.f32())
        j["spring_rot"] = (r.f32(), r.f32(), r.f32())
        jts.append(j)
    m["joints"] = jts

    m["consumed"] = r.p
    m["filesize"] = len(d)

    # PMX 2.1 在关节之后还有一段 SoftBody
    # 注意：float32 的 2.1 读回来是 2.0999999...，直接写 >= 2.1 永远不成立，
    # 必须用容差比较（否则 PMX 2.1 文件末尾会剩 4 字节 SoftBody 计数读不到）。
    if version > 2.05:
        if r.p == len(d):
            # 少数工具（如 MikuMikuDayo 的粒子 PMX）标着 2.1 却没写
            # SoftBody 计数字段，容错当作 0 处理，别一棒子打死。
            m["soft_bodies"] = 0
        else:
            r._need(4, "softbody count")
            nsoft = r.i32("softbody count")
            m["soft_bodies"] = nsoft
            m["consumed"] = r.p
            if nsoft:
                raise ValueError(
                    "该模型是 PMX 2.1 且含 %d 个 SoftBody，本转换器暂不支持 SoftBody。"
                    % nsoft)

    if m["consumed"] != m["filesize"]:
        extra = d[m["consumed"]:]
        text = _trailing_text(extra)
        if text is None:
            raise ValueError(
                "PMX 解析后仍有 %d 字节未读完（已读 %d / 共 %d），"
                "说明某一段的结构与写入程序不一致，请反馈此模型文件。"
                % (m["filesize"] - m["consumed"], m["consumed"], m["filesize"]))
        # 文件末尾附加的文字（作者的版权水印之类）或全零填充：不属于 PMX 结构，MMD / PmxEditor
        # 按各段的个数读、也不管它。只认文字和填充：别的二进制数据更可能是某一段读错了位，照旧报错
        m["trailing"] = (len(extra), text)
    return m


def _is_text_char(c):
    """常见模型版权/备注文字字符：过滤随机 UTF-16LE 易命中的 CJK 扩展 A（如 float32 高字节）、私用区和生僻块。"""
    o = ord(c)
    if o in (0x09, 0x0A, 0x0D) or 0x20 <= o <= 0x7E:
        return True
    if 0xA0 <= o <= 0xFF:                                      # Latin-1 补充（含 © ®）
        return True
    if 0x2000 <= o <= 0x206F or 0x2100 <= o <= 0x214F:         # 常用标点、™ 等符号
        return True
    if 0x2500 <= o <= 0x26FF:                                  # 制表符与装饰符号
        return True
    if 0x3000 <= o <= 0x30FF:                                  # CJK 标点、平/片假名
        return True
    if 0x4E00 <= o <= 0x9FFF:                                  # 常用 CJK 统一表意文字（不含扩展 A）
        return True
    if 0xAC00 <= o <= 0xD7A3:                                  # 韩文音节
        return True
    if 0xFF01 <= o <= 0xFF60 or 0xFF65 <= o <= 0xFF9F:         # 全角 ASCII、半角片假名
        return True
    return False


def _utf16_looks_text(s):
    """校验 UTF-16LE 解出的串是否像真实文本，防止随机偶数二进制（如浮点结构体）误放行。"""
    if len(s) < 4 or "\0" in s or not all(c.isprintable() or c in "\r\n\t" for c in s):
        return False
    good = sum(1 for c in s if _is_text_char(c))
    if (len(s) < 12 and good < len(s)) or good / len(s) < 0.9:
        return False
    has_hangul = any(0xAC00 <= ord(c) <= 0xD7A3 for c in s)
    has_kana = any(0x3040 <= ord(c) <= 0x30FF for c in s)
    if has_hangul and has_kana:
        return False
    has_cjk = any(0x4E00 <= ord(c) <= 0x9FFF for c in s)
    has_ascii_or_punct = any(ord(c) < 0x100 or 0x2000 <= ord(c) <= 0x303F or 0xFF01 <= ord(c) <= 0xFF60 for c in s)
    if has_hangul and has_cjk and not has_ascii_or_punct:
        return False
    return True


def _trailing_text(extra):
    """PMX 结构之后多出来的字节：全零 → ""；能当成可打印文字（UTF-8 / UTF-16LE）→ 文字（最多 80 字）；
    都不是 → None。"""
    if not extra.strip(b"\0"):
        return ""
    # UTF-8：多字节规则本身很严格；剥离首尾 NUL 后要求无内部 NUL 且全部可打印
    try:
        s = extra.decode("utf-8").strip("\0 \r\n\t")
    except UnicodeDecodeError:
        s = ""
    if len(s) >= 4 and "\0" not in s and all(c.isprintable() or c in "\r\n\t" for c in s):
        return s[:80]
    # UTF-16LE：几乎任意偶数随机字节都能解码，必须结合字符集与脚本一致性做严格校验
    if len(extra) % 2 == 0:
        raw = extra[2:] if extra.startswith(b"\xff\xfe") else extra
        try:
            s = raw.decode("utf-16-le").strip("\0 \r\n\t")
        except UnicodeDecodeError:
            s = ""
        if _utf16_looks_text(s):
            return s[:80]
    return None


# ------------------------------------------------------------------ writer --
def _isize(count, signed=True):
    """按数量挑索引字节宽度。"""
    if signed:
        if count <= 127:
            return 1
        if count <= 32767:
            return 2
        return 4
    if count <= 255:
        return 1
    if count <= 65535:
        return 2
    return 4


class _W:
    def __init__(self):
        self.buf = bytearray()

    def i32(self, v):
        self.buf += struct.pack("<i", v)

    def u8(self, v):
        self.buf += struct.pack("<B", v)

    def u16(self, v):
        self.buf += struct.pack("<H", v)

    def f32(self, v):
        self.buf += struct.pack("<f", v)

    def text(self, s, enc):
        b = (s or "").encode("utf-16-le" if enc == 0 else "utf-8")
        self.i32(len(b))
        self.buf += b

    def idx(self, v, size, signed=True):
        if size == 1:
            self.buf += struct.pack("<b" if signed else "<B", v)
        elif size == 2:
            self.buf += struct.pack("<h" if signed else "<H", v)
        else:
            self.i32(v)


def write_pmx(model, path):
    m = model
    verts = m["vertices"]
    faces = m["faces"]
    mats = m["materials"]
    bones = m["bones"]
    morphs = m["morphs"]

    nv = len(verts)
    vi = _isize(nv + 1, signed=False)
    ti = _isize(len(m["textures"]) + 1)
    mi = _isize(len(mats) + 1)
    bi = _isize(len(bones) + 1)
    moi = _isize(len(morphs) + 1)
    ri = _isize(max(len(m.get("rigid_bodies") or []), 1) + 1)

    w = _W()
    enc = m.get("enc", MMD_ENC)
    add_uv = m.get("add_uv", 0)
    w.buf += b"PMX "
    w.f32(m.get("version", 2.0))
    w.u8(8)
    for b in (enc, add_uv, vi, ti, mi, bi, moi, ri):
        w.u8(b)
    w.text(m.get("name", "model"), enc)
    w.text(m.get("name_en", m.get("name", "model")), enc)
    w.text(m.get("comment", ""), enc)
    w.text(m.get("comment_en", ""), enc)

    w.i32(nv)
    head_st = struct.Struct("<8f")
    add_st = struct.Struct("<4f")
    bfmt = _IDX[bi]
    w0_st = struct.Struct("<B%sf" % bfmt)
    w1_st = struct.Struct("<B2%s2f" % bfmt)
    w2_st = struct.Struct("<B4%s5f" % bfmt)
    w3_st = struct.Struct("<B2%s11f" % bfmt)
    vchunks = []
    append = vchunks.append
    for v in verts:
        p, n, uv = v["pos"], v["normal"], v["uv"]
        append(head_st.pack(p[0], p[1], p[2], n[0], n[1], n[2], uv[0], uv[1]))
        if add_uv:
            au = v.get("add_uv") or ()
            for k in range(add_uv):
                if k < len(au):
                    a4 = au[k]
                    append(add_st.pack(a4[0], a4[1], a4[2], a4[3]))
                else:
                    append(add_st.pack(0.0, 0.0, 0.0, 0.0))
        wt = v["wtype"]
        bs = v["wbones"]
        ws = v["wweights"]
        edge = v.get("edge", 1.0)
        b0 = bs[0] if len(bs) > 0 and bs[0] >= 0 else 0
        if wt == 0:
            append(w0_st.pack(0, b0, edge))
        elif wt == 1:
            b1 = bs[1] if len(bs) > 1 and bs[1] >= 0 else 0
            append(w1_st.pack(1, b0, b1, ws[0] if ws else 0.0, edge))
        elif wt in (2, 4):
            b1 = bs[1] if len(bs) > 1 and bs[1] >= 0 else 0
            b2 = bs[2] if len(bs) > 2 and bs[2] >= 0 else 0
            b3 = bs[3] if len(bs) > 3 and bs[3] >= 0 else 0
            w0 = ws[0] if len(ws) > 0 else 0.0
            w1 = ws[1] if len(ws) > 1 else 0.0
            w2 = ws[2] if len(ws) > 2 else 0.0
            w3 = ws[3] if len(ws) > 3 else 0.0
            append(w2_st.pack(wt, b0, b1, b2, b3, w0, w1, w2, w3, edge))
        elif wt == 3:
            b1 = bs[1] if len(bs) > 1 and bs[1] >= 0 else 0
            w0 = ws[0] if ws else 0.0
            sd = v.get("sdef")
            if sd:
                c, r0, r1 = sd
                append(w3_st.pack(3, b0, b1, w0, c[0], c[1], c[2],
                                  r0[0], r0[1], r0[2], r1[0], r1[1], r1[2], edge))
            else:
                append(w3_st.pack(3, b0, b1, w0, 0.0, 0.0, 0.0,
                                  0.0, 0.0, 0.0, 0.0, 0.0, 0.0, edge))
        else:
            append(w0_st.pack(wt, b0, edge))
    if vchunks:
        w.buf += b"".join(vchunks)

    w.i32(len(faces))
    if faces:
        tc = _ARR[vi]
        arr = array.array(tc, faces)
        if arr.itemsize == vi:
            if sys.byteorder != "little":
                arr.byteswap()
            w.buf += arr.tobytes()
        else:
            f_st = struct.Struct("<" + _IDX[vi].upper())
            w.buf += b"".join(f_st.pack(f) for f in faces)

    w.i32(len(m["textures"]))
    for t in m["textures"]:
        w.text(t, enc)

    w.i32(len(mats))
    for mm in mats:
        w.text(mm["name"], enc)
        w.text(mm.get("name_en", mm["name"]), enc)
        for k in range(4):
            w.f32(mm["diffuse"][k])
        for k in range(3):
            w.f32(mm["specular"][k])
        w.f32(mm["shininess"])
        for k in range(3):
            w.f32(mm["ambient"][k])
        w.u8(mm["flag"])
        for k in range(4):
            w.f32(mm["edge_color"][k])
        w.f32(mm["edge_size"])
        w.idx(mm["tex"], ti)
        w.idx(mm["sph"], ti)
        w.u8(mm["sph_mode"])
        w.u8(mm["toon_flag"])
        # 宽度随 flag 变（见读取侧注释）：flag=1 → 1 字节内建 toon 号；
        # flag=0 → 纹理索引宽度。
        if mm["toon_flag"] == 0:
            w.idx(mm["toon"], ti)
        else:
            w.u8(mm["toon"])
        w.text(mm.get("memo", ""), enc)
        w.i32(mm["faces"])

    w.i32(len(bones))
    for b in bones:
        w.text(b["name"], enc)
        w.text(b.get("name_en", b["name"]), enc)
        for k in range(3):
            w.f32(b["pos"][k])
        w.idx(b["parent"], bi)
        w.i32(b.get("layer", 0))
        flag = b["flag"]
        w.u16(flag)
        if flag & 0x0001:
            w.idx(b["tail"], bi)
        else:
            for k in range(3):
                w.f32(b["tail"][k])
        if flag & 0x0100 or flag & 0x0200:
            # 与读取侧同理：付与親/付与率只写共通的一组。
            # 两个 flag 同开时两组值理应一致；万一不一致（旧版本写出的文件），
            # 以回転付与为准，避免丢信息。
            if flag & 0x0100:
                gp, gr = b["inherit_rot"]
            else:
                gp, gr = b["inherit_mov"]
            w.idx(gp, bi)
            w.f32(gr)
        if flag & 0x0400:
            for k in range(3):
                w.f32(b["fixed_axis"][k])
        if flag & 0x0800:
            for t in b["local_axis"]:
                for k in range(3):
                    w.f32(t[k])
        if flag & 0x2000:
            ext = b["external"]
            w.i32(ext if isinstance(ext, int) else (ext or (0,))[0])
        if flag & 0x0020:
            ik = b["ik"]
            w.idx(ik["target"], bi)
            w.i32(ik["iterations"])
            w.f32(ik["limit_angle"])
            w.i32(len(ik["links"]))
            for lk in ik["links"]:
                w.idx(lk["bone"], bi)
                if lk.get("min"):
                    w.u8(1)
                    for k in range(3):
                        w.f32(lk["min"][k])
                    for k in range(3):
                        w.f32(lk["max"][k])
                else:
                    w.u8(0)

    w.i32(len(morphs))
    vert_mo_st = struct.Struct("<%s3f" % _IDX[vi].upper())
    uv_mo_st = struct.Struct("<%s4f" % _IDX[vi].upper())
    for mo in morphs:
        w.text(mo["name"], enc)
        w.text(mo.get("name_en", mo["name"]), enc)
        w.u8(mo["panel"])
        kind = mo["kind"]
        w.u8(kind)
        offs = mo["offsets"]
        w.i32(len(offs))
        if kind == 1:
            if offs:
                w.buf += b"".join(vert_mo_st.pack(o[0], o[1][0], o[1][1], o[1][2]) for o in offs)
            continue
        if kind in (3, 4, 5, 6, 7):
            if offs:
                w.buf += b"".join(uv_mo_st.pack(o[0], o[1][0], o[1][1], o[1][2], o[1][3]) for o in offs)
            continue
        for off in offs:
            if kind == 2:
                w.idx(off[0], bi)
                for k in range(3):
                    w.f32(off[1][k])
                for k in range(4):
                    w.f32(off[2][k])
            elif kind == 8:
                w.idx(off[0], mi)
                w.u8(off[1])
                for x in off[2]:
                    w.f32(x)
            elif kind == 0 or kind == 9:
                w.idx(off[0], moi)
                w.f32(off[1])
            elif kind == 10:
                w.idx(off[0], ri)
                for k in range(3):
                    w.f32(off[1][k])
                for k in range(3):
                    w.f32(off[2][k])

    frames = m.get("frames") or []
    w.i32(len(frames))
    for fr in frames:
        w.text(fr["name"], enc)
        w.text(fr.get("name_en", fr["name"]), enc)
        w.u8(fr.get("special", 0))
        w.i32(len(fr["items"]))
        for t, i in fr["items"]:
            w.u8(t)
            w.idx(i, bi if t == 0 else moi)

    rbs = m.get("rigid_bodies") or []
    w.i32(len(rbs))
    for rb in rbs:
        w.text(rb["name"], enc)
        w.text(rb.get("name_en", rb["name"]), enc)
        w.idx(rb["bone"], bi)
        w.u8(rb["group"])
        w.u16(rb["mask"])
        w.u8(rb["shape"])
        for k in range(3):
            w.f32(rb["size"][k])
        for k in range(3):
            w.f32(rb["pos"][k])
        for k in range(3):
            w.f32(rb["rot"][k])
        w.f32(rb["mass"])
        w.f32(rb["move_damp"])
        w.f32(rb["rot_damp"])
        w.f32(rb["repulsion"])
        w.f32(rb["friction"])
        w.u8(rb["mode"])

    jts = m.get("joints") or []
    w.i32(len(jts))
    for j in jts:
        w.text(j["name"], enc)
        w.text(j.get("name_en", j["name"]), enc)
        w.u8(j["type"])
        w.idx(j["rb_a"], ri)
        w.idx(j["rb_b"], ri)
        for k in range(3):
            w.f32(j["pos"][k])
        for k in range(3):
            w.f32(j["rot"][k])
        for k in range(3):
            w.f32(j["move_min"][k])
        for k in range(3):
            w.f32(j["move_max"][k])
        rm = j.get("rot_min") or (0.0, 0.0, 0.0)
        rx = j.get("rot_max") or (0.0, 0.0, 0.0)
        for k in range(3):
            w.f32(rm[k])
        for k in range(3):
            w.f32(rx[k])
        for k in range(3):
            w.f32(j["spring_move"][k])
        for k in range(3):
            w.f32(j["spring_rot"][k])

    # PMX 2.1 需要写 SoftBody 计数（本转换器不支持 SoftBody，恒写 0）
    if m.get("version", 2.0) > 2.05:
        w.i32(0)

    with open(path, "wb") as f:
        f.write(w.buf)
    return len(w.buf)


# ------------------------------------------------------- 缠绕顺序自动判定 --
def detect_winding(positions, normals, faces, sample=4000, axis_sign=(1.0, 1.0, 1.0), scale=1.0):
    """判断三角形的缠绕方向是否与法线一致。

    positions: [(x,y,z), ...]
    normals  : [(x,y,z), ...]  与 positions 一一对应
    faces    : [i0,i1,i2, ...] 展平的索引
    axis_sign: 可选三轴镜像符号 (sx, sy, sz)，仅对抽样面应用，避免先全量变换所有顶点
    scale    : 可选统一缩放系数（与 axis_sign 一起还原 xf 后的退化面判定阈值）

    返回 (need_flip, agree, disagree)：
      need_flip=True 表示按现在的顺序算出来的几何法线与顶点法线相反，
      应该交换后两个索引。

    实测：PMX 与 glTF 的原始数据都是「从外面看逆时针」，几何法线与顶点法线同向。
    注意（2026-09-18）：这只对「未经手性修正的原始数据」成立。
    pmx2vrm 做镜面反射（改手性）之后，绕序会被颠倒，
    所以转换器里的 auto 判定必须用「反射后的数据」重新投票，
    那时会判「需要反转」——这是正确的，别因此改回不反转。
    以前硬编码「必须反转」是错的，会让模型在 MMD / VRM 查看器里被背面剔除，
    表现就是大面积镂空 + 轮廓线糊成一片黑。
    """
    n_tri = len(faces) // 3
    n_pos = len(positions)
    if n_tri == 0 or not normals or len(normals) < n_pos:
        return False, 0, 0
    step = 1 if n_tri <= sample else (n_tri + sample - 1) // sample
    sx, sy, sz = axis_sign
    px, py, pz = sx * scale, sy * scale, sz * scale
    use_xf = (px != 1.0 or py != 1.0 or pz != 1.0 or sx != 1.0 or sy != 1.0 or sz != 1.0)
    agree = disagree = 0
    for t in range(0, n_tri, step):
        i3 = t * 3
        a = faces[i3]
        b = faces[i3 + 1]
        c = faces[i3 + 2]
        if a >= n_pos or b >= n_pos or c >= n_pos:
            continue
        pa, pb, pc = positions[a], positions[b], positions[c]
        if use_xf:
            pax, pay, paz = pa[0] * px, pa[1] * py, pa[2] * pz
            e1x, e1y, e1z = pb[0] * px - pax, pb[1] * py - pay, pb[2] * pz - paz
            e2x, e2y, e2z = pc[0] * px - pax, pc[1] * py - pay, pc[2] * pz - paz
        else:
            pax, pay, paz = pa[0], pa[1], pa[2]
            e1x, e1y, e1z = pb[0] - pax, pb[1] - pay, pb[2] - paz
            e2x, e2y, e2z = pc[0] - pax, pc[1] - pay, pc[2] - paz
        gnx = e1y * e2z - e1z * e2y
        gny = e1z * e2x - e1x * e2z
        gnz = e1x * e2y - e1y * e2x
        if abs(gnx) + abs(gny) + abs(gnz) < 1e-12:
            continue
        na, nb, nc = normals[a], normals[b], normals[c]
        if use_xf:
            vnx = (na[0] + nb[0] + nc[0]) * sx
            vny = (na[1] + nb[1] + nc[1]) * sy
            vnz = (na[2] + nb[2] + nc[2]) * sz
        else:
            vnx = na[0] + nb[0] + nc[0]
            vny = na[1] + nb[1] + nc[1]
            vnz = na[2] + nb[2] + nc[2]
        d = gnx * vnx + gny * vny + gnz * vnz
        if d > 0:
            agree += 1
        elif d < 0:
            disagree += 1
    if agree + disagree == 0:
        return False, 0, 0
    return (disagree > agree), agree, disagree


# ------------------------------------------------------------- 空模型工具 --
def new_model(name="Model"):
    return {
        "version": 2.0, "enc": MMD_ENC, "add_uv": 0,
        "name": name, "name_en": name, "comment": "", "comment_en": "",
        "vertices": [], "faces": [], "textures": [], "materials": [],
        "bones": [], "morphs": [], "frames": [],
        "rigid_bodies": [], "joints": [],
    }


def strip_edges(model, force_double_sided=True):
    """去除 PMX 的黑色轮廓线（MMD 轮廓线 / edge line）。

    对输出到 MMD 后常见的“模型边缘出现黑边”问题，把材质的轮廓线标记、
    粗细、颜色 alpha 全部关闭，并把每个顶点的 edge 系数置 0。
    可选同时强制开启双面描绘，减少因背面剔除产生的黑缝/镂空。
    """
    for v in model.get("vertices", []):
        v["edge"] = 0.0
    for mm in model.get("materials", []):
        mm["flag"] = (mm.get("flag", 0x0F) & ~0x10)
        if force_double_sided:
            mm["flag"] |= 0x01
        mm["edge_size"] = 0.0
        ec = list(mm.get("edge_color") or (0.0, 0.0, 0.0, 1.0))
        while len(ec) < 4:
            ec.append(1.0)
        ec[3] = 0.0
        mm["edge_color"] = tuple(ec)
    return model


# ------------------------------------------------------- 文本编码转换工具 --
def convert_encoding(src, dst=None, enc=MMD_ENC, verbose=True):
    """把已有 PMX 的文本编码改成 enc（默认 UTF-16LE —— MMD 唯一认的编码）。

    用于修复早先版本导出的 UTF-8 PMX：MMD 会报
    「MMDではエンコード方式がUTF16のPMXファイルしか読み込めません」而拒绝载入。
    不传 dst 时写到同目录的 "<名字>_utf16.pmx"（不覆盖原文件）。
    返回 (输出路径, 字节数)。
    """
    model = read_pmx(src)
    old = model.get("enc", ENC_UTF8)
    model["enc"] = enc
    if dst is None:
        stem, _ext = os.path.splitext(src)
        dst = stem + ("_utf16.pmx" if enc == ENC_UTF16 else "_utf8.pmx")
    tmp = dst + ".tmp"
    n = write_pmx(model, tmp)
    # 回读校验：能完整解析、名称一致才认账，避免把文件改坏
    back = read_pmx(tmp)
    if back["name"] != model["name"] or back["consumed"] != back["filesize"]:
        os.remove(tmp)
        raise ValueError("改写后回读校验失败，未写入：%s" % src)
    os.replace(tmp, dst)
    if verbose:
        print("%-40s 编码 %d(%s) -> %d(%s)  %.2f MB" % (
            os.path.basename(src), old, "UTF-8" if old else "UTF-16LE",
            enc, "UTF-8" if enc else "UTF-16LE", n / 1048576.0))
    return dst, n


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(
        description="把 PMX 的文本编码改成 MMD 能读的那种（默认 UTF-16LE）")
    ap.add_argument("files", nargs="+", help="要处理的 .pmx")
    ap.add_argument("--enc", choices=("utf16", "utf8"), default="utf16",
                    help="目标编码，默认 utf16（MMD 只认这个）")
    ap.add_argument("-o", "--out", default=None, help="输出路径（仅限单个输入）")
    ap.add_argument("--in-place", action="store_true",
                    help="直接覆盖原文件（危险，建议先备份）")
    a = ap.parse_args()
    if a.out and len(a.files) > 1:
        ap.error("-o 只能配合单个输入文件使用")

    want = ENC_UTF16 if a.enc == "utf16" else ENC_UTF8
    for p in a.files:
        try:
            convert_encoding(p, a.out or (p if a.in_place else None), want)
        except Exception as e:
            print("失败 %s：%s" % (p, e))
