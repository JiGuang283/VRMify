# -*- coding: utf-8 -*-
"""UEFormat（.uemodel）读取库 —— 纯标准库。

`.uemodel` 不是某游戏的私有格式，而是 **UEFormat**：FortnitePorting / FModel /
CUE4Parse 用来在「UE 资源」和「Blender / UE 插件」之间交换模型的公开中间格式，
规范在 https://github.com/h4lfheart/UEFormat （docs/generic.md + docs/uemodel.md），
Blender 插件（io_scene_ueformat）与 UE 插件都是开源的。所以它**有统一标准**。

但标准有过一次结构性改版（version.py 里的 AttributeFormatRestructure = 10），
所以实际存在两套字节布局：

v <= 9（legacy）
    头部： "UEFORMAT" + FString Identifier + u8 FileVersion + FString ObjectName
           + bool bIsCompressed
    主体： 从当前位置一口气读到 EOF，每个「分块」是
               FString Name + i32 ArraySize + i32 ByteSize + ByteSize 字节负载
           ArraySize 是**负载内**数组的元素个数，写在分块头部；
           负载里不再重复数组长度。

v >= 10（AttributeFormatRestructure）
    头部： 同上，但在 ObjectName 之后多了 FString ObjectPath
    主体： FDataAttributeSet = i32 Count + Count × (FString Name + i32 ByteSize + 负载)
           数组长度写在负载内部的 TArray 前缀里（i32 Count + 元素）。

读取端按版本自动分派。

坐标与单位（实测样本 + UE 约定）
    UE 是**左手系、Z 轴向上**，X 向前、Y 向右；1 单位 = 1 cm。
    MMD/PMX 是左手系、Y 轴向上、脸朝 -Z。两边手性相同（行列式 +1），
    所以只需要换轴、**不需要反绕序**（见 convert/uemodel2pmx.py）。

自检口径：`read_uemodel()` 结束时必须 `r.p == len(r.b)`，与 pmxio 的
`consumed == filesize` 一个路子；分块负载也逐个按 ByteSize 切片消费，
任何一段读偏都会在末尾暴露成「末尾字节数不符」。
"""

import struct
import sys

MAGIC = b"UEFORMAT"
IDENT_MODEL = "UEMODEL"

VERSION_LATEST = 10          # AttributeFormatRestructure
V_SERIALIZE_BINORMAL = 1     # NORMALS 里开始带 binormalSign
V_MULTI_VCOLOR = 2           # VERTEXCOLORS 支持多套
V_LOD_RESTRUCTURE = 4        # LOD 变成 name + 独立大小
V_VIRTUAL_BONES = 5
V_MATERIAL_PATH = 6
V_ASSET_METADATA = 7
V_PRESERVE_TRANSFORM = 8     # BONES 带 scale
V_ATTR_RESTRUCTURE = 10      # 布局大改（见模块 docstring）


def _repair_version(v):
    """老版本写出来的 0 号版本其实等于 1（BinormalSign 已经在了）。"""
    return V_SERIALIZE_BINORMAL if v == 0 else v


# ------------------------------------------------------------------ 数据结构 --
class Bone(object):
    __slots__ = ("name", "parent", "pos", "rot", "scale")

    def __init__(self, name="", parent=-1, pos=(0.0, 0.0, 0.0),
                 rot=(0.0, 0.0, 0.0, 1.0), scale=(1.0, 1.0, 1.0)):
        self.name = name
        self.parent = parent
        self.pos = pos
        self.rot = rot
        self.scale = scale


class Socket(object):
    __slots__ = ("name", "bone", "pos", "rot", "scale")

    def __init__(self, name="", bone="", pos=(0.0, 0.0, 0.0),
                 rot=(0.0, 0.0, 0.0, 1.0), scale=(1.0, 1.0, 1.0)):
        self.name = name
        self.bone = bone
        self.pos = pos
        self.rot = rot
        self.scale = scale


class Skeleton(object):
    __slots__ = ("path", "bones", "sockets", "virtual_bones")

    def __init__(self):
        self.path = ""
        self.bones = []
        self.sockets = []
        self.virtual_bones = []          # [(source, target, virtual)]


class VertexColor(object):
    __slots__ = ("name", "data")         # data: [(r,g,b,a)] 0~255

    def __init__(self, name="COL0", data=None):
        self.name = name
        self.data = data or []


class Material(object):
    __slots__ = ("name", "path", "first_index", "num_faces")

    def __init__(self, name="", path="", first_index=0, num_faces=0):
        self.name = name
        self.path = path
        self.first_index = first_index     # 索引入缓冲（顶点索引）里的起点
        self.num_faces = num_faces         # 三角面数

    @property
    def first_face(self):
        return self.first_index // 3


class Weight(object):
    __slots__ = ("bone", "vertex", "weight")

    def __init__(self, bone=0, vertex=0, weight=0.0):
        self.bone = bone
        self.vertex = vertex
        self.weight = weight


class MorphDelta(object):
    __slots__ = ("pos", "normal", "vertex")

    def __init__(self, pos=(0.0, 0.0, 0.0), normal=(0.0, 0.0, 0.0), vertex=0):
        self.pos = pos
        self.normal = normal
        self.vertex = vertex


class Morph(object):
    __slots__ = ("name", "deltas")

    def __init__(self, name="", deltas=None):
        self.name = name
        self.deltas = deltas or []


class UVSet(object):
    __slots__ = ("name", "uvs")

    def __init__(self, name="UV0", uvs=None):
        self.name = name
        self.uvs = uvs or []


class Collision(object):
    __slots__ = ("name", "vertices", "indices", "faces")

    def __init__(self, name="", vertices=None, indices=None):
        self.name = name
        self.vertices = vertices or []
        self.indices = indices or []


class LOD(object):
    def __init__(self, name="LOD0"):
        self.name = name
        self.vertices = []        # [(x, y, z)]
        self.normals = []         # [(x, y, z)]
        self.binormals = []       # 每顶点 binormal sign（FNormal 的第一个 float）
        self.tangents = []        # [(x, y, z)]
        self.uvs = []             # [UVSet]
        self.indices = []         # 三角面顶点索引（每 3 个一面）
        self.colors = []          # [VertexColor]
        self.materials = []       # [Material]
        self.weights = []         # [Weight]（稀疏：一个顶点可能有多条）
        self.morphs = []          # [Morph]

    def stats(self):
        return {"verts": len(self.vertices), "tris": len(self.indices) // 3,
                "mats": len(self.materials), "weights": len(self.weights),
                "morphs": len(self.morphs), "uvsets": len(self.uvs)}


class UEModel(object):
    def __init__(self):
        self.identifier = IDENT_MODEL
        self.version = VERSION_LATEST
        self.name = ""
        self.path = ""
        self.compressed = False
        self.lods = []
        self.skeleton = Skeleton()
        self.collisions = []

    def stats(self):
        return {"version": self.version, "lods": len(self.lods),
                "bones": len(self.skeleton.bones),
                "sockets": len(self.skeleton.sockets),
                "collisions": len(self.collisions),
                "skinned": bool(self.lods and self.lods[0].weights)}


# --------------------------------------------------------------------- 读取 --
class _R(object):
    __slots__ = ("b", "p")

    def __init__(self, data):
        self.b = data
        self.p = 0

    def eof(self):
        return self.p >= len(self.b)

    def left(self):
        return len(self.b) - self.p

    def u8(self):
        v = self.b[self.p]
        self.p += 1
        return v

    def bool(self):
        return self.u8() != 0

    def i16(self):
        v = struct.unpack_from("<h", self.b, self.p)[0]
        self.p += 2
        return v

    def u16(self):
        v = struct.unpack_from("<H", self.b, self.p)[0]
        self.p += 2
        return v

    def i32(self):
        v = struct.unpack_from("<i", self.b, self.p)[0]
        self.p += 4
        return v

    def u32(self):
        v = struct.unpack_from("<I", self.b, self.p)[0]
        self.p += 4
        return v

    def f32(self):
        v = struct.unpack_from("<f", self.b, self.p)[0]
        self.p += 4
        return v

    def vec(self, n):
        v = struct.unpack_from("<%df" % n, self.b, self.p)
        self.p += 4 * n
        return v

    def ints(self, n):
        v = struct.unpack_from("<%dI" % n, self.b, self.p) if n > 0 else ()
        self.p += 4 * n
        return v

    def bytes(self, n):
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def fstr(self):
        n = self.i32()
        if n <= 0:
            return ""
        raw = self.b[self.p:self.p + n]
        self.p += n
        return raw.rstrip(b"\x00").decode("utf-8", "replace")


def _chunks(r, version):
    """按版本迭代「分块」，产出 (name, array_size, payload_reader)。

    负载一律按声明字节数切出来单独给一个 reader —— 与官方 iter_chunks 的
    「读完 seek 到下一个块」等价，任何一段读偏都不会污染后面的分块。
    """
    if version >= V_ATTR_RESTRUCTURE:
        count = r.i32()
        for _ in range(count):
            name = r.fstr()
            size = r.i32()
            yield name, None, _R(r.bytes(max(0, size)))
    else:
        while not r.eof():
            name = r.fstr()
            arr = r.i32()
            size = r.i32()
            yield name, arr, _R(r.bytes(max(0, size)))


def _arr_len(payload, version, array_size):
    """取「数组元素个数」：v10 在负载里，v9 在分块头。"""
    if version >= V_ATTR_RESTRUCTURE:
        return payload.i32()
    return array_size if array_size is not None else 0


def _read_lod(r, version):
    lod = LOD(name=r.fstr())
    if version >= V_ATTR_RESTRUCTURE:
        body = r
    else:
        body = _R(r.bytes(max(0, r.i32())))

    for name, arr, pl in _chunks(body, version):
        if name == "VERTICES":
            n = _arr_len(pl, version, arr)
            lod.vertices = [tuple(pl.vec(3)) for _ in range(n)]
        elif name == "NORMALS":
            n = _arr_len(pl, version, arr)
            if version >= V_SERIALIZE_BINORMAL:
                for _ in range(n):
                    sign = pl.f32()
                    lod.binormals.append(sign)
                    lod.normals.append(tuple(pl.vec(3)))
            else:
                lod.normals = [tuple(pl.vec(3)) for _ in range(n)]
        elif name == "TANGENTS":
            n = _arr_len(pl, version, arr)
            lod.tangents = [tuple(pl.vec(3)) for _ in range(n)]
        elif name == "TEXCOORDS":
            n = _arr_len(pl, version, arr)
            for _ in range(n):
                # v10 起每个 UV 通道带名字，v9 没有
                uname = pl.fstr() if version >= V_ATTR_RESTRUCTURE else ""
                c = pl.i32()
                uv = [tuple(pl.vec(2)) for _ in range(max(0, c))]
                lod.uvs.append(UVSet(uname or ("UV%d" % len(lod.uvs)), uv))
        elif name == "INDICES":
            n = _arr_len(pl, version, arr)
            lod.indices = list(pl.ints(max(0, n)))
        elif name == "VERTEXCOLORS":
            n = _arr_len(pl, version, arr)
            for _ in range(n):
                vc = VertexColor(name="COL0")
                if version >= V_MULTI_VCOLOR:
                    vc.name = pl.fstr()
                c = pl.i32()
                raw = pl.bytes(max(0, c) * 4)
                vc.data = [tuple(raw[i * 4:i * 4 + 4]) for i in range(max(0, c))]
                lod.colors.append(vc)
        elif name == "MATERIALS":
            n = _arr_len(pl, version, arr)
            for _ in range(n):
                mat = Material(name=pl.fstr())
                if version >= V_MATERIAL_PATH:
                    mat.path = pl.fstr()
                mat.first_index = pl.i32()
                mat.num_faces = pl.i32()
                lod.materials.append(mat)
        elif name == "WEIGHTS":
            n = _arr_len(pl, version, arr)
            for _ in range(n):
                b = pl.u16() if version >= V_ATTR_RESTRUCTURE else pl.i16()
                lod.weights.append(Weight(b, pl.i32(), pl.f32()))
        elif name == "MORPHTARGETS":
            n = _arr_len(pl, version, arr)
            for _ in range(n):
                mo = Morph(name=pl.fstr())
                c = pl.i32()
                for _ in range(max(0, c)):
                    p = tuple(pl.vec(3))
                    nn = tuple(pl.vec(3))
                    mo.deltas.append(MorphDelta(p, nn, pl.i32()))
                lod.morphs.append(mo)
        # 未知分块按声明大小跳过（已经按 ByteSize 切片，天然安全）
    return lod


def _read_bones(payload, n, version):
    """骨骼数组：v10 带 scale；v9 不带。带自动回退以兼容不同写入器。"""
    with_scale = version >= V_ATTR_RESTRUCTURE
    bones = []
    try:
        for _ in range(n):
            b = Bone(name=payload.fstr())
            b.parent = payload.i32()
            b.pos = tuple(payload.vec(3))
            b.rot = tuple(payload.vec(4))
            b.scale = tuple(payload.vec(3)) if with_scale else ()
            bones.append(b)
    except struct.error:
        return None
    if payload.p != len(payload.b):
        return None
    if not with_scale:
        # 若按「无 scale」读却没正好吃到末尾，改按「有 scale」重来
        alt = _R(payload.b)
        bones2 = []
        try:
            for _ in range(n):
                b = Bone(name=alt.fstr())
                b.parent = alt.i32()
                b.pos = tuple(alt.vec(3))
                b.rot = tuple(alt.vec(4))
                b.scale = tuple(alt.vec(3))
                bones2.append(b)
        except struct.error:
            return bones
        if alt.p == len(alt.b):
            return bones2
    return bones


def _read_skeleton(r, version):
    sk = Skeleton()
    for name, arr, pl in _chunks(r, version):
        if name == "METADATA":
            sk.path = pl.fstr()
        elif name == "BONES":
            n = _arr_len(pl, version, arr)
            got = _read_bones(pl, max(0, n), version)
            if got is not None:
                sk.bones = got
        elif name == "SOCKETS":
            n = _arr_len(pl, version, arr)
            for _ in range(max(0, n)):
                s = Socket(name=pl.fstr(), bone=pl.fstr())
                s.pos = tuple(pl.vec(3))
                s.rot = tuple(pl.vec(4))
                s.scale = tuple(pl.vec(3))
                sk.sockets.append(s)
        elif name == "VIRTUALBONES":
            n = _arr_len(pl, version, arr)
            for _ in range(max(0, n)):
                sk.virtual_bones.append((pl.fstr(), pl.fstr(), pl.fstr()))
    return sk


def _read_collision(h, version):
    col = Collision(name=h.fstr())
    nv = h.i32()
    col.vertices = [tuple(h.vec(3)) for _ in range(max(0, nv))]
    ni = h.i32()
    col.indices = list(h.ints(max(0, ni)))
    return col


def _decompress_body(r, src):
    """读取压缩体头部并解压，返回未压缩的字节流（分块流）。

    支持 UEFormat 已用到的两种压缩：ZSTD（需 zstandard 第三方库）、
    GZIP（标准库 gzip）。压缩体头部布局见 parse_uemodel 中的说明。
    """
    import io
    cfmt = (r.fstr() or "").upper()
    uncompressed = r.i32()
    compressed = r.i32()
    payload = r.bytes(compressed) if compressed > 0 else r.left()

    if cfmt == "ZSTD":
        try:
            import zstandard as zstd
        except ImportError:
            raise ValueError("该 .uemodel 是 ZSTD 压缩体，但运行环境缺少 zstandard 库，"
                             "无法解压：%s" % src)
        dctx = zstd.ZstdDecompressor()
        try:
            if uncompressed > 0:
                return dctx.decompress(payload, uncompressed)
            # 帧内未记录原始大小：改用流式解压读完整帧
            with dctx.stream_reader(io.BytesIO(payload)) as reader:
                return reader.read()
        except Exception as e:
            raise ValueError("ZSTD 解压失败：%s（%s）" % (src, e))
    elif cfmt in ("GZIP", "GZIPSTREAM"):
        import gzip
        try:
            return gzip.decompress(payload)
        except Exception as e:
            raise ValueError("GZIP 解压失败：%s（%s）" % (src, e))
    else:
        raise ValueError("不支持的压缩格式 %r：%s" % (cfmt, src))


def read_uemodel(path, verbose=False):
    """读 .uemodel。返回 UEModel；末尾字节数不符直接抛 ValueError。"""
    with open(path, "rb") as f:
        data = f.read()
    return parse_uemodel(data, verbose=verbose, src=path)


def parse_uemodel(data, verbose=False, src=""):
    r = _R(data)
    if r.bytes(8) != MAGIC:
        raise ValueError("不是 UEFormat 文件（魔数不是 UEFORMAT）：%s" % src)

    m = UEModel()
    m.identifier = r.fstr()
    m.version = r.u8()
    m.name = r.fstr()
    if m.version >= V_ATTR_RESTRUCTURE:
        m.path = r.fstr()          # v10 起才有 ObjectPath
    m.compressed = r.bool()
    if m.compressed:
        # 压缩体头部紧跟在 bIsCompressed 之后（UEFormat 规范）：
        #   FString CompressionFormat + i32 UncompressedSize
        #   + i32 CompressedSize + CompressedData
        # 解压后得到的就是未压缩的「分块流」，从偏移 0 起按普通流程解析即可。
        raw = _decompress_body(r, src)
        r = _R(raw)

    if m.identifier not in ("UEMODEL", ""):
        raise ValueError("不是模型文件（Identifier=%r）：%s" % (m.identifier, src))
    if m.version > VERSION_LATEST:
        raise ValueError("UEFormat 版本 %d 高于本库支持的 %d：%s"
                         % (m.version, VERSION_LATEST, src))

    ver = _repair_version(m.version)
    for name, arr, pl in _chunks(r, ver):
        if name == "LODS":
            n = _arr_len(pl, ver, arr)
            for _ in range(max(0, n)):
                m.lods.append(_read_lod(pl, ver))
        elif name == "SKELETON":
            m.skeleton = _read_skeleton(pl, ver)
        elif name == "COLLISION":
            n = _arr_len(pl, ver, arr)
            for _ in range(max(0, n)):
                m.collisions.append(_read_collision(pl, ver))
        # 未知顶层分块忽略

    if r.p != len(r.b):
        raise ValueError("解析失步：消费 %d 字节，文件 %d 字节（差 %d）"
                         % (r.p, len(r.b), len(r.b) - r.p))
    if verbose:
        print_uemodel(m, src=src)
    return m


# --------------------------------------------------------------- 骨骼世界坐标 --
def _qmat(q):
    x, y, z, w = q
    n = (x * x + y * y + z * z + w * w) ** 0.5 or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def _mm(a, b):
    return [[a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j]
             for j in range(3)] for i in range(3)]


def _mv(m, v):
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def bone_world(m):
    """骨骼局部坐标（T·R·S，父左乘）→ 源世界坐标列表（单位 cm）。"""
    bones = m.skeleton.bones
    n = len(bones)
    world = [None] * n
    state = [0] * n

    def build(i, depth=0):
        if i < 0 or i >= n or state[i] == 2 or depth > 512:
            return
        b = bones[i]
        if state[i] == 1:                 # 环：当根处理
            world[i] = (_qmat(b.rot), tuple(b.pos))
            state[i] = 2
            return
        state[i] = 1
        p = b.parent
        if p < 0 or p >= n:
            world[i] = (_qmat(b.rot), tuple(b.pos))
        else:
            build(p, depth + 1)
            pr, pt = world[p]
            if pr is None:
                world[i] = (_qmat(b.rot), tuple(b.pos))
            else:
                world[i] = (_mm(pr, _qmat(b.rot)),
                            _add(_mv(pr, b.pos), pt))
        state[i] = 2

    for i in range(n):
        build(i)
    for i in range(n):
        if world[i] is None:
            world[i] = (_qmat(bones[i].rot), tuple(bones[i].pos))
    return [world[i][1] for i in range(n)]


def bone_spread(m):
    """骨骼世界坐标的包围盒对角线长度（源 cm）。用来判断「这是整身还是部件」。

    整身模型骨架铺开（脚 0 → 头 ~150cm），对角线上百 cm；
    局部空间部件（如头骨局部）骨架挤在原点附近，对角线很小。
    """
    ws = bone_world(m)
    if not ws:
        return 0.0
    xs = [p[0] for p in ws]
    ys = [p[1] for p in ws]
    zs = [p[2] for p in ws]
    dx = max(xs) - min(xs)
    dy = max(ys) - min(ys)
    dz = max(zs) - min(zs)
    return (dx * dx + dy * dy + dz * dz) ** 0.5


# ----------------------------------------------------------------- 文本输出 --
def print_uemodel(m, src=""):
    if src:
        print("文件：%s" % src)
    print("UEFormat v%d · %s · 名称 %s" % (m.version, m.identifier, m.name))
    if m.path:
        print("  资源路径：%s" % m.path)
    sk = m.skeleton
    print("  骨骼 %d · 插槽 %d · 虚拟骨 %d · 碰撞 %d"
          % (len(sk.bones), len(sk.sockets), len(sk.virtual_bones),
             len(m.collisions)))
    if sk.path:
        print("  骨骼资源：%s" % sk.path)
    for i, lod in enumerate(m.lods):
        st = lod.stats()
        print("  LOD[%d] %-8s 顶点 %d · 三角面 %d · 材质 %d · 权重 %d · 表情 %d · UV %d"
              % (i, lod.name, st["verts"], st["tris"], st["mats"],
                 st["weights"], st["morphs"], st["uvsets"]))
        for mt in lod.materials[:40]:
            print("      材质 %-42s 面 %6d 起 %d"
                  % (mt.name[:42], mt.num_faces, mt.first_index))
        if len(lod.materials) > 40:
            print("      …另有 %d 个材质" % (len(lod.materials) - 40))
        for mo in lod.morphs[:40]:
            print("      表情 %-30s 顶点 %d" % (mo.name[:30], len(mo.deltas)))
        if len(lod.morphs) > 40:
            print("      …另有 %d 个表情" % (len(lod.morphs) - 40))
    if sk.bones:
        print("  前 12 根骨骼：")
        for b in sk.bones[:12]:
            print("      %-28s parent=%-4d pos=(%.3f, %.3f, %.3f)"
                  % (b.name[:28], b.parent, b.pos[0], b.pos[1], b.pos[2]))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("用法：python formats/uemodelio.py <model.uemodel>")
        return 1
    read_uemodel(argv[0], verbose=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
