# -*- coding: utf-8 -*-
"""界面启动兜底（ui/app.py）与跨平台内存/发布/冒烟辅助函数单元测试。"""
import builtins
import io
import json
import os
import subprocess
import sys
import tarfile
import types
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tests._helpers import DummyServer, TempDirMixin, ensure_test_data_dir

ensure_test_data_dir()

from convert import logtext, parallel  # noqa: E402
from tools import build_release, smoke_exe  # noqa: E402
from ui import app, server, version  # noqa: E402


class WindowFallbackTest(TempDirMixin, unittest.TestCase):
    """pywebview 换成假模块、server.serve 换成轻量替身，验证 main() 启动路由与兜底行为。"""

    def run_main(self, webview2, start_error=None, create_error=None, loader=None):
        fake = types.ModuleType("webview")
        fake.settings = {"WEBVIEW2_RUNTIME_PATH": None}

        def create_window(*a, **k):
            if create_error:
                raise create_error
            return types.SimpleNamespace()

        def start(cb=None, **kw):
            if start_error:
                raise start_error

        fake.create_window = create_window
        fake.start = start
        calls, made = [], []

        def fake_serve(port=0, **kw):
            b = server.Backend(rules_ui=bool(kw.get("rules_ui")))
            made.append(b)
            return b, DummyServer(), "http://127.0.0.1:12345/"

        tmp = self.make_tempdir("vrmify_appwin_")
        with mock.patch.object(server, "DATA_DIR", tmp), \
                mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")), \
                mock.patch.dict(sys.modules, {"webview": fake}), \
                mock.patch.object(app, "_webview2_ok", lambda: webview2), \
                mock.patch.object(app, "_webview2_loader_version", lambda: loader), \
                mock.patch.object(server, "serve", fake_serve), \
                mock.patch.object(app, "_browser_loop", lambda *a: calls.append(a)):
            app.main(["--port", "0"])
        return calls, made[0], fake

    def test_window_normal_and_loader_fallback(self):
        calls, b, fake = self.run_main(webview2=True)
        self.assertEqual(calls, [])
        self.assertIsNone(b.mode_note)
        self.assertIsNone(fake.settings["WEBVIEW2_RUNTIME_PATH"])

        # 注册表查不到但加载器查到运行时：仍用原生窗口并写入运行时路径
        calls2, b2, fake2 = self.run_main(webview2=False, loader="120.0.1.2")
        self.assertEqual(calls2, [])
        self.assertIsNone(b2.mode_note)
        self.assertTrue(fake2.settings["WEBVIEW2_RUNTIME_PATH"])

    def test_no_webview2_falls_back_to_browser(self):
        calls, b, _ = self.run_main(webview2=False)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])
        self.assertEqual(b.mode_note["kind"], "no_webview2")
        self.assertEqual(b.state()["mode_note"]["kind"], "no_webview2")
        self.assertTrue(any(lg.get("tag") == "warn" and "WebView2" in lg.get("msg", "") for lg in b.state()["logs"]))
        with open(b.mode_note["log"], encoding="utf-8") as f:
            self.assertIn("WebView2", f.read())

    def test_crash_hooks_write_disk_log_and_restore(self):
        tmp = self.make_tempdir("vrmify_crash_")
        orig_sys = sys.excepthook
        b = server.Backend()
        self.addCleanup(b.close)
        with mock.patch.object(server, "DATA_DIR", tmp):
            restore = app._install_crash_hooks(lambda: b)
            try:
                try:
                    raise RuntimeError("boom-hook")
                except RuntimeError:
                    et, ev, etb = sys.exc_info()
                    with mock.patch.object(sys, "stderr", io.StringIO()):
                        sys.excepthook(et, ev, etb)
            finally:
                restore()
        self.assertIs(sys.excepthook, orig_sys)
        log_path = os.path.join(tmp, "vrmify.log")
        self.assertTrue(os.path.isfile(log_path))
        with open(log_path, encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("boom-hook", txt)
        self.assertTrue(any(lg.get("tag") == "err" and "boom-hook" in lg.get("msg", "") for lg in b.state()["logs"]))

    def test_window_errors_fall_back_to_browser(self):
        for label, kw, needle in (
            ("start_error", {"start_error": RuntimeError("boom")}, "boom"),
            ("create_error", {"create_error": RuntimeError("create boom")}, "create boom"),
        ):
            with self.subTest(label):
                calls, b, _ = self.run_main(webview2=True, **kw)
                self.assertEqual(len(calls), 1)
                self.assertTrue(calls[0][2])
                self.assertEqual(b.mode_note["kind"], "window_failed")
                self.assertIn(needle, b.mode_note["zh"])
                with open(b.mode_note["log"], encoding="utf-8") as f:
                    self.assertIn("Traceback", f.read())

    def test_window_fails_motw_guidance(self):
        ex = RuntimeError("Failed to resolve Python.Runtime.Loader.Initialize from C:\\VRMify\\Python.Runtime.dll")
        calls, b, _ = self.run_main(webview2=True, start_error=ex)
        self.assertEqual(len(calls), 1)
        self.assertEqual(b.mode_note["kind"], "window_failed")
        self.assertIn("解除锁定", b.mode_note["zh"])
        self.assertIn("Unblock", b.mode_note["en"])
        self.assertIn("Unblock", logtext.to_en(b.mode_note["zh"]) or "")

    def test_init_stdio_guards_none_streams(self):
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

    def test_dialog_ascii_json_and_platform_dispatch(self):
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

        fake_res = subprocess.CompletedProcess(["osascript"], 0, "/Users/a/模型/\n/Users/a/测试.pmx\n", "")
        with mock.patch("shutil.which", return_value="/usr/bin/osascript"), \
                mock.patch("subprocess.run", return_value=fake_res):
            self.assertEqual(app._dialog_macos("files"), ["/Users/a/模型", "/Users/a/测试.pmx"])
        cancel_res = subprocess.CompletedProcess(["osascript"], 1, "", "User canceled. (-128)")
        with mock.patch("shutil.which", return_value="/usr/bin/osascript"), \
                mock.patch("subprocess.run", return_value=cancel_res):
            self.assertEqual(app._dialog_macos("folder"), [])

        sbuf = io.StringIO()
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch.object(sys, "stdout", sbuf):
            app._dialog("files")
        self.assertEqual(json.loads(sbuf.getvalue()), [])

    def test_dialog_win_com_setup_without_showing_ui(self):
        """Windows 实机验证 COM IFileOpenDialog 实例创建、选项与扩展名过滤器配置不报错。"""
        if not sys.platform.startswith("win"):
            self.skipTest("Windows only")
        for mode in ("files", "folder", "uemodel"):
            self.assertEqual(app._dialog_win(mode, _show=False), [], mode)

    def test_semver_and_webview2_check(self):
        self.assertRegex(version.__version__, r"^\d+\.\d+\.\d+$")
        self.assertIsInstance(app._webview2_ok(), bool)

    def test_frozen_linux_browser_mode_has_no_warning(self):
        real_import = builtins.__import__

        def block_webview(name, *a, **kw):
            if name == "webview":
                raise ImportError("no webview")
            return real_import(name, *a, **kw)

        calls, made = [], []

        def fake_serve(port=0, **kw):
            b = server.Backend(rules_ui=bool(kw.get("rules_ui")))
            made.append(b)
            return b, DummyServer(), "http://127.0.0.1:12345/"

        tmp = self.make_tempdir("vrmify_lin_")
        with mock.patch.object(server, "DATA_DIR", tmp), \
                mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")), \
                mock.patch.object(builtins, "__import__", side_effect=block_webview), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(server, "serve", fake_serve), \
                mock.patch.object(app, "_browser_loop", lambda *a: calls.append(a)):
            app.main(["--port", "0"])
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])
        self.assertIsNone(made[0].mode_note)


class CrossPlatformHelpersTest(TempDirMixin, unittest.TestCase):
    """macOS / Linux 内存检测、打包平台标识、冒烟脚本跨平台解包逻辑。"""

    def test_parallel_free_memory_linux_and_macos(self):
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
        tmp = self.make_tempdir("vrmify_smoke_find_")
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

        mac_dir = os.path.join(tmp, "mac_stage", "VRMify", "VRMify.app", "Contents", "MacOS")
        os.makedirs(mac_dir)
        mac_bin = os.path.join(mac_dir, "VRMify")
        with open(mac_bin, "wb") as f:
            f.write(b"\xcf\xfa\xed\xfe")
        with mock.patch.object(sys, "platform", "darwin"):
            found_mac = smoke_exe.find_exe(os.path.join(tmp, "mac_stage"), tmp)
        self.assertEqual(os.path.normpath(found_mac), os.path.normpath(mac_bin))


if __name__ == "__main__":
    unittest.main()
