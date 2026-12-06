# -*- coding: utf-8 -*-
"""FBX / Unity 资源相关的小函数：英文骨名、英文表情名、Unity 材质找贴图、欧拉角顺序、替换网格。

不需要真实模型（Unity 酱、Query 酱实测中发现的问题都在这里留了用例）。
"""
import io
import math
import os
import shutil
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from convert import fbx2pmx  # noqa: E402
from formats import unityasset, unitypackage_unpack  # noqa: E402
from convert.vrmconv.expressions import _preset_en  # noqa: E402
from convert.vrmconv.humanoid import _en_bone, _map_humanoid  # noqa: E402


class BoneNameTest(unittest.TestCase):
    def test_conventions(self):
        cases = {
            "Character1_Hips": ("slot", "hips"), "Character1_Spine1": ("slot", "chest"),
            "Character1_LeftUpLeg": ("slot", "leftUpperLeg"), "Character1_LeftLeg": ("slot", "leftLowerLeg"),
            "Chr_RightForeArm": ("slot", "rightLowerArm"), "mixamorig:LeftHand": ("slot", "leftHand"),
            "J_Bip_C_UpperChest": ("slot", "upperChest"), "J_Bip_L_UpperArm": ("slot", "leftUpperArm"),
            "thigh.L": ("slot", "leftUpperLeg"), "Bip001 R Calf": ("slot", "rightLowerLeg"),
            "Bip001 Pelvis": ("slot", "hips"), "Eye_R": ("slot", "rightEye"),
            "Character1_LeftHandThumb1": ("finger", ("left", "Thumb", 0)),
            "Character1_RightHandIndex3": ("finger", ("right", "Index", 3)),
        }
        for name, want in cases.items():
            self.assertEqual(_en_bone(name), want, name)

    def test_not_humanoid(self):
        for name in ("J_L_HairTail_00", "skirt_L_01", "Pai_L", "J_Mune_root_00", "Root", "H02_L",
                     "Character1_RightHandPinky4", "J_L_Sode_A00"):
            self.assertIsNone(_en_bone(name), name)

    def test_leg_without_upleg(self):
        # 只有 Leg（没有 UpLeg / Thigh）时 Leg 是大腿
        names = ["Hips", "Spine", "Leg_L", "Knee_L", "Foot_L"]
        bones = [{"name": n, "name_en": n} for n in names]
        human = _map_humanoid(bones, True, {})
        self.assertEqual(human.get("leftUpperLeg"), 2)
        self.assertEqual(human.get("leftLowerLeg"), 3)

    def test_unity_finger_names(self):
        """Unity / VRChat 的「Index Proximal.L」：其余手指 1～3；拇指 Proximal / Intermediate / Distal = 0～2，
        有 ThumbMetacarpal（VRM 1.0 风格）时 Metacarpal / Proximal / Distal = 0～2。"""
        self.assertEqual(_en_bone("Index Proximal.L"), ("finger", ("left", "Index", 1)))
        self.assertEqual(_en_bone("Little Distal.R"), ("finger", ("right", "Little", 3)))
        self.assertEqual(_en_bone("Thumb Proximal.L"), ("finger", ("left", "Thumb", 0)))
        self.assertEqual(_en_bone("Thumb Intermediate.L"), ("finger", ("left", "Thumb", 1)))
        self.assertEqual(_en_bone("J_Bip_L_ThumbProximal", True), ("finger", ("left", "Thumb", 1)))
        self.assertEqual(_en_bone("J_Bip_L_ThumbMetacarpal", True), ("finger", ("left", "Thumb", 0)))
        names = ["Hips", "Spine", "Chest", "Neck", "Head", "Upper_arm.L", "Lower_arm.L", "Hand.L"] +             ["%s %s.L" % (f, s) for f in ("Thumb", "Index", "Middle", "Ring", "Little")
             for s in ("Proximal", "Intermediate", "Distal")]
        human = _map_humanoid([{"name": n, "name_en": n} for n in names], True, {})
        self.assertEqual(names[human["leftThumbMetacarpal"]], "Thumb Proximal.L")
        self.assertEqual(names[human["leftThumbDistal"]], "Thumb Distal.L")
        self.assertEqual(names[human["leftIndexProximal"]], "Index Proximal.L")
        self.assertEqual(names[human["leftLittleDistal"]], "Little Distal.L")

    def test_mmd_names_win(self):
        bones = [{"name": "下半身", "name_en": ""}, {"name": "Hips", "name_en": ""}]
        self.assertEqual(_map_humanoid(bones, True, {})["hips"], 0)

    def test_mmd_names_win_over_earlier_name_en(self):
        """模型旁边另放的控制骨（左肩調整，英文名和本体一样是 L_Shoulder）排在前面，也不能抢走 左肩。"""
        bones = [{"name": "左肩調整", "name_en": "L_Shoulder"}, {"name": "上半身3", "name_en": ""},
                 {"name": "左肩", "name_en": "L_Shoulder"}, {"name": "右肩調整", "name_en": "R_Shoulder"}]
        human = _map_humanoid(bones, True, {})
        self.assertEqual(human["leftShoulder"], 2)
        self.assertEqual(human["rightShoulder"], 3)         # 没有日文名的，英文名照常补位


class ExpressionNameTest(unittest.TestCase):
    def test_presets(self):
        cases = {"MTH_A": "aa", "Fcl_MTH_E": "ee", "vrc.v_oh": "oh", "EYE_DEF_C": "blink",
                 "Fcl_EYE_Close_L": "blinkLeft", "Blink_R": "blinkRight", "Fcl_ALL_Joy": "happy",
                 "Head_02_MouthOpen": "aa", "happy": "happy"}
        for name, want in cases.items():
            self.assertEqual(_preset_en(name, True), want, name)
        self.assertEqual(_preset_en("Fcl_ALL_Joy", False), "joy")
        self.assertEqual(_preset_en("vrc.blink_left", False), "blink_l")

    def test_lookup(self):
        from convert.vrmconv.expressions import Lookup
        lk = Lookup(["怒りA", "キリッ", "eyeBlink_L", "EyeBlink_R", "上L", "にこり２"])
        self.assertEqual(lk.get("怒り"), "怒りA")              # 变体后缀
        self.assertEqual(lk.get("ｷﾘｯ"), "キリッ")              # 半角片假名
        self.assertEqual(lk.get("にこり2"), "にこり２")         # 全角数字
        self.assertEqual(lk.all(("eyeBlinkLeft", "eyeBlinkRight")), ("eyeBlink_L", "EyeBlink_R"))
        self.assertIsNone(lk.get("上"))                          # 单边的不算
        self.assertIsNone(lk.all(("eyeBlinkLeft", "eyeWideRight")))

    def test_en_parts_and_arkit(self):
        from convert.vrmconv.expressions import Lookup, _en_part, combo_recipes
        lk = Lookup(["Fcl_BRW_Angry", "Fcl_EYE_Joy", "Mouth_Laugh1", "Mouth_Smile1", "Eye_Smile_L", "Fcl_ALL_Sorrow"])
        self.assertEqual(_en_part(lk, "angry", 1), "Fcl_BRW_Angry")
        self.assertEqual(_en_part(lk, "happy", 2), "Fcl_EYE_Joy")       # 单边的 Eye_Smile_L 不算
        self.assertEqual(_en_part(lk, "happy", 3), "Mouth_Smile1")      # smile 先于 laugh
        self.assertIsNone(_en_part(lk, "sad", 1))                       # ALL 是整张脸，不当部位
        # 只有 ARKit：各部位都从 ARKit 来；每个表情动不同的顶点，不会被当成重叠
        names = ["browDownLeft", "browDownRight", "eyeSquintLeft", "eyeSquintRight", "mouthFrownLeft",
                 "mouthFrownRight", "browInnerUp"]
        deltas = {n: {k: (0.0, 0.1, 0.0)} for k, n in enumerate(names)}
        r = combo_recipes(deltas, {})
        self.assertEqual(r["angry"], [("browDownLeft", 0.5, 1), ("browDownRight", 0.5, 1),
                                      ("eyeSquintLeft", 0.3, 2), ("eyeSquintRight", 0.3, 2),
                                      ("mouthFrownLeft", 0.4, 3), ("mouthFrownRight", 0.4, 3)])
        self.assertEqual([n for n, _, _ in r["sad"]], ["browInnerUp", "mouthFrownLeft", "mouthFrownRight"])

    def test_not_presets(self):
        for name in ("MTH_SMILE1", "Fcl_BRW_Angry", "Key 1", "eye_a", "Basis", "EYE_SMILE1"):
            self.assertIsNone(_preset_en(name, True), name)


MAT_U5 = """%YAML 1.1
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
MAT_U4 = """%YAML 1.1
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


def _write(path, data):
    with open(path, "wb" if isinstance(data, bytes) else "w", **({} if isinstance(data, bytes) else {"encoding": "utf-8"})) as f:
        f.write(data)


class UnityAssetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m2v_unity_")
        a = os.path.join(self.tmp, "Assets")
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
        _write(os.path.join(a, "Chara/Materials/mat_Body.mat"), MAT_U5)
        _write(os.path.join(a, "Chara/Materials/mat_Hair.mat"), MAT_U4)
        # 别处的同名材质：不在 FBX 的上级链上，不该被选中
        _write(os.path.join(a, "Other/Materials/mat_Body.mat"), MAT_U5.replace("a" * 32, "d" * 32))
        self.models = os.path.join(a, "Chara/Models")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_lookup(self):
        m = unityasset.material_textures(self.models)
        self.assertEqual(os.path.basename(m["mat_Body"]), "tex_body.tga")     # _MainTex，不是法线
        self.assertEqual(os.path.basename(m["mat_Hair"]), "tex_hair.png")     # Unity 4 格式、空的 _MainTex 跳过

    def test_root(self):
        self.assertEqual(os.path.basename(unityasset.find_root(self.models)), "Assets")


class UnitypackageTest(unittest.TestCase):
    """unitypackage 解包（流式读一遍）：一个资源的成员挨着放，pathname 在 asset 前后都行。"""

    def test_unpack(self):
        tmp = tempfile.mkdtemp(prefix="m2v_up_")
        try:
            pkg = os.path.join(tmp, "a.unitypackage")
            with tarfile.open(pkg, "w:gz") as tf:
                for name, data in (
                        ("a1/asset", b"FBX"), ("a1/asset.meta", b"m1"), ("a1/pathname", b"Assets/Chara/model.fbx"),
                        ("a1/preview.png", b"png"),
                        ("b2/pathname", b"Assets/Chara/tex.png"), ("b2/asset", b"PNG"),     # pathname 在前
                        ("c3/asset.meta", b"m3"), ("c3/pathname", b"Assets/Empty/"),       # 文件夹资源：没有 asset
                        ("d4/asset", b"lost")):                                             # 没有 pathname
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
                "d4": b"lost"})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FbxMathTest(unittest.TestCase):
    def test_rotation_order(self):
        # 默认（XYZ）和以前一样：Rz·Ry·Rx
        r = (30.0, 40.0, 50.0)
        m_x = fbx2pmx.m_trs([0, 0, 0], (r[0], 0, 0), [1, 1, 1])
        m_y = fbx2pmx.m_trs([0, 0, 0], (0, r[1], 0), [1, 1, 1])
        m_z = fbx2pmx.m_trs([0, 0, 0], (0, 0, r[2]), [1, 1, 1])
        want_xyz = fbx2pmx.m_mul(m_z, fbx2pmx.m_mul(m_y, m_x))
        want_zxy = fbx2pmx.m_mul(m_y, fbx2pmx.m_mul(m_x, m_z))      # 4 = ZXY：先 Z 再 X 再 Y
        for got, want in ((fbx2pmx.m_rot(r), want_xyz), (fbx2pmx.m_rot(r, 4), want_zxy)):
            for a, b in zip(got, want):
                self.assertAlmostEqual(a, b, places=9)

    def test_pivot_is_translation(self):
        class N:
            def get(self, k):
                return None
        sc = fbx2pmx.Scene.__new__(fbx2pmx.Scene)
        sc._props70 = lambda node: {"Lcl Rotation": [0.0, 0.0, 90.0], "RotationPivot": [1.0, 0.0, 0.0]}
        m = fbx2pmx.Scene._local_matrix(sc, N())
        # 绕 (1,0,0) 转 90°：原点 → (1,-1,0)
        p = fbx2pmx.m_point(m, (0.0, 0.0, 0.0))
        self.assertAlmostEqual(p[0], 1.0, places=6)
        self.assertAlmostEqual(p[1], -1.0, places=6)
        self.assertTrue(math.isfinite(p[2]))


class AlternateMeshTest(unittest.TestCase):
    def rec(self, name, nv=100, lo=(0, 0, 0), hi=(1, 1, 1)):
        return {"name": name, "nv": nv, "nt": nv * 2, "lo": list(lo), "hi": list(hi), "segs": [len(name)]}

    def test_groups(self):
        recs = [self.rec("Body", 500), self.rec("Finger_Pa"), self.rec("Finger_Nomal"), self.rec("Finger_Gu"),
                self.rec("Head_01_Normal", 300, (0, 2, 0), (1, 3, 1)),
                self.rec("Head_02_MouthOpen", 300, (0, 2, 0), (1, 3, 1)),
                self.rec("Glove_L", 100, (5, 0, 0), (6, 1, 1))]          # 同样的顶点数，但位置不同
        groups = fbx2pmx._alternate_groups(recs)
        got = {p["name"]: sorted(a["name"] for a in alts) for p, alts in groups}
        self.assertEqual(got, {"Finger_Nomal": ["Finger_Gu", "Finger_Pa"],
                               "Head_01_Normal": ["Head_02_MouthOpen"]})


class ImgioTest(unittest.TestCase):
    """共享图像工具（formats/imgio.py）：纯标准库 PNG / TGA 解码、去 alpha 与拷贝。"""

    def test_png_decode_and_strip_pure(self):
        from formats import imgio
        from formats import vrmio
        tmp = tempfile.mkdtemp(prefix="m2v_img_")
        try:
            src = os.path.join(tmp, "a.png")
            dst = os.path.join(tmp, "a_rgb.png")
            rows = [bytes((10, 20, 30, 0, 40, 50, 60, 128)),
                    bytes((70, 80, 90, 255, 100, 110, 120, 64))]
            with open(src, "wb") as f:
                f.write(vrmio.encode_png(2, 2, rows))
            w, h, rgba = imgio.decode_png_rgba(src)
            self.assertEqual((w, h), (2, 2))
            self.assertEqual(rgba, b"".join(rows))
            self.assertEqual(imgio.strip_alpha_pure(src, dst), "stripped")
            w2, h2, rgba2 = imgio.decode_png_rgba(dst)
            self.assertEqual((w2, h2), (2, 2))
            self.assertEqual(bytes(rgba2[3::4]), b"\xff" * 4)
            self.assertEqual(rgba2[0:3], bytes((10, 20, 30)))
            self.assertEqual(rgba2[4:7], bytes((40, 50, 60)))
            self.assertEqual(rgba2[8:11], bytes((70, 80, 90)))
            self.assertEqual(rgba2[12:15], bytes((100, 110, 120)))
            copied = os.path.join(tmp, "copy.png")
            self.assertEqual(imgio.copy_texture(src, copied, remove_alpha=False), "copied")
            self.assertEqual(imgio.decode_png_rgba(copied)[2], b"".join(rows))
            stripped = os.path.join(tmp, "strip.png")
            self.assertEqual(imgio.copy_texture(src, stripped, remove_alpha=True), "stripped")
            self.assertEqual(bytes(imgio.decode_png_rgba(stripped)[2][3::4]), b"\xff" * 4)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_tga_strip_pure(self):
        import struct
        from formats import imgio
        tmp = tempfile.mkdtemp(prefix="m2v_tga_")
        try:
            # 2×1 未压缩 32-bit BGRA TGA 与 RLE 32-bit TGA
            hdr_raw = bytearray(18)
            hdr_raw[2] = 2
            hdr_raw[12:16] = struct.pack("<HH", 2, 1)
            hdr_raw[16] = 32
            pix = bytes((1, 2, 3, 0, 4, 5, 6, 128))
            src_raw = os.path.join(tmp, "raw.tga")
            dst_raw = os.path.join(tmp, "raw_rgb.tga")
            with open(src_raw, "wb") as f:
                f.write(bytes(hdr_raw) + pix)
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
                f.write(bytes(hdr_rle) + bytes((0x81, 9, 8, 7, 50)))      # RLE run=2 of (9,8,7,50)
            self.assertEqual(imgio.strip_alpha_pure(src_rle, dst_rle), "stripped")
            with open(dst_rle, "rb") as f:
                out2 = f.read()
            self.assertEqual(out2[16], 24)
            self.assertEqual(out2[18:], bytes((9, 8, 7, 9, 8, 7)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class UemodelBoneTest(unittest.TestCase):
    def test_bone_world_and_spread(self):
        from formats import uemodelio
        m = uemodelio.UEModel()
        # 根骨绕 Z 转 90°（四元数 (0,0,sin45,cos45)），子骨局部 X=+100 → 世界 Y=+100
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


class Phase1SafetyTest(unittest.TestCase):
    def test_fbx_concurrent_logs_no_stdout_mutation(self):
        """多线程同时调用 fbx2pmx.convert(log=...) 不改动 sys.stdout，日志各自隔离。"""
        import threading
        from formats import fbxout
        from tests import synth
        tmp = tempfile.mkdtemp(prefix="m2v_conc_")
        try:
            pmx = synth.build(os.path.join(tmp, "src"), "Synth", english=True)
            fbx = os.path.join(tmp, "src", "Synth.fbx")
            fbxout.export_pmx(pmx, fbx, log=lambda *a, **k: None)
            orig_stdout = sys.stdout
            seen_mutated = []
            logs = [[], []]
            barrier = threading.Barrier(2)

            def run(idx):
                sc = fbx2pmx.Scene(fbx)
                out = os.path.join(tmp, "out_%d" % idx, "m.pmx")
                barrier.wait()

                def rec(msg, tag=None):
                    if sys.stdout is not orig_stdout:
                        seen_mutated.append(idx)
                    logs[idx].append(msg)

                fbx2pmx.convert(sc, out, log=rec, threads=1)

            ts = [threading.Thread(target=run, args=(i,)) for i in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(seen_mutated, [])
            self.assertIs(sys.stdout, orig_stdout)
            self.assertTrue(any("绕序：" in m for m in logs[0]))
            self.assertTrue(any("绕序：" in m for m in logs[1]))
            self.assertEqual(len(logs[0]), len(logs[1]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(os.name == "nt", "Windows 专用")
    def test_worker_installs_longpath(self):
        """spawn 子进程只导入 parallel 并跑 _init() 时，也应自动挂载 longpath。"""
        import subprocess
        code = (
            "import sys; sys.path.insert(0, %r); "
            "from convert import parallel; parallel._init(None); "
            "from formats import longpath; print(longpath._installed)"
            % ROOT
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), "True")


class Phase2MemoryIRTest(unittest.TestCase):
    """Phase 2：批量 pmxio.write_pmx 往返、内存去 alpha、以及非 PMX → VRM 零临时盘直通一致性。"""

    def test_pmxio_write_roundtrip_all_weight_types(self):
        from formats import pmxio
        tmp = tempfile.mkdtemp(prefix="m2v_pmxrt_")
        try:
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
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_strip_alpha_bytes(self):
        from formats import imgio
        from formats import vrmio
        raw = vrmio.encode_png(2, 1, [bytes((10, 20, 30, 0, 40, 50, 60, 128))])
        out, mime = imgio.strip_alpha_bytes(raw, "image/png")
        self.assertEqual(mime, "image/png")
        w, h, rgba = imgio.decode_png_rgba_bytes(out)
        self.assertEqual((w, h), (2, 1))
        self.assertEqual(bytes(rgba[3::4]), b"\xff\xff")
        self.assertEqual(rgba[0:3], bytes((10, 20, 30)))
        self.assertEqual(rgba[4:7], bytes((40, 50, 60)))
        # JPEG 原样透传
        self.assertEqual(imgio.strip_alpha_bytes(b"\xff\xd8\xff", "image/jpeg"), (b"\xff\xd8\xff", "image/jpeg"))

    def test_fbx_memory_ir_zero_pmx_disk_and_matches_two_step(self):
        """FBX → VRM 内存直通不调用 pmxio.write_pmx / read_pmx，产物结构与「先转 PMX 再转 VRM」完全一致。"""
        from unittest import mock
        from formats import fbxout
        from convert import pipeline
        from formats import pmxio
        from formats import vrmio
        from tests import synth
        tmp = tempfile.mkdtemp(prefix="m2v_memir_")
        try:
            src_dir = os.path.join(tmp, "src")
            pmx_src = synth.build(src_dir, "Synth", english=True)
            # 把第一张贴图替换成「几乎全透的伪透明遮罩」，验证 opaque_tex 内存去 alpha 与落盘 _noalpha 结果一致
            tex_dir = os.path.join(src_dir, "tex")
            body_tex = os.path.join(tex_dir, "body.png")
            if os.path.isfile(body_tex):
                row = bytes((180, 140, 120, 0)) * 8
                with open(body_tex, "wb") as f:
                    f.write(vrmio.encode_png(8, 8, [row] * 8))
            fbx = os.path.join(src_dir, "Synth.fbx")
            fbxout.export_pmx(pmx_src, fbx, log=lambda *a, **k: None)

            # A：内存直通（断言不写也不读中间 PMX）
            out_mem = os.path.join(tmp, "mem")
            with mock.patch.object(pmxio, "write_pmx", wraps=pmxio.write_pmx) as w_pmx, \
                    mock.patch.object(pmxio, "read_pmx", wraps=pmxio.read_pmx) as r_pmx:
                vrm_mem = pipeline.convert_file(fbx, {"fbx": {"alpha": "auto"}}, out_dir=out_mem)[0]
                self.assertEqual(w_pmx.call_count, 0)
                self.assertEqual(r_pmx.call_count, 0)

            # B：先转 PMX 落盘，再转 VRM
            out_pmx = os.path.join(tmp, "pmx")
            out_disk = os.path.join(tmp, "disk")
            pmx_mid = pipeline.convert_file(fbx, {"target": "pmx", "fbx": {"alpha": "auto"}}, out_dir=out_pmx)[0]
            vrm_disk = pipeline.convert_file(pmx_mid, {}, out_dir=out_disk)[0]

            ga, _ = vrmio.read_glb(vrm_mem)
            gb, _ = vrmio.read_glb(vrm_disk)
            self.assertEqual(len(ga["nodes"]), len(gb["nodes"]))
            self.assertEqual(len(ga["meshes"]), len(gb["meshes"]))
            self.assertEqual(len(ga["images"]), len(gb["images"]))
            self.assertEqual([(m["name"], m["alphaMode"]) for m in ga["materials"]],
                             [(m["name"], m["alphaMode"]) for m in gb["materials"]])
            self.assertEqual(ga["extensions"]["VRMC_vrm"]["expressions"],
                             gb["extensions"]["VRMC_vrm"]["expressions"])
            self.assertEqual(ga["extensions"]["VRMC_vrm"]["humanoid"],
                             gb["extensions"]["VRMC_vrm"]["humanoid"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FbxReaderBinaryGuardTest(unittest.TestCase):
    def test_load_binary_rejects_non_binary_even_under_optimize(self):
        from formats import fbx_reader
        tmp = tempfile.mkdtemp(prefix="vrmify_fbx_guard_")
        try:
            p = os.path.join(tmp, "bad.fbx")
            with open(p, "wb") as f:
                f.write(b"; ASCII or corrupt header\n")
            with self.assertRaises(ValueError):
                fbx_reader._load_binary(p)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
