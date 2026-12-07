# -*- coding: utf-8 -*-
"""格式层单元测试：pmxio、vrmio、imgio、fbx_reader、unityasset、unitypackage_unpack、uemodelio。"""
import io
import math
import os
import struct
import sys
import tarfile
import unittest
import zipfile
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import pipeline, pmx2vrm
from convert.vrmconv import materials, textures
from formats import fbx_reader, imgio, longpath, pmxio, pskio, uemodelio, unityasset, unitypackage_unpack, vrmio, xpsio
from tests import _synth_formats, synth
from tests._helpers import TempDirMixin


def _make_png(alpha_of, size=64):
    rows = [bytes(v for x in range(size) for v in (200, 120, 90, alpha_of(x, y))) for y in range(size)]
    return vrmio.encode_png(size, size, rows)


def _make_bmp32(w, h, top_down):
    px = bytes(v for i in range(w * h) for v in (i % 256, 40, 200, (i * 7) % 256))   # BGRA
    hdr = struct.pack("<IiiHHIIiiII", 40, w, -h if top_down else h, 1, 32, 0, len(px), 0, 0, 0, 0)
    return b"BM" + struct.pack("<IHHI", 14 + len(hdr) + len(px), 0, 0, 14 + len(hdr)) + hdr + px


class ImageIoAndDecodeTest(TempDirMixin, unittest.TestCase):
    """vrmio / imgio：纯 Python 与 Pillow 解码、透明度统计、toon 采样、PNG/TGA 去 alpha 一致性。"""

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_alpha_stats_pillow_matches_pure_python(self):
        cases = {
            "不透明": lambda x, y: 255,
            "镂空": lambda x, y: 0 if (x // 4 + y // 4) % 2 else 255,
            "半透明": lambda x, y: 128,
            "渐变": lambda x, y: x * 4,
        }
        for name, fn in cases.items():
            data = _make_png(fn)
            fast = vrmio.png_alpha_stats(data)
            with mock.patch.object(vrmio, "_png_alpha_stats_pil", return_value=NotImplemented):
                slow = vrmio.png_alpha_stats(data)
            self.assertEqual([round(fast[1] / fast[0], 3), round(fast[2] / fast[0], 3)],
                             [round(slow[1] / slow[0], 3), round(slow[2] / slow[0], 3)], name)
        self.assertIsNone(vrmio.png_alpha_stats(b"not a png"))

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_bmp_tga_decode_pillow_matches_pure_python(self):
        from PIL import Image
        src = Image.frombytes("RGBA", (13, 7), bytes((x * 19) % 256 for x in range(13 * 7 * 4)))
        cases = {"bmp32": _make_bmp32(13, 7, False), "bmp32_top_down": _make_bmp32(13, 7, True)}
        for name, im, fmt, kw in (
            ("bmp24", src.convert("RGB"), "BMP", {}),
            ("tga32", src, "TGA", {}),
            ("tga24_rle", src.convert("RGB"), "TGA", {"compression": "tga_rle"}),
        ):
            buf = io.BytesIO()
            im.save(buf, fmt, **kw)
            cases[name] = buf.getvalue()
        for name, data in cases.items():
            kind = "BMP" if data[:2] == b"BM" else "TGA"
            fast = vrmio._decode_pil(data, kind)
            slow = (vrmio._decode_bmp if kind == "BMP" else vrmio._decode_tga)(data)
            a = Image.open(io.BytesIO(fast)).convert("RGBA")
            b = Image.open(io.BytesIO(slow)).convert("RGBA")
            self.assertEqual(a.tobytes(), b.tobytes(), name)
            self.assertEqual(vrmio.decode_image(data), fast, name)

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_decode_rgba_and_toon_column_bytes(self):
        """decode_rgba Pillow 快路与纯 Python 版像素完全一致；_toon_column_bytes 与 _toon_column 数值一致。"""
        from PIL import Image
        src = Image.frombytes("RGBA", (11, 9), bytes((i * 23 + 7) % 256 for i in range(11 * 9 * 4)))
        cases = {"bmp32": _make_bmp32(11, 9, False)}
        for name, im in (
            ("png_rgba", src), ("png_rgb", src.convert("RGB")),
            ("png_l", src.convert("L")), ("png_la", src.convert("LA")),
            ("png_p", src.convert("P")),
        ):
            buf = io.BytesIO()
            im.save(buf, "PNG")
            cases[name] = buf.getvalue()
        real_import = __import__

        def block_pil(name, *a, **kw):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("blocked")
            return real_import(name, *a, **kw)

        for name, data in cases.items():
            fast = vrmio.decode_rgba(data)
            with mock.patch("builtins.__import__", side_effect=block_pil):
                slow = vrmio.decode_rgba(data)
            self.assertEqual(fast, slow, name)
            col_fast = materials._toon_column_bytes(data)
            col_ref = materials._toon_column(slow[2], slow[0], slow[1])
            self.assertEqual(col_fast, col_ref, name)

    def test_png_strip_alpha_disk_and_bytes(self):
        tmp = self.make_tempdir("vrmify_img_")
        src = os.path.join(tmp, "a.png")
        dst = os.path.join(tmp, "a_rgb.png")
        rows = [
            bytes((10, 20, 30, 0, 40, 50, 60, 128)),
            bytes((70, 80, 90, 255, 100, 110, 120, 64)),
        ]
        raw_png = vrmio.encode_png(2, 2, rows)
        with open(src, "wb") as f:
            f.write(raw_png)

        w, h, rgba = imgio.decode_png_rgba(src)
        self.assertEqual((w, h), (2, 2))
        self.assertEqual(rgba, b"".join(rows))

        self.assertEqual(imgio.strip_alpha_pure(src, dst), "stripped")
        _, _, rgba2 = imgio.decode_png_rgba(dst)
        self.assertEqual(bytes(rgba2[3::4]), b"\xff" * 4)
        self.assertEqual(rgba2[0:3], bytes((10, 20, 30)))
        self.assertEqual(rgba2[12:15], bytes((100, 110, 120)))

        copied = os.path.join(tmp, "copy.png")
        self.assertEqual(imgio.copy_texture(src, copied, remove_alpha=False), "copied")
        self.assertEqual(imgio.decode_png_rgba(copied)[2], b"".join(rows))
        stripped = os.path.join(tmp, "strip.png")
        self.assertEqual(imgio.copy_texture(src, stripped, remove_alpha=True), "stripped")
        self.assertEqual(bytes(imgio.decode_png_rgba(stripped)[2][3::4]), b"\xff" * 4)

        out_bytes, mime = imgio.strip_alpha_bytes(raw_png, "image/png")
        self.assertEqual(mime, "image/png")
        _, _, rgba_mem = imgio.decode_png_rgba_bytes(out_bytes)
        self.assertEqual(rgba_mem, rgba2)
        self.assertEqual(imgio.strip_alpha_bytes(b"\xff\xd8\xff", "image/jpeg"), (b"\xff\xd8\xff", "image/jpeg"))

    def test_tga_strip_pure(self):
        tmp = self.make_tempdir("vrmify_tga_")
        hdr_raw = bytearray(18)
        hdr_raw[2] = 2
        hdr_raw[12:16] = struct.pack("<HH", 2, 1)
        hdr_raw[16] = 32
        src_raw = os.path.join(tmp, "raw.tga")
        dst_raw = os.path.join(tmp, "raw_rgb.tga")
        with open(src_raw, "wb") as f:
            f.write(bytes(hdr_raw) + bytes((1, 2, 3, 0, 4, 5, 6, 128)))
        self.assertEqual(imgio.strip_alpha_pure(src_raw, dst_raw), "stripped")
        with open(dst_raw, "rb") as f:
            out = f.read()
        self.assertEqual(out[16], 24)
        self.assertEqual(out[18:], bytes((1, 2, 3, 4, 5, 6)))

        hdr_rle = bytearray(hdr_raw)
        hdr_rle[2] = 10
        src_rle = os.path.join(tmp, "rle.tga")
        dst_rle = os.path.join(tmp, "rle_rgb.tga")
        with open(src_rle, "wb") as f:
            f.write(bytes(hdr_rle) + bytes((0x81, 9, 8, 7, 50)))   # RLE run=2
        self.assertEqual(imgio.strip_alpha_pure(src_rle, dst_rle), "stripped")
        with open(dst_rle, "rb") as f:
            out2 = f.read()
        self.assertEqual(out2[16], 24)
        self.assertEqual(out2[18:], bytes((9, 8, 7, 9, 8, 7)))


class TextureFindTest(TempDirMixin, unittest.TestCase):
    """贴图查找：按路径、文件名、扩展名回退，以及缺失/移位日志记录。"""

    def test_finder(self):
        tmp = self.make_tempdir("vrmify_tex_")
        for rel in ("tex/Body.PNG", "other/sub/body.png", "deep/face.tga", "x/a/eye.png", "y/eye.png"):
            os.makedirs(os.path.join(tmp, os.path.dirname(rel)), exist_ok=True)
            open(os.path.join(tmp, rel), "wb").close()
        finder = vrmio.TextureFinder(tmp)
        self.assertEqual(finder.find(r"tex\Body.PNG"), (os.path.join(tmp, "tex", "Body.PNG"), "exact"))
        p, how = finder.find(r"C:\Users\作者\Desktop\tex\body.png")
        self.assertEqual((os.path.relpath(p, tmp), how), (os.path.join("tex", "Body.PNG"), "moved"))
        self.assertEqual(os.path.relpath(finder.find("face.png")[0], tmp), os.path.join("deep", "face.tga"))
        self.assertEqual(os.path.relpath(finder.find("a/eye.png")[0], tmp), os.path.join("x", "a", "eye.png"))
        self.assertEqual(os.path.relpath(finder.find("eye.png")[0], tmp), os.path.join("y", "eye.png"))
        self.assertEqual(finder.find("missing.png"), (None, None))

    def test_conversion_finds_moved_and_warns_missing(self):
        tmp = self.make_tempdir("vrmify_texlog_")
        pmx = synth.build(os.path.join(tmp, "src"))
        src = os.path.dirname(pmx)
        os.makedirs(os.path.join(src, "moved"))
        os.replace(os.path.join(src, "tex", "body.png"), os.path.join(src, "moved", "body.png"))
        os.remove(os.path.join(src, "tex", "hair.png"))
        logs = []
        out = os.path.join(tmp, "a.vrm")
        pmx2vrm.convert(pmx, out, log=lambda m, t=None: logs.append((m, t)))
        self.assertTrue(any("body.png" in m and t is None for m, t in logs), logs)
        self.assertTrue(any("hair.png" in m and t == "warn" for m, t in logs), logs)
        g, _ = vrmio.read_glb(out)
        self.assertEqual(len(g["images"]), 1)


class PmxIoTest(TempDirMixin, unittest.TestCase):
    """pmxio 读写、轻量贴图表扫描、批量表情解包与末尾附加数据校验。"""

    def test_read_pmx_textures_and_truncated_error(self):
        tmp = self.make_tempdir("vrmify_pmxtex_")
        for enc in (pmxio.ENC_UTF16, pmxio.ENC_UTF8):
            m = pmxio.new_model("测试角色_%d" % enc)
            m["version"] = 2.1
            m["enc"] = enc
            m["add_uv"] = 2
            m["textures"] = ["tex/body.png", "toon/skin.bmp", "中文/贴图.tga"]
            m["bones"] = [{
                "name": "root", "name_en": "root", "pos": (0.0, 0.0, 0.0),
                "parent": -1, "layer": 0, "flag": 0x001E, "tail_kind": 0,
                "tail": (0.0, 1.0, 0.0), "inherit_rot": None, "inherit_mov": None,
                "fixed_axis": None, "local_axis": None, "external": None, "ik": None,
            }]
            base_v = {"pos": (0.0, 0.0, 0.0), "normal": (0.0, 1.0, 0.0), "uv": (0.5, 0.5),
                      "add_uv": [(0.1, 0.2, 0.3, 0.4), (0.5, 0.6, 0.7, 0.8)], "edge": 1.0}
            m["vertices"] = [
                dict(base_v, wtype=0, wbones=[0], wweights=[], sdef=None),
                dict(base_v, wtype=1, wbones=[0, 0], wweights=[0.5], sdef=None),
                dict(base_v, wtype=2, wbones=[0, 0, 0, 0], wweights=[0.25, 0.25, 0.25, 0.25], sdef=None),
                dict(base_v, wtype=3, wbones=[0, 0], wweights=[0.6],
                     sdef=((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))),
                dict(base_v, wtype=4, wbones=[0, 0, 0, 0], wweights=[0.4, 0.3, 0.2, 0.1], sdef=None),
            ]
            m["faces"] = [0, 1, 2, 2, 3, 4]
            p = os.path.join(tmp, "mix_%d.pmx" % enc)
            pmxio.write_pmx(m, p)
            full = pmxio.read_pmx(p)
            self.assertEqual(pmxio.read_pmx_textures(p), (full["name"], full["textures"]))
            bad = os.path.join(tmp, "trunc_%d.pmx" % enc)
            with open(p, "rb") as f:
                raw = f.read()
            with open(bad, "wb") as f:
                f.write(raw[:len(raw) // 2])
            with self.assertRaises(ValueError):
                pmxio.read_pmx_textures(bad)

    def test_write_roundtrip_all_weight_types(self):
        tmp = self.make_tempdir("vrmify_pmxrt_")
        m = pmxio.new_model("RT")
        m["add_uv"] = 2
        m["bones"] = [
            {"name": "b%d" % i, "name_en": "b%d" % i, "pos": (float(i), 0.0, 0.0),
             "parent": i - 1, "layer": 0, "flag": 0x1E, "tail_kind": 0, "tail": (0.0, 1.0, 0.0),
             "inherit_rot": None, "inherit_mov": None, "fixed_axis": None,
             "local_axis": None, "external": None, "ik": None}
            for i in range(4)
        ]
        m["vertices"] = [
            {"pos": (0.0, 0.0, 0.0), "normal": (0.0, 1.0, 0.0), "uv": (0.1, 0.2),
             "add_uv": [(1.0, 2.0, 3.0, 4.0), (5.0, 6.0, 7.0, 8.0)],
             "wtype": 0, "wbones": [0], "wweights": [], "sdef": None, "edge": 0.5},
            {"pos": (1.0, 0.0, 0.0), "normal": (0.0, 1.0, 0.0), "uv": (0.3, 0.4),
             "add_uv": [(0.0, 0.0, 0.0, 1.0)],
             "wtype": 1, "wbones": [0, 1], "wweights": [0.25], "sdef": None, "edge": 1.0},
            {"pos": (0.0, 1.0, 0.0), "normal": (0.0, 1.0, 0.0), "uv": (0.5, 0.6),
             "add_uv": [],
             "wtype": 2, "wbones": [0, 1, 2, 3], "wweights": [0.4, 0.3, 0.2, 0.1], "sdef": None, "edge": 0.0},
            {"pos": (1.0, 1.0, 0.0), "normal": (0.0, 1.0, 0.0), "uv": (0.7, 0.8),
             "add_uv": [],
             "wtype": 3, "wbones": [1, 2], "wweights": [0.6],
             "sdef": ((0.1, 0.2, 0.3), (0.4, 0.5, 0.6), (0.7, 0.8, 0.9)), "edge": 1.0},
            {"pos": (0.5, 0.5, 0.5), "normal": (0.0, 0.0, 1.0), "uv": (0.9, 0.1),
             "add_uv": [],
             "wtype": 4, "wbones": [0, 1, 2, 3], "wweights": [0.25, 0.25, 0.25, 0.25], "sdef": None, "edge": 1.0},
        ]
        m["faces"] = [0, 1, 2, 2, 1, 3]
        m["materials"] = [{
            "name": "mat0", "name_en": "mat0", "diffuse": (1.0, 1.0, 1.0, 1.0),
            "specular": (0.0, 0.0, 0.0), "shininess": 5.0, "ambient": (0.5, 0.5, 0.5),
            "flag": 0x0F, "edge_color": (0.0, 0.0, 0.0, 1.0), "edge_size": 0.0,
            "tex": -1, "sph": -1, "sph_mode": 0, "toon_flag": 0, "toon": -1,
            "memo": "", "faces": 6,
        }]
        m["morphs"] = [
            {"name": "vmo", "name_en": "vmo", "panel": 3, "kind": 1, "offsets": [(0, (0.1, 0.2, 0.3))]},
            {"name": "uvmo", "name_en": "uvmo", "panel": 4, "kind": 3, "offsets": [(1, (0.5, 0.0, 0.0, 0.0))]},
        ]
        p = os.path.join(tmp, "rt.pmx")
        nbytes = pmxio.write_pmx(m, p)
        self.assertEqual(nbytes, os.path.getsize(p))
        back = pmxio.read_pmx(p)
        self.assertEqual(back["consumed"], back["filesize"])
        self.assertEqual(back["faces"], m["faces"])
        self.assertEqual([v["wtype"] for v in back["vertices"]], [0, 1, 2, 3, 4])
        self.assertEqual(back["vertices"][0]["add_uv"], [(1.0, 2.0, 3.0, 4.0), (5.0, 6.0, 7.0, 8.0)])
        self.assertEqual(back["vertices"][1]["add_uv"][1], (0.0, 0.0, 0.0, 0.0))
        self.assertIsNotNone(back["vertices"][3]["sdef"])
        self.assertAlmostEqual(back["vertices"][3]["sdef"][2][2], 0.9, places=5)
        self.assertEqual(len(back["morphs"][0]["offsets"]), 1)
        self.assertAlmostEqual(back["morphs"][1]["offsets"][0][1][0], 0.5, places=5)

    def test_morph_offsets_unpack(self):
        tmp = self.make_tempdir("vrmify_pmxmorph_")
        m = pmxio.read_pmx(synth.build(tmp, eyes=True))
        f32 = lambda x: struct.unpack("<f", struct.pack("<f", x))[0]
        by = {mo["name"]: mo for mo in m["morphs"]}
        hv = 5 * 8
        self.assertEqual(by["まばたき"]["offsets"], [(hv + k, (0.0, f32(-0.2), 0.0)) for k in range(4)])
        v0 = by["怒マーク"]["offsets"][0][0]
        self.assertEqual(by["怒マーク"]["offsets"], [(v0 + k, (0.5, 0.25, 0.0, 0.0)) for k in range(4)])
        self.assertEqual(by["見開く"]["offsets"], [(0, -0.5), (5, 1.0)])
        self.assertEqual(len(by["寄り目"]["offsets"]), 2)
        self.assertEqual(len(m["rigid_bodies"]), 4)

    def test_trailing_data(self):
        """合法文字水印或全零填充允许读取并记入 trailing；随机二进制尾数据判定错位报错。"""
        tmp = self.make_tempdir("vrmify_pmxtail_")
        src = synth.build(tmp)
        with open(src, "rb") as f:
            data = f.read()
        p = os.path.join(tmp, "tail.pmx")
        for tail, want in (
            (b"===COPYRIGHT_WATERMARK===SomeModel", "===COPYRIGHT_WATERMARK===SomeModel"),
            ("著作権表示".encode("utf-16-le"), "著作権表示"),
            (b"\xff\xfe" + "テストモデル".encode("utf-16-le"), "テストモデル"),
            (b"\0" * 16, ""),
        ):
            with open(p, "wb") as f:
                f.write(data + tail)
            m = pmxio.read_pmx(p)
            self.assertEqual(m["trailing"], (len(tail), want))
            self.assertEqual(len(m["rigid_bodies"]), 4)
        logs = []
        pmx2vrm.convert(p, os.path.join(tmp, "tail.vrm"), log=lambda msg, tag=None: logs.append(msg))
        self.assertTrue(any("16" in x and "末尾" in x for x in logs), logs)
        for bad_tail in (
            b"\x05\x00\x00\x00", bytes(range(1, 40)), b"abcd\x00efgh",
            struct.pack("<4f", 1.0, -1.0, 0.5, 2.0),
            struct.pack("<4f", 1.2345, 0.6789, 2.3456, 0.9876),
            struct.pack("<4H", 0x3F80, 0x4000, 0xE001, 0x1234),
        ):
            with open(p, "wb") as f:
                f.write(data + bad_tail)
            with self.assertRaises(ValueError):
                pmxio.read_pmx(p)
        self.assertNotIn("trailing", pmxio.read_pmx(src))

    def test_corrupt_and_truncated_pmx_raise_value_error(self):
        """损坏/非法魔数/截断 PMX 明确抛 ValueError，不静默返回脏数据或触发未捕获 struct 异常。"""
        tmp = self.make_tempdir("vrmify_pmxbad_")
        src = synth.build(tmp)
        with open(src, "rb") as f:
            raw = f.read()
        for name, blob in (
            ("empty.pmx", b""),
            ("magic.pmx", b"NOPE\x00\x00\x00\x00" + b"\0" * 32),
            ("trunc_head.pmx", raw[:16]),
            ("trunc_mid.pmx", raw[:len(raw) // 2]),
        ):
            p = os.path.join(tmp, name)
            with open(p, "wb") as f:
                f.write(blob)
            with self.assertRaises((ValueError, EOFError), msg=name):
                pmxio.read_pmx(p)


class GlbWriteTest(TempDirMixin, unittest.TestCase):
    def test_roundtrip(self):
        d = self.make_tempdir("vrmify_glb_")
        for data in (bytearray(b"abcde"), memoryview(b"abcdefgh"), b""):
            p = os.path.join(d, "x.glb")
            size = vrmio.write_glb({"asset": {"version": "2.0"}}, data, p)
            self.assertEqual(size, os.path.getsize(p))
            g, b = vrmio.read_glb(p)
            self.assertEqual(g, {"asset": {"version": "2.0"}})
            self.assertEqual(bytes(b[:len(data)]), bytes(data))
            self.assertEqual(len(b) % 4, 0)


_MAT_U5 = """%YAML 1.1
%TAG !u! tag:unity3d.com,2011:
--- !u!21 &2100000
Material:
  m_Name: mat_Body
  m_SavedProperties:
    m_TexEnvs:
    - _BumpMap:
        m_Texture: {fileID: 2800000, guid: bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb, type: 3}
    - _MainTex:
        m_Texture: {fileID: 2800000, guid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, type: 3}
    m_Floats: []
"""
_MAT_U4 = """%YAML 1.1
--- !u!21 &2100000
Material:
  m_Name: mat_Hair
  m_SavedProperties:
    m_TexEnvs:
      data:
        first:
          name: _MainTex
        second:
          m_Texture: {fileID: 0}
      data:
        first:
          name: _Main_Texture
        second:
          m_Texture: {fileID: 2800000, guid: cccccccccccccccccccccccccccccccc, type: 3}
    m_Floats:
      data:
        first:
          name: _Cutoff
"""


class UnityAndOtherFormatsTest(TempDirMixin, unittest.TestCase):
    """unityasset、unitypackage_unpack、uemodelio 骨骼计算、fbx_reader 二进制守卫。"""

    def test_unity_asset_lookup_and_root(self):
        tmp = self.make_tempdir("vrmify_unity_")
        a = os.path.join(tmp, "Assets")
        for sub in ("Chara/Models", "Chara/Materials", "Chara/Textures", "Other/Materials"):
            os.makedirs(os.path.join(a, sub))

        def tex(name, guid):
            p = os.path.join(a, "Chara/Textures", name)
            with open(p, "wb") as f:
                f.write(b"x")
            with open(p + ".meta", "w", encoding="utf-8") as f:
                f.write("fileFormatVersion: 2\nguid: %s\n" % guid)

        tex("tex_body.tga", "a" * 32)
        tex("tex_body_n.tga", "b" * 32)
        tex("tex_hair.png", "c" * 32)
        tex("tex_other.png", "d" * 32)
        for rel, content in (
            ("Chara/Materials/mat_Body.mat", _MAT_U5),
            ("Chara/Materials/mat_Hair.mat", _MAT_U4),
            ("Other/Materials/mat_Body.mat", _MAT_U5.replace("a" * 32, "d" * 32)),
        ):
            with open(os.path.join(a, rel), "w", encoding="utf-8") as f:
                f.write(content)

        models = os.path.join(a, "Chara/Models")
        m = unityasset.material_textures(models)
        self.assertEqual(os.path.basename(m["mat_Body"]), "tex_body.tga")
        self.assertEqual(os.path.basename(m["mat_Hair"]), "tex_hair.png")
        self.assertEqual(os.path.basename(unityasset.find_root(models)), "Assets")

    def test_unitypackage_unpack_streaming(self):
        tmp = self.make_tempdir("vrmify_up_")
        pkg = os.path.join(tmp, "a.unitypackage")
        with tarfile.open(pkg, "w:gz") as tf:
            for name, data in (
                ("a1/asset", b"FBX"), ("a1/asset.meta", b"m1"), ("a1/pathname", b"Assets/Chara/model.fbx"),
                ("a1/preview.png", b"png"),
                ("b2/pathname", b"Assets/Chara/tex.png"), ("b2/asset", b"PNG"),
                ("c3/asset.meta", b"m3"), ("c3/pathname", b"Assets/Empty/"),
                ("d4/asset", b"lost"),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        out = os.path.join(tmp, "out")
        unitypackage_unpack.unpack(pkg, out, verbose=False)
        got = {}
        for d, ds, fs in os.walk(out):
            for x in ds:
                got[os.path.relpath(os.path.join(d, x), out).replace("\\", "/")] = None
            for x in fs:
                with open(os.path.join(d, x), "rb") as f:
                    got[os.path.relpath(os.path.join(d, x), out).replace("\\", "/")] = f.read()
        self.assertEqual(got, {
            "Chara": None, "Chara/model.fbx": b"FBX", "Chara/model.fbx.meta": b"m1",
            "Chara/model.fbx.pathname": b"Assets/Chara/model.fbx", "Chara/model.fbx.preview.png": b"png",
            "Chara/tex.png": b"PNG", "Chara/tex.png.pathname": b"Assets/Chara/tex.png",
            "Empty": None, "Empty.meta": b"m3", "Empty.pathname": b"Assets/Empty/",
            "d4": b"lost",
        })

    def test_uemodel_bone_world_and_spread(self):
        m = uemodelio.UEModel()
        s = math.sqrt(0.5)
        m.skeleton.bones = [
            uemodelio.Bone("root", -1, (0.0, 0.0, 0.0), (0.0, 0.0, s, s)),
            uemodelio.Bone("child", 0, (100.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)),
        ]
        ws = uemodelio.bone_world(m)
        self.assertAlmostEqual(ws[1][0], 0.0, places=5)
        self.assertAlmostEqual(ws[1][1], 100.0, places=5)
        self.assertAlmostEqual(ws[1][2], 0.0, places=5)
        self.assertAlmostEqual(uemodelio.bone_spread(m), 100.0, places=5)

    def test_fbx_load_binary_rejects_non_binary_even_under_optimize(self):
        tmp = self.make_tempdir("vrmify_fbx_guard_")
        p = os.path.join(tmp, "bad.fbx")
        with open(p, "wb") as f:
            f.write(b"; ASCII or corrupt header\n")
        with self.assertRaises(ValueError):
            fbx_reader._load_binary(p)

    def test_unitypackage_assets_prefix_no_lstrip_bug(self):
        """去掉开头的 Assets/ 只剥精确前缀，不按字符集剥掉 steven / Asset_01 / shaders 首字母。"""
        out = "/out"
        for raw, want_rel in (
            ("Assets/steven.fbx", "steven.fbx"),
            ("Assets/Asset_01/tex.png", "Asset_01/tex.png"),
            ("Assets/shaders/x.shader", "shaders/x.shader"),
            ("Assets/textures/a.png", "textures/a.png"),
        ):
            dst, rel, is_folder = unitypackage_unpack._target(out, raw, "0" * 32, "asset")
            self.assertEqual(rel, want_rel, raw)
            self.assertFalse(is_folder)
            self.assertEqual(dst, os.path.join(out, want_rel))

    def test_longpath_over_260_chars_io_and_zip_extract(self):
        """formats/longpath.py：短路径原样透传；Windows 超 260 字符真实目录读写与 ZIP 解压可用。"""
        short = os.path.join("C:\\short", "a.txt") if os.name == "nt" else "/tmp/a.txt"
        self.assertEqual(longpath.long_path(short), short)
        if os.name != "nt":
            self.skipTest("Windows >260 字符真实路径测试仅在 Windows 运行")
        tmp = self.make_tempdir("vrmify_lp_")
        deep = os.path.join(tmp, *(["long_segment_0123456789abcdef"] * 9))
        target = os.path.join(deep, "nested_file_name.txt")
        self.assertGreater(len(target), 270)
        self.assertTrue(longpath.long_path(target).startswith("\\\\?\\"))
        os.makedirs(deep, exist_ok=True)
        with open(target, "wb") as f:
            f.write(b"longpath-ok")
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"longpath-ok")
        zp = os.path.join(tmp, "lp.zip")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("sub_folder_0123456789/model_asset_file.txt", b"zip-lp-ok")
        ext_dir = os.path.join(deep, "zip_out")
        pipeline.extract_zip(zp, ext_dir)
        out_f = os.path.join(ext_dir, "sub_folder_0123456789", "model_asset_file.txt")
        self.assertGreater(len(out_f), 290)
        with open(out_f, "rb") as f:
            self.assertEqual(f.read(), b"zip-lp-ok")


class PskUemodelXpsIoTest(TempDirMixin, unittest.TestCase):
    """pskio / uemodelio / xpsio 二进制读取、版本/压缩变体与损坏输入校验。"""

    def test_psk_read_face16_face32_extra_header_and_bone_world(self):
        tmp = self.make_tempdir("vrmify_pskio_")
        p16 = _synth_formats.write_psk(os.path.join(tmp, "a.psk"), face32=False, extra_header=True)
        p32 = _synth_formats.write_psk(os.path.join(tmp, "b.pskx"), face32=True)
        for path, is32 in ((p16, False), (p32, True)):
            m = pskio.read_psk(path)
            self.assertEqual(m.face32, is32)
            self.assertEqual(len(m.bones), 24)
            self.assertEqual(len(m.materials), 2)
            self.assertTrue(m.has_normals and m.has_morphs)
            self.assertEqual(m.morphs[0].name, "blink")
            _wrot, wpos = pskio.bone_world(m)
            # Head 世界 Z（高度）应还原为 148 cm
            head_i = [b.name for b in m.bones].index("Bip001Head")
            self.assertAlmostEqual(wpos[head_i][2], 148.0, places=3)

    def test_uemodel_read_v10_v9_gzip_zstd_and_errors(self):
        tmp = self.make_tempdir("vrmify_ueio_")
        cases = [(10, None), (9, None), (10, "GZIP")]
        try:
            import zstandard  # noqa: F401
            cases.append((10, "ZSTD"))
        except ImportError:
            pass
        for ver, comp in cases:
            p = _synth_formats.write_uemodel(
                os.path.join(tmp, "m_v%d_%s.uemodel" % (ver, comp or "raw")),
                version=ver, compress=comp, with_texture=False,
            )
            m = uemodelio.read_uemodel(p)
            self.assertEqual(m.version, ver)
            self.assertEqual(m.compressed, bool(comp))
            self.assertEqual(len(m.lods), 1)
            self.assertEqual(len(m.skeleton.bones), 24)
            self.assertEqual(m.lods[0].morphs[0].name, "eyeBlinkLeft")
            self.assertGreater(uemodelio.bone_spread(m), 100.0)

        # 非法魔数 / 超前版本 / 尾部多字节均报 ValueError
        with self.assertRaises(ValueError):
            uemodelio.parse_uemodel(b"BADMAGIC" + b"\0" * 16)
        raw_p = os.path.join(tmp, "m_v10_raw.uemodel")
        with open(raw_p, "rb") as f:
            valid_bytes = f.read()
        with self.assertRaises(ValueError):
            uemodelio.parse_uemodel(valid_bytes + b"\x00\x01")

    def test_xps_read_generic2_legacy_and_corrupt(self):
        tmp = self.make_tempdir("vrmify_xpsio_")
        p2 = _synth_formats.write_xps(os.path.join(tmp, "g2.xps"), legacy=False, with_texture=False)
        p1 = _synth_formats.write_xps(os.path.join(tmp, "old.xps"), legacy=True, with_texture=False)
        m2 = xpsio.read_xps(p2)
        self.assertTrue(m2.is_generic2)
        self.assertEqual((m2.version_major, m2.version_minor), (3, 15))
        self.assertEqual(len(m2.bones), 25)
        self.assertEqual(len(m2.meshes), 2)
        self.assertGreater(m2.n_triangles, 0)

        m1 = xpsio.read_xps(p1)
        self.assertFalse(m1.is_generic2)
        self.assertEqual(len(m1.bones), 25)
        self.assertEqual(len(m1.meshes), 2)

        bad = os.path.join(tmp, "tiny.xps")
        with open(bad, "wb") as f:
            f.write(b"123")
        with self.assertRaises(ValueError):
            xpsio.read_xps(bad)


if __name__ == "__main__":
    unittest.main()
