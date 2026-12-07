# -*- coding: utf-8 -*-
"""QA 工具（check_vrm / dynamics / regress / smoke_exe / snapshots）自测。

纯 Python 静态/逻辑测试常驻运行；重型无界面浏览器与进程树测试默认通过 VRMIFY_QA_BROWSER=1 或 CI=1 开启。
"""
import argparse
import copy
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import pmx2vrm
from formats import pmxio, vrmio
from tests import synth
from tests._helpers import QA_BROWSER_ENABLED, ConvertBase, TempDirMixin, capture_stdout, validators


class CheckVrmTest(ConvertBase):
    """tools/qa/check_vrm.py：VRM 0.x 表情绑定、glTF NaN/Inf 与 bufferView/accessor 越界检测。"""

    def test_vrm0_blendshape_integrity_checks(self):
        v0 = self.convert("chk_v0", spec="0.x")
        errs, _, summ = self._check(v0)
        self.assertEqual(errs, [], errs)
        self.assertEqual(summ["spec"], "0.x")

        g, b = vrmio.read_glb(v0)
        g_bad = copy.deepcopy(g)
        groups = g_bad["extensions"]["VRM"]["blendShapeMaster"]["blendShapeGroups"]
        groups.append({
            "name": "bad_group", "presetName": "unknown", "isBinary": False,
            "binds": [{"mesh": 99, "index": 0, "weight": 100.0},
                      {"mesh": 0, "index": 9999, "weight": 100.0}],
            "materialValues": [{"materialName": "no_such_material", "propertyName": "_Color", "targetValue": [1, 1, 1, 1]}],
        })
        bad_path = os.path.join(self.tmp, "bad_v0_expr.vrm")
        vrmio.write_glb(g_bad, b, bad_path)
        errs_bad, _, _ = self._check(bad_path, with_schema=False)
        joined = "\n".join(errs_bad)
        self.assertIn("mesh 99 越界", joined)
        self.assertIn("morph 索引 9999 越界", joined)
        self.assertIn("no_such_material", joined)

    def test_nan_inf_and_accessor_bounds_detected(self):
        v1 = self.convert("chk_v1", spec="1.0")
        g, b = vrmio.read_glb(v1)

        # 1) 在 POSITION / WEIGHTS_0 / inverseBindMatrices 中注入 NaN 与 Inf
        b_nan = bytearray(b)
        pr = g["meshes"][0]["primitives"][0]
        for acc_idx, bad_val in (
            (pr["attributes"]["POSITION"], float("nan")),
            (pr["attributes"]["WEIGHTS_0"], float("inf")),
            (g["skins"][0]["inverseBindMatrices"], float("nan")),
        ):
            acc = g["accessors"][acc_idx]
            bv = g["bufferViews"][acc["bufferView"]]
            off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
            struct.pack_into("<f", b_nan, off, bad_val)
        p_nan = os.path.join(self.tmp, "nan.vrm")
        vrmio.write_glb(g, bytes(b_nan), p_nan)
        errs_nan, _, _ = self._check(p_nan, with_schema=False)
        joined = "\n".join(errs_nan)
        self.assertIn("POSITION：含 NaN / Inf", joined)
        self.assertIn("WEIGHTS_0：含 NaN / Inf", joined)
        self.assertIn("inverseBindMatrices：含 NaN / Inf", joined)

        # 2) accessor 越出 bufferView 边界
        g_oob = copy.deepcopy(g)
        g_oob["accessors"][0]["count"] = 10 ** 7
        p_oob = os.path.join(self.tmp, "oob.vrm")
        vrmio.write_glb(g_oob, b, p_oob)
        errs_oob, _, _ = self._check(p_oob, with_schema=False)
        self.assertTrue(any("越出 bufferView" in e for e in errs_oob), errs_oob)

    @staticmethod
    def _check(path, with_schema=True):
        from tools.qa import check_vrm
        return check_vrm.check(path, validators() if with_schema else None)


class DynamicsToolTest(ConvertBase):
    """tools/qa/dynamics.py：VRM 1.0 & 0.x testable() 识别与多类别 fmt() 输出。"""

    def test_testable_supports_vrm1_and_vrm0_and_skips_placeholders(self):
        from tools.qa import dynamics
        v1 = self.convert("dyn_v1", spec="1.0", spring=True)
        v0 = self.convert("dyn_v0", spec="0.x", spring=True)
        v1_no = self.convert("dyn_v1_no", spec="1.0", spring=False)
        v0_no = self.convert("dyn_v0_no", spec="0.x", spring=False)
        self.assertTrue(dynamics.testable(v1))
        self.assertTrue(dynamics.testable(v0))
        self.assertFalse(dynamics.testable(v1_no))
        self.assertFalse(dynamics.testable(v0_no))
        self.assertFalse(dynamics.testable(os.path.join(self.tmp, "missing.vrm")))

        # 带 vrm_ 占位骨的模型应跳过
        g, b = vrmio.read_glb(v0)
        n0 = g["extensions"]["VRM"]["humanoid"]["humanBones"][0]["node"]
        g["nodes"][n0]["name"] = "vrm_hips"
        ph = os.path.join(self.tmp, "dyn_v0_ph.vrm")
        vrmio.write_glb(g, b, ph)
        self.assertFalse(dynamics.testable(ph))

    def test_fmt_handles_new_and_legacy_categories(self):
        from tools.qa import dynamics
        ok_res = {
            "file": "demo.vrm",
            "rest": {"max": 0.01, "maxName": "h0", "over1cm": 0, "joints": 4},
            "motions": {
                "idle": {
                    "cats": {
                        "hair": {"n": 1, "hf": 3.0, "hfMax": 5.0, "swing": 0.1},
                        "ribbon": {"n": 1, "hf": 4.0, "hfMax": 8.0, "swing": 0.2},
                        "leg": {"n": 1, "hf": 2.0, "hfMax": 3.0, "swing": 0.05},
                    },
                    "skirtInside": 0.0,
                }
            },
        }
        lines, flag = dynamics.fmt(ok_res)
        self.assertFalse(flag)
        text = "\n".join(lines)
        self.assertIn("飘带", text)
        self.assertIn("腿饰", text)

        bad_res = copy.deepcopy(ok_res)
        bad_res["motions"]["idle"]["cats"]["hair"]["hfMax"] = 25.0
        _, flag_bad = dynamics.fmt(bad_res)
        self.assertTrue(flag_bad)


class RegressAndSmokeInputsTest(TempDirMixin, unittest.TestCase):
    """tools/regress.py 缺失样本报失败与基准回环、tools/smoke_exe.make_inputs 全格式生成。"""

    def test_regress_diff_roundtrip_and_missing_sample_fails(self):
        from tools import regress
        self.assertEqual(regress._diff({"a": [1, 2]}, {"a": [1, 2]}), [])
        diffs = regress._diff({"a": [1, 2], "b": 3}, {"a": [1, 9], "c": 4})
        self.assertEqual(len(diffs), 3, diffs)

        tmp = self.make_tempdir("vrmify_reg_")
        pmx = synth.build(os.path.join(tmp, "src"), "回归模型")
        gdir = os.path.join(tmp, "golden")
        args = argparse.Namespace(
            code=regress.ROOT, dir=gdir, spec="1.0", paths=[pmx],
        )
        with capture_stdout():
            self.assertEqual(regress.record(args), 0)
            self.assertEqual(regress._check_one(gdir, None), 0)

        # 篡改基准 JSON → 返回非零
        gfiles = [f for f in os.listdir(gdir) if f.endswith(".json") and f != "manifest.json"]
        self.assertEqual(len(gfiles), 1)
        gpath = os.path.join(gdir, gfiles[0])
        with open(gpath, encoding="utf-8") as f:
            gd = json.load(f)
        gd["bin_sha256"] = "0" * 64
        with open(gpath, "w", encoding="utf-8") as f:
            json.dump(gd, f)
        with capture_stdout():
            self.assertEqual(regress._check_one(gdir, None), 1)

        # 删除样本文件 → 必须计为失败（返回 1），不再静默跳过返回 0
        os.remove(pmx)
        with capture_stdout():
            self.assertEqual(regress._check_one(gdir, None), 1)

    def test_smoke_exe_make_inputs_builds_all_formats(self):
        from tools import smoke_exe
        tmp = self.make_tempdir("vrmify_smoke_in_")
        inputs = smoke_exe.make_inputs(tmp)
        self.assertEqual(set(inputs.keys()), {"pmx", "zip", "fbx", "unitypackage", "psk", "uemodel", "xps"})
        for kind, p in inputs.items():
            self.assertTrue(os.path.isfile(p), (kind, p))


@unittest.skipUnless(QA_BROWSER_ENABLED, "重型浏览器/进程测试默认跳过（设 VRMIFY_QA_BROWSER=1 或在 CI 中运行）")
class SnapshotBrowserTest(ConvertBase):
    """tools/qa/snapshots.py：无界面 Edge/Chrome 渲染表情对照表与进程树清理。"""

    def test_sheet(self):
        from tools.qa import snapshots
        if not snapshots.find_browser():
            self.skipTest("没有 Edge / Chrome")
        out = os.path.join(self.tmp, "snap.png")
        a, b = self.convert("snap_a"), self.convert("snap_b", combo_expr=False)
        snapshots.shoot([(a, a), (b, b)], out, size=64, timeout=180)
        with open(out, "rb") as f:
            head = f.read(24)
        self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
        w, h = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        n = len(snapshots.SHOTS)
        self.assertEqual(w, 150 + n * (64 + 6) + 6)
        self.assertEqual(h, 6 + 2 * (64 + 20 + 6) + 6)
        self.assertEqual(snapshots.browser_procs(), [])
        self.assertFalse([d for d in os.listdir(tempfile.gettempdir()) if d.startswith(snapshots.PROFILE_PREFIX)])

    def test_cleanup_stale(self):
        from tools.qa import snapshots
        tmp = self.make_tempdir("vrmify_snaptmp_")
        sleeper = [sys.executable, "-c", "import time; time.sleep(120)"]
        owner = subprocess.Popen(sleeper)
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        procs = []
        try:
            for name, pid in (("stale", gone.pid), ("live", owner.pid)):
                d = os.path.join(tmp, snapshots.PROFILE_PREFIX + name)
                os.makedirs(d)
                with open(os.path.join(d, snapshots.OWNER_FILE), "w") as f:
                    f.write(str(pid))
                procs.append(subprocess.Popen(sleeper + ["--user-data-dir=" + d]))
            snapshots.cleanup_stale(tmp)
            self.assertIsNotNone(procs[0].wait(30))
            self.assertIsNone(procs[1].poll())
            self.assertEqual(os.listdir(tmp), [snapshots.PROFILE_PREFIX + "live"])
        finally:
            for p in procs + [owner]:
                p.kill()
                p.wait()


if __name__ == "__main__":
    unittest.main()
