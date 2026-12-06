# -*- coding: utf-8 -*-
"""convert/rules 规则引擎、增量合并、条件指纹、CLI --rules 与隐藏式规则 API 单元测试。"""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from convert import pipeline, pmx2vrm, rules  # noqa: E402
from convert.vrmconv import expressions, springbone  # noqa: E402
from formats import pmxio, vrmio  # noqa: E402
from tests import synth  # noqa: E402


class DefaultRulesTest(unittest.TestCase):
    def test_default_json_is_valid_and_contains_5_template_additions(self):
        raw = rules.default_raw()
        self.assertEqual(rules.validate_overlay(raw), [])
        rs = rules.default_ruleset()
        # 白泽系 / 异环 / 少前2 / 终末地 / 1010浣 词典补全均在内置基础库中
        sad_eye = [c for c, _ in dict(rs.combos["sad"])[2]]
        self.assertIn("たれ目", sad_eye)
        self.assertIn("悲しい目", sad_eye)
        sad_mouth = [c for c, _ in dict(rs.combos["sad"])[3]]
        self.assertIn(("口角下げ左", "口角下げ右"), sad_mouth)
        sur_panels = dict(rs.combos["surprised"])
        self.assertIn(("左上", "右上"), [c for c, _ in sur_panels[1]])
        self.assertIn("目大", [c for c, _ in sur_panels[2]])
        self.assertNotIn(3, sur_panels)  # 惊讶不张嘴，避免与口型叠加撑裂
        self.assertIn("笑い目+", [c for c, _ in dict(rs.combos["relaxed"])[2]])
        self.assertIn("笑い", [c for c, _ in dict(rs.combos["relaxed"])[2]])
        self.assertIn("hi", rs.hl_exact_mats)
        self.assertIn("hi+", rs.hl_exact_mats)
        self.assertIn("eyes+", rs.hl_exact_mats)
        self.assertTrue(rs.hl_mat_re.search("目hl"))
        self.assertTrue(rs.hl_mat_re.search("目HL"))


class MergeAndValidationTest(unittest.TestCase):
    def test_incremental_dict_and_list_patch_and_null_delete(self):
        base = rules.default_raw()
        patch = {
            "version": 1,
            "name": "测试补丁",
            "bones": {"mmd_to_vrm": {"测试头": "head", "左肘": None}},
            "expressions": {
                "combos": {
                    "sad": {
                        "eye": {"prepend": [["新哭眼", 0.75]], "remove": [["垂れ目", 0.6]]},
                    }
                },
                "extras": {
                    "hide_highlight_exact_mats": {"append": ["custom_hi"]},
                },
            },
            "physics": {"policies": {"hair": {"drag": 0.75, "gravity": 0.04}}},
        }
        self.assertEqual(rules.validate_overlay(patch), [])
        merged = rules.merge_data(base, patch)
        self.assertEqual(merged["bones"]["mmd_to_vrm"]["测试头"], "head")
        self.assertNotIn("左肘", merged["bones"]["mmd_to_vrm"])
        self.assertEqual(merged["expressions"]["combos"]["sad"]["eye"][0], ["新哭眼", 0.75])
        self.assertNotIn(["垂れ目", 0.6], merged["expressions"]["combos"]["sad"]["eye"])
        self.assertIn("custom_hi", merged["expressions"]["extras"]["hide_highlight_exact_mats"])
        self.assertEqual(merged["physics"]["policies"]["hair"]["drag"], 0.75)
        self.assertEqual(merged["physics"]["policies"]["hair"]["omega"], base["physics"]["policies"]["hair"]["omega"])
        # physics.guards 覆写能穿透到 SpringConfig.from_rules
        gpatch = {"version": 1, "physics": {"guards": {"hit_len_ratio": 0.65, "prune_unreachable_colliders": False}}}
        self.assertEqual(rules.validate_overlay(gpatch), [])
        rs_g = rules.RuleSet(rules.merge_data(base, gpatch))
        cfg_g = springbone.SpringConfig.from_rules(rs_g)
        self.assertAlmostEqual(cfg_g.guards.hit_len_ratio, 0.65)
        self.assertFalse(cfg_g.guards.prune_unreachable_colliders)

    def test_validation_catches_errors_and_skips_bad_files(self):
        bad_cases = [
            "not a dict",
            {"version": 99},
            {"unknown_top_key": 1},
            {"when": {"bone_re": "[unclosed"}},
            {"expressions": {"combos": {"sad": {"nose": [["x", 1.0]]}}}},
            {"expressions": {"extras": {"hide_highlight_mat_re": "(bad"}}},
            {"materials": {"prune_dead_alpha0": "yes"}},
            {"physics": {"policies": {"hair": {"drag": 1.2}}}},
            {"physics": {"guards": {"unknown_guard": 1}}},
            {"physics": {"guards": {"max_osc_hz": 15.0}}},
            {"physics": {"guards": {"bust_max_bones": 1.5}}},
            {"physics": {"guards": {"prune_unreachable_colliders": "yes"}}},
            {"physics": {"guards": {"hair_arm_collide": None}}},
            {"physics": {"guards": {"shrink_leg_col_kinds": [123]}}},
            {"physics": {"guards": {"shrink_leg_col_kinds": ["not_a_kind"]}}},
            {"physics": {"policies": {"unknown_kind": {"drag": 0.5}}}},
            {"physics": {"policies": {"hair": {"unknown_field": 1}}}},
            {"expressions": {"combos": {"bogus_preset": {"eye": [["x", 1.0]]}}}},
            {"expressions": {"extras": {"hide_highlight_exact_mats": [123]}}},
            {"expressions": {"extras": {"tongue": {"append": [None]}}}},
            {"expressions": {"preset_1_0": {"a": 123}}},
            {"bones": {"mmd_to_vrm": {"a": 123}}},
            {"bones": {"en_prefixes": ["(?i)bad_inline_flag"]}},
            {"materials": {"prune_dead_alpha0": None}},
        ]
        for case in bad_cases:
            self.assertTrue(rules.validate_overlay(case), case)

    def test_nullable_guards_prepend_promotion_nested_meta_and_fallback(self):
        base = rules.default_raw()
        # 1) null 显式关闭可空护栏与 policy.omega_max，不被 merge_data 删除后回退默认
        off_patch = {
            "version": 1,
            "physics": {
                "policies": {"hair": {"omega_max": None}},
                "guards": {
                    "max_osc_hz": None,
                    "gravity_rest_budget": None,
                    "short_skirt_len": None,
                    "short_skirt_omega_max": None,
                    "narrow_joint_deg": None,
                    "long_chain_joints": None,
                    "hair_arm_collide": False,
                    "leg_proxy": False,
                    "leg_proxy_max": 0.5,
                },
            },
        }
        self.assertEqual(rules.validate_overlay(off_patch), [])
        merged = rules.merge_data(base, off_patch)
        self.assertIsNone(merged["physics"]["policies"]["hair"]["omega_max"])
        self.assertIsNone(merged["physics"]["guards"]["max_osc_hz"])
        self.assertIsNone(merged["physics"]["guards"]["gravity_rest_budget"])
        cfg = springbone.SpringConfig.from_rules(rules.RuleSet(merged))
        self.assertIsNone(cfg.policies["hair"].omega_max)
        self.assertIsNone(cfg.guards.max_osc_hz)
        self.assertIsNone(cfg.guards.gravity_rest_budget)
        self.assertIsNone(cfg.guards.short_skirt_len)
        self.assertIsNone(cfg.guards.narrow_joint_deg)
        self.assertIsNone(cfg.guards.long_chain_joints)
        self.assertFalse(cfg.hair_arm_collide)
        self.assertFalse(cfg.leg_proxy)
        self.assertAlmostEqual(cfg.leg_proxy_max, 0.5)

        # 2) prepend 提升已有候选优先级且不重复；内层含 name/version/when 键不被吞掉
        promo = {
            "version": 1,
            "name": "顶层元信息",
            "bones": {"en_bones": {"name": "head", "version": "neck"}},
            "expressions": {
                "combos": {"sad": {"eye": {"prepend": [["たれ目", 0.6], ["たれ目", 0.6]]}}},
            },
        }
        self.assertEqual(rules.validate_overlay(promo), [])
        m2 = rules.merge_data(base, promo)
        self.assertEqual(m2["bones"]["en_bones"]["name"], "head")
        self.assertEqual(m2["bones"]["en_bones"]["version"], "neck")
        sad_eye = m2["expressions"]["combos"]["sad"]["eye"]
        self.assertEqual(sad_eye[0], ["たれ目", 0.6])
        self.assertEqual(sad_eye.count(["たれ目", 0.6]), 1)

        # 3) RuleBundle.resolve_for_model 编译失败时记录告警并降级到默认规则，不阻断转换
        logs = []
        bad_bundle = rules.RuleBundle([{
            "file": "corrupt.json", "path": "corrupt.json", "name": "corrupt",
            "enabled": True, "ok": True, "errors": [], "sections": ["physics"], "conditional": False,
            "data": {"physics": {"classify": {"bust": "[unclosed_regex"}}},
        }])
        rs_fb = bad_bundle.resolve_for_model(log=lambda m, t=None: logs.append((t, m)))
        self.assertEqual(rs_fb.applied, ())
        self.assertTrue(any(t == "warn" and "回退默认规则" in m for t, m in logs), logs)

    def test_bad_files_skipped_in_dir(self):
        tmp = tempfile.mkdtemp(prefix="vrmify_rules_bad_")
        try:
            with open(os.path.join(tmp, "01_bad_json.json"), "w", encoding="utf-8") as f:
                f.write("{broken")
            with open(os.path.join(tmp, "02_bad_re.json"), "w", encoding="utf-8") as f:
                json.dump({"version": 1, "physics": {"classify": {"bust": "[oops"}}}, f)
            with open(os.path.join(tmp, "03_good.json"), "w", encoding="utf-8") as f:
                json.dump({"version": 1, "materials": {"prune_dead_alpha0": False}}, f)
            logs = []
            rs = rules.resolve({"dir": tmp, "disabled": []}, log=lambda m, t=None: logs.append((t, m)))
            self.assertFalse(rs.prune_dead_alpha0)
            self.assertEqual(rs.applied, ("03_good.json",))
            warns = [m for t, m in logs if t == "warn"]
            self.assertEqual(len(warns), 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_conditional_when_fingerprint(self):
        tmp = tempfile.mkdtemp(prefix="vrmify_rules_when_")
        try:
            p = os.path.join(tmp, "special.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({
                    "version": 1,
                    "when": {"bone_re": "SpecialBone", "mat_re": "SpecialMat"},
                    "materials": {"prune_dead_alpha0": False},
                }, f)
            m_hit = {"bones": [{"name": "SpecialBone_01"}], "materials": [{"name": "SpecialMat"}]}
            m_miss = {"bones": [{"name": "SpecialBone_01"}], "materials": [{"name": "OtherMat"}]}
            rs_hit = rules.resolve(p, model=m_hit)
            rs_miss = rules.resolve(p, model=m_miss)
            self.assertFalse(rs_hit.prune_dead_alpha0)
            self.assertEqual(rs_hit.applied, ("special.json",))
            self.assertTrue(rs_miss.prune_dead_alpha0)
            self.assertEqual(rs_miss.applied, ())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class EndToEndRulesConvertTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="vrmify_rules_e2e_")
        cls.pmx = synth.build(os.path.join(cls.tmp, "src"), "规则测试", eyes=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_custom_rule_overrides_gravity_highlight_and_dead_prune_without_clobber(self):
        m = pmxio.read_pmx(self.pmx)
        # 把材质 1 改成自定义高光名「MySparkle」，把材质 2 改成死 alpha=0
        m["materials"][1]["name"] = "MySparkle"
        m["materials"][2]["diffuse"] = (*m["materials"][2]["diffuse"][:3], 0.0)
        # 加一条挂在头下的头发物理链测试 gravity 规则生效（不被默认值 0.0 吞掉）
        head_i = next(i for i, b in enumerate(m["bones"]) if b["name"] == "頭")
        h0 = copy.deepcopy(m["bones"][head_i])
        h0.update({"name": "髪1", "name_en": "hair1", "parent": head_i, "pos": (0.0, 15.0, 0.5),
                   "flag": h0["flag"] & ~0x0001, "tail_kind": 0, "tail": (0.0, -2.0, 0.0)})
        h0_i = len(m["bones"])
        m["bones"].append(h0)
        m["rigid_bodies"].append({
            "name": "rb_hair", "name_en": "", "bone": h0_i, "group": 1, "mask": 0xFFFF,
            "shape": 0, "size": (0.2, 0.0, 0.0), "pos": (0.0, 14.0, 0.5), "rot": (0.0, 0.0, 0.0),
            "mass": 1.0, "move_damp": 0.5, "rot_damp": 0.5, "repulsion": 0.0, "friction": 0.5, "mode": 1,
        })
        pmx_p = os.path.join(self.tmp, "src", "custom.pmx")
        pmxio.write_pmx(m, pmx_p)

        rule_p = os.path.join(self.tmp, "my_game.json")
        with open(rule_p, "w", encoding="utf-8") as f:
            json.dump({
                "version": 1,
                "expressions": {"extras": {"hide_highlight_exact_mats": {"append": ["mysparkle"]}}},
                "materials": {"prune_dead_alpha0": False},
                "physics": {"policies": {"hair": {"gravity": 0.04}}},
            }, f)

        # 1) 传规则不传 spring_gravity → 使用规则的 0.04、保留死材质、命中自定义高光
        out1 = os.path.join(self.tmp, "out_rule.vrm")
        pmx2vrm.convert(pmx_p, out1, rules=rule_p)
        g1 = vrmio.read_glb(out1)[0]
        self.assertIn("hideHighlight", g1["extensions"]["VRMC_vrm"]["expressions"]["custom"])
        self.assertIn(m["materials"][2]["name"], [x["name"] for x in g1["materials"]])
        sp_hair = next(s for s in g1["extensions"]["VRMC_springBone"]["springs"] if s["name"] == "髪1")
        self.assertAlmostEqual(sp_hair["joints"][0]["gravityPower"], 0.04, places=4)

        # 2) 显式传 spring_gravity=0.09 → 覆盖规则值
        out2 = os.path.join(self.tmp, "out_cli_override.vrm")
        pmx2vrm.convert(pmx_p, out2, rules=rule_p, spring_gravity=0.09)
        g2 = vrmio.read_glb(out2)[0]
        sp_hair2 = next(s for s in g2["extensions"]["VRMC_springBone"]["springs"] if s["name"] == "髪1")
        self.assertAlmostEqual(sp_hair2["joints"][0]["gravityPower"], 0.09, places=4)

        # 3) CLI --rules 入口端到端
        out3 = os.path.join(self.tmp, "out_cli.vrm")
        pmx2vrm.main([pmx_p, "-o", out3, "--rules", rule_p])
        g3 = vrmio.read_glb(out3)[0]
        self.assertIn("hideHighlight", g3["extensions"]["VRMC_vrm"]["expressions"]["custom"])


class HiddenRulesServerApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vrmify_rules_srv_")
        from ui import server
        self.server = server
        self._patches = [
            mock.patch.object(server, "DATA_DIR", self.tmp),
            mock.patch.object(server, "SETTINGS", os.path.join(self.tmp, "settings.json")),
            mock.patch.object(server, "EDITS", os.path.join(self.tmp, "edits.json")),
            mock.patch.object(server, "EDITS_DIR", os.path.join(self.tmp, "edits")),
            mock.patch.object(server, "RULES_DIR", os.path.join(self.tmp, "rules")),
            mock.patch.object(server, "APP_OUT", os.path.join(self.tmp, "vrm")),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, url, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_hidden_by_default_and_full_http_lifecycle(self):
        backend, srv, base = self.server.serve(0, rules_ui=False)
        try:
            # 1) 普通用户默认启动：100% 隐藏
            st = self._req(base + "api/state")
            self.assertFalse(st["rules"]["show"])
            self.assertEqual(st["rules"]["active"], 0)

            # 2) 打开规则目录：自动建目录并生成 example.json.disabled（不算自定义规则，仍不强制显现）
            with mock.patch.object(self.server, "_open_dir", return_value=True) as m_open:
                r_open = self._req(base + "api/rules/open", {})
            self.assertTrue(r_open["opened"])
            m_open.assert_called_once()
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, "rules", rules.EXAMPLE_FILENAME)))
            self.assertFalse(r_open["has_custom"])
            self.assertFalse(r_open["show_entry"])

            # 3) 放入 1 份有效 + 1 份无效规则 → 自动显现，返回状态与覆盖模块标签
            good_p = os.path.join(self.tmp, "rules", "01_soft.json")
            bad_p = os.path.join(self.tmp, "rules", "02_bad.json")
            with open(good_p, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "name": "柔和物理", "physics": {"policies": {"hair": {"drag": 0.7}}}}, f)
            with open(bad_p, "w", encoding="utf-8") as f:
                f.write("{not json")
            r_list = self._req(base + "api/rules")
            self.assertTrue(r_list["show_entry"])
            self.assertEqual(r_list["active"], 1)
            by_f = {x["file"]: x for x in r_list["files"]}
            self.assertTrue(by_f["01_soft.json"]["ok"])
            self.assertEqual(by_f["01_soft.json"]["sections"], ["physics"])
            self.assertFalse(by_f["02_bad.json"]["ok"])
            self.assertTrue(by_f["02_bad.json"]["errors"])
            sig1 = r_list["sig"]

            # 4) 取消勾选 01_soft.json → 持久化 disabled 黑名单（不落盘 RULES_DIR 绝对路径），sig 变化
            r_sel = self._req(base + "api/rules/select", {"disabled": ["01_soft.json"]})
            self.assertEqual(r_sel["active"], 0)
            self.assertNotEqual(r_sel["sig"], sig1)
            with open(os.path.join(self.tmp, "settings.json"), encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["opts"]["rules"], {"disabled": ["01_soft.json"]})

            # 5) 重新启用后修改内容并热重载 → sig 立刻变化（预览缓存失效）
            self._req(base + "api/rules/select", {"disabled": []})
            with open(good_p, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "name": "更柔和", "physics": {"policies": {"hair": {"drag": 0.75}}}}, f)
            r_rel = self._req(base + "api/rules/reload", {})
            self.assertNotEqual(r_rel["sig"], sig1)

            # 6) 5 次点击版本号持久化的 ui.rules_ui 与 --rules-ui 标志
            self._req(base + "api/options", {"ui": {"rules_ui": True}})
            st2 = self._req(base + "api/state")
            self.assertTrue(st2["ui"]["rules_ui"])
        finally:
            srv.shutdown()
            srv.server_close()
            backend.close()

        # --rules-ui 启动参数即使没有自定义规则也显现入口
        backend2 = self.server.Backend(rules_ui=True)
        try:
            self.assertTrue(backend2.state()["rules"]["show"])
        finally:
            backend2.close()

    def test_force_temp_preview_bypasses_stale_formal_output(self):
        import time
        pmx = synth.build(os.path.join(self.tmp, "m"), "强制预览")
        backend = self.server.Backend()
        try:
            fid = backend.add_paths([pmx])[0]
            # 模拟已有正式输出 VRM
            formal = os.path.join(self.tmp, "formal.vrm")
            pmx2vrm.convert(pmx, formal)
            with backend.lock:
                backend.files[fid]["outputs"] = backend._outputs([formal])
            r1 = backend.preview(fid)
            self.assertEqual(r1["source"], "output")

            def _wait_preview_event(after_seq):
                deadline = time.time() + 15.0
                while time.time() < deadline:
                    evs = backend.wait_events(after_seq, timeout=0.2)
                    for ev in evs:
                        after_seq = max(after_seq, ev["seq"])
                        if ev.get("type") == "preview" and ev.get("file") == fid:
                            return ev, after_seq
                self.fail("timed out waiting for preview event")

            seq0 = backend.events[-1][0] if backend.events else 0
            r2 = backend.preview(fid, force_temp=True)
            if r2.get("pending"):
                ev, seq0 = _wait_preview_event(seq0)
            else:
                ev = r2
            self.assertIsNone(ev.get("error"), ev)
            self.assertTrue(ev.get("url"), ev)
            self.assertEqual(ev.get("source"), "preview")

            # 指定 output=0 + force_temp=True 同样不得把 formal.vrm 送去转换
            r3 = backend.preview(fid, output=0, force_temp=True)
            self.assertIsNone(r3.get("error"), r3)
            self.assertEqual(r3.get("source"), "preview")

            # 当前查看临时预览时，_tune_targets 优先把 preview_path 排在正式输出之前
            with backend.lock:
                tgts = backend._tune_targets(backend.files[fid])
                pv_path = backend.files[fid]["preview_path"]
            self.assertEqual(os.path.normcase(os.path.abspath(tgts[0])),
                             os.path.normcase(os.path.abspath(pv_path)))

            # 盘上改写规则文件后，不显式点重载，直接 preview(force_temp=True) 自动刷新 rules_sig 并重转
            os.makedirs(self.server.RULES_DIR, exist_ok=True)
            sig_before = backend.rules_sig
            with open(os.path.join(self.server.RULES_DIR, "99_live.json"), "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "physics": {"policies": {"hair": {"drag": 0.72}}}}, fh)
            r4 = backend.preview(fid, force_temp=True)
            self.assertNotEqual(backend.rules_sig, sig_before)
            if r4.get("pending"):
                ev4, _ = _wait_preview_event(seq0)
            else:
                ev4 = r4
            self.assertIsNone(ev4.get("error"), ev4)
            self.assertTrue(ev4.get("url"), ev4)
        finally:
            backend.close()


if __name__ == "__main__":
    unittest.main()
