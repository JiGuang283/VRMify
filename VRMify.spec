# -*- mode: python ; coding: utf-8 -*-
# 图形界面（ui/app.py）的 PyInstaller 打包配置：
#
#     pyinstaller VRMify.spec        → dist/VRMify/VRMify.exe
#
# 打包环境里要装 pywebview（原生窗口 + 拖放）和 Pillow（贴图瘦身），见 requirements.txt；
# 没装的话 exe 会退回系统浏览器 / 不能瘦身贴图。settings.json、edits.json 写在 exe 旁边
# （那里写不了时改到 %APPDATA%\VRMify）。发布用的 zip 由 tools/build_release.py 生成。
import importlib.util
import os
import re
import sys
import sysconfig

is_win = sys.platform.startswith('win')
is_mac = sys.platform == 'darwin'
is_linux = sys.platform.startswith('linux')
app_name = 'VRMify'
icon_file = 'ui/icon.ico' if is_win else ('ui/icon.icns' if is_mac else None)      # 由 tools/make_icon.py 生成

# Windows 目标架构（与 ui/app.py 一致），用于剔除 pywebview / clr_loader 附带的异架构 DLL
_win_plat = sysconfig.get_platform() if is_win else ''
_wv2_arch = {'win-amd64': 'win-x64', 'win-arm64': 'win-arm64'}.get(_win_plat, 'win-x86')
_clr_arch = {'win-amd64': 'amd64', 'win-arm64': 'arm64'}.get(_win_plat, 'x86')

# ---- 打包瘦身排除表（不削减转换/预览功能，禁用 UPX 防杀软误报）
_pil_excludes = [
    # 未使用的大型二进制扩展（AV1 编解码、FreeType/HarfBuzz 字体渲染、LittleCMS 等）
    'PIL._avif', 'PIL._imagingft', 'PIL._imagingcms', 'PIL._imagingtk',
    'PIL._imagingmath', 'PIL._imagingmorph',
    'PIL.ImageCms', 'PIL.ImageTk', 'PIL.ImageMath', 'PIL.ImageMorph',
    'PIL.ImageQt', 'PIL.ImageGrab', 'PIL.ImageShow', 'PIL.ImageWin',
    'PIL.ImageFilter', 'PIL.ImageDraw2', 'PIL.PdfParser',
    # 仅保留业务实际支持的 10 种格式插件（Png/Jpeg/Bmp/Tga/Dds/Gif/Tiff/WebP/Psd/Ico）
    'PIL.AvifImagePlugin', 'PIL.BlpImagePlugin', 'PIL.BufrStubImagePlugin',
    'PIL.CurImagePlugin', 'PIL.DcxImagePlugin', 'PIL.EpsImagePlugin',
    'PIL.FitsImagePlugin', 'PIL.FliImagePlugin', 'PIL.FpxImagePlugin',
    'PIL.FtexImagePlugin', 'PIL.GbrImagePlugin', 'PIL.GribStubImagePlugin',
    'PIL.Hdf5StubImagePlugin', 'PIL.IcnsImagePlugin', 'PIL.ImImagePlugin',
    'PIL.ImtImagePlugin', 'PIL.IptcImagePlugin', 'PIL.Jpeg2KImagePlugin',
    'PIL.McIdasImagePlugin', 'PIL.MicImagePlugin', 'PIL.MpegImagePlugin',
    'PIL.MpoImagePlugin', 'PIL.MspImagePlugin', 'PIL.PalmImagePlugin',
    'PIL.PcdImagePlugin', 'PIL.PcxImagePlugin', 'PIL.PdfImagePlugin',
    'PIL.PixarImagePlugin', 'PIL.PpmImagePlugin', 'PIL.QoiImagePlugin',
    'PIL.SgiImagePlugin', 'PIL.SpiderImagePlugin', 'PIL.SunImagePlugin',
    'PIL.WmfImagePlugin', 'PIL.XVThumbImagePlugin', 'PIL.XbmImagePlugin',
    'PIL.XpmImagePlugin',
]
_common_excludes = [
    # 浏览器兜底对话框已改用三端原生实现，不再依赖 Tcl/Tk
    'tkinter', '_tkinter', 'tcl', 'tk',
    # clr_loader 仅用 cffi ABI 模式（必须保留 cffi/_cffi_backend/pycparser），切断 C 编译链
    'setuptools', 'distutils', 'pkg_resources', 'packaging', 'wheel',
    'cffi.recompiler', 'cffi.verifier', 'cffi.ffiplatform',
    'cffi.setuptools_ext', 'cffi._shimmed_dist_utils',
    # 文档 / 测试 / 交互开发工具
    'pydoc', 'pydoc_data', 'doctest', 'unittest', 'pdb', 'bdb',
    'lib2to3', 'ensurepip', 'venv', 'pip', 'idlelib', 'turtle', 'turtledemo',
    # 运行期未使用的标准库（ui/server.py 仅用 http.server 与 urllib.parse）
    'asyncio', '_asyncio', '_overlapped',
    'xml', 'xmlrpc', 'pyexpat', '_elementtree',
    'urllib.request', 'http.cookiejar', 'ftplib', 'imaplib', 'poplib',
    'smtplib', 'telnetlib', 'nntplib', '_pydecimal',
]
_platform_excludes = (
    ['webview.platforms.cocoa', 'webview.platforms.gtk', 'webview.platforms.qt',
     'webview.platforms.android', 'webview.platforms.mshtml', 'webview.platforms.cef']
    if is_win else
    ['webview.platforms.winforms', 'webview.platforms.edgechromium', 'webview.platforms.mshtml',
     'webview.platforms.gtk', 'webview.platforms.qt', 'webview.platforms.android', 'webview.platforms.cef']
    if is_mac else
    # Linux 浏览器版无 pywebview，且仅本地 HTTP；存在内置 _md5/_sha256 时一并零副作用剔除 OpenSSL
    ['webview', 'ssl', '_ssl'] + (
        ['_hashlib']
        if importlib.util.find_spec('_md5')
        and (importlib.util.find_spec('_sha256') or importlib.util.find_spec('_sha2'))
        else []
    )
)

# ---- 版本号：唯一来源是 ui/version.py，写进 exe 的「属性 → 详细信息」
with open(os.path.join('ui', 'version.py'), encoding='utf-8') as _f:
    app_version = re.search(r'__version__\s*=\s*["\']([^"\']+)', _f.read()).group(1)
_v = tuple((int(x) for x in (re.findall(r'\d+', app_version) + ['0'] * 4)[:4]))
version_file = None
if is_win:
    version_file = os.path.join(workpath, 'version_info.txt')
    os.makedirs(workpath, exist_ok=True)
    with open(version_file, 'w', encoding='utf-8') as _f:
        _f.write("""VSVersionInfo(
  ffi=FixedFileInfo(filevers=%(v)r, prodvers=%(v)r, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'VRMify'),
      StringStruct('FileVersion', '%(s)s'),
      StringStruct('InternalName', 'VRMify'),
      StringStruct('OriginalFilename', 'VRMify.exe'),
      StringStruct('ProductName', 'VRMify'),
      StringStruct('ProductVersion', '%(s)s'),
      StringStruct('LegalCopyright', 'GPL-3.0')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""" % {'v': _v, 's': app_version})

a = Analysis(
    ['ui/app.py'],
    pathex=['.'],
    binaries=[],
    # 界面页面、预览组件和内置转换规则；打包后在 _MEIPASS 下按同样的相对路径找
    datas=[('ui/web', 'ui/web'), ('ui/viewer', 'ui/viewer'), ('convert/rules/default.json', 'convert/rules')],
    hiddenimports=[
        # 按需延迟 import 的格式转换器与可选解压库
        'convert.fbx2pmx', 'convert.uemodel2pmx', 'convert.psk2pmx', 'convert.xps2pmx',
        'convert.pmx2vrm', 'convert.vrm_edit',
        'formats.uemodelio', 'formats.unitypackage_unpack',
        'zstandard',
    ] + (['webview.platforms.cocoa'] if is_mac else []),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_pil_excludes + _common_excludes + _platform_excludes,
    noarchive=False,
    optimize=2,
)

# ---- 过滤第三方 hook 直接收集的冗余二进制与数据文件
_drop_pil_bins = (
    'pil/_avif', 'pil/_imagingft', 'pil/_imagingcms',
    'pil/_imagingtk', 'pil/_imagingmath', 'pil/_imagingmorph',
)


def _keep_bundled_item(entry):
    norm = entry[0].replace('\\', '/').lower()
    base = os.path.basename(norm)
    if norm.startswith(_drop_pil_bins):
        return False
    if base in ('pywebview-android.jar', 'python.runtime.xml'):
        return False
    if is_win:
        # Windows 10/11 原生内置 UCRT，剔除 Windows Kits 误收集的转发 DLL（保留 vcruntime140*.dll）
        if base == 'ucrtbase.dll' or base.startswith('api-ms-win-'):
            return False
        # 强制使用 Edge WebView2，不需要遗留 IE/MSHTML 互操作 DLL
        if base in ('webbrowserinterop.x86.dll', 'webbrowserinterop.x64.dll'):
            return False
        if norm.startswith('webview/lib/runtimes/') and not norm.startswith(f'webview/lib/runtimes/{_wv2_arch}/'):
            return False
        if norm.startswith('clr_loader/ffi/dlls/') and not norm.startswith(f'clr_loader/ffi/dlls/{_clr_arch}/'):
            return False
    return True


a.binaries[:] = [item for item in a.binaries if _keep_bundled_item(item)]
a.datas[:] = [item for item in a.datas if _keep_bundled_item(item)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_name,
    icon=icon_file,
    version=version_file,
    debug=False,
    bootloader_ignore_signals=False,
    strip=is_linux,
    upx=False,
    console=not (is_win or is_mac),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=is_linux,
    upx=False,
    name=app_name,
)
if is_mac:
    app = BUNDLE(
        coll,
        name=f'{app_name}.app',
        icon=icon_file,
        bundle_identifier='com.vrmify.app',
        info_plist={
            'CFBundleShortVersionString': app_version,
            'CFBundleVersion': app_version,
            'NSHighResolutionCapable': True,
            'LSMinimumSystemVersion': '12.0',
        },
    )
