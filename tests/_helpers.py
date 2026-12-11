# -*- coding: utf-8 -*-
"""测试公共底座：临时目录自动清理、Schema 强约束加载、快速本地 HTTP 服务与通用 VRM 校验辅助。"""
import atexit
import contextlib
import importlib.util
import io
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from convert import pmx2vrm, vrm_edit  # noqa: E402
from formats import vrmio  # noqa: E402
from tests import synth  # noqa: E402
from tools.qa import check_vrm  # noqa: E402

QA_BROWSER_ENABLED = bool(os.environ.get("CI") or os.environ.get("VRMIFY_QA_BROWSER") == "1")

_DATA_DIR = None
_VALIDATORS_CACHE = None


def ensure_test_data_dir():
    """在导入 ui.server 前隔离 VRMIFY_DATA 到进程级临时目录，并在退出时自动清理。"""
    global _DATA_DIR
    if not os.environ.get("VRMIFY_DATA"):
        _DATA_DIR = tempfile.mkdtemp(prefix="vrmify_testdata_")
        os.environ["VRMIFY_DATA"] = _DATA_DIR
        atexit.register(shutil.rmtree, _DATA_DIR, ignore_errors=True)
    return os.environ["VRMIFY_DATA"]


def schema_validators_state():
    """→ (validators_dict_or_None, reason_or_None)，进程内缓存一次。"""
    global _VALIDATORS_CACHE
    if _VALIDATORS_CACHE is None:
        _VALIDATORS_CACHE = check_vrm.load_validators()
    return _VALIDATORS_CACHE


def validators():
    """返回 VRM 官方 JSON Schema 校验器；CI / 显式要求 / 已装 jsonschema 时加载失败直接报错，绝不静默跳过。"""
    val, why = schema_validators_state()
    if val is None:
        strict = bool(
            os.environ.get("CI")
            or os.environ.get("VRMIFY_REQUIRE_SCHEMA") == "1"
            or importlib.util.find_spec("jsonschema") is not None
        )
        if strict:
            raise AssertionError("VRM 官方 JSON Schema 校验器加载失败（不允许静默跳过）：%s" % (why or "unknown"))
    return val


class TempDirMixin:
    """为单元测试提供自动清理的临时目录，杜绝 %TEMP% 泄漏。"""

    def make_tempdir(self, prefix="vrmify_test_"):
        path = tempfile.mkdtemp(prefix=prefix)
        self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        return path


class ConvertBase(TempDirMixin, unittest.TestCase):
    """基于 tests/synth.py 合成模型的端到端转换测试基类。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="vrmify_conv_")
        cls.pmx = synth.build(os.path.join(cls.tmp, "src"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def convert(self, name, **kw):
        out = os.path.join(self.tmp, name + ".vrm")
        pmx2vrm.convert(self.pmx, out, **kw)
        return out

    def assertValid(self, path):
        errs, _, summary = check_vrm.check(path, validators())
        self.assertEqual(errs, [], "\n".join(errs))
        return summary


class DummyServer:
    """不启动真实监听端口的轻量服务替身，供只需测启动分支的用例使用。"""

    def shutdown(self):
        pass

    def server_close(self):
        pass


def serve_fast(server_mod, port=0, rules_ui=False, poll_interval=0.02):
    """与 ui.server.serve 相同，但用 20ms 轮询间隔加速测试停服（避免默认 500ms 空等）。"""
    backend = server_mod.Backend(rules_ui=rules_ui)
    handler = type("BoundHandler", (server_mod.Handler,), {"backend": backend})
    srv_cls = getattr(server_mod, "_HTTPServer", ThreadingHTTPServer)
    srv = srv_cls(("127.0.0.1", port), handler)
    srv.backend = backend
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": poll_interval}, daemon=True).start()
    return backend, srv, "http://127.0.0.1:%d/" % srv.server_address[1]


@contextlib.contextmanager
def running_server(server_mod, port=0, rules_ui=False, poll_interval=0.02):
    """启动快速本地 HTTP 测试服务并确保退出时关闭。"""
    backend, srv, url = serve_fast(server_mod, port=port, rules_ui=rules_ui, poll_interval=poll_interval)
    try:
        yield backend, srv, url
    finally:
        srv.shutdown()
        srv.server_close()
        backend.close()


@contextlib.contextmanager
def capture_stdout():
    """捕获 stdout 输出，防止 CLI 测试向终端刷屏。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf


def morph_deltas(g, b, name):
    """VRM 里某个 morph target 的 [(顶点位置, 偏移)]（仅列非零偏移；跨网格合起来）。"""
    out = []
    for m in g["meshes"]:
        names = (m.get("extras") or {}).get("targetNames") or []
        if name not in names:
            continue
        t = names.index(name)
        for pr in m["primitives"]:
            pos = vrmio.read_accessor(g, b, pr["attributes"]["POSITION"])
            d = vrmio.read_accessor(g, b, pr["targets"][t]["POSITION"])
            for i in range(0, len(d), 3):
                if abs(d[i]) + abs(d[i + 1]) + abs(d[i + 2]) > 1e-7:
                    out.append((pos[i:i + 3], d[i:i + 3]))
    return out


def bind_names(g, binds, is1=True):
    """表情绑定 → [(morph target 名, 权重)]（同一 target 分在多个网格里只列一次）。"""
    out = []
    for bd in binds:
        x = (vrm_edit._target_name(g, bd, is1), bd["weight"])
        if x not in out:
            out.append(x)
    return out


def node_world_pos(g, node):
    """仅含平移的节点世界坐标累加。"""
    par = {c: i for i, n in enumerate(g["nodes"]) for c in n.get("children", [])}
    x = [0.0, 0.0, 0.0]
    while node is not None:
        x = [a + b for a, b in zip(x, g["nodes"][node].get("translation", [0, 0, 0]))]
        node = par.get(node)
    return x


def bone_weights(g, b):
    """骨名 → 挂在上面的蒙皮权重之和（与节点序号无关）。"""
    J, out = g["skins"][0]["joints"], {}
    for m in g["meshes"]:
        for pr in m["primitives"]:
            jn = vrmio.read_accessor(g, b, pr["attributes"]["JOINTS_0"])
            wt = vrmio.read_accessor(g, b, pr["attributes"]["WEIGHTS_0"])
            for j, w in zip(jn, wt):
                if w > 0:
                    nm = g["nodes"][J[j]]["name"]
                    out[nm] = round(out.get(nm, 0) + w, 4)
    return out


def make_encrypted_zip(path, items, password):
    """纯标准库生成 ZipCrypto 加密 ZIP（STORED），用于真实验证 zipfile 密码解压。"""
    crc_tab = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if (c & 1) else (c >> 1)
        crc_tab.append(c)

    def encrypt(data, crc, pw_bytes):
        k0, k1, k2 = 0x12345678, 0x23456789, 0x34567890

        def upd(byte):
            nonlocal k0, k1, k2
            k0 = ((k0 >> 8) ^ crc_tab[(k0 ^ byte) & 0xFF]) & 0xFFFFFFFF
            k1 = ((k1 + (k0 & 0xFF)) * 134775813 + 1) & 0xFFFFFFFF
            k2 = ((k2 >> 8) ^ crc_tab[(k2 ^ ((k1 >> 24) & 0xFF)) & 0xFF]) & 0xFFFFFFFF

        for byte in pw_bytes:
            upd(byte)
        hdr = bytes([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, (crc >> 24) & 0xFF])
        out = bytearray()
        for p in hdr + data:
            t = (k2 | 2) & 0xFFFF
            out.append(p ^ (((t * (t ^ 1)) >> 8) & 0xFF))
            upd(p)
        return bytes(out)

    pw_b = password.encode("utf-8")
    body = bytearray()
    cd = bytearray()
    for name, data in items.items():
        nb = name.encode("utf-8")
        crc = zlib.crc32(data) & 0xFFFFFFFF
        enc = encrypt(data, crc, pw_b)
        off = len(body)
        flags = 0x0801   # UTF-8 + encrypted
        body += struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, flags, 0, 0, 0,
                            crc, len(enc), len(data), len(nb), 0) + nb + enc
        cd += struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, flags, 0, 0, 0,
                          crc, len(enc), len(data), len(nb), 0, 0, 0, 0, 0, off) + nb
    eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(items), len(items), len(cd), len(body), 0)
    with open(path, "wb") as f:
        f.write(body + cd + eocd)
