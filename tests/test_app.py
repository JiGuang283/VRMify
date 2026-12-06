# -*- coding: utf-8 -*-
"""界面启动的兜底逻辑：数据目录写不了时改放 %APPDATA%，没有 WebView2 / 窗口起不来时改用浏览器。"""
import json
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.setdefault("VRMIFY_DATA", tempfile.mkdtemp(prefix="m2v_data_"))
from ui import app, server, version  # noqa: E402
from convert import logtext  # noqa: E402


class VersionTest(unittest.TestCase):
    def test_semver(self):
        self.assertRegex(version.__version__, r"^\d+\.\d+\.\d+$")


class DataDirTest(unittest.TestCase):
    def test_env_override(self):
        with mock.patch.dict(os.environ, {"VRMIFY_DATA": "X:/somewhere"}):
            self.assertEqual(server._data_dir(), "X:/somewhere")

    def test_beside_program(self):
        env = {k: v for k, v in os.environ.items() if k != "VRMIFY_DATA"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(server, "_writable", lambda d: True):
            self.assertEqual(server._data_dir(), server.ROOT)

    def test_fallback_to_appdata(self):
        env = {k: v for k, v in os.environ.items() if k != "VRMIFY_DATA"}
        env["APPDATA"] = "Y:/AppData/Roaming"
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(server, "_writable", lambda d: False):
            self.assertEqual(server._data_dir(), os.path.join("Y:/AppData/Roaming", "VRMify"))

    def test_appdata_renamed_from_old_name(self):
        """改名前的 %APPDATA%\\Model-To-VRM 还在、新的没有时改名过去，里面的设置跟着走。"""
        base = tempfile.mkdtemp(prefix="m2v_appdata_")
        os.makedirs(os.path.join(base, "Model-To-VRM"))
        open(os.path.join(base, "Model-To-VRM", "settings.json"), "w").close()
        env = {k: v for k, v in os.environ.items() if k != "VRMIFY_DATA"}
        env["APPDATA"] = base
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(server, "_writable", lambda d: False):
            self.assertEqual(server._data_dir(), os.path.join(base, "VRMify"))
        self.assertTrue(os.path.isfile(os.path.join(base, "VRMify", "settings.json")))
        self.assertFalse(os.path.exists(os.path.join(base, "Model-To-VRM")))

    def test_writable(self):
        self.assertTrue(server._writable(tempfile.mkdtemp(prefix="m2v_w_")))

    def test_macos_app_bundle_uses_application_support(self):
        """macOS .app 即使包目录可写也不把配置/导出藏进 .app 内部，改放 ~/Library/Application Support/VRMify。"""
        env = {k: v for k, v in os.environ.items() if k not in ("VRMIFY_DATA", "APPDATA")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", "/Applications/VRMify.app/Contents/MacOS/VRMify"), \
                mock.patch.object(server, "_writable", lambda d: True), \
                mock.patch.object(os.path, "expanduser", lambda p: "/Users/alice"):
            self.assertTrue(server._is_mac_bundle())
            self.assertEqual(server._data_dir(),
                             os.path.join("/Users/alice", "Library", "Application Support", "VRMify"))

    def test_linux_xdg_fallback(self):
        """Linux 程序目录不可写时优先用 $XDG_DATA_HOME/VRMify，否则回落到 ~/.local/share/VRMify。"""
        env = {k: v for k, v in os.environ.items() if k not in ("VRMIFY_DATA", "APPDATA", "XDG_DATA_HOME")}
        env["XDG_DATA_HOME"] = "/tmp/xdg_home"
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(os, "name", "posix"), \
                mock.patch.object(server, "_writable", lambda d: False):
            self.assertEqual(server._data_dir(), os.path.join("/tmp/xdg_home", "VRMify"))
        env.pop("XDG_DATA_HOME")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(os, "name", "posix"), \
                mock.patch.object(server, "_writable", lambda d: False), \
                mock.patch.object(os.path, "expanduser", lambda p: "/home/alice"):
            self.assertEqual(server._data_dir(), os.path.join("/home/alice", ".local", "share", "VRMify"))


class OutputDefaultTest(unittest.TestCase):
    """界面默认保存到程序目录下的 vrm；旧设置文件里是旧默认值（源文件旁）的换成新默认。"""

    def load(self, saved):
        path = os.path.join(tempfile.mkdtemp(prefix="m2v_set_"), "settings.json")
        if saved is not None:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(saved, f)
        with mock.patch.object(server, "SETTINGS", path):
            return server.Backend._load_settings(None)[0]["output"]

    def test_fresh(self):
        self.assertEqual(self.load(None)["mode"], "app")

    def test_old_default_migrates(self):
        old = {"opts": {"output": {"mode": "beside", "folder": "", "subfolder": True}}}
        self.assertEqual(self.load(old)["mode"], "app")

    def test_own_choice_kept(self):
        mine = {"opts": {"output": {"mode": "folder", "folder": "D:/out", "subfolder": True}}}
        self.assertEqual(self.load(mine)["mode"], "folder")
        # 新版存过的「源文件旁」是自己选的
        self.assertEqual(self.load({"v": 2, "opts": {"output": {"mode": "beside", "folder": "", "subfolder": True}}})["mode"],
                         "beside")

    def test_app_folder_used(self):
        from convert import pipeline
        out = tempfile.mkdtemp(prefix="m2v_app_")
        opts = pipeline.merged({"output": {"mode": "app", "app_folder": out, "subfolder": False}})
        self.assertEqual(pipeline.output_dir("X:/models/a.pmx", opts), out)
        opts["output"].pop("app_folder")                      # 没给路径（命令行）时同「源文件旁」
        self.assertEqual(pipeline.output_dir(os.path.join(out, "a.pmx"), opts), out)


class LayoutTest(unittest.TestCase):
    """拖动调的栏宽存进 settings.json：只收认识的键、夹在范围里；传 None 是恢复默认。"""

    def test_widths_saved_and_clamped(self):
        path = os.path.join(tempfile.mkdtemp(prefix="m2v_ui_"), "settings.json")
        with mock.patch.object(server, "SETTINGS", path):
            b = server.Backend.__new__(server.Backend)
            b.lock = __import__("threading").RLock()
            b.opts, b.lang, b.ui = server.Backend._load_settings(None)
            self.assertEqual(b.ui, {})
            b.set_options(ui={"left": 520.6, "side": 50, "bogus": 3, "sideWide": "x"})
            self.assertEqual(b.ui, {"left": 520, "side": 220})
            b.set_options(ui={"sideWide": 400})
            b.set_options(ui={"left": None})
            self.assertEqual(server.Backend._load_settings(None)[2], {"side": 220, "sideWide": 400})


class SkippedStatusTest(unittest.TestCase):
    """文件里的模型全被「只转换人物」跳过：状态是「已跳过」不是「完成」；关掉这个选项后回到「待转换」。"""

    def test_skipped(self):
        tmp = tempfile.mkdtemp(prefix="m2v_skip_")
        prop = os.path.join(tmp, "剑.pmx")
        with open(prop, "wb") as f:
            f.write(b"PMX ")
        with mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")):
            b = server.Backend()
            try:
                b.add_paths([prop])
                fid = next(iter(b.files))
                with mock.patch.object(server.pipeline, "convert_file", return_value=[]):
                    b._run([fid], b.opts)
                self.assertEqual(b.files[fid]["status"], "skipped")
                end = [e for _, e in b.events if e["type"] == "busy" and not e["busy"]][-1]
                self.assertEqual((end["done"], end["skipped"], end["failed"]), (0, 1, 0))
                b.set_options(dict(b.opts, vrm=dict(b.opts["vrm"], avatar_only=False)))
                self.assertEqual(b.files[fid]["status"], "pending")
            finally:
                b.close()


class PreviewCacheTest(unittest.TestCase):
    """还没转换的文件（压缩包、FBX …）预览时先转一份临时 VRM：换了转换设置要重新转，同样的设置用缓存，
    连点不重复转，转的途中又换了设置时旧的那份不推给页面，每个文件只留最近几份。"""

    def setUp(self):
        import threading
        self.tmp = tempfile.mkdtemp(prefix="m2v_pv_")
        src = os.path.join(self.tmp, "a.fbx")
        with open(src, "wb") as f:
            f.write(b"Kaydara FBX Binary")
        self.patches = [mock.patch.object(server, "SETTINGS", os.path.join(self.tmp, "settings.json")),
                        mock.patch.object(server, "EDITS", os.path.join(self.tmp, "edits.json")),
                        mock.patch.object(server.pipeline, "convert_file", self.fake)]
        for p in self.patches:
            p.start()
        self.calls, self.gate = [], threading.Event()
        self.gate.set()
        self.b = server.Backend()
        self.b.add_paths([src])
        self.fid = next(iter(self.b.files))

    def tearDown(self):
        self.gate.set()
        self.b.close()
        for p in self.patches:
            p.stop()

    def fake(self, src, opts, log=None, out_dir=None, edits=None):
        self.gate.wait(10)
        self.calls.append((opts["vrm"]["spec"], opts["vrm"]["spring_stiffness"]))
        p = os.path.join(out_dir, "a.vrm")
        with open(p, "wb") as f:
            f.write(b"glTF")
        return [p]

    def wait(self):
        import time
        for _ in range(500):
            with self.b.lock:
                if not self.b.preview_jobs:
                    return
            time.sleep(0.01)
        self.fail("preview conversion did not finish")

    def setopt(self, **vrm):
        self.b.set_options(dict(self.b.opts, vrm=dict(self.b.opts["vrm"], **vrm)))

    def shown(self):
        """推给页面的预览事件个数。"""
        return len([e for _, e in self.b.events if e["type"] == "preview" and e.get("url")])

    def test_settings_change_reconverts(self):
        self.assertEqual(self.b.preview(self.fid), {"pending": True})
        self.wait()
        self.assertIn("url", self.b.preview(self.fid))                  # 同样的设置：直接用缓存
        self.assertEqual(self.calls, [("1.0", 1.0)])
        self.setopt(spec="0.x")
        self.assertEqual(self.b.preview(self.fid), {"pending": True})  # 换了版本：重新转
        self.wait()
        self.assertEqual(self.calls[-1], ("0.x", 1.0))
        self.setopt(spec="1.0")
        self.assertIn("url", self.b.preview(self.fid))                  # 改回来：之前那份还在
        self.assertEqual(len(self.calls), 2)
        # 只改输出位置不算换设置
        self.b.set_options(dict(self.b.opts, output={"mode": "folder", "folder": self.tmp, "subfolder": False}))
        self.assertIn("url", self.b.preview(self.fid))

    def test_no_duplicate_job(self):
        self.gate.clear()
        self.assertEqual(self.b.preview(self.fid), {"pending": True})
        self.assertEqual(self.b.preview(self.fid), {"pending": True})
        self.gate.set()
        self.wait()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.shown(), 1)

    def test_superseded_job_not_shown(self):
        self.gate.clear()
        self.b.preview(self.fid)                          # 1.0，还在转
        self.setopt(spec="0.x")
        self.b.preview(self.fid)                          # 用户换成 0.x 又点了预览
        self.gate.set()
        self.wait()
        self.assertEqual(sorted(c[0] for c in self.calls), ["0.x", "1.0"])
        self.assertEqual(self.shown(), 1)                 # 只推 0.x 那份
        f = self.b.files[self.fid]
        want = f["previews"][f["preview_want"]]
        self.assertEqual(f["preview_path"], want[1])

    def test_old_previews_removed(self):
        dirs = []
        for k in range(5):
            self.setopt(spring_stiffness=1.0 + k)
            self.b.preview(self.fid)
            self.wait()
            dirs.append(os.path.dirname(self.b.files[self.fid]["preview_path"]))
        cache = self.b.files[self.fid]["previews"]
        self.assertEqual(len(cache), server._PREVIEW_KEEP)
        self.assertEqual([os.path.isdir(d) for d in dirs], [False, False, True, True, True])


class AutoThumbTest(unittest.TestCase):
    """转换后自动生成的缩略图：记成 auto；手动设置过的不覆盖；不算「调整过」；关掉选项后转换不再带上。"""

    def test_auto_vs_manual(self):
        import base64
        from convert import pmx2vrm
        from formats import vrmio
        from tests import synth
        tmp = tempfile.mkdtemp(prefix="m2v_thumb_")
        pmx = synth.build(os.path.join(tmp, "src"))
        vrm = os.path.join(tmp, "out.vrm")
        pmx2vrm.convert(pmx, vrm)
        png = "data:image/png;base64," + base64.b64encode(vrmio.encode_png(2, 2, [b"\xff" * 8] * 2)).decode()
        with mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")), \
                mock.patch.object(server, "EDITS_DIR", os.path.join(tmp, "edits")):
            b = server.Backend()
            try:
                b.add_paths([pmx])
                fid = next(iter(b.files))
                f = b.files[fid]
                f.update(status="done", outputs=b._outputs([vrm]))

                def meta_thumb():
                    return vrmio.read_glb(vrm)[0]["extensions"]["VRMC_vrm"]["meta"].get("thumbnailImage")

                self.assertTrue(b.tune_thumb(fid, png, auto=True)["ok"])
                self.assertTrue(b.edits_for(f)["thumbnails"]["out"]["auto"])     # 按模型（VRM 文件名）存
                self.assertIsNotNone(meta_thumb())
                self.assertFalse(b._entry(f)["tuned"])               # 只有自动缩略图：不算调整过
                b.tune_save(fid, {"title": "名前"})                   # 调整面板保存：缩略图和标记都留着
                self.assertTrue(b.edits_for(f)["thumbnails"]["out"]["auto"])
                self.assertIsNotNone(meta_thumb())
                b.set_options(dict(b.opts, vrm=dict(b.opts["vrm"], auto_thumb=False)))
                self.assertNotIn("thumbnails", b._convert_edits(f))   # 关掉后转换不再套用自动截的
                self.assertEqual(b._convert_edits(f)["title"], "名前")
                self.assertTrue(b.tune_thumb(fid, png)["ok"])         # 手动设置：去掉标记
                self.assertFalse(b.edits_for(f)["thumbnails"]["out"]["auto"])
                self.assertTrue(b.tune_thumb(fid, png, auto=True)["skipped"])
                self.assertIn("thumbnails", b._convert_edits(f))
            finally:
                b.close()

    def test_per_model(self):
        """一个包里几个模型：缩略图各存各的、只写进自己的 VRM；旧版按文件存的那张分给各个模型。"""
        import base64
        from convert import pmx2vrm, vrm_edit
        from formats import vrmio
        from tests import synth
        tmp = tempfile.mkdtemp(prefix="m2v_thumbs_")
        pmx = synth.build(os.path.join(tmp, "src"))
        vrms = [os.path.join(tmp, n + ".vrm") for n in ("a", "b")]
        for v in vrms:
            pmx2vrm.convert(pmx, v)

        def png(c):
            return "data:image/png;base64," + base64.b64encode(vrmio.encode_png(2, 2, [bytes([c]) * 8] * 2)).decode()

        def thumb(v):
            g, bin_data = vrmio.read_glb(v)
            i = g["extensions"]["VRMC_vrm"]["meta"].get("thumbnailImage")
            if i is None:
                return None
            bv = g["bufferViews"][g["images"][i]["bufferView"]]
            return bin_data[bv.get("byteOffset", 0):bv.get("byteOffset", 0) + bv["byteLength"]]

        with mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")),                 mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")),                 mock.patch.object(server, "EDITS_DIR", os.path.join(tmp, "edits")):
            b = server.Backend()
            try:
                b.add_paths([pmx])
                fid = next(iter(b.files))
                f = b.files[fid]
                f.update(status="done", outputs=b._outputs(vrms))
                self.assertTrue(b.tune_thumb(fid, png(0x10), auto=True, model="a")["ok"])
                self.assertIsNotNone(thumb(vrms[0]))
                self.assertIsNone(thumb(vrms[1]))                      # 只写进 a
                self.assertTrue(b.tune_thumb(fid, png(0x20), auto=True, model="b")["ok"])
                self.assertNotEqual(thumb(vrms[0]), thumb(vrms[1]))
                self.assertEqual(b.tune_info(fid, "b")["model"], "b")
                self.assertTrue(b.tune_info(fid, "b")["thumbnail_auto"])
                b.tune_thumb(fid, png(0x30), model="a")                 # 手动设置 a：a 不再自动更新，b 照常
                self.assertTrue(b.tune_thumb(fid, png(0x40), auto=True, model="a")["skipped"])
                self.assertTrue(b.tune_thumb(fid, png(0x50), auto=True, model="b")["ok"])
                b.tune_thumb(fid, "", model="b")                        # 去掉 b 的，a 的留着
                self.assertIsNone(thumb(vrms[1]))
                self.assertIsNotNone(thumb(vrms[0]))
                # 旧版：一张对所有模型；给 a 单独设置后 b 仍用旧的那张
                old = os.path.join(tmp, "old.png")
                with open(old, "wb") as fh:
                    fh.write(base64.b64decode(png(0x60).split(",", 1)[1]))
                b.edits[b._key(f)] = {"thumbnail": old}
                self.assertEqual(vrm_edit.thumb_for(b.edits_for(f), vrms[1]), old)
                b.tune_thumb(fid, png(0x70), model="a")
                e = b.edits_for(f)
                self.assertNotIn("thumbnail", e)
                self.assertEqual(e["thumbnails"]["b"]["path"], old)
                self.assertNotEqual(e["thumbnails"]["a"]["path"], old)
            finally:
                b.close()


class LanguageTest(unittest.TestCase):
    """界面语言：没选过时跟系统；日志事件带英文版（convert/logtext.py）。"""

    def test_default_follows_the_system(self):
        tmp = tempfile.mkdtemp(prefix="m2v_lang_")
        settings = os.path.join(tmp, "settings.json")
        with mock.patch.object(server, "SETTINGS", settings), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")):
            for sys_lang in ("en", "zh_CN"):
                with mock.patch.object(server, "system_lang", return_value=sys_lang):
                    b = server.Backend()
                    try:
                        self.assertEqual(b.lang, sys_lang)
                    finally:
                        b.close()
            with open(settings, "w", encoding="utf-8") as f:
                json.dump({"v": 2, "lang": "zh_CN"}, f)
            with mock.patch.object(server, "system_lang", return_value="en"):
                b = server.Backend()
                try:
                    self.assertEqual(b.lang, "zh_CN")              # 选过的不变
                finally:
                    b.close()
        self.assertIn(server.system_lang(), server.LANGS)

    def test_macos_apple_languages_fallback(self):
        """macOS Finder 启动 .app 时无 LANG/LC_ALL：回落读 defaults read -g AppleLanguages。"""
        import locale
        env = {k: v for k, v in os.environ.items() if k not in ("LC_ALL", "LC_MESSAGES", "LANG")}
        for stdout, want in (
            ('(\n    "zh-Hans-CN",\n    "en-US"\n)\n', "zh_CN"),
            ('(\n    "en-US",\n    "ja-JP"\n)\n', "en"),
        ):
            fake_r = types.SimpleNamespace(stdout=stdout, returncode=0)
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(os, "name", "posix"), \
                    mock.patch.object(sys, "platform", "darwin"), \
                    mock.patch.object(locale, "getlocale", return_value=(None, None)), \
                    mock.patch.object(server.subprocess, "run", return_value=fake_r):
                self.assertEqual(server.system_lang(), want)

    def test_log_events_carry_english(self):
        tmp = tempfile.mkdtemp(prefix="m2v_lang_")
        with mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")):
            b = server.Backend()
            try:
                b.log("完成，用时 1.5 秒", "ok")
                b.log("没有对照的一句")
                ev = [e for _, e in b.events if e["type"] == "log"][-2:]
                self.assertEqual(ev[0]["en"], "Done in 1.5 s")
                self.assertIsNone(ev[1]["en"])
            finally:
                b.close()


class StalePreviewTest(unittest.TestCase):
    def test_sweep(self):
        """启动时删一天以前遗留的预览临时目录，新的不动。"""
        root = tempfile.mkdtemp(prefix="m2v_tmproot_")
        old, new, other = (os.path.join(root, n) for n in ("model2vrm_preview_old", "vrmify_preview_new", "keep_me"))
        for d in (old, new, other):
            os.makedirs(os.path.join(d, "sub"))
        past = 1_000_000_000
        for d in (old, other):
            os.utime(os.path.join(d, "sub"), (past, past))
            os.utime(d, (past, past))
        with mock.patch.object(server.tempfile, "gettempdir", lambda: root):
            server._sweep_stale_previews()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))
        self.assertTrue(os.path.exists(other))


class WindowFallbackTest(unittest.TestCase):
    """pywebview 换成假模块，_browser_loop 换成记录调用，看 main() 走哪条路。"""

    def run_main(self, webview2, start_error=None, create_error=None, loader=None):
        """webview2：注册表检测的结果；loader：WebView2 加载器报的版本（None = 没有）。→ (_browser_loop 的调用, backend, 假模块)"""
        fake = types.ModuleType("webview")
        fake.settings = {"WEBVIEW2_RUNTIME_PATH": None}

        def create_window(*a, **k):
            if create_error:
                raise create_error
            return types.SimpleNamespace()
        fake.create_window = create_window

        def start(cb=None, **kw):
            if start_error:
                raise start_error
        fake.start = start
        calls, made = [], []
        real_serve = server.serve

        def serve(port=0, **kw):
            r = real_serve(port, **kw)
            made.append(r[0])
            return r
        with mock.patch.dict(sys.modules, {"webview": fake}), \
                mock.patch.object(app, "_webview2_ok", lambda: webview2), \
                mock.patch.object(app, "_webview2_loader_version", lambda: loader), \
                mock.patch.object(server, "serve", serve), \
                mock.patch.object(app, "_browser_loop", lambda *a: calls.append(a)):
            app.main(["--port", "0"])
        return calls, made[0], fake

    def test_window(self):
        calls, b, fake = self.run_main(webview2=True)
        self.assertEqual(calls, [])
        self.assertIsNone(b.mode_note)
        self.assertIsNone(fake.settings["WEBVIEW2_RUNTIME_PATH"])

    def test_no_webview2(self):
        calls, b, _ = self.run_main(webview2=False)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])               # 打开浏览器
        self.assertEqual(b.mode_note["kind"], "no_webview2")
        self.assertEqual(b.state()["mode_note"]["kind"], "no_webview2")
        with open(b.mode_note["log"], encoding="utf-8") as f:
            self.assertIn("WebView2", f.read())     # 原因也写进 startup.log

    def test_registry_misses_but_loader_finds(self):
        """注册表里没有记录、加载器却查到运行时（精简过的系统）：照常开窗口，告诉 pywebview 用 WebView2。"""
        calls, b, fake = self.run_main(webview2=False, loader="120.0.1.2")
        self.assertEqual(calls, [])
        self.assertIsNone(b.mode_note)
        self.assertTrue(fake.settings["WEBVIEW2_RUNTIME_PATH"])

    def test_window_fails(self):
        calls, b, _ = self.run_main(webview2=True, start_error=RuntimeError("boom"))
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])
        self.assertEqual(b.mode_note["kind"], "window_failed")
        self.assertIn("boom", b.mode_note["zh"])
        with open(b.mode_note["log"], encoding="utf-8") as f:
            self.assertIn("Traceback", f.read())

    def test_create_window_fails_falls_back(self):
        calls, b, _ = self.run_main(webview2=True, create_error=RuntimeError("create boom"))
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])
        self.assertEqual(b.mode_note["kind"], "window_failed")
        self.assertIn("create boom", b.mode_note["zh"])

    def test_window_fails_motw_guidance(self):
        from convert import logtext
        ex = RuntimeError("Failed to resolve Python.Runtime.Loader.Initialize from C:\\VRMify\\Python.Runtime.dll")
        calls, b, _ = self.run_main(webview2=True, start_error=ex)
        self.assertEqual(len(calls), 1)
        self.assertEqual(b.mode_note["kind"], "window_failed")
        self.assertIn("解除锁定", b.mode_note["zh"])
        self.assertIn("Unblock", b.mode_note["en"])
        self.assertIn("Unblock", logtext.to_en(b.mode_note["zh"]) or "")

    def test_init_stdio_guards_none_streams(self):
        """console=False 下 sys.stdout/stderr 为 None：提前绑定 UTF-8 devnull，防 pywebview 覆盖成 cp1252。"""
        saved_out, saved_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None
            sys.stderr = None
            app._init_stdio()
            self.assertIsNotNone(sys.stdout)
            self.assertIsNotNone(sys.stderr)
            self.assertEqual(sys.stdout.encoding.lower().replace("_", "-"), "utf-8")
            print("VRMify：测试中文输出", flush=True)
        finally:
            opened = [s for s in (sys.stdout, sys.stderr) if s not in (None, saved_out, saved_err)]
            sys.stdout, sys.stderr = saved_out, saved_err
            for s in opened:
                s.close()

    def test_browser_loop_survives_strict_cp1252_stdout(self):
        """即便外部流仍是严格 cp1252（不支持全角冒号），退回浏览器也必须正常打开页面不崩溃。"""
        import io
        buf = io.BytesIO()
        cp1252_out = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        opened = []
        fake_backend = types.SimpleNamespace(last_seen=0.0, busy=False)
        with mock.patch.object(sys, "stdout", cp1252_out), \
                mock.patch.object(app.webbrowser, "open", lambda u: opened.append(u)), \
                mock.patch.object(app.time, "time", side_effect=[100.0, 200.0]):
            app._browser_loop(fake_backend, "http://127.0.0.1:9999/", True, False)
        self.assertEqual(opened, ["http://127.0.0.1:9999/"])
        self.assertIn(b"127.0.0.1:9999", buf.getvalue())

    def test_dialog_outputs_pure_ascii_json_for_unicode_paths(self):
        """--dialog 必须输出纯 ASCII JSON，避免 cp1252 / gbk 管道下中文日文路径乱码或崩溃。"""
        import io
        buf = io.BytesIO()
        cp1252_out = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        wanted = ["D:\\模型\\叶瞬光\\初音ミク.pmx"]
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(app, "_dialog_win", return_value=wanted) as mock_win, \
                mock.patch.object(sys, "stdout", cp1252_out):
            app._dialog("files")
        mock_win.assert_called_once_with("files")
        cp1252_out.flush()
        raw = buf.getvalue()
        self.assertTrue(all(b < 128 for b in raw))
        self.assertEqual(json.loads(raw.decode("utf-8")), wanted)

    def test_dialog_platform_dispatch_and_macos_linux_parsers(self):
        """_dialog 按平台路由至原生对话框，取消或缺失工具时输出空 JSON 数组。"""
        import io
        import subprocess
        # macOS 多选与目录尾部斜杠归一化
        fake_res = subprocess.CompletedProcess(["osascript"], 0, "/Users/a/模型/\n/Users/a/测试.pmx\n", "")
        with mock.patch("shutil.which", return_value="/usr/bin/osascript"), \
                mock.patch("subprocess.run", return_value=fake_res):
            self.assertEqual(app._dialog_macos("files"), ["/Users/a/模型", "/Users/a/测试.pmx"])
        cancel_res = subprocess.CompletedProcess(["osascript"], 1, "", "User canceled. (-128)")
        with mock.patch("shutil.which", return_value="/usr/bin/osascript"), \
                mock.patch("subprocess.run", return_value=cancel_res):
            self.assertEqual(app._dialog_macos("folder"), [])
        # Linux 无 zenity/kdialog 时返回 None，_dialog 规范输出 []
        buf = io.StringIO()
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch.object(sys, "stdout", buf):
            app._dialog("files")
        self.assertEqual(json.loads(buf.getvalue()), [])

    def test_dialog_win_com_setup_without_showing_ui(self):
        """Windows 实机验证 COM IFileOpenDialog 实例创建、选项与扩展名过滤器配置不报错。"""
        if not sys.platform.startswith("win"):
            self.skipTest("Windows only")
        for mode in ("files", "folder", "uemodel"):
            self.assertEqual(app._dialog_win(mode, _show=False), [], mode)

    def test_webview2_check_runs(self):
        self.assertIsInstance(app._webview2_ok(), bool)

    def test_frozen_linux_browser_mode_has_no_warning(self):
        """Linux 打包版默认不捆绑 pywebview：直接走浏览器模式且不弹黄色警告横幅。"""
        import builtins
        real_import = builtins.__import__

        def block_webview(name, *a, **kw):
            if name == "webview":
                raise ImportError("no webview")
            return real_import(name, *a, **kw)

        calls, made = [], []
        real_serve = server.serve

        def serve(port=0, **kw):
            r = real_serve(port, **kw)
            made.append(r[0])
            return r

        with mock.patch.object(builtins, "__import__", side_effect=block_webview), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(server, "serve", serve), \
                mock.patch.object(app, "_browser_loop", lambda *a: calls.append(a)):
            app.main(["--port", "0"])
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])
        self.assertIsNone(made[0].mode_note)


class CrossPlatformHelpersTest(unittest.TestCase):
    """macOS / Linux 内存检测、打包平台标识、冒烟脚本跨平台解包逻辑。"""

    def test_parallel_free_memory_linux_meminfo(self):
        import builtins
        import io
        from convert import parallel
        fake_mem = "MemTotal:       16384000 kB\nMemFree:         1048576 kB\nMemAvailable:   12582912 kB\n"
        real_open = builtins.open

        def fake_open(path, *a, **kw):
            if path == "/proc/meminfo":
                return io.StringIO(fake_mem)
            return real_open(path, *a, **kw)

        with mock.patch.object(os, "name", "posix"), \
                mock.patch.object(os.path, "exists", lambda p: p == "/proc/meminfo"), \
                mock.patch.object(builtins, "open", side_effect=fake_open):
            self.assertAlmostEqual(parallel.free_memory_gb(), 12.0, places=3)

    def test_parallel_free_memory_macos_vm_stat(self):
        import subprocess
        from convert import parallel
        # 16384 B/page * (65536 + 131072 + 32768 + 32768) pages = 4.0 GiB
        fake_vm = (
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages free:                               65536.\n"
            "Pages active:                            200000.\n"
            "Pages inactive:                          131072.\n"
            "Pages speculative:                        32768.\n"
            "Pages purgeable:                          32768.\n"
        )
        with mock.patch.object(os, "name", "posix"), \
                mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(os.path, "exists", lambda p: False), \
                mock.patch.object(subprocess, "check_output", return_value=fake_vm):
            self.assertAlmostEqual(parallel.free_memory_gb(), 4.0, places=3)

    def test_build_release_platform_tag(self):
        from tools import build_release
        cases = [
            ("win32", "AMD64", "win64"),
            ("darwin", "arm64", "macos-arm64"),
            ("darwin", "x86_64", "macos-x64"),
            ("linux", "x86_64", "linux-x64"),
            ("linux", "aarch64", "linux-arm64"),
        ]
        for plat, mach, want in cases:
            with mock.patch.object(sys, "platform", plat), \
                    mock.patch.object(build_release.platform, "machine", return_value=mach):
                self.assertEqual(build_release._platform_tag(), want)

    def test_smoke_find_exe_linux_tar_gz_and_macos_app(self):
        import shutil
        import tarfile
        from tools import smoke_exe
        tmp = tempfile.mkdtemp(prefix="m2v_smoke_find_")
        try:
            # 1) Linux .tar.gz 解包并定位可执行文件 VRMify
            src_dir = os.path.join(tmp, "src_lin", "VRMify")
            os.makedirs(src_dir)
            bin_path = os.path.join(src_dir, "VRMify")
            with open(bin_path, "wb") as f:
                f.write(b"#!/bin/sh\n")
            os.chmod(bin_path, 0o755)
            tgz = os.path.join(tmp, "VRMify-v1.0.8-linux-x64.tar.gz")
            with tarfile.open(tgz, "w:gz") as tf:
                tf.add(src_dir, arcname="VRMify")
            out_lin = os.path.join(tmp, "out_lin")
            with mock.patch.object(sys, "platform", "linux"):
                found = smoke_exe.find_exe(tgz, out_lin)
            self.assertTrue(os.path.isfile(found))
            self.assertEqual(os.path.basename(found), "VRMify")

            # 2) macOS .app 目录定位 VRMify.app/Contents/MacOS/VRMify
            mac_dir = os.path.join(tmp, "mac_stage", "VRMify", "VRMify.app", "Contents", "MacOS")
            os.makedirs(mac_dir)
            mac_bin = os.path.join(mac_dir, "VRMify")
            with open(mac_bin, "wb") as f:
                f.write(b"\xcf\xfa\xed\xfe")
            with mock.patch.object(sys, "platform", "darwin"):
                found_mac = smoke_exe.find_exe(os.path.join(tmp, "mac_stage"), tmp)
            self.assertEqual(os.path.normpath(found_mac), os.path.normpath(mac_bin))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class UploadTest(unittest.TestCase):
    """浏览器模式：拖入 / 选择的文件传到临时文件夹再加入列表。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m2v_up_")
        self.p = mock.patch.object(server, "UPLOADS", os.path.join(self.tmp, "uploads"))
        self.p.start()
        self.backend, self.srv, self.url = server.serve(0)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.backend.close()
        self.p.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def post(self, key, path, data):
        import urllib.parse
        import urllib.request
        q = urllib.parse.urlencode({"key": key, "path": path})
        with urllib.request.urlopen(urllib.request.Request(self.url + "api/upload?" + q, data=data, method="POST")) as r:
            return json.loads(r.read())

    def done(self, items):
        import urllib.request
        req = urllib.request.Request(self.url + "api/upload/done", data=json.dumps({"items": items}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def test_folder(self):
        self.assertEqual(self.post("k1", "模型/a.pmx", b"PMX data"), {"ok": True})
        self.assertEqual(self.post("k1", "模型/tex/b.png", b"png"), {"ok": True})
        added = self.done([{"key": "k1", "roots": ["模型"]}])["added"]
        self.assertEqual(len(added), 1)
        f = self.backend.files[added[0]]
        self.assertTrue(f["path"].startswith(server.UPLOADS))
        self.assertEqual(os.path.relpath(f["path"], server.UPLOADS).split(os.sep)[1:], ["模型", "a.pmx"])
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(f["path"]), "tex", "b.png")))
        # 同样的东西再传一次：落在同一个位置（调整按路径保存），已经在列表里就不重复加
        self.assertEqual(self.post("k1", "模型/a.pmx", b"PMX data"), {"ok": True})
        self.assertEqual(self.done([{"key": "k1", "roots": ["模型"]}])["added"], [])
        # 「保存在源文件旁边」：传进来的文件改存到程序目录
        opts = {"output": {"mode": "beside"}}
        self.assertEqual(self.backend._opts_for(f["path"], opts)["output"]["mode"], "app")
        self.assertIs(self.backend._opts_for(os.path.join(self.tmp, "x.pmx"), opts), opts)

    def test_paths_stay_inside(self):
        self.post("k2", "../../evil.pmx", b"x")
        self.post("k2", "a:b?.pmx", b"x")
        names = sorted(os.listdir(self.backend._upload_dir("k2")))
        self.assertEqual(names, ["a_b_.pmx", "evil.pmx"])

    def test_lone_pmx_warns(self):
        self.post("k3", "单独.pmx", b"x")
        after = self.backend.events[-1][0] if self.backend.events else 0
        self.assertEqual(len(self.done([{"key": "k3", "roots": ["单独.pmx"]}])["added"]), 1)
        logs = [e["msg"] for s, e in self.backend.events if s > after and e["type"] == "log"]
        self.assertTrue(any("单独.pmx" in m and "贴图" in m for m in logs), logs)
        self.assertTrue(all(logtext.to_en(m) for m in logs))


class ArchivePreviewTest(unittest.TestCase):
    """统一 VRM 预览、多模型压缩包目录、单模型按需预览、解压缓存 LRU 与按模型调整隔离。"""

    def setUp(self):
        import shutil
        self._shutil = shutil
        self.tmp = tempfile.mkdtemp(prefix="m2v_arch_")
        self.patches = [
            mock.patch.object(server, "SETTINGS", os.path.join(self.tmp, "settings.json")),
            mock.patch.object(server, "EDITS", os.path.join(self.tmp, "edits.json")),
            mock.patch.object(server, "EDITS_DIR", os.path.join(self.tmp, "edits")),
        ]
        for p in self.patches:
            p.start()
        self.b = server.Backend()

    def tearDown(self):
        self.b.close()
        for p in self.patches:
            p.stop()
        self._shutil.rmtree(self.tmp, ignore_errors=True)

    def wait_idle(self):
        import time
        for _ in range(500):
            with self.b.lock:
                if not self.b.preview_jobs and not self.b.extract_jobs:
                    return
            time.sleep(0.01)
        self.fail("background preview / extract job did not finish")

    def _make_zip(self, name, entries):
        import zipfile
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            for rel, data in entries.items():
                zf.writestr(rel, data)
        return path

    def test_loose_pmx_vrm_preview_and_formal_switch(self):
        """散装 PMX：未转换生成临时 VRM 并缓存；转换后直接返回正式输出 VRM；只转 PMX 输出同样转临时 VRM 预览。"""
        pmx = os.path.join(self.tmp, "hero.pmx")
        with open(pmx, "wb") as f:
            f.write(b"PMX ")
        self.b.add_paths([pmx])
        fid = next(iter(self.b.files))
        calls = []

        def fake_conv(src, opts, log=None, out_dir=None, edits=None):
            calls.append(src)
            stem = os.path.splitext(os.path.basename(src))[0]
            out = os.path.join(out_dir, stem + ".vrm")
            with open(out, "wb") as fh:
                fh.write(b"glTF")
            return [out]

        with mock.patch.object(server.pipeline, "convert_file", fake_conv):
            self.assertEqual(self.b.preview(fid), {"pending": True})
            self.wait_idle()
            pv = [e for _, e in self.b.events if e["type"] == "preview"][-1]
            self.assertEqual((pv["source"], pv["name"], pv["model"]), ("preview", "hero.vrm", "hero"))
            self.assertTrue(pv["url"].startswith("/file/"))
            # 同设置再次点预览直接命中缓存
            r_hit = self.b.preview(fid)
            self.assertEqual((r_hit["source"], r_hit["name"]), ("preview", "hero.vrm"))
            self.assertEqual(len(calls), 1)
            # 只转 PMX 的输出：点输出仍按临时 VRM 预览
            out_pmx = os.path.join(self.tmp, "exported.pmx")
            with open(out_pmx, "wb") as fh:
                fh.write(b"PMX ")
            self.b.files[fid].update(status="done", outputs=self.b._outputs([out_pmx]))
            self.assertEqual(self.b.preview(fid, output=0), {"pending": True})
            self.wait_idle()
            self.assertEqual(calls[-1], out_pmx)

        # 正式 VRM 输出：直接返回正式文件，不触发临时转换
        formal = os.path.join(self.tmp, "hero.vrm")
        with open(formal, "wb") as f:
            f.write(b"glTF")
        self.b.files[fid].update(status="done", outputs=self.b._outputs([formal]))
        r_out = self.b.preview(fid)
        self.assertEqual((r_out["source"], r_out["name"], r_out["model"]), ("output", "hero.vrm", "hero"))

    def test_archive_directory_and_single_member_preview(self):
        """多模型压缩包：解压一次列出目录；每次只转当前选中的单个模型，切回已预览成员秒命中缓存。"""
        z = self._make_zip("pack.zip", {
            "models/a.pmx": b"PMX " + b"A" * 2048,
            "models/b.pmx": b"PMX " + b"B" * 4096,
        })
        self.b.add_paths([z])
        fid = next(iter(self.b.files))

        scan_calls = []
        real_scan = server.pipeline.scan_container

        def spy_scan(*a, **kw):
            scan_calls.append(a[0])
            return real_scan(*a, **kw)

        conv_members = []

        def fake_member(member, out_dir, opts=None, log=None, edits=None):
            conv_members.append(member["rel"])
            out = os.path.join(out_dir, member["name"] + ".vrm")
            with open(out, "wb") as fh:
                fh.write(b"glTF")
            return [out]

        with mock.patch.object(server.pipeline, "scan_container", spy_scan), \
                mock.patch.object(server.pipeline, "convert_member", fake_member):
            # 首次预览：解压列出目录，仅转换默认成员（最大的 models/b.pmx）
            self.assertEqual(self.b.preview(fid), {"pending": True})
            self.wait_idle()
            self.assertEqual(len(scan_calls), 1)
            self.assertEqual(conv_members, ["models/b.pmx"])
            mems = self.b.archive_members(fid)
            self.assertTrue(mems["ready"])
            self.assertEqual([m["rel"] for m in mems["members"]], ["models/a.pmx", "models/b.pmx"])
            pv_b = [e for _, e in self.b.events if e["type"] == "preview"][-1]
            self.assertEqual((pv_b["source"], pv_b["member"], pv_b["model"], pv_b["name"]),
                             ("preview", "models/b.pmx", "b", "b.vrm"))
            # 此时 a 尚未预览，tune_info(a) 不应误借 b 的 VRM
            self.assertFalse(self.b.tune_info(fid, model="a")["ready"])
            # 切到 a.pmx：命中解压缓存，只转 models/a.pmx 这单个模型
            self.assertEqual(self.b.preview(fid, member="models/a.pmx"), {"pending": True})
            self.wait_idle()
            self.assertEqual(len(scan_calls), 1)
            self.assertEqual(conv_members, ["models/b.pmx", "models/a.pmx"])
            # 切回 b.pmx：直接命中 VRM 预览缓存，不重复解压也不重复转换
            rb = self.b.preview(fid, member="models/b.pmx")
            self.assertEqual((rb["source"], rb["member"], rb["model"]), ("preview", "models/b.pmx", "b"))
            self.assertEqual(len(scan_calls), 1)
            self.assertEqual(len(conv_members), 2)
            # _tune_targets 同时包含两个已预览成员的临时 VRM
            self.assertEqual(sorted(os.path.basename(p) for p in self.b._tune_targets(self.b.files[fid])),
                             ["a.vrm", "b.vrm"])

    def test_extract_lru_eviction_and_remove_cleanup(self):
        """解压缓存超过 _EXTRACT_KEEP 时按 LRU 清理最旧的临时目录但保留 members 元数据；remove 时清理全部临时文件。"""
        fids = []
        for i in range(server._EXTRACT_KEEP + 1):
            z = self._make_zip("z%d.zip" % i, {"m%d.pmx" % i: b"PMX " + b"x" * 16})
            fids.extend(self.b.add_paths([z]))
        dirs = []
        for fid in fids:
            self.b.archive_members(fid)
            self.wait_idle()
            dirs.append(self.b.files[fid]["extract"]["dir"])
        # 最早解压的第 0 个目录被回收，但 members 清单仍在；其余保留
        self.assertFalse(os.path.isdir(dirs[0]))
        self.assertNotIn("extract", self.b.files[fids[0]])
        self.assertEqual(len(self.b.files[fids[0]]["members"]), 1)
        for d in dirs[1:]:
            self.assertTrue(os.path.isdir(d))

        def fake_member(member, out_dir, opts=None, log=None, edits=None):
            out = os.path.join(out_dir, member["name"] + ".vrm")
            with open(out, "wb") as fh:
                fh.write(b"glTF")
            return [out]

        # 点第 0 个预览会按需重新解压并生成临时 VRM
        with mock.patch.object(server.pipeline, "convert_member", fake_member):
            self.assertEqual(self.b.preview(fids[0]), {"pending": True})
            self.wait_idle()
        self.assertTrue(os.path.isdir(self.b.files[fids[0]]["extract"]["dir"]))
        # remove 后彻底删掉该文件的临时目录
        tmp_dir = os.path.join(self.b.tmp, fids[0])
        self.assertTrue(os.path.isdir(tmp_dir))
        self.b.remove([fids[0]])
        self.assertFalse(os.path.exists(tmp_dir))

    def test_per_model_tune_isolation(self):
        """多模型压缩包：对模型 a 与 b 分别保存调整，互不串扰且各自只写进自己的 VRM。"""
        from convert import pmx2vrm
        from formats import vrmio
        from tests import synth
        pmx = synth.build(os.path.join(self.tmp, "src"))
        z = self._make_zip("multi.zip", {"a.pmx": b"PMX ", "b.pmx": b"PMX "})
        self.b.add_paths([z])
        fid = next(iter(self.b.files))
        vrms = [os.path.join(self.tmp, n + ".vrm") for n in ("a", "b")]
        for v in vrms:
            pmx2vrm.convert(pmx, v)
        self.b.files[fid].update(status="done", outputs=self.b._outputs(vrms))

        def title_of(v):
            return vrmio.read_glb(v)[0]["extensions"]["VRMC_vrm"]["meta"].get("name")

        self.assertEqual(self.b.tune_save(fid, {"title": "模型甲"}, model="a")["applied"], 1)
        self.assertEqual(title_of(vrms[0]), "模型甲")
        self.assertNotEqual(title_of(vrms[1]), "模型甲")
        self.assertEqual(self.b.tune_save(fid, {"title": "模型乙"}, model="b")["applied"], 1)
        self.assertEqual(title_of(vrms[0]), "模型甲")
        self.assertEqual(title_of(vrms[1]), "模型乙")
        self.assertEqual(self.b.tune_info(fid, model="a")["edits"].get("title"), "模型甲")
        self.assertEqual(self.b.tune_info(fid, model="b")["edits"].get("title"), "模型乙")
        # 清空模型甲不影响模型乙
        self.b.tune_save(fid, {}, model="a")
        self.assertNotEqual(title_of(vrms[0]), "模型甲")
        self.assertEqual(title_of(vrms[1]), "模型乙")

    def test_http_archive_members_and_vrm_preview(self):
        """HTTP 接口：/api/archive/members 与 /api/preview（指定 member）生成单模型临时 VRM 并通过 /file/ 读取。"""
        import time
        import urllib.request
        from tests import synth
        src = os.path.dirname(synth.build(os.path.join(self.tmp, "synth_src"), "a"))
        with open(os.path.join(src, "a.pmx"), "rb") as fh:
            pmx_bytes = fh.read()
        z = self._make_zip("http_pack.zip", {
            "sub/a.pmx": pmx_bytes,
            "sub/b.pmx": pmx_bytes,
        })
        backend, srv, url = server.serve(0)
        try:
            def post(path, body):
                req = urllib.request.Request(url + path, data=json.dumps(body).encode("utf-8"),
                                             headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read())

            fid = post("api/add", {"paths": [z]})["added"][0]
            self.assertEqual(post("api/archive/members", {"id": fid}), {"pending": True})
            for _ in range(300):
                res = post("api/archive/members", {"id": fid})
                if res.get("ready"):
                    break
                time.sleep(0.01)
            self.assertEqual([m["rel"] for m in res["members"]], ["sub/a.pmx", "sub/b.pmx"])
            self.assertEqual(post("api/preview", {"id": fid, "member": "sub/b.pmx"}), {"pending": True})
            for _ in range(500):
                with backend.lock:
                    if not backend.preview_jobs and not backend.extract_jobs:
                        break
                time.sleep(0.01)
            pv = post("api/preview", {"id": fid, "member": "sub/b.pmx"})
            self.assertEqual((pv["source"], pv["member"], pv["model"]), ("preview", "sub/b.pmx", "b"))
            with urllib.request.urlopen(url.rstrip("/") + pv["url"]) as r:
                self.assertEqual((r.status, r.read()[:4]), (200, b"glTF"))
        finally:
            srv.shutdown()
            srv.server_close()
            backend.close()

    def test_http_encrypted_archive_password_flow(self):
        """加密压缩包端到端：无密码触发 need_password → 错密报 wrong 并清理 → 正确密码仅存内存、可预览且可转换。"""
        import time
        import urllib.request
        from tests import synth
        from tests.test_convert import PipelineTest

        src = os.path.dirname(synth.build(os.path.join(self.tmp, "enc_src"), "a"))
        with open(os.path.join(src, "a.pmx"), "rb") as fh:
            pmx_bytes = fh.read()
        z1 = os.path.join(self.tmp, "locked1.zip")
        z2 = os.path.join(self.tmp, "locked2.zip")
        PipelineTest._make_encrypted_zip(z1, {"m/a.pmx": pmx_bytes}, "pw123")
        PipelineTest._make_encrypted_zip(z2, {"m/b.pmx": pmx_bytes}, "pw123")

        backend, srv, url = server.serve(0)
        try:
            def post(path, body):
                req = urllib.request.Request(url + path, data=json.dumps(body).encode("utf-8"),
                                             headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read())

            def wait_idle():
                for _ in range(500):
                    with backend.lock:
                        if not backend.preview_jobs and not backend.extract_jobs and not backend.busy:
                            return
                    time.sleep(0.01)

            f1, f2 = post("api/add", {"paths": [z1, z2]})["added"]

            # 1) 无密码预览 → 标记 need_password="need"
            post("api/preview", {"id": f1})
            wait_idle()
            st = {x["id"]: x for x in backend.state()["files"]}
            self.assertEqual(st[f1].get("need_password"), "need")

            # 2) 输入错误密码 → 标记 need_password="wrong" 且内存中错误密码被清掉
            post("api/archive/password", {"id": f1, "password": "bad"})
            post("api/preview", {"id": f1})
            wait_idle()
            st = {x["id"]: x for x in backend.state()["files"]}
            self.assertEqual(st[f1].get("need_password"), "wrong")
            self.assertNotIn(f1, backend.passwords)

            # 让 f2 也进入 need_password 状态，验证 apply_all=True 同时解锁两个
            post("api/archive/members", {"id": f2})
            wait_idle()
            r = post("api/archive/password", {"id": f1, "password": "pw123", "all": True})
            self.assertEqual(set(r["ids"]), {f1, f2})

            # 密码绝不落盘到 settings.json / edits.json，也不出现在 state() 里
            self.assertNotIn("pw123", json.dumps(backend.state()))
            for cfg in (server.SETTINGS, server.EDITS):
                if os.path.isfile(cfg):
                    with open(cfg, encoding="utf-8") as fh:
                        self.assertNotIn("pw123", fh.read())

            # 3) 正确密码后预览与转换均成功
            post("api/preview", {"id": f1})
            wait_idle()
            pv = post("api/preview", {"id": f1})
            self.assertEqual(pv["source"], "preview")

            out_dir = os.path.join(self.tmp, "enc_out")
            backend.set_options({"output": {"mode": "folder", "folder": out_dir, "subfolder": False}})
            self.assertTrue(post("api/convert", {"ids": [f1, f2]})["started"])
            wait_idle()
            st = {x["id"]: x for x in backend.state()["files"]}
            self.assertEqual((st[f1]["status"], st[f2]["status"]), ("done", "done"))
            self.assertIsNone(st[f1].get("need_password"))

            # 4) 移除文件同时清理内存中的密码
            post("api/remove", {"ids": [f1]})
            self.assertNotIn(f1, backend.passwords)
        finally:
            srv.shutdown()
            srv.server_close()
            backend.close()


if __name__ == "__main__":
    unittest.main()


