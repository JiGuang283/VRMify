# -*- coding: utf-8 -*-
"""图形界面的后端：文件列表、选项、转换任务、事件推送，和一个只监听 127.0.0.1 的 HTTP 服务。

页面（ui/web/）只通过 HTTP 接口和这里打交道，所以 pywebview 窗口和普通浏览器用的是同一套：

  GET  /api/state                     文件列表、选项、语言、是否在转换
  GET  /api/events?after=N            长轮询：日志 / 文件状态 / 进度 / 预览就绪
  POST /api/add      {paths}          加文件（文件夹会递归展开）
  POST /api/pick     {folder}         弹系统对话框选文件 / 文件夹再加入
  POST /api/upload?key=&path=         浏览器模式：上传一个文件（请求体是文件内容），存进临时文件夹
  POST /api/upload/done {items}       浏览器模式：一批传完，把 [{key, roots}] 里的顶层文件 / 文件夹加入列表
  POST /api/pick_output               选输出文件夹，返回路径
  POST /api/pick_ue_ref               选 uemodel 的整身对齐参考，返回路径（参考像部件时带 warn）
  POST /api/remove   {ids} · /api/clear
  POST /api/options  {opts, lang, ui} 保存选项、界面语言、栏宽（写 settings.json）
  POST /api/convert  {ids}            开始转换（ids 为空 = 全部待转的）
  POST /api/stop                      当前文件转完后停止
  POST /api/preview  {id, output, member}
                                      给某个文件准备 VRM 预览（未转换的会先快速转一份临时 VRM 并缓存；
                                      member: 压缩包内模型相对路径；output: 输出列表序号）
  POST /api/archive/members {id}      扫描压缩包 / unitypackage 里的候选模型列表（后台解压并缓存）
  POST /api/open     {path}           在资源管理器里显示文件
  POST /api/snapshot {name, data}     把预览截图存到模型旁边
  POST /api/tune     {id, model}      调整面板要的信息（可选表情、物理链、当前调整；model = 预览中的模型）
  POST /api/tune/save  {id, edits, model} 保存某个文件（或包内某个模型）的调整，并套到已有的输出 / 预览 VRM 上
  POST /api/tune/thumb {id, data, auto, model} 把预览截图存成某个模型的 VRM 缩略图（data 为空 = 去掉）；
                                      auto：转换后自动截的，用户自己设过缩略图时不覆盖
  GET  /file/<token>                  预览要读的 VRM / 缩略图（只提供登记过的文件）

调整（表情指定、物理、标题、缩略图，见 convert/vrm_edit.py）按源文件路径存在 edits.json，
缩略图在 edits/ 里；以后再转这个文件会自动套上。

静态文件：/ → ui/web/，/viewer/ → ui/viewer/（three-vrm 预览组件和离线库）。
"""
import base64
import copy
import hashlib
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):                  # PyInstaller：资源在 _MEIPASS 下
    ROOT = sys._MEIPASS
else:
    ROOT = os.path.dirname(HERE)


def _writable(folder):
    try:
        os.makedirs(folder, exist_ok=True)
        probe = os.path.join(folder, ".write_test_%d" % os.getpid())
        with open(probe, "w") as f:
            f.write("")
        os.remove(probe)
        return True
    except OSError:
        return False


def _is_mac_bundle():
    """是否在 macOS 的 .app 包内运行（包内不可写用户数据，否则文件藏进包里且破坏签名）。"""
    return (sys.platform == "darwin" and getattr(sys, "frozen", False)
            and ".app/Contents/MacOS" in sys.executable.replace("\\", "/"))


def _data_dir():
    """settings.json / edits.json 放哪：

    * 环境变量 VRMIFY_DATA（测试 / 调试用，不动用户自己的设置）；
    * 便携版放程序旁边（exe 所在文件夹 / 源码根目录；macOS .app 除外，不写进应用包内部）；
    * 否则放系统用户数据目录：Windows 用 %APPDATA%\\VRMify，macOS 用 ~/Library/Application Support/VRMify，
      Linux 用 $XDG_DATA_HOME/VRMify（默认 ~/.local/share/VRMify）。以前叫 Model-To-VRM：
      旧文件夹还在、新的还没有时改名过去（设置、调整、输出都在里面），改不了名就接着用旧的。
    """
    env = os.environ.get("VRMIFY_DATA")
    if env:
        return env
    beside = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else ROOT
    if not _is_mac_bundle() and _writable(beside):
        return beside
    if os.environ.get("APPDATA"):
        base = os.environ["APPDATA"]
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    elif os.name == "nt":
        base = os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    new, old = os.path.join(base, "VRMify"), os.path.join(base, "Model-To-VRM")
    if not os.path.exists(new) and os.path.isdir(old):
        try:
            os.rename(old, new)
        except OSError:
            return old
    return new


DATA_DIR = _data_dir()
# Windows 超长路径（MAX_PATH 260）兼容层：要在其它模块 import 之前装上（导入即生效），
# Unity 资源包解出的深层目录树超过 260 字符时 open / makedirs 才不会报 FileNotFoundError
import formats.longpath  # noqa: E402,F401
from formats import archive, vrmio  # noqa: E402
from convert import logtext, parallel, pipeline, pmx_preview, rules as rules_mod, vrm_edit  # noqa: E402
from convert.vrmconv import textures  # noqa: E402
from ui.version import __version__  # noqa: E402

WEB = os.path.join(ROOT, "ui", "web")
VIEWER = os.path.join(ROOT, "ui", "viewer")
SETTINGS = os.path.join(DATA_DIR, "settings.json")
_LOG_LOCK = threading.Lock()
_LOG_MAX_BYTES = 2 * 1024 * 1024  # 单文件上限 2 MB，保留 1 份 .1 备份（总计 ≤ 4 MB）


def log_file_path():
    """运行日志文件路径（动态跟随 DATA_DIR，便于测试重定向）。"""
    return os.path.join(DATA_DIR, "vrmify.log")


def write_disk_log(msg, tag=None):
    """线程安全地追加一条 UTF-8 日志到 vrmify.log（超限时自动轮转到 vrmify.log.1）。绝不抛出异常。"""
    path = log_file_path()
    lvl = (tag or "info").upper()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    text = str(msg)
    if "\n" in text:
        lines = text.splitlines()
        out = "%s [%-4s] %s\n" % (stamp, lvl, lines[0]) + "".join("    %s\n" % ln for ln in lines[1:])
    else:
        out = "%s [%-4s] %s\n" % (stamp, lvl, text)
    with _LOG_LOCK:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.isfile(path) and os.path.getsize(path) >= _LOG_MAX_BYTES:
                try:
                    os.replace(path, path + ".1")
                except OSError:
                    pass
            with open(path, "a", encoding="utf-8", errors="replace") as f:
                f.write(out)
        except OSError:
            pass
# 「程序目录」保存位置：程序旁边的 vrm 文件夹（和设置放一起：程序旁边写不了时在 %APPDATA%\VRMify 下）
APP_OUT = os.path.normpath(os.path.join(DATA_DIR, "vrm"))
_OLD_DEFAULT_OUTPUT = {"mode": "beside", "folder": "", "subfolder": True}
EDITS = os.path.join(DATA_DIR, "edits.json")
EDITS_DIR = os.path.join(DATA_DIR, "edits")
RULES_DIR = os.path.join(DATA_DIR, "rules")
LANGS = ("zh_CN", "en")


def system_lang():
    """第一次启动（还没选过语言）时的界面语言：系统是中文就用中文，否则英文。"""
    try:
        if os.name == "nt":
            import ctypes
            return "zh_CN" if (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) == 0x04 else "en"
        import locale
        loc = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") \
            or (locale.getlocale()[0] or "")
        if (not loc or loc.split(".")[0].upper() in ("C", "POSIX")) and sys.platform == "darwin":
            # Finder 双击 .app 启动时环境变量里常没有 LANG（或为 C），改读 macOS 首选语言列表
            r = subprocess.run(["defaults", "read", "-g", "AppleLanguages"],
                               capture_output=True, text=True, timeout=3)
            for line in (r.stdout or "").splitlines():
                s = line.strip().strip('",')
                if s and s not in ("(", ")"):
                    loc = s
                    break
        return "zh_CN" if loc.lower().startswith("zh") else "en"
    except Exception:  # noqa: BLE001
        return "zh_CN"


TMP_PREFIXES = ("vrmify_", "model2vrm_")     # 后一个是改名前（Model-To-VRM）的版本留下的
# 浏览器模式下拖入 / 选择的文件：网页拿不到磁盘路径，内容传到这里再加入列表（一天没用会被 _sweep_stale_previews 删掉）
UPLOADS = os.path.join(tempfile.gettempdir(), "vrmify_uploads")
_BAD_CHARS = set('\\/:*?"<>|') | {chr(i) for i in range(32)}


def _safe_name(s):
    s = "".join("_" if c in _BAD_CHARS else c for c in s).strip().rstrip(". ")
    return s if s not in ("", ".", "..") else "_"



# 预览缓存：不影响转换结果的设置不算进缓存键；每个文件最多留几份临时 VRM（压缩包转出来常有几十 MB）
_PREVIEW_IGNORE = ("target", "jobs", "output")
_PREVIEW_KEEP = 3
_EXTRACT_KEEP = 3


def _opts_sig(opts, mode="vrm"):
    if mode == "pmx":
        sub = {k: opts.get(k) for k in ("fbx", "uemodel", "psk", "xps")}
        sub["double_sided"] = bool((opts.get("vrm") or {}).get("double_sided"))
    else:
        sub = {k: v for k, v in opts.items() if k not in _PREVIEW_IGNORE}
    sig = json.dumps(sub, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(sig.encode("utf-8")).hexdigest()[:12]


def _preview_key(src, opts, member=None, rules_sig="", mode="vrm"):
    """预览缓存键：模式 + 源文件 + 修改时间 + 转换设置的指纹 + 规则指纹（容器内单模型再加 member）。"""
    rs = "" if mode == "pmx" else (rules_sig or "")
    osig = "raw" if (mode == "pmx" and src.lower().endswith(".pmx")) else _opts_sig(opts, mode)
    base = "%s|%s|%s|%s|%s" % (mode, os.path.normcase(src), os.path.getmtime(src), osig, rs)
    return base if member is None else "%s|%s" % (base, member)


def _public_members(members):
    return [{"rel": m["rel"], "name": m["name"], "kind": m["kind"], "size": m["size"]} for m in members]


def _default_member(members):
    if not members:
        return None
    for m in members:
        if m["size"] >= pipeline.SMALL_MODEL:
            return m
    return max(members, key=lambda m: m["size"])


def _pv_res(url, name, source, member=None, model=None, kind="vrm"):
    res = {"url": url, "name": name, "source": source, "kind": kind}
    if member is not None:
        res["member"] = member
    if model is not None:
        res["model"] = model
    return res


def _sweep_stale_previews(max_age=86400):
    """删掉以前遗留的预览临时目录：正常退出时会删，程序崩溃或被强制结束时会留下来（每个几十 MB）。
    只删一天以前的——同时开着的另一个窗口的目录还在用。"""
    root = tempfile.gettempdir()
    now = time.time()
    try:
        names = os.listdir(root)
    except OSError:
        return
    for n in names:
        p = os.path.join(root, n)
        try:
            if not (n.startswith(TMP_PREFIXES) and os.path.isdir(p)):
                continue
            # 看目录本身和下一层的最近修改时间（预览文件在下一层的子目录里）
            newest = max([os.path.getmtime(p)] + [os.path.getmtime(os.path.join(p, c)) for c in os.listdir(p)])
            if now - newest > max_age:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


# 界面布局（拖动分隔条调的栏宽，像素）：left 左栏、side 右侧面板栏（调整面板 sideWide）
_UI_LIMITS = {"left": (300, 900), "side": (220, 900), "sideWide": (280, 900)}


def _clean_ui(ui):
    out = {}
    if isinstance(ui, dict):
        for k, (lo, hi) in _UI_LIMITS.items():
            v = ui.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = int(min(hi, max(lo, v)))
        if isinstance(ui.get("rules_ui"), bool):
            out["rules_ui"] = ui["rules_ui"]
    return out


def _open_dir(path):
    """在系统文件管理器中直接打开文件夹本身（区别于 reveal 的选中所在位置）。"""
    if not path or not os.path.isdir(path):
        return False
    try:
        if os.name == "nt":
            os.startfile(os.path.normpath(path))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except OSError:
        return False


def _pw_kind(err):
    """识别压缩包密码错误：返回 "wrong"（密码错）/ "need"（需要密码）/ None（其它错误）。"""
    if isinstance(err, archive.PasswordError):
        return "wrong" if err.wrong else "need"
    s = str(err or "")
    if s.startswith("PasswordError:"):
        return "wrong" if archive.PASSWORD_WRONG_MSG in s else "need"
    return None


class Backend:
    def __init__(self, rules_ui=False):
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.files = {}                 # id → 文件条目（插入顺序即列表顺序）
        self.events = []                # [(seq, event)]
        self.logs = []                  # 本会话日志缓冲（供 /api/state 初次加载与刷新页面回放）
        self.seq = itertools.count(1)
        self.tokens = {}                # token → 路径（预览可读的文件）
        self.preview_jobs = set()       # 正在后台转的预览（缓存键）：再点预览不重复转
        self.extract_order = []         # 已解压缓存的容器 fid（LRU，最近用过的在最后）
        self.extract_jobs = {}          # 正在后台解压的 fid → threading.Event
        self.extract_leases = {}        # fid → 正在复用解压缓存的引用计数（>0 时禁止 LRU 淘汰或误删）
        self._deferred_rm = {}          # fid → [租约归零后再清理的目录]
        self.passwords = {}             # fid → 加密压缩包密码（仅存当前会话内存，绝不落盘）
        self.busy = False
        self.stop_flag = False
        self.window = None              # pywebview 窗口（有的话用它的原生对话框）
        self.mode_note = None           # 退到浏览器模式的原因 {zh, en, log}（app.py 设置，页面顶上显示）
        self.rules_ui_flag = bool(rules_ui)
        self._rules_entries = []
        self.rules_sig = ""
        self.last_seen = time.time()
        _sweep_stale_previews()
        self.tmp = tempfile.mkdtemp(prefix="vrmify_preview_")
        self.opts, self.lang, self.ui = self._load_settings()
        self.edits = self._load_edits()
        self._refresh_rules()

    # --------------------------------------------------------- settings --
    def _load_settings(self):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                s = json.load(f)
        except (OSError, ValueError):
            s = {}
        lang = s.get("lang") if s.get("lang") in LANGS else system_lang()
        opts = pipeline.merged(s.get("opts"))
        # 界面的默认保存位置是程序目录下的 vrm。以前的设置文件（没有 v）里还是旧默认值（源文件旁）的，
        # 多半是没选过，换成新默认；自己选过别的（指定文件夹、关了子文件夹）的不动
        saved = (s.get("opts") or {}).get("output")
        if s.get("v", 1) < 2 and (saved is None or saved == _OLD_DEFAULT_OUTPUT):
            opts["output"]["mode"] = "app"
        return opts, lang, _clean_ui(s.get("ui"))

    def _save_settings(self):
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump({"v": 2, "lang": self.lang, "opts": self.opts, "ui": self.ui}, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    # ------------------------------------------------------------ edits --
    def _load_edits(self):
        try:
            with open(EDITS, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_edits(self):
        try:
            with open(EDITS, "w", encoding="utf-8") as f:
                json.dump(self.edits, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    @staticmethod
    def _key(f):
        return os.path.normcase(os.path.abspath(f["path"]))

    def edits_for(self, f):
        with self.lock:
            return json.loads(json.dumps(self.edits.get(self._key(f)) or {}))

    @staticmethod
    def _user_edits(e):
        """去掉自动生成的缩略图后的调整：判断「调整过」、关掉自动缩略图时转换用。"""
        e = dict(e or {})
        if e.pop("thumbnail_auto", None):
            e.pop("thumbnail", None)
        ths = {k: t for k, t in (e.get("thumbnails") or {}).items() if not (t or {}).get("auto")}
        if ths:
            e["thumbnails"] = ths
        else:
            e.pop("thumbnails", None)
        return e

    def _convert_edits(self, f):
        """转换时套用的调整：关掉「自动生成缩略图」后，以前自动截的那张不再写进去。"""
        e = self.edits_for(f)
        return e if self.opts["vrm"].get("auto_thumb", True) else self._user_edits(e)

    # ----------------------------------------------------------- events --
    def emit(self, **ev):
        with self.cond:
            self.events.append((next(self.seq), ev))
            if len(self.events) > 5000:
                del self.events[:1000]
            self.cond.notify_all()

    def wait_events(self, after, timeout=20.0):
        end = time.time() + timeout
        with self.cond:
            while True:
                new = [{"seq": s, **e} for s, e in self.events if s > after]
                left = end - time.time()
                if new or left <= 0:
                    return new
                self.cond.wait(left)

    def log(self, msg, tag=None, fid=None, en=None):
        """日志按中文生成，en 是英文版（logtext；对照表里没有的为 None，界面就显示中文）。"""
        msg = str(msg)
        ts = time.strftime("%H:%M:%S")
        en_text = en if en is not None else logtext.to_en(msg)
        write_disk_log(msg, tag)
        ev = {"type": "log", "msg": msg, "en": en_text, "tag": tag, "file": fid, "ts": ts}
        with self.cond:
            seq = next(self.seq)
            self.events.append((seq, ev))
            if len(self.events) > 5000:
                del self.events[:1000]
            self.logs.append({"seq": seq, **ev})
            if len(self.logs) > 3000:
                del self.logs[:500]
            self.cond.notify_all()

    def _preview_log(self, fid):
        """预览阶段日志回调：标记 [预览] 前缀并隐藏临时目录路径，避免与正式转换混淆。"""
        def _cb(msg, tag=None):
            s = str(msg)
            if s.startswith("输出目录："):
                return
            if not s.startswith("[预览] "):
                s = "[预览] " + s
            self.log(s, tag, fid)
        return _cb

    def _log_failure(self, summary, tb=None, fid=None, pw=None, prefix=""):
        """记录失败：密码错误仅记 warn；已知业务错误界面只打可翻译摘要（完整堆栈写盘）；未知异常附堆栈块。"""
        summary = str(summary or "")
        shown = (prefix + summary) if (prefix and not summary.startswith(prefix)) else summary
        if pw:
            self.log(shown, "warn", fid)
            return
        self.log(shown, "err", fid)
        tb_text = (tb or "").rstrip()
        if not tb_text:
            return
        if logtext.to_en(summary) is not None:
            write_disk_log(tb_text, "tb")
        else:
            self.log(tb_text, "tb", fid)

    def clear_logs(self):
        with self.cond:
            self.logs.clear()

    def log_client(self, msg, tag="warn", fid=None, en=None):
        """记录前端上报的预览/WebGL/缩略图异常，单源落盘并推送回界面。"""
        msg = str(msg or "").strip()
        if not msg:
            return {"ok": False}
        if tag not in ("info", "ok", "warn", "err", "head", "run", "tb", None):
            tag = "warn"
        self.log(msg, tag=tag, fid=fid, en=str(en) if en else None)
        return {"ok": True}

    def open_log_file(self):
        """在文件管理器中定位 vrmify.log（尚未生成时打开数据目录）。"""
        path = log_file_path()
        if os.path.isfile(path):
            return self.reveal(path)
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
        except OSError:
            return False
        return _open_dir(DATA_DIR)

    # ------------------------------------------------------------ files --
    def _entry(self, f):
        e = {k: f[k] for k in ("id", "path", "name", "kind", "size", "status", "outputs", "error")}
        e["error_en"] = logtext.to_en(f["error"]) if f.get("error") else None
        e["tuned"] = not vrm_edit.is_empty(self._user_edits(self.edits.get(self._key(f))))
        e["container"] = f["kind"] in pipeline.CONTAINERS
        if f.get("members") is not None:
            e["members"] = f["members"]
        if f.get("active_member") is not None:
            e["active_member"] = f["active_member"]
        if f.get("need_password"):
            e["need_password"] = f["need_password"]
        return e

    # ------------------------------------------------------------ rules --
    def _rules_disabled(self):
        r = self.opts.get("rules")
        dis = r.get("disabled") if isinstance(r, dict) else []
        return [str(x) for x in dis if isinstance(x, str)] if isinstance(dis, list) else []

    def _refresh_rules(self):
        entries = rules_mod.scan_dir(RULES_DIR, disabled=self._rules_disabled())
        self._rules_entries = entries
        self.rules_sig = rules_mod.compute_sig(entries)
        return entries

    def _rules_summary(self):
        entries = self._rules_entries
        active = sum(1 for it in entries if it.get("enabled") and it.get("ok"))
        show = bool(entries) or self.rules_ui_flag or bool(self.ui.get("rules_ui"))
        return {"show": show, "active": active, "sig": self.rules_sig}

    def _rules_payload(self):
        entries = self._rules_entries
        active = sum(1 for it in entries if it.get("enabled") and it.get("ok"))
        return {
            "dir": RULES_DIR,
            "has_custom": bool(entries),
            "show_entry": bool(entries) or self.rules_ui_flag or bool(self.ui.get("rules_ui")),
            "manual_ui": bool(self.ui.get("rules_ui")),
            "cli_ui": self.rules_ui_flag,
            "active": active,
            "sig": self.rules_sig,
            "builtin": {"file": "default.json", "version": rules_mod.SUPPORTED_VERSION},
            "files": [{k: it[k] for k in ("file", "name", "description", "enabled", "ok", "errors", "sections", "conditional")}
                      for it in entries],
        }

    def _with_rules_dir(self, opts):
        """运行转换/预览前动态注入 RULES_DIR（绝不写入 settings.json）。"""
        dis = list((opts.get("rules") or {}).get("disabled") or [])
        return dict(opts, rules={"dir": RULES_DIR, "disabled": dis})

    def rules_info(self):
        with self.lock:
            self._refresh_rules()
            return self._rules_payload()

    def rules_select(self, disabled):
        clean = sorted({str(x) for x in (disabled or []) if isinstance(x, str) and x})
        with self.lock:
            self.opts.setdefault("rules", {})["disabled"] = clean
            self._save_settings()
            self._refresh_rules()
            return self._rules_payload()

    def rules_reload(self):
        with self.lock:
            self._refresh_rules()
            return self._rules_payload()

    def rules_open(self):
        rules_mod.ensure_rules_dir(RULES_DIR)
        opened = _open_dir(RULES_DIR)
        with self.lock:
            self._refresh_rules()
            res = self._rules_payload()
            res["opened"] = opened
            return res

    def rules_import(self, items):
        """校验并导入一份或多份规则 JSON 到 RULES_DIR，自动启用并刷新规则签名。"""
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list) or not items:
            return {"error": "未提供规则文件"}
        rules_mod.ensure_rules_dir(RULES_DIR)
        imported, failed = [], []
        for it in items:
            if not isinstance(it, dict):
                continue
            raw_name = str(it.get("name") or "").replace("\\", "/").split("/")[-1].strip()
            if raw_name.lower().endswith(".json.disabled"):
                raw_name = raw_name[:-len(".disabled")]
            stem, ext = os.path.splitext(raw_name)
            safe_stem = _safe_name(stem) if stem else ""
            if not safe_stem:
                safe_stem = "custom_rule"
            fn = safe_stem + ".json"
            content = it.get("content")
            if not isinstance(content, str):
                failed.append({"file": fn, "errors": ["文件内容不是有效文本"]})
                continue
            raw_bytes = content.encode("utf-8")
            if len(raw_bytes) > 2 * 1024 * 1024:
                failed.append({"file": fn, "errors": ["规则文件超过 2 MB 上限"]})
                continue
            try:
                data = json.loads(content)
            except ValueError as e:
                failed.append({"file": fn, "errors": ["JSON 语法错误：%s" % e]})
                continue
            errs = rules_mod.validate_overlay(data)
            if errs:
                failed.append({"file": fn, "errors": errs})
                continue
            dest = os.path.join(RULES_DIR, fn)
            try:
                with open(dest, "wb") as f:
                    f.write(raw_bytes)
            except OSError as e:
                failed.append({"file": fn, "errors": ["写入失败：%s" % e]})
                continue
            imported.append(fn)
        with self.lock:
            if imported:
                dis = [x for x in self._rules_disabled() if x not in imported]
                self.opts.setdefault("rules", {})["disabled"] = dis
                self._save_settings()
            self._refresh_rules()
            res = self._rules_payload()
            res["imported"] = imported
            res["failed"] = failed
            return res

    def state(self):
        with self.lock:
            self._refresh_rules()
            return {"files": [self._entry(f) for f in self.files.values()], "opts": self.opts,
                    "lang": self.lang, "busy": self.busy, "ui": self.ui,
                    "seq": self.events[-1][0] if self.events else 0,
                    "logs": list(self.logs),
                    "log_file": log_file_path(),
                    "native": self.window is not None, "version": __version__,
                    "features": {"pillow": textures.available(), "auto_jobs": parallel.auto_jobs()},
                    "rules": self._rules_summary(),
                    "app_out": APP_OUT, "mode_note": self.mode_note}

    def add_paths(self, paths):
        added = []
        with self.lock:
            known = {os.path.normcase(os.path.abspath(f["path"])) for f in self.files.values()}
            todo = []
            for p in paths:
                if not p:
                    continue
                todo.extend(pipeline.find_inputs(p) if os.path.isdir(p) else [p])
            for p in todo:
                kind = pipeline.classify(p)
                key = os.path.normcase(os.path.abspath(p))
                if not kind or key in known or not os.path.isfile(p):
                    continue
                known.add(key)
                fid = uuid.uuid4().hex[:10]
                self.files[fid] = {"id": fid, "path": os.path.abspath(p), "name": os.path.basename(p),
                                   "kind": kind, "size": os.path.getsize(p),
                                   "status": "preview" if kind == "vrm" else "pending",
                                   "outputs": [], "error": None, "preview": None, "preview_path": None}
                added.append(fid)
        for fid in added:
            self.emit(type="file", file=self._entry(self.files[fid]))
        return added

    def remove(self, ids):
        drop = []
        with self.lock:
            for i in ids:
                f = self.files.get(i)
                if f and f["status"] != "running":
                    del self.files[i]
                    self.passwords.pop(i, None)
                    if i in self.extract_order:
                        self.extract_order.remove(i)
                    d = os.path.join(self.tmp, i)
                    if self.extract_leases.get(i, 0) > 0:
                        self._deferred_rm.setdefault(i, []).append(d)
                    else:
                        drop.append(d)
        for d in drop:
            shutil.rmtree(d, ignore_errors=True)
        self.emit(type="files")

    def clear(self):
        drop = []
        with self.lock:
            for i in [k for k, f in self.files.items() if f["status"] != "running"]:
                del self.files[i]
                self.passwords.pop(i, None)
                if i in self.extract_order:
                    self.extract_order.remove(i)
                d = os.path.join(self.tmp, i)
                if self.extract_leases.get(i, 0) > 0:
                    self._deferred_rm.setdefault(i, []).append(d)
                else:
                    drop.append(d)
        for d in drop:
            shutil.rmtree(d, ignore_errors=True)
        self.emit(type="files")

    def set_password(self, fid, password, apply_all=False):
        """登记加密压缩包密码（仅存内存，不落盘），清除对应文件的密码错误状态。"""
        pwd = "" if password is None else str(password)
        updated = []
        with self.lock:
            f = self.files.get(fid)
            if not f:
                return {"error": "no such file"}
            targets = [f]
            if apply_all:
                for other in self.files.values():
                    if other["id"] != fid and other["kind"] in pipeline.ARCHIVES and other.get("need_password"):
                        targets.append(other)
            for it in targets:
                if pwd:
                    self.passwords[it["id"]] = pwd
                else:
                    self.passwords.pop(it["id"], None)
                it["need_password"] = None
                if it.get("status") == "error" and _pw_kind(it.get("error")):
                    it["status"] = "pending"
                    it["error"] = None
                updated.append(self._entry(it))
        for e in updated:
            self.emit(type="file", file=e)
        return {"ok": True, "ids": [e["id"] for e in updated]}

    def set_options(self, opts=None, lang=None, ui=None):
        reopen = []
        with self.lock:
            if opts is not None:
                was = self.opts["vrm"].get("avatar_only")
                self.opts = pipeline.merged(opts)
                if was and not self.opts["vrm"]["avatar_only"]:
                    # 关掉「只转换人物」：之前因此跳过的文件回到「待转换」，点开始就会转
                    reopen = [i for i, f in self.files.items() if f["status"] == "skipped"]
                self._refresh_rules()
            if lang in LANGS:
                self.lang = lang
            if ui is not None:
                self.ui = _clean_ui(dict(self.ui, **ui) if isinstance(ui, dict) else None)
            self._save_settings()
        for fid in reopen:
            self._update(fid, status="pending")

    def _update(self, fid, **kw):
        with self.lock:
            f = self.files.get(fid)
            if not f:
                return
            f.update(kw)
            entry = self._entry(f)
        self.emit(type="file", file=entry)

    def token_for(self, path):
        with self.lock:
            for t, p in self.tokens.items():
                if p == path:
                    return t
            t = uuid.uuid4().hex
            self.tokens[t] = path
            return t

    def _outputs(self, paths):
        return [{"path": p, "name": os.path.basename(p), "kind": pipeline.classify(p),
                 "url": "/file/%s/%s" % (self.token_for(p), urllib.parse.quote(os.path.basename(p)))
                 if p.lower().endswith(".vrm") else None,
                 "previewable": p.lower().endswith((".vrm", ".pmx"))} for p in paths]

    # ------------------------------------------------------- conversion --
    def convert(self, ids=None):
        with self.lock:
            if self.busy:
                return False
            cand = [f for f in self.files.values()
                    if (not ids or f["id"] in ids) and f["kind"] in pipeline.CONVERTIBLE
                    and f["status"] != "running"]
            # 默认只转还没转 / 转失败的；都转过了就全部重转
            todo = [f["id"] for f in cand if f["status"] in ("pending", "error")] or                 [f["id"] for f in cand]
            if not todo:
                return False
            self.busy, self.stop_flag = True, False
            self._refresh_rules()
            opts = json.loads(json.dumps(self.opts))
            opts["output"]["app_folder"] = APP_OUT
            opts = self._with_rules_dir(opts)
        threading.Thread(target=self._run, args=(todo, opts), daemon=True).start()
        return True

    def _run(self, ids, opts):
        """转换 ids 里的文件。几个文件时按 parallel.jobs_for 同时转（子进程），一个文件就在本进程里转。
        「停止」：已经在转的转完，还没开始的不再开始。"""
        self.emit(type="busy", busy=True, total=len(ids))
        todo = []
        leased = set()
        for fid in ids:
            with self.lock:
                f = self.files.get(fid)
                pwd = self.passwords.get(fid) if f else None
                ext = self._acquire_extract_locked(f) if f else None
                size = f["size"] if f else 0
            if f:
                if ext is not None:
                    leased.add(fid)
                todo.append((fid, f["path"], f["name"], self._convert_edits(f),
                             self._opts_for(f["path"], opts), pwd, ext, size))
        total = len(todo)
        jobs = parallel.jobs_for(total, opts.get("jobs"), [pipeline.memory_estimate(p) for _, p, _, _, _, _, _, _ in todo])
        st = {"done": 0, "failed": 0, "skipped": 0, "finished": 0}
        running, t0 = {}, {}

        def progress():
            self.emit(type="progress", index=st["finished"], total=total, name="、".join(running.values()))

        def start(fid):
            t0[fid] = time.time()
            running[fid] = next(n for i, _, n, _, _, _, _, _ in todo if i == fid)
            self._update(fid, status="running", error=None, need_password=None)
            progress()

        def finish(fid, ok, res):
            running.pop(fid, None)
            if fid in leased:
                leased.discard(fid)
                self._release_extract(fid)
            st["finished"] += 1
            if ok and res:
                self._update(fid, status="done", outputs=self._outputs(res), need_password=None)
                self.log("完成，用时 %.1f 秒" % (time.time() - t0[fid]), "ok", fid)
                st["done"] += 1
            elif ok:                                 # 里面的模型都被「只转换人物」跳过了（原因在日志里）
                self._update(fid, status="skipped", outputs=[], need_password=None)
                st["skipped"] += 1
            else:
                summary, tb = res
                pw = _pw_kind(summary)
                if pw == "wrong":
                    with self.lock:
                        self.passwords.pop(fid, None)
                self._log_failure(summary, tb, fid, pw=pw)
                self._update(fid, status="error", error=summary, need_password=pw)
                st["failed"] += 1
            progress()

        def stopped():
            with self.lock:
                return self.stop_flag

        try:
            if total > 0:
                self.log("开始转换（%d 个文件）" % total, "run")
            if jobs > 1:
                self.log("并行转换 %d 个文件（共 %d 个）" % (jobs, total), "info")
                parallel.run([(fid, pipeline.convert_file, (path, fopts),
                               {"edits": edits, "password": pwd, "extracted": ext})
                              for fid, path, _, edits, fopts, pwd, ext, _ in todo], jobs,
                             lambda fid: (lambda m, t=None: self.log(m, t, fid)),
                             start=start, done=finish, should_stop=stopped,
                             weights={fid: size for fid, _, _, _, _, _, _, size in todo})
            else:
                for fid, path, _, edits, fopts, pwd, ext, _ in todo:
                    if stopped():
                        break
                    start(fid)
                    try:
                        outs = pipeline.convert_file(path, fopts, log=lambda m, t=None, fid=fid: self.log(m, t, fid),
                                                     edits=edits, password=pwd, extracted=ext)
                        finish(fid, True, outs)
                    except Exception as e:  # noqa: BLE001  一个文件失败不影响其它
                        finish(fid, False, ("%s: %s" % (type(e).__name__, e), traceback.format_exc()))
            if st["finished"] < total:
                self.log("已停止，%d 个文件未转换" % (total - st["finished"]), "warn")
        finally:
            for fid in list(leased):
                self._release_extract(fid)
            leased.clear()
            with self.lock:
                self.busy = False
            self.emit(type="busy", busy=False, done=st["done"], failed=st["failed"], skipped=st["skipped"])

    def stop(self):
        with self.lock:
            self.stop_flag = True

    @staticmethod
    def _uploaded(path):
        try:
            return os.path.commonpath([UPLOADS, os.path.abspath(path)]) == UPLOADS
        except ValueError:
            return False

    def _opts_for(self, path, opts):
        """浏览器模式传进来的文件在临时文件夹里：「保存在源文件旁边」时改存到程序目录的 vrm 文件夹。"""
        if opts["output"].get("mode") == "beside" and self._uploaded(path):
            return dict(opts, output=dict(opts["output"], mode="app"))
        return opts

    # ---------------------------------------------------------- uploads --
    @staticmethod
    def _upload_dir(key):
        return os.path.join(UPLOADS, hashlib.md5(str(key).encode("utf-8")).hexdigest()[:12])

    def upload(self, key, rel, stream, size):
        """浏览器模式：页面把拖入 / 选择的文件逐个传过来（请求体就是文件内容），存到 UPLOADS/<key 的哈希>/<相对路径>。
        key 由页面按名字、大小、修改时间算：同样的东西再传一次落在同一个位置（调整按源文件路径保存，下次还能套上），
        已经在了就不重写。读满 size 字节再返回，连接才能接着用。"""
        parts = [_safe_name(x) for x in str(rel or "").replace("\\", "/").split("/") if x not in ("", ".", "..")]
        dest = os.path.join(self._upload_dir(key), *parts) if parts and key else None
        if dest and os.path.isfile(dest) and os.path.getsize(dest) == size:
            dest, keep = None, dest
        else:
            keep = None
        tmp = dest + ".part" if dest else None
        left = size
        try:
            if tmp:
                os.makedirs(os.path.dirname(tmp), exist_ok=True)
            with (open(tmp, "wb") if tmp else open(os.devnull, "wb")) as f:
                while left > 0:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            if left:
                raise OSError("上传中断")
            if tmp:
                os.replace(tmp, dest)
        except OSError as e:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
            return {"error": str(e)}
        if not (dest or keep):
            return {"error": "bad path"}
        return {"ok": True}

    def upload_done(self, items):
        """一批文件传完：items = [{key, roots}]，roots 是这批里顶层的文件 / 文件夹名，把它们加进列表。"""
        paths, lone_pmx = [], []
        for it in items or []:
            d = self._upload_dir(it.get("key"))
            mine = [os.path.join(d, _safe_name(r)) for r in it.get("roots") or []]
            mine = [p for p in mine if os.path.exists(p)]
            paths += mine
            # 只传了 PMX 本身（没有文件夹、也没有图片跟着）：浏览器给不了它旁边的贴图
            if not any(os.path.isdir(p) or p.lower().endswith(vrmio.IMAGE_EXTS) for p in mine):
                lone_pmx += [os.path.basename(p) for p in mine if p.lower().endswith(".pmx")]
        added = self.add_paths(paths)
        if lone_pmx:
            self.log("浏览器模式下只加入了 %s 本身，旁边的贴图没有一起传过来，转出来可能没有贴图："
                     "请拖入整个模型文件夹或压缩包" % "、".join(lone_pmx), "warn")
        return added

    # ------------------------------------------------- archive members --
    def _valid_extract(self, f):
        """检查容器文件的临时解压缓存是否有效；有效时刷新 LRU 并返回 ext dict。需在 self.lock 内调用。"""
        ext = f.get("extract")
        if not ext or not os.path.isdir(ext["dir"]):
            return None
        try:
            if os.path.getmtime(f["path"]) != ext["mtime"]:
                return None
        except OSError:
            return None
        fid = f["id"]
        if fid in self.extract_order:
            self.extract_order.remove(fid)
        self.extract_order.append(fid)
        return ext

    def _evict_extracts_locked(self, keep_fid=None):
        """LRU 淘汰超出 _EXTRACT_KEEP 的未租用预览解压缓存，返回待删除目录列表。需在 self.lock 内调用。"""
        evicted = []
        while len(self.extract_order) > _EXTRACT_KEEP:
            victim = next((oid for oid in self.extract_order
                           if oid != keep_fid and self.extract_leases.get(oid, 0) == 0), None)
            if victim is None:
                break
            self.extract_order.remove(victim)
            old_f = self.files.get(victim)
            if old_f and old_f.get("extract"):
                evicted.append(old_f.pop("extract")["dir"])
        return evicted

    def _acquire_extract_locked(self, f):
        """若容器文件的预览解压缓存有效，则递增租约并返回可跨进程传递的浅拷贝；否则返回 None。需在 self.lock 内调用。"""
        if not f or f["kind"] not in pipeline.CONTAINERS:
            return None
        ext = self._valid_extract(f)
        if not ext:
            return None
        fid = f["id"]
        self.extract_leases[fid] = self.extract_leases.get(fid, 0) + 1
        return {"dir": ext["dir"], "members": [dict(m) for m in ext["members"]]}

    def _release_extract(self, fid):
        """释放容器解压缓存租约；归零后清理延迟删除目录并补做 LRU 淘汰。"""
        to_rm = []
        with self.lock:
            cnt = self.extract_leases.get(fid, 0)
            if cnt <= 1:
                self.extract_leases.pop(fid, None)
                to_rm.extend(self._deferred_rm.pop(fid, ()))
                to_rm.extend(self._evict_extracts_locked())
            else:
                self.extract_leases[fid] = cnt - 1
        for d in to_rm:
            shutil.rmtree(d, ignore_errors=True)

    def _extract_sync(self, fid):
        """确保容器已解压到临时缓存并返回 ext dict（并发请求合并到同一次解压）。在后台线程里调用。"""
        while True:
            with self.lock:
                f = self.files.get(fid)
                if not f:
                    return None
                ext = self._valid_extract(f)
                if ext:
                    return ext
                ev = self.extract_jobs.get(fid)
                if ev is None:
                    ev = self.extract_jobs[fid] = threading.Event()
                    path, kind = f["path"], f["kind"]
                    pwd = self.passwords.get(fid)
                    leased_now = self.extract_leases.get(fid, 0) > 0
                    break
            ev.wait()
        dest = os.path.join(self.tmp, fid, ("src_" + uuid.uuid4().hex[:6]) if leased_now else "src")
        evicted = []
        try:
            mtime = os.path.getmtime(path)
            if not leased_now:
                shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(dest, exist_ok=True)
            _, members = pipeline.scan_container(path, kind, dest,
                                                 log=self._preview_log(fid), password=pwd)
            pub = _public_members(members)
            file_ev = None
            with self.lock:
                ff = self.files.get(fid)
                if ff is None:
                    evicted.append(dest)
                    return None
                old_ext = ff.get("extract")
                if old_ext and old_ext.get("dir") and old_ext["dir"] != dest:
                    if self.extract_leases.get(fid, 0) > 0:
                        self._deferred_rm.setdefault(fid, []).append(old_ext["dir"])
                    else:
                        evicted.append(old_ext["dir"])
                ext = {"mtime": mtime, "dir": dest, "members": members}
                ff["extract"] = ext
                ff["members"] = pub
                if ff.get("need_password") or (ff.get("status") == "error" and _pw_kind(ff.get("error"))):
                    ff["need_password"] = None
                    if ff.get("status") == "error" and _pw_kind(ff.get("error")):
                        ff["status"] = "pending"
                        ff["error"] = None
                    file_ev = self._entry(ff)
                if fid in self.extract_order:
                    self.extract_order.remove(fid)
                self.extract_order.append(fid)
                evicted.extend(self._evict_extracts_locked(keep_fid=fid))
            if file_ev is not None:
                self.emit(type="file", file=file_ev)
            self.emit(type="members", file=fid, members=pub)
            return ext
        except archive.PasswordError as e:
            shutil.rmtree(dest, ignore_errors=True)
            pw = _pw_kind(e)
            if pw == "wrong":
                with self.lock:
                    self.passwords.pop(fid, None)
            self._update(fid, need_password=pw)
            raise
        except Exception:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        finally:
            for d in evicted:
                shutil.rmtree(d, ignore_errors=True)
            with self.lock:
                self.extract_jobs.pop(fid, None)
                ev.set()

    def archive_members(self, fid):
        """扫描压缩包 / unitypackage 里的模型目录：已缓存直接返回，否则后台解压并推 members 事件。"""
        with self.lock:
            f = self.files.get(fid)
            if not f:
                return {"error": "no such file"}
            if f["kind"] not in pipeline.CONTAINERS:
                return {"members": [], "ready": True}
            if f.get("members") is not None:
                return {"members": f["members"], "ready": True}
            if fid in self.extract_jobs:
                return {"pending": True}

        def work():
            try:
                self._extract_sync(fid)
            except Exception as e:  # noqa: BLE001
                pw = _pw_kind(e)
                err = "%s: %s" % (type(e).__name__, e)
                self._log_failure(err, traceback.format_exc(), fid, pw=pw, prefix="[预览] ")
                self.emit(type="members", file=fid, error=err, error_en=logtext.to_en(err), need_password=pw)

        threading.Thread(target=work, daemon=True).start()
        return {"pending": True}

    # ---------------------------------------------------------- preview --
    @staticmethod
    def _find_member(members, want):
        if not members:
            return None
        if want:
            for m in members:
                if m["rel"] == want or m["name"] == want:
                    return m
            return None
        return _default_member(members)

    def _run_vrm_preview(self, fid, key, opts, out_dir, member_info=None, src=None, keep_limit=None):
        """后台线程体：生成单个文件或单个容器成员的临时 VRM 并更新缓存 / 推送事件。"""
        member_rel = member_info["rel"] if member_info else None
        model_hint = member_info["name"] if member_info else None
        try:
            self.emit(type="preview_busy", file=fid)
            os.makedirs(out_dir, exist_ok=True)
            with self.lock:
                f = self.files.get(fid)
                if f is None:
                    shutil.rmtree(out_dir, ignore_errors=True)
                    return
                edits = self.edits_for(f)
            forced = False
            pv_log = self._preview_log(fid)
            if member_info is not None:
                res = pipeline.convert_member(member_info, out_dir, opts,
                                              log=pv_log, edits=edits)
                if not res and opts["vrm"].get("avatar_only"):
                    self.log("预览：未找到人物模型，忽略「只转换人物」生成预览", "info", fid)
                    opts = dict(opts, vrm=dict(opts["vrm"], avatar_only=False))
                    forced = True
                    res = pipeline.convert_member(member_info, out_dir, opts,
                                                  log=pv_log, edits=edits)
            else:
                res = pipeline.convert_file(src, opts, log=pv_log,
                                            out_dir=out_dir, edits=edits)
                if not res and opts["vrm"].get("avatar_only"):
                    # 里面没有人物（道具、只有衣服），被「只转换人物」跳过了：预览还是转一份来看
                    self.log("预览：未找到人物模型，忽略「只转换人物」生成预览", "info", fid)
                    opts = dict(opts, vrm=dict(opts["vrm"], avatar_only=False))
                    forced = True
                    res = pipeline.convert_file(src, opts, log=pv_log,
                                                out_dir=out_dir, edits=edits)
            vrm = [p for p in res if p.lower().endswith(".vrm")][-1]
            url = self._outputs([vrm])[0]["url"]
            model = model_hint or vrm_edit.model_key(vrm)
            evict = []
            with self.lock:
                self.preview_jobs.discard(key)
                ff = self.files.get(fid)
                if ff is None:
                    evict.append(out_dir)
                else:
                    cache = ff.setdefault("previews", {})
                    cache[key] = (url, vrm, out_dir, forced)
                    limit = keep_limit or _PREVIEW_KEEP
                    # 只留最近几份：更早的连同临时文件夹一起删（正在用的总在最后，删不到）
                    for old in list(cache)[:-limit]:
                        evict.append(cache.pop(old)[2])
                    show = (ff.get("preview_want") == key)
                    if show:
                        ff["preview"], ff["preview_path"] = url, vrm
            for d in evict:
                shutil.rmtree(d, ignore_errors=True)
            if ff is not None and show:
                self.emit(type="preview", file=fid,
                          **_pv_res(url, os.path.basename(vrm), "preview", member=member_rel, model=model))
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.preview_jobs.discard(key)
            err = "%s: %s" % (type(e).__name__, e)
            self._log_failure(err, traceback.format_exc(), fid, prefix="[预览] ")
            self.emit(type="preview", file=fid, error=err, error_en=logtext.to_en(err))

    def _start_vrm_preview(self, fid, f, src, opts, member_info=None, keep_limit=None):
        """查临时 VRM 缓存，命中直接返回结果 dict，未命中起后台转换并返回 {"pending": True}。需在 self.lock 内调用。"""
        member_rel = member_info["rel"] if member_info else None
        run_opts = self._with_rules_dir(opts)
        try:
            key = _preview_key(src, opts, member=member_rel, rules_sig=self.rules_sig)
        except OSError:
            return {"error": "file not found"}
        f["preview_want"] = key
        cache = f.setdefault("previews", {})
        if key in cache and os.path.isfile(cache[key][1]):
            url, vrm = cache[key][:2]
            cache[key] = cache.pop(key)          # 刚用过的排到最后，清理时最后删
            f["preview"], f["preview_path"] = url, vrm
            model = member_info["name"] if member_info else vrm_edit.model_key(vrm)
            return _pv_res(url, os.path.basename(vrm), "preview", member=member_rel, model=model)
        if key in self.preview_jobs:
            return {"pending": True}
        self.preview_jobs.add(key)
        out_dir = os.path.join(self.tmp, fid, hashlib.md5(key.encode("utf-8")).hexdigest()[:10])
        threading.Thread(
            target=self._run_vrm_preview,
            args=(fid, key, run_opts, out_dir, member_info, src, keep_limit),
            daemon=True,
        ).start()
        return {"pending": True}

    def _file_url(self, path):
        return "/file/%s/%s" % (self.token_for(path), urllib.parse.quote(os.path.basename(path)))

    def _run_pmx_preview(self, fid, key, opts, out_dir, member_info=None, src=None, keep_limit=None,
                         source_tag="preview"):
        """后台线程体：生成原始 PMX 直通预览 GLB（不做 VRM 修正）并更新缓存 / 推送事件。"""
        member_rel = member_info["rel"] if member_info else None
        model_hint = member_info["name"] if member_info else None
        try:
            self.emit(type="preview_busy", file=fid)
            os.makedirs(out_dir, exist_ok=True)
            with self.lock:
                if self.files.get(fid) is None:
                    shutil.rmtree(out_dir, ignore_errors=True)
                    return
            pv_log = self._preview_log(fid)
            if member_info is not None:
                m_path = member_info["path"]
                m_kind = member_info.get("kind") or pipeline.classify(m_path)
                if m_kind == "pmx":
                    pmx_path = m_path
                else:
                    pmxs = pipeline.to_pmx(m_path, m_kind, os.path.join(out_dir, "pmx"), opts, pv_log)
                    pmx_path = pmxs[-1]
            else:
                s_kind = pipeline.classify(src)
                if s_kind == "pmx":
                    pmx_path = src
                else:
                    pmxs = pipeline.to_pmx(src, s_kind, os.path.join(out_dir, "pmx"), opts, pv_log)
                    pmx_path = pmxs[-1]
            display_name = os.path.basename(pmx_path)
            stem = _safe_name(model_hint or os.path.splitext(display_name)[0])
            glb_path = os.path.join(out_dir, stem + ".glb")
            pmx_preview.build_glb(pmx_path, glb_path, log=pv_log, threads=parallel.threads())
            url = self._file_url(glb_path)
            model = model_hint or vrm_edit.model_key(pmx_path)
            evict = []
            with self.lock:
                self.preview_jobs.discard(key)
                ff = self.files.get(fid)
                if ff is None:
                    evict.append(out_dir)
                else:
                    cache = ff.setdefault("previews", {})
                    cache[key] = (url, glb_path, out_dir, False, display_name)
                    limit = keep_limit or _PREVIEW_KEEP
                    for old in list(cache)[:-limit]:
                        evict.append(cache.pop(old)[2])
                    show = (ff.get("preview_want") == key)
                    if show:
                        ff["preview"] = url
                        ff["preview_path"] = None
            for d in evict:
                shutil.rmtree(d, ignore_errors=True)
            if ff is not None and show:
                self.emit(type="preview", file=fid,
                          **_pv_res(url, display_name, source_tag, member=member_rel, model=model, kind="pmx"))
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.preview_jobs.discard(key)
            err = "%s: %s" % (type(e).__name__, e)
            self._log_failure(err, traceback.format_exc(), fid, prefix="[预览] ")
            self.emit(type="preview", file=fid, error=err, error_en=logtext.to_en(err))

    def _start_pmx_preview(self, fid, f, src, opts, member_info=None, keep_limit=None, source_tag="preview"):
        """查 PMX 直通预览 GLB 缓存，命中直接返回结果 dict，未命中起后台线程。需在 self.lock 内调用。"""
        member_rel = member_info["rel"] if member_info else None
        key_src = member_info["path"] if (member_info and member_info.get("kind") == "pmx") else src
        try:
            key = _preview_key(key_src, opts, member=member_rel, mode="pmx")
        except OSError:
            return {"error": "file not found"}
        f["preview_want"] = key
        cache = f.setdefault("previews", {})
        if key in cache and os.path.isfile(cache[key][1]):
            entry = cache[key]
            url, glb = entry[0], entry[1]
            display_name = entry[4] if len(entry) > 4 else os.path.basename(key_src)
            cache[key] = cache.pop(key)
            f["preview"] = url
            f["preview_path"] = None
            model = (member_info["name"] if member_info else None) or vrm_edit.model_key(display_name)
            return _pv_res(url, display_name, source_tag, member=member_rel, model=model, kind="pmx")
        if key in self.preview_jobs:
            return {"pending": True}
        self.preview_jobs.add(key)
        out_dir = os.path.join(self.tmp, fid, hashlib.md5(key.encode("utf-8")).hexdigest()[:10])
        threading.Thread(
            target=self._run_pmx_preview,
            args=(fid, key, opts, out_dir, member_info, src, keep_limit, source_tag),
            daemon=True,
        ).start()
        return {"pending": True}

    def _resolve_container_member(self, fid, f, ext, member, opts, force_temp=False, want_pmx=False):
        """容器已解压时解析要预览的成员（跟随当前目标：VRM 模式优先正式 VRM，PMX 模式原样预览 PMX）。需在 self.lock 内调用。"""
        members = ext["members"]
        want = member or f.get("active_member")
        m = self._find_member(members, want)
        if m is None and member:
            return {"error": "file not found"}
        if m is None:
            m = _default_member(members)
        if m is None:
            return {"error": "file not found"}
        f["active_member"] = m["rel"]
        keep = max(_PREVIEW_KEEP, min(8, len(members)))
        if want_pmx:
            if not force_temp:
                out_pmx = next((o for o in f["outputs"] if o.get("kind") == "pmx"
                                and os.path.isfile(o["path"]) and vrm_edit.model_key(o["path"]) == m["name"]), None)
                if out_pmx:
                    mi = {"rel": m["rel"], "name": m["name"], "path": out_pmx["path"], "kind": "pmx"}
                    return self._start_pmx_preview(fid, f, out_pmx["path"], opts, member_info=mi,
                                                   keep_limit=keep, source_tag="output")
            tag = "output" if m["kind"] == "pmx" else "preview"
            return self._start_pmx_preview(fid, f, f["path"], opts, member_info=m, keep_limit=keep, source_tag=tag)
        if not force_temp:
            out_vrm = next((o for o in f["outputs"] if o.get("url") and vrm_edit.model_key(o["path"]) == m["name"]), None)
            if out_vrm:
                f["preview_want"] = ("output", out_vrm["path"])
                return _pv_res(out_vrm["url"], out_vrm["name"], "output", member=m["rel"], model=m["name"])
        return self._start_vrm_preview(fid, f, f["path"], opts, member_info=m, keep_limit=keep)

    def preview(self, fid, output=None, member=None, force_temp=False):
        """→ {"url", "name", "source", "kind", "model", …} 立即可看；或 {"pending": True}（后台完成后发 preview 事件）。

        预览形态跟随当前「转换成」目标：
          * VRM 1.0 / 0.x 模式：一律看 VRM 预览（即使点了旧的 .pmx 输出链接也转成 VRM 展示）；
          * 只转 PMX 模式：一律看原样 PMX 直通 GLB 预览（不做朝向/绕序/T-pose/VRM 修正；直接拖入的 .vrm 仍看 VRM）。
        """
        with self.lock:
            f = self.files.get(fid)
            if not f:
                return {"error": "no such file"}
            if f["kind"] == "vrm":
                return _pv_res(self._outputs([f["path"]])[0]["url"], f["name"],
                               "output", model=vrm_edit.model_key(f["path"]))
            self._refresh_rules()
            want_pmx = (self.opts.get("target") == "pmx")
            opts = json.loads(json.dumps(self.opts))
            opts["target"] = "pmx" if want_pmx else "vrm"
            outs = f["outputs"]

            # 1) 指定了 output 序号
            if output is not None:
                if not (0 <= int(output) < len(outs)) or not outs[int(output)].get("previewable"):
                    return {"error": "not previewable"}
                o = outs[int(output)]
                m_key = vrm_edit.model_key(o["path"])
                matched = next((m for m in (f.get("members") or []) if m["name"] == m_key), None)
                mem_rel = matched["rel"] if matched else None
                if matched:
                    f["active_member"] = mem_rel
                if want_pmx:
                    if o.get("kind") == "pmx" and not force_temp:
                        if not os.path.isfile(o["path"]):
                            return {"error": "file not found"}
                        mi = {"rel": mem_rel, "name": m_key, "path": o["path"], "kind": "pmx"} if mem_rel else None
                        return self._start_pmx_preview(fid, f, o["path"], opts, member_info=mi, source_tag="output")
                    # 强制刷新或点了旧 VRM 输出：回落到源文件/容器成员按 PMX 模式预览
                    if f["kind"] in pipeline.CONTAINERS:
                        ext = self._valid_extract(f)
                        if ext:
                            return self._resolve_container_member(fid, f, ext, mem_rel or m_key, opts,
                                                                  force_temp=force_temp, want_pmx=True)
                        member = mem_rel or m_key
                        output = None
                    else:
                        tag = "output" if f["kind"] == "pmx" else "preview"
                        return self._start_pmx_preview(fid, f, f["path"], opts, source_tag=tag)
                else:
                    if o.get("url") and not force_temp:
                        f["preview_want"] = ("output", o["path"])
                        return _pv_res(o["url"], o["name"], "output", member=mem_rel, model=m_key)
                    if o.get("url") and force_temp:
                        # 强制重生成临时 VRM：必须从源文件（或容器对应成员）重转，不能把 .vrm 当作输入
                        if f["kind"] in pipeline.CONTAINERS:
                            ext = self._valid_extract(f)
                            if ext:
                                return self._resolve_container_member(fid, f, ext, mem_rel or m_key, opts, force_temp=True)
                            member = mem_rel or m_key
                            output = None
                        else:
                            pmxs = [x for x in outs if x.get("kind") == "pmx" and os.path.isfile(x["path"])]
                            src = pmxs[-1]["path"] if pmxs else f["path"]
                            return self._start_vrm_preview(fid, f, src, opts)
                    if output is not None:
                        if not os.path.isfile(o["path"]):
                            return {"error": "file not found"}
                        return self._start_vrm_preview(fid, f, o["path"], opts)

            # 2) 压缩包 / unitypackage
            if f["kind"] in pipeline.CONTAINERS:
                ext = self._valid_extract(f)
                if ext:
                    return self._resolve_container_member(fid, f, ext, member, opts,
                                                          force_temp=force_temp, want_pmx=want_pmx)
                if not want_pmx:
                    vrms = [o for o in outs if o.get("url")] if not force_temp else []
                    if vrms:
                        want = member or f.get("active_member")
                        matched_m = self._find_member(f.get("members") or [], want) if want else None
                        pick = None
                        if matched_m:
                            pick = next((o for o in vrms if vrm_edit.model_key(o["path"]) == matched_m["name"]), None)
                        elif member:
                            pick = next((o for o in vrms if vrm_edit.model_key(o["path"]) == member), None)
                        elif not member:
                            pick = vrms[0]
                        if pick:
                            mk = vrm_edit.model_key(pick["path"])
                            mm = matched_m or next((m for m in (f.get("members") or []) if m["name"] == mk), None)
                            if mm:
                                f["active_member"] = mm["rel"]
                            f["preview_want"] = ("output", pick["path"])
                            return _pv_res(pick["url"], pick["name"], "output",
                                           member=mm["rel"] if mm else None, model=mk)
                else:
                    pmxs = [o for o in outs if o.get("kind") == "pmx" and os.path.isfile(o["path"])] if not force_temp else []
                    if pmxs:
                        want = member or f.get("active_member")
                        matched_m = self._find_member(f.get("members") or [], want) if want else None
                        pick = None
                        if matched_m:
                            pick = next((o for o in pmxs if vrm_edit.model_key(o["path"]) == matched_m["name"]), None)
                        elif member:
                            pick = next((o for o in pmxs if vrm_edit.model_key(o["path"]) == member), None)
                        elif not member:
                            pick = pmxs[0]
                        if pick:
                            mk = vrm_edit.model_key(pick["path"])
                            mm = matched_m or next((m for m in (f.get("members") or []) if m["name"] == mk), None)
                            if mm:
                                f["active_member"] = mm["rel"]
                            mi = {"rel": mm["rel"], "name": mk, "path": pick["path"], "kind": "pmx"} if mm else None
                            return self._start_pmx_preview(fid, f, pick["path"], opts, member_info=mi, source_tag="output")
                # 尚未解压缓存：后台解压后再对单个成员生成预览
                rsig = "" if want_pmx else self.rules_sig
                run_opts = opts if want_pmx else self._with_rules_dir(opts)
                mode = "pmx" if want_pmx else "vrm"
                want_token = ("extract", mode, fid, member or f.get("active_member"),
                              _opts_sig(opts, mode), rsig, bool(force_temp))
                f["preview_want"] = want_token
                if want_token in self.preview_jobs:
                    return {"pending": True}
                self.preview_jobs.add(want_token)
                req_member = member

                def work_container():
                    keep_key = None
                    pmx_tag = "preview"
                    try:
                        self.emit(type="preview_busy", file=fid, stage="extract")
                        ext_now = self._extract_sync(fid)
                        if ext_now is None:
                            return
                        with self.lock:
                            ff = self.files.get(fid)
                            if ff is None or ff.get("preview_want") != want_token:
                                return
                            members = ext_now["members"]
                            m = self._find_member(members, req_member or ff.get("active_member"))
                            if m is None and req_member:
                                raise FileNotFoundError(req_member)
                            if m is None:
                                m = _default_member(members)
                            ff["active_member"] = m["rel"]
                            res_ev = None
                            if want_pmx:
                                out_pmx = (None if force_temp else next(
                                    (o for o in ff["outputs"] if o.get("kind") == "pmx"
                                     and os.path.isfile(o["path"]) and vrm_edit.model_key(o["path"]) == m["name"]), None))
                                pmx_m = ({"rel": m["rel"], "name": m["name"], "path": out_pmx["path"], "kind": "pmx"}
                                         if out_pmx else m)
                                pmx_tag = "output" if (out_pmx or m["kind"] == "pmx") else "preview"
                                key_src = pmx_m["path"] if pmx_m["kind"] == "pmx" else ff["path"]
                                key = _preview_key(key_src, opts, member=m["rel"], mode="pmx")
                                ff["preview_want"] = key
                                cache = ff.setdefault("previews", {})
                                if key in cache and os.path.isfile(cache[key][1]):
                                    entry = cache[key]
                                    url = entry[0]
                                    disp = entry[4] if len(entry) > 4 else os.path.basename(key_src)
                                    cache[key] = cache.pop(key)
                                    ff["preview"], ff["preview_path"] = url, None
                                    res_ev = _pv_res(url, disp, pmx_tag, member=m["rel"], model=m["name"], kind="pmx")
                                elif key not in self.preview_jobs:
                                    self.preview_jobs.add(key)
                                    keep_key = key
                                    m = pmx_m
                                    out_dir = os.path.join(self.tmp, fid,
                                                           hashlib.md5(key.encode("utf-8")).hexdigest()[:10])
                                    keep_limit = max(_PREVIEW_KEEP, min(8, len(members)))
                            else:
                                out_vrm = (None if force_temp else next(
                                    (o for o in ff["outputs"] if o.get("url")
                                     and vrm_edit.model_key(o["path"]) == m["name"]), None))
                                if out_vrm:
                                    ff["preview_want"] = ("output", out_vrm["path"])
                                    res_ev = _pv_res(out_vrm["url"], out_vrm["name"], "output",
                                                     member=m["rel"], model=m["name"])
                                else:
                                    key = _preview_key(ff["path"], opts, member=m["rel"], rules_sig=rsig)
                                    ff["preview_want"] = key
                                    cache = ff.setdefault("previews", {})
                                    if key in cache and os.path.isfile(cache[key][1]):
                                        url, vrm = cache[key][:2]
                                        cache[key] = cache.pop(key)
                                        ff["preview"], ff["preview_path"] = url, vrm
                                        res_ev = _pv_res(url, os.path.basename(vrm), "preview",
                                                         member=m["rel"], model=m["name"])
                                    elif key not in self.preview_jobs:
                                        self.preview_jobs.add(key)
                                        keep_key = key
                                        out_dir = os.path.join(self.tmp, fid,
                                                               hashlib.md5(key.encode("utf-8")).hexdigest()[:10])
                                        keep_limit = max(_PREVIEW_KEEP, min(8, len(members)))
                        if res_ev is not None:
                            self.emit(type="preview", file=fid, **res_ev)
                        elif keep_key is not None:
                            with self.lock:
                                self.preview_jobs.discard(want_token)
                            if want_pmx:
                                self._run_pmx_preview(fid, keep_key, run_opts, out_dir,
                                                      member_info=m, keep_limit=keep_limit, source_tag=pmx_tag)
                            else:
                                self._run_vrm_preview(fid, keep_key, run_opts, out_dir,
                                                      member_info=m, keep_limit=keep_limit)
                            return
                    except Exception as e:  # noqa: BLE001
                        pw = _pw_kind(e)
                        err = "%s: %s" % (type(e).__name__, e)
                        self._log_failure(err, traceback.format_exc(), fid, pw=pw, prefix="[预览] ")
                        self.emit(type="preview", file=fid, error=err, error_en=logtext.to_en(err), need_password=pw)
                    finally:
                        with self.lock:
                            self.preview_jobs.discard(want_token)

                threading.Thread(target=work_container, daemon=True).start()
                return {"pending": True}

            # 3) 单文件格式（PMX / FBX / uemodel / psk / xps）
            if want_pmx:
                if f["kind"] == "pmx":
                    return self._start_pmx_preview(fid, f, f["path"], opts, source_tag="output")
                pmxs = [o for o in outs if o.get("kind") == "pmx" and os.path.isfile(o["path"])] if not force_temp else []
                if pmxs:
                    return self._start_pmx_preview(fid, f, pmxs[-1]["path"], opts, source_tag="output")
                return self._start_pmx_preview(fid, f, f["path"], opts, source_tag="preview")
            vrms = [o for o in outs if o.get("url")] if not force_temp else []
            if vrms:
                f["preview_want"] = ("output", vrms[-1]["path"])
                return _pv_res(vrms[-1]["url"], vrms[-1]["name"], "output",
                               model=vrm_edit.model_key(vrms[-1]["path"]))
            pmxs = [o for o in outs if o.get("kind") == "pmx" and os.path.isfile(o["path"])]
            src = pmxs[-1]["path"] if pmxs else f["path"]
            return self._start_vrm_preview(fid, f, src, opts)

    # ------------------------------------------------------------- tune --
    def _tune_targets(self, f):
        """这个文件已有的 VRM：正式输出的 + 当前预览和各成员的临时预览缓存（去重）。"""
        seen, out = set(), []

        def add(p):
            if p and p.lower().endswith(".vrm") and os.path.isfile(p):
                k = os.path.normcase(os.path.abspath(p))
                if k not in seen:
                    seen.add(k)
                    out.append(p)

        # 当前正在查看临时预览（如按新规则刷新后）时，优先让 Tune 读取 preview_path，与画面保持一致
        want = f.get("preview_want")
        prefer_pv = bool(want) and not (isinstance(want, tuple) and want[0] == "output")
        if prefer_pv:
            add(f.get("preview_path"))
        for o in f["outputs"]:
            add(o["path"])
        add(f.get("preview_path"))
        for item in reversed(list((f.get("previews") or {}).values())):
            if len(item) >= 2:
                add(item[1])
        return out

    def tune_info(self, fid, model=None):
        """model：预览里显示的模型（vrm_edit.model_key），一个包里有几个模型时按它取信息和缩略图。"""
        with self.lock:
            f = self.files.get(fid)
            if not f:
                return {"error": "no such file"}
            if f["kind"] not in pipeline.CONVERTIBLE:
                return {"editable": False}
            targets = self._tune_targets(f)
            edits = self.edits_for(f)
            is_container = f["kind"] in pipeline.CONTAINERS
        if not targets:
            return {"editable": True, "ready": False, "model": model, "edits": vrm_edit.for_model(edits, model)}
        if model:
            matched = [p for p in targets if vrm_edit.model_key(p) == model]
            if matched:
                targets = matched
            elif is_container:
                return {"editable": True, "ready": False, "model": model, "edits": vrm_edit.for_model(edits, model)}
            else:
                targets.sort(key=lambda p: vrm_edit.model_key(p) != model)
        try:
            info = vrm_edit.describe(targets[0])
        except (OSError, ValueError) as e:
            return {"error": str(e), "error_en": logtext.to_en(str(e))}
        key = vrm_edit.model_key(targets[0])
        th = vrm_edit.thumb_for(edits, targets[0])
        own = (edits.get("thumbnails") or {}).get(key)
        auto = own.get("auto") if own else edits.get("thumbnail_auto")
        ok = bool(th and os.path.isfile(th))
        info.update(editable=True, ready=True, edits=vrm_edit.for_model(edits, key), model=key,
                    thumbnail_auto=bool(ok and auto),
                    thumbnail=("/file/%s/thumb.png" % self.token_for(th)) if ok else None)
        return info

    def tune_save(self, fid, edits, done_msg=None, only=None, keep_thumbs=True, model=None):
        """only：只套到这些模型（model_key）的 VRM 上。keep_thumbs：edits 里没有缩略图时沿用已存的
        （缩略图单独由 tune_thumb 设置）。model：多模型容器里保存单个模型的调整（互不串扰）。"""
        with self.lock:
            f = self.files.get(fid)
            if not f or f["kind"] not in pipeline.CONVERTIBLE:
                return {"error": "no such file"}
            key = self._key(f)
            old = self.edits.get(key) or {}
            all_targets = self._tune_targets(f)
            multi = bool(model) and (
                len(f.get("members") or ()) > 1
                or len({vrm_edit.model_key(p) for p in all_targets}) > 1
                or isinstance(old.get("models"), dict)
            )
            if multi:
                saved = copy.deepcopy(old)
                per = {k: v for k, v in (edits or {}).items() if k in vrm_edit._MODEL_FIELDS}
                models = dict(saved.get("models") or {})
                has_top = any(saved.get(k) for k in vrm_edit._MODEL_FIELDS)
                if vrm_edit.is_empty(per):
                    if has_top:
                        models[model] = {}
                    else:
                        models.pop(model, None)
                else:
                    models[model] = per
                if models:
                    saved["models"] = models
                else:
                    saved.pop("models", None)
                if not keep_thumbs:
                    for k in ("thumbnail", "thumbnail_auto", "thumbnails"):
                        if k in (edits or {}):
                            saved[k] = edits[k]
                        else:
                            saved.pop(k, None)
                edits_store = saved
                if only is None:
                    only = [model]
            else:
                edits_store = dict(edits or {})
                if keep_thumbs:
                    for k in ("thumbnail", "thumbnail_auto", "thumbnails"):
                        if k not in edits_store and old.get(k):
                            edits_store[k] = old[k]
            if vrm_edit.is_empty(edits_store):
                self.edits.pop(key, None)
            else:
                self.edits[key] = edits_store
            self._save_edits()
            targets = [p for p in all_targets if only is None or vrm_edit.model_key(p) in only]
        applied = []
        for p in targets:
            try:
                vrm_edit.apply(p, edits_store)
                applied.append(p)
            except Exception as e:  # noqa: BLE001
                self.log("调整写入 %s 失败：%s" % (os.path.basename(p), e), "err", fid)
        if applied:
            self.log((done_msg or "调整已写入 %s") % "、".join(os.path.basename(p) for p in applied), "ok", fid)
        self._update(fid)
        return {"ok": True, "applied": len(applied)}

    def tune_thumb(self, fid, data, auto=False, model=None):
        """data：PNG data URL；空 = 去掉缩略图。model：给哪个模型（vrm_edit.model_key；不给 = 第一个）。

        缩略图按模型存（edits["thumbnails"]），一个包里几个模型各用各的，只写进那个模型的 VRM。
        auto：转换后自动截的（界面的「自动生成缩略图」）。记成 auto，下次转换后重新截；
        用户自己给这个模型设过缩略图（不是 auto）时不覆盖。
        """
        with self.lock:
            f = self.files.get(fid)
            if not f or f["kind"] not in pipeline.CONVERTIBLE:
                return {"error": "no such file"}
            edits = self.edits_for(f)
            keys = list(dict.fromkeys(vrm_edit.model_key(p) for p in self._tune_targets(f)))
            model = model or (keys[0] if keys else os.path.splitext(f["name"])[0])
            ths = edits.setdefault("thumbnails", {})
            legacy, legacy_auto = edits.pop("thumbnail", None), edits.pop("thumbnail_auto", None)
            if legacy:                      # 旧版按文件存的一张：分给各个模型，以后都按模型存
                for k in keys + [model]:
                    ths.setdefault(k, {"path": legacy, "auto": bool(legacy_auto)})
            cur = ths.get(model) or {}
            if auto and (not data or (cur.get("path") and not cur.get("auto"))):
                return {"skipped": True}
            path = None
            if data:
                os.makedirs(EDITS_DIR, exist_ok=True)
                name = hashlib.md5(("%s|%s" % (self._key(f), model)).encode("utf-8")).hexdigest()[:16]
                path = os.path.join(EDITS_DIR, name + ".png")
                with open(path, "wb") as fh:
                    fh.write(base64.b64decode(data.split(",", 1)[1]))
                ths[model] = {"path": path, "auto": bool(auto)}
            else:
                ths.pop(model, None)
            old = cur.get("path")
            if (old and old != path and os.path.dirname(os.path.abspath(old)) == os.path.abspath(EDITS_DIR)
                    and not any((t or {}).get("path") == old for t in ths.values())):
                try:
                    os.remove(old)
                except OSError:
                    pass
            if not ths:
                del edits["thumbnails"]
        r = self.tune_save(fid, edits, done_msg="缩略图已自动生成并写入 %s" if auto else None,
                           only=[model], keep_thumbs=False)
        if path:
            r["thumbnail"] = "/file/%s/thumb.png?t=%d" % (self.token_for(path), int(time.time() * 1000))
        return r

    # ---------------------------------------------------------- dialogs --
    def pick(self, folder=False, output=False, uemodel=False):
        """系统对话框。pywebview 窗口用它自己的；浏览器模式起一个原生对话框子进程。"""
        if self.window is not None:
            import webview
            if folder or output:
                r = self.window.create_file_dialog(webview.FOLDER_DIALOG)
            elif uemodel:
                r = self.window.create_file_dialog(
                    webview.OPEN_DIALOG, file_types=("UEFormat (*.uemodel)", "All files (*.*)"))
            else:
                r = self.window.create_file_dialog(
                    webview.OPEN_DIALOG, allow_multiple=True,
                    file_types=("Models (*.pmx;*.vrm;*.zip;*.7z;*.rar;*.tar;*.tgz;*.gz;*.bz2;*.xz;*.fbx;*.unitypackage;*.uemodel;*.psk;*.pskx;*.xps)",
                                "All files (*.*)"))
            return list(r or [])
        mode = "folder" if (folder or output) else ("uemodel" if uemodel else "files")
        cmd = ([sys.executable, "--dialog", mode] if getattr(sys, "frozen", False)
               else [sys.executable, os.path.join(HERE, "app.py"), "--dialog", mode])
        try:
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            r = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=600, env=env)
            return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else []
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []

    def pick_ue_ref(self):
        """uemodel 对齐参考：拆开导出的部件按这个整身模型的骨架对齐。

        对齐是单向的（把部件搬进参考的空间），选反了（拿部件当参考）整个模型会掉下去十几单位，
        所以先看参考的骨架铺开有多大：整身通常 >120 cm，局部空间的部件只有几十 cm。
        """
        r = self.pick(uemodel=True)
        if not r:
            return {"path": ""}
        out = {"path": r[0]}
        try:
            from formats import uemodelio
            spread = uemodelio.bone_spread(uemodelio.read_uemodel(r[0]))
            if spread and spread < 120.0:
                out["warn"] = "%.0f" % spread
        except Exception:  # noqa: BLE001  读不了就交给转换阶段处理
            pass
        return out

    def reveal(self, path):
        if not path or not os.path.exists(path):
            return False
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path])
            else:
                subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])
            return True
        except OSError:
            return False

    def snapshot(self, name, data, model_url=None):
        folder = None
        with self.lock:
            if model_url and model_url.startswith("/file/"):
                parts = model_url.split("/")
                p = self.tokens.get(parts[2]) if len(parts) > 2 else None
                if p and not p.startswith(self.tmp):
                    folder = os.path.dirname(p)
        folder = folder or os.path.join(os.path.expanduser("~"), "Pictures")
        os.makedirs(folder, exist_ok=True)
        name = "".join(c for c in (name or "vrm") if c not in '\\/:*?"<>|') or "vrm"
        for n in range(1, 1000):
            out = os.path.join(folder, "%s_preview_%02d.png" % (name, n))
            if not os.path.exists(out):
                break
        with open(out, "wb") as f:
            f.write(base64.b64decode(data.split(",", 1)[1]))
        return out

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class Handler(SimpleHTTPRequestHandler):
    backend = None

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def guess_type(self, path):
        if path.endswith((".js", ".mjs")):
            return "text/javascript"
        return super().guess_type(path)

    def translate_path(self, path):
        p = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
        root, rel = (VIEWER, p[len("/viewer/"):]) if p.startswith("/viewer/") else (WEB, p.lstrip("/"))
        parts = [x for x in rel.split("/") if x not in ("", ".", "..")]
        return os.path.join(root, *parts) if parts else os.path.join(root, "index.html")

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        b = self.backend
        b.last_seen = time.time()
        u = urllib.parse.urlsplit(self.path)
        if u.path == "/api/state":
            return self._json(b.state())
        if u.path == "/api/rules":
            return self._json(b.rules_info())
        if u.path == "/api/events":
            after = int(urllib.parse.parse_qs(u.query).get("after", ["0"])[0] or 0)
            return self._json({"events": b.wait_events(after)})
        if u.path == "/api/ping":
            return self._json({})
        if u.path.startswith("/file/"):
            tok = u.path.split("/")[2]
            p = b.tokens.get(tok)
            if not p or not os.path.isfile(p):
                return self.send_error(404)
            size = os.path.getsize(p)
            self.send_response(200)
            self.send_header("Content-Type", "image/png" if p.lower().endswith(".png") else "model/gltf-binary")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with open(p, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)
            return
        return super().do_GET()

    def do_POST(self):
        b = self.backend
        b.last_seen = time.time()
        u = urllib.parse.urlsplit(self.path)
        if u.path == "/api/upload":             # 请求体是文件内容，不是 JSON
            q = urllib.parse.parse_qs(u.query)
            return self._json(b.upload(q.get("key", [""])[0], q.get("path", [""])[0], self.rfile,
                                       int(self.headers.get("Content-Length", 0) or 0)))
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        route = u.path
        if route == "/api/add":
            return self._json({"added": b.add_paths(body.get("paths") or [])})
        if route == "/api/upload/done":
            return self._json({"added": b.upload_done(body.get("items"))})
        if route == "/api/pick":
            return self._json({"added": b.add_paths(b.pick(folder=bool(body.get("folder"))))})
        if route == "/api/pick_ue_ref":
            return self._json(b.pick_ue_ref())
        if route == "/api/pick_output":
            r = b.pick(output=True)
            return self._json({"folder": r[0] if r else ""})
        if route == "/api/remove":
            b.remove(body.get("ids") or [])
            return self._json({})
        if route == "/api/clear":
            b.clear()
            return self._json({})
        if route == "/api/options":
            b.set_options(body.get("opts"), body.get("lang"), body.get("ui"))
            return self._json({"opts": b.opts, "lang": b.lang})
        if route == "/api/convert":
            return self._json({"started": b.convert(body.get("ids"))})
        if route == "/api/stop":
            b.stop()
            return self._json({})
        if route == "/api/preview":
            return self._json(b.preview(body.get("id"), body.get("output"), body.get("member"),
                                        force_temp=bool(body.get("force_temp"))))
        if route == "/api/rules/select":
            return self._json(b.rules_select(body.get("disabled")))
        if route == "/api/rules/reload":
            return self._json(b.rules_reload())
        if route == "/api/rules/open":
            return self._json(b.rules_open())
        if route == "/api/rules/import":
            items = body.get("items") if "items" in body else ([body] if "content" in body else [])
            return self._json(b.rules_import(items))
        if route == "/api/archive/members":
            return self._json(b.archive_members(body.get("id")))
        if route == "/api/archive/password":
            return self._json(b.set_password(body.get("id"), body.get("password"), bool(body.get("all"))))
        if route == "/api/open":
            return self._json({"ok": b.reveal(body.get("path"))})
        if route == "/api/tune":
            return self._json(b.tune_info(body.get("id"), body.get("model")))
        if route == "/api/tune/save":
            return self._json(b.tune_save(body.get("id"), body.get("edits"), model=body.get("model")))
        if route == "/api/tune/thumb":
            return self._json(b.tune_thumb(body.get("id"), body.get("data"), bool(body.get("auto")), body.get("model")))
        if route == "/api/snapshot":
            return self._json({"path": b.snapshot(body.get("name"), body.get("data", ""), body.get("model"))})
        if route == "/api/logs/clear":
            b.clear_logs()
            return self._json({"ok": True})
        if route == "/api/logs/client":
            return self._json(b.log_client(body.get("msg"), body.get("tag", "warn"), body.get("file"), body.get("en")))
        if route == "/api/logs/open":
            return self._json({"ok": b.open_log_file()})
        return self._json({"error": "unknown"}, 404)


_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        ex_type, ex, _ = sys.exc_info()
        if ex_type is not None and issubclass(ex_type, _DISCONNECT_ERRORS):
            return
        tb = traceback.format_exc().rstrip()
        summary = "%s: %s" % (ex_type.__name__, ex) if ex_type is not None else "unknown error"
        backend = getattr(self, "backend", None)
        if backend is not None:
            backend.log("服务器请求异常：%s" % summary, "err")
            if tb:
                write_disk_log(tb, "tb")
        else:
            write_disk_log("服务器请求异常：%s\n%s" % (summary, tb), "err")


def serve(port=0, rules_ui=False):
    """启动后端和 HTTP 服务（后台线程），返回 (backend, server, url)。"""
    import platform
    write_disk_log("=== VRMify %s · %s · Python %s %s ===" % (
        __version__, platform.platform(), platform.python_version(), platform.machine()), "head")
    backend = Backend(rules_ui=rules_ui)
    handler = type("BoundHandler", (Handler,), {"backend": backend})
    srv = _HTTPServer(("127.0.0.1", port), handler)
    srv.backend = backend
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return backend, srv, "http://127.0.0.1:%d/" % srv.server_address[1]
