# -*- coding: utf-8 -*-
"""最小合成人形二进制模型构建器：.psk/.pskx、.uemodel（v9/v10 + 未压缩/GZIP/ZSTD）、.xps（Generic2/旧版）。

供单元测试（tests/test_formats.py、tests/test_pipeline_formats.py）与发布冒烟（tools/smoke_exe.py）复用，
所有模型均带完整人形骨架、可识别贴图与基础表情/头发链，能直通 pipeline 产出通过官方 Schema 的 VRM。
"""
import gzip
import json
import os
import struct

from formats import vrmio

# 通用人形骨骼表：(索引, 名称族 key, 父骨骼下标, 逻辑世界坐标 cm: (x_left, y_up, z_front))
_RIG = [
    ("root", -1, (0.0, 0.0, 0.0)),
    ("pelvis", 0, (0.0, 90.0, 0.0)),
    ("spine", 1, (0.0, 102.0, 0.0)),
    ("chest", 2, (0.0, 122.0, 0.0)),
    ("neck", 3, (0.0, 138.0, 0.0)),
    ("head", 4, (0.0, 148.0, 0.0)),
    ("l_clav", 3, (5.0, 134.0, 0.0)),
    ("l_uarm", 6, (14.0, 134.0, 0.0)),
    ("l_larm", 7, (34.0, 120.0, 0.0)),
    ("l_hand", 8, (54.0, 106.0, 0.0)),
    ("r_clav", 3, (-5.0, 134.0, 0.0)),
    ("r_uarm", 10, (-14.0, 134.0, 0.0)),
    ("r_larm", 11, (-34.0, 120.0, 0.0)),
    ("r_hand", 12, (-54.0, 106.0, 0.0)),
    ("l_thigh", 1, (10.0, 88.0, 0.0)),
    ("l_calf", 14, (10.0, 48.0, 0.0)),
    ("l_foot", 15, (10.0, 8.0, 0.0)),
    ("l_toe", 16, (10.0, 2.0, 12.0)),
    ("r_thigh", 1, (-10.0, 88.0, 0.0)),
    ("r_calf", 18, (-10.0, 48.0, 0.0)),
    ("r_foot", 19, (-10.0, 8.0, 0.0)),
    ("r_toe", 20, (-10.0, 2.0, 12.0)),
    ("hair1", 5, (0.0, 152.0, -10.0)),
    ("hair2", 22, (0.0, 132.0, -12.0)),
]

_BIP_NAMES = {
    "root": "Root", "pelvis": "Bip001Pelvis", "spine": "Bip001Spine", "chest": "Bip001Spine2",
    "neck": "Bip001Neck", "head": "Bip001Head",
    "l_clav": "Bip001LClavicle", "l_uarm": "Bip001LUpperArm", "l_larm": "Bip001LForearm", "l_hand": "Bip001LHand",
    "r_clav": "Bip001RClavicle", "r_uarm": "Bip001RUpperArm", "r_larm": "Bip001RForearm", "r_hand": "Bip001RHand",
    "l_thigh": "Bip001LThigh", "l_calf": "Bip001LCalf", "l_foot": "Bip001LFoot", "l_toe": "Bip001LToe0",
    "r_thigh": "Bip001RThigh", "r_calf": "Bip001RCalf", "r_foot": "Bip001RFoot", "r_toe": "Bip001RToe0",
    "hair1": "Hair_Back_01", "hair2": "Hair_Back_02",
}

_XPS_NAMES = {
    "root": "root ground", "pelvis": "root hips", "spine": "spine lower", "chest": "spine middle",
    "neck": "head neck lower", "head": "head neck upper",
    "l_clav": "arm left shoulder", "l_uarm": "arm left upper arm", "l_larm": "arm left elbow", "l_hand": "arm left wrist",
    "r_clav": "arm right shoulder", "r_uarm": "arm right upper arm", "r_larm": "arm right elbow", "r_hand": "arm right wrist",
    "l_thigh": "leg left thigh", "l_calf": "leg left knee", "l_foot": "leg left ankle", "l_toe": "leg left toes",
    "r_thigh": "leg right thigh", "r_calf": "leg right knee", "r_foot": "leg right ankle", "r_toe": "leg right toes",
    "hair1": "hair back 01", "hair2": "hair back 02",
}

# (骨骼下标, 半边长 cm, 材质下标: 0=body 1=head)
_PARTS_FULL = [
    (1, 10.0, 0), (3, 12.0, 0), (5, 9.0, 1),
    (7, 5.0, 0), (8, 4.0, 0), (9, 3.5, 0), (11, 5.0, 0), (12, 4.0, 0), (13, 3.5, 0),
    (14, 6.0, 0), (15, 5.0, 0), (16, 4.0, 0),
    (18, 6.0, 0), (19, 5.0, 0), (20, 4.0, 0),
    (22, 4.0, 1), (23, 3.0, 1),
]
_PARTS_HEAD_ONLY = [(5, 9.0, 0), (22, 4.0, 0)]

# 单位立方体（外法线，右手系 CCW 三角形）
_CUBE_CORNERS = [
    (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1),
    (-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
]
_CUBE_TRIS = [
    (0, 1, 2), (0, 2, 3),   # +Z
    (5, 4, 7), (5, 7, 6),   # -Z
    (4, 0, 3), (4, 3, 7),   # -X
    (1, 5, 6), (1, 6, 2),   # +X
    (3, 2, 6), (3, 6, 7),   # +Y
    (4, 5, 1), (4, 1, 0),   # -Y
]


def _write_solid_png(path, rgba=(180, 150, 130, 255), size=8):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    row = bytes(rgba) * size
    with open(path, "wb") as f:
        f.write(vrmio.encode_png(size, size, [row] * size))


def _box_mesh(parts, bone_pos, xform):
    """按部件列表生成 (points, normals, uvs, tris_by_mat, weights, head_v0)。"""
    pts, nrms, uvs, weights = [], [], [], []
    tris_by_mat = {}
    head_v0 = 0
    for bi, half, mi in parts:
        base = len(pts)
        if bi == 5:
            head_v0 = base
        cx, cy, cz = bone_pos[bi]
        for k, (dx, dy, dz) in enumerate(_CUBE_CORNERS):
            p = xform((cx + dx * half, cy + dy * half, cz + dz * half))
            inv = 1.0 / (3.0 ** 0.5)
            n = xform((dx * inv, dy * inv, dz * inv))
            pts.append(p)
            nrms.append(n)
            uvs.append(((k & 1) * 0.8 + 0.1, ((k >> 1) & 1) * 0.8 + 0.1))
            weights.append((bi, base + k, 1.0))
        bucket = tris_by_mat.setdefault(mi, [])
        for a, b, c in _CUBE_TRIS:
            bucket.append((base + a, base + b, base + c))
    return pts, nrms, uvs, tris_by_mat, weights, head_v0


# ------------------------------------------------------------------ PSK/PSKX --
def _psk_section(name, data_size, data_count, body, flags=1999801):
    hdr = name.encode("ascii").ljust(20, b"\x00")[:20]
    return hdr + struct.pack("<iii", flags, data_size, data_count) + body


def write_psk(path, with_texture=True, face32=False, extra_header=False):
    """写出最小人形二进制 .psk / .pskx，返回路径。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # psk2pmx: (x, y, z)_psk -> (x, z, y)_pmx（PMX 前为 -Z），故 p_psk = (x_left, -z_front, y_up)
    xf = lambda p: (p[0], -p[2], p[1])
    bpos_logic = [p for _, _, p in _RIG]
    bpos_psk = [xf(p) for p in bpos_logic]
    pts, nrms, uvs, tris_by_mat, weights, head_v0 = _box_mesh(_PARTS_FULL, bpos_logic, xf)

    wedges = []
    faces = []
    for mi in sorted(tris_by_mat):
        w_map = {}
        for a, b, c in tris_by_mat[mi]:
            tri_w = []
            for vi in (a, b, c):
                wi = w_map.get(vi)
                if wi is None:
                    wi = len(wedges)
                    w_map[vi] = wi
                    u, v = uvs[vi]
                    wedges.append((vi, u, v, mi))
                tri_w.append(wi)
            faces.append((tri_w[0], tri_w[1], tri_w[2], mi))

    buf = bytearray()
    if extra_header:
        buf += _psk_section("ACTRHEAD", 0, 0, b"", flags=20220723)
    buf += _psk_section("ACTRHEAD", 0, 0, b"")
    buf += _psk_section("PNTS0000", 12, len(pts), b"".join(struct.pack("<3f", *p) for p in pts))
    buf += _psk_section("VTXW0000", 16, len(wedges),
                        b"".join(struct.pack("<IffI", pi, u, v, mi) for pi, u, v, mi in wedges))
    if face32:
        buf += _psk_section("FACE3200", 18, len(faces),
                            b"".join(struct.pack("<3IBBi", a, b, c, mi, 0, 1) for a, b, c, mi in faces))
    else:
        buf += _psk_section("FACE0000", 12, len(faces),
                            b"".join(struct.pack("<3HBBi", a, b, c, mi, 0, 1) for a, b, c, mi in faces))

    mat_names = ["M_Body", "M_Head"]
    mat_body = b"".join(nm.encode("ascii").ljust(64, b"\x00")[:64] + struct.pack("<6i", i, 0, 0, 0, 0, 0)
                        for i, nm in enumerate(mat_names))
    buf += _psk_section("MATT0000", 88, len(mat_names), mat_body)

    child_cnt = [0] * len(_RIG)
    for _, par, _ in _RIG:
        if par >= 0:
            child_cnt[par] += 1
    bone_body = bytearray()
    for i, (key, par, _) in enumerate(_RIG):
        nm = _BIP_NAMES[key].encode("ascii").ljust(64, b"\x00")[:64]
        p = bpos_psk[i]
        loc = p if par < 0 else (p[0] - bpos_psk[par][0], p[1] - bpos_psk[par][1], p[2] - bpos_psk[par][2])
        bone_body += nm + struct.pack("<3i4f3ff3f", 0, child_cnt[i], par,
                                      0.0, 0.0, 0.0, 1.0, loc[0], loc[1], loc[2], 1.0, 1.0, 1.0, 1.0)
    buf += _psk_section("REFSKELT", 120, len(_RIG), bytes(bone_body))
    buf += _psk_section("RAWWEIGHTS", 12, len(weights),
                        b"".join(struct.pack("<fii", wt, vi, bi) for bi, vi, wt in weights))
    buf += _psk_section("VTXNORMS", 12, len(nrms), b"".join(struct.pack("<3f", *n) for n in nrms))
    buf += _psk_section("VERTEXCOLOR", 4, len(pts), bytes([255, 255, 255, 255]) * len(pts))
    # 1 个基础表情（MRPHINFO + MRPHDATA）
    m_info = b"blink".ljust(64, b"\x00") + struct.pack("<i", 2)
    m_data = (struct.pack("<3f3fi", 0.0, 0.0, -1.5, 0.0, 0.0, 0.0, head_v0)
              + struct.pack("<3f3fi", 0.0, 0.0, -1.5, 0.0, 0.0, 0.0, head_v0 + 1))
    buf += _psk_section("MRPHINFO", 68, 1, m_info)
    buf += _psk_section("MRPHDATA", 28, 2, m_data)

    with open(path, "wb") as f:
        f.write(buf)
    if with_texture:
        folder = os.path.dirname(os.path.abspath(path))
        _write_solid_png(os.path.join(folder, "M_Body.png"), (170, 140, 120, 255))
        _write_solid_png(os.path.join(folder, "M_Head.png"), (220, 190, 175, 255))
    return path


# ------------------------------------------------------------------ UEModel --
def _fstr(s):
    raw = (s or "").encode("utf-8")
    return struct.pack("<i", len(raw)) + raw


def _ue_chunks(items, version):
    """items: [(name, array_size_or_None, payload_bytes), ...] -> bytes。"""
    out = bytearray()
    if version >= 10:
        out += struct.pack("<i", len(items))
        for nm, _arr, pl in items:
            out += _fstr(nm) + struct.pack("<i", len(pl)) + pl
    else:
        for nm, arr, pl in items:
            out += _fstr(nm) + struct.pack("<ii", arr or 0, len(pl)) + pl
    return bytes(out)


def write_uemodel(path, version=10, compress=None, part_only=False, with_texture=True):
    """写出最小人形二进制 .uemodel（支持 v9/v10，未压缩 / GZIP / ZSTD，及部件模型）。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # uemodel2pmx: (x, y, z)_ue -> (x, z, -y)_pmx，故 p_ue = (x_left, z_front, y_up)
    xf = lambda p: (p[0], p[2], p[1])
    bpos_logic = [p for _, _, p in _RIG]
    bpos_ue = [xf(p) for p in bpos_logic]
    parts = _PARTS_HEAD_ONLY if part_only else _PARTS_FULL
    pts, nrms, uvs, tris_by_mat, weights, head_v0 = _box_mesh(parts, bpos_logic, xf)

    indices = []
    mat_specs = []
    mat_labels = ["MI_Head"] if part_only else ["MI_Body", "MI_Head"]
    for mi in sorted(tris_by_mat):
        first = len(indices)
        for a, b, c in tris_by_mat[mi]:
            indices.extend((a, b, c))
        mat_specs.append((mat_labels[mi], "/Game/Mats/" + mat_labels[mi], first, len(tris_by_mat[mi])))

    def pref(n, body):
        return (struct.pack("<i", n) + body) if version >= 10 else body

    v_pl = pref(len(pts), b"".join(struct.pack("<3f", *p) for p in pts))
    n_pl = pref(len(nrms), b"".join(struct.pack("<4f", 1.0, *n) for n in nrms))
    uv_body = (_fstr("UV0") if version >= 10 else b"") + struct.pack("<i", len(uvs)) + b"".join(
        struct.pack("<2f", u, v) for u, v in uvs)
    uv_pl = pref(1, uv_body)
    idx_pl = pref(len(indices), struct.pack("<%dI" % len(indices), *indices))
    vc_body = _fstr("COL0") + struct.pack("<i", len(pts)) + bytes([255, 255, 255, 255]) * len(pts)
    vc_pl = pref(1, vc_body)
    mat_pl = pref(len(mat_specs), b"".join(
        _fstr(nm) + _fstr(mp) + struct.pack("<ii", fi, nf) for nm, mp, fi, nf in mat_specs))
    w_fmt = "<Hif" if version >= 10 else "<hif"
    w_pl = pref(len(weights), b"".join(struct.pack(w_fmt, bi, vi, wt) for bi, vi, wt in weights))
    m_body = (_fstr("eyeBlinkLeft") + struct.pack("<i", 2)
              + struct.pack("<3f3fi", 0.0, 0.0, -1.5, 0.0, 0.0, 0.0, head_v0)
              + struct.pack("<3f3fi", 0.0, 0.0, -1.5, 0.0, 0.0, 0.0, head_v0 + 1))
    m_pl = pref(1, m_body)

    lod_chunks = _ue_chunks([
        ("VERTICES", len(pts), v_pl),
        ("NORMALS", len(nrms), n_pl),
        ("TEXCOORDS", 1, uv_pl),
        ("INDICES", len(indices), idx_pl),
        ("VERTEXCOLORS", 1, vc_pl),
        ("MATERIALS", len(mat_specs), mat_pl),
        ("WEIGHTS", len(weights), w_pl),
        ("MORPHTARGETS", 1, m_pl),
    ], version)
    lod_entry = _fstr("LOD0") + (lod_chunks if version >= 10 else (struct.pack("<i", len(lod_chunks)) + lod_chunks))
    lods_pl = pref(1, lod_entry)

    # 骨骼（v10 带 scale，v9 不带 scale）
    rig_slice = _RIG[:6] + _RIG[22:] if part_only else _RIG
    # 重建父索引映射（part_only 保持原局部拓扑）
    orig_to_new = {orig_i: new_i for new_i, orig_i in enumerate(
        (list(range(6)) + [22, 23]) if part_only else range(len(_RIG)))}
    bone_items = bytearray()
    for orig_i, new_i in sorted(orig_to_new.items()):
        key, par, _ = _RIG[orig_i]
        p = bpos_ue[orig_i]
        loc = p if par < 0 else (p[0] - bpos_ue[par][0], p[1] - bpos_ue[par][1], p[2] - bpos_ue[par][2])
        new_par = orig_to_new.get(par, -1) if par >= 0 else -1
        bone_items += _fstr(_BIP_NAMES[key]) + struct.pack("<i3f4f", new_par, loc[0], loc[1], loc[2], 0.0, 0.0, 0.0, 1.0)
        if version >= 10:
            bone_items += struct.pack("<3f", 1.0, 1.0, 1.0)
    if part_only:
        # 修正 part_only 权重骨骼索引到 rig_slice
        w_pl = pref(len(weights), b"".join(
            struct.pack(w_fmt, orig_to_new[bi], vi, wt) for bi, vi, wt in weights))
        lod_chunks = _ue_chunks([
            ("VERTICES", len(pts), v_pl), ("NORMALS", len(nrms), n_pl),
            ("TEXCOORDS", 1, uv_pl), ("INDICES", len(indices), idx_pl),
            ("MATERIALS", len(mat_specs), mat_pl), ("WEIGHTS", len(weights), w_pl),
        ], version)
        lod_entry = _fstr("LOD0") + (lod_chunks if version >= 10 else (struct.pack("<i", len(lod_chunks)) + lod_chunks))
        lods_pl = pref(1, lod_entry)

    sk_chunks = _ue_chunks([
        ("METADATA", 0, _fstr("/Game/Skel/SK_Synth")),
        ("BONES", len(orig_to_new), pref(len(orig_to_new), bytes(bone_items))),
    ], version)
    body = _ue_chunks([
        ("LODS", 1, lods_pl),
        ("SKELETON", 0, sk_chunks),
    ], version)

    hdr = bytearray(b"UEFORMAT")
    hdr += _fstr("UEMODEL")
    hdr += struct.pack("<B", version)
    hdr += _fstr(os.path.splitext(os.path.basename(path))[0])
    if version >= 10:
        hdr += _fstr("/Game/Models/Synth")
    if compress:
        cfmt = compress.upper()
        if cfmt == "GZIP":
            comp = gzip.compress(body)
        elif cfmt == "ZSTD":
            import zstandard as zstd
            comp = zstd.ZstdCompressor().compress(body)
        else:
            raise ValueError(compress)
        hdr += struct.pack("<B", 1) + _fstr(cfmt) + struct.pack("<ii", len(body), len(comp)) + comp
    else:
        hdr += struct.pack("<B", 0) + body

    with open(path, "wb") as f:
        f.write(hdr)

    if with_texture:
        folder = os.path.dirname(os.path.abspath(path))
        for nm, rgb in (("MI_Body", (160, 145, 130, 255)), ("MI_Head", (230, 200, 185, 255))):
            if nm not in mat_labels:
                continue
            tname = "T_" + nm[3:]
            _write_solid_png(os.path.join(folder, tname + ".png"), rgb)
            with open(os.path.join(folder, nm + ".json"), "w", encoding="utf-8") as f:
                json.dump({"Textures": {"MainTex": "/Game/Tex/%s.%s" % (tname, tname)}}, f)
    return path


# ------------------------------------------------------------------ XPS ------
def _xps_str(s):
    raw = (s or "").encode("utf-8")
    n = len(raw)
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    out += raw
    return bytes(out)


def write_xps(path, legacy=False, with_texture=True):
    """写出最小人形二进制 .xps（Generic Item 2 v3.15 或旧版 XNALara）。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # xps2pmx: (x, y, z)_xps -> (x, y, -z)_pmx（单位 m），故 p_xps = (x_left/100, y_up/100, z_front/100)
    xf = lambda p: (p[0] / 100.0, p[1] / 100.0, p[2] / 100.0)
    bpos_logic = [p for _, _, p in _RIG]
    pts, nrms, uvs, tris_by_mat, weights, _ = _box_mesh(_PARTS_FULL, bpos_logic, xf)
    w_by_v = {vi: bi for bi, vi, _ in weights}

    buf = bytearray()
    if not legacy:
        buf += struct.pack("<IHH", 323232, 3, 15)
        buf += _xps_str("XNAaraL")
        buf += struct.pack("<I", 0)
        buf += _xps_str("tester") + _xps_str("host") + _xps_str("synth.xps")

    # 24 根人形/头发骨 + 1 根 unused 占位骨
    all_bones = [(_XPS_NAMES[k], par, xf(pos)) for k, par, pos in _RIG] + [("unused helper", 0, (0.0, 0.0, 0.0))]
    buf += struct.pack("<I", len(all_bones))
    for nm, par, pos in all_bones:
        buf += _xps_str(nm) + struct.pack("<H3f", 0xFFFF if par < 0 else par, *pos)

    meshes = [("body", 0, "body_d.png"), ("head", 1, "head_d.png")]
    buf += struct.pack("<I", len(meshes))
    for mname, mi, tname in meshes:
        tris = tris_by_mat[mi]
        used = sorted({vi for tri in tris for vi in tri})
        vmap = {vi: k for k, vi in enumerate(used)}
        buf += _xps_str(mname)
        buf += struct.pack("<II", 1, 1 if with_texture else 0)
        if with_texture:
            buf += _xps_str(tname) + struct.pack("<I", 0)
        buf += struct.pack("<I", len(used))
        for vi in used:
            bi = w_by_v[vi]
            buf += struct.pack("<3f3f4B2f", *pts[vi], *nrms[vi], 255, 255, 255, 255, *uvs[vi])
            if legacy:
                buf += struct.pack("<4f", 1.0, 0.0, 0.0, 1.0)    # 切线
                buf += struct.pack("<4H4f", bi, 0, 0, 0, 1.0, 0.0, 0.0, 0.0)
            else:
                buf += struct.pack("<H4H4f", 4, bi, 0, 0, 0, 1.0, 0.0, 0.0, 0.0)
        buf += struct.pack("<I", len(tris))
        for a, b, c in tris:
            buf += struct.pack("<3I", vmap[a], vmap[b], vmap[c])

    with open(path, "wb") as f:
        f.write(buf)
    if with_texture:
        folder = os.path.dirname(os.path.abspath(path))
        _write_solid_png(os.path.join(folder, "body_d.png"), (155, 135, 125, 255))
        _write_solid_png(os.path.join(folder, "head_d.png"), (225, 195, 180, 255))
    return path
