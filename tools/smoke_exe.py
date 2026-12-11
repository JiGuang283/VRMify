# -*- coding: utf-8 -*-
"""发布前的冒烟测试：启动打包好的 exe，通过它自己的 HTTP 接口转换几个合成模型，检查结果。

    python tools/smoke_exe.py dist/VRMify-v0.1.2-win64.zip     发布用的 zip
    python tools/smoke_exe.py dist/VRMify                      解开的程序文件夹（或 exe 本身）

单元测试测的是源码；这里测的是**打包以后**还能不能用：PyInstaller 漏打的模块（某种输入格式
用到的 fbx2pmx / unitypackage_unpack / archive …）、漏打的页面和预览库、exe 起不来，都只在这里暴露。

步骤（数据目录用临时文件夹，不碰本机的 settings.json / edits.json）：
  1. 用 tests/synth.py 合成 PMX，再做出 zip、FBX、unitypackage 三种输入；
  2. `VRMify.exe --no-open --port N` 启动，等 /api/ping；
  3. 版本号要和 ui/version.py 一致；页面、预览组件、three.js / three-vrm 都能取到；
  4. 加入四个文件 → 转换 → 等转换结束：每个都成功、各出一个 VRM，日志里没有错误；
  5. 每个 VRM 过 tools/qa/check_vrm（装了 jsonschema 时含官方 Schema）；
  6. 预览（临时 VRM、正式 VRM）和调整面板的接口能用。
有任何一项失败退出码为 1，exe 的输出打印在最后。GitHub Actions 的 release.yml 打包后会跑它。
"""
import argparse
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
APP = "VRMify"
STATIC = ["/", "/app.css", "/icon.png", "/app.js", "/core.js", "/files.js", "/options.js", "/run.js",
          "/preview.js", "/tune.js", "/spring-batch.js", "/layout.js", "/rules.js", "/thumbs.js", "/i18n.js",
          "/viewer/viewer-core.js", "/viewer/vendor/three/three.module.min.js",
          "/viewer/vendor/three-vrm/three-vrm.module.min.js"]


class Failed(Exception):
    pass


def make_inputs(folder):
    """合成模型 → {名字: 路径}：PMX（含 BMP/TGA 贴图）、zip、FBX、unitypackage、psk、uemodel、xps。"""
    import struct
    from formats import fbxout, pmxio
    from tests import _synth_formats, synth

    # PMX：额外塞入 160×160 BMP 与 TGA 贴图（> tex_max=128），供 tex_max + tex_jpeg 验证瘦身后的 Pillow 插件白名单
    pmx = synth.build(os.path.join(folder, "pmx"), "合成")
    pmx_dir = os.path.dirname(pmx)
    m = pmxio.read_pmx(pmx)
    w, h = 160, 160
    bmp_px = bytearray(w * h * 4)
    tga_px = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            o4 = (y * w + x) * 4
            bmp_px[o4:o4 + 4] = bytes(((x * 2) & 255, (y * 2) & 255, ((x + y) * 3) & 255, 255))
            o3 = (y * w + x) * 3
            tga_px[o3:o3 + 3] = bytes((((x * 3) ^ y) & 255, (y * 2) & 255, (x * 2) & 255))
    bmp_hdr = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, len(bmp_px), 0, 0, 0, 0)
    with open(os.path.join(pmx_dir, "tex", "skin.bmp"), "wb") as f:
        f.write(b"BM" + struct.pack("<IHHI", 14 + len(bmp_hdr) + len(bmp_px), 0, 0, 14 + len(bmp_hdr)) + bmp_hdr + bmp_px)
    tga_hdr = struct.pack("<BBBHHBHHHHBB", 0, 0, 2, 0, 0, 0, 0, 0, w, h, 24, 0x20)
    with open(os.path.join(pmx_dir, "tex", "cloth.tga"), "wb") as f:
        f.write(tga_hdr + tga_px)
    m["textures"].extend(["tex/skin.bmp", "tex/cloth.tga"])
    if len(m["materials"]) >= 2:
        m["materials"][0]["tex"] = len(m["textures"]) - 2
        m["materials"][1]["tex"] = len(m["textures"]) - 1
    pmxio.write_pmx(m, pmx)

    src = os.path.dirname(synth.build(os.path.join(folder, "zip_src"), "合成zip"))     # 输出名不和 PMX 的撞
    zp = os.path.join(folder, "合成包.zip")
    with zipfile.ZipFile(zp, "w") as z:
        for d, _, fs in os.walk(src):
            for fn in fs:
                p = os.path.join(d, fn)
                z.write(p, os.path.join("合成包", os.path.relpath(p, src)))
    fbx = os.path.join(folder, "fbx", "Synth.fbx")
    os.makedirs(os.path.dirname(fbx))
    # FBX 用英文骨名：导出会把日文名换成下划线，那样认不出人形骨架、会被「只转换人物」跳过
    fbxout.export_pmx(synth.build(os.path.join(folder, "fbx_src"), "Synth", english=True), fbx,
                      log=lambda *a, **k: None)
    pkg = os.path.join(folder, "Synth.unitypackage")
    with tarfile.open(pkg, "w:gz") as tf:
        guid = "%032x" % 1
        tf.add(fbx, guid + "/asset")
        info = tarfile.TarInfo(guid + "/pathname")
        data = b"Assets/Synth/SynthPkg.fbx"                 # 输出名不和单独的 FBX 撞
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    psk = _synth_formats.write_psk(os.path.join(folder, "psk", "SynthPsk.psk"))
    # 固定用标准库 GZIP，避免宿主机碰巧装了 zstandard 而打包产物未捆绑时误报失败
    ue = _synth_formats.write_uemodel(os.path.join(folder, "ue", "SynthUe.uemodel"), version=10, compress="GZIP")
    xps = _synth_formats.write_xps(os.path.join(folder, "xps", "SynthXps.xps"))
    return {"pmx": pmx, "zip": zp, "fbx": fbx, "unitypackage": pkg, "psk": psk, "uemodel": ue, "xps": xps}


def find_exe(target, tmp):
    low = target.lower()
    if os.path.isfile(target) and low.endswith(".zip"):
        dest = os.path.join(tmp, "app")
        os.makedirs(dest, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.run(["ditto", "-x", "-k", target, dest], check=True)
        else:
            with zipfile.ZipFile(target) as z:
                z.extractall(dest)
                if os.name != "nt":
                    for info in z.infolist():
                        mode = info.external_attr >> 16
                        if mode & 0o111:
                            p = os.path.join(dest, info.filename)
                            if os.path.isfile(p):
                                os.chmod(p, mode & 0o777)
        target = dest
    elif os.path.isfile(target) and low.endswith((".tar.gz", ".tgz")):
        dest = os.path.join(tmp, "app")
        os.makedirs(dest, exist_ok=True)
        with tarfile.open(target) as tf:
            kw = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            tf.extractall(dest, **kw)
        target = dest
    if os.path.isdir(target):
        if sys.platform.startswith("win"):
            for d, _, fs in os.walk(target):
                if APP + ".exe" in fs:
                    return os.path.join(d, APP + ".exe")
            raise Failed("在 %s 里没找到 %s.exe" % (target, APP))
        if sys.platform == "darwin":
            for d, dirs, _ in os.walk(target):
                if APP + ".app" in dirs:
                    cand = os.path.join(d, APP + ".app", "Contents", "MacOS", APP)
                    if os.path.isfile(cand):
                        return cand
        for d, _, fs in os.walk(target):
            if APP in fs:
                p = os.path.join(d, APP)
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    return p
        raise Failed("在 %s 里没找到可执行程序 %s" % (target, APP))
    return target


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port

    def get(self, path, timeout=30):
        try:
            with urllib.request.urlopen(self.base + path, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""

    def json(self, path, body=None, timeout=60):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))


def run(exe, inputs, tmp, report, timeout):
    from tools.qa import check_vrm
    from ui.version import __version__

    if sys.platform.startswith("win"):
        # pywebview edgechromium.py 导入时会无条件调用 interop_dll_path(arch) 遍历 3 个架构目录
        rt_root = os.path.join(os.path.dirname(exe), "_internal", "webview", "lib", "runtimes")
        missing_rt = [
            arch for arch in ("win-arm64", "win-x64", "win-x86")
            if not os.path.isfile(os.path.join(rt_root, arch, "native", "WebView2Loader.dll"))
        ]
        if missing_rt:
            raise Failed("Windows 打包缺失 WebView2 runtimes 目录（独立窗口会启动失败）：%s" % ", ".join(missing_rt))
        report("Windows WebView2 全部 3 个架构加载器目录完整")

    port = free_port()
    env = dict(os.environ, VRMIFY_DATA=os.path.join(tmp, "data"))
    out_log = open(os.path.join(tmp, "exe.log"), "wb")
    proc = subprocess.Popen([exe, "--no-open", "--port", str(port)], env=env, cwd=tmp,
                            stdout=out_log, stderr=subprocess.STDOUT)
    c = Client(port)
    try:
        t0 = time.time()
        while True:
            if proc.poll() is not None:
                raise Failed("exe 启动后退出了（退出码 %s）" % proc.returncode)
            try:
                c.get("/api/ping", timeout=2)
                break
            except OSError:
                if time.time() - t0 > 90:
                    raise Failed("90 秒内 /api/ping 没有响应")
                time.sleep(0.5)
        report("启动 %.1f 秒" % (time.time() - t0))

        st = c.json("/api/state")
        if st.get("version") != __version__:
            raise Failed("版本号 %r，ui/version.py 是 %r" % (st.get("version"), __version__))
        app_out = st.get("app_out") or ""
        if not os.path.normcase(app_out).startswith(os.path.normcase(env["VRMIFY_DATA"])):
            raise Failed("默认输出目录 %r 不在数据目录里" % app_out)
        report("版本 %s · 默认输出 %s" % (__version__, app_out))

        for p in STATIC:
            code, body = c.get(p)
            if code != 200 or not body:
                raise Failed("取不到 %s（HTTP %s）" % (p, code))
        report("页面和预览库 %d 个文件都在" % len(STATIC))

        # 验证打包后的 convert/rules/default.json 与规则接口可用
        rinfo = c.json("/api/rules")
        if not rinfo.get("sig") or not rinfo.get("builtin"):
            raise Failed("/api/rules 异常（内置 default.json 可能漏打包）：%s" % str(rinfo)[:300])
        rrel = c.json("/api/rules/reload", {})
        if not rrel.get("sig"):
            raise Failed("/api/rules/reload 异常：%s" % str(rrel)[:300])
        report("内置转换规则与 /api/rules 接口正常")

        # 开启 tex_max + tex_jpeg 验证瘦身后的 Pillow BMP/TGA/PNG/JPEG 插件白名单
        c.json("/api/options", {"opts": {"vrm": {"tex_max": 128, "tex_jpeg": True}}})

        ids = c.json("/api/add", {"paths": list(inputs.values())})["added"]
        files = {f["id"]: f for f in c.json("/api/state")["files"]}
        kinds = sorted(files[i]["kind"] for i in ids)
        if len(ids) != len(inputs):
            raise Failed("加入了 %d 个文件，应为 %d（%s）" % (len(ids), len(inputs), kinds))
        report("加入 %s" % " / ".join(kinds))

        # 没转换之前，PMX 预览会先快速转一份临时 VRM：/file/… 返回 glTF
        pmx_id = next(i for i in ids if files[i]["kind"] == "pmx")
        pv_seq = c.json("/api/state")["seq"]
        pv = c.json("/api/preview", {"id": pmx_id})
        if pv.get("pending"):
            pv_end = time.time() + timeout
            while time.time() < pv_end:
                for ev in c.json("/api/events?after=%d" % pv_seq, timeout=30)["events"]:
                    pv_seq = max(pv_seq, ev["seq"])
                    if ev.get("type") == "preview" and ev.get("file") == pmx_id:
                        pv = ev
                        break
                if pv.get("url") or pv.get("error"):
                    break
        code, body = c.get(pv.get("url") or "/missing")
        if code != 200 or not body.startswith(b"glTF"):
            raise Failed("临时 VRM 预览取不到：%s" % pv)

        # 切到「只转 PMX」模式：验证原样 PMX 直通预览 GLB（kind="pmx" 且不含 VRMC_vrm），再切回 VRM
        c.json("/api/options", {"opts": {"target": "pmx"}})
        pmx_seq = c.json("/api/state")["seq"]
        pv_pmx = c.json("/api/preview", {"id": pmx_id})
        if pv_pmx.get("pending"):
            pv_end = time.time() + timeout
            while time.time() < pv_end:
                for ev in c.json("/api/events?after=%d" % pmx_seq, timeout=30)["events"]:
                    pmx_seq = max(pmx_seq, ev["seq"])
                    if ev.get("type") == "preview" and ev.get("file") == pmx_id:
                        pv_pmx = ev
                        break
                if pv_pmx.get("url") or pv_pmx.get("error"):
                    break
        code, body = c.get(pv_pmx.get("url") or "/missing")
        if code != 200 or not body.startswith(b"glTF") or pv_pmx.get("kind") != "pmx":
            raise Failed("原样 PMX 预览异常：%s" % pv_pmx)
        c.json("/api/options", {"opts": {"target": "vrm", "vrm": {"tex_max": 128, "tex_jpeg": True}}})

        seq = c.json("/api/state")["seq"]
        if not c.json("/api/convert", {"ids": []}).get("started"):
            raise Failed("/api/convert 没有开始")
        errors, msgs, t0, finished = [], [], time.time(), None
        while finished is None:
            if time.time() - t0 > timeout:
                raise Failed("%d 秒内没转完" % timeout)
            for ev in c.json("/api/events?after=%d" % seq, timeout=30)["events"]:
                seq = max(seq, ev["seq"])
                if ev.get("type") == "log":
                    msgs.append(ev["msg"])
                    if ev.get("tag") == "err":
                        errors.append(ev["msg"])
                if ev.get("type") == "busy" and ev.get("busy") is False:
                    finished = ev
        report("转换 %.1f 秒：成功 %s、失败 %s" % (time.time() - t0, finished.get("done"), finished.get("failed")))
        if errors:
            raise Failed("日志里有错误：\n" + "\n".join(errors)[-3000:])
        # 几个文件会同时转：子进程也是这个 exe（靠 ui/app.py 的 freeze_support）；退回逐个转说明多进程坏了
        if any("无法启动子进程" in m for m in msgs):
            raise Failed("打包后的 exe 开不起转换子进程（退回了逐个转换）")
        report(next((m for m in msgs if m.startswith("并行转换")), "一个一个转（这台机器的 CPU / 内存只够一个）"))

        validators, why = check_vrm.load_validators()
        if why:
            report(why)
        files = {f["id"]: f for f in c.json("/api/state")["files"]}
        vrm_url = None
        for i in ids:
            f = files[i]
            vrms = [o for o in f["outputs"] if o["path"].lower().endswith(".vrm")]
            if f["status"] != "done" or len(vrms) != 1:
                raise Failed("%s：状态 %s，VRM 输出 %d 个（%s）" % (f["name"], f["status"], len(vrms), f.get("error")))
            path = vrms[0]["path"]
            if not os.path.isfile(path):
                raise Failed("%s：输出文件不存在 %s" % (f["name"], path))
            errs, _, summary = check_vrm.check(path, validators)
            if errs:
                raise Failed("%s 校验失败：\n  %s" % (os.path.basename(path), "\n  ".join(errs[:10])))
            report("%-14s → %s（%.2f MB）" % (f["kind"], os.path.basename(path), os.path.getsize(path) / 1048576.0))
            vrm_url = vrm_url or vrms[0]["url"]

        code, body = c.get(vrm_url)
        if code != 200 or not body.startswith(b"glTF"):
            raise Failed("VRM 文件预览取不到：%s" % vrm_url)
        tune = c.json("/api/tune", {"id": pmx_id})
        if tune.get("error") or not tune.get("expressions"):
            raise Failed("调整面板的接口异常：%s" % str(tune)[:300])
        tsave = c.json("/api/tune/save", {"id": pmx_id, "edits": {"title": "SmokeTuned"}})
        if not tsave.get("ok") or tsave.get("applied", 0) < 1:
            raise Failed("/api/tune/save 写入失败：%s" % tsave)
        from formats import vrmio
        pmx_vrm = next(o["path"] for o in files[pmx_id]["outputs"] if o["path"].lower().endswith(".vrm"))
        g_pmx = vrmio.read_glb(pmx_vrm)[0]
        if g_pmx["extensions"]["VRMC_vrm"]["meta"]["name"] != "SmokeTuned":
            raise Failed("/api/tune/save 未更新 VRM 标题")
        jpegs = [im for im in g_pmx.get("images", []) if im.get("mimeType") == "image/jpeg"]
        if len(jpegs) < 2:
            raise Failed("开启 tex_jpeg 后 BMP/TGA 贴图未全部转为 JPEG（仅 %d 张；Pillow 插件可能缺漏）" % len(jpegs))
        report("预览、调整写回与 Pillow JPEG/BMP/TGA 编码正常")

        # 再跑一次单文件 VRM 0.x 转换并通过官方 VRM 0.0 Schema 校验
        c.json("/api/options", {"opts": {"vrm": {"spec": "0.x"}}})
        seq0 = c.json("/api/state")["seq"]
        if not c.json("/api/convert", {"ids": [pmx_id]}).get("started"):
            raise Failed("VRM 0.x /api/convert 没有开始")
        t0x, fin0 = time.time(), None
        while fin0 is None:
            if time.time() - t0x > timeout:
                raise Failed("VRM 0.x 转换超时")
            for ev in c.json("/api/events?after=%d" % seq0, timeout=30)["events"]:
                seq0 = max(seq0, ev["seq"])
                if ev.get("type") == "busy" and ev.get("busy") is False:
                    fin0 = ev
        f_pmx0 = {f["id"]: f for f in c.json("/api/state")["files"]}[pmx_id]
        vrm0 = next((o["path"] for o in f_pmx0["outputs"] if o["path"].lower().endswith(".vrm")), None)
        if f_pmx0["status"] != "done" or not vrm0:
            raise Failed("VRM 0.x 转换失败：%s" % f_pmx0.get("error"))
        errs0, _, summ0 = check_vrm.check(vrm0, validators)
        if errs0 or summ0.get("spec") != "0.x":
            raise Failed("VRM 0.x 校验失败：%s" % (errs0[:5] or summ0))
        report("VRM 0.x 转换与校验正常")

        if proc.poll() is not None:
            raise Failed("exe 中途退出了（退出码 %s）" % proc.returncode)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        out_log.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="打包后的 exe 冒烟测试")
    ap.add_argument("target", help="发布 zip、解开的程序文件夹或 exe")
    ap.add_argument("--timeout", type=int, default=300, help="转换的最长等待秒数")
    ap.add_argument("--keep", action="store_true", help="保留临时文件夹（看输出和 exe 日志）")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    tmp = tempfile.mkdtemp(prefix="vrmify_smoke_")
    ok = False
    try:
        exe = find_exe(os.path.abspath(a.target), tmp)
        print("exe：%s" % exe)
        inputs = make_inputs(os.path.join(tmp, "inputs"))
        run(exe, inputs, tmp, lambda m: print("  ✓ " + m, flush=True), a.timeout)
        ok = True
        print("冒烟测试通过")
    except Failed as e:
        print("✗ %s" % e)
    except Exception as e:  # noqa: BLE001  接口返回了意料之外的东西：同样算失败，照样打印 exe 输出
        print("✗ %s: %s" % (type(e).__name__, e))
    finally:
        log = os.path.join(tmp, "exe.log")
        if not ok and os.path.isfile(log):
            with open(log, "rb") as f:
                print("---- exe 输出（最后 4000 字）----\n" + f.read().decode("utf-8", "replace")[-4000:])
        if a.keep:
            print("临时文件夹：%s" % tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
