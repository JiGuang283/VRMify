# -*- coding: utf-8 -*-
"""管线调度、并行预算与 LPT、压缩包解压与加密、FBX 数学与内存直通测试。"""
import copy
import io
import math
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import types
import unittest
import zipfile
import zlib
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from convert import fbx2pmx, parallel, pipeline, psk2pmx, uemodel2pmx, xps2pmx
from convert.vrmconv import textures
from formats import archive, fbxout, pmxio, vrmio
from tests import _synth_formats, synth
from tests._helpers import ROOT, ConvertBase, TempDirMixin, make_encrypted_zip


def _lpt_echo(val, log=None):
    return val


class FormatOptsAndParallelTest(TempDirMixin, unittest.TestCase):
    """格式选项联动、并行内存预算、LPT 投递顺序与子进程 longpath 挂钩。"""

    def test_morphs_follow_vrm_switch(self):
        opts = pipeline.merged({"vrm": {"morphs": False}, "fbx": {"morphs": True}, "psk": {"morphs": True}})
        self.assertFalse(pipeline._fmt_opts(opts, "fbx")["morphs"])
        self.assertFalse(pipeline._fmt_opts(opts, "psk")["morphs"])
        self.assertTrue(opts["fbx"]["morphs"])
        opts["target"] = "pmx"
        self.assertTrue(pipeline._fmt_opts(opts, "fbx")["morphs"])
        self.assertEqual(pipeline._fmt_opts(opts, "uemodel"), opts["uemodel"])

    def _jobs(self, n, mem=None, free=4.0, cpu=8):
        with mock.patch.object(parallel, "free_memory_gb", return_value=free), \
                mock.patch.object(parallel, "cores", return_value=cpu), \
                mock.patch.dict(os.environ, {parallel.WORKER_ENV: ""}):
            return parallel.jobs_for(n, 0, mem)

    def test_jobs_budget(self):
        self.assertEqual(self._jobs(4), 2)
        self.assertEqual(self._jobs(4, [0.5] * 4), 4)
        self.assertEqual(self._jobs(4, [1.0] * 4), 3)
        self.assertEqual(self._jobs(4, [0.25, 1.5, 0.25, 1.5]), 2)
        self.assertEqual(self._jobs(4, [1.5] * 4, free=1.0), 1)
        self.assertEqual(self._jobs(4, [0.2] * 4, cpu=3), 2)
        self.assertEqual(self._jobs(4, [0.2] * 4, cpu=1), 1)
        self.assertEqual(self._jobs(20, [0.2] * 20, free=30, cpu=16), 8)
        self.assertEqual(self._jobs(20, [1.0] * 20, free=5, cpu=16), 4)
        self.assertEqual(self._jobs(1, [0.2]), 1)

    def test_memory_estimate(self):
        d = self.make_tempdir("vrmify_mem_")
        pmx = os.path.join(d, "a.pmx")
        with open(pmx, "wb") as f:
            f.write(b"\0" * (4 << 20))
        self.assertAlmostEqual(pipeline.memory_estimate(pmx), 0.10 + 4 * 18 / 1024)

        z = os.path.join(d, "a.zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("m/body.pmx", b"\0" * (16 << 20))
            zf.writestr("m/prop.pmx", b"\0" * 1000)
            zf.writestr("m/tex.png", b"\0" * (64 << 20))
        self.assertAlmostEqual(pipeline.memory_estimate(z), 0.10 + 16 * 18 / 1024)

        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("m/a.unitypackage", b"x")
        self.assertEqual(pipeline.memory_estimate(z), pipeline.UNKNOWN_GB)
        self.assertEqual(pipeline.memory_estimate(os.path.join(d, "x.7z")), pipeline.UNKNOWN_GB)

        big = os.path.join(d, "big.fbx")
        with open(big, "wb") as f:
            f.truncate(200 << 20)
        self.assertEqual(pipeline.memory_estimate(big), parallel.GB_PER_JOB)

    def test_lpt_dispatch_order(self):
        started = []
        tasks = [
            ("small", _lpt_echo, (1,), {}),
            ("big", _lpt_echo, (3,), {}),
            ("mid_a", _lpt_echo, (2,), {}),
            ("mid_b", _lpt_echo, (22,), {}),
        ]
        res = parallel.run(
            tasks, jobs=2, log_for=lambda k: (lambda m, t=None: None),
            start=lambda k: started.append(k),
            weights={"small": 10, "big": 1000, "mid_a": 200, "mid_b": 200},
        )
        self.assertEqual(started, ["big", "mid_a", "mid_b", "small"])
        self.assertEqual(res, {"small": (True, 1), "big": (True, 3), "mid_a": (True, 2), "mid_b": (True, 22)})

    @unittest.skipUnless(os.name == "nt", "Windows 专用")
    def test_worker_installs_longpath(self):
        code = (
            "import sys; sys.path.insert(0, %r); "
            "from convert import parallel; parallel._init(None); "
            "from formats import longpath; print(longpath._installed)"
            % ROOT
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.strip(), "True")


class FbxPipelineTest(TempDirMixin, unittest.TestCase):
    """FBX 变换数学、替换网格分组、并发日志隔离与零中间 PMX 内存直通一致性。"""

    def test_rotation_order_and_pivot(self):
        r = (30.0, 40.0, 50.0)
        m_x = fbx2pmx.m_trs([0, 0, 0], (r[0], 0, 0), [1, 1, 1])
        m_y = fbx2pmx.m_trs([0, 0, 0], (0, r[1], 0), [1, 1, 1])
        m_z = fbx2pmx.m_trs([0, 0, 0], (0, 0, r[2]), [1, 1, 1])
        want_xyz = fbx2pmx.m_mul(m_z, fbx2pmx.m_mul(m_y, m_x))
        want_zxy = fbx2pmx.m_mul(m_y, fbx2pmx.m_mul(m_x, m_z))
        for got, want in ((fbx2pmx.m_rot(r), want_xyz), (fbx2pmx.m_rot(r, 4), want_zxy)):
            for a, b in zip(got, want):
                self.assertAlmostEqual(a, b, places=9)

        class N:
            def get(self, k):
                return None

        sc = fbx2pmx.Scene.__new__(fbx2pmx.Scene)
        sc._props70 = lambda node: {"Lcl Rotation": [0.0, 0.0, 90.0], "RotationPivot": [1.0, 0.0, 0.0]}
        p = fbx2pmx.m_point(fbx2pmx.Scene._local_matrix(sc, N()), (0.0, 0.0, 0.0))
        self.assertAlmostEqual(p[0], 1.0, places=6)
        self.assertAlmostEqual(p[1], -1.0, places=6)
        self.assertTrue(math.isfinite(p[2]))

    def test_alternate_mesh_groups(self):
        rec = lambda name, nv=100, lo=(0, 0, 0), hi=(1, 1, 1): {
            "name": name, "nv": nv, "nt": nv * 2, "lo": list(lo), "hi": list(hi), "segs": [len(name)],
        }
        recs = [
            rec("Body", 500), rec("Finger_Pa"), rec("Finger_Nomal"), rec("Finger_Gu"),
            rec("Head_01_Normal", 300, (0, 2, 0), (1, 3, 1)),
            rec("Head_02_MouthOpen", 300, (0, 2, 0), (1, 3, 1)),
            rec("Glove_L", 100, (5, 0, 0), (6, 1, 1)),
        ]
        groups = fbx2pmx._alternate_groups(recs)
        got = {p["name"]: sorted(a["name"] for a in alts) for p, alts in groups}
        self.assertEqual(got, {"Finger_Nomal": ["Finger_Gu", "Finger_Pa"], "Head_01_Normal": ["Head_02_MouthOpen"]})

    def test_concurrent_logs_no_stdout_mutation(self):
        tmp = self.make_tempdir("vrmify_conc_")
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
        self.assertEqual(len(logs[0]), len(logs[1]))

    def test_memory_ir_zero_pmx_disk_and_matches_two_step(self):
        tmp = self.make_tempdir("vrmify_memir_")
        src_dir = os.path.join(tmp, "src")
        pmx_src = synth.build(src_dir, "Synth", english=True)
        body_tex = os.path.join(src_dir, "tex", "body.png")
        row = bytes((180, 140, 120, 0)) * 8
        with open(body_tex, "wb") as f:
            f.write(vrmio.encode_png(8, 8, [row] * 8))
        fbx = os.path.join(src_dir, "Synth.fbx")
        fbxout.export_pmx(pmx_src, fbx, log=lambda *a, **k: None)

        out_mem = os.path.join(tmp, "mem")
        with mock.patch.object(pmxio, "write_pmx", wraps=pmxio.write_pmx) as w_pmx, \
                mock.patch.object(pmxio, "read_pmx", wraps=pmxio.read_pmx) as r_pmx:
            vrm_mem = pipeline.convert_file(fbx, {"fbx": {"alpha": "auto"}}, out_dir=out_mem)[0]
            self.assertEqual(w_pmx.call_count, 0)
            self.assertEqual(r_pmx.call_count, 0)

        pmx_mid = pipeline.convert_file(fbx, {"target": "pmx", "fbx": {"alpha": "auto"}},
                                        out_dir=os.path.join(tmp, "pmx"))[0]
        vrm_disk = pipeline.convert_file(pmx_mid, {}, out_dir=os.path.join(tmp, "disk"))[0]

        ga, _ = vrmio.read_glb(vrm_mem)
        gb, _ = vrmio.read_glb(vrm_disk)
        self.assertEqual(len(ga["nodes"]), len(gb["nodes"]))
        self.assertEqual(len(ga["meshes"]), len(gb["meshes"]))
        self.assertEqual(len(ga["images"]), len(gb["images"]))
        self.assertEqual([(m["name"], m["alphaMode"]) for m in ga["materials"]],
                         [(m["name"], m["alphaMode"]) for m in gb["materials"]])
        self.assertEqual(ga["extensions"]["VRMC_vrm"]["expressions"], gb["extensions"]["VRMC_vrm"]["expressions"])
        self.assertEqual(ga["extensions"]["VRMC_vrm"]["humanoid"], gb["extensions"]["VRMC_vrm"]["humanoid"])

    def test_fbx_unskinned_ancestor_blendshape_merge_diffuse_psd_and_alt_mask(self):
        """Bug #7 端到端：未蒙皮网格绑最近祖先骨、跨网格同名 BlendShape 合并、DiffuseColor 优先 + .psd→.tga、替换网格 MASK。"""
        tmp = self.make_tempdir("vrmify_fbx_bug7_")
        # 在磁盘上只放 face_00.tga（不透明 TGA），FBX 引用 face_00.psd 与优先出现的 norm_tex.png
        tga_w, tga_h = 4, 4
        tga_hdr = struct.pack("<BBBHHBHHHHBB", 0, 0, 2, 0, 0, 0, 0, 0, tga_w, tga_h, 24, 0x20)
        with open(os.path.join(tmp, "face_00.tga"), "wb") as f:
            f.write(tga_hdr + bytes([200, 180, 220]) * (tga_w * tga_h))
        with open(os.path.join(tmp, "norm_tex.png"), "wb") as f:
            f.write(vrmio.encode_png(4, 4, [bytes((128, 128, 255, 255)) * 4] * 4))

        # 构造 5x5 格网（25 顶点、32 三角面 ≥20 顶点，满足 _alternate_groups 门槛）
        def grid_geo(gid, y0, x0=-0.1, z0=0.0):
            verts, pvi, uvs = [], [], []
            for iy in range(5):
                for ix in range(5):
                    verts.extend([x0 + ix * 0.05, y0 + iy * 0.05, z0])
                    uvs.extend([ix / 4.0, iy / 4.0])
            for iy in range(4):
                for ix in range(4):
                    a = iy * 5 + ix
                    b, c, d = a + 1, a + 6, a + 5
                    pvi.extend([a, b, ~c, a, c, ~d])
            return (
                '\tGeometry: %d, "Geometry::g%d", "Mesh" {\n'
                '\t\tVertices: *%d { a: %s }\n'
                '\t\tPolygonVertexIndex: *%d { a: %s }\n'
                '\t\tLayerElementUV: 0 {\n'
                '\t\t\tMappingInformationType: "ByControlPoint"\n'
                '\t\t\tReferenceInformationType: "Direct"\n'
                '\t\t\tUV: *%d { a: %s }\n'
                '\t\t}\n'
                '\t\tLayerElementMaterial: 0 {\n'
                '\t\t\tMappingInformationType: "AllSame"\n'
                '\t\t\tReferenceInformationType: "IndexToDirect"\n'
                '\t\t\tMaterials: *1 { a: 0 }\n'
                '\t\t}\n'
                '\t}\n' % (gid, gid, len(verts), ",".join(str(x) for x in verts),
                            len(pvi), ",".join(str(x) for x in pvi),
                            len(uvs), ",".join(str(x) for x in uvs))
            )

        # 完整人形骨架（单位 cm，总高 ~160）
        bones = [
            (100, "Hips", None, (0, 90, 0)),
            (101, "Spine", 100, (0, 10, 0)),
            (102, "Chest", 101, (0, 15, 0)),
            (103, "Neck", 102, (0, 15, 0)),
            (104, "Head", 103, (0, 10, 0)),
            (105, "LeftUpperArm", 102, (15, 10, 0)),
            (106, "LeftLowerArm", 105, (25, 0, 0)),
            (107, "LeftHand", 106, (25, 0, 0)),
            (108, "RightUpperArm", 102, (-15, 10, 0)),
            (109, "RightLowerArm", 108, (-25, 0, 0)),
            (110, "RightHand", 109, (-25, 0, 0)),
            (111, "LeftUpperLeg", 100, (10, -5, 0)),
            (112, "LeftLowerLeg", 111, (0, -40, 0)),
            (113, "LeftFoot", 112, (0, -40, 0)),
            (114, "RightUpperLeg", 100, (-10, -5, 0)),
            (115, "RightLowerLeg", 114, (0, -40, 0)),
            (116, "RightFoot", 115, (0, -40, 0)),
        ]
        objs = []
        conns = []
        for bid, nm, pid, tr in bones:
            objs.append(
                '\tModel: %d, "%s", "LimbNode" {\n'
                '\t\tProperties70: {\n'
                '\t\t\tP: "Lcl Translation", "Lcl Translation", "", "A",%s,%s,%s\n'
                '\t\t}\n\t}\n' % (bid, nm, tr[0], tr[1], tr[2])
            )
            conns.append('\tC: "OO",%d,%d\n' % (bid, pid or 0))

        # 三个网格：Head_01_Normal(蒙皮到Head)、Head_02_MouthOpen(同顶点数同包围盒替换网格)、Eye_Unskinned(未蒙皮且挂在Head下)
        for mid, nm, par in ((201, "Head_01_Normal", 0), (202, "Head_02_MouthOpen", 0), (203, "Eye_Unskinned", 104)):
            objs.append('\tModel: %d, "%s", "Mesh" {\n\t\tProperties70: {\n\t\t}\n\t}\n' % (mid, nm))
            conns.append('\tC: "OO",%d,%d\n' % (mid, par))
        objs.append(grid_geo(301, 140.0))
        objs.append(grid_geo(302, 140.0))
        objs.append(grid_geo(303, 0.0, x0=-0.05, z0=2.0))   # 局部坐标（挂在 Head y=140 下）
        for gid, mid in ((301, 201), (302, 202), (303, 203)):
            conns.append('\tC: "OO",%d,%d\n' % (gid, mid))

        # 材质与双贴图：NormalMap 排在前面，DiffuseColor(face_00.psd) 排在后面
        objs.append('\tMaterial: 401, "MatFace", "" {\n\t\tProperties70: {\n\t\t\tP: "DiffuseColor", "Color", "", "A",1,1,1\n\t\t}\n\t}\n')
        objs.append('\tMaterial: 402, "MatAlt", "" {\n\t\tProperties70: {\n\t\t\tP: "DiffuseColor", "Color", "", "A",1,1,1\n\t\t}\n\t}\n')
        objs.append('\tTexture: 501, "Norm", "" {\n\t\tRelativeFilename: "norm_tex.png"\n\t\tFileName: "C:/build/norm_tex.png"\n\t}\n')
        objs.append('\tTexture: 502, "Diff", "" {\n\t\tRelativeFilename: "face_00.psd"\n\t\tFileName: "C:/build/face_00.psd"\n\t}\n')
        conns.append('\tC: "OO",401,201\n\tC: "OO",402,202\n\tC: "OO",401,203\n')
        conns.append('\tC: "OP",501,401,"NormalMap"\n\tC: "OP",502,401,"DiffuseColor"\n')

        # 仅给 301 / 302 蒙皮到 Head(104)，303 故意不蒙皮
        idx25 = ",".join(str(i) for i in range(25))
        w25 = ",".join(["1"] * 25)
        for sid, cid, gid in ((601, 602, 301), (603, 604, 302)):
            objs.append('\tDeformer: %d, "Skin", "Skin" {\n\t}\n' % sid)
            objs.append('\tDeformer: %d, "Head", "Cluster" {\n'
                        '\t\tIndexes: *25 {\n\t\t\ta: %s\n\t\t}\n'
                        '\t\tWeights: *25 {\n\t\t\ta: %s\n\t\t}\n\t}\n' % (cid, idx25, w25))
            conns.append('\tC: "OO",%d,%d\n\tC: "OO",%d,%d\n\tC: "OO",104,%d\n' % (sid, gid, cid, sid, cid))

        # 301 与 303 各有一个同名 BlendShape "EYE_DEF_C"
        for bsid, chid, shid, gid in ((701, 702, 703, 301), (704, 705, 706, 303)):
            objs.append('\tDeformer: %d, "BlendShape", "BlendShape" {\n\t}\n' % bsid)
            objs.append('\tDeformer: %d, "EYE_DEF_C", "BlendShapeChannel" {\n\t}\n' % chid)
            objs.append('\tGeometry: %d, "EYE_DEF_C", "Shape" {\n'
                        '\t\tIndexes: *2 {\n\t\t\ta: 0,1\n\t\t}\n'
                        '\t\tVertices: *6 {\n\t\t\ta: 0,-0.5,0,0,-0.5,0\n\t\t}\n\t}\n' % shid)
            conns.append('\tC: "OO",%d,%d\n\tC: "OO",%d,%d\n\tC: "OO",%d,%d\n' % (bsid, gid, chid, bsid, shid, chid))

        fbx_path = os.path.join(tmp, "bug7.fbx")
        with open(fbx_path, "w", encoding="utf-8") as f:
            f.write("; FBX 7.4.0 project file\nObjects: {\n" + "".join(objs) + "}\nConnections: {\n" + "".join(conns) + "}\n")

        sc = fbx2pmx.Scene(fbx_path)
        pmx_out = os.path.join(tmp, "out", "bug7.pmx")
        fbx2pmx.convert(sc, pmx_out, verbose=False, threads=1)
        m = pmxio.read_pmx(pmx_out)
        b_names = [b["name"] for b in m["bones"]]
        head_idx = b_names.index("Head")

        # 1) 所有顶点（含未蒙皮的 Eye_Unskinned）都绑在 Head，绝不绑在 Hips(0)
        self.assertEqual({v["wbones"][0] for v in m["vertices"]}, {head_idx})

        # 2) 同名 BlendShape 合并为唯一一个 EYE_DEF_C，同时覆盖两个网格的 4 个顶点
        v_morphs = [mo for mo in m["morphs"] if mo["kind"] == 1]
        self.assertEqual([mo["name"] for mo in v_morphs], ["EYE_DEF_C"])
        self.assertEqual(len(v_morphs[0]["offsets"]), 4)

        # 3) DiffuseColor 胜过排在前面的 NormalMap，且 face_00.psd 自动回退到 face_00.tga
        self.assertEqual(len(m["textures"]), 1)
        self.assertTrue(m["textures"][0].lower().endswith("face_00.tga"), m["textures"])

        # 4) 替换网格 Head_02_MouthOpen 隐藏且生成切换表情，转 VRM 1.0 时为 MASK（非 BLEND）且过 Schema
        alt_mat = next(mt for mt in m["materials"] if mt["name"] == "MatAlt")
        self.assertEqual(alt_mat["diffuse"][3], 0.0)
        self.assertTrue(any(mo["name"] == "Head_02_MouthOpen" and mo["kind"] == 8 for mo in m["morphs"]))

        vrm_out = pipeline.convert_file(fbx_path, {"vrm": {"avatar_only": False}},
                                        out_dir=os.path.join(tmp, "vrm"))[0]
        from tools.qa import check_vrm
        from tests._helpers import validators
        errs, _, _ = check_vrm.check(vrm_out, validators())
        self.assertEqual(errs, [], errs)
        g = vrmio.read_glb(vrm_out)[0]
        mat_modes = {mt["name"]: mt["alphaMode"] for mt in g["materials"]}
        # 替换网格（显示时 alpha +1）与主网格（切换时 alpha ×0 隐藏）均走 MASK，而非 BLEND
        self.assertEqual(mat_modes["MatAlt"], "MASK")
        self.assertEqual(mat_modes["MatFace"], "MASK")


class PipelineAndArchiveTest(ConvertBase):
    """人物过滤、多格式输出隔离、压缩包并行/嵌套/编码/加密与外部解压工具错误处理。"""

    def _pack_files(self):
        src = os.path.dirname(self.pmx)
        return [
            (os.path.join(d, fn), os.path.join("包", os.path.relpath(os.path.join(d, fn), src)))
            for d, _, fs in os.walk(src) for fn in fs
        ]

    def _variant_pmx(self, name, outfit=False):
        m = pmxio.read_pmx(self.pmx)
        names = [b["name"] for b in m["bones"]]
        if outfit:
            head = {names.index("頭")}
            for i, b in enumerate(m["bones"]):
                if b["parent"] in head or names[i].startswith("髪"):
                    head.add(i)
            spine = names.index("上半身")
            for v in m["vertices"]:
                if set(v["wbones"]) & head:
                    v.update(wtype=0, wbones=[spine], wweights=[])
        for b in m["bones"]:
            b["name"] = b["name_en"] = synth.EN.get(b["name"], b["name"])
        out = os.path.join(self.tmp, "variant_src", name + ".pmx")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        pmxio.write_pmx(m, out)
        return out

    def _prop_pmx(self, folder):
        m = pmxio.new_model("剑")
        m["bones"].append({
            "name": "センター", "name_en": "center", "pos": (0, 0, 0),
            "parent": -1, "layer": 0, "flag": 0x001F, "tail": -1,
        })
        m["faces"] = synth._box(m, (0, 1, 0), 0.5, 0)
        m["materials"] = [synth._material("剣", -1, len(m["faces"]))]
        os.makedirs(folder, exist_ok=True)
        out = os.path.join(folder, "剑.pmx")
        pmxio.write_pmx(m, out)
        return out

    def test_not_an_avatar_and_avatar_only(self):
        self.assertIsNone(pipeline.not_an_avatar(self.pmx))
        self.assertIn("头部", pipeline.not_an_avatar(self._variant_pmx("Outfit", outfit=True)))
        prop = self._prop_pmx(os.path.join(self.tmp, "prop_a"))
        self.assertIn("道具", pipeline.not_an_avatar(prop))

        logs = []
        out = os.path.join(self.tmp, "prop_out")
        self.assertEqual(pipeline.convert_file(prop, {}, out_dir=out, log=lambda m, t=None: logs.append((m, t))), [])
        self.assertTrue(any(t == "warn" and "剑" in m for m, t in logs), logs)
        self.assertEqual(len(pipeline.convert_file(prop, {"vrm": {"avatar_only": False}}, out_dir=out)), 1)

        z = os.path.join(self.tmp, "with_prop.zip")
        with zipfile.ZipFile(z, "w") as zf:
            for p, arc in self._pack_files():
                zf.write(p, arc)
            zf.write(prop, "包/剑.pmx")
        stem = os.path.splitext(os.path.basename(self.pmx))[0]
        outs = pipeline.convert_file(z, {}, out_dir=os.path.join(self.tmp, "with_prop_a"))
        self.assertEqual([os.path.basename(p) for p in outs], [stem + ".vrm"])
        outs2 = pipeline.convert_file(z, {"vrm": {"avatar_only": False}}, out_dir=os.path.join(self.tmp, "with_prop_b"))
        self.assertEqual(sorted(os.path.basename(p) for p in outs2), sorted([stem + ".vrm", "剑.vrm"]))

    @unittest.skipUnless(textures.available(), "需要 Pillow")
    def test_fbx_texture_stats_reused(self):
        src = os.path.join(self.tmp, "stats_src")
        shutil.copytree(os.path.join(os.path.dirname(self.pmx), "tex"), os.path.join(src, "tex"))
        fbx = os.path.join(src, "体.fbx")
        fbxout.export_pmx(self._variant_pmx("Body"), fbx, log=lambda *a, **k: None)
        with mock.patch.object(vrmio, "png_alpha_stats", wraps=vrmio.png_alpha_stats) as stats:
            a = pipeline.convert_file(fbx, {}, out_dir=os.path.join(self.tmp, "stats_a"))[0]
        self.assertEqual(len(vrmio.read_glb(a)[0]["images"]), 2)
        self.assertEqual(stats.call_count, 0)
        load = fbx2pmx._load_alpha
        with mock.patch.object(fbx2pmx, "_load_alpha", lambda p: (load(p)[0], NotImplemented)):
            b = pipeline.convert_file(fbx, {}, out_dir=os.path.join(self.tmp, "stats_b"))[0]
        with open(a, "rb") as fa, open(b, "rb") as fb:
            self.assertEqual(fa.read(), fb.read())

    def test_fbx_and_unitypackage_outputs(self):
        fbx = os.path.join(self.tmp, "fbx_src", "体.fbx")
        os.makedirs(os.path.dirname(fbx), exist_ok=True)
        fbxout.export_pmx(self._variant_pmx("Body"), fbx, log=lambda *a, **k: None)
        out = os.path.join(self.tmp, "fbx_out")
        outs = pipeline.convert_file(fbx, {}, out_dir=out)
        self.assertEqual([os.path.basename(p) for p in outs], ["体.vrm"])
        self.assertEqual(os.listdir(out), ["体.vrm"])
        out_pmx = os.path.join(self.tmp, "fbx_out_pmx")
        outs_p = pipeline.convert_file(fbx, {"target": "pmx"}, out_dir=out_pmx)
        self.assertEqual([os.path.basename(p) for p in outs_p], ["体.pmx"])
        self.assertIn("体.pmx", os.listdir(out_pmx))

        src = os.path.join(self.tmp, "up_src")
        os.makedirs(src, exist_ok=True)
        avatar, outfit = os.path.join(src, "Avatar.fbx"), os.path.join(src, "Outfit.fbx")
        fbxout.export_pmx(self._variant_pmx("Avatar"), avatar, log=lambda *a, **k: None)
        fbxout.export_pmx(self._variant_pmx("Outfit2", outfit=True), outfit, log=lambda *a, **k: None)
        pkg = os.path.join(self.tmp, "Avatar.unitypackage")
        with tarfile.open(pkg, "w:gz") as tf:
            for k, (fn, rel) in enumerate(((avatar, "Assets/Model/Avatar.fbx"), (outfit, "Assets/Model/Outfit.fbx"))):
                guid = "%032x" % (k + 1)
                tf.add(fn, guid + "/asset")
                info = tarfile.TarInfo(guid + "/pathname")
                data = rel.encode("utf-8")
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        logs = []
        up_out = os.path.join(self.tmp, "up_out")
        up_res = pipeline.convert_file(pkg, {}, out_dir=up_out, log=lambda m, t=None: logs.append((m, t)))
        self.assertEqual([os.path.basename(p) for p in up_res], ["Avatar.vrm"])
        self.assertEqual(os.listdir(up_out), ["Avatar.vrm"])
        self.assertTrue(any("Outfit" in m and t == "warn" for m, t in logs), logs)
        self.assertFalse(any(" KB " in m for m, _ in logs))

    def test_archive_models_in_parallel(self):
        z = os.path.join(self.tmp, "two.zip")
        with zipfile.ZipFile(z, "w") as zf:
            for p, arc in self._pack_files():
                zf.write(p, arc.replace("包", "红", 1))
                zf.write(p, arc.replace("包", "蓝", 1))
        with mock.patch.object(pipeline, "SMALL_MODEL", 0):
            outs = pipeline.convert_file(z, {"jobs": 2}, out_dir=os.path.join(self.tmp, "two_out"))
        stem = os.path.splitext(os.path.basename(self.pmx))[0]
        self.assertEqual(sorted(os.path.basename(p) for p in outs), sorted([stem + ".vrm", stem + "_2.vrm"]))
        for p in outs:
            self.assertValid(p)

    def test_archive_classify_tar_nested_and_edits(self):
        for name, kind in (
            ("a.zip", "zip"), ("a.7z", "7z"), ("a.7z.001", "7z"), ("a.7z.002", None),
            ("a.rar", "rar"), ("a.part1.rar", "rar"), ("a.part02.rar", None),
            ("a.tar.gz", "tar"), ("a.TGZ", "tar"), ("a.tar.xz", "tar"), ("a.gz", None),
        ):
            self.assertEqual(pipeline.classify(name), kind, name)

        t = os.path.join(self.tmp, "pack.tar.gz")
        with tarfile.open(t, "w:gz") as tf:
            for p, arc in self._pack_files():
                tf.add(p, arc)
            tf.addfile(tarfile.TarInfo("../evil.txt"), None)
        outs = pipeline.convert_file(t, {}, out_dir=os.path.join(self.tmp, "tar_out"))
        self.assertEqual(len(outs), 1)
        self.assertValid(outs[0])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))

        z_nest = os.path.join(self.tmp, "outer.zip")
        with zipfile.ZipFile(z_nest, "w") as zf:
            zf.write(t, "model.tar.gz")
        outs_n = pipeline.convert_file(z_nest, {}, out_dir=os.path.join(self.tmp, "nested_out"))
        self.assertEqual([os.path.splitext(os.path.basename(o))[0] for o in outs_n], ["合成モデル"])

        z_ed = os.path.join(self.tmp, "pack_ed.zip")
        with zipfile.ZipFile(z_ed, "w") as zf:
            for p, arc in self._pack_files():
                zf.write(p, arc)
        opts = copy.deepcopy(pipeline.DEFAULTS)
        opts["meta"]["author"] = "someone"
        outs_ed = pipeline.convert_file(z_ed, opts, out_dir=os.path.join(self.tmp, "zip_out"),
                                        edits={"title": "zip 模型"})
        self.assertValid(outs_ed[0])
        m = vrmio.read_glb(outs_ed[0])[0]["extensions"]["VRMC_vrm"]["meta"]
        self.assertEqual((m["name"], m["authors"]), ("zip 模型", ["someone"]))

    def test_7z_via_bsdtar(self):
        tar = archive.tools()["bsdtar"]
        if not tar:
            self.skipTest("没有 bsdtar")
        src = os.path.dirname(self.pmx)
        s = os.path.join(self.tmp, "pack.7z")
        r = subprocess.run([tar, "-c", "-f", s, "--format", "7zip", "-C", os.path.dirname(src),
                            os.path.basename(src)], capture_output=True)
        if r.returncode:
            self.skipTest("bsdtar 写不了 7z：%s" % r.stderr[-200:])
        outs = pipeline.convert_file(s, {}, out_dir=os.path.join(self.tmp, "7z_out"))
        self.assertEqual(len(outs), 1)
        self.assertValid(outs[0])

    def test_external_archive_tools_errors_and_password_masking(self):
        none_tools = {"7z": None, "unrar": None, "bandizip": None, "bsdtar": None, "py7zr": False}
        with mock.patch.object(archive, "_TOOLS", none_tools):
            p_rar = os.path.join(self.tmp, "x.rar")
            with open(p_rar, "wb") as f:
                f.write(b"Rar!" + bytes([0x1A, 0x07, 0x00]))
            with self.assertRaises(RuntimeError) as cm:
                pipeline.convert_file(p_rar, {}, out_dir=os.path.join(self.tmp, "rar_out"))
            self.assertIn("7-Zip", str(cm.exception))

        # 加密标志位 ZIP
        z = os.path.join(self.tmp, "locked.zip")
        with zipfile.ZipFile(z, "w") as zf:
            zf.write(self.pmx, "m/a.pmx")
        with open(z, "rb") as f:
            data = bytearray(f.read())
        for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            data[data.find(sig) + off] |= 0x01
        with open(z, "wb") as f:
            f.write(bytes(data))
        with self.assertRaises(RuntimeError) as cm:
            pipeline.convert_file(z, {}, out_dir=os.path.join(self.tmp, "locked_out"))
        self.assertEqual(str(cm.exception), archive.PASSWORD_MSG)

        p = os.path.join(self.tmp, "locked.7z")
        with open(p, "wb") as f:
            f.write(b"7z\xbc\xaf\x27\x1c")
        bz_tar = {"7z": None, "unrar": None, "bandizip": "bz.exe", "bsdtar": "tar.exe", "py7zr": False}
        with mock.patch.object(archive, "_TOOLS", bz_tar):
            for outs, is_pw in (
                (["ERROR: Password required", "tar.exe: The archive header is encrypted"], True),
                (["ERROR: Unexpected end of archive", "tar.exe: Truncated input file"], False),
            ):
                with mock.patch.object(archive, "_run", side_effect=[(False, o) for o in outs]):
                    with self.assertRaises(RuntimeError) as cm:
                        archive.extract(p, os.path.join(self.tmp, "x7"))
                self.assertEqual(str(cm.exception) == archive.PASSWORD_MSG, is_pw, str(cm.exception))

            named = os.path.join(self.tmp, "角色_无密码_password.7z")
            with open(named, "wb") as f:
                f.write(b"7z\xbc\xaf\x27\x1c")
            with mock.patch.object(archive, "_run", side_effect=[
                (False, "ERROR: %s : Unexpected end of archive" % named),
                (False, "tar.exe: Failed to open '%s'" % os.path.basename(named)),
            ]):
                with self.assertRaises(RuntimeError) as cm:
                    archive.extract(named, os.path.join(self.tmp, "x7_fp"))
            self.assertNotEqual(str(cm.exception), archive.PASSWORD_MSG)

            pw_named = os.path.join(self.tmp, "password.7z")
            with open(pw_named, "wb") as f:
                f.write(b"7z\xbc\xaf\x27\x1c")
            with mock.patch.object(archive, "_run", side_effect=[
                (False, "ERROR: %s : Wrong password" % pw_named),
                (False, "tar.exe: truncated"),
            ]):
                with self.assertRaises(RuntimeError) as cm:
                    archive.extract(pw_named, os.path.join(self.tmp, "x7_tp"))
            self.assertEqual(str(cm.exception), archive.PASSWORD_MSG)

            fake_proc = types.SimpleNamespace(returncode=2, stdout=b"", stderr="错误：密码错误".encode("gbk"))
            with mock.patch.object(archive.subprocess, "run", return_value=fake_proc), \
                    mock.patch.object(archive.locale, "getpreferredencoding", return_value="gbk"):
                ok, msg = archive._run(["7z", "x", p])
            self.assertFalse(ok)
            self.assertIn("密码错误", msg)
            with mock.patch.object(archive, "_run", side_effect=[(False, msg), (False, "failed")]):
                with self.assertRaises(archive.PasswordError) as cm:
                    archive.extract(p, os.path.join(self.tmp, "x7_gbk"))
            self.assertEqual(str(cm.exception), archive.PASSWORD_MSG)
            self.assertFalse(cm.exception.wrong)

        seen_cmds = []

        def fake_run(cmd, timeout=1800):
            seen_cmds.append(cmd)
            return False, "ERROR: Wrong password -pmySecretPW"

        with mock.patch.object(archive, "_TOOLS", {"7z": "7z.exe", "unrar": None, "bandizip": "bz.exe", "bsdtar": "tar.exe", "py7zr": False}):
            with mock.patch.object(archive, "_run", side_effect=fake_run):
                with self.assertRaises(archive.PasswordError) as cm:
                    archive.extract(p, os.path.join(self.tmp, "x7_pw"), password="mySecretPW")
            self.assertTrue(cm.exception.wrong)
            self.assertEqual(str(cm.exception), archive.PASSWORD_WRONG_MSG)
            self.assertEqual([c[0] for c in seen_cmds], ["7z.exe", "bz.exe"])
            self.assertIn("-pmySecretPW", seen_cmds[0])
            self.assertIn("-p:mySecretPW", seen_cmds[1])

            with mock.patch.object(archive, "_run", return_value=(False, "fatal with mySecretPW inside")):
                with self.assertRaises(RuntimeError) as cm:
                    archive.extract(p, os.path.join(self.tmp, "x7_mask"), password="mySecretPW")
            self.assertNotIn("mySecretPW", str(cm.exception))
            self.assertIn("***", str(cm.exception))

        with mock.patch.object(archive, "_TOOLS", {"7z": None, "unrar": None, "bandizip": None, "bsdtar": "tar.exe", "py7zr": False}):
            with self.assertRaises(RuntimeError) as cm:
                archive.extract(p, os.path.join(self.tmp, "x7_notool"), password="abc")
            self.assertNotIsInstance(cm.exception, archive.PasswordError)
            self.assertIn("7-Zip", str(cm.exception))

    def test_avatarless_unitypackage_and_corrupt_textures_resilience(self):
        """Bug #10：无人物骨架的 .unitypackage 在只转换人物下正常跳过；损坏 PNG/BMP/TGA 贴图不崩溃。"""
        # 1) 仅含道具 FBX 的 .unitypackage（没有人形骨骼）
        prop_dir = os.path.join(self.tmp, "prop_upkg")
        prop_pmx = self._prop_pmx(prop_dir)
        prop_fbx = os.path.join(prop_dir, "sword.fbx")
        fbxout.export_pmx(prop_pmx, prop_fbx, log=lambda *a, **k: None)
        pkg = os.path.join(self.tmp, "prop_only.unitypackage")
        with tarfile.open(pkg, "w:gz") as tf:
            guid = "%032x" % 7
            tf.add(prop_fbx, guid + "/asset")
            info = tarfile.TarInfo(guid + "/pathname")
            data = b"Assets/Props/sword.fbx"
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        logs_up = []
        outs_up = pipeline.convert_file(pkg, {"vrm": {"avatar_only": True}},
                                        out_dir=os.path.join(self.tmp, "upkg_out"),
                                        log=lambda m, t=None: logs_up.append((t, m)))
        self.assertEqual(outs_up, [])
        self.assertTrue(any("跳过" in m for _, m in logs_up), logs_up)

        # 2) 引用损坏 PNG / BMP / TGA 贴图的 PMX：告警跳过损坏贴图但仍正常生成合法 VRM
        bad_dir = os.path.join(self.tmp, "bad_tex")
        src = synth.build(bad_dir, "坏贴图")
        m = pmxio.read_pmx(src)
        for fn, blob in (("bad.png", b"\x89PNG\r\n\x1a\nCORRUPT"), ("bad.bmp", b"BM\x00\x00"), ("bad.tga", b"\x00" * 5)):
            with open(os.path.join(bad_dir, fn), "wb") as f:
                f.write(blob)
        m["textures"] = ["bad.png", "bad.bmp", "bad.tga"]
        for i, mat in enumerate(m["materials"]):
            mat["tex"] = i % 3
        bad_pmx = os.path.join(bad_dir, "bad_tex.pmx")
        pmxio.write_pmx(m, bad_pmx)
        logs_tex = []
        out_vrm = pipeline.convert_file(bad_pmx, {}, out_dir=os.path.join(self.tmp, "bad_tex_out"),
                                        log=lambda msg, t=None: logs_tex.append((t, msg)))[0]
        self.assertValid(out_vrm)
        self.assertTrue(any(t == "warn" and "贴图" in msg for t, msg in logs_tex), logs_tex)


class PskUemodelXpsEndToEndTest(ConvertBase):
    """Bug #8：PSK/PSKX、UEModel（含对齐参考与压缩）、XPS 从合成二进制到 VRM 1.0/PMX 端到端全链路。"""

    def test_psk_and_pskx_to_pmx_and_vrm(self):
        # 1) 有贴图 .psk 直通转 VRM 1.0（验证自动物理、表情与贴图）
        psk_dir = os.path.join(self.tmp, "psk_in")
        psk = _synth_formats.write_psk(os.path.join(psk_dir, "hero.psk"), with_texture=True, face32=False)
        vrm_out = pipeline.convert_file(psk, {}, out_dir=os.path.join(self.tmp, "psk_vrm"))[0]
        s = self.assertValid(vrm_out)
        self.assertGreaterEqual(s["springs"], 1)
        g = vrmio.read_glb(vrm_out)[0]
        self.assertIn("blink", g["extensions"]["VRMC_vrm"]["expressions"]["preset"])
        self.assertGreaterEqual(len(g.get("images", [])), 1)

        # 2) 无贴图 .pskx（FACE3200 + 外层 ACTRHEAD）输出到尚不存在的目录，自动建目录不报 FileNotFoundError
        pskx = _synth_formats.write_psk(os.path.join(self.tmp, "pskx_notex", "hero.pskx"),
                                        with_texture=False, face32=True, extra_header=True)
        new_pmx = os.path.join(self.tmp, "psk_brand_new_dir", "sub", "hero.pmx")
        st = psk2pmx.convert(pskx, new_pmx, log=lambda *a, **k: None)
        self.assertTrue(os.path.isfile(new_pmx))
        self.assertGreater(st["tris"], 0)
        m = pmxio.read_pmx(new_pmx)
        self.assertIn("頭", [b["name"] for b in m["bones"]])
        self.assertEqual(m["materials"][0]["toon_flag"], 0)
        self.assertEqual(m["materials"][0]["toon"], -1)

    def test_uemodel_to_pmx_vrm_and_align_ref(self):
        ue_dir = os.path.join(self.tmp, "ue_in")
        full = _synth_formats.write_uemodel(os.path.join(ue_dir, "full.uemodel"), version=10, with_texture=True)
        vrm_out = pipeline.convert_file(full, {}, out_dir=os.path.join(self.tmp, "ue_vrm"))[0]
        s = self.assertValid(vrm_out)
        self.assertGreaterEqual(s["springs"], 1)
        g = vrmio.read_glb(vrm_out)[0]
        self.assertGreaterEqual(len(g.get("images", [])), 1)

        # 压缩体（优先 ZSTD，未装时测 GZIP）直通 VRM
        comp_kind = "ZSTD"
        try:
            import zstandard  # noqa: F401
        except ImportError:
            comp_kind = "GZIP"
        comp_ue = _synth_formats.write_uemodel(os.path.join(self.tmp, "ue_comp", "c.uemodel"),
                                               version=10, compress=comp_kind, with_texture=False)
        vrm_c = pipeline.convert_file(comp_ue, {}, out_dir=os.path.join(self.tmp, "ue_comp_vrm"))[0]
        self.assertValid(vrm_c)

        # 部件模型按整身参考对齐（align_to），同时验证无贴图新目录创建
        part = _synth_formats.write_uemodel(os.path.join(self.tmp, "ue_part", "head_part.uemodel"),
                                            version=9, part_only=True, with_texture=False)
        part_pmx = os.path.join(self.tmp, "ue_part_out", "head_part.pmx")
        uemodel2pmx.convert(part, part_pmx, scale_mode="auto", align_to=full, log=lambda *a, **k: None)
        self.assertTrue(os.path.isfile(part_pmx))
        m_part = pmxio.read_pmx(part_pmx)
        # 对齐到整身（身高 ~20 PMX 单位）后，头顶高度应在 ~16-21 区间，而不是落到地面 0-3
        max_y = max(v["pos"][1] for v in m_part["vertices"])
        self.assertGreater(max_y, 12.0)

    def test_xps_generic2_and_legacy_to_pmx_and_vrm(self):
        xps_dir = os.path.join(self.tmp, "xps_in")
        xps_p = _synth_formats.write_xps(os.path.join(xps_dir, "hero.xps"), legacy=False, with_texture=True)
        vrm_out = pipeline.convert_file(xps_p, {}, out_dir=os.path.join(self.tmp, "xps_vrm"))[0]
        s = self.assertValid(vrm_out)
        self.assertGreaterEqual(s["springs"], 1)
        g = vrmio.read_glb(vrm_out)[0]
        self.assertGreaterEqual(len(g.get("images", [])), 1)

        # 旧版 XNALara（无贴图）导出 PMX 到新建目录，且 unused 骨归入 unused 表示枠
        old_p = _synth_formats.write_xps(os.path.join(self.tmp, "xps_old", "old.xps"),
                                         legacy=True, with_texture=False)
        out_pmx = os.path.join(self.tmp, "xps_new_dir", "old.pmx")
        xps2pmx.convert(old_p, out_pmx, hide_unused=True, log=lambda *a, **k: None)
        self.assertTrue(os.path.isfile(out_pmx))
        m = pmxio.read_pmx(out_pmx)
        self.assertIn("頭", [b["name"] for b in m["bones"]])
        self.assertTrue(any(fr["name"].lower() == "unused" for fr in m["frames"]))

    def test_encrypted_zip_decrypt_and_aes_fallback(self):
        with open(self.pmx, "rb") as f:
            pmx_bytes = f.read()
        z = os.path.join(self.tmp, "enc_real.zip")
        make_encrypted_zip(z, {"m/a.pmx": pmx_bytes}, "vrm123")

        with self.assertRaises(archive.PasswordError) as cm:
            pipeline.convert_file(z, {}, out_dir=os.path.join(self.tmp, "enc_none"))
        self.assertFalse(cm.exception.wrong)

        with self.assertRaises(archive.PasswordError) as cm:
            pipeline.convert_file(z, {}, out_dir=os.path.join(self.tmp, "enc_bad"), password="wrong")
        self.assertTrue(cm.exception.wrong)

        outs = pipeline.convert_file(z, {}, out_dir=os.path.join(self.tmp, "enc_ok"), password="vrm123")
        self.assertEqual(len(outs), 1)
        self.assertTrue(outs[0].endswith(".vrm") and os.path.isfile(outs[0]))

        calls = []

        def fake_ext(path, dest, log=None, password=None, allow_zip=False):
            calls.append((path, password, allow_zip))
            os.makedirs(dest, exist_ok=True)
            with open(os.path.join(dest, "a.pmx"), "wb") as f:
                f.write(pmx_bytes)
            return 1

        with mock.patch.object(zipfile.ZipFile, "open", side_effect=NotImplementedError("AES")), \
                mock.patch.object(archive, "extract", side_effect=fake_ext):
            n = pipeline.extract_zip(z, os.path.join(self.tmp, "enc_aes"), password="aes_pw")
        self.assertEqual(n, 1)
        self.assertEqual(calls, [(z, "aes_pw", True)])

    def test_zip_unicode_path_extra_0x7075(self):
        z = os.path.join(self.tmp, "u7075.zip")
        entries = [
            ("模型/莱亚_祈星.txt", "模型/莱亚_祈星.txt".encode("gbk"), b"hello"),
            ("café/测试.txt", "cafe/测试.txt".encode("gbk"), b"world"),
            ("普通/legacy_旧包.txt", "普通/legacy_旧包.txt".encode("gbk"), b"old"),
        ]
        local_parts, cd_parts = [], []
        offset = 0
        for idx, (u_name, raw_name, payload) in enumerate(entries):
            crc = zlib.crc32(payload) & 0xFFFFFFFF
            extra = b""
            if idx < 2:
                u_bytes = u_name.encode("utf-8")
                body = struct.pack("<BL", 1, zlib.crc32(raw_name) & 0xFFFFFFFF) + u_bytes
                extra = struct.pack("<HH", 0x7075, len(body)) + body
            lfh = struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, 0, 0, 0,
                              crc, len(payload), len(payload), len(raw_name), len(extra)) + raw_name + extra
            local_parts.append(lfh + payload)
            cdh = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, 0, 0, 0,
                              crc, len(payload), len(payload), len(raw_name), len(extra), 0, 0, 0, 0, offset) + raw_name + extra
            cd_parts.append(cdh)
            offset += len(lfh) + len(payload)
        cd = b"".join(cd_parts)
        eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries), len(cd), offset, 0)
        with open(z, "wb") as f:
            f.write(b"".join(local_parts) + cd + eocd)

        with zipfile.ZipFile(z) as zf:
            names = [cands[0] for _, cands in pipeline.zip_members(zf)]
        self.assertEqual(names, ["模型/莱亚_祈星.txt", "café/测试.txt", "普通/legacy_旧包.txt"])

        dest = os.path.join(self.tmp, "u7075_out")
        self.assertEqual(pipeline.extract_zip(z, dest), 3)
        for rel in ("模型/莱亚_祈星.txt", "café/测试.txt", "普通/legacy_旧包.txt"):
            self.assertTrue(os.path.isfile(os.path.join(dest, *rel.split("/"))), rel)

    def test_zip_cp932_backslash_trailing_byte_0x5c(self):
        """E8：CP932 尾字节为 0x5C（如 表 / ソ / 能）时通过 orig_filename 还原原始字节，不被 \\→/ 破坏。"""
        z = os.path.join(self.tmp, "cp932_5c.zip")
        entries = [
            (r"表情\表.pmx".encode("cp932"), b"pmx1"),
            ("ソ.txt".encode("cp932"), b"txt1"),
            ("能力/能.txt".encode("cp932"), b"txt2"),
        ]
        # 确认测试样本确实包含 0x5C 尾字节
        self.assertIn(0x5C, "表".encode("cp932"))
        self.assertIn(0x5C, "ソ".encode("cp932"))
        local_parts, cd_parts = [], []
        offset = 0
        for raw_name, payload in entries:
            crc = zlib.crc32(payload) & 0xFFFFFFFF
            lfh = struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, 0, 0, 0,
                              crc, len(payload), len(payload), len(raw_name), 0) + raw_name
            local_parts.append(lfh + payload)
            cdh = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, 0, 0, 0,
                              crc, len(payload), len(payload), len(raw_name), 0, 0, 0, 0, 0, offset) + raw_name
            cd_parts.append(cdh)
            offset += len(lfh) + len(payload)
        cd = b"".join(cd_parts)
        eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries), len(cd), offset, 0)
        with open(z, "wb") as f:
            f.write(b"".join(local_parts) + cd + eocd)

        with zipfile.ZipFile(z) as zf:
            names = [cands[0] for _, cands in pipeline.zip_members(zf)]
        self.assertEqual(names, ["表情/表.pmx", "ソ.txt", "能力/能.txt"])

        dest = os.path.join(self.tmp, "cp932_5c_out")
        self.assertEqual(pipeline.extract_zip(z, dest), 3)
        for rel in ("表情/表.pmx", "ソ.txt", "能力/能.txt"):
            self.assertTrue(os.path.isfile(os.path.join(dest, *rel.split("/"))), rel)


if __name__ == "__main__":
    unittest.main()
