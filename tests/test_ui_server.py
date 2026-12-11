# -*- coding: utf-8 -*-
"""界面后端（ui/server.py）单元测试：数据目录、设置迁移、预览缓存/租约、自动缩略图、上传与多模型压缩包。"""
import base64
import json
import locale
import os
import sys
import threading
import time
import types
import unittest
import urllib.parse
import urllib.request
import zipfile
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tests._helpers import TempDirMixin, ensure_test_data_dir, make_encrypted_zip, running_server

ensure_test_data_dir()

from convert import logtext, pipeline, pmx2vrm, vrm_edit  # noqa: E402
from formats import vrmio  # noqa: E402
from tests import synth  # noqa: E402
from ui import server  # noqa: E402


class DataDirAndSettingsTest(TempDirMixin, unittest.TestCase):
    """数据目录选择兜底、旧目录迁移、输出默认迁移、栏宽校验与跳过状态恢复。"""

    def test_data_dir_resolution_and_migration(self):
        with mock.patch.dict(os.environ, {"VRMIFY_DATA": "X:/somewhere"}):
            self.assertEqual(server._data_dir(), "X:/somewhere")

        env = {k: v for k, v in os.environ.items() if k != "VRMIFY_DATA"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(server, "_writable", lambda d: True):
            self.assertEqual(server._data_dir(), server.ROOT)

        env_app = dict(env, APPDATA="Y:/AppData/Roaming")
        with mock.patch.dict(os.environ, env_app, clear=True), mock.patch.object(server, "_writable", lambda d: False):
            self.assertEqual(server._data_dir(), os.path.join("Y:/AppData/Roaming", "VRMify"))

        # 旧名 Model-To-VRM 自动迁移至 VRMify
        base = self.make_tempdir("vrmify_appdata_")
        os.makedirs(os.path.join(base, "Model-To-VRM"))
        open(os.path.join(base, "Model-To-VRM", "settings.json"), "w").close()
        with mock.patch.dict(os.environ, dict(env, APPDATA=base), clear=True), \
                mock.patch.object(server, "_writable", lambda d: False):
            self.assertEqual(server._data_dir(), os.path.join(base, "VRMify"))
        self.assertTrue(os.path.isfile(os.path.join(base, "VRMify", "settings.json")))
        self.assertFalse(os.path.exists(os.path.join(base, "Model-To-VRM")))

    def test_writable_true_and_unwritable_false(self):
        d = self.make_tempdir("vrmify_writable_")
        self.assertTrue(server._writable(d))
        # 以同名普通文件占位，目录创建/写入必须失败并返回 False
        blocker = os.path.join(d, "not_a_dir")
        with open(blocker, "wb") as f:
            f.write(b"x")
        self.assertFalse(server._writable(os.path.join(blocker, "child")))

    def test_macos_app_bundle_and_linux_xdg_fallback(self):
        env = {k: v for k, v in os.environ.items() if k not in ("VRMIFY_DATA", "APPDATA", "XDG_DATA_HOME")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", "/Applications/VRMify.app/Contents/MacOS/VRMify"), \
                mock.patch.object(server, "_writable", lambda d: True), \
                mock.patch.object(os.path, "expanduser", lambda p: "/Users/alice"):
            self.assertTrue(server._is_mac_bundle())
            self.assertEqual(server._data_dir(),
                             os.path.join("/Users/alice", "Library", "Application Support", "VRMify"))

        with mock.patch.dict(os.environ, dict(env, XDG_DATA_HOME="/tmp/xdg_home"), clear=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(os, "name", "posix"), \
                mock.patch.object(server, "_writable", lambda d: False):
            self.assertEqual(server._data_dir(), os.path.join("/tmp/xdg_home", "VRMify"))
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(os, "name", "posix"), \
                mock.patch.object(server, "_writable", lambda d: False), \
                mock.patch.object(os.path, "expanduser", lambda p: "/home/alice"):
            self.assertEqual(server._data_dir(), os.path.join("/home/alice", ".local", "share", "VRMify"))

    def test_output_default_and_migration(self):
        def load(saved):
            path = os.path.join(self.make_tempdir("vrmify_set_"), "settings.json")
            if saved is not None:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(saved, f)
            with mock.patch.object(server, "SETTINGS", path):
                return server.Backend._load_settings(None)[0]["output"]

        self.assertEqual(load(None)["mode"], "app")
        self.assertEqual(load({"opts": {"output": {"mode": "beside", "folder": "", "subfolder": True}}})["mode"], "app")
        self.assertEqual(load({"opts": {"output": {"mode": "folder", "folder": "D:/out", "subfolder": True}}})["mode"], "folder")
        self.assertEqual(load({"v": 2, "opts": {"output": {"mode": "beside", "folder": "", "subfolder": True}}})["mode"], "beside")

        out = self.make_tempdir("vrmify_appout_")
        opts = pipeline.merged({"output": {"mode": "app", "app_folder": out, "subfolder": False}})
        self.assertEqual(pipeline.output_dir("X:/models/a.pmx", opts), out)
        opts["output"].pop("app_folder")
        self.assertEqual(pipeline.output_dir(os.path.join(out, "a.pmx"), opts), out)

    def test_layout_widths_saved_and_clamped(self):
        path = os.path.join(self.make_tempdir("vrmify_ui_"), "settings.json")
        with mock.patch.object(server, "SETTINGS", path):
            b = server.Backend.__new__(server.Backend)
            b.lock = threading.RLock()
            b.opts, b.lang, b.ui = server.Backend._load_settings(None)
            self.assertEqual(b.ui, {})
            b.set_options(ui={"left": 520.6, "side": 50, "bogus": 3, "sideWide": "x"})
            self.assertEqual(b.ui, {"left": 520, "side": 220})
            b.set_options(ui={"sideWide": 400})
            b.set_options(ui={"left": None})
            self.assertEqual(server.Backend._load_settings(None)[2], {"side": 220, "sideWide": 400})

    def test_skipped_status_resets_when_avatar_only_toggled(self):
        tmp = self.make_tempdir("vrmify_skip_")
        prop = os.path.join(tmp, "剑.pmx")
        with open(prop, "wb") as f:
            f.write(b"PMX ")
        with mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")):
            b = server.Backend()
            self.addCleanup(b.close)
            b.add_paths([prop])
            fid = next(iter(b.files))
            with mock.patch.object(server.pipeline, "convert_file", return_value=[]):
                b._run([fid], b.opts)
            self.assertEqual(b.files[fid]["status"], "skipped")
            end = [e for _, e in b.events if e["type"] == "busy" and not e["busy"]][-1]
            self.assertEqual((end["done"], end["skipped"], end["failed"]), (0, 1, 0))
            b.set_options(dict(b.opts, vrm=dict(b.opts["vrm"], avatar_only=False)))
            self.assertEqual(b.files[fid]["status"], "pending")


class PreviewCacheTest(TempDirMixin, unittest.TestCase):
    """临时 VRM 预览缓存：设置变更重转、防重入、过期任务不推送、LRU 上限与正式输出切换。"""

    def setUp(self):
        self.tmp = self.make_tempdir("vrmify_pv_")
        src = os.path.join(self.tmp, "a.fbx")
        with open(src, "wb") as f:
            f.write(b"Kaydara FBX Binary")
        for target, val in (
            ("SETTINGS", os.path.join(self.tmp, "settings.json")),
            ("EDITS", os.path.join(self.tmp, "edits.json")),
        ):
            p = mock.patch.object(server, target, val)
            p.start()
            self.addCleanup(p.stop)
        p_conv = mock.patch.object(server.pipeline, "convert_file", self.fake)
        p_conv.start()
        self.addCleanup(p_conv.stop)
        self.calls, self.gate = [], threading.Event()
        self.gate.set()
        self.b = server.Backend()
        self.addCleanup(self.b.close)
        self.addCleanup(self.gate.set)
        self.b.add_paths([src])
        self.fid = next(iter(self.b.files))

    def fake(self, src, opts, log=None, out_dir=None, edits=None):
        self.gate.wait(10)
        self.calls.append((src, opts["vrm"]["spec"], opts["vrm"]["spring_stiffness"]))
        stem = os.path.splitext(os.path.basename(src))[0]
        p = os.path.join(out_dir, stem + ".vrm")
        with open(p, "wb") as f:
            f.write(b"glTF")
        return [p]

    def wait(self):
        for _ in range(500):
            with self.b.lock:
                if not self.b.preview_jobs:
                    return
            time.sleep(0.01)
        self.fail("preview conversion did not finish")

    def setopt(self, **vrm):
        self.b.set_options(dict(self.b.opts, vrm=dict(self.b.opts["vrm"], **vrm)))

    def shown(self):
        return len([e for _, e in self.b.events if e["type"] == "preview" and e.get("url")])

    def test_settings_change_cache_hit_and_formal_switch(self):
        self.assertEqual(self.b.preview(self.fid), {"pending": True})
        self.wait()
        r_hit = self.b.preview(self.fid)
        self.assertEqual((r_hit["source"], r_hit["name"]), ("preview", "a.vrm"))
        self.assertEqual(len(self.calls), 1)

        self.setopt(spec="0.x")
        self.assertEqual(self.b.preview(self.fid), {"pending": True})
        self.wait()
        self.assertEqual(self.calls[-1][1:], ("0.x", 1.0))

        self.setopt(spec="1.0")
        self.assertIn("url", self.b.preview(self.fid))
        self.assertEqual(len(self.calls), 2)

        # 输出位置变化不触发重转
        self.b.set_options(dict(self.b.opts, output={"mode": "folder", "folder": self.tmp, "subfolder": False}))
        self.assertIn("url", self.b.preview(self.fid))

        # 只转 PMX 输出：仍生成临时 VRM 预览
        out_pmx = os.path.join(self.tmp, "exported.pmx")
        with open(out_pmx, "wb") as fh:
            fh.write(b"PMX ")
        self.b.files[self.fid].update(status="done", outputs=self.b._outputs([out_pmx]))
        self.assertEqual(self.b.preview(self.fid, output=0), {"pending": True})
        self.wait()
        self.assertEqual(self.calls[-1][0], out_pmx)

        # 正式 VRM 输出：直接返回正式文件，不触发临时转换
        formal = os.path.join(self.tmp, "hero.vrm")
        with open(formal, "wb") as fh:
            fh.write(b"glTF")
        self.b.files[self.fid].update(status="done", outputs=self.b._outputs([formal]))
        r_out = self.b.preview(self.fid)
        self.assertEqual((r_out["source"], r_out["name"], r_out["model"]), ("output", "hero.vrm", "hero"))

    def test_no_duplicate_and_superseded_job_not_shown(self):
        self.gate.clear()
        self.assertEqual(self.b.preview(self.fid), {"pending": True})
        self.assertEqual(self.b.preview(self.fid), {"pending": True})
        self.gate.set()
        self.wait()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.shown(), 1)

        self.gate.clear()
        self.setopt(spec="0.x")
        self.b.preview(self.fid)
        self.setopt(spring_stiffness=2.0)
        self.b.preview(self.fid)
        self.gate.set()
        self.wait()
        self.assertEqual(self.shown(), 2)
        f = self.b.files[self.fid]
        self.assertEqual(f["preview_path"], f["previews"][f["preview_want"]][1])

    def test_old_previews_evicted(self):
        dirs = []
        for k in range(5):
            self.setopt(spring_stiffness=1.0 + k)
            self.b.preview(self.fid)
            self.wait()
            dirs.append(os.path.dirname(self.b.files[self.fid]["preview_path"]))
        self.assertEqual(len(self.b.files[self.fid]["previews"]), server._PREVIEW_KEEP)
        self.assertEqual([os.path.isdir(d) for d in dirs], [False, False, True, True, True])


class AutoThumbLanguageAndSweepTest(TempDirMixin, unittest.TestCase):
    """自动缩略图、按模型隔离缩略图、界面语言跟随系统、过期预览目录清扫。"""

    def test_auto_vs_manual_and_per_model_thumbs(self):
        tmp = self.make_tempdir("vrmify_thumb_")
        pmx = synth.build(os.path.join(tmp, "src"))
        vrms = [os.path.join(tmp, n + ".vrm") for n in ("a", "b")]
        for v in vrms:
            pmx2vrm.convert(pmx, v)

        png = lambda c: "data:image/png;base64," + base64.b64encode(vrmio.encode_png(2, 2, [bytes([c]) * 8] * 2)).decode()

        def thumb_bytes(v):
            g, bin_data = vrmio.read_glb(v)
            i = g["extensions"]["VRMC_vrm"]["meta"].get("thumbnailImage")
            if i is None:
                return None
            bv = g["bufferViews"][g["images"][i]["bufferView"]]
            return bin_data[bv.get("byteOffset", 0):bv.get("byteOffset", 0) + bv["byteLength"]]

        with mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")), \
                mock.patch.object(server, "EDITS_DIR", os.path.join(tmp, "edits")):
            b = server.Backend()
            self.addCleanup(b.close)
            b.add_paths([pmx])
            fid = next(iter(b.files))
            f = b.files[fid]
            f.update(status="done", outputs=b._outputs(vrms))

            # 自动缩略图按模型隔离且不算 tuned；关闭 auto_thumb 后不应用自动缩略图
            self.assertTrue(b.tune_thumb(fid, png(0x10), auto=True, model="a")["ok"])
            self.assertIsNotNone(thumb_bytes(vrms[0]))
            self.assertIsNone(thumb_bytes(vrms[1]))
            self.assertFalse(b._entry(f)["tuned"])

            b.tune_save(fid, {"title": "名前"}, model="a")
            self.assertTrue(b.edits_for(f)["thumbnails"]["a"]["auto"])
            b.set_options(dict(b.opts, vrm=dict(b.opts["vrm"], auto_thumb=False)))
            self.assertNotIn("thumbnails", b._convert_edits(f))
            b.set_options(dict(b.opts, vrm=dict(b.opts["vrm"], auto_thumb=True)))

            # 手动设置 a 后自动不再覆盖，b 仍可独立自动更新与移除
            self.assertTrue(b.tune_thumb(fid, png(0x20), auto=True, model="b")["ok"])
            self.assertNotEqual(thumb_bytes(vrms[0]), thumb_bytes(vrms[1]))
            self.assertTrue(b.tune_info(fid, "b")["thumbnail_auto"])
            self.assertTrue(b.tune_thumb(fid, png(0x30), model="a")["ok"])
            self.assertFalse(b.edits_for(f)["thumbnails"]["a"]["auto"])
            self.assertTrue(b.tune_thumb(fid, png(0x40), auto=True, model="a")["skipped"])
            self.assertTrue(b.tune_thumb(fid, png(0x50), auto=True, model="b")["ok"])
            b.tune_thumb(fid, "", model="b")
            self.assertIsNone(thumb_bytes(vrms[1]))
            self.assertIsNotNone(thumb_bytes(vrms[0]))

            # 旧版全局 thumbnail 迁移到 per-model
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

    def test_language_system_fallback_and_log_english(self):
        tmp = self.make_tempdir("vrmify_lang_")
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
                    self.assertEqual(b.lang, "zh_CN")
                    b.log("完成，用时 1.5 秒", "ok")
                    b.log("没有对照的一句")
                    ev = [e for _, e in b.events if e["type"] == "log"][-2:]
                    self.assertEqual(ev[0]["en"], "Done in 1.5 s")
                    self.assertIsNone(ev[1]["en"])
                finally:
                    b.close()
        self.assertIn(server.system_lang(), server.LANGS)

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

    def test_sweep_stale_previews(self):
        root = self.make_tempdir("vrmify_tmproot_")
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


class UploadHttpTest(TempDirMixin, unittest.TestCase):
    """浏览器模式 HTTP 上传：目录保持、路径穿越消毒、单 PMX 缺贴图提示。"""

    def setUp(self):
        self.tmp = self.make_tempdir("vrmify_up_")
        p = mock.patch.object(server, "UPLOADS", os.path.join(self.tmp, "uploads"))
        p.start()
        self.addCleanup(p.stop)
        cm = running_server(server)
        self.backend, self.srv, self.url = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)

    def post(self, key, path, data):
        q = urllib.parse.urlencode({"key": key, "path": path})
        with urllib.request.urlopen(urllib.request.Request(self.url + "api/upload?" + q, data=data, method="POST")) as r:
            return json.loads(r.read())

    def done(self, items):
        req = urllib.request.Request(self.url + "api/upload/done", data=json.dumps({"items": items}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def test_folder_dedup_and_beside_redirect(self):
        self.assertEqual(self.post("k1", "模型/a.pmx", b"PMX data"), {"ok": True})
        self.assertEqual(self.post("k1", "模型/tex/b.png", b"png"), {"ok": True})
        added = self.done([{"key": "k1", "roots": ["模型"]}])["added"]
        self.assertEqual(len(added), 1)
        f = self.backend.files[added[0]]
        self.assertTrue(f["path"].startswith(server.UPLOADS))
        self.assertEqual(os.path.relpath(f["path"], server.UPLOADS).split(os.sep)[1:], ["模型", "a.pmx"])
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(f["path"]), "tex", "b.png")))

        self.assertEqual(self.post("k1", "模型/a.pmx", b"PMX data"), {"ok": True})
        self.assertEqual(self.done([{"key": "k1", "roots": ["模型"]}])["added"], [])
        opts = {"output": {"mode": "beside"}}
        self.assertEqual(self.backend._opts_for(f["path"], opts)["output"]["mode"], "app")
        self.assertIs(self.backend._opts_for(os.path.join(self.tmp, "x.pmx"), opts), opts)

    def test_paths_stay_inside_and_lone_pmx_warns(self):
        self.post("k2", "../../evil.pmx", b"x")
        self.post("k2", "a:b?.pmx", b"x")
        self.assertEqual(sorted(os.listdir(self.backend._upload_dir("k2"))), ["a_b_.pmx", "evil.pmx"])

        self.post("k3", "单独.pmx", b"x")
        after = self.backend.events[-1][0] if self.backend.events else 0
        self.assertEqual(len(self.done([{"key": "k3", "roots": ["单独.pmx"]}])["added"]), 1)
        logs = [e["msg"] for s, e in self.backend.events if s > after and e["type"] == "log"]
        self.assertTrue(any("单独.pmx" in m and "贴图" in m for m in logs), logs)
        self.assertTrue(all(logtext.to_en(m) for m in logs))


class ArchivePreviewAndLeaseTest(TempDirMixin, unittest.TestCase):
    """多模型压缩包目录、单模型按需预览、解压缓存 LRU 与租约复用、按模型调整隔离、加密包 HTTP 流程。"""

    def setUp(self):
        self.tmp = self.make_tempdir("vrmify_arch_")
        for target, val in (
            ("SETTINGS", os.path.join(self.tmp, "settings.json")),
            ("EDITS", os.path.join(self.tmp, "edits.json")),
            ("EDITS_DIR", os.path.join(self.tmp, "edits")),
        ):
            p = mock.patch.object(server, target, val)
            p.start()
            self.addCleanup(p.stop)
        self.b = server.Backend()
        self.addCleanup(self.b.close)

    def wait_idle(self, backend=None):
        b = backend or self.b
        for _ in range(500):
            with b.lock:
                if not b.preview_jobs and not b.extract_jobs and not b.busy:
                    return
            time.sleep(0.01)
        self.fail("background preview / extract / convert job did not finish")

    def _make_zip(self, name, entries):
        path = os.path.join(self.tmp, name)
        with zipfile.ZipFile(path, "w") as zf:
            for rel, data in entries.items():
                zf.writestr(rel, data)
        return path

    def test_archive_directory_and_single_member_preview(self):
        z = self._make_zip("pack.zip", {
            "models/a.pmx": b"PMX " + b"A" * 2048,
            "models/b.pmx": b"PMX " + b"B" * 4096,
        })
        self.b.add_paths([z])
        fid = next(iter(self.b.files))
        scan_calls, conv_members = [], []
        real_scan = server.pipeline.scan_container

        def spy_scan(*a, **kw):
            scan_calls.append(a[0])
            return real_scan(*a, **kw)

        def fake_member(member, out_dir, opts=None, log=None, edits=None):
            conv_members.append(member["rel"])
            out = os.path.join(out_dir, member["name"] + ".vrm")
            with open(out, "wb") as fh:
                fh.write(b"glTF")
            return [out]

        with mock.patch.object(server.pipeline, "scan_container", spy_scan), \
                mock.patch.object(server.pipeline, "convert_member", fake_member):
            self.assertEqual(self.b.preview(fid), {"pending": True})
            self.wait_idle()
            self.assertEqual(len(scan_calls), 1)
            self.assertEqual(conv_members, ["models/b.pmx"])
            mems = self.b.archive_members(fid)
            self.assertTrue(mems["ready"])
            self.assertEqual([m["rel"] for m in mems["members"]], ["models/a.pmx", "models/b.pmx"])
            self.assertFalse(self.b.tune_info(fid, model="a")["ready"])

            self.assertEqual(self.b.preview(fid, member="models/a.pmx"), {"pending": True})
            self.wait_idle()
            self.assertEqual(len(scan_calls), 1)
            self.assertEqual(conv_members, ["models/b.pmx", "models/a.pmx"])

            rb = self.b.preview(fid, member="models/b.pmx")
            self.assertEqual((rb["source"], rb["member"], rb["model"]), ("preview", "models/b.pmx", "b"))
            self.assertEqual(len(scan_calls), 1)
            self.assertEqual(len(conv_members), 2)
            self.assertEqual(sorted(os.path.basename(p) for p in self.b._tune_targets(self.b.files[fid])),
                             ["a.vrm", "b.vrm"])

    def test_extract_lru_eviction_and_remove_cleanup(self):
        fids = []
        for i in range(server._EXTRACT_KEEP + 1):
            z = self._make_zip("z%d.zip" % i, {"m%d.pmx" % i: b"PMX " + b"x" * 16})
            fids.extend(self.b.add_paths([z]))
        dirs = []
        for fid in fids:
            self.b.archive_members(fid)
            self.wait_idle()
            dirs.append(self.b.files[fid]["extract"]["dir"])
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

        with mock.patch.object(server.pipeline, "convert_member", fake_member):
            self.assertEqual(self.b.preview(fids[0]), {"pending": True})
            self.wait_idle()
        self.assertTrue(os.path.isdir(self.b.files[fids[0]]["extract"]["dir"]))
        tmp_dir = os.path.join(self.b.tmp, fids[0])
        self.assertTrue(os.path.isdir(tmp_dir))
        self.b.remove([fids[0]])
        self.assertFalse(os.path.exists(tmp_dir))

    def test_per_model_tune_isolation(self):
        pmx = synth.build(os.path.join(self.tmp, "src"))
        z = self._make_zip("multi.zip", {"a.pmx": b"PMX ", "b.pmx": b"PMX "})
        self.b.add_paths([z])
        fid = next(iter(self.b.files))
        vrms = [os.path.join(self.tmp, n + ".vrm") for n in ("a", "b")]
        for v in vrms:
            pmx2vrm.convert(pmx, v)
        self.b.files[fid].update(status="done", outputs=self.b._outputs(vrms))

        title_of = lambda v: vrmio.read_glb(v)[0]["extensions"]["VRMC_vrm"]["meta"].get("name")
        self.assertEqual(self.b.tune_save(fid, {"title": "模型甲"}, model="a")["applied"], 1)
        self.assertEqual(title_of(vrms[0]), "模型甲")
        self.assertNotEqual(title_of(vrms[1]), "模型甲")
        self.assertEqual(self.b.tune_save(fid, {"title": "模型乙"}, model="b")["applied"], 1)
        self.assertEqual((title_of(vrms[0]), title_of(vrms[1])), ("模型甲", "模型乙"))
        self.assertEqual(self.b.tune_info(fid, model="a")["edits"].get("title"), "模型甲")
        self.assertEqual(self.b.tune_info(fid, model="b")["edits"].get("title"), "模型乙")
        self.b.tune_save(fid, {}, model="a")
        self.assertNotEqual(title_of(vrms[0]), "模型甲")
        self.assertEqual(title_of(vrms[1]), "模型乙")

    def test_http_archive_members_and_vrm_preview(self):
        src = os.path.dirname(synth.build(os.path.join(self.tmp, "synth_src"), "a"))
        with open(os.path.join(src, "a.pmx"), "rb") as fh:
            pmx_bytes = fh.read()
        z = self._make_zip("http_pack.zip", {"sub/a.pmx": pmx_bytes, "sub/b.pmx": pmx_bytes})

        with running_server(server) as (backend, _, url):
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
            self.wait_idle(backend)
            pv = post("api/preview", {"id": fid, "member": "sub/b.pmx"})
            self.assertEqual((pv["source"], pv["member"], pv["model"]), ("preview", "sub/b.pmx", "b"))
            with urllib.request.urlopen(url.rstrip("/") + pv["url"]) as r:
                self.assertEqual((r.status, r.read()[:4]), (200, b"glTF"))

    def test_http_encrypted_archive_password_flow(self):
        src = os.path.dirname(synth.build(os.path.join(self.tmp, "enc_src"), "a"))
        with open(os.path.join(src, "a.pmx"), "rb") as fh:
            pmx_bytes = fh.read()
        z1 = os.path.join(self.tmp, "locked1.zip")
        z2 = os.path.join(self.tmp, "locked2.zip")
        make_encrypted_zip(z1, {"m/a.pmx": pmx_bytes}, "pw123")
        make_encrypted_zip(z2, {"m/b.pmx": pmx_bytes}, "pw123")

        with running_server(server) as (backend, _, url):
            def post(path, body):
                req = urllib.request.Request(url + path, data=json.dumps(body).encode("utf-8"),
                                             headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read())

            f1, f2 = post("api/add", {"paths": [z1, z2]})["added"]
            post("api/preview", {"id": f1})
            self.wait_idle(backend)
            self.assertEqual({x["id"]: x for x in backend.state()["files"]}[f1].get("need_password"), "need")

            post("api/archive/password", {"id": f1, "password": "bad"})
            post("api/preview", {"id": f1})
            self.wait_idle(backend)
            self.assertEqual({x["id"]: x for x in backend.state()["files"]}[f1].get("need_password"), "wrong")
            self.assertNotIn(f1, backend.passwords)

            post("api/archive/members", {"id": f2})
            self.wait_idle(backend)
            r = post("api/archive/password", {"id": f1, "password": "pw123", "all": True})
            self.assertEqual(set(r["ids"]), {f1, f2})

            # 密码绝不落盘也不进 state()
            self.assertNotIn("pw123", json.dumps(backend.state()))
            for cfg in (server.SETTINGS, server.EDITS):
                if os.path.isfile(cfg):
                    with open(cfg, encoding="utf-8") as fh:
                        self.assertNotIn("pw123", fh.read())

            post("api/preview", {"id": f1})
            self.wait_idle(backend)
            self.assertEqual(post("api/preview", {"id": f1})["source"], "preview")

            out_dir = os.path.join(self.tmp, "enc_out")
            backend.set_options({"output": {"mode": "folder", "folder": out_dir, "subfolder": False}})
            self.assertTrue(post("api/convert", {"ids": [f1, f2]})["started"])
            self.wait_idle(backend)
            st = {x["id"]: x for x in backend.state()["files"]}
            self.assertEqual((st[f1]["status"], st[f2]["status"]), ("done", "done"))
            self.assertIsNone(st[f1].get("need_password"))

            post("api/remove", {"ids": [f1]})
            self.assertNotIn(f1, backend.passwords)

    def test_preview_extract_cache_reuse_and_lease(self):
        src = os.path.dirname(synth.build(os.path.join(self.tmp, "reuse_src"), "a"))
        with open(os.path.join(src, "a.pmx"), "rb") as fh:
            pmx_bytes = fh.read()
        zips = []
        for idx in range(server._EXTRACT_KEEP + 2):
            zp = os.path.join(self.tmp, "pkg_%d.zip" % idx)
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("m/a_%d.pmx" % idx, pmx_bytes)
            zips.append(zp)

        backend = server.Backend()
        self.addCleanup(backend.close)
        fids = backend.add_paths(zips)
        ext0 = backend._extract_sync(fids[0])
        self.assertIsNotNone(ext0)
        self.assertTrue(os.path.isdir(ext0["dir"]))

        # 持有租约期间不被 LRU 淘汰
        with backend.lock:
            leased_ext = backend._acquire_extract_locked(backend.files[fids[0]])
        self.assertIsNotNone(leased_ext)
        for fid in fids[1:]:
            backend._extract_sync(fid)
        self.assertTrue(os.path.isdir(ext0["dir"]))
        self.assertIn(fids[0], backend.extract_order)

        # 全部持有租约超限后，释放最旧租约立即补做 LRU 淘汰
        extra_leased = []
        with backend.lock:
            for fid in list(backend.extract_order):
                if fid != fids[0] and backend._acquire_extract_locked(backend.files[fid]) is not None:
                    extra_leased.append(fid)
        backend._extract_sync(fids[1])
        self.assertGreater(len(backend.extract_order), server._EXTRACT_KEEP)
        self.assertTrue(os.path.isdir(ext0["dir"]))
        backend._release_extract(fids[0])
        self.assertFalse(os.path.isdir(ext0["dir"]))
        self.assertNotIn(fids[0], backend.extract_order)
        for fid in extra_leased:
            backend._release_extract(fid)

        # 重新预览解压后正式转换直接复用，绝不二次调 extract_zip
        self.assertIsNotNone(backend._extract_sync(fids[0]))
        out_dir = os.path.join(self.tmp, "reuse_out")
        backend.set_options({"output": {"mode": "folder", "folder": out_dir, "subfolder": False}})
        with mock.patch.object(pipeline, "extract_zip", side_effect=AssertionError("should reuse preview extract")):
            self.assertTrue(backend.convert([fids[0]]))
            self.wait_idle(backend)
        with backend.lock:
            self.assertEqual(backend.files[fids[0]]["status"], "done")
            self.assertEqual(len(backend.files[fids[0]]["outputs"]), 1)
            self.assertEqual(backend.extract_leases.get(fids[0], 0), 0)
            out_path = backend.files[fids[0]]["outputs"][0]["path"]
        self.assertTrue(os.path.isfile(out_path))


class ServerRoutesAndSecurityTest(TempDirMixin, unittest.TestCase):
    """ui/server.py 其余 HTTP 路由（ping/events/clear/stop/tune*/snapshot）与 /file 安全边界。"""

    def setUp(self):
        self.tmp = self.make_tempdir("vrmify_routes_")
        for target, val in (
            ("SETTINGS", os.path.join(self.tmp, "settings.json")),
            ("EDITS", os.path.join(self.tmp, "edits.json")),
            ("EDITS_DIR", os.path.join(self.tmp, "edits")),
        ):
            p = mock.patch.object(server, target, val)
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _http(url, body=None):
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_http_routes_tune_snapshot_and_security_boundaries(self):
        pmx = synth.build(os.path.join(self.tmp, "src"), "路由测试", eyes=True)
        out_dir = os.path.join(self.tmp, "out")
        os.makedirs(out_dir, exist_ok=True)
        formal_vrm = os.path.join(out_dir, "路由测试.vrm")
        pmx2vrm.convert(pmx, formal_vrm)

        png_b64 = "data:image/png;base64," + base64.b64encode(
            vrmio.encode_png(4, 4, [bytes((90, 140, 210, 255)) * 4] * 4)
        ).decode("ascii")

        with running_server(server) as (backend, _srv, url):
            # GET /api/ping
            st, raw = self._http(url + "api/ping")
            self.assertEqual((st, json.loads(raw)), (200, {}))

            # POST /api/add + GET /api/events?after=N
            seq0 = backend.events[-1][0] if backend.events else 0
            st, raw = self._http(url + "api/add", {"paths": [pmx]})
            self.assertEqual(st, 200)
            fid = json.loads(raw)["added"][0]
            backend.log("完成，用时 0.2 秒", "ok")
            st, raw = self._http(url + "api/events?after=%d" % seq0)
            self.assertEqual(st, 200)
            evs = json.loads(raw)["events"]
            self.assertTrue(any(e.get("type") == "log" and "0.2" in e.get("msg", "") for e in evs), evs)

            # 挂上正式输出，验证 /api/tune、/api/tune/save、/api/tune/thumb、/file/<tok>/thumb.png、/api/snapshot
            with backend.lock:
                backend.files[fid]["outputs"] = backend._outputs([formal_vrm])
                model_url = backend.files[fid]["outputs"][0]["url"]

            st, raw = self._http(url + "api/tune", {"id": fid})
            self.assertEqual(st, 200)
            info = json.loads(raw)
            self.assertTrue(info.get("editable"), info)

            st, raw = self._http(url + "api/tune/save", {"id": fid, "edits": {"title": "HTTP改名"}})
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(raw)["applied"], 1)
            self.assertEqual(vrmio.read_glb(formal_vrm)[0]["extensions"]["VRMC_vrm"]["meta"]["name"], "HTTP改名")

            st, raw = self._http(url + "api/tune/thumb", {"id": fid, "data": png_b64, "auto": False})
            self.assertEqual(st, 200)
            th_res = json.loads(raw)
            self.assertTrue(th_res["ok"] and th_res["thumbnail"].startswith("/file/"), th_res)
            st, th_bytes = self._http(url + th_res["thumbnail"].lstrip("/"))
            self.assertEqual(st, 200)
            self.assertEqual(th_bytes[:8], b"\x89PNG\r\n\x1a\n")

            # POST /api/snapshot：有正式模型 URL 时落盘到模型同目录，并消毒非法文件名字符
            st, raw = self._http(url + "api/snapshot", {"name": "a/b:c*?", "data": png_b64, "model": model_url})
            self.assertEqual(st, 200)
            snap_path = json.loads(raw)["path"]
            self.assertEqual(os.path.dirname(snap_path), out_dir)
            self.assertEqual(os.path.basename(snap_path), "abc_preview_01.png")
            self.assertTrue(os.path.isfile(snap_path))

            # POST /api/stop 与 /api/clear
            st, raw = self._http(url + "api/stop", {})
            self.assertEqual((st, json.loads(raw)), (200, {}))
            self.assertTrue(backend.stop_flag)
            st, raw = self._http(url + "api/clear", {})
            self.assertEqual((st, json.loads(raw)), (200, {}))
            self.assertEqual(backend.state()["files"], [])

            # 安全边界与错误码：未登记 token 404、路径穿越 404、未知路由 404、坏 JSON 400
            for bad_url in (
                url + "file/nonexistent_token/x.vrm",
                url + "file/../../pyproject.toml",
                url + "../../pyproject.toml",
            ):
                st, _ = self._http(bad_url)
                self.assertEqual(st, 404, bad_url)
            st, raw = self._http(url + "api/no_such_route", {})
            self.assertEqual((st, json.loads(raw)), (404, {"error": "unknown"}))
            st, raw = self._http(url + "api/add", b"{not-json")
            self.assertEqual((st, json.loads(raw)), (400, {"error": "bad json"}))

    def test_logging_replay_disk_rotation_preview_and_failure_formatting(self):
        """验证日志回放、滚动落盘、/api/logs/*、预览日志前缀与错误堆栈分层。"""
        tmp = self.make_tempdir("vrmify_logsys_")
        with mock.patch.object(server, "DATA_DIR", tmp), \
                mock.patch.object(server, "_LOG_MAX_BYTES", 200):
            with running_server(server) as (backend, srv, url):
                # 1) 启动前/早期的日志通过 /api/state 完整回放（带 ts 和 en）
                backend.log("完成，用时 0.5 秒", "ok")
                st, raw = self._http(url + "api/state")
                self.assertEqual(st, 200)
                state = json.loads(raw)
                self.assertTrue(any(lg["msg"] == "完成，用时 0.5 秒" and lg["en"] == "Done in 0.5 s" and lg.get("ts")
                                    for lg in state["logs"]))

                # 2) 预览日志带 [预览] 前缀且隐藏临时输出目录
                pv_cb = backend._preview_log("f1")
                pv_cb("→ demo.pmx", "head")
                pv_cb("输出目录：C:\\Temp\\vrmify_preview_123", "info")
                pv_msgs = [lg["msg"] for lg in backend.state()["logs"] if lg.get("file") == "f1"]
                self.assertIn("[预览] → demo.pmx", pv_msgs)
                self.assertFalse(any("vrmify_preview_123" in m for m in pv_msgs))

                # 3) 失败分层：已知业务错误只打单行可翻译 err（堆栈写盘），未知异常附 tb 块
                backend._log_failure("ValueError: 不是 PMX 文件：bad.pmx", "Traceback (most recent call last):\n  known", "f2")
                f2_logs = [lg for lg in backend.state()["logs"] if lg.get("file") == "f2"]
                self.assertEqual([lg["tag"] for lg in f2_logs], ["err"])
                self.assertEqual(f2_logs[0]["en"], "ValueError: Not a PMX file: bad.pmx")

                backend._log_failure("KeyError: 'unexpected'", "Traceback (most recent call last):\n  bug", "f3")
                f3_logs = [lg for lg in backend.state()["logs"] if lg.get("file") == "f3"]
                self.assertEqual([lg["tag"] for lg in f3_logs], ["err", "tb"])

                # 4) 前端客户端错误上报 /api/logs/client + /api/logs/clear（清空缓冲不删磁盘日志）
                st, raw = self._http(url + "api/logs/client", {
                    "msg": "预览加载失败（a.vrm）：WebGL lost",
                    "en": "Preview failed to load (a.vrm): WebGL lost",
                    "tag": "err",
                })
                self.assertEqual((st, json.loads(raw)), (200, {"ok": True}))
                self.assertTrue(any(lg["en"] == "Preview failed to load (a.vrm): WebGL lost"
                                    for lg in backend.state()["logs"]))

                # 触发多次写入以验证 200B 阈值自动轮转到 vrmify.log.1
                for i in range(6):
                    backend.log("完成，用时 %d.0 秒" % i, "ok")
                self.assertTrue(os.path.isfile(os.path.join(tmp, "vrmify.log")))
                self.assertTrue(os.path.isfile(os.path.join(tmp, "vrmify.log.1")))

                st, raw = self._http(url + "api/logs/clear", {})
                self.assertEqual((st, json.loads(raw)), (200, {"ok": True}))
                self.assertEqual(backend.state()["logs"], [])
                self.assertTrue(os.path.isfile(os.path.join(tmp, "vrmify.log")))

                # 5) _HTTPServer.handle_error：忽略断连错误，记录真实服务异常
                try:
                    raise BrokenPipeError("client gone")
                except BrokenPipeError:
                    srv.handle_error(None, ("127.0.0.1", 0))
                self.assertEqual(backend.state()["logs"], [])
                try:
                    raise RuntimeError("http-boom")
                except RuntimeError:
                    srv.handle_error(None, ("127.0.0.1", 0))
                self.assertTrue(any(lg["tag"] == "err" and "http-boom" in lg["msg"]
                                    for lg in backend.state()["logs"]))


class PmxPreviewTest(TempDirMixin, unittest.TestCase):
    """原样 PMX 直通预览 GLB（忠实绕序/朝向、保留全部骨骼与 IK、无骨道具）及服务器路由测试。"""

    def test_pmx_preview_glb_faithful_geometry_bones_morphs_and_prop(self):
        from convert import pmx_preview
        from formats import pmxio

        tmp = self.make_tempdir("vrmify_pmxprev_")
        pmx_path = synth.build(os.path.join(tmp, "src"))
        m = pmxio.read_pmx(pmx_path, compact=False)
        # 标记 1 根 IK 骨 + 加 1 个组合顶点表情，确保原样保留
        m["bones"][-1]["flag"] = m["bones"][-1].get("flag", 0) | 0x0020
        m["bones"][-1]["ik"] = {"target": 0, "iterations": 1, "limit_angle": 0.5, "links": []}
        m["morphs"].append({"name": "组合测试", "name_en": "combo_test", "panel": 4, "kind": 0, "offsets": [(0, 0.5)]})
        pmx_ik = os.path.join(tmp, "src", "ik_model.pmx")
        pmxio.write_pmx(m, pmx_ik)

        glb_path = os.path.join(tmp, "ik_model.glb")
        st = pmx_preview.build_glb(pmx_ik, glb_path)
        self.assertEqual(st["bones"], len(m["bones"]))
        self.assertEqual(st["ik_bones"], 1)
        self.assertGreaterEqual(st["morphs"], 2)

        gj = vrmio.read_glb_json(glb_path)
        self.assertNotIn("VRMC_vrm", gj.get("extensions", {}))
        self.assertNotIn("VRMC_springBone", gj.get("extensions", {}))
        self.assertIn("VRMC_materials_mtoon", gj.get("extensionsUsed", []))
        pmx_meta = gj["asset"]["extras"]["pmx"]
        self.assertEqual(pmx_meta["ikBones"], [len(m["bones"]) - 1])
        self.assertAlmostEqual(pmx_meta["scale"], 0.08)
        self.assertGreater(pmx_meta["heightUnits"], 10.0)
        # 验证原始骨骼全部保留（不删骨、不合并）
        self.assertEqual(len(gj["skins"][0]["joints"]), len(m["bones"]))

        # 无骨静态道具 + 故意背对（+Z 法线）与固定绕序反转：确认不自动翻朝向也不自动猜绕序
        prop = {
            "name": "StaticProp", "name_en": "StaticProp", "comment": "", "comment_en": "",
            "vertices": [
                {"pos": (0.0, 0.0, 1.0), "normal": (0.0, 0.0, 1.0), "uv": (0.0, 0.0), "wtype": 0, "wbones": [0], "wweights": [], "edge": 1.0},
                {"pos": (2.0, 0.0, 1.0), "normal": (0.0, 0.0, 1.0), "uv": (1.0, 0.0), "wtype": 0, "wbones": [0], "wweights": [], "edge": 1.0},
                {"pos": (0.0, 2.0, 1.0), "normal": (0.0, 0.0, 1.0), "uv": (0.0, 1.0), "wtype": 0, "wbones": [0], "wweights": [], "edge": 1.0},
            ],
            "faces": [0, 1, 2], "textures": [],
            "materials": [{
                "name": "M0", "name_en": "M0", "diffuse": [1, 1, 1, 1], "specular": [0, 0, 0],
                "spec_power": 5.0, "ambient": [0.5, 0.5, 0.5], "flag": 0, "edge_color": [0, 0, 0, 1],
                "edge_size": 1.0, "tex": -1, "sph": -1, "sph_mode": 0, "toon_flag": 1, "toon": 0,
                "memo": "", "faces": 3,
            }],
            "bones": [], "morphs": [], "frames": [], "rigid_bodies": [], "joints": [],
        }
        glb_prop = os.path.join(tmp, "prop.glb")
        pmx_preview.build_glb(None, glb_prop, model=prop, base_dir=tmp)
        gp, gbin = vrmio.read_glb(glb_prop)
        self.assertNotIn("skins", gp)
        prim = gp["meshes"][0]["primitives"][0]
        self.assertNotIn("JOINTS_0", prim["attributes"])
        # 固定 Z 取反：(0,0,1) → (0,0,-0.08)，不自动旋转成 +Z
        p_acc = gp["accessors"][prim["attributes"]["POSITION"]]
        self.assertAlmostEqual(p_acc["max"][2], -0.08, places=5)
        # 固定绕序反转 (0,1,2) → (2,1,0)（不做 detect_winding 自动翻回）
        idx_acc = gp["accessors"][prim["indices"]]
        bv = gp["bufferViews"][idx_acc["bufferView"]]
        import struct
        idxs = struct.unpack_from("<3I", gbin, bv.get("byteOffset", 0))
        self.assertEqual(idxs, (2, 1, 0))

    def _wait_preview(self, backend, fid, after_seq, timeout=15.0):
        end = time.time() + timeout
        seq = after_seq
        while time.time() < end:
            for ev in backend.wait_events(seq, timeout=0.2):
                seq = max(seq, ev["seq"])
                if ev.get("type") == "preview" and ev.get("file") == fid:
                    return ev
        self.fail("preview event timed out")

    def test_server_preview_routing_follows_target_mode(self):
        from formats import fbxout

        tmp = self.make_tempdir("vrmify_pmxroute_")
        pmx_path = synth.build(os.path.join(tmp, "src"))
        fbx_path = os.path.join(tmp, "src", "char.fbx")
        fbxout.export_pmx(pmx_path, fbx_path)
        vrm_path = os.path.join(tmp, "direct.vrm")
        pmx2vrm.convert(pmx_path, vrm_path)

        with mock.patch.object(server, "DATA_DIR", tmp), \
                mock.patch.object(server, "SETTINGS", os.path.join(tmp, "settings.json")), \
                mock.patch.object(server, "EDITS", os.path.join(tmp, "edits.json")):
            b = server.Backend()
            self.addCleanup(b.close)
            ids = b.add_paths([pmx_path, fbx_path, vrm_path])
            pmx_id, fbx_id, vrm_id = ids

            # 1) 切到「只转 PMX」：.pmx 和 .fbx 均返回原样 PMX 预览（kind="pmx"，无 VRMC_vrm）
            b.set_options(opts={"target": "pmx"})
            seq = b.events[-1][0] if b.events else 0
            r = b.preview(pmx_id)
            if r.get("pending"):
                r = self._wait_preview(b, pmx_id, seq)
            self.assertEqual(r.get("kind"), "pmx")
            self.assertEqual(r.get("source"), "output")
            tok = r["url"].split("/")[2]
            self.assertNotIn("VRMC_vrm", vrmio.read_glb_json(b.tokens[tok]).get("extensions", {}))

            seq = b.events[-1][0]
            r_fbx = b.preview(fbx_id)
            if r_fbx.get("pending"):
                r_fbx = self._wait_preview(b, fbx_id, seq)
            self.assertEqual(r_fbx.get("kind"), "pmx")
            self.assertEqual(r_fbx.get("source"), "preview")

            # 直接拖入的 .vrm 即使在「只转 PMX」下仍看 VRM
            r_vrm = b.preview(vrm_id)
            self.assertEqual(r_vrm.get("kind"), "vrm")

            # 2) 给 fbx 挂上正式 .pmx 输出，然后切回 VRM 1.0 并显式点击该 .pmx 输出链接：
            # 按产品规则，当前目标为 VRM 时点击 .pmx 输出也应转成 VRM 预览！
            with b.lock:
                b.files[fbx_id]["outputs"] = b._outputs([pmx_path])
            b.set_options(opts={"target": "vrm"})
            seq = b.events[-1][0]
            r_as_vrm = b.preview(fbx_id, output=0)
            if r_as_vrm.get("pending"):
                r_as_vrm = self._wait_preview(b, fbx_id, seq)
            self.assertEqual(r_as_vrm.get("kind"), "vrm")
            tok_vrm = r_as_vrm["url"].split("/")[2]
            self.assertIn("VRMC_vrm", vrmio.read_glb_json(b.tokens[tok_vrm]).get("extensions", {}))


if __name__ == "__main__":
    unittest.main()
