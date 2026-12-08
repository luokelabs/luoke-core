"""已装配件：读各 .app 里的配件清单（V1 §8），以及组件配件的命令行（螺壳记忆的 ui）。"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

from . import apps, procs, spawn

MANIFEST_REL = "Contents/Resources/luoke-accessory.json"
PYTHON_REL = "Contents/Resources/python/bin/python3"
MEMORY_BUNDLE_ID = "ai.luoke.memory"


def default_memory_path() -> str:
    home = os.environ.get("LUOKE_HOME") or os.path.expanduser("~/.luoke")
    return os.path.join(home, "mem.db")


def load_manifest(app: str) -> Optional[dict]:
    p = os.path.join(app, MANIFEST_REL)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    if m.get("contract") != 1 or not m.get("accessory") or not m.get("bundle_id"):
        return None
    m["_app"] = app
    return m


DEFAULT_DIRS = [os.path.expanduser("~/Applications"), os.path.expanduser("~/Library/Input Methods")]


def home_is_real() -> bool:
    """HOME 是不是这个账户真正的主目录（没被改到测试目录）。实验室实例据此决定能不能删配件声明的 ~ 下数据。"""
    import pwd
    try:
        real = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return True        # 查不到就当是真的（宁可不删）
    return os.path.realpath(os.path.expanduser("~")) == os.path.realpath(real)


BUNDLED_MEMORY_REL = "Contents/Resources/memory/luoke-accessory.json"   # 螺壳记忆并进主控后，它的清单在主控 .app 里（V1 §6）


def hub_app() -> Optional[str]:
    """主控自己的 .app：自带 Python 在 <app>/Contents/Resources/python/bin/ 下（LUOKE_HUB_APP 可指定，测试用）。开发时用别的 Python 跑就是 None。"""
    env = os.environ.get("LUOKE_HUB_APP")
    if env:
        return env
    exe = os.path.realpath(sys.executable)
    marker = os.sep + os.path.join("Contents", "Resources", "python", "bin") + os.sep
    if marker in exe:
        return exe.split(marker)[0]
    return None


def bundled_memory_lib(app: Optional[str] = None) -> Optional[dict]:
    """主控 .app 里那份 luoke_mem 在哪、什么版本：{"path": site-packages 目录, "version", "python": 自带的解释器}；不是打着记忆的主控（实验室、开发版）就 None。
    配件不再各带一份、直接用这份（10-19 定，luoke-mem 牵头；工具插到 sys.path 最前面再 import，没有就退回自带的兜底那份）。"""
    mem = bundled_memory(app)
    if not mem:
        return None
    hits = sorted(glob.glob(os.path.join(mem["_app"], "Contents", "Resources", "python", "lib", "python3.*", "site-packages", "luoke_mem", "__init__.py")))
    if not hits:
        return None
    out = {"path": os.path.dirname(os.path.dirname(hits[-1])), "version": mem.get("version")}
    py = os.path.join(mem["_app"], "Contents", "Resources", "python", "bin", "python3")
    if os.path.exists(py):
        out["python"] = py      # 不带 Python 的工具（体检是 Swift）用它跑 -m luoke_mem，不用从 path 往上猜布局（luoke-core#17）
    return out


def bundled_memory(app: Optional[str] = None) -> Optional[dict]:
    """主控 .app 里带的螺壳记忆清单；_app 指主控 .app（它和配件 .app 布局一样，命令、空闲任务都用它自带的 Python 跑）。"""
    app = app or hub_app()
    if not app:
        return None
    p = os.path.join(app, BUNDLED_MEMORY_REL)
    try:
        with open(p, encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    if m.get("contract") != 1 or not m.get("accessory") or not m.get("bundle_id"):
        return None
    m["_app"] = app
    m["_bundled"] = True
    return m


def installed(extra_dirs: Optional[list] = None, only: Optional[list] = None, hub: Optional[str] = None, bundled: bool = True,
              signatures: Optional["Signatures"] = None, rejected: Optional[list] = None) -> dict:
    """bundle id → 清单。扫 ~/Applications、~/Library/Input Methods 和指定目录下的 .app；only 给了就只扫它（测试用）。
    主控 .app 里带着螺壳记忆时，记忆以那份为准（盖过 ~/Applications 里旧的螺壳记忆.app，那份在启动时迁走）。
    signatures 给了（正式版、开发实例）：单独安装的 .app 核过签名才收（Signatures），没核过、还在核的都不收；没给（实验室实例、测试）不核。
    名字的规矩：luoke-core 和螺壳里带的应用的名字，单独安装的不能用；两份单独安装的同名，取这一类型该在的目录里那份，还分不出就都不收。
    没收的记进 rejected（只有元数据：路径、bundle id、名字、类型、原因类别）。原因类别 bundled 不算核不过：螺壳里带着同一个 bundle id，
    单独装的旧副本让位，记下来只为日志里看得到。"""
    dirs = list(only) if only is not None else DEFAULT_DIRS + list(extra_dirs or [])
    inside = []
    if bundled and (only is None or hub):
        inside = [m for m in [bundled_memory(hub)] + bundled_helpers(hub) if m]
    taken_names = {"luoke-core"} | {m["accessory"] for m in inside}
    taken_ids = {m["bundle_id"] for m in inside}
    out: dict = {}
    found = []
    for d in dirs:
        for app in sorted(glob.glob(os.path.join(d, "*.app"))):
            before = signature_key(app)
            m = load_manifest(app)
            if not m:
                continue
            if m["bundle_id"] in taken_ids:
                _reject(rejected, m, "bundled")     # 收进螺壳以前单独装的旧副本：以螺壳里带的为准（不算核不过，记下来只为日志里看得到）
                continue
            if m["accessory"] in taken_names:
                _reject(rejected, m, "reserved")
                continue
            if signatures is not None:
                if signature_key(app) != before:
                    _reject(rejected, m, "changed")        # 读清单的时候它在变：这一轮不收，下一轮再看
                    continue
                why = signatures.result(app, m["bundle_id"], before)
                if why == PENDING:
                    continue
                if why:
                    _reject(rejected, m, why)
                    continue
                m["_signed"] = before
                m["_tree"] = signatures.verified_tree(app, before)
            m["_dir_type"] = _dir_type(d)
            found.append(m)
    for m in _unique(found, rejected):
        out[m["bundle_id"]] = m
    for m in inside:
        out[m["bundle_id"]] = m
    return out


def _dir_type(d: str) -> Optional[str]:
    """这个目录是哪一类配件该在的地方：~/Library/Input Methods 是输入法的，~/Applications 是应用的（实验室实例是环境目录里带 .noindex 的同名目录）"""
    base = os.path.basename(os.path.normpath(d))
    if base in ("Input Methods", "Input Methods.noindex"):
        return "input-method"
    if base in ("Applications", "Applications.noindex"):
        return "app"
    return None


def _unique(found: list, rejected: Optional[list]) -> list:
    """同一个名字（或同一个 bundle id）只留一份：取这一类型该在的目录里的那一份；分不出来就都不收"""
    for field in ("accessory", "bundle_id"):
        groups: dict = {}
        for m in found:
            groups.setdefault(m[field], []).append(m)
        keep = []
        for same in groups.values():
            if len(same) > 1:
                home = [m for m in same if m.get("_dir_type") == (m.get("type") or "app")]
                same_kept = home if len(home) == 1 else []
                for m in same:
                    if m not in same_kept:
                        _reject(rejected, m, "duplicate")
                same = same_kept
            keep += same
        found = keep
    return found


def _reject(rejected: Optional[list], m: dict, reason: str) -> None:
    if rejected is not None:
        rejected.append({"path": m.get("_app"), "bundle_id": m.get("bundle_id"), "accessory": m.get("accessory"),
                         "type": m.get("type") or "app", "reason": reason})


# ---- 单独安装的配件：扫到时核签名（H8 静态那层）。核一次 --deep 可能要几秒，结果按文件的 stat 记住，60 秒一次的重扫只看 stat ----
PENDING = "pending"
DEV_ALLOW_FILE = "dev-allow-local.txt"      # 开发版才读：本机自己编的配件（ad-hoc、Apple Development 签的）按 cdhash 放行，一行一个，dev_app.sh --allow-local 写


def _signature_files(app: str) -> list:
    """核过以后换了哪个就要重核：包本身、Contents、Info.plist、清单、签名的资源表、钉着的票据、主程序"""
    contents = os.path.join(app, "Contents")
    files = [app, contents, os.path.join(contents, "Info.plist"), os.path.join(app, MANIFEST_REL),
             os.path.join(contents, "_CodeSignature", "CodeResources"), os.path.join(contents, "CodeResources")]
    exe = (apps.read_plist(os.path.join(contents, "Info.plist")) or {}).get("CFBundleExecutable")
    if isinstance(exe, str) and exe and "/" not in exe:
        files.append(os.path.join(contents, "MacOS", exe))
    return files


def _stat_key(st: os.stat_result, ctime: bool = True) -> tuple:
    """(设备, inode, 类型和权限, 大小, 修改时间, 变更时间)。变更时间（ctime）用户改不回去：原地改了文件、再把 mtime 改回去，ctime 照样变。
    包本身那一层不算 ctime：LaunchServices 打开它时会往上写扩展属性（上次打开的时间），ctime 跟着变，并不是包被改了"""
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns) + ((st.st_ctime_ns,) if ctime else ())


def signature_key(app: str) -> tuple:
    """真实路径和这几个文件的 stat（_stat_key）。60 秒一次的重扫只看它，便宜；包里别的文件（Python 配件的 .py、嵌套的程序）
    靠 tree_key，在起它的程序之前看"""
    out: list = [os.path.realpath(app)]
    for p in _signature_files(app):
        try:
            out.append(_stat_key(os.lstat(p), ctime=p != app))
        except OSError:
            out.append(None)
    return tuple(out)


def tree_key(app: str) -> Optional[str]:
    """整个包里每个文件、目录、链接的相对路径和 stat（_stat_key，带 ctime）的摘要：包里任何一个文件被改、加、删、换都会变。
    核签名前后各算一次（Signatures._run），起空闲任务之前再算一次（signature_unchanged）。只 lstat、不读内容，几千个文件的
    Python 配件也只要几十毫秒。读不全（目录读不了、中途被删）是 None，当变过"""
    root = os.path.realpath(app)
    h = hashlib.sha256()
    failed: list = []
    try:
        h.update(repr(_stat_key(os.lstat(root), ctime=False)).encode())
    except OSError:
        return None
    for d, dirs, files in os.walk(root, onerror=failed.append, followlinks=False):
        dirs.sort()
        for name in sorted(dirs + files):
            p = os.path.join(d, name)
            try:
                st = os.lstat(p)
            except OSError:
                return None
            h.update(repr((os.path.relpath(p, root), _stat_key(st))).encode())
    return None if failed else h.hexdigest()


def signature_unchanged(m: dict) -> bool:
    """收进来以后包没换过、包里也没有哪个文件变过（起它的空闲任务之前看一眼：只看那几个文件的话，核过以后改 .py 照样会被起）；
    没核过签名的清单（螺壳里带的、实验室实例）不管"""
    want = m.get("_signed")
    if want is None:
        return True
    tree = m.get("_tree")
    return signature_key(m["_app"]) == want and tree is not None and tree_key(m["_app"]) == tree


class Signatures:
    """单独安装的配件的签名核验和缓存。result 答 None（核过了）、PENDING（还在核）或原因类别。
    background：放到后台线程核（主控里），核完调 on_change（主控重扫一遍清单）；测试里同步核。
    check：download.check_app，测试可以换。dev_allow：只有开发版给（dev_allowed），正式版是 None。"""

    def __init__(self, check: Optional[Callable] = None, background: bool = False, on_change: Optional[Callable] = None,
                 log: Callable = print, dev_allow: Optional[Callable] = None):
        from . import download
        self.check = check or download.check_app
        self.background = background
        self.on_change = on_change
        self.log = log
        self.dev_allow = dev_allow
        self.lock = threading.Lock()
        self.done: dict = {}          # app 路径 -> (signature_key, 结果, tree_key)
        self.queue: list = []         # 等着核的 (app, bundle_id, key)
        self.checking: Optional[tuple] = None     # 正在核的那一个
        self.worker: Optional[threading.Thread] = None

    def result(self, app: str, bundle_id: str, key: tuple) -> Optional[str]:
        with self.lock:
            hit = self.done.get(app)
            if hit and hit[0] == key:
                return hit[1]
            self.done.pop(app, None)
            if self.background:
                if not any(q[0] == app and q[2] == key for q in self.queue + [self.checking or (None, None, None)]):
                    self.queue.append((app, bundle_id, key))
                if not (self.worker and self.worker.is_alive()):
                    self.worker = threading.Thread(target=self._drain, name="accessory-signatures", daemon=True)
                    self.worker.start()
                return PENDING
        return self._run(app, bundle_id, key)

    def verified_tree(self, app: str, key: tuple) -> Optional[str]:
        """核过的那一刻整个包的 tree_key（result 答 None 以后取，收进清单的 _tree）"""
        with self.lock:
            hit = self.done.get(app)
            return hit[2] if hit and hit[0] == key else None

    def forget(self, app: str) -> None:
        """包里有文件变过（起空闲任务之前发现的）：忘掉这一份的结果，下一次重扫重核"""
        with self.lock:
            self.done.pop(app, None)

    def busy(self) -> bool:
        """还有排着队或正在核的"""
        with self.lock:
            return bool(self.queue) or self.checking is not None

    def wait_idle(self, timeout: float) -> bool:
        """等排着队的、正在核的都核完（最多 timeout 秒）。核完答 True"""
        deadline = time.time() + max(0.0, timeout)
        while self.busy():
            if time.time() >= deadline:
                return False
            time.sleep(0.05)
        return True

    def _drain(self) -> None:
        while True:
            with self.lock:
                if not self.queue:
                    self.worker = self.checking = None
                    return
                app, bundle_id, key = self.checking = self.queue.pop(0)
            self._run(app, bundle_id, key)
            with self.lock:
                self.checking = None
                settled = (self.done.get(app) or (None,))[0] == key
            if settled and self.on_change:      # 核的时候在变的（正在装）不马上重扫：等下一轮 60 秒的重扫，免得一直核
                try:
                    self.on_change()
                except Exception as e:  # noqa: BLE001
                    self.log(f"accessory signature: rescan failed: {e}")

    def _run(self, app: str, bundle_id: str, key: tuple) -> Optional[str]:
        tree = tree_key(app)
        try:
            why = self.check(app, bundle_id)
        except Exception as e:  # noqa: BLE001  核的过程出错一律当没核过
            why = ("unsigned", f"核签名出错：{type(e).__name__}")
        if why and self.dev_allow:
            try:
                if self.dev_allow(app, bundle_id):
                    self.log(f"accessory signature: {bundle_id} at {app} allowed by the dev allow-list ({why[0]})")
                    why = None
            except Exception:  # noqa: BLE001
                pass
        reason = why[0] if why else None
        if signature_key(app) != key or tree is None or tree_key(app) != tree:
            reason = "changed"       # 核的时候包在变：不记住，下一轮重核
        else:
            with self.lock:
                self.done[app] = (key, reason, tree)
        return reason       # 没收的由主控记日志（scan_accessories：只在 rejected 有变化时记，不刷屏）


def dev_build(app: Optional[str] = None) -> bool:
    """这份主控是不是开发版、实验室构建（自己的 bundle id 以 .dev 或 .lab 结尾）。按自带 Python 所在的 .app 认，不认 LUOKE_HUB_APP
    这类环境变量：正式版里没有能把自己变成开发版的开关（H3）"""
    if app is None:
        exe = os.path.realpath(sys.executable)
        marker = os.sep + os.path.join("Contents", "Resources", "python", "bin") + os.sep
        app = exe.split(marker)[0] if marker in exe else None
    if not app:
        return False
    bid = str((apps.read_plist(os.path.join(app, "Contents", "Info.plist")) or {}).get("CFBundleIdentifier") or "")
    return bid.endswith(".dev") or bid.endswith(".lab")


def dev_allowed(app: str, bundle_id: str, env_dir: str) -> bool:
    """开发版才调（主控按 dev_build 决定给不给 Signatures 这个函数）：本机自己编的配件，签名完整、bundle id 和清单一致、
    cdhash 记在环境目录的 dev-allow-local.txt 里，就放行。不看 Team、不看公证"""
    from . import download
    try:
        with open(os.path.join(env_dir, DEV_ALLOW_FILE), encoding="utf-8") as f:
            allowed = {line.strip().lower() for line in f if line.strip() and not line.startswith("#")}
    except (OSError, ValueError):
        return False
    cd = (download.signing_info(app).get("CDHash") or "").lower()
    if not cd or cd not in allowed:
        return False
    if (apps.read_plist(os.path.join(app, "Contents", "Info.plist")) or {}).get("CFBundleIdentifier") != bundle_id:
        return False
    return download._codesign_verify(app).returncode == 0


HELPERS_REL = "Contents/Helpers"       # 收进主控 .app 的 Swift 应用（ADR 0022）：程序 luoke-x 在这里，由本体当子进程起，清单在 Resources/x
SITE_PACKAGES_GLOB = "Contents/Resources/python/lib/python3.*/site-packages"       # 收进来的 Python 应用：包 luoke_x 在这里，清单同样在 Resources/x


def bundled_helpers(app: Optional[str] = None) -> list:
    """主控 .app 里带的应用的清单；_helper：没有单独的 .app，_app 指主控 .app，不能当它的 .app 去动。"""
    app = app or hub_app()
    out = []
    for name in _bundled_names(app) if app else []:
        try:
            with open(os.path.join(app, "Contents", "Resources", name[len("luoke-"):], "luoke-accessory.json"), encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        if m.get("contract") == 1 and m.get("accessory") == name and m.get("bundle_id") and _macos_at_least(m.get("min_macos")):
            out.append(dict(m if uses_real_data(app) else _own_data(m), _app=app, _bundled=True, _helper=True))
    return out


def _bundled_names(app: str) -> list:
    names = {os.path.basename(p) for p in glob.glob(os.path.join(app, HELPERS_REL, "luoke-*"))}
    names |= {"luoke-" + os.path.basename(os.path.dirname(p))[len("luoke_"):] for p in glob.glob(os.path.join(app, SITE_PACKAGES_GLOB, "luoke_*", "__init__.py"))}
    return sorted(names)


def _macos_at_least(need: Optional[str]) -> bool:
    """它要的系统比主控声称的新（程序可以比外层声称的更高）：这台 Mac 不够就当没带，本体也不起它。"""
    have = _macos_version()
    return not need or not have or _version_tuple(have) >= _version_tuple(need)


_macos = ""


def _macos_version() -> str:
    """不用 platform.mac_ver：它读 SystemVersion.plist，而自带的 Python 是按旧 SDK 编的，系统可能给它兼容用的版本号（macOS 26 报成 16.0）。
    只记住读到的：一次超时不能算到主控退出。"""
    global _macos
    if not _macos:
        try:
            _macos = subprocess.run(["/usr/bin/sw_vers", "-productVersion"], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return _macos


def _own_data(m: dict) -> dict:
    """开发版里的程序用 ~/Library/Application Support/<编号>（SearchHelper.swift、MailHelper.swift），清单写的是正式版的：删数据、连 socket
    都不能落到正式版那份上。这个位置也是 agent 和卸载认的数据目录（和编号绑在一起的几种之一），放别处 agent 不接它。
    清单的 data_env 是它认数据目录的环境变量：这里跑它的命令、空闲任务时要给（_env），否则它们用的是正式版的数据。"""
    home = f"~/Library/Application Support/{m['accessory']}"
    text = json.dumps(m, ensure_ascii=False)
    for d in m.get("data") or []:
        text = text.replace(json.dumps(d)[1:-1], json.dumps(home)[1:-1])
    out = json.loads(text)
    if m.get("data_env"):
        out["_env"] = {m["data_env"]: os.path.expanduser(home)}
    return out


def uses_real_data(app: Optional[str]) -> bool:
    """这份螺壳里带的程序用不用真实的数据目录（~/.luoke-mail 之类）：正式版、开发版（ai.luoke.core.dev）、开发实例
    （ai.luoke.core.<名字>.lab）都用；普通的实验室构建（ai.luoke.core.lab）用 ~/Library/Application Support/<编号>。
    和本体的 AppInfo.usesRealData 同一个判断，两边不一致，删的就不是程序用的那份"""
    if _is_installed_hub(app):
        return True
    try:
        with open(os.path.join(app or "", "Contents", "Info.plist"), "rb") as f:
            bid = str(plistlib.load(f).get("CFBundleIdentifier") or "")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False
    return bid.endswith(".dev") or bool(re.fullmatch(r"ai\.luoke\.core\.[a-z0-9][a-z0-9-]*\.lab", bid))


def _is_installed_hub(app: Optional[str]) -> bool:
    """装好的那份主控（/Applications 或 ~/Applications，ADR 0012）：开发、测试构建不动本机用户的 .app。"""
    roots = {os.path.realpath(os.path.join(d, f"{n}.app")) for d in ("/Applications", os.path.expanduser("~/Applications")) for n in ("螺壳", "螺壳主控")}
    return os.path.realpath(app or "") in roots


def migrate_old_memory_app(dirs: Optional[list] = None, hub: Optional[str] = None, log=print) -> Optional[str]:
    """记忆并进主控以后，旧的「螺壳记忆.app」（bundle id ai.luoke.memory，单独装在 ~/Applications）结束进程、注销登记、删掉。
    mem.db 和 ~/.luoke 下的东西一概不动（V1 §6）。主控里没带记忆就什么都不做。返回删掉的路径。"""
    mem = bundled_memory(hub)
    if not mem:
        return None
    if dirs is None and not _is_installed_hub(hub or hub_app()):
        return None
    for d in (dirs if dirs is not None else DEFAULT_DIRS):
        for app in glob.glob(os.path.join(d, "*.app")):
            m = load_manifest(app)
            if not m or m.get("bundle_id") != MEMORY_BUNDLE_ID:
                continue
            if _version_tuple(m.get("version")) > _version_tuple(mem.get("version")):
                log(f"migrate memory: old {app} is {m.get('version')}, newer than the bundled {mem.get('version')}; left alone")
                return None
            killed = terminate_app_processes(app)
            try:
                keep = apps.retire_app(app, _previous_dir(), "螺壳记忆.app")     # 不直接删：留在环境目录的 previous.noindex 里，出问题能放回去
            except OSError as e:
                log(f"migrate memory: could not move {app}: {e}")
                return None
            log(f"migrate memory: moved old {app} ({m.get('version')}) to {keep}, stopped {killed} process(es); mem.db untouched")
            return app
    return None


def _version_tuple(v) -> tuple:
    out = []
    for x in str(v or "0").split("."):
        num = "".join(ch for ch in x if ch.isdigit())
        out.append(int(num) if num else 0)
    return tuple(out)


def _previous_dir() -> str:
    """主控环境目录下的 previous.noindex（.noindex：Spotlight 不收录，旧版不会被登记进 LaunchServices）。LUOKE_ENV_DIR 可指定。"""
    env = os.environ.get("LUOKE_ENV_DIR") or os.path.expanduser("~/Library/Application Support/luoke-core")
    return os.path.join(env, "previous.noindex")


def declares_host_permission(manifest: dict, permission: str) -> bool:
    """清单里写了这一项螺壳名下的系统权限。没写的不能申请，主控也不记（顶层 ADR 0021）。"""
    caps = manifest.get("capabilities")
    listed = caps.get("permissions") if isinstance(caps, dict) else None
    return any(isinstance(p, dict) and p.get("id") == permission and p.get("kind") == "system" and p.get("owner") == "luoke"
               for p in listed or [])


def by_accessory(manifests: dict, accessory: str) -> Optional[dict]:
    for m in manifests.values():
        if m["accessory"] == accessory:
            return m
    return None


def run_command(manifest: dict, name: str, fill: dict, timeout: float = 30) -> subprocess.CompletedProcess:
    """用配件自带的 Python 跑清单里的命令。环境只给 PATH、HOME，并设 PYTHONDONTWRITEBYTECODE=1。
    单独安装的配件核过签名以后包变过（signature_unchanged）就不跑，抛 OSError（卸载时记进 errors）。"""
    args = manifest.get("commands", {}).get(name)
    if not args:
        raise KeyError(name)
    if not signature_unchanged(manifest):      # 核过签名以后包被换过、包里有文件变过：不跑（和起空闲任务之前同一个检查）
        raise OSError(f"{manifest.get('accessory')} 的包在核过签名以后变过，不跑它的命令")
    py = os.path.join(manifest["_app"], PYTHON_REL)
    argv = [py] + [a.format(**fill) if isinstance(a, str) else a for a in args]
    env = {"PATH": "/usr/bin:/bin", "HOME": os.path.expanduser("~"), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
    if os.environ.get("LUOKE_HOME"):
        env["LUOKE_HOME"] = os.environ["LUOKE_HOME"]
    env.update(manifest.get("_env") or {})
    return subprocess.run(spawn.disclaimed(argv), env=env, cwd="/", capture_output=True, text=True, timeout=timeout)    # disclaim（spawn.py）


def forget_tool(manifests: dict, accessory: str, dry_run: bool) -> dict:
    m = manifests.get(MEMORY_BUNDLE_ID)
    if not m:
        return {"code": "unsupported"}
    args = list(m["commands"]["forget-tool"]) + (["--dry-run"] if dry_run else [])
    m2 = dict(m, commands={"forget-tool": args})
    r = run_command(m2, "forget-tool", {"memory": default_memory_path(), "tool": accessory}, timeout=120)
    if r.returncode != 0:
        return {"error": (r.stderr or r.stdout).strip()[:300], "exit": r.returncode}
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": "输出不是 JSON"}


LSREGISTER = apps.LSREGISTER


def memory_root() -> str:
    return os.path.dirname(default_memory_path())


MEMORY_FILE_PREFIX = "mem.db"   # 记忆文件和它的旁文件（mem.db-ui.json、mem.db-learn.lock、-wal、-shm）都归用户


def _same(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(a).casefold() == os.path.normcase(b).casefold()


def _inside(path: str, root: str) -> bool:
    """path 在 root 里面（或就是 root）：不分大小写比路径段（APFS 默认不分大小写，realpath 不规范化大小写；2026-10-16 审查发现）。"""
    rel = os.path.relpath(path, root)
    return not (rel == ".." or rel.startswith(".." + os.sep) or os.path.isabs(rel))


def own_data_forms(manifest: dict) -> list:
    """一个配件能声明成"我的数据"的路径（相对主目录）：只认和它自己的标识绑定的几种位置，别的一律不删（10-19：卸载只认清单声明的目录，不再猜）。
    标识 id = 清单 accessory（例如 luoke-mail），short = 去掉 luoke- 的部分（mail），bundle = bundle_id。"""
    acc = str(manifest.get("accessory") or "")
    bundle = str(manifest.get("bundle_id") or "")
    if not acc.startswith("luoke-") or len(acc) <= len("luoke-"):
        return []
    short = acc[len("luoke-"):]
    forms = [f".{acc}", f".luoke/{short}", f"Library/Application Support/{acc}", f"Library/Caches/{acc}", f"Library/Logs/{acc}"]
    if bundle:
        forms += [f"Library/Application Support/{bundle}", f"Library/Caches/{bundle}", f"Library/Logs/{bundle}",
                  f"Library/Preferences/{bundle}.plist", f"Library/Containers/{bundle}", f"Library/HTTPStorages/{bundle}",
                  f"Library/Saved Application State/{bundle}.savedState"]
    return forms


def data_dirs(manifest: dict) -> list:
    """配件清单 data 字段里能删的路径（V1 §6、DESIGN §9）：声明的每一项必须正好是 own_data_forms 里的一种（不分大小写），
    而且路径上除了最后一段都不是软链接（最后一段是软链接就只删链接）；记忆永远不删（里面有 mem.db 一类的文件就不删，顶层 ADR 0014）。
    不合规则的静默丢掉，只列存在的。"""
    home = os.path.realpath(os.path.expanduser("~"))
    forms = {f.casefold() for f in own_data_forms(manifest)}
    out = []
    for d in manifest.get("data") or []:
        if not isinstance(d, str) or not d.startswith("~/"):
            continue
        rel = os.path.normpath(d[2:])
        if rel.startswith("..") or rel.casefold() not in forms:
            continue
        p = os.path.join(home, rel)
        if not os.path.lexists(p) or os.path.realpath(os.path.dirname(p)).casefold() != os.path.dirname(p).casefold():
            continue        # 上层目录经软链接指到别处：不删
        if os.path.basename(p).casefold().startswith(MEMORY_FILE_PREFIX):
            continue
        if os.path.isdir(p) and not os.path.islink(p) and any(
                f.casefold().startswith(MEMORY_FILE_PREFIX) for _r, _d, files in os.walk(p) for f in files):
            continue        # 里面有 mem.db 一类的文件：记忆归用户，不删
        if p not in out:
            out.append(p)
    return out


def app_processes(app: str) -> list:
    """可执行文件在这个 .app 里的进程的 pid：按内核给的可执行文件真实路径认（procs.in_app），不按名字匹配、不解析 ps 的文字
    （顶层 CLAUDE.md：不用 pkill -f 这类宽泛匹配；10-19：ps 在没有 UTF-8 locale 时把中文路径印成转义）。"""
    return procs.in_app(app)


def terminate_app_processes(app: str, grace: float = 5.0) -> int:
    """结束 .app 里残留的进程（本体按 bundle id 结束不到的——例如 Python 配件的启动器 exec 出来的 python3，
    16 GB 测试机 2026-10-16 实测邮件助手的 python3 在 .app 删掉后还活着）：先 SIGTERM，等 grace 秒，再 SIGKILL。返回结束的个数。"""
    pids = app_processes(app)
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.time() + grace
    alive = list(pids)
    while alive and time.time() < deadline:
        time.sleep(0.2)
        alive = [p for p in alive if _alive(p)]
    for p in alive:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    return len(pids)


def after_swap(app: str, swapped_out: str, input_method: bool) -> int:
    """换包（升级、回到上一版）之后：结束还在跑换下来那份代码的进程，输入法再立刻拉起新包（10-24 开发机：0.1.13 → 0.1.16 后，
    旧进程一直在跑旧代码。换包前结束的话，系统下一次按键会马上从还没换的旧包里再拉起一个，跟着旧包挪进 previous.noindex，
    换包前那一下就白结束了；所以输入法改成换好以后再结束）。旧壳按包路径找资源、起引擎，换完不能留着它（luoke-ime 10-24）。
    返回结束的个数。拉起用 open -g（不抢前台），系统不一定马上按键时拉起（32 GB 测试机上见过）。"""
    killed = terminate_app_processes(swapped_out, grace=3.0) if swapped_out and os.path.exists(swapped_out) else 0
    if input_method:
        # 换好以后又有用旧代码起来的？按路径认不出（路径是新包的），按启动时间也不可靠：交给输入法自己核版本（luoke-ime 0.1.18 起）
        try:
            subprocess.run(["/usr/bin/open", "-g", app], capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return killed


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _previous_copies(previous_dir: str, app: str, bundle_id: Optional[str]) -> list:
    """previous.noindex 里这个 bundle id 的所有旧版，按 bundle id 认、不按名字认：配件改过 .app 名字时，换装把旧版按旧名字挪进来，
    按现在的名字找会找不到（回不去上一版，卸载也留下它）。排序：和现在同名的在前（最近一次换装留下的），其余按版本从新到旧。"""
    if not bundle_id:
        return []
    try:
        names = os.listdir(previous_dir)
    except OSError:
        return []
    same = os.path.basename(app.rstrip("/"))
    out = []
    for n in names:
        p = os.path.join(previous_dir, n)
        if not n.endswith(".app") or n.startswith(".") or os.path.islink(p) or not os.path.isdir(p):
            continue
        if (apps.read_plist(os.path.join(p, "Contents", "Info.plist")) or {}).get("CFBundleIdentifier") != bundle_id:
            continue
        out.append(p)
    return sorted(out, key=lambda p: (os.path.basename(p) != same, tuple(-x for x in _version_tuple(app_version(p) or "")), p))


def _previous_copy(previous_dir: str, app: str, bundle_id: Optional[str]) -> Optional[str]:
    """换装时挪进 previous.noindex 的旧版（同 bundle id，名字可以不同）；有几份时取 _previous_copies 排第一的；没有就 None。"""
    copies = _previous_copies(previous_dir, app, bundle_id)
    return copies[0] if copies else None


def app_version(app: str) -> Optional[str]:
    """一份配件 .app 清单里的版本号（previous.noindex 里的旧版也这么读，不运行它：0.1.6 及更早的输入法不带参数运行会起第二个
    IMKServer，luoke-ime 10-20）。"""
    try:
        with open(os.path.join(app, MANIFEST_REL), encoding="utf-8") as f:
            return str(json.load(f).get("version") or "") or None
    except (OSError, ValueError):
        return None


def rollback_candidates(manifests: dict, previous_dir: Optional[str] = None) -> list:
    """装着的、previous.noindex 里留有旧版的配件：[{accessory, name, type, bundle_id, app, current, previous, path}]。"""
    out = []
    for m in manifests.values():
        if m.get("_bundled"):
            continue
        # 跳过和现在同版本的（例如同版本重装过）：上一版是排在最前、版本不同的那份
        keep = next((p for p in _previous_copies(previous_dir or _previous_dir(), m["_app"], m.get("bundle_id"))
                     if app_version(p) and app_version(p) != m.get("version")), None)
        old = app_version(keep) if keep else None
        if keep and old:
            out.append({"accessory": m["accessory"], "name": m.get("name", m["accessory"]), "type": m.get("type", "app"),
                        "bundle_id": m.get("bundle_id"), "app": m["_app"], "current": m.get("version"), "previous": old, "path": keep})
    return sorted(out, key=lambda c: c["accessory"])


def rollback(manifests: dict, accessory: str, previous_dir: Optional[str] = None, verify: bool = True) -> dict:
    """把配件换回 previous.noindex 里的旧版（issue #12，10-20 定进 beta1）：先核旧版的签名和 bundle id（不运行它），结束现在
    这份的进程（SIGTERM，等一会儿再 SIGKILL；输入法 0.1.7 起收到 SIGTERM 会先报 exiting），两处对调：旧版回原处并登记，现在这份
    进 previous.noindex 并注销（再点一次就换回来）。不动输入源（bundle id 和输入模式没变，不再请求启用，luoke-ime 10-20）。
    调用方先停掉它的任务；配件版本不核，留着的上一版都能换回。"""
    c = next((x for x in rollback_candidates(manifests, previous_dir) if x["accessory"] == accessory), None)
    if not c:
        return {"code": "unsupported", "error": f"{accessory} 没有可以换回的上一版"}
    if verify:
        from . import download
        try:
            download.verify_app(c["path"], c.get("bundle_id"))
        except download.DownloadError as e:
            return {"code": "invalid_request", "error": f"上一版没通过签名检查：{e}"}
    im = c.get("type") == "input-method"
    killed = 0 if im else terminate_app_processes(c["app"], grace=3.0)     # 输入法换好再结束（after_swap）
    try:
        apps.swap_app(c["app"], c["path"])
    except OSError as e:
        return {"code": "engine_failed", "error": f"没能换回上一版（{e}），现在这一版还在原处"}
    apps.unregister_dir(os.path.dirname(c["path"]))      # 核签名、对调之后再扫一遍备份目录（luoke-ime 10-22）
    killed += after_swap(c["app"], c["path"], im)
    return dict(c, killed=killed, **{"from": c["current"], "to": c["previous"]})


def reregister(manifests: dict, accessory: str) -> dict:
    """重新登记一个装着的配件（luoke-ime#15：系统把输入源绑到了别的副本上、切不过去）：结束它在跑的进程（按路径），注销同 bundle id 的
    别的副本，用 ditto 复制一份新的换上原位（新 inode，LaunchServices 记一条新记录，系统才重新绑定；同盘挪开再挪回 inode 不变，
    可能还认成原来那条——恢复时 rm 后 ditto 重放，记录号才变），登记新的、删掉换下的。不改内容、不重下。"""
    m = by_accessory(manifests, accessory)
    if not m or m.get("_bundled"):
        return {"code": "unsupported", "error": f"没装 {accessory}"}
    app, bid = m["_app"], m.get("bundle_id")
    killed = terminate_app_processes(app, grace=3.0)
    others = apps.unregister_other_copies(bid, app) if bid else []
    stage = app.rstrip("/") + f".reregister-new-{os.getpid()}"
    old = app.rstrip("/") + f".reregister-old-{os.getpid()}"
    try:
        subprocess.run(["/usr/bin/ditto", app, stage], check=True, capture_output=True)
        apps.move_app(app, old, register=False)
        try:
            apps.move_app(stage, app, register=True)
        except OSError:
            apps.move_app(old, app, register=True)      # 放不回新的：旧的放回原处
            raise
        apps.remove_app(old)
    except (OSError, subprocess.CalledProcessError) as e:
        if os.path.exists(stage):
            apps.remove_app(stage)
        return {"code": "engine_failed", "error": f"没能重新登记：{e}"}
    return {"accessory": accessory, "app": app, "unregistered_others": len(others), "killed": killed}


def restart_input_method(manifests: dict, accessory: str) -> dict:
    """重新启动输入法（luoke-ime#18：螺壳升级后输入法菜单里那一项变灰、切不过去，重启输入法进程就好；系统菜单栏那边缓存了过时的
    "不可用"，输入法自己察觉不到，它自己的菜单变灰时也打不开，所以放在「应用」窗口里）：和换版以后一样，按包路径结束在跑的进程，
    再 open -g 拉起。不动登记、不动输入源。只认输入法。"""
    m = by_accessory(manifests, accessory)
    if not m or m.get("_bundled"):
        return {"code": "unsupported", "error": f"没装 {accessory}"}
    if m.get("type") != "input-method":
        return {"code": "unsupported", "error": f"{accessory} 不是输入法"}
    killed = terminate_app_processes(m["_app"], grace=3.0)
    try:
        r = subprocess.run(["/usr/bin/open", "-g", m["_app"]], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"code": "engine_failed", "error": f"没能拉起：{e}"}
    if r.returncode != 0:
        return {"code": "engine_failed", "error": "没能拉起：" + (r.stderr.decode(errors="replace").strip() or f"open 退出码 {r.returncode}")}
    return {"accessory": accessory, "app": m["_app"], "killed": killed}


def uninstall_plan(manifests: dict, accessory: str, preview_forget: bool = True, previous_dir: Optional[str] = None) -> dict:
    """卸载前先算清楚要动什么：.app、换装时留下的旧版（previous.noindex 里的，issue #14：之前只有「卸载全部」才删）、能删的数据路径、
    记忆里能忘掉多少（配件声明读写记忆、螺壳记忆装着时跑 forget-tool --dry-run）。dry_run 的答复就是它；界面按它画勾选框。"""
    m = by_accessory(manifests, accessory)
    if not m:
        return {"code": "unsupported", "error": f"没装 {accessory}"}
    if m.get("_bundled") and not m.get("_helper"):
        return {"code": "invalid_request", "error": "螺壳记忆是主控的一部分，不能单独卸载；「卸载全部」会连主控一起删（记忆文件保留）"}
    is_memory = m.get("bundle_id") == MEMORY_BUNDLE_ID
    others = [x["accessory"] for x in manifests.values() if x["accessory"] != accessory and x.get("memory")]
    can_forget = (not is_memory and bool(m.get("memory")) and MEMORY_BUNDLE_ID in manifests
                  and "forget-tool" in (manifests[MEMORY_BUNDLE_ID].get("commands") or {}))
    plan = {"accessory": accessory, "name": m.get("name", accessory), "type": m.get("type", "app"), "bundle_id": m.get("bundle_id"),
            "app": None if m.get("_helper") else m["_app"],       # 本体里的应用：停用、删数据，没有 .app 可删
            "previous": None if m.get("_helper") else _previous_copy(previous_dir or _previous_dir(), m["_app"], m.get("bundle_id")),
            # 本体里的应用这里只是停用：previous.noindex 里收进来以前的旧 .app 不动，「卸载全部」连环境目录一起删
            "previous_copies": [] if m.get("_helper") else _previous_copies(previous_dir or _previous_dir(), m["_app"], m.get("bundle_id")),
            "data": data_dirs(m), "forget": None, "can_forget": can_forget, "memory_needed_by": others if is_memory else []}
    if preview_forget and can_forget:
        r = forget_tool(manifests, accessory, dry_run=True)
        if not r.get("error") and not r.get("code"):
            plan["forget"] = {"records": int(r.get("records") or 0), "notes": int(r.get("notes") or 0)}
    return plan


def uninstall(manifests: dict, accessory: str, data: bool = False, forget: bool = False, dry_run: bool = False,
              previous_dir: Optional[str] = None) -> dict:
    """卸载一个配件（V1 §6，2026-10-16 定进 beta1）。顺序：忘记忆（可选；只动这个工具的记录，经螺壳记忆.app 的 forget-tool；退出码非 0 只提示）
    → 删清单声明的数据路径（可选，默认保留）→ 注销 LaunchServices、删 .app。记忆文件永远不碰；卸螺壳记忆本身只删 app。调用方保证配件进程已结束。"""
    plan = uninstall_plan(manifests, accessory, preview_forget=dry_run, previous_dir=previous_dir)
    if plan.get("code"):
        return plan
    m = by_accessory(manifests, accessory)
    result = dict(plan, dry_run=dry_run, removed=[], forgot=None, cleanup=None, killed=0, errors=[])
    if dry_run:
        return result
    if plan["app"]:
        result["killed"] = terminate_app_processes(plan["app"])   # 本体已按 bundle id 结束过；这里兜住它找不到的（启动器 exec 出的 python3）
    if forget and plan["can_forget"]:     # 真卸载时不预跑 dry-run，plan["forget"] 是 None；按"能不能忘"判断（2026-10-16 审查：之前勾了也从不执行）
        r = forget_tool(manifests, accessory, dry_run=False)
        result["forgot"] = r
        if r.get("error") or r.get("code"):
            result["errors"].append("从记忆里忘掉：" + str(r.get("error") or r.get("code")))
    if data and "uninstall" in (m.get("commands") or {}):
        # 配件自己的数据收尾（例如邮件助手删它存在钥匙串里的授权码，2026-10-16 与 luoke-mail 商定）：跟"同时删除我的数据"走——
        # 用户留着数据重装还能接着用，授权码也得留着；在它停掉之后、删文件之前跑；失败只提示
        try:
            r = run_command(m, "uninstall", {}, timeout=60)
            result["cleanup"] = {"exit": r.returncode, "output": (r.stdout or "").strip()[-300:]}
            if r.returncode != 0:
                result["errors"].append("它自己的收尾命令失败（" + str(r.returncode) + "）：" + (r.stderr or r.stdout).strip()[:200])
        except (OSError, subprocess.TimeoutExpired) as e:
            result["errors"].append(f"它自己的收尾命令没跑成：{e}")
    if data:
        for p in plan["data"]:
            try:
                if os.path.islink(p) or not os.path.isdir(p):
                    os.remove(p)
                else:
                    shutil.rmtree(p)
                result["removed"].append(p)
            except OSError as e:
                result["errors"].append(f"{p}：{e}")
    for app in [plan["app"]] + plan["previous_copies"]:     # 旧版不是用户数据，跟 .app 一起删；改过名的旧版也删（按 bundle id 认）
        if not app:
            continue
        try:
            apps.remove_app(app)
            result["removed"].append(app)
        except OSError as e:
            result["errors"].append(f"{app}：{e}")
    if plan.get("bundle_id"):     # 别处还登记着的副本（废纸篓里的旧包等）也注销，免得重装时系统绑到它们上（luoke-ime#15）
        apps.unregister_other_copies(plan["bundle_id"], plan["app"] or "")
    return result


PUBLIC_FIELDS = ("accessory", "bundle_id", "name", "version", "type", "resident", "memory", "tasks", "capabilities", "jobs", "data")


def public_list(manifests: dict, disabled: tuple = ()) -> list:
    """GET /accessories：装了哪些配件，只给清单里的公开字段（给 luoke-agent 看装了哪些工具、声明了什么能力、数据目录在哪（它只认放在声明的数据目录里的 socket）；主控只告诉、不传话）。"""
    out = []
    for m in manifests.values():
        if m["accessory"] in disabled:
            continue
        d = {k: m[k] for k in PUBLIC_FIELDS if k in m}
        if "jobs" in d:
            d["jobs"] = [j.get("name") for j in d["jobs"] if isinstance(j, dict)]
        out.append(d)
    return sorted(out, key=lambda d: d.get("accessory", ""))
