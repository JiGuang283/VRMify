# -*- coding: utf-8 -*-
"""PMX 转换性能基准与回归对比工具（仅用于开发，不随程序打包）。

用法：
    python tools/bench.py --save baseline                 # 跑完整基线并存至 tests/.golden/bench/baseline.json
    python tools/bench.py --compare baseline              # 重跑并与 baseline.json 逐项对比
    python tools/bench.py --only aimisi_default           # 仅跑指定用例（快速迭代）
    python tools/bench.py --compare-files baseline p1     # 离线对比两份已保存结果

特点：
  * 每个模型用例在独立子进程中运行（默认 1 次预热 + 3 次正式测量取中位数 median），
    获取真实纯净的进程 Peak RSS，避免内存池、GC 与前置模型缓存相互污染。
  * PMX 用例直接调用真实的 pmx2vrm.convert()，通过轻量计时栈记录各阶段独占耗时，
    既不复制业务代码、也不会因后续重构而漂移。
  * 结果文件落在 tests/.golden/bench/（已加入 .gitignore，不污染仓库）。
"""
import argparse
import ctypes
import functools
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BENCH_DIR = os.path.join(ROOT, "tests", ".golden", "bench")

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ------------------------------------------------------------------ 样本定义 --
PMX_CASES = [
    {
        "id": "aimisi_default",
        "label": "爱弥斯 15.8MB (VRM 1.0 默认)",
        "rel": r"model\pmx-unpacked\鸣潮_爱弥斯(绑骨修模后)_by_鸣潮_230143b4780d2dd4d00b41a07dd1c180\鸣潮_爱弥斯1.05.pmx",
        "spec": "1.0",
        "opts": {},
    },
    {
        "id": "aimisi_slim_ds",
        "label": "爱弥斯 15.8MB (2K+JPEG+双面)",
        "rel": r"model\pmx-unpacked\鸣潮_爱弥斯(绑骨修模后)_by_鸣潮_230143b4780d2dd4d00b41a07dd1c180\鸣潮_爱弥斯1.05.pmx",
        "spec": "1.0",
        "opts": {"tex_max": 2048, "tex_jpeg": True, "force_double_sided": True},
    },
    {
        "id": "aodaita_default",
        "label": "奥黛塔 7.3MB (VRM 1.0 默认)",
        "rel": r"model\pmx-unpacked\【奥黛塔】_by_原神_57404140f0067f5fef7860a9539de39f\奥黛塔.pmx",
        "spec": "1.0",
        "opts": {},
    },
    {
        "id": "trailblazer_default",
        "label": "开拓者 2.2MB (VRM 1.0 默认)",
        "rel": r"model\pmx-unpacked\星穹铁道—开拓者（星）_by_崩坏：星穹铁道_9868502249dc26a8f1e3479acffe3c37\星穹铁道—开拓者（星）.pmx",
        "spec": "1.0",
        "opts": {},
    },
    {
        "id": "aimisi_vrm0x",
        "label": "爱弥斯 15.8MB (VRM 0.x 默认)",
        "rel": r"model\pmx-unpacked\鸣潮_爱弥斯(绑骨修模后)_by_鸣潮_230143b4780d2dd4d00b41a07dd1c180\鸣潮_爱弥斯1.05.pmx",
        "spec": "0x",
        "opts": {},
    },
]

ZIP_CASES = [
    {
        "id": "zip_woyanisha",
        "label": "ZIP 解压: 沃雅妮莎 28.6MB",
        "rel": r"model\pmx\miHoYo_原神\沃雅妮莎_by_原神_38d02a4776171baabd5f3ce9584fb227.zip",
    },
    {
        "id": "zip_legacy_pmx",
        "label": "ZIP 解压+非UTF8文件名校正 (15.8MB PMX)",
        "rel": r"model\pmx-unpacked\鸣潮_爱弥斯(绑骨修模后)_by_鸣潮_230143b4780d2dd4d00b41a07dd1c180\鸣潮_爱弥斯1.05.pmx",
        "synthetic_legacy": True,
    },
]

BATCH_PMXS = [
    r"model\pmx-unpacked\【奥黛塔】_by_原神_57404140f0067f5fef7860a9539de39f\奥黛塔.pmx",
    r"model\pmx-unpacked\【桑多涅】_by_原神_e06bb339ac99ae18f7cf88d619e9b975\桑多涅.pmx",
    r"model\pmx-unpacked\沃雅妮莎_by_原神_38d02a4776171baabd5f3ce9584fb227\沃雅妮莎.pmx",
    r"model\pmx-unpacked\薇斯纳_by_原神_0576ff5aa94fad52f3d88c00e2702390\薇斯纳.pmx",
]


# --------------------------------------------------------------- 内存与环境 --
def peak_rss_mb():
    """当前进程峰值物理内存（MB），支持 Windows / Linux / macOS。"""
    try:
        if os.name == "nt":
            class PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PMC), ctypes.c_ulong]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(pmc)
            if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return pmc.PeakWorkingSetSize / 1048576.0
        else:
            import resource
            ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return ru / (1048576.0 if sys.platform == "darwin" else 1024.0)
    except Exception:  # noqa: BLE001
        pass
    return 0.0


def _git_head():
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def _env_info():
    try:
        import PIL
        pil_ver = PIL.__version__
    except ImportError:
        pil_ver = None
    return {
        "commit": _git_head(),
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "python": platform.python_version(),
        "pillow": pil_ver,
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
    }


# ----------------------------------------------------------- 独占阶段计时栈 --
class _StageTimer:
    """轻量包装核心函数，自动扣除嵌套被追踪调用的时间，得到互不重叠的阶段耗时。"""

    def __init__(self):
        self.times = {}
        self._stack = []
        self._patched = []

    def wrap(self, owner, attr, stage):
        orig = getattr(owner, attr)

        @functools.wraps(orig)
        def wrapped(*args, **kwargs):
            frame = [stage, time.perf_counter(), 0.0]
            self._stack.append(frame)
            try:
                return orig(*args, **kwargs)
            finally:
                dt = time.perf_counter() - frame[1]
                self._stack.pop()
                excl = max(0.0, dt - frame[2])
                self.times[stage] = self.times.get(stage, 0.0) + excl
                if self._stack:
                    self._stack[-1][2] += dt

        setattr(owner, attr, wrapped)
        self._patched.append((owner, attr, orig))

    def restore(self):
        for owner, attr, orig in reversed(self._patched):
            setattr(owner, attr, orig)
        self._patched.clear()


def _install_pmx_probes(timer):
    from formats import pmxio, vrmio
    from convert.vrmconv import checks, expressions, materials, mesh, morphbake, skeleton, springbone, springbone_v0

    timer.wrap(pmxio, "read_pmx", "read_pmx")
    timer.wrap(mesh, "vertex_weights", "vertex_weights")
    timer.wrap(skeleton, "prepare_bones", "prepare_bones")
    timer.wrap(mesh, "mirror_mismatches", "mirror_mismatches")
    timer.wrap(skeleton, "apply_tpose", "apply_tpose")
    timer.wrap(pmxio, "detect_winding", "detect_winding")
    timer.wrap(skeleton, "split_partial", "split_partial")
    timer.wrap(checks, "report", "checks")
    timer.wrap(springbone, "build_springs", "springbone")
    timer.wrap(springbone_v0, "fold", "springbone_v0")
    timer.wrap(morphbake, "eye_look_range", "eye_look_range")
    timer.wrap(expressions, "_flatten_morphs", "flatten_morphs")
    timer.wrap(materials.MaterialBuilder, "__init__", "mats_init")
    timer.wrap(materials.MaterialBuilder, "prefetch", "mats_prefetch")
    timer.wrap(materials.MaterialBuilder, "make", "mats_make")
    timer.wrap(materials.MaterialBuilder, "finalize", "mats_finalize")
    timer.wrap(mesh, "build_primitives", "build_primitives")
    timer.wrap(mesh, "remap_joints", "remap_joints")
    timer.wrap(mesh, "write_accessors", "write_accessors")
    timer.wrap(expressions, "build_expressions", "build_expressions")
    timer.wrap(vrmio, "write_glb", "write_glb")


# ------------------------------------------------------------ 子进程单次执行 --
def _worker_pmx(case_id):
    case = next(c for c in PMX_CASES if c["id"] == case_id)
    pmx_path = os.path.join(ROOT, case["rel"])
    from convert import pmx2vrm
    timer = _StageTimer()
    _install_pmx_probes(timer)
    tmp = tempfile.mkdtemp(prefix="bench_pmx_")
    try:
        out = os.path.join(tmp, "out.vrm")
        t0 = time.perf_counter()
        st = pmx2vrm.convert(pmx_path, out, spec=case["spec"], threads=4, **case["opts"])
        total = time.perf_counter() - t0
        rss = peak_rss_mb()
        tracked = sum(timer.times.values())
        stages = dict(timer.times)
        stages["other"] = max(0.0, total - tracked)
        return {
            "total": total,
            "peak_rss_mb": rss,
            "out_mb": st["bytes"] / 1048576.0,
            "vertices": st["vertices"],
            "stages": stages,
        }
    finally:
        timer.restore()
        shutil.rmtree(tmp, ignore_errors=True)


def _make_legacy_zip(pmx_path, zip_path):
    """构造无 UTF-8 标志且文件名存在 GBK/cp932 双重合法解码的传统 ZIP，真正触发 extract_zip 的 PMX 重读校正路径。"""
    class _RawZipInfo(zipfile.ZipInfo):
        def __init__(self, raw_bytes):
            super().__init__(raw_bytes.decode("cp437"))
            self._raw = raw_bytes

        def _encodeFilenameFlags(self):
            return self._raw, self.flag_bits & ~0x800

    # 「武器」的 cp932 字节 95 90 8a ed 按 GBK 同样可严格解通（变成「晲婍」），因此 len(cands) >= 2
    zi1 = _RawZipInfo("武器/model.pmx".encode("cp932"))
    zi2 = _RawZipInfo("武器/tex.png".encode("cp932"))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        with open(pmx_path, "rb") as f:
            zf.writestr(zi1, f.read())
        zf.writestr(zi2, b"\x89PNG\r\n\x1a\n")


def _worker_zip(case_id):
    case = next(c for c in ZIP_CASES if c["id"] == case_id)
    src = os.path.join(ROOT, case["rel"])
    from convert import pipeline
    tmp = tempfile.mkdtemp(prefix="bench_zip_")
    try:
        zp = src
        if case.get("synthetic_legacy"):
            zp = os.path.join(tmp, "legacy.zip")
            _make_legacy_zip(src, zp)
        dest = os.path.join(tmp, "out")
        t0 = time.perf_counter()
        n = pipeline.extract_zip(zp, dest)
        total = time.perf_counter() - t0
        return {"total": total, "peak_rss_mb": peak_rss_mb(), "files": n}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _worker_batch():
    from convert import parallel, pipeline
    pmxs = [os.path.join(ROOT, rel) for rel in BATCH_PMXS]
    tmp_s = tempfile.mkdtemp(prefix="bench_bser_")
    tmp_p = tempfile.mkdtemp(prefix="bench_bpar_")
    try:
        opts_s = pipeline.merged({"output": {"mode": "folder", "folder": tmp_s, "subfolder": False}})
        t0 = time.perf_counter()
        for p in pmxs:
            pipeline.convert_file(p, opts_s, out_dir=tmp_s)
        t_ser = time.perf_counter() - t0

        opts_p = pipeline.merged({"output": {"mode": "folder", "folder": tmp_p, "subfolder": False}})
        t0 = time.perf_counter()
        tasks = [(i, pipeline.convert_file, (p, opts_p), {"out_dir": tmp_p}) for i, p in enumerate(pmxs)]
        parallel.run(tasks, 4, lambda i: (lambda m, t=None: None))
        t_par = time.perf_counter() - t0
        return {
            "serial": t_ser,
            "parallel_4": t_par,
            "speedup": t_ser / t_par if t_par > 0 else 0.0,
        }
    finally:
        shutil.rmtree(tmp_s, ignore_errors=True)
        shutil.rmtree(tmp_p, ignore_errors=True)


# ------------------------------------------------------------------ 调度与聚合 --
def _run_sub(kind, case_id=""):
    cmd = [sys.executable, os.path.abspath(__file__), "--_worker", kind]
    if case_id:
        cmd.append(case_id)
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError("worker %s/%s failed:\n%s\n%s" % (kind, case_id, r.stdout, r.stderr))
    for line in reversed(r.stdout.splitlines()):
        if line.startswith("__BENCH_JSON__"):
            return json.loads(line[len("__BENCH_JSON__"):])
    raise RuntimeError("missing bench output:\n%s" % r.stdout)


def _bench_pmx_case(case, runs, warmup):
    pmx_path = os.path.join(ROOT, case["rel"])
    if not os.path.isfile(pmx_path):
        print("  [跳过] 找不到样本：%s" % case["rel"])
        return None
    for _ in range(warmup):
        _run_sub("pmx", case["id"])
    samples = [_run_sub("pmx", case["id"]) for _ in range(runs)]
    totals = [s["total"] for s in samples]
    rss_vals = [s["peak_rss_mb"] for s in samples]
    all_keys = sorted({k for s in samples for k in s["stages"]})
    stages = {k: round(statistics.median(s["stages"].get(k, 0.0) for s in samples), 4) for k in all_keys}
    res = {
        "label": case["label"],
        "median_s": round(statistics.median(totals), 4),
        "min_s": round(min(totals), 4),
        "runs_s": [round(x, 4) for x in totals],
        "peak_rss_mb": round(statistics.median(rss_vals), 1),
        "out_mb": round(samples[0]["out_mb"], 2),
        "vertices": samples[0]["vertices"],
        "stages": stages,
    }
    print("  %-34s  median=%6.3fs  min=%6.3fs  peak_rss=%5.1fMB  (%s)"
          % (case["id"], res["median_s"], res["min_s"], res["peak_rss_mb"],
             ", ".join("%.3f" % x for x in totals)))
    return res


def _bench_zip_case(case, runs, warmup):
    src = os.path.join(ROOT, case["rel"])
    if not os.path.isfile(src):
        print("  [跳过] 找不到样本：%s" % case["rel"])
        return None
    for _ in range(warmup):
        _run_sub("zip", case["id"])
    samples = [_run_sub("zip", case["id"]) for _ in range(runs)]
    totals = [s["total"] for s in samples]
    res = {
        "label": case["label"],
        "median_s": round(statistics.median(totals), 4),
        "min_s": round(min(totals), 4),
        "runs_s": [round(x, 4) for x in totals],
        "peak_rss_mb": round(statistics.median(s["peak_rss_mb"] for s in samples), 1),
        "files": samples[0]["files"],
    }
    print("  %-34s  median=%6.3fs  min=%6.3fs  peak_rss=%5.1fMB  files=%d"
          % (case["id"], res["median_s"], res["min_s"], res["peak_rss_mb"], res["files"]))
    return res


def _bench_batch(runs, warmup):
    if not all(os.path.isfile(os.path.join(ROOT, rel)) for rel in BATCH_PMXS):
        print("  [跳过] 批量样本不完整")
        return None
    for _ in range(warmup):
        _run_sub("batch")
    n = max(1, min(runs, 2))
    samples = [_run_sub("batch") for _ in range(n)]
    ser = statistics.median(s["serial"] for s in samples)
    par = statistics.median(s["parallel_4"] for s in samples)
    res = {
        "label": "4 中型 PMX 串行 vs 4 进程并行",
        "serial_s": round(ser, 4),
        "parallel_4_s": round(par, 4),
        "speedup": round(ser / par, 2) if par > 0 else 0.0,
    }
    print("  %-34s  serial=%6.3fs  parallel(4)=%6.3fs  speedup=%.2fx"
          % ("batch_4pmx", res["serial_s"], res["parallel_4_s"], res["speedup"]))
    return res


def _bench_startup(runs):
    out = {}
    for cid, code in (("import_server", "import ui.server"), ("import_pmx2vrm", "import convert.pmx2vrm")):
        # 预热一次消除 pyc 首次编译影响
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True)
        ts = []
        for _ in range(runs):
            t0 = time.perf_counter()
            subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True)
            ts.append(time.perf_counter() - t0)
        med = round(statistics.median(ts) * 1000.0, 1)
        out[cid] = {"median_ms": med, "min_ms": round(min(ts) * 1000.0, 1)}
        print("  %-34s  median=%6.1fms" % (cid, med))
    return out


# ------------------------------------------------------------------ 打印与对比 --
STAGE_ORDER = [
    "read_pmx", "vertex_weights", "prepare_bones", "mirror_mismatches", "apply_tpose", "detect_winding",
    "split_partial", "checks", "springbone", "springbone_v0", "eye_look_range", "flatten_morphs",
    "mats_init", "mats_prefetch", "build_primitives", "mats_make", "mats_finalize",
    "remap_joints", "write_accessors", "build_expressions", "write_glb", "other",
]


def print_stages(pmx_results):
    for cid, r in pmx_results.items():
        print("\n--- 阶段耗时（%s，median=%.3fs，Peak RSS=%.1fMB）---"
              % (r["label"], r["median_s"], r["peak_rss_mb"]))
        tot = r["median_s"] or 1e-9
        for st in STAGE_ORDER:
            v = r["stages"].get(st, 0.0)
            if v < 0.001 and st not in ("read_pmx", "build_primitives", "build_expressions"):
                continue
            pct = v / tot * 100.0
            print("  %-22s  %6.3fs (%5.1f%%) %s" % (st, v, pct, "#" * int(pct / 2.5)))


def _resolve_bench_file(name):
    if os.path.isfile(name):
        return name
    p = os.path.join(BENCH_DIR, name if name.endswith(".json") else name + ".json")
    return p


def print_compare(base, cur):
    print("\n==================== 性能对比 ====================")
    print("基线：%s (%s)  vs  当前：%s (%s)" % (
        base["env"].get("commit", "?"), base["env"].get("timestamp", ""),
        cur["env"].get("commit", "?"), cur["env"].get("timestamp", ""),
    ))
    print("\n%-24s  %8s  %8s  %8s  %7s  |  %15s" % ("用例", "基线(s)", "当前(s)", "变化", "加速比", "Peak RSS (MB)"))
    print("-" * 86)
    for sec in ("pmx", "zip"):
        for cid, cr in (cur.get(sec) or {}).items():
            br = (base.get(sec) or {}).get(cid)
            if not br:
                continue
            b_t, c_t = br["median_s"], cr["median_s"]
            pct = (c_t - b_t) / b_t * 100.0 if b_t > 0 else 0.0
            spd = b_t / c_t if c_t > 0 else 0.0
            flag = " [回退!]" if pct > 5.0 else ""
            b_r, c_r = br.get("peak_rss_mb", 0.0), cr.get("peak_rss_mb", 0.0)
            rss_s = "%.0f -> %.0f (%+.0f)" % (b_r, c_r, c_r - b_r) if b_r else "-"
            print("%-24s  %8.3f  %8.3f  %+7.1f%%  %6.2fx  |  %s%s" % (cid, b_t, c_t, pct, spd, rss_s, flag))

    bb, cb = base.get("batch"), cur.get("batch")
    if bb and cb:
        for k, label in (("serial_s", "batch_4pmx.serial"), ("parallel_4_s", "batch_4pmx.parallel4")):
            b_t, c_t = bb[k], cb[k]
            pct = (c_t - b_t) / b_t * 100.0 if b_t > 0 else 0.0
            spd = b_t / c_t if c_t > 0 else 0.0
            print("%-24s  %8.3f  %8.3f  %+7.1f%%  %6.2fx  |  -" % (label, b_t, c_t, pct, spd))

    # 重点打印主用例的分阶段差值
    for cid in ("aimisi_default", "aimisi_slim_ds", "trailblazer_default"):
        br = (base.get("pmx") or {}).get(cid)
        cr = (cur.get("pmx") or {}).get(cid)
        if not (br and cr):
            continue
        print("\n--- 阶段对比：%s (%.3fs -> %.3fs) ---" % (cid, br["median_s"], cr["median_s"]))
        for st in STAGE_ORDER:
            bv, cv = br["stages"].get(st, 0.0), cr["stages"].get(st, 0.0)
            if max(bv, cv) < 0.005:
                continue
            diff = cv - bv
            pct = (diff / bv * 100.0) if bv > 1e-6 else 0.0
            print("  %-20s  %6.3fs -> %6.3fs  (%+6.3fs / %+5.1f%%)" % (st, bv, cv, diff, pct))


def main(argv=None):
    ap = argparse.ArgumentParser(description="VRMify PMX 性能基准与对比工具")
    ap.add_argument("--runs", type=int, default=3, help="每个用例正式测量次数（默认 3，取中位数）")
    ap.add_argument("--warmup", type=int, default=1, help="预热次数（默认 1）")
    ap.add_argument("--only", nargs="+", default=None, help="只跑指定用例 ID（如 aimisi_default zip_legacy_pmx batch_4pmx startup）")
    ap.add_argument("--save", default=None, help="将结果保存到 tests/.golden/bench/<名>.json")
    ap.add_argument("--compare", default=None, help="跑完后与指定基线名或 JSON 路径对比")
    ap.add_argument("--compare-files", nargs=2, metavar=("BASE", "CUR"), default=None, help="离线对比两份已保存的 JSON")
    ap.add_argument("--_worker", nargs="+", default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    if a._worker:
        kind = a._worker[0]
        cid = a._worker[1] if len(a._worker) > 1 else ""
        if kind == "pmx":
            res = _worker_pmx(cid)
        elif kind == "zip":
            res = _worker_zip(cid)
        elif kind == "batch":
            res = _worker_batch()
        else:
            raise ValueError("unknown worker kind: %s" % kind)
        print("__BENCH_JSON__" + json.dumps(res, ensure_ascii=False))
        return 0

    if a.compare_files:
        with open(_resolve_bench_file(a.compare_files[0]), encoding="utf-8") as f:
            base = json.load(f)
        with open(_resolve_bench_file(a.compare_files[1]), encoding="utf-8") as f:
            cur = json.load(f)
        print_compare(base, cur)
        return 0

    want = set(a.only) if a.only else None
    env = _env_info()
    print("=== VRMify 性能基准（commit=%s · Python %s · Pillow %s · runs=%d, warmup=%d）==="
          % (env["commit"] or "?", env["python"], env["pillow"] or "None", a.runs, a.warmup))

    data = {"env": env, "runs": a.runs, "warmup": a.warmup, "pmx": {}, "zip": {}, "batch": None, "startup": {}}

    pmx_todo = [c for c in PMX_CASES if want is None or c["id"] in want]
    if pmx_todo:
        print("\n[1] PMX → VRM（隔离进程）")
        for c in pmx_todo:
            r = _bench_pmx_case(c, a.runs, a.warmup)
            if r is not None:
                data["pmx"][c["id"]] = r

    zip_todo = [c for c in ZIP_CASES if want is None or c["id"] in want]
    if zip_todo:
        print("\n[2] ZIP 解压（隔离进程）")
        for c in zip_todo:
            r = _bench_zip_case(c, a.runs, a.warmup)
            if r is not None:
                data["zip"][c["id"]] = r

    if want is None or "batch_4pmx" in want:
        print("\n[3] 批量并行（4 个中型 PMX）")
        data["batch"] = _bench_batch(a.runs, a.warmup)

    if want is None or "startup" in want:
        print("\n[4] 冷启动导入")
        data["startup"] = _bench_startup(a.runs)

    if data["pmx"]:
        print_stages(data["pmx"])

    if a.save:
        os.makedirs(BENCH_DIR, exist_ok=True)
        out_path = _resolve_bench_file(a.save)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print("\n基线已保存 → %s" % out_path)

    if a.compare:
        bpath = _resolve_bench_file(a.compare)
        with open(bpath, encoding="utf-8") as f:
            base = json.load(f)
        print_compare(base, data)

    return 0


if __name__ == "__main__":
    sys.exit(main())
