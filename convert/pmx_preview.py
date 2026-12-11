# -*- coding: utf-8 -*-
"""原始 PMX 忠实预览 GLB 构建器（直通几何、原始骨骼树、材质与顶点表情，不做 VRM 二次修正）。

专为「只转 PMX」与原样 PMX 检视设计：
  * 严格执行 DirectX 左手系（-Z 正面、CW 正面）→ glTF 右手系（+Z 正面、CCW 正面）的固定坐标映射
    （Z 取反 + 固定反转三角形绕序），绝不自动翻转朝向、绝不自动猜测绕序、绝不摆 T-pose；
    若源 PMX 朝向反了或面片翻面，预览会如实暴露。
  * 保留 PMX 全部原始骨骼与层级（含 IK、付与骨、控制骨、日文名、unused 骨），支持无骨道具/散件。
  * 复用 MaterialBuilder 的 VRMC_materials_mtoon（还原 PMX toon、加算 matcap、自身双面与描边），
    但不裁剪 alpha=0 材质、不强制覆盖双面、不套用 VRM 规则。
  * 不写入 VRMC_vrm / VRMC_springBone；PMX 统计元信息写入 asset.extras.pmx 供预览器展示。
"""
import math
import os

from convert.vrmconv import expressions, mesh, skeleton
from convert.vrmconv.materials import MaterialBuilder
from formats import pmxio, vrmio

MMD_TO_METER = 0.08
_HEAD_NAMES = frozenset({"頭", "head", "bip01 head", "mixamorig:head"})


def _safe_parents(bones):
    """返回每根 PMX 骨骼的安全父索引（越界、自环或循环引用时回退到 -1 根节点）。"""
    nb = len(bones)
    parents = []
    for i, b in enumerate(bones):
        p = b.get("parent", -1)
        parents.append(p if (isinstance(p, int) and 0 <= p < nb and p != i) else -1)
    for i in range(nb):
        seen = {i}
        cur = parents[i]
        while cur >= 0:
            if cur in seen:
                parents[i] = -1
                break
            seen.add(cur)
            cur = parents[cur]
    return parents


def _collect_vertex_morphs(morphs):
    """提取所有含顶点偏移的 PMX 表情（支持顶点表情 kind=1 与组合表情 kind=0 递归展开）。"""
    n = len(morphs)
    cache = {}

    def expand(idx, stack):
        if idx in cache:
            return cache[idx]
        if idx < 0 or idx >= n or idx in stack:
            return {}
        mo = morphs[idx]
        kind = mo.get("kind")
        offs = mo.get("offsets") or ()
        if kind == 1:
            d = {}
            for vi, off in offs:
                dx, dy, dz = off
                if dx or dy or dz:
                    if vi in d:
                        ox, oy, oz = d[vi]
                        d[vi] = (ox + dx, oy + dy, oz + dz)
                    else:
                        d[vi] = (dx, dy, dz)
            cache[idx] = d
            return d
        if kind == 0:
            stack.add(idx)
            d = {}
            for sub, rate in offs:
                if not rate:
                    continue
                sd = expand(sub, stack)
                for vi, (dx, dy, dz) in sd.items():
                    rx, ry, rz = dx * rate, dy * rate, dz * rate
                    if vi in d:
                        ox, oy, oz = d[vi]
                        d[vi] = (ox + rx, oy + ry, oz + rz)
                    else:
                        d[vi] = (rx, ry, rz)
            stack.discard(idx)
            cache[idx] = d
            return d
        cache[idx] = {}
        return {}

    out = []
    for i, mo in enumerate(morphs):
        if mo.get("kind") not in (0, 1):
            continue
        deltas = expand(i, set())
        if deltas:
            out.append((mo.get("name") or ("morph_%d" % i), deltas))
    return out


def _height_mmd_units(verts, faces):
    """计算参与渲染顶点的 PMX 原始高度（MMD 单位）。"""
    nvert = len(verts)
    if not nvert:
        return 0.0
    used = {i for i in faces if 0 <= i < nvert}
    if getattr(verts, "is_compact", False):
        pnu = verts.pnu
        if not used or len(used) == nvert:
            ys = pnu[1::8]
            return float(max(ys) - min(ys)) if ys else 0.0
        ymin, ymax = math.inf, -math.inf
        for i in used:
            y = pnu[i * 8 + 1]
            if y < ymin:
                ymin = y
            if y > ymax:
                ymax = y
        return float(ymax - ymin) if ymax >= ymin else 0.0
    ys = [verts[i]["pos"][1] for i in (used or range(nvert))]
    return float(max(ys) - min(ys)) if ys else 0.0


def build_glb(pmx_path, glb_path, model=None, base_dir=None, log=None,
              threads=1, scale=MMD_TO_METER, sparse_morphs=True,
              tex_files=None, opaque_tex=None):
    """原始 PMX → 标准 glTF 2.0 预览 GLB（不做任何 VRM 修正）。返回统计 dict。"""
    _odir = os.path.dirname(os.path.abspath(glb_path))
    try:
        os.makedirs(_odir, exist_ok=True)
    except OSError as e:
        raise OSError("无法创建输出目录 %s：%s" % (_odir, e))

    def _log(msg, tag=None):
        if log is not None:
            try:
                log(msg, tag)
            except TypeError:
                log(msg)

    if model is None:
        model = pmxio.read_pmx(pmx_path, compact=True)
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(pmx_path)) if pmx_path else ""

    verts = model["vertices"]
    faces = model["faces"]
    bones = model["bones"]
    materials = model["materials"]
    nvert = len(verts)
    nb = len(bones)
    height_units = _height_mmd_units(verts, faces)

    # 固定 DirectX LHS (-Z 前, CW 正面) → glTF RHS (+Z 前, CCW 正面)：绝不自动翻朝向或猜绕序
    sx, sy, sz = scale, scale, -scale

    def xf(p):
        return (p[0] * sx, p[1] * sy, p[2] * sz)

    def xf_dir(p):
        return (p[0], p[1], -p[2])

    if getattr(verts, "is_compact", False):
        vpos = skeleton.Vec3View(verts.pnu, 0, nvert, {})
        vnrm = skeleton.Vec3View(verts.pnu, 3, nvert, {})
    else:
        vpos = [v["pos"] for v in verts]
        vnrm = [v["normal"] for v in verts]

    # 原始骨骼权重（不做付与合并/别名替换）；无骨静态道具走无 skin 导出
    if nb > 0:
        vweights = mesh.vertex_weights(verts, nb, {})
        joint_slot = {i: i for i in range(nb)}
    else:
        vweights = [[(0, 1.0)]] * nvert
        joint_slot = {0: 0}

    # 原始材质（保留 alpha=0 材质与 PMX 自身双面/描边标志，不套 VRM 规则）
    gb = vrmio.GLBBuilder()
    gb.samplers.append(vrmio.default_sampler())
    mats = MaterialBuilder(
        model, base_dir, gb, is1=True, flat=[], outline=True,
        force_double_sided=False, tex_opt=None, tex_files=tex_files,
        opaque_tex=opaque_tex, scale=scale, ignore_global_alpha_morph=True,
        prune_dead_alpha0=False, rules=None,
    )
    mats.prefetch(threads)
    prims, _ = mesh.build_primitives(
        model, xf, xf_dir, vpos, vnrm, vweights,
        reverse_winding=True, make_material=mats.make,
        skip_mats=None, joint_slot=joint_slot,
    )
    mats._pre.clear()
    mats._toon_pre.clear()
    mats.tex_grid.clear()
    vweights = None
    vpos = vnrm = None
    if not prims:
        raise RuntimeError("此 PMX 没有可用的面数据")
    mats.log_summary(_log)
    mesh.write_accessors(gb, prims, release=True)
    if nb == 0:
        for pr in prims:
            pr["acc"].pop("JOINTS_0", None)
            pr["acc"].pop("WEIGHTS_0", None)

    # 顶点表情（直通为 glTF morph targets，稀疏存储）
    vmorphs = _collect_vertex_morphs(model.get("morphs") or ())
    target_names = []
    if vmorphs and nvert > 0:
        v_prim = [-1] * nvert
        v_loc = [0] * nvert
        v_extra = {}
        for pi, pr in enumerate(prims):
            for vi, j in pr["local"].items():
                if v_prim[vi] == -1:
                    v_prim[vi] = pi
                    v_loc[vi] = j
                else:
                    v_extra.setdefault(vi, []).append((pi, j))
        has_extra = bool(v_extra)
        used_names = set()
        for mname, deltas in vmorphs:
            hits = {}
            for vi, (dx, dy, dz) in deltas.items():
                if vi < 0 or vi >= nvert:
                    continue
                pi = v_prim[vi]
                if pi == -1:
                    continue
                td = (dx * sx, dy * sy, dz * sz)
                lst = hits.get(pi)
                if lst is None:
                    hits[pi] = [(v_loc[vi], td)]
                else:
                    lst.append((v_loc[vi], td))
                if has_extra and vi in v_extra:
                    for pi2, j2 in v_extra[vi]:
                        lst2 = hits.get(pi2)
                        if lst2 is None:
                            hits[pi2] = [(j2, td)]
                        else:
                            lst2.append((j2, td))
            if not hits:
                continue
            slot = len(target_names)
            for pi in sorted(hits):
                pr = prims[pi]
                items = hits[pi]
                if sparse_morphs:
                    items.sort()
                    idxs, vals = [], []
                    for j, td in items:
                        idxs.append(j)
                        vals.extend(td)
                    acc = gb.add_sparse_accessor(pr["vcount"], idxs, vals, "VEC3")
                else:
                    arr = [0.0] * (pr["vcount"] * 3)
                    for j, td in items:
                        arr[j * 3:j * 3 + 3] = td
                    acc = gb.add_accessor(arr, vrmio.FLOAT, "VEC3", 34962)
                pr["tmap"][slot] = acc
            nm = expressions.uniq_name(mname, used_names)
            used_names.add(nm)
            target_names.append(nm)

    groups = mesh.group_meshes(prims, len(target_names))
    gltf_meshes, _ = mesh.build_meshes(
        gb, prims, groups, target_names,
        model.get("name") or "pmx", sparse=sparse_morphs, prim_names=False,
    )

    # 原始骨骼节点树（保留 PMX 原始顺序、名字与父子层级）
    parents = _safe_parents(bones)
    bpos = [xf(b["pos"]) for b in bones]
    children_of = [[] for _ in range(nb)]
    top_bones = []
    for i, p in enumerate(parents):
        if p >= 0:
            children_of[p].append(i)
        else:
            top_bones.append(i)

    nodes = []
    ik_nodes = []
    head_node = None
    for i, b in enumerate(bones):
        nm = b.get("name") or ("bone%d" % i)
        if b.get("flag", 0) & 0x0020:
            ik_nodes.append(i)
        if head_node is None and (nm.strip().lower() in _HEAD_NAMES
                                  or (b.get("name_en") or "").strip().lower() in _HEAD_NAMES):
            head_node = i
        px, py, pz = bpos[i]
        p = parents[i]
        if p >= 0:
            qx, qy, qz = bpos[p]
            tr = [px - qx, py - qy, pz - qz]
        else:
            tr = [px, py, pz]
        node = {"name": nm}
        if abs(tr[0]) > 1e-7 or abs(tr[1]) > 1e-7 or abs(tr[2]) > 1e-7:
            node["translation"] = tr
        if children_of[i]:
            node["children"] = children_of[i]
        nodes.append(node)

    mesh_nodes = []
    taken = {n["name"] for n in nodes}
    for k, m in enumerate(gltf_meshes):
        mesh_nodes.append(len(nodes))
        nm = expressions.uniq_name("mesh" if len(gltf_meshes) == 1 else m["name"], taken)
        taken.add(nm)
        nd = {"name": nm, "mesh": k}
        if nb > 0:
            nd["skin"] = 0
        nodes.append(nd)

    root_index = len(nodes)
    nodes.append({"name": "root", "children": top_bones + mesh_nodes})

    pmx_meta = {
        "name": model.get("name") or (os.path.splitext(os.path.basename(pmx_path))[0] if pmx_path else "PMX"),
        "scale": scale,
        "heightUnits": round(height_units, 3),
        "ikBones": ik_nodes,
        "headNode": head_node,
        "rigidBodies": len(model.get("rigid_bodies") or ()),
        "joints": len(model.get("joints") or ()),
        "totalMorphs": len(model.get("morphs") or ()),
    }

    gltf = {
        "asset": {"version": "2.0", "generator": "VRMify-PMX", "extras": {"pmx": pmx_meta}},
        "scene": 0,
        "scenes": [{"nodes": [root_index]}],
        "nodes": nodes,
        "meshes": gltf_meshes,
        "materials": mats.materials,
        "accessors": gb.accessors,
        "bufferViews": gb.bufferViews,
        "buffers": [{"byteLength": gb.bin_length}],
        "extensionsUsed": ["VRMC_materials_mtoon"],
    }
    if nb > 0:
        inv = []
        for px, py, pz in bpos:
            inv.extend([1.0, 0.0, 0.0, 0.0,
                        0.0, 1.0, 0.0, 0.0,
                        0.0, 0.0, 1.0, 0.0,
                        -px, -py, -pz, 1.0])
        ibm = gb.add_accessor(inv, vrmio.FLOAT, "MAT4", minmax=False)
        gltf["skins"] = [{"joints": list(range(nb)), "inverseBindMatrices": ibm, "skeleton": root_index}]
    if gb.images:
        gltf["images"] = gb.images
        gltf["textures"] = gb.textures
        gltf["samplers"] = gb.samplers

    size = vrmio.write_glb(gltf, gb._chunks, glb_path)
    _log("PMX 预览：%.2f MB · 顶点 %d · 三角面 %d · 骨骼 %d（IK %d）· 材质 %d · 表情 %d"
         % (size / 1048576.0, sum(p["vcount"] for p in prims), len(faces) // 3,
            nb, len(ik_nodes), len(materials), len(target_names)), "ok")
    return {
        "nodes": len(nodes), "primitives": len(prims), "meshes": len(gltf_meshes),
        "bones": nb, "ik_bones": len(ik_nodes), "morphs": len(target_names),
        "bytes": size, "height_units": height_units,
    }
