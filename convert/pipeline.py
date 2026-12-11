# -*- coding: utf-8 -*-
"""转换流程（与界面无关）：识别输入格式 → 必要时先转 PMX → 再转 VRM。

    import pipeline
    outs = pipeline.convert_file(path, opts, log)    # → [输出文件路径, ...]

压缩包（模型网站下载的整包：zip / 7z / rar / tar.gz 等）会先解压到临时目录，再转换里面的模型：
有 PMX 就转 PMX，没有再转其它能识别的格式；包里只有另一个压缩包时再解一层。输出放在压缩包
旁边（或指定的输出文件夹），临时目录随后删除。zip 用 Python 自带的 zipfile（处理 GBK / cp932
文件名），其它格式见 formats/archive.py（7-Zip / WinRAR / Bandizip / Windows 自带的 tar）。

opts 是纯 JSON 可序列化的 dict（界面直接存取），缺的键用 DEFAULTS 补齐：

    target   "vrm"（默认）| "pmx"（非 PMX 输入只转到 PMX 为止）
    output   {"mode": "app" | "beside" | "folder", "folder": 路径, "subfolder": 是否建「名字_日期_序号」子文件夹}
             app = 程序目录下的 vrm 文件夹（界面用；路径由调用方放在 "app_folder"，没有时同 beside）
    vrm      {"spec": "1.0" | "0.x", "avatar_only", "spring", "spring_skirt", "spring_stiffness", "auto_spring",
              "morphs", "gaze", "combo_expr", "extra_expr", "outline", "keep_pose", "double_sided", "collapse_bones", "auto_thumb",
              "tex_max": 0 | 4096 | 2048 | 1024, "tex_jpeg"}
             avatar_only：只转人物，道具（认不出人形骨架）和只有衣服 / 配件的模型跳过（见 not_an_avatar）；
             一个文件里的模型全被跳过时 convert_file 返回 []
    meta     VRM 作者 / 许可信息（键见 vrmconv/vrm_ext.build_vrm1），标题用模型文件名
    fbx      {"alpha": "auto" | "keep" | "strip", "auto_facing", "face_180", "morphs", "center", "flip_z"}
    uemodel  {"alpha", "align_ref"}
    psk      {"jp_bones", "ik", "morphs", "alpha"}
    xps      {"jp_bones", "ik", "hide_unused", "double_sided", "edge"}
    jobs     同时转几个（多个文件、或一个包里的几个模型）：0 = 自动（见 parallel.jobs_for），1 = 一个一个转

log(msg, tag=None)：tag 为 None / "info" / "ok" / "warn" / "err" / "head"。
"""
import copy
import os
import re
import shutil
import struct
import tempfile
import time
import traceback
import zipfile
import zlib

import formats.longpath  # noqa: F401  Windows 超长路径支持（子进程 / CLI 入口同样生效）
from formats import archive
from convert import parallel

KINDS = {".pmx": "pmx", ".vrm": "vrm", ".fbx": "fbx", ".unitypackage": "unitypackage",
         ".uemodel": "uemodel", ".psk": "psk", ".pskx": "psk", ".xps": "xps", ".zip": "zip"}
ARCHIVES = {"zip", "7z", "rar", "tar"}
CONTAINERS = ARCHIVES | {"unitypackage"}
CONVERTIBLE = {"pmx", "fbx", "unitypackage", "uemodel", "psk", "xps"} | ARCHIVES

DEFAULTS = {
    "target": "vrm",
    "jobs": 0,
    "output": {"mode": "beside", "folder": "", "subfolder": True},
    "vrm": {"spec": "1.0", "avatar_only": True, "spring": True, "spring_skirt": True, "spring_stiffness": 1.0, "auto_spring": True, "gaze": True, "combo_expr": True, "extra_expr": True,
            "morphs": True, "outline": False, "keep_pose": False, "double_sided": False,
            "collapse_bones": True, "auto_thumb": True, "tex_max": 0, "tex_jpeg": False},
    "meta": {"author": "", "version": "", "contact": "", "copyright": "", "license_url": "",
             "avatar_permission": "everyone", "commercial_usage": "personalNonProfit",
             "credit_notation": "required", "allow_redistribution": False,
             "modification": "prohibited"},
    "fbx": {"alpha": "auto", "auto_facing": True, "face_180": False, "morphs": True,
            "center": True, "flip_z": True},
    "uemodel": {"alpha": True, "align_ref": ""},
    "psk": {"jp_bones": True, "ik": True, "morphs": True, "alpha": True},
    "xps": {"jp_bones": True, "ik": True, "hide_unused": True, "double_sided": True, "edge": False},
    "rules": {"disabled": []},
}


def classify(path):
    """→ "pmx" / "vrm" / "fbx" / "unitypackage" / "uemodel" / "psk" / "xps" /
    "zip" / "7z" / "rar" / "tar"，不支持的为 None（分卷压缩包只认第一卷）。"""
    return KINDS.get(os.path.splitext(path)[1].lower()) or archive.kind(path)


def merged(opts):
    """用户选项和 DEFAULTS 合并（两层），不改动传入的 dict。"""
    out = copy.deepcopy(DEFAULTS)
    for k, v in (opts or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def find_inputs(folder):
    """文件夹里（递归）所有能转换或预览的文件。"""
    found = []
    for d, dirs, files in os.walk(folder):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        for f in sorted(files):
            if classify(f):
                found.append(os.path.join(d, f))
    return found


def _score(text):
    """文件名解码结果像不像正常的中日文：常用汉字、假名、ASCII 加分，半角片假名等乱码特征扣分。"""
    sc = 0
    for ch in text:
        o = ord(ch)
        if o < 0x80 or 0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF or 0x3000 <= o <= 0x303F                 or 0xFF01 <= o <= 0xFF5E:
            sc += 1
        elif 0xFF61 <= o <= 0xFF9F or 0xE000 <= o <= 0xF8FF:
            sc -= 3                    # 半角片假名 / 私用区：GBK 被当成 cp932 解的典型样子
    return sc


def _decodings(raw, first):
    """一个文件名的候选解码，按「常用字多」排序（同分时 first 优先），只保留严格解码得通的。

    同一个包里常混着 GBK（中文系统）和 cp932（日文系统）的名字，而一种编码的字节按另一种解，
    得到的多半是生僻字（「武器」的 cp932 字节按 GBK 解成「晲婍」）。用 GB2312 能不能编码当作
    「常用字」的判断：它收了常用汉字和日文假名，GBK 扩展区的生僻字和半角片假名都不在里面。
    """
    tries = [raw]
    # cp932 的「ダメ文字」：第二字节是 0x5C（反斜杠），有的打包工具把它当路径分隔符改成了 /
    fixed = re.sub(rb"([\x81-\x9f\xe0-\xfc])/", rb"\1\\", raw)
    if fixed != raw:
        tries.append(fixed)
    out = []
    for r in tries:
        for enc in (first, "gbk", "cp932", "utf-8"):
            try:
                name = r.decode(enc).replace("\\", "/")
            except UnicodeDecodeError:
                continue
            if name not in out:
                out.append(name)
    if not out:
        return [raw.decode(first, "replace").replace("\\", "/")]

    def common(n):
        k = 0
        for ch in n:
            try:
                ch.encode("gb2312")
                k += 1
            except UnicodeEncodeError:
                pass
        return k
    order = {n: i for i, n in enumerate(out)}
    out.sort(key=lambda n: (-common(n), order[n]))
    return out


def _unicode_path_extra(extra):
    """解析 Info-ZIP Unicode Path Extra Field（0x7075）→ (name_crc32, utf8_name) 或 None。"""
    pos, n = 0, len(extra or b"")
    while pos + 4 <= n:
        tp, ln = struct.unpack_from("<HH", extra, pos)
        end = pos + 4 + ln
        if end > n:
            break
        if tp == 0x7075 and ln >= 5:
            ver, crc = struct.unpack_from("<BL", extra, pos + 4)
            if ver == 1:
                try:
                    name = extra[pos + 9:end].decode("utf-8").split("\x00", 1)[0]
                except UnicodeDecodeError:
                    name = ""
                if name:
                    return crc, name
        pos = end
    return None


def zip_members(zf):
    """→ [(ZipInfo, [候选文件名, …])]，第一个是默认用的。

    没设 UTF-8 标志的压缩包，文件名是打包那台电脑的本地编码（中文系统 GBK，日文系统 cp932），
    而且同一个包里可能两种混着（作者的日文原文件 + 后加的中文文件）。先给整包选一种主编码
    （严格解得通、且「像正常中日文」得分最高的），每个文件再按常用字多少挑解法（见 _decodings），
    解压后还会用 PMX 里记录的贴图路径纠正（见 extract_zip）。
    若条目自带 Info-ZIP Unicode Path 扩展字段（0x7075，7-Zip / Bandizip / WinRAR 常见；Python 3.12+
    的 zipfile 会直接把 i.filename 替换为 UTF-8 串而保持 flag_bits=0），直接保留其 Unicode 文件名。
    """
    infos = zf.infolist()
    resolved = {}
    raw_bytes = {}
    for i in infos:
        key = id(i)
        if i.flag_bits & 0x800:
            resolved[key] = i.filename
            continue
        up = _unicode_path_extra(i.extra)
        if up is not None and i.filename == up[1]:
            # Python 3.12+ 已通过 0x7075 将 i.filename 解为 UTF-8（含落在 cp437 内的拉丁字符如 café）
            resolved[key] = i.filename
            continue
        orig = getattr(i, "orig_filename", i.filename)
        if i.filename not in (orig, orig.replace("\\", "/")):
            # 若差异不止是 \ → / 规范化（如调用方显式传了 metadata_encoding），直接保留 filename
            resolved[key] = i.filename
            continue
        try:
            # 从 orig_filename 还原原始字节，避免 CP932 尾字节 0x5C（如 表 / ソ / 能）被 \ → / 破坏
            raw = orig.encode("cp437")
        except UnicodeEncodeError:
            # 标准库已将文件名解为非 cp437 Unicode，直接保留
            resolved[key] = i.filename
            continue
        if up is not None and (zlib.crc32(raw) & 0xFFFFFFFF) == up[0]:
            # Python 3.11 及更早版本未解码 0x7075：CRC32 匹配原始字节时直接采用无损 UTF-8 名
            resolved[key] = up[1]
            continue
        raw_bytes[key] = raw

    best, best_score = "gbk", None
    if raw_bytes:
        legacy = list(raw_bytes.values())
        for enc in ("utf-8", "gbk", "cp932"):
            try:
                text = "".join(r.decode(enc) for r in legacy)
            except UnicodeDecodeError:
                continue
            sc = _score(text) + (len(text) if enc == "utf-8" else 0)   # 严格 UTF-8 解得通基本就是它
            if best_score is None or sc > best_score:
                best, best_score = enc, sc

    return [(i, [resolved[id(i)]] if id(i) in resolved else _decodings(raw_bytes[id(i)], best))
            for i in infos]


def _safe_parts(name):
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    if parts and ":" in parts[0]:                   # 盘符
        parts = parts[1:]
    return parts


def _pw_bytes(password):
    """ZIP 密码字节候选：优先 UTF-8；含非 ASCII 时再补 GBK / cp932（老打包工具按系统编码写密码）。"""
    out = []
    for enc in ("utf-8", "gbk", "cp932"):
        try:
            b = password.encode(enc)
        except UnicodeEncodeError:
            continue
        if b not in out:
            out.append(b)
    return out


def extract_zip(path, dest, password=None, log=None):
    """安全解压（去掉绝对路径和 ..，不会写到 dest 外面），返回解出的文件数。

    带密码的 ZIP：传统 ZipCrypto 用标准库解压；遇到 AES-256（NotImplementedError）自动交给
    formats/archive.py 用 7-Zip / Bandizip 等外部工具解压。
    文件名按 zip_members 的默认解码落盘后，再读每个 PMX：某个文件换一种解码正好是 PMX 引用的
    贴图路径（或 PMX 自己的模型名），就改成那个名字——否则贴图对不上，转出来没有贴图。
    """
    from formats import pmxio
    os.makedirs(dest, exist_ok=True)
    entries = []                                     # (落盘相对路径, [候选相对路径])
    n = 0
    aes_fallback = False
    with zipfile.ZipFile(path) as zf:
        encrypted = any(i.flag_bits & 0x1 for i in zf.infolist())
        if encrypted and not password:
            raise archive.PasswordError(wrong=False)
        members = zip_members(zf)
        pw_tries = _pw_bytes(password) if encrypted else [None]
        last_err = None
        for pw in pw_tries:
            entries = []
            n = 0
            try:
                for info, names in members:
                    if info.is_dir():
                        continue
                    cands = ["/".join(_safe_parts(x)) for x in names]
                    cands = [c for c in cands if c]
                    if not cands:
                        continue
                    target = os.path.join(dest, *cands[0].split("/"))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with zf.open(info, pwd=pw) as src, open(target, "wb") as f:
                        shutil.copyfileobj(src, f)
                    entries.append((cands[0], cands))
                    n += 1
                last_err = None
                break
            except NotImplementedError:
                archive._clear_dir(dest)
                aes_fallback = True
                last_err = None
                break
            except (RuntimeError, zipfile.BadZipFile, zlib.error) as e:
                archive._clear_dir(dest)
                if not encrypted:
                    raise
                last_err = e
        if last_err is not None:
            raise archive.PasswordError(wrong=True) from last_err
    if aes_fallback:
        return archive.extract(path, dest, log=log, password=password, allow_zip=True)
    if all(len(c) == 1 for _, c in entries):
        return n
    wanted = set()                                   # PMX 期望存在的相对路径（小写）
    pmx_names = {}                                   # PMX 相对路径 → 内部模型名
    for rel, _ in entries:
        if not rel.lower().endswith(".pmx"):
            continue
        try:
            name, textures = pmxio.read_pmx_textures(os.path.join(dest, *rel.split("/")))
        except Exception:  # noqa: BLE001  读不了就不纠正
            continue
        base = rel.rsplit("/", 1)[0] + "/" if "/" in rel else ""
        for t in textures:
            wanted.add((base + "/".join(_safe_parts(t))).lower())
        pmx_names[rel] = (name or "").strip()
    for rel, cands in entries:
        if len(cands) < 2:
            continue
        fix = None
        if rel.lower() not in wanted:
            fix = next((c for c in cands[1:] if c.lower() in wanted), None)
        if fix is None and rel in pmx_names:
            stem = lambda c: os.path.splitext(c.rsplit("/", 1)[-1])[0]
            if stem(rel) != pmx_names[rel]:
                fix = next((c for c in cands[1:] if stem(c) == pmx_names[rel]), None)
        if fix:
            os.renames(os.path.join(dest, *rel.split("/")), os.path.join(dest, *fix.split("/")))
    return n


GAMES = {"崩坏：星穹铁道": "星穹铁道"}          # 下载站的游戏名 → 简称


def nice_name(stem):
    """「<名字>_by_<游戏>_<哈希>」（模之屋的下载命名）→「<游戏>—<名字>」，去掉「(修模绑骨后)」
    这类说明和结尾的版本号；「（星）」这种有意义的括号保留。其它名字原样返回。"""
    name, sep, rest = stem.partition("_by_")
    if not sep:
        return stem
    game = rest.rsplit("_", 1)[0]
    game = GAMES.get(game, game)
    name = name.strip("【】")
    m = re.search(r"[（(][^（(]*$", name)
    if m and re.search(r"修|绑|更新|版", m.group()):
        name = name[:m.start()]
    name = re.sub(r"\d+(\.\d+)*$", "", name)
    for pre in (game + "—", game + "_"):
        if name.startswith(pre):
            name = name[len(pre):]
    return game + "—" + name.strip("_— ")


def output_dir(path, opts):
    """按 output 选项决定这个源文件的输出目录（会建好）。"""
    o = opts["output"]
    if o.get("mode") == "folder" and o.get("folder"):
        base = o["folder"]
    elif o.get("mode") == "app" and o.get("app_folder"):
        base = o["app_folder"]
    else:
        base = os.path.dirname(os.path.abspath(path))
    if o.get("subfolder", True):
        stem = nice_name(os.path.splitext(os.path.basename(path))[0])
        day = time.strftime("%Y%m%d")
        for n in range(1, 10000):
            d = os.path.join(base, "%s_%s_%03d" % (stem, day, n))
            if not os.path.exists(d):
                base = d
                break
    os.makedirs(base, exist_ok=True)
    return base


def _fmt_opts(opts, kind):
    """某个输入格式的选项。转 VRM 时格式自己的「导出表情」跟着 VRM 的「表情」开关走（界面里只显示那一个；
    格式的开关只在「只转 PMX」时显示和生效）。"""
    o = opts[kind]
    if opts["target"] != "pmx" and "morphs" in o:
        o = dict(o, morphs=opts["vrm"]["morphs"])
    return o


def to_pmx(path, kind, out_dir, opts, log):
    """非 PMX 输入 → PMX，返回写出的 PMX 路径列表（unitypackage 可能有多个）。"""
    stem = os.path.splitext(os.path.basename(path))[0]
    # 有的转换器只在拷贝贴图时才建输出目录：没有贴图的模型（白模）写 PMX 时目录还不存在
    os.makedirs(out_dir, exist_ok=True)
    if kind in ("fbx", "unitypackage"):
        fbxs, dest = _unpack_fbxs(path, log) if kind == "unitypackage" else ([path], None)
        try:
            return _fbxs_to_pmx(fbxs, out_dir, _fmt_opts(opts, "fbx"), log)
        finally:
            if dest:
                shutil.rmtree(dest, ignore_errors=True)
    out = os.path.join(out_dir, stem + ".pmx")
    if kind == "uemodel":
        from convert import uemodel2pmx
        o = opts["uemodel"]
        uemodel2pmx.convert(path, out, scale_mode="auto", log=log, name=stem,
                            remove_alpha=o["alpha"], align_to=o.get("align_ref") or None,
                            force_double_sided=opts["vrm"]["double_sided"])
    elif kind == "psk":
        from convert import psk2pmx
        o = _fmt_opts(opts, "psk")
        psk2pmx.convert(path, out, scale_mode="auto", log=log, name=stem,
                        jp_bones=o["jp_bones"], make_ik=o["ik"], export_morphs=o["morphs"],
                        remove_alpha=o["alpha"], force_double_sided=opts["vrm"]["double_sided"])
    elif kind == "xps":
        from convert import xps2pmx
        o = opts["xps"]
        xps2pmx.convert(path, out, scale_mode="auto", log=log, name=stem,
                        jp_bones=o["jp_bones"], make_ik=o["ik"], hide_unused=o["hide_unused"],
                        all_double_sided=o["double_sided"], enable_edge=o["edge"],
                        force_double_sided=opts["vrm"]["double_sided"])
    else:
        raise ValueError("不支持的输入：%s" % kind)
    return [out]


def _unpack_fbxs(path, log):
    """unitypackage 解到临时目录（几百个资源文件，转完就删）→ ([FBX，大的在前], 临时目录)。"""
    from formats.unitypackage_unpack import unpack
    dest = tempfile.mkdtemp(prefix="vrmify_unitypackage_")
    unpack(path, dest, verbose=False, log=log)
    n = sum(len(fs) for _, _, fs in os.walk(dest))
    fbxs = [p for p in find_files(dest, ".fbx") if os.path.getsize(p) > 1024]
    log("解包 %s：%d 个文件，%d 个 FBX" % (os.path.basename(path), n, len(fbxs)), "info")
    if not fbxs:
        shutil.rmtree(dest, ignore_errors=True)
        raise RuntimeError("包中没有 FBX 文件")
    fbxs.sort(key=lambda p: -os.path.getsize(p))
    return fbxs, dest


def _unique_names(paths):
    """包里每个模型的输出名（文件名去掉扩展名）；不同文件夹下的同名模型加 _2、_3，免得输出互相覆盖。"""
    names, used = [], set()
    for p in paths:
        base = name = os.path.splitext(os.path.basename(p))[0]
        k = 2
        while name.lower() in used:
            name = "%s_%d" % (base, k)
            k += 1
        used.add(name.lower())
        names.append(name)
    return names


def _fbx_to_pmx(fbx, out, name, o, log):
    """→ fbx2pmx.convert 的统计（其中 ["alpha"]["png_alpha"] 是已经算好的贴图透明统计）。"""
    from convert import fbx2pmx
    log("读取 FBX：%s" % os.path.basename(fbx), "info")
    scene = fbx2pmx.Scene(fbx)
    return fbx2pmx.convert(scene, out, scale_mode="auto", flip_z=o["flip_z"],
                           name=name, center=o["center"], morphs=o["morphs"],
                           alpha_mode=o["alpha"], auto_facing=o["auto_facing"],
                           face_180=o["face_180"], threads=parallel.threads(), log=log)


def _fbxs_to_pmx(fbxs, out_dir, o, log):
    """FBX → PMX（写进 out_dir，贴图在 out_dir/textures），返回 PMX 路径列表。"""
    outs = []
    for fbx, name in zip(fbxs, _unique_names(fbxs)):
        out = os.path.join(out_dir, name + ".pmx")
        _fbx_to_pmx(fbx, out, name, o, log)
        outs.append(out)
    return outs


def fbx_to_vrm(fbx, name, out_dir, opts, log, edits=None):
    """一个 FBX → VRM（内存直通，不写临时 PMX 和贴图）。→ [VRM 路径]，被「只转换人物」跳过时为 []。
    并行时在子进程里跑（parallel.run）。"""
    from convert import fbx2pmx
    o = _fmt_opts(opts, "fbx")
    log("读取 FBX：%s" % os.path.basename(fbx), "info")
    scene = fbx2pmx.Scene(fbx)
    model, meta = fbx2pmx.build_model(
        scene, scale_mode="auto", flip_z=o["flip_z"], name=name, center=o["center"],
        morphs=o["morphs"], alpha_mode=o["alpha"], auto_facing=o["auto_facing"],
        face_180=o["face_180"], threads=parallel.threads(), log=log)
    return _to_vrm(fbx, out_dir, opts, log, name=name, edits=edits, model=model,
                   tex_files=meta["tex_files"], opaque_tex=meta["opaque_tex"],
                   tex_alpha=meta["png_alpha"], step="PMX → VRM：%s.pmx" % name)


def _to_vrm(pmx, out_dir, opts, log, name=None, edits=None, model=None, step=None, **known):
    """PMX → [VRM 路径]。opts["vrm"]["avatar_only"] 时先看是不是人物（not_an_avatar），不是就跳过、返回 []；
    检查用的模型和顶点权重接着给转换用。step：确定要转时先记一行日志。known 见 pmx_to_vrm。"""
    if opts["vrm"].get("avatar_only", True):
        from formats import pmxio
        from convert.vrmconv import mesh
        if model is None:
            model = pmxio.read_pmx(pmx, compact=True)
        weights = mesh.vertex_weights(model["vertices"], len(model["bones"]), {})
        why = not_an_avatar(model, weights, rules=opts.get("rules"), path=pmx)
        if why:
            log("跳过 %s：%s（如需转换，请在「转换」页关闭「只转换人物」）"
                % (name or os.path.splitext(os.path.basename(pmx))[0], why), "warn")
            return []
        known["raw_weights"] = weights
        del weights
    if step:
        log(step, "info")
    return [pmx_to_vrm(pmx, out_dir, opts, log, name=name, edits=edits, model=model,
                       raw_weights=known.pop("raw_weights", None), **known)]


def _fbxs_to_vrm(fbxs, out_dir, opts, log, edits=None, name=None):
    """几个 FBX（unitypackage 里常有好几套服装）→ VRM（见 _convert_each）。
    name：只有一个 FBX 时用它当输出名（压缩包里有同名模型时由调用方改过名）。"""
    names = [name] if name and len(fbxs) == 1 else _unique_names(fbxs)
    if len(fbxs) == 1:
        return fbx_to_vrm(fbxs[0], names[0], out_dir, opts, log, edits=edits)
    return _convert_each([(fbx_to_vrm, (fbx, names[i], out_dir, opts), {"edits": edits})
                          for i, fbx in enumerate(fbxs)], names, [os.path.getsize(f) for f in fbxs], opts, log,
                         "包中")


SMALL_MODEL = 1 << 20      # 输入文件小于 1 MB 的模型（道具、配件）转得比开子进程还快，不为它们并行
UNKNOWN_GB = 1.0           # 看不到里面的包（unitypackage / 7z / rar / tar）按这么多估


def _model_gb(size):
    """一个模型文件（PMX / FBX / …，size 字节）转换时的进程内存峰值估计（GB）。
    Phase 4 紧凑 PMX 架构实测 Peak RSS（含 4 进程/瘦身并发峰值）：
      开拓者 2.2 MB → 0.08 GB、奥黛塔 7.3 MB（33 贴图）→ 0.17 GB、爱弥斯 15.8 MB → 0.22～0.26 GB。
    按 0.10 GB + 文件大小 × 18 估算（留 ~1.4× 安全裕量，兼顾多贴图瘦身峰值）。"""
    return min(parallel.GB_PER_JOB, 0.10 + size * 18 / 1024 ** 3)


def memory_estimate(path):
    """转换这个文件时的进程内存峰值估计（GB），给 parallel.jobs_for 决定同时转几个。
    压缩包里的模型是一个一个转的，按最大的那个估：zip 直接看目录；看不到里面的按 UNKNOWN_GB
    （Marycia 154 MB 的 unitypackage 实测峰值 0.44 GB）。"""
    kind = classify(path)
    try:
        if kind == "zip":
            with zipfile.ZipFile(path) as zf:
                infos = zf.infolist()
            inner = [classify(i.filename) for i in infos]
            if any(k in ARCHIVES or k == "unitypackage" for k in inner):
                return UNKNOWN_GB
            sizes = [i.file_size for i, k in zip(infos, inner) if k in CONVERTIBLE]
            return _model_gb(max(sizes)) if sizes else UNKNOWN_GB
        if kind in ARCHIVES or kind == "unitypackage":
            return UNKNOWN_GB
        return _model_gb(os.path.getsize(path))
    except (OSError, zipfile.BadZipFile, ValueError):
        return UNKNOWN_GB


def _convert_each(tasks, names, sizes, opts, log, where):
    """几个模型（unitypackage 里的几套服装、压缩包里的几个模型）→ 输出路径列表：能并行时同时转，
    各自的日志前面带上模型名（parallel.run）；某个模型失败不影响其它的，都失败才报错。

    tasks：[(func, args, kwargs)]，按 func(*args, log=…, **kwargs) 调用、返回输出路径列表；
    func 要是模块顶层函数（子进程按名字导入）。names / sizes：每个任务的模型名、输入文件大小。
    where：日志里说「包里」还是「压缩包里」。
    """
    if len(tasks) == 1:                              # 只有一个：直接转，出错照常抛出
        func, args, kw = tasks[0]
        return func(*args, log=log, **kw)
    big = sum(1 for s in sizes if s >= SMALL_MODEL)  # 一个人物 + 几个小道具：一个一个转更快
    jobs = parallel.jobs_for(big, opts.get("jobs"), [_model_gb(s) for s in sizes if s >= SMALL_MODEL]) if big > 1 else 1
    keyed = [(i,) + tuple(t) for i, t in enumerate(tasks)]
    if jobs > 1:
        log("%s共有 %d 个模型，并行转换 %d 个" % (where, len(tasks), jobs), "info")
        results = parallel.run(keyed, jobs, lambda i: (lambda m, t=None: log("[%s] %s" % (names[i], m), t)),
                               weights={i: sizes[i] for i in range(len(sizes))})
    else:
        results = {}
        for i, func, args, kw in keyed:
            try:
                results[i] = (True, func(*args, log=log, **kw))
            except Exception as e:  # noqa: BLE001  一个模型失败不影响其它的
                results[i] = (False, ("%s: %s" % (type(e).__name__, e), traceback.format_exc()))
    from convert import logtext
    outs, errors = [], []
    for i in range(len(tasks)):
        ok, r = results.get(i, (False, ("没有执行", "")))
        if ok:
            outs += r
        else:
            errors.append(r[0])
            log("%s 转换失败：%s" % (names[i], r[0]), "err")
            if r[1] and logtext.to_en(r[0]) is None:
                log(r[1].rstrip(), "tb")
    if errors and not outs:
        raise RuntimeError(errors[0])
    return outs


def find_files(root, ext):
    return [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs if f.lower().endswith(ext)]


def pmx_to_vrm(pmx, out_dir, opts, log, name=None, edits=None, **known):
    """PMX → VRM，返回 VRM 路径。edits：界面里对这个模型做的调整（见 vrm_edit），转完套上。
    known：调用方已经读好 / 算好的 model、raw_weights、tex_alpha（见 pmx2vrm.convert）。"""
    from convert import pmx2vrm
    o = opts["vrm"]
    stem = name or os.path.splitext(os.path.basename(pmx))[0]
    out = os.path.join(out_dir, stem + ".vrm")
    spec = "1.0" if str(o["spec"]).startswith("1") else "0.x"
    meta = dict(opts.get("meta") or {}, title=stem)
    pmx2vrm.convert(pmx, out, spec=spec, meta=meta, log=log,
                    max_morphs=None if o["morphs"] else 0,
                    force_double_sided=o["double_sided"], tpose=not o["keep_pose"],
                    outline=o["outline"], spring=o["spring"], spring_skirt=o["spring_skirt"],
                    spring_stiffness=float(o["spring_stiffness"]),
                    tex_max=int(o.get("tex_max") or 0), tex_jpeg=bool(o.get("tex_jpeg")),
                    auto_spring=bool(o.get("auto_spring", True)), gaze=bool(o.get("gaze", True)),
                    combo_expr=bool(o.get("combo_expr", True)), extra_expr=bool(o.get("extra_expr", True)),
                    collapse_bones=bool(o.get("collapse_bones", True)), threads=parallel.threads(),
                    rules=opts.get("rules"), raw_weights=known.pop("raw_weights", None), **known)
    if edits:
        from convert import vrm_edit
        if not vrm_edit.is_empty(edits):
            n = vrm_edit.apply(out, edits)
            log("已应用保存的调整（%d 项）" % n, "info")
    return out


def _usable_extracted(extracted):
    """校验调用方透传的预览解压缓存是否完整可用。"""
    if not extracted or not isinstance(extracted, dict):
        return False
    d = extracted.get("dir")
    members = extracted.get("members")
    if not d or not os.path.isdir(d) or not members:
        return False
    return all(isinstance(m, dict) and m.get("path") and os.path.isfile(m["path"]) for m in members)


def convert_file(path, opts=None, log=None, out_dir=None, edits=None, password=None, extracted=None):
    """转换一个文件，返回输出文件列表。out_dir 不给时按 opts["output"] 决定；
    edits：这个文件在界面里的调整（vrm_edit），套到每个输出的 VRM 上；password：加密压缩包密码；
    extracted：可选的已解压容器缓存 {"dir", "members"}（预览阶段已解压且持有租约时复用，免二次解压）。"""
    opts = merged(opts)
    log = log or (lambda m, t=None: None)
    kind = classify(path)
    if kind not in CONVERTIBLE:
        raise ValueError("无法转换此文件：%s" % os.path.basename(path))
    out_dir = out_dir or output_dir(path, opts)
    log("→ %s" % os.path.basename(path), "head")
    log("输出目录：%s" % out_dir, "info")
    if kind in ARCHIVES:
        return _convert_archive(path, kind, out_dir, opts, log, edits, password=password, extracted=extracted)
    return _convert_model(path, kind, out_dir, opts, log, edits, extracted=extracted)


def extract_archive(path, kind, dest, log=None, password=None):
    """解压任意支持的压缩包，返回文件数。"""
    if kind == "zip":
        return extract_zip(path, dest, password=password, log=log)
    return archive.extract(path, dest, log, password=password)


def scan_archive(path, kind, dest, log=None, password=None):
    """解压压缩包到 dest（包里套包再解一层），返回 (文件数, 候选模型列表)。
    每个模型为 {"rel", "path", "name", "kind", "size"}（有 PMX 时只列 PMX，与实际转换清单一致）。"""
    log = log or (lambda m, t=None: None)
    n = extract_archive(path, kind, dest, log, password=password)
    found = find_inputs(dest)
    inner = [p for p in found if classify(p) in CONVERTIBLE - ARCHIVES]
    if not inner:                # 包里套包（zip 里放 7z 之类）：再解一层
        for i, p in enumerate(x for x in found if classify(x) in ARCHIVES):
            sub = os.path.join(dest, "__inner%d" % i)
            log("解压内层压缩包 %s" % os.path.relpath(p, dest), "info")
            n += extract_archive(p, classify(p), sub, log, password=password)
            inner += [q for q in find_inputs(sub) if classify(q) in CONVERTIBLE - ARCHIVES]
    pmx = [p for p in inner if classify(p) == "pmx"]
    todo = pmx or inner          # 有 PMX 就只转 PMX（同包里的 FBX 等通常是同一个模型）
    names = _unique_names(todo)
    members = [{"rel": os.path.relpath(p, dest).replace("\\", "/"), "path": p, "name": names[i],
                "kind": classify(p), "size": os.path.getsize(p)} for i, p in enumerate(todo)]
    return n, members


def scan_container(path, kind, dest, log=None, password=None):
    """解压压缩包或 unitypackage 到 dest，返回 (文件数, 候选模型列表)；没有可转换模型时抛出 RuntimeError。"""
    log = log or (lambda m, t=None: None)
    if kind in ARCHIVES:
        n, members = scan_archive(path, kind, dest, log, password=password)
        log("解压出 %d 个文件，其中模型 %d 个：%s" % (n, len(members), "、".join(
            os.path.relpath(m["path"], dest) for m in members)), "info")
        if not members:
            raise RuntimeError("压缩包中没有可转换的模型（PMX / FBX / uemodel / psk / xps）")
        return n, members
    if kind == "unitypackage":
        from formats.unitypackage_unpack import unpack
        unpack(path, dest, verbose=False, log=log)
        n = sum(len(fs) for _, _, fs in os.walk(dest))
        fbxs = [p for p in find_files(dest, ".fbx") if os.path.getsize(p) > 1024]
        log("解包 %s：%d 个文件，%d 个 FBX" % (os.path.basename(path), n, len(fbxs)), "info")
        if not fbxs:
            raise RuntimeError("包中没有 FBX 文件")
        fbxs.sort(key=lambda p: -os.path.getsize(p))
        names = _unique_names(fbxs)
        members = [{"rel": os.path.relpath(p, dest).replace("\\", "/"), "path": p, "name": names[i],
                    "kind": "fbx", "size": os.path.getsize(p)} for i, p in enumerate(fbxs)]
        return n, members
    raise ValueError("不支持的输入：%s" % kind)


def convert_member(member, out_dir, opts=None, log=None, edits=None):
    """转换已解压容器里的单个模型（单模型预览用）。member 为 scan_container 返回的条目。"""
    opts = merged(opts)
    log = log or (lambda m, t=None: None)
    return _convert_inner(member["path"], member["rel"], out_dir, opts, log, edits=edits, name=member.get("name"))


def _convert_archive(path, kind, out_dir, opts, log, edits=None, password=None, extracted=None):
    if _usable_extracted(extracted):
        base = extracted["dir"]
        members = extracted["members"]
        log("复用已解压的预览缓存（%d 个模型）" % len(members), "info")
        each = dict(opts, jobs=1) if opts["target"] == "pmx" else opts
        return _convert_each([(_convert_inner, (m["path"], os.path.relpath(m["path"], base), out_dir, opts),
                               {"edits": edits, "name": m["name"]}) for m in members],
                             [m["name"] for m in members], [m["size"] for m in members], each, log, "压缩包中")
    tmp = tempfile.mkdtemp(prefix="vrmify_%s_" % kind)
    try:
        _, members = scan_container(path, kind, tmp, log, password=password)
        # 只转 PMX 时几个模型的贴图都写进输出目录的同一个 textures 文件夹：一个一个转
        each = dict(opts, jobs=1) if opts["target"] == "pmx" else opts
        return _convert_each([(_convert_inner, (m["path"], os.path.relpath(m["path"], tmp), out_dir, opts),
                               {"edits": edits, "name": m["name"]}) for m in members],
                             [m["name"] for m in members], [m["size"] for m in members], each, log, "压缩包中")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _convert_inner(path, rel, out_dir, opts, log, edits=None, name=None):
    """压缩包里的一个模型（rel：在包里的相对路径，日志用）。并行时在子进程里跑（见 _convert_each）。"""
    log("→ %s" % rel, "head")
    return _convert_model(path, classify(path), out_dir, opts, log, edits, name=name)


def _build_other(path, kind, opts, log, name):
    """uemodel / psk / xps → 内存 PMX 模型与元数据（转 VRM 直通，不写临时 PMX / 贴图、不生成无用足 IK）。"""
    if kind == "uemodel":
        from convert import uemodel2pmx
        o = opts["uemodel"]
        return uemodel2pmx.build_model(path, scale_mode="auto", log=log, name=name,
                                       remove_alpha=o["alpha"], align_to=o.get("align_ref") or None,
                                       force_double_sided=opts["vrm"]["double_sided"])
    if kind == "psk":
        from convert import psk2pmx
        o = _fmt_opts(opts, "psk")
        return psk2pmx.build_model(path, scale_mode="auto", log=log, name=name,
                                   jp_bones=o["jp_bones"], make_ik=False, export_morphs=o["morphs"],
                                   remove_alpha=o["alpha"], force_double_sided=opts["vrm"]["double_sided"])
    if kind == "xps":
        from convert import xps2pmx
        o = opts["xps"]
        return xps2pmx.build_model(path, scale_mode="auto", log=log, name=name,
                                   jp_bones=o["jp_bones"], make_ik=False, hide_unused=o["hide_unused"],
                                   all_double_sided=o["double_sided"], enable_edge=o["edge"],
                                   force_double_sided=opts["vrm"]["double_sided"])
    raise ValueError("不支持的输入：%s" % kind)


def _convert_model(path, kind, out_dir, opts, log, edits=None, name=None, extracted=None):
    """name：转 VRM 时的输出名（不给时用文件名；unitypackage 里的几个模型各用各的文件名）。"""
    if kind == "pmx":
        return _to_vrm(path, out_dir, opts, log, name=name, edits=edits)
    if opts["target"] == "pmx":                      # 只转 PMX：道具在 MMD 里照样有用，不挑
        pmxs = to_pmx(path, kind, out_dir, opts, log)
        for p in pmxs:
            log("已写出 %s" % os.path.basename(p), "ok")
        return pmxs
    # 转 VRM 时内存直通，不写临时 PMX 和临时贴图目录，输出目录只留 VRM
    if kind in ("fbx", "unitypackage"):
        if kind == "unitypackage" and _usable_extracted(extracted):
            fbxs = [m["path"] for m in extracted["members"]]
            log("复用已解压的预览缓存（%d 个模型）" % len(fbxs), "info")
            return _fbxs_to_vrm(fbxs, out_dir, opts, log, edits, name=None)
        fbxs, dest = _unpack_fbxs(path, log) if kind == "unitypackage" else ([path], None)
        try:
            return _fbxs_to_vrm(fbxs, out_dir, opts, log, edits, name=name if kind == "fbx" else None)
        finally:
            if dest:
                shutil.rmtree(dest, ignore_errors=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    model, meta = _build_other(path, kind, opts, log, name=stem)
    return _to_vrm(path, out_dir, opts, log, name=name or stem, edits=edits, model=model,
                   tex_files=meta["tex_files"], opaque_tex=meta["opaque_tex"],
                   step="PMX → VRM：%s.pmx" % stem)


def not_an_avatar(model, weights=None, rules=None, path=None):
    """看起来不是人物时返回原因，否则 None（「只转换人物」用）。

    * 道具：骨架里认不出头或腰（剑、椅子、请柬……一般只有一两根骨）。模之屋的模型包里常带着。
    * 只有衣服 / 配件：VRChat 等的模型包里常有单独的服装 FBX，骨架是完整的，网格只有衣服。判断：
      头部（头骨及其子骨，包括头发、眼睛）没挂任何顶点，或者两只手都没挂顶点（认不出手时不看手）。
    model：PMX 路径或读好的模型（pmxio.read_pmx）；weights：已经算好的不带别名的顶点权重。
    """
    from formats import pmxio
    from convert import rules as rules_mod
    from convert.vrmconv import mesh
    from convert.vrmconv.humanoid import _map_humanoid
    m = model if isinstance(model, dict) else pmxio.read_pmx(model, compact=True)
    p = path if path is not None else (None if isinstance(model, dict) else model)
    rs = rules_mod.resolve(rules, model=m, path=p) if rules else None
    human = _map_humanoid(m["bones"], True, {}, rules=rs)
    parents = [b["parent"] for b in m["bones"]]

    def subtree(root):
        out, grew = {root}, True
        while grew:
            grew = False
            for i, p in enumerate(parents):
                if p in out and i not in out:
                    out.add(i)
                    grew = True
        return out

    if "head" not in human or "hips" not in human:
        return "未识别到人形骨架，可能是道具"
    if weights is None:
        weights = mesh.vertex_weights(m["vertices"], len(m["bones"]), {})
    used = {b for wl in weights for b, w in wl if w > 0.3}
    if not used & subtree(human["head"]):
        return "头部没有网格，可能只有服装或配件"
    hands = [human[h] for h in ("leftHand", "rightHand") if h in human]
    if len(hands) == 2 and not used & (subtree(hands[0]) | subtree(hands[1])):
        return "手部没有网格，可能只有服装或配件"
    return None
