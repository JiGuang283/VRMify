# -*- coding: utf-8 -*-
"""打包发布包（Windows: .zip / macOS: 含 .app 的 .zip / Linux: .tar.gz）。本地和 GitHub Actions 用同一个脚本。

    python tools/build_release.py                        → dist/VRMify-v1.0.8-win64.zip（或对应平台包）
    python tools/build_release.py --expect-version v1.0.8   tag 和 ui/version.py 不一致时报错退出

步骤：PyInstaller 按 VRMify.spec 打包 → 附上 LICENSE、README → 按平台归档（保留 macOS 软链与 Linux 可执行位）。
需要 requirements-dev.txt 里的包（Linux 浏览器版可不装 pywebview）。
"""
import argparse
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from ui.version import __version__  # noqa: E402

APP = "VRMify"
# 随程序一起发的文档：GPL-3.0 要求附上许可证；README 里有用法和源码出处
DOCS = ["LICENSE", "README_SC.md", "README.md"]


def _platform_tag():
    m = platform.machine().lower()
    arch = "arm64" if m in ("arm64", "aarch64") else ("x64" if m in ("x86_64", "amd64") else m)
    if sys.platform.startswith("win"):
        return "win64" if arch == "x64" else ("win-%s" % arch)
    if sys.platform == "darwin":
        return "macos-%s" % arch
    if sys.platform.startswith("linux"):
        return "linux-%s" % arch
    return "%s-%s" % (sys.platform, arch)


def _pack_win(app_dir, out):
    for fn in DOCS:
        shutil.copy2(os.path.join(ROOT, fn), os.path.join(app_dir, fn))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for d, _, fs in os.walk(app_dir):
            for fn in fs:
                p = os.path.join(d, fn)
                zf.write(p, os.path.join(APP, os.path.relpath(p, app_dir)))


def _pack_macos(bundle, out):
    """ad-hoc 签名 VRMify.app，再用系统 ditto 打包（完整保留 .framework / .dylib 符号链接和资源叉）。"""
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", bundle], check=True)
    stage = tempfile.mkdtemp(prefix="vrmify_mac_stage_")
    try:
        top = os.path.join(stage, APP)
        os.makedirs(top)
        subprocess.run(["ditto", bundle, os.path.join(top, os.path.basename(bundle))], check=True)
        for fn in DOCS:
            shutil.copy2(os.path.join(ROOT, fn), os.path.join(top, fn))
        subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", top, out], check=True)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _pack_linux(app_dir, out):
    for fn in DOCS:
        shutil.copy2(os.path.join(ROOT, fn), os.path.join(app_dir, fn))
    with tarfile.open(out, "w:gz") as tf:
        tf.add(app_dir, arcname=APP)


def main(argv=None):
    ap = argparse.ArgumentParser(description="打包发布包")
    ap.add_argument("--expect-version", default="", help="tag（如 v0.1.0），必须和 ui/version.py 一致")
    ap.add_argument("--dist", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--work", default=os.path.join(ROOT, "build"))
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    want = a.expect_version.lstrip("vV")
    if want and want != __version__:
        print("版本号不一致：tag 是 %s，ui/version.py 里是 %s（先改 version.py 再打 tag）"
              % (a.expect_version, __version__))
        return 1

    subprocess.run([sys.executable, "-m", "PyInstaller", os.path.join(ROOT, "VRMify.spec"),
                    "--noconfirm", "--clean", "--distpath", a.dist, "--workpath", a.work],
                   cwd=ROOT, check=True)

    tag = _platform_tag()
    ext = ".tar.gz" if sys.platform.startswith("linux") else ".zip"
    out = os.path.join(a.dist, "%s-v%s-%s%s" % (APP, __version__, tag, ext))
    if os.path.exists(out):
        os.remove(out)
    if sys.platform == "darwin":
        bundle = os.path.join(a.dist, APP + ".app")
        if not os.path.isdir(bundle):
            print("未找到 macOS 应用包：%s" % bundle)
            return 1
        _pack_macos(bundle, out)
    elif sys.platform.startswith("linux"):
        _pack_linux(os.path.join(a.dist, APP), out)
    else:
        _pack_win(os.path.join(a.dist, APP), out)

    print("已生成 %s（%.1f MB）" % (out, os.path.getsize(out) / 1048576.0))
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:                                   # 给 Actions 后面的步骤用
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write("archive=%s\nzip=%s\nversion=%s\n" % (out, out, __version__))
    return 0


if __name__ == "__main__":
    sys.exit(main())
