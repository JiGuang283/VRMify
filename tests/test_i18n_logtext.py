# -*- coding: utf-8 -*-
"""转换日志双语翻译（convert/logtext.py）AST 全量审计与翻译一致性测试。"""
import ast
import os
import re
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import logtext
from tests._helpers import ROOT

LOG_CALLS = {"log", "_log", "_l", "lg", "say", "warn", "_warn", "note", "_note"}
PRINTS = set()                    # 所有转换器统一走 log 回调，不再通过 stdout 捕获
SKIP = {"app.py"}                 # 启动器的控制台提示，不进日志
COMPOSITE = {"表情预设：%s%s"}     # 几段拼起来的日志：句式在 TEMPLATES 里拆成了几条


def _cjk(s):
    return bool(logtext._CJK.search(s))


def _template(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return _template(node.left)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return (_template(node.left) or "%s") + (_template(node.right) or "%s")
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "%s" for v in node.values)
    return None


def source_messages():
    """→ [(位置, 句式, [参数里的中文片段])]：转换器和界面服务器里的 log(...) 和 raise X("...")。"""
    out = []
    for d in ("convert", "formats", "ui"):
        for dp, _, fs in os.walk(os.path.join(ROOT, d)):
            if "vendor" in dp or "__pycache__" in dp:
                continue
            for fn in fs:
                if not fn.endswith(".py") or fn in SKIP:
                    continue
                path = os.path.join(dp, fn)
                with open(path, encoding="utf-8") as f:
                    tree = ast.parse(f.read())
                names = LOG_CALLS | ({"print"} if fn in PRINTS else set())
                for node in ast.walk(tree):
                    if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args:
                        arg = node.exc.args[0]
                    elif isinstance(node, ast.Call) and node.args and \
                            (node.func.id if isinstance(node.func, ast.Name) else
                             getattr(node.func, "attr", None)) in names:
                        arg = node.args[0]
                    else:
                        continue
                    t = _template(arg)
                    if not t or not _cjk(t):
                        continue
                    frags = [c.value for c in ast.walk(arg) if isinstance(c, ast.Constant)
                             and isinstance(c.value, str) and _cjk(c.value) and c.value != t]
                    out.append(("%s:%d" % (os.path.relpath(path, ROOT), node.lineno), t.strip(), frags))
    return out


class LogTextTest(unittest.TestCase):
    def test_every_message_has_a_translation(self):
        known = {k.strip() for k in logtext.TEMPLATES}
        missing = []
        for where, t, frags in source_messages():
            if t not in known and t not in COMPOSITE:
                missing.append("%s  %s" % (where, t))
            for f in frags:
                if f.strip() not in known and not any(f in k for k in known | COMPOSITE):
                    missing.append("%s  片段 %s" % (where, f))
        self.assertEqual(missing, [], "logtext.TEMPLATES 里缺这些句式：\n" + "\n".join(missing))

    def test_templates_are_consistent(self):
        for zh, en in logtext.TEMPLATES.items():
            n = len([m for m in logtext._PH.findall(zh) if m != "%%"])
            used = {int(i) for i in re.findall(r"\{(\d+)\}", en)}
            self.assertTrue(used <= set(range(n)), zh)
            self.assertEqual(len(used), n, zh)

    def test_translations(self):
        cases = {
            "[艾尔莎-人类形态] 网格：按表情分为 2 个（身体：13 个表情、脸：181 个表情）":
                "[艾尔莎-人类形态] Mesh: split into 2 by morphs (身体: 13 morphs, 脸: 181 morphs)",
            "绕序自动判定（手性修正后）：与法线同向 16 面 / 反向 3892 面 → 需要反转":
                "Winding (after the handedness fix): 16 faces agree with the normals / 3892 oppose → flip",
            "T-pose：左 上臂 37.0° · 前臂 0.0°": "T-pose: left upper arm 37.0° · forearm 0.0°",
            "表情预设：无 · 未找到：happy、blink": "Preset expressions: none · not found: happy, blink",
            "SpringBone：308 个链间横向关节（裙摆等）无法表达，已舍弃；已按裙片朝向修正 273 处裙摆与腿的碰撞方向，减少裙片被腿分开":
                "SpringBone: 308 sideways joints between chains (skirts …) can't be expressed and were dropped; "
                "273 skirt–leg collisions were adjusted to the skirt panels' direction so the legs split the skirt less",
            "已写出 奥黛塔.vrm（26.26 MB）· 节点 551 · morph target 70 · 表情 74":
                "Wrote 奥黛塔.vrm (26.26 MB) · 551 nodes · 70 morph targets · 74 expressions",
            "ValueError: 不是 VRM 文件": "ValueError: Not a VRM file",
            "材质：跳过 2 个不可见的隐藏材质（Skin_Hide、高光2）（初始透明且无表情控制）":
                "Materials: skipped 2 permanently invisible materials (Skin_Hide, 高光2) (zero alpha with no controlling morph)",
            "表情：跳过 27 个调姿骨骼表情（T-Pose、A-Pose），避免污染身体网格":
                "Expressions: skipped 27 pose-calibration bone morphs (T-Pose, A-Pose) to avoid polluting body meshes",
            "规则：bad.json 格式有误已跳过（语法错误）":
                "Rules: skipped invalid file bad.json (语法错误)",
            "规则：已应用 2 个自定义规则（01.json、02.json）":
                "Rules: applied 2 custom rule files (01.json, 02.json)",
            "SpringBone：61 条链（裙摆 31、飘带 7、头发 18、胸 2、手臂 1、腿部 2）· 碰撞体 313 · 碰撞组 39":
                "SpringBone: 61 chains (31 skirt, 7 ribbon, 18 hair, 2 bust, 1 arm, 2 leg) · 313 colliders · 39 collider groups",
            "[预览] → model.pmx": "[Preview] → model.pmx",
            "[预览] [角色A] 网格：按材质分为 3 个部分": "[Preview] [角色A] Mesh: 3 parts by material",
            "[预览] ValueError: 不是 PMX 文件：bad.pmx": "[Preview] ValueError: Not a PMX file: bad.pmx",
            "[预览] KeyError: 'x'": "[Preview] KeyError: 'x'",
            "开始转换（3 个文件）": "Starting conversion (3 files)",
            "服务器请求异常：RuntimeError: boom": "Server request error: RuntimeError: boom",
            "PMX 预览：1.25 MB · 顶点 500 · 三角面 300 · 骨骼 28（IK 2）· 材质 4 · 表情 10":
                "PMX preview: 1.25 MB · 500 vertices · 300 triangles · 28 bones (2 IK) · 4 materials · 10 morphs",
        }
        for zh, en in cases.items():
            self.assertEqual(logtext.to_en(zh), en)
        self.assertIsNone(logtext.to_en("没有这句日志"))
        self.assertIsNone(logtext.to_en("plain English"))
        # _RULES 必须按原始中文模板固定文字长度排序（不能把编译后的浮点正则错算成固定长度）
        pats = [rx.pattern for rx, _ in logtext._RULES]
        idx_long = next(i for i, p in enumerate(pats) if "morph" in p and "已写出" in p)
        idx_short = next(i for i, p in enumerate(pats) if p == r"已写出\ (.*?)")
        self.assertLess(idx_long, idx_short)


def _parse_js_string_map(src):
    """纯 Python 解析 ui/web/i18n.js 的 STRINGS = { zh_CN: {...}, en: {...} }（含嵌套 preset 对象）。"""
    # 去掉单行注释（跳过字符串内的 //）
    i, n = 0, len(src)

    def skip_ws_comments(pos):
        while pos < n:
            if src[pos].isspace():
                pos += 1
            elif src.startswith("//", pos):
                nl = src.find("\n", pos)
                pos = n if nl < 0 else nl + 1
            else:
                break
        return pos

    def read_str(pos):
        q = src[pos]
        pos += 1
        buf = []
        while pos < n and src[pos] != q:
            if src[pos] == "\\" and pos + 1 < n:
                nxt = src[pos + 1]
                buf.append({"n": "\n", "r": "\r", "t": "\t"}.get(nxt, nxt))
                pos += 2
            else:
                buf.append(src[pos])
                pos += 1
        if not (pos < n and src[pos] == q):
            raise ValueError("unterminated string")
        return "".join(buf), pos + 1

    def read_obj(pos):
        if src[pos] != "{":
            raise ValueError(src[pos:pos + 20])
        pos += 1
        out = {}
        while True:
            pos = skip_ws_comments(pos)
            if pos < n and src[pos] == "}":
                return out, pos + 1
            if src[pos] in ("'", '"'):
                key, pos = read_str(pos)
            else:
                m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", src[pos:])
                if not m:
                    raise ValueError(src[pos:pos + 30])
                key = m.group(0)
                pos += len(key)
            pos = skip_ws_comments(pos)
            if src[pos] != ":":
                raise ValueError(src[pos:pos + 20])
            pos = skip_ws_comments(pos + 1)
            if src[pos] == "{":
                val, pos = read_obj(pos)
            else:
                val, pos = read_str(pos)
            out[key] = val
            pos = skip_ws_comments(pos)
            if pos < n and src[pos] == ",":
                pos += 1

    anchor = src.index("STRINGS")
    brace = src.index("{", anchor)
    res, _ = read_obj(brace)
    return res


class FrontendStaticAuditTest(unittest.TestCase):
    """Bug #11：ui/web/i18n.js 双语键/占位符一致性、index.html/JS 键引用、smoke_exe.STATIC 静态覆盖。"""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "ui", "web", "i18n.js"), encoding="utf-8") as f:
            cls.strings = _parse_js_string_map(f.read())

    def test_i18n_zh_en_keys_nonempty_and_placeholders_match(self):
        self.assertEqual(set(self.strings.keys()), {"zh_CN", "en"})
        zh, en = self.strings["zh_CN"], self.strings["en"]
        self.assertEqual(set(zh.keys()), set(en.keys()))
        ph_re = re.compile(r"\{[A-Za-z0-9_]+\}")
        for k in zh:
            vz, ve = zh[k], en[k]
            if isinstance(vz, dict):
                self.assertIsInstance(ve, dict, k)
                self.assertEqual(set(vz.keys()), set(ve.keys()), k)
                for sk in vz:
                    self.assertTrue(vz[sk].strip(), "%s.%s zh empty" % (k, sk))
                    self.assertTrue(ve[sk].strip(), "%s.%s en empty" % (k, sk))
            else:
                self.assertTrue(vz.strip(), "zh empty: %s" % k)
                self.assertTrue(ve.strip(), "en empty: %s" % k)
                self.assertEqual(set(ph_re.findall(vz)), set(ph_re.findall(ve)),
                                 "placeholder mismatch for %s: zh=%r en=%r" % (k, vz, ve))

    def test_html_and_js_i18n_keys_exist(self):
        zh_keys = set(self.strings["zh_CN"].keys())
        with open(os.path.join(ROOT, "ui", "web", "index.html"), encoding="utf-8") as f:
            html = f.read()
        html_keys = set(re.findall(r'data-i18n(?:-[a-z]+)?="([^"]+)"', html))
        self.assertTrue(html_keys)
        missing_html = sorted(html_keys - zh_keys)
        self.assertEqual(missing_html, [], "index.html 引用了不存在的 i18n 键：%s" % missing_html)

        js_keys = set()
        web_dir = os.path.join(ROOT, "ui", "web")
        for fn in os.listdir(web_dir):
            if not fn.endswith(".js") or fn == "i18n.js":
                continue
            with open(os.path.join(web_dir, fn), encoding="utf-8") as f:
                code = f.read()
            for _, key in re.findall(r"(?<![.\w])t\(\s*(['\"])([A-Za-z0-9_]+)\1\s*[,)]", code):
                js_keys.add(key)
        self.assertTrue(js_keys)
        missing_js = sorted(js_keys - zh_keys)
        self.assertEqual(missing_js, [], "ui/web/*.js 引用了不存在的 i18n 键：%s" % missing_js)

    def test_smoke_exe_static_covers_all_web_assets(self):
        from tools import smoke_exe
        static = set(smoke_exe.STATIC)
        web_dir = os.path.join(ROOT, "ui", "web")
        expected_web = {"/"} | {"/" + fn for fn in os.listdir(web_dir) if fn != "index.html"}
        missing = sorted(expected_web - static)
        self.assertEqual(missing, [], "tools/smoke_exe.py STATIC 漏了前端静态资源：%s" % missing)
        for url_path in smoke_exe.STATIC:
            if url_path == "/":
                disk = os.path.join(web_dir, "index.html")
            elif url_path.startswith("/viewer/"):
                disk = os.path.join(ROOT, "ui", "viewer", *url_path[len("/viewer/"):].split("/"))
            else:
                disk = os.path.join(web_dir, *url_path.lstrip("/").split("/"))
            self.assertTrue(os.path.isfile(disk), "STATIC 条目在磁盘上不存在：%s -> %s" % (url_path, disk))


if __name__ == "__main__":
    unittest.main()
