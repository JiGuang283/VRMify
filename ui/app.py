# -*- coding: utf-8 -*-
"""VRMify 图形界面入口。

    python ui/app.py [文件或文件夹 ...] [--browser] [--port N]

装了 pywebview 时开一个原生窗口（Windows 用系统自带的 WebView2，支持把文件直接拖进窗口）；
没装、加 --browser、或者系统缺 WebView2 / 窗口打不开时用系统浏览器打开，页面关掉一分钟后自动退出。
用了哪种、为什么，写在数据文件夹的 startup.log 里；退到浏览器时页面顶上也会显示原因。
界面本身在 ui/web/，后端和接口在 ui/server.py。
"""
import argparse
import json
import os
import sys
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
if __name__ == "__main__" and not getattr(sys, "frozen", False):
    _root = os.path.dirname(HERE)
    if _root not in sys.path:
        sys.path.insert(0, _root)


def _init_stdio():
    """确保 stdout / stderr 总是支持 UTF-8（不会因 cp1252 崩溃）。

    Windows 打包为 console=False 时 sys.stdout / sys.stderr 初始为 None；
    pywebview 导入其 http 模块时若见到 sys.stdout is None 会改为 open(os.devnull, 'w')
    （默认系统代码页，英文 Windows 上即 cp1252 严格模式），后续退回浏览器打印中文提示时
    即触发 UnicodeEncodeError。提前绑定 UTF-8 的 devnull 可阻止覆盖并保证输出安全。
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8", errors="replace"))
            except OSError:
                pass
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def _safe_print(msg):
    """安全输出控制台提示：绝不因编码或管道异常阻断程序启动。"""
    stream = sys.stdout
    if stream is None:
        return
    try:
        print(msg, flush=True)
    except Exception:  # noqa: BLE001
        try:
            enc = getattr(stream, "encoding", None) or "ascii"
            stream.write(msg.encode(enc, "replace").decode(enc, "replace") + "\n")
            stream.flush()
        except Exception:  # noqa: BLE001
            pass


_MODEL_FILE_GLOB = (
    "*.pmx;*.vrm;*.zip;*.7z;*.rar;*.tar;*.tgz;*.gz;*.bz2;*.xz;"
    "*.fbx;*.unitypackage;*.uemodel;*.psk;*.pskx;*.xps"
)


def _dialog_win(mode, _show=True):
    """Windows 原生文件/目录对话框（COM IFileOpenDialog，纯标准库 ctypes，零额外依赖）。

    _show=False 仅用于自动化测试验证 COM 对象创建与选项配置，不弹出模态窗口。
    返回路径列表（取消时为 []）；COM 不可用时返回 None。
    """
    import ctypes
    import uuid

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None

    if _show:
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:  # noqa: BLE001
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass

    class _FilterSpec(ctypes.Structure):
        _fields_ = [("pszName", ctypes.c_wchar_p), ("pszSpec", ctypes.c_wchar_p)]

    def _com_call(ptr, idx, restype, *argtypes):
        vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[idx])
        return lambda *args: fn(ptr, *args)

    def _release(ptr):
        if ptr:
            _com_call(ptr, 2, ctypes.c_uint32)()

    def _item_path(item_ptr):
        name_ptr = ctypes.c_void_p()
        hr_name = _com_call(item_ptr, 5, ctypes.c_long, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))(
            0x80058000, ctypes.byref(name_ptr),
        )
        if hr_name < 0 or not name_ptr.value:
            return None
        try:
            return ctypes.wstring_at(name_ptr.value)
        finally:
            ole32.CoTaskMemFree(name_ptr)

    hr_init = ole32.CoInitializeEx(None, 0x6)  # COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE
    need_uninit = hr_init in (0, 1)
    if hr_init < 0 and (hr_init & 0xFFFFFFFF) != 0x80010106:  # RPC_E_CHANGED_MODE 可继续复用
        return None
    dlg = ctypes.c_void_p()
    try:
        clsid = ctypes.create_string_buffer(uuid.UUID("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}").bytes_le, 16)
        iid = ctypes.create_string_buffer(uuid.UUID("{D57C7288-D4AD-4768-BE02-9D969532D960}").bytes_le, 16)
        if ole32.CoCreateInstance(clsid, None, 1, iid, ctypes.byref(dlg)) < 0 or not dlg.value:
            return None
        opts = ctypes.c_uint32(0)
        if _com_call(dlg.value, 10, ctypes.c_long, ctypes.POINTER(ctypes.c_uint32))(ctypes.byref(opts)) < 0:
            return None
        # FOS_NOCHANGEDIR (0x8) | FOS_FORCEFILESYSTEM (0x40) | FOS_PATHMUSTEXIST (0x800)
        flags = opts.value | 0x00000848
        specs = None
        if mode == "folder":
            flags |= 0x00000020  # FOS_PICKFOLDERS
        elif mode == "uemodel":
            flags |= 0x00001000  # FOS_FILEMUSTEXIST
            specs = (_FilterSpec * 2)(("UEFormat", "*.uemodel"), ("All files", "*.*"))
        else:
            flags |= 0x00001200  # FOS_FILEMUSTEXIST | FOS_ALLOWMULTISELECT
            specs = (_FilterSpec * 2)(("Models", _MODEL_FILE_GLOB), ("All files", "*.*"))
        if _com_call(dlg.value, 9, ctypes.c_long, ctypes.c_uint32)(flags) < 0:
            return None
        if specs is not None:
            if _com_call(dlg.value, 4, ctypes.c_long, ctypes.c_uint32, ctypes.c_void_p)(len(specs), specs) < 0:
                return None
        if not _show:
            return []
        hr_show = _com_call(dlg.value, 3, ctypes.c_long, ctypes.c_void_p)(None)
        if hr_show < 0:
            return [] if (hr_show & 0xFFFFFFFF) == 0x800704C7 else None  # ERROR_CANCELLED
        if mode in ("folder", "uemodel"):
            item = ctypes.c_void_p()
            if _com_call(dlg.value, 20, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(item)) < 0:
                return []
            try:
                p = _item_path(item.value) if item.value else None
                return [p] if p else []
            finally:
                _release(item.value)
        arr = ctypes.c_void_p()
        if _com_call(dlg.value, 27, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(arr)) < 0:
            return []
        try:
            count = ctypes.c_uint32(0)
            if _com_call(arr.value, 7, ctypes.c_long, ctypes.POINTER(ctypes.c_uint32))(ctypes.byref(count)) < 0:
                return []
            out = []
            get_item = _com_call(arr.value, 8, ctypes.c_long, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))
            for i in range(count.value):
                item = ctypes.c_void_p()
                if get_item(i, ctypes.byref(item)) >= 0 and item.value:
                    try:
                        p = _item_path(item.value)
                        if p:
                            out.append(p)
                    finally:
                        _release(item.value)
            return out
        finally:
            _release(arr.value)
    except Exception:  # noqa: BLE001
        return None
    finally:
        _release(dlg.value)
        if need_uninit:
            ole32.CoUninitialize()


def _dialog_macos(mode):
    """macOS 原生 Finder 文件/目录对话框（系统自带 osascript，零额外依赖）。"""
    import shutil
    import subprocess
    if not shutil.which("osascript"):
        return None
    if mode == "folder":
        script = "activate\nreturn POSIX path of (choose folder)"
    elif mode == "uemodel":
        # 自定义扩展名 .uemodel 通常无系统 UTI，避免使用 of type 导致文件变灰不可选
        script = 'activate\nreturn POSIX path of (choose file with prompt "UEFormat (.uemodel)")'
    else:
        script = (
            "activate\n"
            "set chosen to choose file with multiple selections allowed\n"
            'set out to ""\n'
            "repeat with f in chosen\n"
            "  set out to out & POSIX path of f & linefeed\n"
            "end repeat\n"
            "return out"
        )
    r = subprocess.run(["osascript", "-e", script], capture_output=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return []
    paths = [p.rstrip("/") if p != "/" else p for p in (r.stdout or "").splitlines() if p.strip()]
    return paths


def _dialog_linux(mode):
    """Linux 原生文件/目录对话框（zenity / kdialog）。"""
    import shutil
    import subprocess
    if shutil.which("zenity"):
        cmd = ["zenity", "--file-selection"]
        if mode == "folder":
            cmd.append("--directory")
        elif mode == "uemodel":
            cmd.extend(["--file-filter=UEFormat | *.uemodel", "--file-filter=All files | *"])
        else:
            cmd.extend(["--multiple", "--separator=\n"])
        r = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")
        return [p for p in (r.stdout or "").splitlines() if p] if r.returncode == 0 else []
    if shutil.which("kdialog"):
        if mode == "folder":
            cmd = ["kdialog", "--getexistingdirectory"]
        elif mode == "uemodel":
            cmd = ["kdialog", "--getopenfilename", ".", "*.uemodel|UEFormat"]
        else:
            cmd = ["kdialog", "--getopenfilename", ".", "--multiple", "--separate-output"]
        r = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")
        return [p for p in (r.stdout or "").splitlines() if p] if r.returncode == 0 else []
    return None


def _dialog(mode):
    """浏览器模式下由后端以子进程调用：弹系统原生对话框，把选中的路径以纯 ASCII JSON 打到 stdout。"""
    if sys.platform.startswith("win"):
        paths = _dialog_win(mode)
    elif sys.platform == "darwin":
        paths = _dialog_macos(mode)
    elif sys.platform.startswith("linux"):
        paths = _dialog_linux(mode)
    else:
        paths = None
    print(json.dumps(paths or [], ensure_ascii=True))


def _webview2_ok():
    """Windows 上有没有 WebView2 运行时（和 pywebview 的判断一致：看 EdgeUpdate 的注册表）。

    没有的话 pywebview 会退回 IE 内核（MSHTML），界面用的 ES 模块 / WebGL 在 IE 里跑不起来，
    窗口一片空白——不如直接用浏览器打开。
    """
    if os.name != "nt":
        return True
    import platform
    import winreg
    keys = ("{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}", "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",
            "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}", "{65C35B14-6C1D-4122-AC46-7148CC9D6497}")
    for key in keys:
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            wow = "" if (platform.machine() == "x86" or root == winreg.HKEY_CURRENT_USER) else "WOW6432Node\\"
            try:
                with winreg.OpenKey(root, "SOFTWARE\\%sMicrosoft\\EdgeUpdate\\Clients\\%s" % (wow, key)) as k:
                    pv = str(winreg.QueryValueEx(k, "pv")[0])
            except OSError:
                continue
            try:
                if tuple(int(x) for x in pv.split(".")[:3]) >= (86, 0, 622):
                    return True
            except ValueError:
                pass
    return False


def _webview2_loader_version():
    """直接问 WebView2 的加载器（pywebview 自带的 WebView2Loader.dll）系统里装了哪个版本的运行时，没有为 None。

    比查注册表准：精简过的系统、删过 Edge 的机器，运行时还在，注册表里却可能没有 EdgeUpdate 的记录。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        import sysconfig
        import webview
        arch = {"win-amd64": "win-x64", "win-arm64": "win-arm64"}.get(sysconfig.get_platform(), "win-x86")
        lib = ctypes.WinDLL(os.path.join(os.path.dirname(webview.__file__), "lib", "runtimes", arch, "native",
                                         "WebView2Loader.dll"))
        out = ctypes.c_wchar_p()
        if lib.GetAvailableCoreWebView2BrowserVersionString(None, ctypes.byref(out)) != 0 or not out.value:
            return None
        ver = out.value
        ctypes.windll.ole32.CoTaskMemFree(out)
        return ver
    except Exception:  # noqa: BLE001
        return None


def _webview2_folder(ver):
    """运行时 ver 装在哪（msedgewebview2.exe 所在文件夹），找不到为 None。"""
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        d = os.path.join(base or "", "Microsoft", "EdgeWebView", "Application", ver)
        if base and os.path.isfile(os.path.join(d, "msedgewebview2.exe")):
            return d
    return None


def _diagnose(backend, mode, reason=None, detail=""):
    """启动方式和原因写进数据文件夹的 startup.log（每次启动覆盖），用户反馈问题时可以直接发过来；
    退到浏览器时把原因交给页面显示（server.Backend.mode_note）。"""
    import platform
    from ui import server
    from ui.version import __version__
    path = os.path.join(server.DATA_DIR, "startup.log")
    if reason:
        backend.mode_note = {"zh": reason[0], "en": reason[1], "kind": reason[2], "log": path}
        backend.log(reason[0], "warn")
    else:
        server.write_disk_log("窗口：%s%s" % (mode, (" · " + detail.strip()) if detail.strip() else ""), "info")
    try:
        with open(path, "w", encoding="utf-8") as f:
            lines = ["VRMify %s · %s · Python %s %s" % (__version__, platform.platform(), platform.python_version(),
                                                        platform.machine()),
                     "%s · 窗口：%s" % (time.strftime("%Y-%m-%d %H:%M:%S"), mode)]
            lines += [reason[0]] if reason else []
            lines += [detail.rstrip()] if detail.strip() else []
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


# (中文, 英文, 种类)：页面按种类决定附加什么（没有 WebView2 时给安装链接）
NO_WEBVIEW2 = ("系统里没有 WebView2 运行时（Windows 的网页组件），所以用浏览器打开。安装后重新打开程序就是独立窗口。",
               "WebView2 (the Windows web component) is not installed, so VRMify opened in the browser. "
               "Install it and start VRMify again to get its own window.", "no_webview2")
NO_PYWEBVIEW = ("没有安装 pywebview，所以用浏览器打开（pip install pywebview 后就是独立窗口）。",
                "pywebview is not installed, so VRMify opened in the browser (pip install pywebview for its own window).",
                "no_pywebview")


def _has_motw_dll():
    """检测 pythonnet 的核心 DLL 是否被 Windows Mark of the Web（Zone.Identifier）拦截。"""
    if os.name != "nt":
        return False
    roots = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(meipass)
    try:
        import importlib.util
        spec = importlib.util.find_spec("pythonnet")
        if spec and spec.submodule_search_locations:
            roots.extend(spec.submodule_search_locations)
    except Exception:  # noqa: BLE001
        pass
    for base in roots:
        for rel in (("pythonnet", "runtime", "Python.Runtime.dll"), ("runtime", "Python.Runtime.dll")):
            if os.path.exists(os.path.join(base, *rel) + ":Zone.Identifier"):
                return True
    return False


def _is_motw_error(ex):
    s = str(ex)
    if "Python.Runtime" in s and ("Failed to resolve" in s or "Initialize" in s):
        return True
    if any(k in s for k in ("Python.Runtime", "clr_loader", "WebView2")):
        return _has_motw_dll()
    return False


def _window_failed(ex):
    msg = "%s: %s" % (type(ex).__name__, ex)
    if _is_motw_error(ex):
        return (
            "独立窗口启动失败（Windows 阻止了从网络下载的组件：%s），所以用浏览器打开。"
            "右键压缩包 → 属性 → 勾选「解除锁定」后重新解压，再打开程序即可恢复独立窗口。" % msg,
            "VRMify's window failed to start (Windows blocked a downloaded DLL: %s), so it opened in the browser. "
            "Right-click the downloaded .zip → Properties → check Unblock, then extract again to get its own window." % msg,
            "window_failed",
        )
    return ("独立窗口启动失败（%s），所以用浏览器打开。" % msg,
            "VRMify's window failed to start (%s), so it opened in the browser." % msg, "window_failed")


def _browser_loop(backend, url, open_page, keep):
    _safe_print("VRMify：%s（关闭页面一分钟后自动退出，Ctrl+C 立即退出）" % url)
    if open_page:
        webbrowser.open(url)
    backend.last_seen = time.time()
    while keep or time.time() - backend.last_seen < 60 or backend.busy:
        time.sleep(1)


def _install_crash_hooks(get_backend):
    """捕获主线程与后台线程未处理异常并落盘到 vrmify.log（打包版 console=False 下避免静默丢失），返回恢复函数。"""
    import threading
    import traceback
    from ui import server

    old_sys = sys.excepthook
    old_th = getattr(threading, "excepthook", None)

    def _record(ex_type, ex_val, ex_tb, where=""):
        if ex_type is not None and issubclass(ex_type, (KeyboardInterrupt, SystemExit)):
            return
        tb = "".join(traceback.format_exception(ex_type, ex_val, ex_tb)).rstrip()
        summary = "%s: %s" % (ex_type.__name__ if ex_type else "Error", ex_val)
        msg = ("未捕获的异常（%s）：%s" % (where, summary)) if where else ("未捕获的异常：%s" % summary)
        server.write_disk_log(msg + ("\n" + tb if tb else ""), "err")
        b = get_backend()
        if b is not None:
            try:
                b.log(msg, "err")
            except Exception:  # noqa: BLE001
                pass

    def _sys_hook(ex_type, ex_val, ex_tb):
        _record(ex_type, ex_val, ex_tb)
        if old_sys:
            old_sys(ex_type, ex_val, ex_tb)

    def _th_hook(args):
        th_name = getattr(args.thread, "name", "") if getattr(args, "thread", None) else ""
        _record(args.exc_type, args.exc_value, args.exc_traceback, where=th_name)
        if old_th:
            old_th(args)

    sys.excepthook = _sys_hook
    if old_th is not None:
        threading.excepthook = _th_hook

    def _restore():
        sys.excepthook = old_sys
        if old_th is not None:
            threading.excepthook = old_th

    return _restore


def main(argv=None):
    _init_stdio()
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 2 and argv[0] == "--dialog":
        return _dialog(argv[1])
    ap = argparse.ArgumentParser(description="VRMify")
    ap.add_argument("paths", nargs="*", help="启动时加入的文件或文件夹")
    ap.add_argument("--browser", action="store_true", help="用系统浏览器，不用 pywebview 窗口")
    ap.add_argument("--no-open", action="store_true", help="只启动服务并打印地址（调试用）")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--rules-ui", action="store_true", help="显示高级转换规则管理入口")
    a = ap.parse_args(argv)

    from ui import server
    backend_ref = [None]
    restore_hooks = _install_crash_hooks(lambda: backend_ref[0])
    backend = srv = None
    try:
        backend, srv, url = server.serve(a.port, rules_ui=a.rules_ui)
        backend_ref[0] = backend
        if a.paths:
            backend.add_paths(a.paths)

        webview, detail = None, ""
        if a.browser or a.no_open:
            _diagnose(backend, "浏览器（--browser / --no-open）")
        else:
            try:
                import webview
            except ImportError:
                webview = None
                # Linux 打包版刻意不捆绑 GTK / WebKit2GTK，默认走浏览器模式，不弹缺少 pywebview 的警告
                if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
                    _diagnose(backend, "浏览器（Linux 默认模式）")
                else:
                    _diagnose(backend, "浏览器", NO_PYWEBVIEW)
            except Exception as ex:  # noqa: BLE001  依赖加载失败（如 DLL 异常）：退回浏览器
                import traceback
                webview = None
                _diagnose(backend, "浏览器", _window_failed(ex), traceback.format_exc())
            if webview is not None and not _webview2_ok():
                # 注册表里没有记录（pywebview 只看注册表，会退回 IE 内核、窗口一片空白）：再问加载器
                ver = _webview2_loader_version()
                if ver:
                    folder = _webview2_folder(ver)
                    # 指定运行时文件夹后 pywebview 就用 WebView2；文件夹没找到时给一个不存在的路径，
                    # pywebview 会认为有 WebView2，建窗口时再退回系统装的运行时（加载器刚确认过有）
                    webview.settings["WEBVIEW2_RUNTIME_PATH"] = folder or os.path.join(HERE, "_system_webview2_")
                    detail = "注册表里没有 WebView2 的记录，加载器检测到运行时 %s（%s）" % (ver, folder or "系统默认位置")
                else:
                    webview = None
                    _diagnose(backend, "浏览器", NO_WEBVIEW2)
        if webview is not None:
            try:
                win = webview.create_window("VRMify", url, width=1440, height=900, min_size=(1000, 640))
                backend.window = win

                def on_start():
                    eng = "WebView2" if os.name == "nt" else ("WKWebView" if sys.platform == "darwin" else "pywebview")
                    _diagnose(backend, "独立窗口（%s）" % eng, detail=detail)
                    # 拖进窗口的文件：pywebview 5+ 在 drop 事件里给出完整路径
                    try:
                        from webview.dom import DOMEventHandler

                        def on_drop(e):
                            files = (e.get("dataTransfer") or {}).get("files") or []
                            backend.add_paths([f.get("pywebviewFullPath") for f in files])
                        win.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
                    except Exception as ex:  # noqa: BLE001  旧版 pywebview：只能用按钮添加
                        backend.log("拖放不可用（%s），请用「添加文件」" % ex, "warn")

                start_kw = {"gui": "edgechromium"} if os.name == "nt" else {}
                if os.name == "nt":
                    # 持久化 WebView2 缓存目录以保留 ANGLE D3D11 GPU 着色器缓存（静态资源带 no-store 不缓存旧页面）；
                    # pywebview 默认 private_mode=True 每次重建空临时目录，会导致每次重开程序首次预览重编译 20+ 着色器
                    vdata = os.environ.get("VRMIFY_DATA")
                    if vdata:
                        wv_cache = os.path.join(vdata, "webview_cache")
                    else:
                        local_app = os.environ.get("LOCALAPPDATA")
                        wv_cache = (os.path.join(local_app, "VRMify", "webview_cache")
                                    if local_app else os.path.join(server.DATA_DIR, "webview_cache"))
                    try:
                        os.makedirs(wv_cache, exist_ok=True)
                        start_kw.update(private_mode=False, storage_path=wv_cache)
                    except OSError:
                        pass
                webview.start(on_start, **start_kw)
            except Exception as ex:  # noqa: BLE001  窗口建不起来或起不来：退回浏览器
                import traceback
                backend.window = None
                _diagnose(backend, "浏览器", _window_failed(ex), detail + "\n" + traceback.format_exc())
                _browser_loop(backend, url, True, False)
        else:
            _browser_loop(backend, url, not a.no_open, a.no_open)
    except KeyboardInterrupt:
        pass
    finally:
        backend_ref[0] = None
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        if backend is not None:
            backend.close()
        restore_hooks()


if __name__ == "__main__":
    # 同时转换几个文件时开的子进程（convert/parallel.py）：打包的 exe 里它们也是这个 exe，
    # 要先在这里接住，不然每个子进程都会再开一个程序窗口
    import multiprocessing
    multiprocessing.freeze_support()
    main()
