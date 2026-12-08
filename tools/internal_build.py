#!/usr/bin/env python3
"""每天的内部版（顶层 docs/internal-builds.md，2026-10-16 定）：按 luoke-top 钉住的六个提交，夜里自动出一版。

    python3 tools/internal_build.py --tag internal-1016 --pin luoke-core=<sha> --pin luoke-mail=<sha> --pin luoke-mem=<sha> --pin luoke-ime=<sha>
        [--from-top]            从顶层仓库的标签读子模块指针（先 git fetch --tags），不用一个个 --pin
        [--prev <发布号>]        沿用谁的证据、和谁比差异（默认 releases/ 里最近的一个）
        [--reuse-rc]            只给 beta：沿用它最近一个候选版的评测证据（逐格核过没变的才沿用，只差主控代码的格子靠金丝雀核；默认不开，beta 全评）
        [--tiers 16,32,128] [--steps freeze,apps,eval,merge,diff,recipe,engine,manifest,build,sign,dmg,publish]
        [--skip-remote]         只评本机那一档（排练用）
        [--no-publish]          不传 GitHub
    本机版（--tag local-MMDD-HHMM --prev <开发机上那版>）：试用期里修好的随时换到开发机上（2026-10-17 定）。
        只评本机那一档里改过的任务，不上传；装好后设置里标"本机版"

步骤：
  freeze    luoke-core 的工作区必须正好在钉住的提交上、没有未提交的改动；三个配件在 build.noindex/src/<repo>（持久克隆）里 checkout 到钉住的提交
  apps      配件：输入法按钉住的提交用它的 scripts/install.sh 自己打 .app（签名公证），扫描按 release 的 tag 用它的 scripts/package_app.py
            先编一遍（打进主控的那份由 build_app.sh 编，放进 Contents/Helpers）。
            和上一版相比钉住的提交没变的，直接用上一版的 .app。收进主控的（螺壳搜索、螺壳邮件助手、螺壳扫描）不出 .app，这里只按钉住的提交先过一遍
  eval      沿用上一版的证据：同一（任务, 组合, 档）且配件从上一版评测时的提交到钉住的提交之间没有非文档改动、引擎版本相同 → 拷过来标 reused_from；
            其余按档分机器跑：128 本机，16、32 在各自的测试机上（rsync 冻结副本过去，远端跑 release.py --stage eval，评完 rsync 回来）
  merge     三档证据合并成 releases/<tag>/evidence/（文件名带档，raw/<档>/）
  diff…dmg  照 release.py：差异（有回退就停，不出这一版）→ 配方 → 引擎包（版本没变就拷上一版的）→ 清单 → 打包 → 签名公证 → DMG 公证
  publish   gh release create：预发布版，标题「螺壳 <tag>（内部版 · 团队用）」，说明第一行"团队内部用，测试者请装 beta"
只用标准库。失败就停在那一步、非零退出；日志在 build.noindex/internal-<tag>.log。
要钥匙串的步骤（输入法现打、引擎包重打、签名、DMG、上传）前先探测公证凭据读不读得到：负责人锁屏时读不到，就每 30 秒试一次，
解锁后自动续上（2026-10-16 定：照常锁屏，不改设置）。
"""
from __future__ import annotations

import argparse
import ast
import base64
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOP = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)
import clamav_source  # noqa: E402  扫描带的 ClamAV 的源码随 beta 发布（11-03）
import lab_config  # noqa: E402  实验室配置：别的档的机器（不进公开的树）
import public_sync  # noqa: E402
import release  # noqa: E402
import support  # noqa: E402  任务 × 档的支持台账
import vm_build  # noqa: E402  实验室配置开了就在一次性 VM 里编
from luoke_core import apps as lsapps  # noqa: E402  LaunchServices 的登记只在这里管
from luoke_core.recipe import Recipe  # noqa: E402

PY = "/usr/bin/python3"
SRC = os.path.join(ROOT, "build.noindex", "src")
ACCESSORIES = ["luoke-mail", "luoke-mem", "luoke-ime", "luoke-search", "luoke-scan", "luoke-agent"]      # luoke-mem 要冻结源码（评测、打进主控），但不再出单独的 .app（V1 §6）
APP_ACCESSORIES = ["luoke-ime"]        # 单独成包、进发布清单的配件：只剩输入法（ADR 0022 的 11-05 修订）
# luoke-agent 不再单独出 .app（luoke-core#68）：主窗口和 agent 核心并进主控 .app，像记忆那样按钉住的源码打进去
# （release.py build 的 --repo luoke-agent=…）。它照旧可缺：没钉、冻结不了、有泄漏词、主窗口编不过，这一版主控就不带主窗口
# 螺壳搜索也不再单独出 .app（ADR 0022）：程序放进主控 .app 的 Contents/Helpers，跟螺壳整体升级，发布清单里没有它
# 螺壳邮件助手也一样（ADR 0022）：luoke_mail 进主控的 Python，不再出 .app 和 zip。它不在 OPTIONAL：缺了就停，用户升上来就没有邮件助手了
# 打进主控 .app 的：扫描 0.3.0 起也是（ADR 0022 的 11-05 修订：跟螺壳一起升级、签名，不生成 .app，程序放 Contents/Helpers）
BUNDLED = ["luoke-agent", "luoke-search", "luoke-mail", "luoke-scan"]
# 新进流水线的配件（beta 2，11-03 定）：没钉、冻结不了、打不出包、钉住的提交有泄漏词时，这一版不带它（这一版不评它的任务，开关照台账：上一版装上的旧包还在用），
# 其余照常出。前三个缺了照旧停：主控和首发的应用不能缺
# luoke-search 还在这里只为公开仓库建好之前的候选版（没钉就不带）；公开、第一次随主控发出以后拿掉：那以后缺了它用户就没有搜索了
OPTIONAL = ["luoke-search", "luoke-scan", "luoke-agent"]      # agent 11-03 进来，和这两个一样可缺
# 持久克隆从哪里取：出版机上没有 TOP/<repo> 的新配件直接从 GitHub 取（仓库私有，出版账户的 gh 凭据取得到）。
# 私有仓库带 -private 后缀，不带的名字留给公开仓库；已有的持久克隆每次也改指这里（freeze_one），不会去取公开仓库。
# 地址按名字拼，不写在代码里：这份代码要过泄漏检查、会公开，不该带私有仓库的地址（release_daemon.py 里同一对）
GITHUB_ORG = "luokelabs"
REPO_SUFFIX = "-private"


def remote_url(repo: str) -> str:
    return f"https://github.com/{GITHUB_ORG}/{repo}{REPO_SUFFIX}.git"


# 顶层仓库里的子模块名 → 流水线里的名字（luoke-audit 11-03 改名 luoke-scan，顶层子模块还没跟着改）
TOP_ALIAS = {"luoke-audit": "luoke-scan"}
RELEASES_REPO = "luokelabs/luoke-releases"            # beta 和正式版
GITLAB_MIRROR = "luokelabs/luoke-releases"           # luoke-releases 在 gitlab.com 上的镜像（10-29，luoke-core#39：GitHub 连不上的用户从这里下）
INTERNAL_REPO = "luokelabs/luoke-internal-builds"     # 内部版（10-28，luoke-core#36：外部的人从 luoke-releases 装错内部版、从此跟内部版渠道）
# 过渡（luoke-core#36）：internal-1028 及更早的主控只在 luoke-releases 里找内部版。改成按渠道查仓库以后的第一版内部版
# 在 luoke-releases 也建一条同名的 Pre-release，只放 release.json（清单里的地址都指向新仓库），旧版据此升级过去；
# 这一版发出去以后改成 False，之后的内部版只发新仓库。过渡版是 internal-1029-2（10-29 发出），已关。
INTERNAL_BRIDGE = False
SCAN_TOOLS = os.environ.get("LUOKE_SCAN_TOOLS", "/opt/homebrew")        # 扫描带的 ClamAV 的源码按这个 Homebrew 前缀找（clamav_source）
# 扫描独立出版本（11-05 定：换成 Go）：内部版取它最新的 release 的 tag，beta、RC 和正式版用顶层钉的提交（要正好是一个 release 的
# tag，11-05 审查）；都在出版机上按那个提交现编（release 上的 tar 包不用），打进主控 .app（0.3.0 起，见 BUNDLED）
SCAN_RELEASES = f"{GITHUB_ORG}/luoke-scan{REPO_SUFFIX}"
SCAN_FOLDER = "luoke-scan"
# 螺壳引擎：配方的引擎版本是 luoke-engine-<版本> 时，按配方钉的提交（engine.commit，要正好是 tag v<版本>）冻结它的仓库、
# 在出版机上现编（release.py build 的 --repo luoke-engine=…），打进主控 .app。release 上的包不用：证明不了是谁从哪个提交编的
ENGINE_REPO = "luoke-engine"
FROM_GITHUB = OPTIONAL + [ENGINE_REPO]     # 出版机上没有 TOP/<repo> 时直接从 GitHub 取的
LUOKE_LABS = {"name": public_sync.EXPORT_NAME, "email": public_sync.EXPORT_EMAIL}      # luoke-releases 上的提交用公开仓库的身份
CLAMAV_SRC = os.environ.get("LUOKE_CLAMAV_SRC", os.path.join(TOP, "third-party-src", "clamav"))   # 出版机上留着的 ClamAV 源码包和配方


def releases_repo(tag: str) -> str:
    return RELEASES_REPO if re.fullmatch(r"beta\d+(\.\d+)?", tag) else INTERNAL_REPO
# 出版机器（Mac Studio）的凭据都在一个单独的钥匙串里，由负责人亲手放；开发机不设这几个变量，照旧用登录钥匙串。
#   LUOKE_SIGN_KEYCHAIN     专用钥匙串的路径（Developer ID 证书、公证条目、上传令牌都在里面）
#   LUOKE_NOTARY_PROFILE    notarytool 条目名（Mac Studio 上是 App Store Connect API 密钥存的 luoke-notary）
#   LUOKE_KEYCHAIN_PW_FILE  专用钥匙串的密码文件（只有出版账户能读，600）：出版前用它解锁专用钥匙串（10-23：
#                           登录钥匙串会跟着屏幕一起锁，无人值守不能靠它）
#   LUOKE_KEYCHAIN_PW_ITEM  （旧）登录钥匙串里存专用钥匙串密码的条目
#   LUOKE_RELEASES_TOKEN    专用钥匙串里只能写 luoke-releases 和 luoke-internal-builds 的令牌条目（服务名），上传时交给 gh
SIGN_KEYCHAIN = os.environ.get("LUOKE_SIGN_KEYCHAIN", "")
NOTARY_PROFILE = os.environ.get("LUOKE_NOTARY_PROFILE", "luoke.ai")
# 本机那一档评测用、打引擎包用的 oMLX.app。出版机器上的出版账户不是管理员，装在 ~/Applications/oMLX-0.7.0.app；
# 不设时照配方里写的（/Applications/oMLX.app）
ENGINE_APP = os.environ.get("LUOKE_ENGINE_APP", "")     # 可以写 {version}（例如 ~/Applications/oMLX-{version}.app），按配方的引擎版本填


def engine_app_for(template: str, path: str) -> str:
    """路径里的 {version} 换成配方的引擎版本（"omlx-0.7.2" → "0.7.2"）：换引擎只改配方一处（10-26 换 0.7.2）"""
    if "{version}" not in path:
        return path
    with open(template, encoding="utf-8") as f:
        ver = str(json.load(f)["engine"]["version"]).replace("omlx-", "")
    return path.replace("{version}", ver)
MODEL_SOURCE = os.path.join(ROOT, "build.noindex", "upload")
# 输入法评测的私人语料（仓库外）。出版机器上 luoke-ime 拷到 ~/luoke-private/ime/corpus.tsv（目录 700、文件 600），由 LUOKE_IME_CORPUS 指过去
IME_CORPUS = os.path.expanduser(os.environ.get("LUOKE_IME_CORPUS") or "~/Codes/on-device-llm/ime_eval/private/corpus.tsv")
# 别的档在哪台机器上评（rsync 冻结副本过去，远端跑 release.py --stage eval）：主机表不进公开的树，在实验室配置里（tools/lab_config.py）
MACHINES = lab_config.machines()
LOG = None


# ---- 流程报告的原始数据：每一步的起止、结果，加上每 30 秒一次的本机资源采样 ---------------------------
class Timeline:
    """写进 releases/<tag>/timeline.json：{"tag", "host", "phases": [{name, start, end, ok}], "samples": [{t, load, wired_gb, compressed_gb,
    swapouts, pressure, free_disk_gb}]}。续跑时接着原来的文件写（之前的阶段留着），由 tools/release_report.py 读成报告。"""

    def __init__(self):
        self.path = None
        self.data = {"phases": [], "samples": []}
        self.lock = threading.Lock()

    def open(self, tag: str, rec_dir: str) -> None:
        self.path = os.path.join(rec_dir, "timeline.json")
        if os.path.exists(self.path):
            try:
                self.data = json.load(open(self.path, encoding="utf-8"))
            except (OSError, ValueError):
                pass
        self.data.update(tag=tag, host=os.uname().nodename.split(".")[0])
        self.data.pop("failed", None)       # 续跑：上一次停在哪儿不再算数，这一次停了会重新记
        self.data.pop("dropped", None)      # 没带的新配件也一样：续跑从钉版重来，这次还不带会重新记
        self.data.pop("kept", None)         # 沿用上一版的也一样
        self.data.pop("unevaluated_engine", None)       # 引擎没评测的那一句：这一次 --no-eval 时重新算
        self.data.setdefault("runs", []).append(time.time())
        self.save()
        threading.Thread(target=self._sampler, daemon=True).start()

    def save(self) -> None:
        if not self.path:
            return
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)

    def phase(self, name: str):
        tl = self

        class _P:
            def __enter__(self):
                self.rec = {"name": name, "start": time.time(), "end": None, "ok": None}
                with tl.lock:
                    tl.data["phases"].append(self.rec)
                tl.save()
                return self

            def __exit__(self, et, ev, tb):
                self.rec.update(end=time.time(), ok=et is None)
                tl.save()
                return False
        return _P()

    @staticmethod
    def sample() -> dict:
        out = {"t": time.time(), "load": round(os.getloadavg()[0], 2)}
        try:
            vm = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10).stdout
            page = int(re.search(r"page size of (\d+)", vm).group(1))
            def pages(label):
                m = re.search(label + r":\s+(\d+)", vm)
                return int(m.group(1)) if m else 0
            out["wired_gb"] = round(pages("Pages wired down") * page / 2**30, 1)
            out["compressed_gb"] = round(pages("Pages occupied by compressor") * page / 2**30, 1)
            out["swapouts"] = pages("Swapouts")
            out["pressure"] = int(subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True, text=True, timeout=10).stdout.strip() or 0)
            st = os.statvfs(ROOT)
            out["free_disk_gb"] = round(st.f_bavail * st.f_frsize / 2**30, 1)
        except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
            pass
        return out

    def _sampler(self) -> None:
        while True:
            s = self.sample()
            with self.lock:
                self.data["samples"].append(s)
            self.save()
            time.sleep(30)


TIMELINE = Timeline()


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    if LOG:
        LOG.write(line + "\n")
        LOG.flush()


def die(msg: str, code: int = 1) -> None:
    log("失败：" + msg)
    TIMELINE.data["failed"] = msg      # 流程报告和 issue 回复里写停在哪、为什么
    TIMELINE.save()
    sys.exit(code)


def run(cmd: list, cwd: str = None, env: dict = None, check: bool = True, quiet: bool = False) -> subprocess.CompletedProcess:
    log("$ " + " ".join(cmd) + (f"   (cwd {cwd})" if cwd else ""))
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not quiet and r.stdout.strip():
        log(r.stdout.strip()[-3000:])
    if r.returncode != 0:
        log(r.stderr.strip()[-3000:])
        if check:
            die(f"命令退出码 {r.returncode}：{' '.join(cmd[:4])}…")
    return r


def git(repo: str, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        die(f"git {' '.join(args)} 在 {repo}：{r.stderr.strip()}")
    return r.stdout.strip()


# ---- 钉住的提交 -------------------------------------------------------------------------------------------

def pins_from_top(tag: str) -> dict:
    git(TOP, "fetch", "-q", "--tags", "origin")
    out = git(TOP, "ls-tree", "-r", tag)
    pins = {}
    for line in out.splitlines():
        mode, kind, sha, path = line.split(None, 3)
        if kind == "commit":
            pins[TOP_ALIAS.get(path, path)] = sha
    return pins


def check_core(pin: str) -> None:
    """luoke-core 工作区正好在钉住的提交、没有改动；打进主控的几个目录里也没有未跟踪的文件（审查 2026-10-17：会话这几个小时里新建的文件会被打进去）。
    开头查一次，打包、签名、上传前各再查一次。"""
    head = git(ROOT, "rev-parse", "HEAD")
    if not head.startswith(pin) and not pin.startswith(head):
        die(f"luoke-core 工作区在 {head[:7]}，钉住的是 {pin[:7]}：先 checkout / 推到位再跑")
    dirty = git(ROOT, "status", "--porcelain", "--untracked-files=no")
    if dirty:
        die("luoke-core 有未提交的改动：\n" + dirty)
    stray = git(ROOT, "status", "--porcelain", "--untracked-files=all", "--", "luoke_core", "app/Sources", "app/build_app.sh", "tools")
    if stray:
        die("luoke-core 打包用到的目录里有未跟踪的文件：\n" + stray)


def optional(repo: str, why: str, pins: dict, *more: dict) -> None:
    """新配件这一版不带：从钉住的提交（和 src、apps 这些表）里拿掉，后面的步骤就都看不到它，这一版不评它的任务，开关照台账（上一版装上的旧包还在用，台账评的就是它）。
    记进 timeline.json 的 dropped，流程报告和 /release 的回复里写这一版没带谁、为什么（11-03 agent 打不出包，报告里一个字没有）。"""
    for d in (pins,) + more:
        d.pop(repo, None)
    failed = TIMELINE.data.pop("failed", None)       # die() 记下的"停在哪"：这一版并没有停，它是这个配件不带的原因
    TIMELINE.data.setdefault("dropped", {})[repo] = f"{why}：{failed}" if failed else why
    TIMELINE.save()
    log(f"{repo}：这一版不带（{why}" + ("；上面那行「失败」只停了它自己" if failed else "") + "），这一版不评它的任务，开关照台账")


def freeze(pins: dict) -> dict:
    """钉住的配件的持久克隆 checkout 到钉住的提交；返回 {repo: 本地路径}。新配件（OPTIONAL）冻结不了就这一版不带。"""
    os.makedirs(SRC, exist_ok=True)
    paths = {}
    for repo in [r for r in ACCESSORIES if r in pins]:
        if repo not in OPTIONAL:
            paths[repo] = freeze_one(repo, pins[repo])
            continue
        try:
            paths[repo] = freeze_one(repo, pins[repo])
        except SystemExit:
            optional(repo, "冻结不了，原因见上一行", pins)
    return paths


def freeze_one(repo: str, pin: str) -> str:
    dst = os.path.join(SRC, repo)
    if not os.path.isdir(os.path.join(dst, ".git")):
        if os.path.isdir(dst):
            shutil.rmtree(dst)     # 10-15 用 git archive 解出来的旧冻结副本，没有 .git，换成持久克隆
        top = os.path.join(TOP, repo)
        run(["git", "clone", "-q", top if os.path.isdir(top) or repo not in FROM_GITHUB else remote_url(repo), dst], quiet=True)
    elif repo in FROM_GITHUB and not os.path.isdir(os.path.join(TOP, repo)):
        git(dst, "remote", "set-url", "origin", remote_url(repo))     # 改名以前从旧地址克隆的：旧地址以后是公开仓库
    git(dst, "fetch", "-q", "origin")
    if git(dst, "cat-file", "-t", pin, check=False) != "commit":
        # 公开版钉的是导出提交，在私有仓库的 public 分支上；持久克隆从 TOP/<repo> 只取得到它的本地分支。
        # 先让 TOP/<repo> 从 GitHub 取一遍（public 在里面），再按完整的提交号取过来（按提交号取要 v2 协议）
        top = os.path.join(TOP, repo)
        if not os.path.isdir(top):      # 直接从 GitHub 克隆的：按提交号取
            git(dst, "-c", "protocol.version=2", "fetch", "-q", "origin", pin)
            top = dst
        git(top, "fetch", "-q", "origin")
        full = git(top, "rev-parse", "-q", "--verify", pin + "^{commit}", check=False)
        if not full:
            die(f"{repo} 钉的 {pin} 在 {top} 取过 origin 以后还是没有：提交号对吗、推上去了吗")
        if top != dst:
            git(dst, "-c", "protocol.version=2", "fetch", "-q", "origin", full)
    git(dst, "checkout", "-q", "-f", "--detach", pin)    # 持久克隆只给出版用：上次留下的改动（试跑时盖过的文件）一律丢掉
    # 输入法 vendor 里编好的 librime、雾凇留着：luoke-ime b5a480b 起按版本写标记、对不上就重取重编（源码和包里的对得上，GPL；审查 2026-10-17）
    git(dst, "clean", "-qfdx", "-e", "/vendor", "-e", "/engines/*/vendor")
    full = git(dst, "rev-parse", "HEAD")
    with open(os.path.join(dst, ".luoke-commit"), "w") as f:
        f.write(full + "\n")
    log(f"冻结 {repo} @ {full[:7]} → {os.path.relpath(dst, ROOT)}")
    return dst


def leak_scan(pins: dict, src: dict) -> None:
    """内部版查四个仓库钉住的提交有没有泄漏词（照公开导出查，public_sync.py scan），有命中就停。
    安装包上传前还会再查一次（release.py leak_check），那次在评测之后：命中的话白评一个小时。这里在评测之前就停，
    不进安装包的文件（文档、测试）也查，下次公开导出不会停在它们上面。"""
    bad = []
    scanner = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public_sync.py")
    for repo in ["luoke-core"] + [r for r in ACCESSORIES if r in src]:
        d = ROOT if repo == "luoke-core" else src[repo]
        r = subprocess.run([PY, "-B", scanner, "scan", "--repo", d, "--rev", pins[repo]], capture_output=True, text=True)
        out = (r.stdout + r.stderr).strip()
        if r.returncode != 0 and repo in OPTIONAL:
            log(f"{repo} {pins[repo][:7]} 有泄漏词：\n" + out[-2000:])
            optional(repo, "钉住的提交里有泄漏词", pins, src)
        elif r.returncode != 0:
            bad.append(f"{repo} {pins[repo][:7]}：\n" + out[-2000:])
        else:
            log(f"{repo}：{out.splitlines()[-1] if out else '没有泄漏词'}")
    if bad:
        die("钉住的提交里有泄漏词，先在源码里清掉（公开导出、安装包的检查也会停在这里）：\n" + "\n".join(bad))


# ---- 配件 .app --------------------------------------------------------------------------------------------

def notarized(app: str) -> bool:
    ok = subprocess.run(["xcrun", "stapler", "validate", app], capture_output=True).returncode == 0
    lsapps._ls("-u", app)   # 校验会把它登记进 LaunchServices（luoke-mem 2026-10-16 发现），立刻注销
    return ok


def accessory_manifest(path: str) -> dict:
    """配件包里的清单：.app 在 Contents/Resources/ 下，扫描编出来的 luoke-scan/ 在 Resources/scan/ 下。读不了是 {}。"""
    for p in (os.path.join(path, "Contents", "Resources", "luoke-accessory.json"), os.path.join(path, "Resources", "scan", "luoke-accessory.json")):
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                return {}
    return {}


IN_VM = False      # main 里按实验室配置定：这一版的配件预编和主控在一次性 VM 里编（vm_build）


def in_vm(fn, what: str):
    """VM 里编；失败转成 die（check_bundled 的退回逻辑照旧接 SystemExit）。"""
    try:
        return fn()
    except vm_build.ERRORS as e:
        die(f"{what}：{type(e).__name__}：{e}")


def build_ime(src: str, out: str) -> str:
    """输入法按钉住的提交用它的 scripts/install.sh 打（luoke-ime 2026-10-16 给的做法）：签名、公证、staple，不装不注册。"""
    wait_for_keychain()        # 它也要公证
    env = dict(os.environ, LUOKE_NOTARIZE="1", LUOKE_OUT=out)
    env.pop("LUOKE_SKIP_BUILD", None)
    log("输入法：scripts/install.sh（编壳和引擎、公证，第一次要编 librime，几分钟）")
    r = subprocess.run(["zsh", os.path.join(src, "scripts", "install.sh")], cwd=src, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = (r.stdout or "")[-2500:] + "\n" + (r.stderr or "")[-2500:]
    log(tail.strip())
    if r.returncode != 0:
        die(f"输入法构建退出码 {r.returncode}")
    app = os.path.join(out, "LuokeIME.app")
    if not os.path.isdir(app) or not notarized(app):
        die("输入法：LuokeIME.app 不在或没公证")
    return app


def build_mail(src: str, mem_src: str, out: str) -> str:
    """螺壳邮件助手打进主控（ADR 0022）：这里只按钉住的提交先过一遍，过不了见 check_bundled，不等到打主控才发现。Python 没有编译这一步，
    所以用自带的 Python 连同钉住的 luoke_mem 导入它的服务：导入不了就是编不过。打进去的那份由 app/build_app.sh 放（release.py build 的 --repo luoke-mail=…）。"""
    stage, check = os.path.join(out, "mail.noindex"), os.path.join(out, "mail-check.noindex")
    for d in (stage, check):
        shutil.rmtree(d, ignore_errors=True)
    if IN_VM:
        log("螺壳邮件助手：scripts/build_for_luoke.sh 和导入检查（按钉住的提交，在 VM 里）")
        in_vm(lambda: vm_build.build_mail(src, mem_src, stage), "螺壳邮件助手")
        if not os.path.isdir(os.path.join(stage, "luoke_mail")):
            die("螺壳邮件助手：VM 里打出来的没有 luoke_mail")
        return stage
    log("螺壳邮件助手：scripts/build_for_luoke.sh（按钉住的提交）")
    r = subprocess.run(["sh", os.path.join(src, "scripts", "build_for_luoke.sh")], cwd=src, env=dict(os.environ, LUOKE_OUT=stage),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    log(((r.stdout or "")[-1500:] + "\n" + (r.stderr or "")[-1500:]).strip())
    if r.returncode != 0 or not os.path.isdir(os.path.join(stage, "luoke_mail")):
        die(f"螺壳邮件助手打包退出码 {r.returncode}")
    r = subprocess.run([PY, "-B", os.path.join(ROOT, "tools", "package_python_app.py"), "--manifest", os.path.join(src, "packaging", "accessory.json"),
                        "--package", os.path.join(stage, "luoke_mail"), "--package", os.path.join(mem_src, "luoke_mem"),
                        "--out", check, "--sign", "none", "--check"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    log(((r.stdout or "")[-1500:] + "\n" + (r.stderr or "")[-1500:]).strip())
    if r.returncode != 0:
        die(f"螺壳邮件助手：自带的 Python 导入不了，退出码 {r.returncode}")
    python = glob.glob(os.path.join(check, "*.app", "Contents", "Resources", "python", "bin", "python3"))
    r = subprocess.run(python[:1] + ["-B", "-c", "import luoke_mail.server"], cwd="/", capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={"PATH": "/usr/bin:/bin", "HOME": check, "LUOKE_MAIL_HOME": os.path.join(check, "home"), "PYTHONNOUSERSITE": "1"})
    if r.returncode != 0:
        log((r.stderr or "")[-1500:])
        die(f"螺壳邮件助手：导入 luoke_mail.server 退出码 {r.returncode}")
    shutil.rmtree(check, ignore_errors=True)
    return stage


def build_search(src: str, out: str) -> str:
    """螺壳搜索打进主控（ADR 0022）：这里只按钉住的提交先编一遍它的 scripts/build_helper.sh，编不过、有泄漏词见 check_bundled，不等到打主控才发现。
    打进去的那份由 app/build_app.sh 编（release.py build 的 --repo luoke-search=…）。"""
    stage = os.path.join(out, "search.noindex")
    shutil.rmtree(stage, ignore_errors=True)        # 退回重编时不拿上一次的程序去查
    if IN_VM:
        log("螺壳搜索：scripts/build_helper.sh（按钉住的提交编，在 VM 里）")
        in_vm(lambda: vm_build.build_search(src, stage), "螺壳搜索")
        if not os.path.exists(os.path.join(stage, "luoke-search")):
            die("螺壳搜索：VM 里编出来的没有 luoke-search")
        return stage
    env = {k: v for k, v in os.environ.items() if k not in ("LUOKE_SEARCH_DEV_APP", "SIGN_IDENTITY")}
    env["LUOKE_OUT"] = stage
    log("螺壳搜索：scripts/build_helper.sh（按钉住的提交编）")
    r = subprocess.run(["sh", os.path.join(src, "scripts", "build_helper.sh")], cwd=src, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    log(((r.stdout or "")[-1500:] + "\n" + (r.stderr or "")[-1500:]).strip())
    if r.returncode != 0 or not os.path.exists(os.path.join(stage, "luoke-search")):
        die(f"螺壳搜索打包退出码 {r.returncode}")
    return stage


def latest_scan_release() -> Optional[tuple]:
    """扫描最新的 release（不算草稿和预发布）：(tag, 它的提交)；没有，或者问不到 GitHub，就是 None。"""
    r = run(["gh", "release", "view", "--repo", SCAN_RELEASES, "--json", "tagName", "-q", ".tagName"], check=False, quiet=True)
    tag = (r.stdout or "").strip() if r.returncode == 0 else ""
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        return None
    r = run(["gh", "api", f"repos/{SCAN_RELEASES}/commits/{tag}", "-q", ".sha"], check=False, quiet=True)
    sha = (r.stdout or "").strip() if r.returncode == 0 else ""
    return (tag, sha) if re.fullmatch(r"[0-9a-f]{40}", sha) else None


def pick_scan(tag: str, pins: dict, pinned_by_hand: bool) -> None:
    """扫描用哪个提交：只有内部版（和本机版）取它最新的 release（--pin luoke-scan=<那个 tag 的提交> 可以指定一版），问不到就照顶层
    钉的。beta、它的 RC 和正式版照顶层钉的提交，不取最新：没经过 RC 的扫描不进 beta（11-05 审查）；钉的不是 release 的 tag，
    打包那一步停（内部版退回上一版钉的，见 check_bundled）。"""
    if pinned_by_hand or not tag.startswith(("internal-", "local-")):
        return
    rel = latest_scan_release()
    if rel:
        log(f"luoke-scan：用最新的 release {rel[0]}（{rel[1][:7]}），不用顶层钉的 {pins.get('luoke-scan', '—')[:7]}")
        pins["luoke-scan"] = rel[1]
    else:
        # 打进主控的，这一版不带它用户升上来就没有扫描了：照顶层钉的（不是 release 的 tag 的话，打包那一步退回上一版或停）
        log(f"luoke-scan：问不到它最新的 release，照顶层钉的 {pins.get('luoke-scan', '—')[:7]}")


def exported_tag(src: str) -> str:
    """beta、RC 钉的是公开 main 上的导出提交（public_sync，顶层 ADR 0017）：提交号和私有的不同，release 的 tag 打在它导出自的
    私有提交上。HEAD 是 Luoke Labs 的导出提交、导出自的私有提交是一个 v<版本> tag、按那个提交重新导出的树和 HEAD 的一样，
    就算那个 tag；不然是空串。
    「是一个 tag」：正好打在那个提交上，或者那个提交在它最近的 v<版本> tag 后面、整个仓库的树和 tag 的一模一样。用 PR 把 tag 合进
    发布分支，GitHub 总会多出一个提交（合并、squash、rebase 都是），内容和 tag 一样、提交号不一样；树一样，编出来的就是 tag 那份源码。
    导出自的私有提交和 tag 从哪来：冻结的克隆从 TOP/luoke-scan（私有仓库的克隆，不是公开仓库）取，钉的提交不在时
    freeze_one 让它整个 fetch origin（带上 public 分支，main 上的 tag 跟着取），build_scan 再 fetch --tags。"""
    head = git(src, "rev-parse", "HEAD")
    try:
        last, origin = public_sync.last_export(src, head)
        if last != head or public_sync.identity_ok(src, head):
            return ""
        if git(src, "cat-file", "-t", origin, check=False) != "commit":
            return ""
        tag = git(src, "describe", "--tags", "--exact-match", origin, check=False)
        same = ""
        if not re.fullmatch(r"v\d+\.\d+\.\d+", tag or ""):
            tag = git(src, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", origin, check=False)
            if not re.fullmatch(r"v\d+\.\d+\.\d+", tag or ""):
                return ""
            if git(src, "rev-parse", f"{origin}^{{tree}}") != git(src, "rev-parse", f"{tag}^{{tree}}"):
                return ""
            same = f"，和 {tag} 内容一样"
        if public_sync.write_tree(src, public_sync.export(src, origin)) != git(src, "rev-parse", "HEAD^{tree}"):
            return ""
    except public_sync.Stop:
        return ""
    log(f"螺壳扫描：{head[:7]} 是从 {tag}（{origin[:7]}{same}）导出的公开提交")
    return tag


def build_scan(src: str, out: str) -> str:
    """螺壳扫描打进主控（ADR 0022 的 11-05 修订）：这里只按 release 的 tag 先编一遍它的 scripts/package_app.py（编 Go、带上 SCAN_TOOLS
    的 ClamAV 和 YARA、临时签名、核对，离了 Homebrew 认一遍 EICAR），编不过、有泄漏词见 check_bundled，不等到打主控才发现；
    出来的 luoke-scan/ 也给 ClamAV 源码那一步读版本。打进去的那份由 app/build_app.sh 编（release.py build 的 --repo luoke-scan=…），
    签名跟主控走（release_sign.sh，保留各程序的标识）。冻结的提交不是 release 的 tag（release 上的 tar 包证明不了出处，不用它，
    11-05 审查）、源码有改动、编出来的版本和 tag 对不上，都停。"""
    git(src, "fetch", "-q", "--tags", "origin")
    tag = git(src, "describe", "--tags", "--exact-match", "HEAD", check=False)
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag or ""):
        tag = exported_tag(src)
    if not tag:
        die(f"扫描：冻结的 {git(src, 'rev-parse', '--short', 'HEAD')} 不是一个 release 的 tag（v<版本>），也不是从这样的 tag 导出的公开提交")
    # 冻结时自己写的 .luoke-commit（freeze_one）不算改动：扫描仓库不忽略它（internal-1106-3 停在这里）
    if git(src, "status", "--porcelain", "--", ".", ":(exclude).luoke-commit", check=False):
        die("扫描：冻结的源码有改动")
    stage = os.path.join(out, "scan.noindex")
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    os.makedirs(stage)
    env = dict(os.environ, LUOKE_SCAN_TOOLS=SCAN_TOOLS)
    team = release.release_team()
    if team:
        env["LUOKE_RELEASE_TEAM"] = team
    if IN_VM:
        log(f"螺壳扫描：按 {tag} 先编一遍（scripts/package_app.py，在 VM 里）")
        in_vm(lambda: vm_build.build_scan(src, stage, team), "螺壳扫描")
    else:
        log(f"螺壳扫描：按 {tag} 先编一遍（scripts/package_app.py）")
        r = subprocess.run([PY, "-B", os.path.join(src, "scripts", "package_app.py"), "--out", stage, "--tools-from", SCAN_TOOLS],
                           cwd=src, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        log(((r.stdout or "")[-2500:] + "\n" + (r.stderr or "")[-2500:]).strip())
        if r.returncode != 0:
            die(f"螺壳扫描打包退出码 {r.returncode}")
    built = os.path.join(stage, SCAN_FOLDER)
    m = accessory_manifest(built)
    if os.path.islink(built) or not m:
        die(f"螺壳扫描：编出来的 {SCAN_FOLDER}/ 里没有配件清单")
    if m.get("accessory") != "luoke-scan":
        die(f"螺壳扫描：编出来的配件标识是 {m.get('accessory')}，不是 luoke-scan")
    if m.get("version") != tag[1:]:
        die(f"螺壳扫描：编出来的版本 {m.get('version')} 和 tag {tag} 对不上")
    return built


def sign_built(built: str, out: str, sign_args: list) -> str:
    """配件自己打好的临时签名 .app：放进 out，正式签名、公证（release_sign.sh），核对公证票据。"""
    app = os.path.join(out, os.path.basename(built))
    if os.path.lexists(app):
        lsapps.remove_app(app)
    run(["ditto", built, app], quiet=True)
    lsapps._ls("-u", built)
    wait_for_keychain()
    run([os.path.join(ROOT, "tools", "release_sign.sh"), app, "--notarize"] + sign_args)
    if not notarized(app):
        die(f"{os.path.basename(app)}：没公证上")
    return app


def build_apps(tag: str, pins: dict, src: dict, prev_pins: dict, out: str, own: Optional[dict] = None) -> dict:
    """配件 .app：钉住的提交和 luoke-mem 都没变就沿用。先看这一版自己上一次已经打好的（续跑，own 里每项记着当时的 mem），再看上一版。"""
    os.makedirs(out, exist_ok=True)
    apps = {}
    for repo in [r for r in APP_ACCESSORIES if r in src]:
        if repo in OPTIONAL:
            try:
                app_for(repo, tag, pins, src, prev_pins, out, own, apps)
                # 清单那一步要求包里的配件标识就是这个名字（luoke-audit 改名 luoke-scan 的过渡期：旧标识的包这一版不带）
                got = accessory_manifest(apps[repo]).get("accessory")
                if got != repo:
                    die(f"{repo}：包里的配件标识是 {got}，不是 {repo}")
                # 安装包的泄漏词（release.py 在清单那一步查，命中整版停）：新配件这里先查，命中就这一版不带它
                release.leak_check(apps[repo], repo)
            except SystemExit:
                optional(repo, "打不出包或包里有泄漏词，原因见上面", pins, src, apps)
        else:
            app_for(repo, tag, pins, src, prev_pins, out, own, apps)
    for repo in ("luoke-search", "luoke-mail", "luoke-scan"):
        if repo in src:
            built = check_bundled(repo, tag, pins, src, prev_pins, out)
            if repo == "luoke-scan":
                apps[repo] = built          # 不进发布清单（不在 APP_ACCESSORIES）：给 ClamAV 源码那一步读版本
    return apps


def last_published_pin(repo: str, tag: str, root: Optional[str] = None) -> str:
    """最近发布出去的那版内部版里 repo 钉的提交（编不过时退回它）。不评测的版沿用证据的那一版是最后真评过的，可能早好几版：
    11-09 internal-1109-6 退回到 internal-1109 的扫描 0.3.8，前两版发的已经是 0.3.10。那一版自己也是退回来的（timeline.json 的 kept）
    不算，不然退一次以后每版都跟着旧的。没有就返回空，调用方用沿用证据的那一版。
    root 是出版克隆（releases/ 在那里）；不给就是这份仓库。流水线钉版取不到扫描的 tag 时也用它（release_daemon.pins_now）。"""
    best, newest = "", 0.0
    for p in glob.glob(os.path.join(root or ROOT, "releases", "internal-*", "steps.json")):
        d = os.path.dirname(p)
        if os.path.basename(d) == tag or not re.fullmatch(r"internal-\d{4}(-\d+)?", os.path.basename(d)):
            continue
        try:
            if "publish" not in json.load(open(p, encoding="utf-8")):
                continue
            tl = os.path.join(d, "timeline.json")
            if os.path.exists(tl) and repo in (json.load(open(tl, encoding="utf-8")).get("kept") or {}):
                continue
            pin = (json.load(open(os.path.join(d, "pins.json"), encoding="utf-8")).get("pins") or {}).get(repo)
        except (OSError, ValueError):
            continue
        if pin and os.path.getmtime(p) > newest:
            best, newest = pin, os.path.getmtime(p)
    return best


def check_bundled(repo: str, tag: str, pins: dict, src: dict, prev_pins: dict, out: str) -> str:
    """收进主控的应用（螺壳搜索、螺壳邮件助手、螺壳扫描）跟着主控走，发布清单里没有它：这一版不带，用户升上来就没有这个应用了，所以编不过不走 optional。
    内部版退回最近发布的那版内部版钉的提交（last_published_pin，没有再用沿用证据的那一版），RC、正式版停（11-05 定）。退回去也编不过，或者没有上一版可退，内部版也停。返回先编出来的那份。"""
    def build() -> str:
        if repo == "luoke-search":
            return build_search(src[repo], out)
        if repo == "luoke-scan":
            return build_scan(src[repo], out)
        return build_mail(src[repo], src["luoke-mem"], out)
    try:
        built = build()
        release.leak_check(built, repo)
        return built
    except SystemExit:
        old = last_published_pin(repo, tag) or ((prev_pins or {}).get("pins") or {}).get(repo)
        if not tag.startswith(("internal-", "local-")) or not old or old == pins[repo]:
            raise
    TIMELINE.data.pop("failed", None)      # 这一版没有停在这里
    log(f"这一版没有停：{repo} 这个提交编不过或有泄漏词，接着退回上一版（泄漏词的详情只在终端输出里）")
    keep_previous(repo, old, "", pins, src, note=f"{repo}：{pins[repo][:7]} 编不过或有泄漏词，这一版退回上一版的 {old[:7]}（原因见上面）")
    built = build()
    release.leak_check(built, repo)
    return built


def note_unverified_bundled(tag: str, src: dict) -> None:
    """配方阶段放过的（release.evidence_gate：打进主控的搜索、扫描、邮件助手、记忆这一版没有评测证据，内部版照出）写进流程报告和发布说明，
    不能只留在日志里。写的是这一版实际怎样（release.unverified_effect）：一个版本的证据都没有的，任务全关；
    有别的版本的证据的，任务照台账开着，但这一版没评测过。"""
    verified = Recipe.load(os.path.join(ROOT, "recipes", f"{tag}.json")).verified
    for repo, what in (("luoke-search", "luoke-search.embed"), ("luoke-scan", "luoke-scan 的任务"),
                       ("luoke-mail", "luoke-mail 的任务"), ("luoke-mem", "luoke-mem 的任务")):
        path = src.get(repo)
        try:
            bad = release.bundled_unverified(path, verified) if path else None
            effect = release.unverified_effect(path, verified) if bad else ""
        except (OSError, ValueError, KeyError):
            bad = None
        if bad:
            note = f"{repo}：{bad} 这一版没有评测证据，{effect}（看 {what} 哪几档关着或没评成）"
            TIMELINE.data.setdefault("kept", {})[f"{repo}.evidence"] = note
            TIMELINE.save()
            log(note)


def app_for(repo: str, tag: str, pins: dict, src: dict, prev_pins: dict, out: str, own: Optional[dict], apps: dict) -> None:
    """一个配件的 .app 放进 apps：这一版上一次打好的、上一版的（都没变时沿用），或者现打。"""
    mine = ((own or {}).get("apps") or {}).get(repo) or {}
    if mine.get("mem") and mine.get("pin") == pins[repo] and mine["mem"] == pins.get("luoke-mem") and os.path.isdir(mine.get("app", "")):
        apps[repo] = mine["app"]
        log(f"{repo}：这一版上一次已经打好（{mine['app']}），接着用")
        return
    prev = (prev_pins or {}).get("apps", {}).get(repo)
    same_mem = (prev or {}).get("mem", ((prev_pins or {}).get("pins") or {}).get("luoke-mem")) == pins.get("luoke-mem")
    if prev and prev.get("pin") == pins[repo] and same_mem and os.path.isdir(prev.get("app", "")):
        apps[repo] = prev["app"]
        log(f"{repo}：钉住的提交和 luoke-mem 都和上一版一样，沿用 {prev['app']}")
        return
    apps[repo] = build_ime(src[repo], out)
    if prev and prev.get("pin") and prev["pin"] != pins[repo] and not unchanged_since(src[repo], prev["pin"], pins[repo]):
        # 代码变了、版本号没变：主控按版本号决定要不要升级，装着旧版的机器会悄悄留在旧版（10-19 输入法 5ddf047 就这样没到开发机上）。
        # 不停、也不拿掉，钉回上一版的提交、沿用上一版的包（11-04 定；口径同截版脚本的退回）。
        # 版本号不替配件加：版本号归配件自己管，这边加了会和它下一次自己升的号撞上
        new_v, old_v = app_version(apps[repo]), app_version(prev.get("app", ""))
        if new_v and new_v == old_v:
            keep_previous(repo, prev["pin"], new_v, pins, src)
            del apps[repo]
            app_for(repo, tag, pins, src, prev_pins, out, own, apps)     # 这下和上一版同一个提交：沿用它的包


def keep_previous(repo: str, old_pin: str, version: str, pins: dict, src: dict, note: str = "") -> None:
    """这一版沿用上一版的 repo：钉住的提交改回上一版的，冻结的源码也切回去（后面的评测、差异对比看的都是它）；
    记进 timeline.json 的 kept，流程报告、/release 的回复、发布说明里写出来，负责人好去升版本号。"""
    note = note or f"{repo}：{old_pin[:7]}→{pins[repo][:7]} 改了代码、版本号还是 {version}，这一版沿用 {version}（请升版本号）"
    TIMELINE.data.setdefault("kept", {})[repo] = note
    TIMELINE.save()
    log(note)
    pins[repo] = old_pin
    src[repo] = freeze_one(repo, old_pin)


def app_version(app: str) -> Optional[str]:
    return accessory_manifest(app).get("version")


# ---- 评测：沿用 + 分机器跑 -------------------------------------------------------------------------------------

def unchanged_since(src: str, since: str, pin: str, paths: Optional[list] = None) -> bool:
    """配件从上次评测时的提交到钉住的提交，除文档外没改动；给了 paths 就只看这些路径（列了的 .md 也看）。since 可能是短号。
    paths 得是非空的字符串列表，每一项在钉住的提交里都在：`git diff --quiet` 对两个提交里都没有的路径照样返回 0，
    写错一个路径、或者配件把目录挪了，会一直被当成「没变」。不合就退回看整个仓库。"""
    if not since:
        return False
    if paths is not None and not paths_hold(src, pin, paths):
        log(f"评测表的 paths 在 {os.path.basename(src)} {str(pin)[:7]} 里对不上（{paths}），这一项照整个仓库看")
        paths = None
    spec = list(paths) if paths else [".", ":(exclude)docs", ":(exclude)*.md"]
    r = subprocess.run(["git", "-C", src, "diff", "--quiet", since, pin, "--", *spec],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode == 0


def paths_hold(src: str, pin: str, paths) -> bool:
    """paths 是非空的字符串列表，每一项（文件或目录）在钉住的提交里都在。"""
    if not isinstance(paths, list) or not paths or not all(isinstance(x, str) and x.strip("/") for x in paths):
        return False
    for x in paths:
        r = subprocess.run(["git", "-C", src, "cat-file", "-e", f"{pin}:{x.rstrip('/')}"], capture_output=True)
        if r.returncode != 0:
            return False
    return True


def eval_paths(spec: dict) -> Optional[list]:
    """评测表这一条写了 paths（评测实际看的配件路径，配件提、主控收进评测表）：沿用时只看这些路径加评测程序和题集本身。
    没写就是 None，照旧看整个配件仓库（文档除外）；写得不成样子（不是非空的字符串列表）也当没写。
    漏写了路径会沿用过时的结果，所以只认写明的，不猜。"""
    paths = spec.get("paths")
    if not isinstance(paths, list) or not paths or not all(isinstance(x, str) and x.strip("/") for x in paths):
        return None
    out = list(paths)
    for x in list(spec.get("command") or [])[1:] + [spec.get("evalset") or ""]:
        if x and not x.startswith(("/", "{", "-")) and "/" in x and "{" not in x:
            out.append(x)
    return sorted(set(out))


def reusable(old: dict, spec: dict, src: dict, pins: dict, recipe, ignore_hub: bool = False) -> bool:
    """上一版的这条证据能不能沿用（审查 2026-10-17：之前只看配件自己的 diff 和配方里的引擎版本字符串）。全部满足才沿用：
    配件自己没改（评测表这一条写了 paths 的只看这些路径）、主控代码没改（luoke_core/）、实际跑的引擎是配方的版本、评测表这一条没改、题集和语料的哈希没变、依赖的配件没改。
    缺任何一个字段（旧版证据）就不沿用。读不到评测结果记的没过（release.unreadable）也不沿用、续跑时重评：那是评测程序的毛病，不是这一版的结果。"""
    if release.unreadable(old):
        return False
    acc = spec["accessory"]
    if not unchanged_since(src[acc], old.get("accessory_commit"), pins[acc], eval_paths(spec)):
        return False
    hub = old.get("hub_commit")
    if ignore_hub:
        pass        # 金丝雀（ADR 0008 修订 2026-10-23）：只看主控以外的条件，主控变没变由金丝雀的原始答复来证明
    elif not hub or subprocess.run(["git", "-C", ROOT, "diff", "--quiet", hub, pins["luoke-core"], "--", "luoke_core"],
                                 capture_output=True).returncode != 0:
        return False
    if old.get("engine_actual") != recipe.engine.get("version"):
        return False
    if release.bundled_engine_version(recipe) and old.get("engine_commit") != recipe.engine.get("commit"):
        return False        # 螺壳引擎：同一个版本号换了提交也是换了引擎
    if old.get("eval_spec_sha256") != release.sha256_text(json.dumps(spec, sort_keys=True, ensure_ascii=False)):
        return False
    es = (old.get("evalset") or {})
    path = os.path.join(src[acc], es.get("path") or "")
    in_repo = "ime_corpus" not in (spec.get("requires") or [])      # 输入法的题集是仓库外的私人语料：只记了文件名，由下面的 corpus_sha256 核
    if not es.get("path") or (in_repo and not os.path.isfile(path)):
        return False
    # 记录里的 sha256 有两种：文件哈希，或评测程序自己算的题集哈希（run_tasks、run_typing、run_topics 都是后者，之前这几项永远沿用不了，
    # internal-1018 栽过）。题集文件在配件仓库里，上面已经核过配件从那次评测到钉住的提交没改，题集也就没变；这里只要求记录里有哈希
    if not es.get("sha256"):
        return False
    # 出版机器上还没放语料时（过渡期）：10-22 定，输入法没改就沿用（上面已经核过配件和依赖都没改），
    # 不核语料哈希；输入法改了，plan_eval 停下来，回 MBP 评。语料放过去以后照常核
    if "ime_corpus" in (spec.get("requires") or []) and os.path.isfile(IME_CORPUS) and old.get("corpus_sha256") != release.download.sha256_file(IME_CORPUS):
        return False
    for dep in spec.get("depends") or []:
        if not unchanged_since(src[dep], (old.get("dep_commits") or {}).get(dep), pins[dep]):
            return False
    return True


# 金丝雀挑哪条（ADR 0008 修订 2026-10-23，定"挑长提示的"）：按这个顺序取这一档开着的第一条。topics 一次喂整批材料，
# 走得到截断、内存重试这些短任务走不到的分支；thread 也是长的；都没有再取别的
# 扫描的排在最后：记忆、邮件自己改了（它们的格子本来就要重评，挑不出金丝雀）时，同一档里别的配件没变的格子
# 还能靠扫描的这一条核，不用整档全评。
CANARY_ORDER = ["luoke-mem.topics", "luoke-mail.thread", "luoke-mail.triage", "luoke-mail.cleanup", "luoke-scan.identify"]
FULL_EVAL_DAYS = 7          # 每周至少全评一次（金丝雀的保底之二）


def plan_eval(tag: str, pins: dict, src: dict, prev: str, template: str, tiers: list, evals: dict, only: list = None,
              prev_led: Optional[dict] = None, canary_ok: bool = False, engine_sha256: str = "") -> tuple:
    """返回 (要跑的 {档: [任务]}, 沿用的 [(档, 记录)], 挪到发布后的 [(档, 任务)], 金丝雀 {档: {"task", "old", "rest": [(任务, 记录)]}})。
    金丝雀（canary_ok，ADR 0008 修订）：一格只差"主控代码变了"、别的条件都满足时不直接重评，每档挑一条先评，
    原始答复和上一版逐字节一样，这一档其余这样的格子沿用（评测那一步做比对）；不一样就照旧全评。
    挪到发布后（10-23，规则不变）：上一版关着、这一版也开不了的格子——上一版发布后没补满 3 遍——这一版评了也照"关"发，
    不占发布前的时间，发布后和复测一起评、补满 3 遍，下一版据此打开。上一版补满了的留在发布前评（这一版评过就开）。hold 着的格子不评（11-20：评了也开不了，beta2-rc3 的 hello 在 16 GB 档白占 1 小时；台账照「这一版没评、hold 着」记关着；要开时删掉 hold，照规矩连过 3 遍）。用专用模型（不是本档底座）的任务只在最高档评一次（质量和档无关，beta0 也只评 128），
    评测表写了 per_tier 的除外（嵌入：起不起得来是按档的）。配件还没进流水线（没钉住、没有冻结的源码）的任务不评，台账沿用上一版（新任务就是关着）。
    续跑（10-19：出版步骤要能续跑）：这一版自己上一次没跑完时已经有的证据，满足沿用条件就留着不重跑，不算"沿用"。
    engine_sha256：螺壳引擎的配方这一版要打进主控的那份程序的 sha256（编好的 built.json 记的，main 在计划之前编好或读出）。
    这一版自己评的证据（不是 reused_from 沿用、拷来的）记的 engine_sha256 和它不一样——编好的目录被清掉、续跑时重编了——
    这一格不留，直接重评（不挪到发布后、不当金丝雀），build 阶段才核得上。没记这个字段的旧证据、沿用来的证据照旧。"""
    recipe = Recipe.load(template)
    prev_ev = release.load_evidence(os.path.join(ROOT, "releases", prev)) if prev else {}
    own_ev = release.load_evidence(os.path.join(ROOT, "releases", tag))
    tasks = [t for t in evals if not t.startswith("_") and (not only or t in only)]
    outside = [t for t in tasks if evals[t]["accessory"] not in src]
    if outside:
        log("配件还没进流水线，这一版不评：" + "、".join(outside))
        tasks = [t for t in tasks if t not in outside]
    top = max(tiers, key=int)
    to_run: dict = {}
    reused = []
    deferred = []
    hub_only: dict = {}
    held: list = []
    rebuilt: list = []
    for tier in tiers:
        plan = release.plan_combos(recipe, [tier], tasks)
        for (task, key), c in plan.items():
            spec = evals[task]
            if c["model"] != recipe.base_for(tier) and tier != top and not spec.get("per_tier"):
                continue
            if str(tier) in (spec.get("held_unsupported") or {}):
                held.append(f"{task} {tier} GB")
                continue          # hold 着：评了也开不了，不评（台账照「这一版没评、hold 着」关着）
            mine = own_ev.get((task, key, tier))
            if mine and not mine.get("reused_from") and stale_engine(mine, engine_sha256):
                rebuilt.append(f"{task} {tier} GB")
                to_run.setdefault(tier, []).append(task)
                continue          # 评的是重编之前的那份引擎：重评
            if mine and not mine.get("reused_from") and reusable(mine, spec, src, pins, recipe):
                continue          # 上一次已经评好了
            if mine and mine.get("canary") and mine.get("reused_from") == prev and canary_still_holds(own_ev, mine["canary"], tier, evals, src, pins, recipe) \
                    and reusable(mine, spec, src, pins, recipe, ignore_hub=True):
                continue          # 上一次金丝雀核过、已经沿用了：续跑不再挑一个金丝雀重评（internal-1026-2 续跑时换挑了 thread，没对上，整档重评；多半是邮件答复里的 base_url 带这一版的目录，见 strip_volatile）
            old = prev_ev.get((task, key, tier))
            if old and reusable(old, spec, src, pins, recipe):
                reused.append((tier, old))
            elif closed_cant_open(task, tier, prev_led, evals):
                deferred.append((tier, task))
            elif canary_ok and old and reusable(old, spec, src, pins, recipe, ignore_hub=True):
                hub_only.setdefault(tier, []).append((task, old))
            else:
                to_run.setdefault(tier, []).append(task)
    if held:
        log("hold 着、这一版不评：" + "、".join(held))
    if rebuilt:
        log(f"螺壳引擎重编过（现在是 sha256 {engine_sha256[:12]}…），这一版先前用旧的那份评的格子重评：" + "、".join(rebuilt))
    canary: dict = {}
    for tier, cells in hub_only.items():
        def is_on(task):
            return ((prev_led or {}).get(task) or {}).get(str(tier), {}).get("state", "on") == "on"
        names = [t for t, _ in cells]
        # 只从 CANARY_ORDER 里挑（只看模型答复的生成任务）。输入法的 rerank、predict 不行：结果里有"在时限内来不来得及"
        # 这类跟速度有关的数（10-25：internal-1025-2 的 rerank changed 81 对 82），逐字节比永远对不上。没有可挑的这一档就全评
        pick = next((t for t in CANARY_ORDER if t in names and is_on(t)), None) or next((t for t in CANARY_ORDER if t in names), None)
        if pick is None:
            to_run.setdefault(tier, []).extend(names)
            continue
        old = dict(cells)[pick]
        canary[tier] = {"task": pick, "old": old, "rest": [(t, o) for t, o in cells if t != pick]}
        to_run.setdefault(tier, []).append(pick)
    need = sorted({f"{t} {task}" for t, ts in to_run.items() for task in ts if "ime_corpus" in (evals[task].get("requires") or [])})
    if need and not os.path.isfile(IME_CORPUS):
        die("要重评输入法（" + "、".join(need) + "），它读的私人语料只在开发机上（10-22 定：输入法改了回 MBP 评）。"
            "这台机器上还没有语料（LUOKE_IME_CORPUS）：请在 MBP 上出这一版，或请 luoke-ime 把语料放过来")
    # 金丝雀会挑的那几个任务排在每一档最前面（按 CANARY_ORDER），总在刚起的引擎上跑：16 GB 测试机（M1、9B）上，同一个任务前面先跑过
    # 别的，温度 0 的答复也会差几个字（10-25 查清：1024、1024-2 的 16 档 topics 排在邮件后面，1025-3 排第一，三份不一样；
    # 同样排第一，新旧两版主控的答复逐字节一样）。这样每一版的金丝雀原始答复才比得上
    for tier in to_run:
        to_run[tier] = canary_first(to_run[tier], (canary.get(tier) or {}).get("task"))
    return to_run, reused, deferred, canary


def stale_engine(d: dict, engine_sha256: str) -> bool:
    """这条证据记的评测程序 sha256 和这一版要打进主控的那份不一样。两边有一边没有（oMLX 的配方、没记这个字段的旧证据）不算。"""
    return bool(engine_sha256 and d.get("engine_sha256") and d["engine_sha256"] != engine_sha256)


def canary_still_holds(own_ev: dict, task: str, tier: str, evals: dict, src: dict, pins: dict, recipe) -> bool:
    """这一版自己评的那条金丝雀还在、还满足沿用条件（钉住的提交没变）：靠它沿用的格子续跑时照旧沿用"""
    return any(t == task and str(g) == str(tier) and not d.get("reused_from") and reusable(d, evals[task], src, pins, recipe)
               for (t, _k, g), d in own_ev.items())


def canary_first(tasks: list, pick: Optional[str] = None) -> list:
    """这一档的金丝雀（pick，可能不在 CANARY_ORDER 里，例如只剩输入法的档）排第一，其余会被挑的按 CANARY_ORDER，再往后保持原来的顺序"""
    rank = {t: i + 1 for i, t in enumerate(CANARY_ORDER)}
    if pick:
        rank[pick] = 0
    return sorted(tasks, key=lambda t: rank.get(t, len(rank) + 1))


def canary_matches(tag: str, tier: str, task: str, old: dict) -> tuple:
    """金丝雀的原始答复和上一版那一条逐字节一样吗（去掉用时、日期、标签这些每次都变的字段）。返回 (一样不一样, 说明)。"""
    ev_dir = os.path.join(ROOT, "releases", tag, "evidence")
    mine = [d for (t, _k, g), d in release.load_evidence(os.path.join(ROOT, "releases", tag)).items() if t == task and str(g) == str(tier)]
    if not mine:
        return False, "金丝雀没出证据"
    new = mine[0]
    if (new.get("score"), new.get("hard_ok")) != (old.get("score"), old.get("hard_ok")):
        return False, f"分数 {new.get('score')} 对上一版 {old.get('score')}"
    def raw_of(d, base):
        r = d.get("raw")
        if not r:
            return None
        for cand in (os.path.join(base, r), os.path.join(base, "raw", str(tier), os.path.basename(r)), os.path.join(base, "raw", os.path.basename(r))):
            if os.path.exists(cand):
                with open(cand, encoding="utf-8") as f:
                    return json.load(f)
        return None
    a = raw_of(new, ev_dir)
    b = raw_of(old, os.path.dirname(old["_file"]))
    if a is None or b is None:
        return False, "找不到原始答复"
    if strip_volatile(a) != strip_volatile(b):
        return False, "原始答复不一样"
    return True, "原始答复和上一版逐字节一样"


VOLATILE = re.compile(r"(sec|seconds|_ms$|^ms$|time|latency|wall|elapsed|date|duration|label|release|hub|sock|path|file|machine|host|^base_url$|^python$|^version$)", re.I)


def strip_volatile(x):
    """比对前去掉每次都会变、和模型答复无关的字段（用时、日期、标签、路径、配件自己的版本号：
    能走到金丝雀这一步的格子，配件评测读的文件已经核过没变，版本号只是跟着别处的改动升的）"""
    if isinstance(x, dict):
        return {k: strip_volatile(v) for k, v in x.items() if not VOLATILE.search(str(k))}
    if isinstance(x, list):
        return [strip_volatile(v) for v in x]
    return x


def canary_allowed(tag: str, reuse_rc: Optional[str] = None) -> tuple:
    """这一版能不能用金丝雀（保底之二、之三）：beta、公开版一律全评；离上一次全评超过 7 天也全评。返回 (能不能, 说明)。
    例外（11-26）：负责人开了 --reuse-rc 的 beta（reuse_rc 是沿用的候选版），只差主控代码的格子每档先跑金丝雀、和那个候选版逐字节比，
    一样才沿用。候选版本身是全评过的（beta_eval_source 只挑全评的），主控只改了一点（beta2 只改了下载队列）不用整版重评 2.5 小时"""
    if reuse_rc and re.fullmatch(r"beta\d+(\.\d+)?", tag):
        return True, ""
    if not re.match(r"(internal|local|studio)-", tag):
        return False, "beta 和公开版一律全评"
    newest = 0.0
    for p in glob.glob(os.path.join(ROOT, "releases", "*", "pins.json")):
        try:
            d = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        # 候选版全评过不算：它的证据不进内部版沿用的那条链（previous_release 不挑候选版）
        if d.get("tag") != tag and d.get("eval_mode") == "full" and not re.search(r"-rc\d+$", d.get("tag") or ""):
            newest = max(newest, os.path.getmtime(p))
    if time.time() - newest > FULL_EVAL_DAYS * 86400:
        return False, f"{FULL_EVAL_DAYS} 天内没全评过，这一版全评"
    return True, ""


def closed_cant_open(task: str, tier: str, prev_led: Optional[dict], evals: dict) -> bool:
    """上一版这一格明确关着、没 hold、发布后也没补满 3 遍：这一版不管评不评都关着（support.decide）"""
    if not prev_led:
        return False
    cell = (prev_led.get(task) or {}).get(str(tier)) or {}
    if cell.get("state") != "off" or str(tier) in (evals.get(task, {}).get("held_unsupported") or {}):
        return False
    runs = cell.get("runs") or []
    return not (len(runs) >= support.RUNS_TO_OPEN and all(runs[:support.RUNS_TO_OPEN]))


def no_eval_allowed(tag: str) -> bool:
    """--no-eval 只给内部版：beta、候选版一律全评，本机版本来就只评改过的"""
    return bool(re.fullmatch(r"internal-\d{4}(-\d+)?", tag))


def rc_evals_done(rec: str) -> bool:
    """候选版的评测跑完了吗：timeline.json 里到过 diff 这一步（各档评完、合并以后才走到；停在差异上没放行的也算评完了）。
    评测中途停下的候选版证据不全"""
    try:
        with open(os.path.join(rec, "timeline.json"), encoding="utf-8") as f:
            phases = json.load(f).get("phases") or []
    except (OSError, ValueError, AttributeError):
        return False
    return any(isinstance(p, dict) and p.get("name") == "diff" for p in phases)


def full_eval_candidate(tag: str, name: Optional[str], root: str = "") -> bool:
    """name 是 tag 自己的候选版（betaN-rcM），releases/ 里有证据、pins.json 记着全评"""
    m = re.fullmatch(re.escape(tag) + r"-rc(\d+)", name or "")
    rec = os.path.join(root or ROOT, "releases", name or "")
    if not m or not os.path.isdir(os.path.join(rec, "evidence")):
        return False
    try:
        with open(os.path.join(rec, "pins.json"), encoding="utf-8") as f:
            return json.load(f).get("eval_mode") == "full"
    except (OSError, ValueError, AttributeError):
        return False


def reuse_candidate(tag: str, root: str = "", baseline: Optional[str] = None) -> str:
    """--reuse-rc：beta 沿用它的候选版（betaN-rcM）真评过的证据。
    挑哪个候选版只有一种依据（11-26 补审）：出版流水线定的差异基线（--prev，出版历史里这个 beta 最近一个出好了的候选版），
    证据和开关、差异照同一个候选版。基线是这个 beta 的候选版、全评过，就用它。
    基线用不了（不是这个 beta 的候选版、没证据、不是全评）才照 releases/ 挑：只认有证据、pins.json 记着全评的
    （候选版本来不许 --no-eval，这里再核一遍）；评测跑完了的（rc_evals_done）优先，都没跑完才挑号最大的。这时证据和基线不是同一个，
    由 candidate_mismatch 写进日志和发布说明，不悄悄换。一个都没有就停：开了这个开关又找不到候选版，不悄悄退回全评，让人知道。
    哪些格子能沿用照内部版的同一套条件逐格核（reusable）：配件、主控代码、实际跑的引擎、评测表、题集都没变才沿用，其余照旧重评。"""
    if not re.fullmatch(r"beta\d+(\.\d+)?", tag):
        die(f"{tag}：--reuse-rc 只给 beta（betaN[.M]）")
    if full_eval_candidate(tag, baseline, root):
        n_ev = len(glob.glob(os.path.join(root or ROOT, "releases", baseline, "evidence", "*.json")))
        log(f"--reuse-rc：用差异基线 {baseline}（{n_ev} 条证据）")
        return baseline
    base = os.path.join(root or ROOT, "releases")
    found = []
    for n in os.listdir(base) if os.path.isdir(base) else []:
        m = re.fullmatch(re.escape(tag) + r"-rc(\d+)", n)
        if not m or not os.path.isdir(os.path.join(base, n, "evidence")):
            continue
        try:
            with open(os.path.join(base, n, "pins.json"), encoding="utf-8") as f:
                mode = json.load(f).get("eval_mode")
        except (OSError, ValueError):
            continue
        if mode == "full":
            found.append((rc_evals_done(os.path.join(base, n)), int(m.group(1)), n))
    if not found:
        die(f"--reuse-rc：releases/ 里没有 {tag} 全评过的候选版（{tag}-rcM），没有证据可沿用")
    done, _, name = max(found)
    n_ev = len(glob.glob(os.path.join(base, name, "evidence", "*.json")))
    log(f"--reuse-rc：差异基线 {baseline or '没有'} 用不了，照 releases/ 挑 {name}（{'评测跑完了' if done else '评测没跑完，没有跑完了的候选版'}，{n_ev} 条证据）")
    return name


def candidate_mismatch(eval_from: Optional[str], baseline: Optional[str]) -> str:
    """beta 的评测证据沿用的候选版和差异、开关对照的基线不是同一个：返回写进日志和发布说明的一句话；一致或没沿用就空"""
    if not eval_from or eval_from == baseline:
        return ""
    return (f"评测证据沿用候选版 {eval_from}，开关和差异对照的却是 {baseline or '（没有基线）'}，"
            f"两者不是同一版：开关照 {baseline or '默认'} 定，沿用的分数来自 {eval_from}。")


def beta_eval_source(tag: str, recorded: Optional[str], reuse_rc: bool, accept: bool, root: str = "",
                     baseline: Optional[str] = None) -> Optional[str]:
    """beta 这一次的评测证据沿用哪个候选版（None：全评）。带 --reuse-rc：用这一版上次记下的（续跑），没记过就挑一个；
    只带 --accept（差异停下后放行）：上次记下了就接着沿用，不然续跑会把沿用的格子重评一遍；
    别的情况（不带开关重发）：不沿用、全评，上次记下的作废，这是负责人关掉沿用的办法。"""
    if not re.fullmatch(r"beta\d+(\.\d+)?", tag):
        return None
    if recorded and not os.path.isdir(os.path.join(root or ROOT, "releases", recorded, "evidence")) and (reuse_rc or accept):
        # 记下的候选版不在了：照旧"沿用"只会悄悄全评。带 --reuse-rc 就重新挑；只带 --accept 停下，让负责人选
        if not reuse_rc:
            die(f"上次记下沿用的候选版 {recorded} 不在了（releases/{recorded}/evidence）：带 --reuse-rc 重新挑一个，或者不带开关重发、全评")
        log(f"上次记下沿用的候选版 {recorded} 不在了，重新挑")
        recorded = None
    if reuse_rc:
        return recorded or reuse_candidate(tag, root, baseline)
    if accept and recorded:
        return recorded
    return None


def drop_reused(tag: str, src_tag: str, root: str = "") -> int:
    """不再沿用 src_tag：删掉这一版里从它拷来的证据（reused_from 是它的）和跟着拷来的原始答复。
    不删的话，这一次不评的格子（挪到发布后、hold 着）还留着候选版的结果，差异和台账照样读到，说明里却写着全评。返回删了几条。"""
    ev = os.path.join(root or ROOT, "releases", tag, "evidence")
    n = 0
    for p in glob.glob(os.path.join(ev, "*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or d.get("reused_from") != src_tag:
            continue
        raw = d.get("raw")
        if raw and os.path.isfile(os.path.join(ev, raw)):
            os.remove(os.path.join(ev, raw))
        os.remove(p)
        n += 1
    return n


def reuse_all(tag: str, src_tag: str, src: Optional[dict] = None) -> tuple:
    """--no-eval：不评，整版拷 src_tag 的证据（记 reused_from）和支持台账，配方的开关就和它一样。
    这一版钉的是最新提交（11-09 定）：配件换了版本的，证据改记钉住的版本（配方写进已验证、照来源版的开关干活），
    原来评的版本记在 evaluated_version。只给内部版。返回 (拷了几条, {配件: [评的版本, 钉住的版本]})。"""
    if not no_eval_allowed(tag):
        die(f"{tag}：--no-eval 只给内部版，beta 和候选版一律全评")
    old = release.load_evidence(os.path.join(ROOT, "releases", src_tag))
    copy_reused(tag, src_tag, [(k[2], d) for k, d in sorted(old.items())])
    led = os.path.join(ROOT, "releases", src_tag, "support.json")
    if os.path.exists(led):
        shutil.copyfile(led, os.path.join(ROOT, "releases", tag, "support.json"))
    bumps: dict = {}
    evals = release.load_evals()
    for p in sorted(glob.glob(os.path.join(ROOT, "releases", tag, "evidence", "*.json"))):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or "task" not in d:
            continue
        acc, spec = d.get("accessory"), evals.get(d["task"]) or {}
        if not src or acc not in src or "version" not in spec:
            continue
        try:
            now = release.read_version(src[acc], spec["version"])
        except (OSError, ValueError, KeyError, RuntimeError):
            continue
        if now == d.get("accessory_version"):
            continue
        d["evaluated_version"], d["accessory_version"] = d.get("accessory_version"), now
        bumps[acc] = [d["evaluated_version"], now]
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    for acc, (was, now) in sorted(bumps.items()):
        log(f"不评测：{acc} {now} 未评测，证据沿用 {was} 的结果")
    return len(old), bumps


def no_eval_note(src_tag: str, bumps: dict) -> str:
    """--no-eval 的发布说明"""
    return (f"这一版未评测（--no-eval），沿用 {src_tag} 的评测结果和开关"
            + ("：" + "；".join(f"{acc} {now} 未评测，沿用 {was} 的结果" for acc, (was, now) in sorted(bumps.items())) if bumps else "") + "。")


def copy_reused(tag: str, prev: str, reused: list, canary: Optional[str] = None) -> None:
    ev = os.path.join(ROOT, "releases", tag, "evidence")
    os.makedirs(ev, exist_ok=True)
    for tier, old in reused:
        d = {k: v for k, v in old.items() if not k.startswith("_") and k not in ("tiers", "params", "model", "timing")}   # 用时是评的那一版的，这一版没评
        d["reused_from"] = prev
        d["release"] = tag
        if canary:
            d["canary"] = canary        # 金丝雀核过：主控代码变了，但这一档的金丝雀答复和上一版逐字节一样（ADR 0008 修订）
        raw = d.get("raw")
        if raw:
            dst_raw = os.path.join(ev, raw)
            os.makedirs(os.path.dirname(dst_raw), exist_ok=True)
            # 上一版自己也是沿用的、原始答复没在它那里：顺着 reused_from 往前找
            for src_tag in [prev] + ([old["reused_from"]] if old.get("reused_from") else []):
                src_raw = os.path.join(ROOT, "releases", src_tag, "evidence", raw)
                if os.path.exists(src_raw):
                    shutil.copyfile(src_raw, dst_raw)
                    break
        name = f"{d['task']}.{d['combo']['key'].replace(':', '.')}.{tier}.json"
        with open(os.path.join(ev, name), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        log(f"沿用 {prev} 的证据：{d['task']} {tier} GB 档（{d['accessory']} {d.get('accessory_version')} {str(d.get('accessory_commit'))[:7]}）")


def eval_args(tag: str, tier: str, tasks: list, template: str, model_source: str, corpus: str, repos: dict, engine_bin: str = "") -> list:
    args = ["tools/release.py", "--release", tag, "--stage", "eval", "--tiers", tier, "--tasks", ",".join(tasks), "--template", template,
            "--model-source", model_source, "--ime-corpus", corpus]
    for repo, path in repos.items():
        args += ["--repo", f"{repo}={path}"]
    if engine_bin:
        args += ["--engine-bin", engine_bin]       # 螺壳引擎的配方：这一版编好的那份（eval_engine_bin）
    return args


def eval_local(tag: str, tier: str, tasks: list, template: str, src: dict) -> None:
    if tier != "128":   # 别的档的机器在实验室配置里；没配上时不能拿本机冒充那一档
        raise RuntimeError(f"{tier} GB 档没有评测机器（{lab_config.PATH}）")
    if ENGINE_APP:      # 引擎不在配方写的位置：照远端的做法，另写一份只改了引擎位置的配方
        with open(template, encoding="utf-8") as f:
            r = json.load(f)
        r["engine"]["app"] = engine_app_for(template, ENGINE_APP)
        template = os.path.join(ROOT, "recipes", "internal-local.json")
        with open(template, "w", encoding="utf-8") as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
    r = subprocess.run([PY, "-B"] + eval_args(tag, tier, tasks, template, MODEL_SOURCE, IME_CORPUS, src, eval_engine_bin()), cwd=ROOT,
                       env=dict(os.environ, LC_ALL="en_US.UTF-8"), capture_output=True, text=True, encoding="utf-8", errors="replace")
    log(f"[本机 {tier}] " + (r.stdout or "")[-4000:])
    if r.returncode != 0:
        log((r.stderr or "")[-3000:])
        raise RuntimeError(f"本机 {tier} GB 档评测退出码 {r.returncode}")


def rsync(src: str, dst: str, excludes: list = ()) -> None:
    cmd = ["rsync", "-a", "--delete"] + [f"--exclude={e}" for e in excludes] + [src.rstrip("/") + "/", dst.rstrip("/") + "/"]
    run(cmd, quiet=True)


REMOTE_PIDFILE = "luoke-coexist/release-eval.pid"


def stop_remote_eval(host: str) -> None:
    """这台测试机上还有上一轮的评测（被打断的复测、断了线的出版）：先 SIGTERM 它（release.py 收到后停掉实验室实例和评测程序），
    最多等 90 秒，还在就 SIGKILL。只认 pid 文件里那个、而且命令行确实是 tools/release.py 的进程（防 pid 被别的进程重用）。"""
    script = (f"p=$(cat ~/{REMOTE_PIDFILE} 2>/dev/null); [ -n \"$p\" ] || exit 0; "
              "ps -o command= -p $p | grep -q tools/release.py || { rm -f ~/" + REMOTE_PIDFILE + "; exit 0; }; "
              "echo stopping $p; kill -TERM $p; n=0; while kill -0 $p 2>/dev/null && [ $n -lt 90 ]; do sleep 1; n=$((n+1)); done; "
              "kill -0 $p 2>/dev/null && kill -KILL $p; rm -f ~/" + REMOTE_PIDFILE)
    r = subprocess.run(["ssh", host, script], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if "stopping" in (r.stdout or ""):
        log(f"[{host}] 停掉了上一轮还在跑的评测（{r.stdout.strip()}）")


def remote_repo(m: dict, repo: str) -> str:
    """评测机上放这个配件冻结源码的目录：实验室配置里写了就用；新配件没写时放在别的配件旁边（同一个专用目录）。"""
    if repo in m["repos"]:
        return m["repos"][repo]
    return os.path.join(os.path.dirname(next(iter(m["repos"].values()))), repo)


def eval_remote(tag: str, tier: str, tasks: list, src: dict, template_path: str, core_pin: str = "") -> None:
    m = MACHINES[tier]
    host = m["host"]
    # 同步：主控（工作区，不带 .git 和产物）、冻结的配件副本（带 .luoke-commit）、实验室用的配方（引擎位置按这台机器改）
    rsync(ROOT, f"{host}:{m['core']}", ["/.git", "/build.noindex", f"/releases/{tag}", "__pycache__", "/.luoke-commit"])
    if core_pin:   # 远端没有 .git：写 .luoke-commit，证据里的 hub_commit 才有值（不然沿用规则对远端证据永远不沿用）
        run(["ssh", host, f"printf '%s\\n' {core_pin} > {m['core']}/.luoke-commit"], quiet=True)   # 本次的证据只从远端拿回来，不推过去（10-16 推过去又拿回来，多出一堆双档名的副本）
    for repo, local in src.items():
        for remote in [remote_repo(m, repo)] + m["extra_sync"].get(repo, []):     # 专用目录 luoke-coexist/internal/：不写进有人在用的开发检出（审查 2026-10-17）
            rsync(local, f"{host}:{remote}", ["/.git", "__pycache__", "/build.noindex", "/build", "/vendor", "/.build"])
    engine_bin = eval_engine_bin()
    if engine_bin:
        # 螺壳引擎的配方：本机编好的那份连同 built.json 拷过去（评测机上不编、不装引擎），评的和打进主控的是同一份
        built = os.path.dirname(os.path.dirname(engine_bin))
        rsync(built, f"{host}:{remote_repo(m, EVAL_ENGINE_DIR)}")
    with open(template_path, encoding="utf-8") as f:
        r = json.load(f)
    r["engine"]["app"] = engine_app_for(template_path, m["engine_app"])
    local_recipe = os.path.join(ROOT, "recipes", f"internal-{host}.json")
    with open(local_recipe, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    run(["scp", "-q", local_recipe, f"{host}:{m['core']}/recipes/internal-{host}.json"], quiet=True)
    evals = release.load_evals()
    needs_corpus = any("ime_corpus" in (evals[t].get("requires") or []) for t in tasks)
    run(["ssh", host, f"mkdir -p {os.path.dirname(m['corpus'])} luoke-coexist/internal"], quiet=True)
    if needs_corpus:
        run(["scp", "-q", IME_CORPUS, f"{host}:{m['corpus']}"], quiet=True)   # 语料是私密的：只在这台要评输入法时才拷，跑完就删（审查 2026-10-17）
    home = run(["ssh", host, "echo $HOME"], quiet=True).stdout.strip()
    repos = {repo: f"{home}/{remote_repo(m, repo)}" for repo in src}
    args = eval_args(tag, tier, tasks, f"recipes/internal-{host}.json", f"{home}/{m['models']}", f"{home}/{m['corpus']}", repos,
                     f"{home}/{remote_repo(m, EVAL_ENGINE_DIR)}/{os.path.relpath(engine_bin, built)}" if engine_bin else "")
    remote_log = f"{home}/{os.path.dirname(m['core'])}/internal-{tag}-{tier}.log"      # 绝对路径：下面先 cd 进主控目录，相对路径就不对了（10-16 试跑栽过）
    stop_remote_eval(host)
    # 评测进程的 pid 记在 REMOTE_PIDFILE：本机这边被打断时 ssh 断了，远端的评测照跑（sshd 不替没有终端的命令发 SIGHUP），
    # 下一轮开跑前靠它先停掉上一轮（10-26：beta1 的复测被打断后在 16 GB 测试机上又跑了 16 分钟，internal-1026-2 的 16 档起不来）
    remote_cmd = f"cd {m['core']} && mkdir -p releases/{tag}/evidence && {{ LC_ALL=en_US.UTF-8 /usr/bin/python3 -B " + " ".join(f"'{a}'" for a in args) + \
        f" > {remote_log} 2>&1 & p=$!; echo $p > ~/{REMOTE_PIDFILE}; wait $p; rc=$?; }}; rm -f ~/{REMOTE_PIDFILE} {home}/{m['corpus']}; exit $rc"
    log(f"[{host} {tier}] 开跑：{len(tasks)} 个任务，日志 {host}:{remote_log}")
    r = subprocess.run(["ssh", host, remote_cmd], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.stderr.strip():
        log(f"[{host} {tier}] ssh stderr: " + r.stderr.strip()[-1500:])
    tail = subprocess.run(["ssh", host, f"tail -40 {remote_log}"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    log(f"[{host} {tier}] 退出码 {r.returncode}\n" + tail[-4000:])
    if r.returncode != 0:
        raise RuntimeError(f"{host} {tier} GB 档评测退出码 {r.returncode}")


def build_inputs_digest(tag: str, pins: dict) -> str:
    """打包以后几步的输入：钉住的提交、这一版的配方、清单里每一项的文件哈希（不含 built_at 这类每次都变的）。"""
    import hashlib
    items = {}
    rel = os.path.join(ROOT, "build.noindex", "release", tag, "release.json")
    if os.path.exists(rel):
        with open(rel, encoding="utf-8") as f:
            items = {k: [x.get("sha256") for x in v.get("files", [])] for k, v in json.load(f).get("items", {}).items()}
    recipe = os.path.join(ROOT, "recipes", f"{tag}.json")
    rsha = release.download.sha256_file(recipe) if os.path.exists(recipe) else None
    d = {"pins": pins, "recipe": rsha, "items": items}
    if vm_build.enabled(tag):
        d["vm_image"] = vm_build.image_version()      # 换了出版镜像就整段重编，续跑不跳过
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()


def run_one(rtag: str, tier: str, task: str, src: dict, pins: dict, template: str, evals: dict) -> bool:
    """单独评一格一遍（复测、挪到发布后的格子用）：过了答 True。"""
    shutil.rmtree(os.path.join(ROOT, "releases", rtag), ignore_errors=True)
    try:
        if tier in MACHINES:
            eval_remote(rtag, tier, [task], src, template, pins["luoke-core"])
            merge_remote(rtag, tier)
        else:
            eval_local(rtag, tier, [task], template, src)
        got = release.load_evidence(os.path.join(ROOT, "releases", rtag))
        return bool(got) and all(release.passed(g, evals) for (t, _k, _t), g in got.items() if t == task)
    except Exception as e:  # noqa: BLE001
        log(f"{task} {tier} GB 档单评没跑成：{e}")
        return False
    finally:
        shutil.rmtree(os.path.join(ROOT, "releases", rtag), ignore_errors=True)


def repeat_runs(tag: str, prev: str, src: dict, pins: dict, template: str, deferred: list = ()) -> None:
    """关着的格子（上一版不支持、新任务；hold 着的不复测）这一版过了，就复测补满 3 遍（support.RUNS_TO_OPEN）；要不要复测、要几遍只问 support。
    10-20 定：放在发布之后跑（当天的版只跑一遍、关着的照"关"发），结果写回这一版的证据（repeat）和台账（runs），
    下一版据此打开。中途停了下次接着补，不重来。"""
    evals = release.load_evals()
    prev_led = support.previous(prev, ROOT)
    cur_led = support.load(os.path.join(ROOT, "releases", tag)) or {}
    ev_dir = os.path.join(ROOT, "releases", tag, "evidence")
    for p in sorted(glob.glob(os.path.join(ev_dir, "*.json"))):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        tier = str(d.get("tier_run"))
        d.setdefault("tiers", d["combo"]["tiers"])
        runs = [release.passed(d, evals)] + [bool(x) for x in ((d.get("repeat") or {}).get("hard_ok") or [])[1:]]
        held = tier in (evals.get(d["task"], {}).get("held_unsupported") or {})
        if ((cur_led.get(d["task"]) or {}).get(tier) or {}).get("state") == "on":
            continue          # 这一版已经开了（例如上一版发布后补满 3 遍、今天也过了）：不用再补（luoke-top 10-21 核查）
        need = support.needs_repeat(((prev_led.get(d["task"]) or {}).get(tier) or {}).get("state"), held, runs)
        for n in range(need):
            rtag = f"{tag}-rep{len(runs)}"
            shutil.rmtree(os.path.join(ROOT, "releases", rtag), ignore_errors=True)
            try:
                if tier in MACHINES:
                    eval_remote(rtag, tier, [d["task"]], src, template, pins["luoke-core"])
                    merge_remote(rtag, tier)
                else:
                    eval_local(rtag, tier, [d["task"]], template, src)
                got = release.load_evidence(os.path.join(ROOT, "releases", rtag))
                ok = bool(got) and all(release.passed(g, evals) for (t, _k, _t), g in got.items() if t == d["task"])
            except Exception as e:  # noqa: BLE001
                log(f"复测 {d['task']} {tier} GB 档第 {len(runs) + 1} 遍没跑成：{e}")
                ok = False
            shutil.rmtree(os.path.join(ROOT, "releases", rtag), ignore_errors=True)
            runs.append(ok)
            d["repeat"] = {"runs": len(runs), "hard_ok": runs, "all_ok": all(runs)}
            d.pop("tiers", None)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            d["tiers"] = d["combo"]["tiers"]
            support.record_repeats(os.path.join(ROOT, "releases", tag), d["task"], tier, runs)
            if not ok:
                break             # 失败一遍就够了：这一版这一格关着
        if need:
            log(f"{d['task']} {tier} GB 档：关着、这一版过了，复测后 {runs}")
    # 挪到发布后的格子（plan_eval 的 deferred）：这一版发布前没评，现在评、补满 3 遍，失败一遍就停；结果记进这一版台账，下一版据此打开
    for tier, task in deferred:
        cell = (cur_led.get(task) or {}).get(str(tier)) or {}
        runs = list(cell.get("runs") or []) if cell.get("repeated_after_publish") else []     # 续跑：接着上次补到哪儿
        while len(runs) < support.RUNS_TO_OPEN and all(runs):
            runs.append(run_one(f"{tag}-post{len(runs) + 1}", str(tier), task, src, pins, template, evals))
            support.record_repeats(os.path.join(ROOT, "releases", tag), task, str(tier), runs)
        log(f"{task} {tier} GB 档：关着、挪到发布后评，结果 {runs}")


def merge_remote(tag: str, tier: str) -> None:
    m = MACHINES[tier]
    ev = os.path.join(ROOT, "releases", tag, "evidence")
    os.makedirs(ev, exist_ok=True)      # 复测（<tag>-repN）时本机还没有这个目录：之前拷不进来，远端过了也记成没过（internal-1018 栽过）
    tmp = os.path.join(ROOT, "build.noindex", f"evidence-{tag}-{tier}")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    rsync(f"{m['host']}:{m['core']}/releases/{tag}/evidence", tmp)
    for p in glob.glob(os.path.join(tmp, "*.json")):
        b = os.path.basename(p)[:-5]
        with open(p, encoding="utf-8") as f:
            if str(json.load(f).get("tier_run")) != tier:
                continue          # 不是这台机器这一档评的（例如别处的副本）：不收
        if not b.endswith("." + tier):
            b += "." + tier
        shutil.copyfile(p, os.path.join(ev, b + ".json"))
    for name in (f"not-evaluated-{tier}.jsonl", f"timing-{tier}.jsonl"):      # 这一档没评成的格子、每格的用时（release.py 记的）
        if os.path.exists(os.path.join(tmp, name)):
            shutil.copyfile(os.path.join(tmp, name), os.path.join(ev, name))
    raw_src = os.path.join(tmp, "raw")
    if os.path.isdir(raw_src):
        raw_dst = os.path.join(ev, "raw", tier)
        # 合并进去，不先删：这一档沿用的证据，原始答复已经从上一版拷进来了（copy_reused），删了下一版的金丝雀就
        # "找不到原始答复"（10-25：internal-1025 的 32 档 topics 没有 raw，1025-3 的金丝雀因此全评）
        shutil.copytree(raw_src, raw_dst, dirs_exist_ok=True)


def normalize_raw(tag: str) -> None:
    """本机 128 的 raw 搬进 raw/128/；所有记录的 raw 字段改成 raw/<档>/<名字>。"""
    ev = os.path.join(ROOT, "releases", tag, "evidence")
    raw = os.path.join(ev, "raw")
    if os.path.isdir(raw):
        for x in os.listdir(raw):
            if x not in ("16", "32", "128"):
                os.makedirs(os.path.join(raw, "128"), exist_ok=True)
                dst = os.path.join(raw, "128", x)
                if os.path.exists(dst):
                    os.remove(dst) if os.path.isfile(dst) else shutil.rmtree(dst)
                shutil.move(os.path.join(raw, x), dst)
    for p in glob.glob(os.path.join(ev, "*.json")):
        tier = os.path.basename(p).rsplit(".", 2)[1]
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        r = d.get("raw")
        if r and not r.startswith(f"raw/{tier}/"):
            d["raw"] = f"raw/{tier}/" + r.split("/", 1)[1]
            with open(p, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)


# ---- 钥匙串：负责人锁屏时公证凭据读不到 -----------------------------------------------------------------------------

def unlock_sign_keychain() -> None:
    """出版机器：用登录钥匙串里存的密码解锁专用钥匙串（无人值守时没人输密码）。密码只在这个子进程之间传，不进日志。"""
    if not SIGN_KEYCHAIN:
        return
    pw_file, item = os.environ.get("LUOKE_KEYCHAIN_PW_FILE"), os.environ.get("LUOKE_KEYCHAIN_PW_ITEM")
    if pw_file:
        try:
            with open(os.path.expanduser(pw_file), encoding="utf-8") as f:
                pw = f.read().rstrip("\n")
        except OSError as e:
            log(f"读不到专用钥匙串的密码文件（{e.strerror}），没法解锁；等人来")
            return
    elif item:
        r = subprocess.run(["security", "find-generic-password", "-s", item, "-w"], capture_output=True, text=True)
        if r.returncode != 0:
            log(f"登录钥匙串里没有 {item}（专用钥匙串的密码），没法解锁；等人来")
            return
        pw = r.stdout.rstrip("\n")
    else:
        return
    u = subprocess.run(["security", "unlock-keychain", "-p", pw, SIGN_KEYCHAIN], capture_output=True, text=True)
    if u.returncode != 0:
        log(f"解锁专用钥匙串没成功：{u.stderr.strip()[-300:]}")


def releases_token_env() -> dict:
    """上传用的环境：出版机器上从专用钥匙串取只能写两个发布仓库的令牌交给 gh（GH_TOKEN）；MBP 上照旧用 gh 自己登录的账号。"""
    item = os.environ.get("LUOKE_RELEASES_TOKEN")
    if not item:
        return None
    cmd = ["security", "find-generic-password", "-s", item, "-w"] + ([SIGN_KEYCHAIN] if SIGN_KEYCHAIN else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        die(f"钥匙串里没有上传令牌 {item}")
    return dict(os.environ, GH_TOKEN=r.stdout.strip())


def keychain_ready() -> bool:
    """公证凭据（钥匙串里 notarytool 的条目，MBP 上是 luoke.ai）现在读得到吗。负责人锁屏时读不到（报 No Keychain password item found，
    2026-10-14 曾误以为丢了）；notarytool 不弹框，适合探测。只看退出码，不碰凭据内容。出版机器上先解锁专用钥匙串。"""
    unlock_sign_keychain()
    try:
        r = subprocess.run(["xcrun", "notarytool", "history", "--keychain-profile", NOTARY_PROFILE, "--output-format", "json"]
                           + (["--keychain", SIGN_KEYCHAIN] if SIGN_KEYCHAIN else []),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if r.returncode != 0:
        return False
    return codesign_ready()


def codesign_ready(timeout: float = 60) -> bool:
    """签名证书的私钥现在能不弹窗地用吗（luoke-core#23：公证凭据读得到，不代表 codesign 能用私钥；出版机器上 codesign
    等「始终允许」的弹窗会一直挂着）。拿证书给一个临时文件签一下，限时；超时当钥匙串没准备好，日志写明。"""
    import tempfile
    ids = subprocess.run(["security", "find-identity", "-v", "-p", "codesigning"] + ([SIGN_KEYCHAIN] if SIGN_KEYCHAIN else []),
                         capture_output=True, text=True).stdout
    m = re.search(r"\b([0-9A-F]{40}) \"Developer ID Application", ids)
    if not m:
        log("钥匙串里找不到 Developer ID Application 证书")
        return False
    with tempfile.TemporaryDirectory() as d:
        probe = os.path.join(d, "probe")
        with open(probe, "w") as f:
            f.write("luoke codesign probe\n")
        try:
            r = subprocess.run(["codesign", "--force", "--sign", m.group(1)] + (["--keychain", SIGN_KEYCHAIN] if SIGN_KEYCHAIN else []) + [probe],
                               capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            log(f"codesign {timeout:.0f} 秒没结束：多半在等钥匙串授权弹窗（「codesign 想要使用密钥」）。在出版机器上点「始终允许」，"
                "或在出版账户里跑 security set-key-partition-list -S apple-tool:,apple:,codesign: -s ~/Library/Keychains/login.keychain-db")
            return False
    if r.returncode != 0:
        log("试签名没成：" + (r.stderr or "").strip()[-300:])
        return False
    return True


def wait_for_keychain(max_hours: float = 16) -> None:
    """定（2026-10-16，顶层 docs/internal-builds.md）：照常锁屏；夜里先跑完评测和打包，签名、公证、上传等负责人早上解锁后自动接着跑——
    每 30 秒试一次，解锁了就续上，不用谁手动触发。"""
    started = time.time()
    n = 0
    while not keychain_ready():
        if time.time() - started > max_hours * 3600:
            die(f"等了 {max_hours} 小时钥匙串还是读不到（负责人没解锁？），签名以后的阶段没做")
        if n % 120 == 0:
            log("钥匙串读不到公证凭据或签名证书（锁着？）：每 30 秒试一次，解锁后自动接着签名、公证、上传")
        n += 1
        time.sleep(30)          # 10-23：之前 5 分钟一次，解锁后平均白等两分半
    if n:
        log(f"钥匙串可用了（等了 {(time.time() - started) / 60:.0f} 分钟），接着跑")


# ---- 后面的阶段照 release.py ----------------------------------------------------------------------------------

def release_py(tag: str, stages: str, extra: list, tiers: str, prev: str, template: str) -> None:
    cmd = [PY, "-B", "tools/release.py", "--release", tag, "--tiers", tiers, "--template", template, "--stage", stages] + (["--prev", prev] if prev else []) + extra
    r = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, LC_ALL="en_US.UTF-8"), capture_output=True, text=True, encoding="utf-8", errors="replace")
    log(f"[release.py {stages}] " + (r.stdout or "")[-5000:])
    if r.returncode != 0:
        log((r.stderr or "")[-3000:])
        die(f"release.py --stage {stages} 退出码 {r.returncode}", 2 if stages == "diff" else 1)


def engine_zip_ok(zip_path: str) -> bool:
    """引擎包的 zip 顶层是 oMLX.app（主控只认这个名字，luoke-core#31）"""
    import zipfile
    try:
        with zipfile.ZipFile(zip_path) as z:
            tops = {n.split("/", 1)[0] for n in z.namelist() if n and not n.startswith("__MACOSX")}
    except (OSError, zipfile.BadZipFile):
        return False
    return tops == {"oMLX.app"}


def template_recipe(template: str) -> Recipe:
    with open(template, encoding="utf-8") as f:
        return Recipe(json.load(f))


def freeze_engine(template: str) -> str:
    """配方的引擎是螺壳引擎时：引擎仓库的持久克隆 checkout 到配方钉的提交（engine.commit），核 tag v<版本> 正好在这个提交上，
    返回冻结的源码（release.py build 的 --repo luoke-engine=…，在那里现编、核版本）。配方是 oMLX 的返回空串。"""
    recipe = template_recipe(template)
    version = release.bundled_engine_version(recipe)
    if not version:
        return ""
    commit = release.bundled_engine_commit(recipe)
    src = freeze_one(ENGINE_REPO, commit)
    git(src, "fetch", "-q", "--tags", "origin")
    tagged = git(src, "rev-parse", "-q", "--verify", f"refs/tags/v{version}^{{commit}}", check=False)
    if tagged != commit:
        die(f"螺壳引擎：配方钉的 {commit[:7]} 不是 tag v{version}（" + (f"它在 {tagged[:7]}" if tagged else "没有这个 tag") + "）")
    log(f"螺壳引擎 {version}：冻结在 {commit[:7]}（tag v{version}）")
    return src


def engine_label(recipe: Optional[Recipe]) -> str:
    """配方的引擎写成一句：螺壳引擎带上钉的提交（同一个版本号换了提交也算换了引擎）。"""
    if recipe is None:
        return ""
    v = str(recipe.engine.get("version") or "")
    commit = str(recipe.engine.get("commit") or "")
    if release.bundled_engine_version(recipe):
        return f"螺壳引擎 {release.bundled_engine_version(recipe)}" + (f"（{commit[:7]}）" if commit else "")
    return v.replace("omlx-", "oMLX ") or "?"


def release_recipe(tag: str) -> Optional[Recipe]:
    p = os.path.join(ROOT, "recipes", f"{tag}.json")
    try:
        with open(p, encoding="utf-8") as f:
            return Recipe(json.load(f))
    except (OSError, ValueError, KeyError):
        return None


def check_engine_eval(template: str, no_eval: bool) -> None:
    """配方的引擎是螺壳引擎、这一版要评测时，先核评测真跑得起来的条件，跑不起来就在开工前停（不等冻结、打配件几十分钟以后才停）：
    配方钉了完整的引擎提交（评测和打包都按它现编），这一版的主控认 serve --bundled-engine（评测的实验室实例靠它起螺壳引擎）。
    评测本身按配方起螺壳引擎（eval_engine_bin、release.py 的 --engine-bin），内部版、beta、候选版、正式版都照常评。
    --no-eval 的内部版照旧能出（发布说明写明引擎没评测）。oMLX 的配方不查。"""
    recipe = template_recipe(template)
    version = release.bundled_engine_version(recipe)
    if not version or no_eval:
        return
    release.bundled_engine_commit(recipe)       # 没钉、钉的不是完整的提交号：停
    if not serve_takes(os.path.join(ROOT, "luoke_core", "__main__.py"), "--bundled-engine-version"):
        die(f"配方的引擎是螺壳引擎 {version}，这一版的主控不认 serve --bundled-engine：评测的实验室实例起不了它")


def serve_takes(main_py: str, flag: str) -> bool:
    """主控的 __main__.py 里有没有 add_argument("<flag>", …)：按语法树找真正的参数定义（注释、帮助文字里提到不算），不跑主控。"""
    try:
        with open(main_py, encoding="utf-8") as f:
            tree = ast.parse(f.read(), main_py)
    except (OSError, SyntaxError, ValueError):
        return False
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "add_argument"
               and any(isinstance(x, ast.Constant) and x.value == flag for x in n.args) for n in ast.walk(tree))


# 配方的引擎是螺壳引擎时评测用哪一份（main 里定）：{"template", "out"}，"bin" 是第一次要用时编好的 luoke-engine。oMLX 的配方是空的
EVAL_ENGINE: dict = {}
EVAL_ENGINE_LOCK = threading.Lock()
EVAL_ENGINE_DIR = "luoke-engine-build"      # 别的档的评测机上放它的目录（和配件的冻结副本放在一起）


def eval_engine_bin() -> str:
    """配方的引擎是螺壳引擎时评测用的 luoke-engine：这一版按配方钉的提交冻结、现编的那份（release.prepare_bundled_engine，放在
    build.noindex/release/<发布号>/engine.noindex，旁边 built.json 记着版本、提交和哈希）；build 阶段打进主控的就是这一份。
    几档同时开评、发布后的复测都用它，只编一次。oMLX 的配方答空串。"""
    if not EVAL_ENGINE:
        return ""
    with EVAL_ENGINE_LOCK:
        if not EVAL_ENGINE.get("bin"):
            recipe = template_recipe(EVAL_ENGINE["template"])
            version, commit = release.bundled_engine_version(recipe), release.bundled_engine_commit(recipe)
            built = release.prepare_bundled_engine(freeze_engine(EVAL_ENGINE["template"]), version, commit, EVAL_ENGINE["out"])
            EVAL_ENGINE["bin"] = os.path.join(built, "luoke-engine")
            log(f"评测用螺壳引擎 {version} @ {commit[:7]}：{EVAL_ENGINE['bin']}")
        return EVAL_ENGINE["bin"]


def unevaluated_engine(template: str, src_tag: str) -> str:
    """--no-eval 沿用 src_tag 的证据时，这一版的引擎和 src_tag 的不一样：返回写进流程报告和发布说明的一句；一样是空串。"""
    now = engine_label(template_recipe(template))
    was = engine_label(release_recipe(src_tag))
    if now == was:
        return ""
    return f"引擎换成了 {now}，没评测：评测结果和开关沿用 {src_tag}（引擎 {was or '不明'}）"


KEEP_INTERNAL_COPIES = 3     # build.noindex/release/ 下留几份内部版的工作副本：每份 3 GB 多，以前一份都不删，出版机的盘会被占满
INTERNAL_TAG = re.compile(r"internal-\d{4}(-\d+)?")


def prune_release_copies(current: str, keep_also=(), keep: int = KEEP_INTERNAL_COPIES, base: Optional[str] = None) -> list:
    """出完一版后删旧的内部版工作副本（build.noindex/release/internal-MMDD[-n]），按目录时间留最近 keep 份。
    这一版、keep_also 里的（差异对比、证据沿用、下一版会挑的上一版：引擎包和配件 .app 从那里拷）总是留着；
    beta*、rc、local-* 这些不动。删之前先把里面的 .app 从 LaunchServices 注销。删不掉只记一笔，不让这一版失败。返回删掉的。"""
    base = base or os.path.join(ROOT, "build.noindex", "release")
    try:
        names = [n for n in os.listdir(base) if INTERNAL_TAG.fullmatch(n)
                 and os.path.isdir(os.path.join(base, n)) and not os.path.islink(os.path.join(base, n))]
        names.sort(key=lambda n: (os.path.getmtime(os.path.join(base, n)), n), reverse=True)
    except OSError as e:
        log(f"没整理旧的工作副本：{e}")
        return []
    protect = {current, *(k for k in keep_also if k)}
    removed = []
    for n in names[keep:]:
        if n in protect:
            continue
        d = os.path.join(base, n)
        try:
            for root, dirs, _ in os.walk(d):
                for app in [x for x in dirs if x.endswith(".app")]:
                    lsapps._ls("-u", os.path.join(root, app))
                dirs[:] = [x for x in dirs if not x.endswith(".app")]
            shutil.rmtree(d)
            removed.append(n)
        except OSError as e:
            log(f"旧的工作副本 {n} 没删成：{e}")
    if removed:
        log(f"删掉旧的内部版工作副本（只留最近 {keep} 份）：" + "、".join(removed))
    return removed


def copy_engine(tag: str, prev: str, template: str) -> bool:
    with open(template, encoding="utf-8") as f:
        want = json.load(f)["engine"]["version"]
    src = os.path.join(ROOT, "build.noindex", "release", prev, "engine") if prev else ""
    info = os.path.join(src, "engine.json")
    if not os.path.exists(info):
        return False
    with open(info, encoding="utf-8") as f:
        e = json.load(f)
    if e.get("version") != want or not e.get("notarized") or not os.path.exists(e.get("zip", "")):
        return False
    if not engine_zip_ok(e["zip"]):
        log(f"{prev} 的引擎包里不是 oMLX.app（luoke-core#31 之前打的）：不沿用，重打")
        return False
    dst = os.path.join(ROOT, "build.noindex", "release", tag, "engine")
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    e["zip"] = os.path.join(dst, os.path.basename(e["zip"]))
    with open(os.path.join(dst, "engine.json"), "w", encoding="utf-8") as f:
        json.dump(e, f, ensure_ascii=False, indent=1)
    log(f"引擎包 {want} 和 {prev} 一样，拷过来（{os.path.basename(e['zip'])}，公证过）")
    return True


KNOWN_DATA = ("engines/xiaohe/vendor/rime-ice/lua/lunar.db",)    # 雾凇自带的农历数据（公开的词库数据，不是用户数据）
FORBIDDEN = re.compile(r"(^|/)(\.git|\.env|[^/]*\.(db|sqlite|sqlite3|tsv))(/|$)|/Users/")


def scan_assets(paths: list) -> None:
    """上传到公开仓库前看一眼包里有没有不该有的东西（审查 2026-10-17）：.git、.env、数据库、语料（.tsv）、带负责人路径的文件名。"""
    import zipfile
    for p in paths:
        names = []
        if p.endswith(".zip"):
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
        elif os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                names += [os.path.relpath(os.path.join(root, n), p) for n in dirs + files]
        def plain(n):      # ditto 把扩展属性存成 ._<名字> 的 AppleDouble 条目：按原名判断
            d, b = os.path.split(n.rstrip("/"))
            return os.path.join(d, b[2:]) if b.startswith("._") else n
        bad = [n for n in names if FORBIDDEN.search("/" + n) and not plain(n).endswith(KNOWN_DATA)]
        if bad:
            die(f"{os.path.basename(p)} 里有不该发出去的东西：" + "、".join(bad[:5]))


def checked_assets(tag: str) -> tuple:
    """要发出去的文件：清单列的配件包、引擎包、主控 DMG 和安装器，哈希和清单一致、DMG 钉了公证票据、包里没有不该发的东西。
    返回 (输出目录, 清单, 文件)。上传前查；候选版不上传、由守护进程按清单挂到局域网，出好之前也照样查一遍
    （不然候选版过了、同样的东西出成 beta 却停在上传）。"""
    out = os.path.join(ROOT, "build.noindex", "release", tag)
    with open(os.path.join(out, "release.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    # 只传清单列出的文件（审查 2026-10-17：之前按通配符收，目录里的旧文件会一起传）
    assets = []
    for name, item in manifest["items"].items():
        if item.get("kind") in ("accessory", "engine", "hub"):
            for f in item["files"]:
                p = os.path.join(out, "accessories" if item["kind"] == "accessory" else ("engine" if item["kind"] == "engine" else ""), f["path"])
                if not os.path.exists(p) or release.download.sha256_file(p) != f["sha256"]:
                    die(f"要传的 {f['path']} 不在或哈希和清单不一致")
                assets.append(p)
    for ins in (manifest.get("installers") or {}).values():
        p = os.path.join(out, ins["file"])
        if not os.path.exists(p) or release.download.sha256_file(p) != ins["sha256"]:
            die(f"安装器 {ins['file']} 不在或哈希不对")
        assets.append(p)
    for p in assets:
        if p.endswith(".dmg") and subprocess.run(["xcrun", "stapler", "validate", p], capture_output=True).returncode != 0:
            die(f"{os.path.basename(p)} 没有钉上公证票据")
    scan_assets([p for p in assets if p.endswith(".zip")] + [os.path.join(out, "app", "螺壳.app")])
    return out, manifest, assets


def download(url: str, dst: str) -> None:
    run(["curl", "-fsSL", "--retry", "3", "-o", dst, url], quiet=True)


def clamav_plan(tag: str, apps: dict, env: Optional[dict] = None) -> Optional[dict]:
    """带扫描的 beta：包里的 ClamAV 的源码这一版附上，还是链回第一次附的那一版（tools/clamav_source.py）。
    凑不齐、对不上就停：签名之前查一次，上传前再查一次。候选版（betaN-rcM）按它要出成的那一版查，不上传、不写索引，
    免得候选版过了、同样的东西出成 beta 却停在这里。内部版、不带扫描的 beta 返回 None。"""
    m = re.fullmatch(r"(beta\d+(?:\.\d+)?)(?:-rc\d+)?", tag)
    if not m or releases_repo(m.group(1)) != RELEASES_REPO or "luoke-scan" not in apps:
        return None
    tag = m.group(1)
    try:
        version = clamav_source.clamav_version(apps["luoke-scan"])
        if not version:
            return None
        # 源码包、配方、补丁：链回去的这一版也要在出版机上凑得齐、对得上，才知道早先那一版附全了没有
        files = list(clamav_source.ensure_source(version, SCAN_TOOLS, CLAMAV_SRC, download))
        names = [os.path.basename(f) for f in files]
        out = run(["gh", "api", "--paginate", f"repos/{RELEASES_REPO}/releases", "-q",
                   ".[] | {tag_name, html_url, published_at, draft, assets: [.assets[] | {name, browser_download_url}]} | tojson"],
                  quiet=True, env=env).stdout
        found = clamav_source.published([json.loads(line) for line in out.splitlines() if line.strip()], {version: names})
        where = found.get(version)
        attach = not where or where["tag"] == tag          # 同一版重跑时它自己就是第一次附的那一版；早先附得不全也再附一次
    except (clamav_source.SourceError, ValueError) as e:     # ValueError：发布列表不是一行一个 JSON
        die(f"扫描带的 ClamAV 的源码：{e}（ClamAV 是 GPLv2，带扫描的 beta 要附上或链到它的源码）")
    if attach:
        found[version] = clamav_source.planned(RELEASES_REPO, tag, version, names[2:])
    log(f"ClamAV {version}：" + (f"这一版附上源码包、配方和 {len(names) - 2} 个补丁" if attach else f"源码已附在 {where['tag']}，说明里链过去"))
    return {"version": version, "attach": attach, "files": files if attach else [], "patches": len(names) - 2, "found": found, "where": where}


def put_clamav_index(text: str, env: Optional[dict]) -> None:
    """luoke-releases main 上的 ClamAV 源码索引（clamav_source.INDEX_PATH），text 是 clamav_source.render_index 的原文。
    beta 先建草稿（11-25），索引在转正时由 tools/release_finalize.py 写、写完再转正：草稿删了索引就没动过，
    转正时 GitHub 才在 main 上打标签、GitLab 镜像这时推 main，就一起带过去。内容没变就不提交。"""
    api = f"repos/{RELEASES_REPO}/contents/{clamav_source.INDEX_PATH}"
    cur = run(["gh", "api", api], check=False, quiet=True, env=env)
    body = {"message": "licenses/clamav: ClamAV source index", "branch": "main",
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "committer": LUOKE_LABS, "author": LUOKE_LABS}
    if cur.returncode == 0:
        old = json.loads(cur.stdout)
        if base64.b64decode(old.get("content") or "").decode("utf-8", "replace") == text:
            log(f"{clamav_source.INDEX_PATH} 没变")
            return
        body["sha"] = old["sha"]
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(body, f)
    try:
        run(["gh", "api", "-X", "PUT", api, "--input", path], quiet=True, env=env)
    finally:
        os.remove(path)
    log(f"已更新 {RELEASES_REPO} 的 {clamav_source.INDEX_PATH}")


DRAFT_FILE = "draft.json"      # releases/<tag>/ 里记 beta 草稿：转正时照它核附件、写 ClamAV 索引


def releases_by_tag(repo: str, tag: str, env: Optional[dict], check: bool = True) -> Optional[list]:
    """发布仓库里 tag_name 是 tag 的发布（草稿也算：草稿还没有真的标签，只能按 tag_name 找；要能写这个仓库的令牌才看得到草稿）。
    check=False 时读不到返回 None，不停"""
    r = run(["gh", "api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100"], quiet=True, env=env, check=check)
    try:
        pages = json.loads(r.stdout or "[]") if r.returncode == 0 else None
    except ValueError:
        pages = None
    if pages is None:
        if check:
            die(f"读不懂 {repo} 的发布列表")
        return None
    return [x for page in pages for x in page if x.get("tag_name") == tag]


def check_draft(found: list, shas: dict) -> tuple:
    """叫这个名字的发布里只有一个草稿、附件和本地文件一一对上（名字、大小；GitHub 给了 digest 再核 sha256）？
    shas 是 {附件名: (路径, sha256)}。返回 (草稿, 附件记录, 问题)，问题为空才算对上"""
    drafts = [x for x in found if x.get("draft")]
    if len(found) != 1 or not drafts:
        return None, [], [f"叫这个名字的发布有 {len(found)} 个（草稿 {len(drafts)} 个）"]
    r = drafts[0]
    remote = {x["name"]: x for x in r.get("assets") or []}
    if set(remote) != set(shas):
        return r, [], [f"附件少 {sorted(set(shas) - set(remote))}，多 {sorted(set(remote) - set(shas))}"]
    rec, bad = [], []
    for name, (p, sha) in sorted(shas.items()):
        x = remote[name]
        if x.get("state", "uploaded") != "uploaded" or x.get("size") != os.path.getsize(p) or (x.get("digest") and x["digest"] != "sha256:" + sha):
            bad.append(name)
        rec.append({"name": name, "size": x.get("size"), "sha256": sha})
    return r, rec, ([f"{'、'.join(bad)} 没传完、大小或哈希不对"] if bad else [])


def local_shas(files: list, known: Optional[dict] = None) -> dict:
    """{附件名: (路径, sha256)}。known 是 {路径: sha256}（清单里已经核过的），这些不再重读，只算清单外的（release.json、ClamAV 的文件）"""
    known = known or {}
    return {os.path.basename(p): (p, known.get(p) or release.download.sha256_file(p)) for p in files}


def manifest_shas(out: str, manifest: dict) -> dict:
    """清单里记着的 {路径: sha256}：checked_assets 刚按它们核过，上传前不用再读一遍几 GB 的包"""
    known = {}
    for item in manifest["items"].values():
        if item.get("kind") in ("accessory", "engine", "hub"):
            sub = "accessories" if item["kind"] == "accessory" else ("engine" if item["kind"] == "engine" else "")
            for f in item["files"]:
                known[os.path.join(out, sub, f["path"])] = f["sha256"]
    for ins in (manifest.get("installers") or {}).values():
        known[os.path.join(out, ins["file"])] = ins["sha256"]
    return known


def record_draft(tag: str, repo: str, files: list, index_text: Optional[str], env: Optional[dict],
                 shas: Optional[dict] = None, tries: int = 4, wait: float = 20) -> None:
    """草稿核一遍（check_draft）、记进 releases/<tag>/draft.json：草稿的 id、地址、各附件的大小和 sha256、要写的 ClamAV 索引原文。
    转正（tools/release_finalize.py）照它核，守护进程从这里拿地址。刚传完 GitHub 偶尔还没就绪、接口偶尔出错：隔一会儿再看，几次都不对才停"""
    shas = shas or local_shas(files)
    for i in range(tries):
        found = releases_by_tag(repo, tag, env, check=False)
        r, rec, bad = check_draft(found, shas) if found is not None else (None, [], ["读不到发布列表"])
        if not bad:
            break
        if i + 1 < tries:
            log(f"草稿还没对上（{bad[0]}），{wait:g} 秒后再看")
            time.sleep(wait)
    else:
        die(f"建完草稿核不上：{'；'.join(bad)}。去 {repo} 的发布页看一眼；重发 /release {tag} 时草稿对得上就接着用，"
            f"不要了请负责人发 /release {tag} --discard")
    data = {"tag": tag, "repo": repo, "id": r["id"], "url": r.get("html_url") or "", "created": time.time(), "assets": rec,
            "clamav_index": index_text}
    path = os.path.join(ROOT, "releases", tag, DRAFT_FILE)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)
    log(f"草稿建好了：{data['url']}，附件 {len(rec)} 个；负责人看过后发 /release {tag} --publish 转正")


def publish(tag: str, pins: dict, apps: dict, reused: list, to_run: dict, note: str = "", reused_label: str = "上一版") -> None:
    beta = bool(re.fullmatch(r"beta\d+(\.\d+)?", tag))
    if not beta and not re.fullmatch(r"internal-\d{4}(-\d+)?", tag):
        die(f"{tag} 不是内部版（internal-MMDD[-n]）也不是 beta（betaN[.M]）的标签：公开发布不走这个脚本的上传（要先问负责人）")
    out, manifest, assets = checked_assets(tag)
    assets.append(os.path.join(out, "release.json"))
    # 对外的名字（luoke-top 10-26）：螺壳写发布号（0.1.0.dev1 这种主控版本号对测试者没意义），应用写清单里的名字
    versions = "、".join(f"{item.get('name') or name} {item.get('version')}" for name, item in manifest["items"].items() if item.get("kind") == "accessory")
    engine = str(manifest["items"].get("engine", {}).get("version", "")).replace("omlx-", "oMLX ") \
        or engine_label(release_recipe(tag)) or "?"         # 螺壳引擎打进主控、清单里没有引擎包：照这一版的配方写
    notes = ([f"封闭测试版 {tag}。", ""] if beta else [f"团队内部用，测试者请装 beta。", ""]) + [
             f"{'测试版' if beta else '内部版'} {tag}（{time.strftime('%Y-%m-%d %H:%M')}）：螺壳 {tag}，{versions}，引擎 {engine}。",
             "钉住的提交：" + "、".join(f"{k} {v[:7]}" for k, v in sorted(pins.items())), "",
             f"评测：重跑 {sum(len(v) for v in to_run.values())} 条，沿用{reused_label} {len(reused)} 条。" +
             (f"注意：{note}" if note else ""),
             *[n + "。" for _, n in sorted((TIMELINE.data.get("kept") or {}).items())],
             *[f"这一版没带 {r}（原因见流程报告）。" for r in sorted(TIMELINE.data.get("dropped") or {})],
             "安装：下载 Luoke.dmg，把「螺壳」拖进「应用程序」再打开；邮件助手、搜索随螺壳带着，输入法在螺壳的「应用」窗口里装。已装着更早版本的，在菜单「检查更新」里升级，数据和下载过的模型保留。更新说明由 luoke-top 补。"]
    gh_env = releases_token_env()
    clamav = clamav_plan(tag, apps, gh_env)
    if clamav:
        assets += clamav["files"]
        notes += ["", clamav_source.notes_line(clamav["version"], clamav["attach"], clamav["where"], clamav["patches"])]
    notes_path = os.path.join(out, "notes.md")
    with open(notes_path, "w", encoding="utf-8") as f:
        f.write("\n".join(notes) + "\n")
    # ClamAV 源码索引不在这里写：beta 建的是草稿，转正时才写（put_clamav_index）
    index_text = clamav_source.render_index(clamav["found"]) if clamav and clamav["attach"] else None
    # 内部版标 Pre-release，beta 和正式版不标：GitHub 的 latest 只落在 beta / 正式版上，官网的 latest/download 链接才对（luoke-brand#6）
    repo = releases_repo(tag)
    title = f"螺壳 {tag}（封闭测试版）" if beta else f"螺壳 {tag}（内部版 · 团队用）"
    if beta:
        # beta 先建草稿（11-25）：负责人看过后发 /release <tag> --publish 转正（tools/release_finalize.py）。草稿不算 latest、
        # 不触发 GitLab 镜像、应用内检查更新也不认，转正前对外什么都不变
        draft_path = os.path.join(ROOT, "releases", tag, DRAFT_FILE)
        if os.path.exists(draft_path):
            os.remove(draft_path)
        shas = local_shas(assets, manifest_shas(out, manifest))
        old = releases_by_tag(repo, tag, gh_env)
        if old:
            if not check_draft(old, shas)[2]:
                # 上次传完、核的时候出了错（接口一时不通）：草稿和这次要传的一模一样就接着用，不用负责人删了重传
                log(f"{repo} 里已经有 {tag} 的草稿，附件和这次的一样：接着用，不重传")
                record_draft(tag, repo, assets, index_text, gh_env, shas)
                return
            if not all(x.get("draft") for x in old):
                die(f"{repo} 里的 {tag} 已经转正了，和这次要传的不一样：已发布的版不能删也不能换，换一个号出（比如 {tag}.1）")
            die(f"{repo} 里已经有 {tag} 的草稿，和这次要传的不一样：草稿不要了请负责人先发 /release {tag} --discard 删掉，再重出")
        run(["gh", "release", "create", tag, "--repo", repo, "--draft", "--title", title, "--notes-file", notes_path] + assets, env=gh_env)
        record_draft(tag, repo, assets, index_text, gh_env, shas)
        return
    run(["gh", "release", "create", tag, "--repo", repo, "--prerelease", "--title", title, "--notes-file", notes_path] + assets, env=gh_env)
    r = run(["gh", "release", "view", tag, "--repo", repo, "--json", "assets,url", "-q", ".url, (.assets | length)"], quiet=True, env=gh_env)
    log("已发布：" + r.stdout.strip().replace("\n", "，附件 "))
    if not beta and INTERNAL_BRIDGE:
        page = r.stdout.strip().splitlines()[0]
        bridge = os.path.join(out, "bridge-notes.md")
        with open(bridge, "w", encoding="utf-8") as f:
            f.write(f"内部版从这一版起发在 {INTERNAL_REPO}：{page}\n\n这一条只给装着 internal-1028 及更早版本的螺壳找到升级用。\n")
        run(["gh", "release", "create", tag, "--repo", RELEASES_REPO, "--prerelease", "--title", title, "--notes-file", bridge,
             os.path.join(out, "release.json")], env=gh_env)
        log(f"过渡：{RELEASES_REPO} 里也建了 {tag}，只放 release.json")


def main() -> None:
    global LOG, IN_VM
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--pin", action="append", default=[], help="仓库=提交号")
    ap.add_argument("--from-top", action="store_true", help="从顶层仓库的标签读子模块指针")
    ap.add_argument("--prev", default=None, help="和谁比差异（默认 releases/ 里最近的一个）")
    ap.add_argument("--reuse-from", default=None, help="沿用谁的评测证据（默认同 --prev；例如排练过的那版）")
    ap.add_argument("--tiers", default="16,32,128")
    ap.add_argument("--steps", default="freeze,apps,eval,merge,diff,recipe,engine,manifest,build,sign,dmg,publish")
    ap.add_argument("--template", default=os.path.join(ROOT, "recipes", "dev.json"))
    ap.add_argument("--skip-remote", action="store_true")
    ap.add_argument("--no-publish", action="store_true")
    ap.add_argument("--url-base", default=None, help="测试托管的地址前缀（例如 http://<出版机的内网地址>:8765/<tag>）：候选包从这里装，不上传；隐含 --no-publish")
    ap.add_argument("--full-eval", action="store_true", help="不用金丝雀，全评（beta、公开版本来就全评）")
    ap.add_argument("--build-mail", action="store_true", help="不再用：邮件助手打进主控（ADR 0022）。留着是让还带这个参数的调用不出错")
    ap.add_argument("--accept", action="store_true", help="差异报告有回退也放行（内部版默认不放行）")
    ap.add_argument("--reuse-rc", action="store_true", help="beta 沿用最近一个候选版的评测证据：逐格核过没变的才沿用，其余照旧评（默认不开，beta 全评）")
    ap.add_argument("--no-eval", action="store_true", help="不评测：整版沿用上一版真评过的证据和开关，不比差异、不做发布后复测（只给内部版）")
    ap.add_argument("--allow-deviation", default=None, metavar="理由", help="--pin 和 --from-top 的标签不一致时放行，理由写进发布说明")
    ap.add_argument("--only-tasks", default=None, help="只评这些任务（逗号分隔；试跑远端用）")
    a = ap.parse_args()
    os.makedirs(os.path.join(ROOT, "build.noindex"), exist_ok=True)
    LOG = open(os.path.join(ROOT, "build.noindex", f"internal-{a.tag}.log"), "a", encoding="utf-8")
    steps = [s.strip() for s in a.steps.split(",")]
    tiers = [t.strip() for t in a.tiers.split(",")]
    local = a.tag.startswith("local-")
    if a.url_base:
        a.no_publish = True
    if local:
        # 本机版（2026-10-17：试用期里修好的随时换到开发机上）：只在本机这一档评改过的任务，不上传；设置里标"本机版"
        if not re.fullmatch(r"local-\d{4}-\d{4}", a.tag):
            die(f"{a.tag}：本机版的标签是 local-MMDD-HHMM")
        if not a.prev:
            die("本机版要写 --prev（沿用哪一版的证据，通常是开发机上现在那版）")
        a.skip_remote = True
        steps = [s for s in steps if s != "publish"]
    if a.skip_remote:
        tiers = [t for t in tiers if t not in MACHINES]
    elif [t for t in tiers if t != "128" and t not in MACHINES]:
        die(f"{lab_config.PATH} 里没有 {'、'.join(t for t in tiers if t != '128' and t not in MACHINES)} 档的机器：只有 128 档在本机评")
    if a.no_eval and not no_eval_allowed(a.tag):
        die(f"{a.tag}：--no-eval 只给内部版（internal-MMDD[-N]），beta 和候选版一律全评")
    if a.reuse_rc and not re.fullmatch(r"beta\d+(\.\d+)?", a.tag):
        die(f"{a.tag}：--reuse-rc 只给 beta（betaN[.M]）")
    check_engine_eval(a.template, a.no_eval)
    log(f"=== 内部版 {a.tag}：步骤 {','.join(steps)}，档 {','.join(tiers)}" + ("，不评测（--no-eval）" if a.no_eval else ""))
    IN_VM = vm_build.enabled(a.tag)
    # 整段 hold：配件三台和主控一台之间不留空档，不然出版机的 VM 管家会在空档里起 CI VM，下一台得等一个 CI job 跑完。
    # 从这里占到主控编完；中间真要评测（几十分钟到几个小时，不用 VM）和等钥匙串时放开，完了再占上
    vm_hold = vm_build.SessionHold()
    if IN_VM:
        log(f"配件预编和主控在一次性 VM 里编（{vm_build.image_version() or '没有出版镜像 ' + vm_build.image()}），签名、公证、输入法照旧在本机")
        if "apps" in steps or "build" in steps:
            vm_hold.take()

    pins = pins_from_top(a.tag) if a.from_top else {}
    deviation_note = ""
    for spec in a.pin:
        k, v = spec.split("=", 1)
        if a.from_top and k in pins and not (pins[k].startswith(v) or v.startswith(pins[k])):
            # 和标签不一致（审查 2026-10-17：internal-1016-4 这样悄悄换过）：要明确放行，并写进发布说明
            if not a.allow_deviation:
                die(f"--pin {k}={v[:7]} 和标签 {a.tag} 钉的 {pins[k][:7]} 不一样：确实要这样就加 --allow-deviation")
            deviation_note += f"注意：{k} 用的是 {v[:7]}，不是标签里的 {pins[k][:7]}（{a.allow_deviation}）。"
        pins[TOP_ALIAS.get(k, k)] = v
    pick_scan(a.tag, pins, any(TOP_ALIAS.get(spec.split("=", 1)[0], spec.split("=", 1)[0]) == "luoke-scan" for spec in a.pin))
    missing = [r for r in ["luoke-core"] + ACCESSORIES if r not in pins and r not in OPTIONAL]
    if missing:
        die("缺钉住的提交：" + ", ".join(missing))
    prev = release.previous_release(a.tag, a.prev)
    reuse_from = a.reuse_from or prev
    if re.fullmatch(r"beta\d+(\.\d+)?(-rc\d+)?", a.tag):
        # beta 和它的候选版（betaN-rcM）默认全评、全部现打：不沿用任何一版的证据和打好的应用（金丝雀本来就不给 beta 用，沿用证据也一样，luoke-top 10-26）。
        # 例外只有负责人开的 --reuse-rc：beta 的评测证据沿用它最近的候选版（下面的 eval_from），应用照旧现打
        reuse_from = None
    log("钉住：" + "、".join(f"{k} {v[:7]}" for k, v in sorted(pins.items())) + f"；差异对比：{prev}；证据沿用自：{reuse_from}")
    rec = os.path.join(ROOT, "releases", a.tag)
    os.makedirs(os.path.join(rec, "evidence"), exist_ok=True)
    TIMELINE.open(a.tag, rec)
    for r in OPTIONAL:
        if r not in pins:
            optional(r, "没钉", pins)
    ph = TIMELINE.phase
    pins_path = os.path.join(rec, "pins.json")
    state = json.load(open(pins_path, encoding="utf-8")) if os.path.exists(pins_path) else {"tag": a.tag, "pins": pins, "apps": {}}
    own_state = json.loads(json.dumps(state))      # 这一版上一次留下的（续跑时沿用已打好的 .app）
    state["pins"] = pins          # 每次都更新（审查 2026-10-17：重跑时 pins.json 还是第一次的）
    if deviation_note:
        state["deviation"] = deviation_note
    prev_state_path = os.path.join(ROOT, "releases", reuse_from, "pins.json") if reuse_from else ""   # 配件 .app 也按它沿用
    prev_state = json.load(open(prev_state_path, encoding="utf-8")) if prev_state_path and os.path.exists(prev_state_path) else {}

    def save_state():
        with open(pins_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)

    # 评测证据沿用自哪一版：平常就是 reuse_from。beta 默认全评（reuse_from 是 None）；负责人开了 --reuse-rc 才沿用它的候选版，
    # 只沿用评测证据，配件 .app、引擎包照旧现打。记进 pins.json：--accept 续跑不带这个开关也接着沿用；不带开关重发就作废、全评（beta_eval_source）
    eval_from = reuse_from
    if re.fullmatch(r"beta\d+(\.\d+)?", a.tag):
        eval_from = beta_eval_source(a.tag, own_state.get("reuse_rc"), a.reuse_rc, a.accept, baseline=prev)
        if eval_from:
            state["reuse_rc"] = eval_from
            save_state()
            log(f"--reuse-rc：评测证据沿用候选版 {eval_from}（逐格核过没变的才沿用，其余照旧评；配件和引擎照旧现打）")
            mismatch = candidate_mismatch(eval_from, prev)
            if mismatch:
                log("注意：" + mismatch)
                deviation_note += mismatch      # 发布说明的「注意」里照实写，不悄悄选一个
        elif state.pop("reuse_rc", None):
            save_state()
            n = drop_reused(a.tag, own_state["reuse_rc"])
            log(f"这次没带 --reuse-rc、也不是 --accept 续跑：不再沿用 {own_state['reuse_rc']}，删掉拷来的 {n} 条证据，全评")

    check_core(pins["luoke-core"])
    src = {repo: os.path.join(SRC, repo) for repo in ACCESSORIES if repo in pins}
    if "freeze" in steps:
        with ph("freeze"):
            src = freeze(pins)
        if re.fullmatch(r"internal-\d{4}(-\d+)?", a.tag):
            # beta 和候选版钉的是导出提交，导出时已经查过
            with ph("leak scan"):
                leak_scan(pins, src)
    apps = {k: v["app"] for k, v in state.get("apps", {}).items()} if state.get("apps") else {}
    if "apps" in steps:
        out = os.path.join(ROOT, "build.noindex", "release", a.tag, "apps.noindex")
        with ph("apps"):
            apps = build_apps(a.tag, pins, src, prev_state, out, own=own_state)
        state["apps"] = {repo: {"pin": pins[repo], "mem": pins.get("luoke-mem"), "app": apps[repo]} for repo in apps}
        save_state()
    clamav_plan(a.tag, apps)      # 带扫描的 beta：ClamAV 的源码凑不齐就在评测、签名之前停
    evals = release.load_evals()
    canary_ok, canary_why = canary_allowed(a.tag, state.get("reuse_rc"))
    if a.full_eval:
        canary_ok, canary_why = False, "--full-eval"
    if a.no_eval:
        # 不评：没有要跑的格子，证据和台账在 eval 那一步整版拷过来（previous_release 不挑 eval_mode 为 none 的版，reuse_from 就是真评过的）
        if not reuse_from:
            die("--no-eval：找不到真评过、发出去了的上一版，没有证据可沿用")
        to_run, reused, deferred, canary = {}, [], [], {}
        canary_why = f"--no-eval，沿用 {reuse_from}"
    else:
        engine_sha = ""
        if release.bundled_engine_version(template_recipe(a.template)):
            # 螺壳引擎的配方：评测（连同发布以后补的几遍）用这一版按钉的提交现编的那份，build 阶段打进主控的也是它。
            # 计划之前先编好（这一版已经编好的就沿用），拿它的 sha256 去核这一版先前评的证据：续跑前编好的目录被清掉、重编了，
            # 用旧的那份评的格子重评，不等 build 阶段对不上才停
            EVAL_ENGINE.update(template=a.template, out=os.path.join(ROOT, "build.noindex", "release", a.tag))
            if "eval" in steps or "build" in steps:
                engine_sha = release.built_engine_sha256(eval_engine_bin())
        to_run, reused, deferred, canary = plan_eval(a.tag, pins, src, eval_from, a.template, tiers, evals,
                                                     a.only_tasks.split(",") if a.only_tasks else None,
                                                     prev_led=support.previous(prev, ROOT), canary_ok=canary_ok,
                                                     engine_sha256=engine_sha)
    state["eval_mode"] = "none" if a.no_eval else "canary" if canary else "full"
    if not canary_ok:
        log(f"这一版全评（{canary_why}）")
    for t, c in sorted(canary.items(), key=lambda x: int(x[0])):
        log(f"金丝雀：{t} GB 档先评 {c['task']}，和上一版逐字节一样就沿用其余 {len(c['rest'])} 格（{'、'.join(x for x, _ in c['rest']) or '无'}）")
    state["eval"] = {"to_run": to_run, "reused": [f"{t} {d['task']}" for t, d in reused], "deferred": [[t, task] for t, task in deferred],
                     "canary": {t: {"task": c["task"], "rest": [x for x, _ in c["rest"]]} for t, c in canary.items()}}
    save_state()
    log("评测计划：重跑 " + ("；".join(f"{t} GB 档 {','.join(v)}" for t, v in sorted(to_run.items(), key=lambda x: int(x[0]))) or "无") + f"；沿用 {len(reused)} 条"
        + ("；挪到发布后（关着、这一版开不了）：" + "、".join(f"{t} GB 档 {task}" for t, task in deferred) if deferred else ""))
    if a.no_eval:
        # 引擎换了没评：写进流程报告（timeline.json）和发布说明
        engine_note = unevaluated_engine(a.template, reuse_from)
        state["unevaluated_engine"] = engine_note
        TIMELINE.data["unevaluated_engine"] = engine_note
        TIMELINE.save()
        if engine_note:
            log(engine_note)
    if "eval" in steps and a.no_eval:
        n, bumps = reuse_all(a.tag, reuse_from, src)
        state["no_eval_versions"] = bumps
        save_state()
        log(f"不评测（--no-eval）：拷 {reuse_from} 的 {n} 条证据和支持台账")
    elif "eval" in steps:
        if to_run:
            vm_hold.drop()        # 评测不用 VM，可能要几个小时：这段时间 CI 照常跑
        copy_reused(a.tag, eval_from, reused)
        # 金丝雀对不上时这一档其余照旧全评，那几格也算进来（internal-1026-2：128 档金丝雀没对上、全评到 rerank，引擎没编）
        if "luoke-ime" in src and (any("luoke-ime.rerank" in v for v in to_run.values())
                                   or any(x == "luoke-ime.rerank" for c in canary.values() for x, _ in c["rest"])):
            # 本机评输入法要编好的引擎（xiaohe、rime_helper）：输入法 .app 沿用上一版时没跑 install.sh，冻结时的 git clean 又把它们清掉了（internal-1018 栽过）
            here = os.path.join(src["luoke-ime"], "engines", "xiaohe")
            if not (os.path.exists(os.path.join(here, "xiaohe")) and os.path.exists(os.path.join(here, "rime_helper"))):
                log("输入法引擎没编：engines/xiaohe/build.sh")
                r = subprocess.run(["zsh", os.path.join(here, "build.sh")], cwd=here, capture_output=True, text=True, encoding="utf-8", errors="replace")
                if r.returncode != 0:
                    die("输入法引擎编不过：" + (r.stderr or r.stdout or "")[-500:])
        errors: list = []

        def run_tier(tier, tasks):
            if tier in MACHINES:
                eval_remote(a.tag, tier, tasks, src, a.template, pins["luoke-core"])
                merge_remote(a.tag, tier)      # 一台评完就拿回来：别的档失败了，这一档的结果也留着，续跑时不重评
            else:
                eval_local(a.tag, tier, tasks, a.template, src)

        def worker(tier, tasks):
            try:
                with ph(f"eval {tier}"):
                    run_tier(tier, tasks)
                    c = canary.get(tier)
                    if c and c["rest"]:
                        same, why = canary_matches(a.tag, tier, c["task"], c["old"])
                        log(f"金丝雀 {tier} GB 档 {c['task']}：{why}" + ("，其余沿用" if same else "，这一档其余照旧全评"))
                        if same:
                            copy_reused(a.tag, eval_from, [(tier, o) for _t, o in c["rest"]], canary=c["task"])
                        else:
                            run_tier(tier, [t for t, _ in c["rest"]])
            except BaseException as e:  # noqa: BLE001  （die() 抛 SystemExit：原因已经写进日志）
                errors.append(f"{tier} GB 档" + ("" if isinstance(e, SystemExit) else f"：{e}"))
        threads = [threading.Thread(target=worker, args=(t, ts)) for t, ts in to_run.items()]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        if errors:
            die("评测没跑完：" + "；".join(errors))
    if IN_VM and "build" in steps:
        vm_hold.take()            # 评完了：后面几步很快就到主控，在跑的 CI 先收尾、不再起新的
    else:
        vm_hold.drop()
    if "merge" in steps:
        normalize_raw(a.tag)
        ev = release.load_evidence(rec)
        log(f"证据 {len(ev)} 条：" + "；".join(f"{k[0]} {k[2]}GB {d['score']}/{d['score_max']} {'过' if d['hard_ok'] else '没过'}{'（金丝雀核过、沿用）' if d.get('canary') else ('（沿用）' if d.get('reused_from') else '')}"
                                        for k, d in sorted(ev.items())))
    tiers_arg = ",".join(tiers)
    if "diff" in steps and not a.no_eval:
        # 哪一档开关由支持台账按规则定（tools/support.py），不挡出版；挡的只有总分回退（看过报告加 --accept）和主要任务哪一档都没开
        with ph("diff"):
            release_py(a.tag, "diff", ["--accept"] if a.accept else [], tiers_arg, prev, a.template)
        led = support.load(rec) or {}
        state["support_flips"] = [f"{t} {g} GB {w}→{n}（{why}）" for t, g, w, n, why in support.flips(support.previous(prev, ROOT), led)]
        save_state()
    # 打进主控的：打包阶段照钉住的源码打进去。主窗口和 agent 核心的版本配方阶段照源码写进已验证版本；螺壳搜索的版本要有评测证据
    bundled = [x for repo in BUNDLED if repo in src for x in ("--repo", f"{repo}={src[repo]}")]
    if "recipe" in steps:
        with ph("recipe"):
            release_py(a.tag, "recipe", bundled, tiers_arg, prev, a.template)
            note_unverified_bundled(a.tag, src)
    engine_src = freeze_engine(a.template) if "build" in steps else ""
    bundled_engine = bool(release.bundled_engine_version(template_recipe(a.template)))
    if "engine" in steps and bundled_engine:
        # 螺壳引擎打进主控、跟着主控签名公证：engine 阶段只清掉以前的引擎包记录，不用等钥匙串
        with ph("engine"):
            release_py(a.tag, "engine", [], tiers_arg, prev, a.template)
    elif "engine" in steps and not copy_engine(a.tag, reuse_from, a.template) and not copy_engine(a.tag, prev, a.template):
        vm_hold.drop()                 # 钥匙串锁着可能等很久，别让 CI 一直停
        with ph("keychain wait"):
            wait_for_keychain()        # 引擎包换版本才重打，要公证
        if IN_VM and "build" in steps:
            vm_hold.take()
        with ph("engine"):
            release_py(a.tag, "engine", ["--notarize", "--yes"] + (["--engine-app", engine_app_for(a.template, ENGINE_APP)] if ENGINE_APP else []), tiers_arg, prev, a.template)
    # 模型两处都放组织 luokelabs：ModelScope 以前是个人账号，已发的版本还指着那边，那边的仓库留着
    common = ["--model-source", MODEL_SOURCE, "--modelscope", "luokelabs", "--huggingface", "luokelabs",
              "--repo", f"luoke-mem={src['luoke-mem']}"]          # 螺壳记忆按钉住的源码打进主控
    common += bundled           # 主窗口、agent 核心（luoke-core#68）和螺壳搜索也按钉住的源码打进主控
    if a.url_base:
        common += ["--url-base", a.url_base]          # 测试托管：配件包、引擎包、主控都从这个地址下（模型照旧 ModelScope / Hugging Face），不上传
    elif not local:
        common += ["--github", releases_repo(a.tag)]
        if releases_repo(a.tag) == RELEASES_REPO:
            common += ["--gitlab", GITLAB_MIRROR]     # beta 和正式版在 gitlab.com 有镜像，内部版没有
    # 本机版不上传：配件包、引擎包、主控的地址是本机的 file://（模型照旧用 ModelScope / Hugging Face 的钉住地址）。
    # 之前给了 --github，清单指向一个不存在的 GitHub 发布，开发机上升级后邮件助手 0.15.0 下不来（404，10-19）
    for repo, app in apps.items():
        if repo in APP_ACCESSORIES:
            common += ["--accessory", f"{repo}={app}"]
    if "manifest" in steps:
        with ph("manifest"):
            release_py(a.tag, "manifest", common, tiers_arg, prev, a.template)
    # 续跑（10-19）：打包、签名、DMG、上传做完就记进 steps.json，连同"输入"的摘要（钉住的提交 + 配方 + 清单里的文件哈希）；
    # 再跑时输入没变就跳过这一步，变了从这一步重做（之前失败后要手工拼目录、从头再来）
    steps_path = os.path.join(rec, "steps.json")
    done = json.load(open(steps_path, encoding="utf-8")) if os.path.exists(steps_path) else {}
    inputs = build_inputs_digest(a.tag, pins)
    redo = False

    def step(name, fn):
        nonlocal redo
        if not redo and done.get(name) == inputs:
            log(f"{name}：上次已经做完、输入没变，跳过")
            return
        with ph(name):
            fn()
        redo = True       # 这一步重做了，后面的都得重做
        done[name] = inputs
        with open(steps_path, "w", encoding="utf-8") as f:
            json.dump(done, f, ensure_ascii=False, indent=1)

    build_extra = ["--repo", f"{ENGINE_REPO}={engine_src}"] if engine_src else []      # 螺壳引擎按配方钉的提交现编

    def build_core():
        check_core(pins["luoke-core"])
        try:
            release_py(a.tag, "build", common + build_extra, tiers_arg, prev, a.template)
        except SystemExit:
            # 带上主窗口编不过（钉住的 luoke-agent 和这一版主控对不上）：内部版不带主窗口照旧出（agent 可缺，11-03）。
            # beta 不这样：不带主窗口的 beta 2 不出（luoke-core#68，赶不上就推迟）
            spec = f"luoke-agent={src.get('luoke-agent')}"
            if spec not in common or re.fullmatch(r"beta\d+(\.\d+)?(-rc\d+)?", a.tag):
                raise
            optional("luoke-agent", "带上主窗口的主控编不过，原因见上面", pins, src)
            i = common.index(spec)
            del common[i - 1:i + 1]
            release_py(a.tag, "build", common + build_extra, tiers_arg, prev, a.template)

    if "build" in steps:
        step("build", build_core)
    vm_hold.drop()                # 后面签名、DMG、上传都在本机
    if "sign" in steps or "dmg" in steps or ("publish" in steps and not a.no_publish):
        if any(done.get(n) != inputs for n in ("sign", "dmg", "publish")) or redo:
            with ph("keychain wait"):
                wait_for_keychain()        # 签名、公证、上传（gh 的令牌也在钥匙串里）都要它
    if "sign" in steps:
        step("sign", lambda: (check_core(pins["luoke-core"]), release_py(a.tag, "sign", common + ["--notarize", "--yes"], tiers_arg, prev, a.template)))
    if "dmg" in steps:
        step("dmg", lambda: release_py(a.tag, "dmg", common + ["--notarize", "--yes"], tiers_arg, prev, a.template))
    if "publish" in steps and not a.no_publish:
        flips = state.get("support_flips") or []
        ne = release.load_not_evaluated(rec)       # 没评成的格子（10-22：不写结果、沿用上一版的开关，发布说明照实写）
        ne_note = ("这一版没评成（沿用上一版的开关）：" + "；".join(f"{t} {g} GB（{why}）" for (t, g), why in sorted(ne.items())) + "。") if ne else ""
        if a.no_eval:
            ne_note = no_eval_note(reuse_from, state.get("no_eval_versions") or {}) + ne_note
            if state.get("unevaluated_engine"):
                ne_note = state["unevaluated_engine"] + "。" + ne_note
        step("publish", lambda: (check_core(pins["luoke-core"]),
                                 publish(a.tag, pins, apps, reused, to_run, ("这一版档位变了：" + "；".join(flips) + "。" if flips else "") + ne_note + deviation_note,
                                         reused_label=f"候选版 {eval_from}" if state.get("reuse_rc") else "上一版")))
        if INTERNAL_TAG.fullmatch(a.tag):
            # 发出去了再删旧的工作副本；下一版默认拿来比、沿用的那版（release.previous_release）也留着
            try:
                nxt = release.previous_release("", None)
            except OSError:
                nxt = None
            prune_release_copies(a.tag, (prev, reuse_from, nxt))
    if "publish" in steps and a.url_base:
        # 测试托管的候选版不上传：上传前的那几项照样查（公证票据、包里不该有的东西），过了守护进程才挂出去
        step("check", lambda: (checked_assets(a.tag), clamav_plan(a.tag, apps)))
    # 复测在发布之后（10-20）：当天的版不等它；补满 3 遍的格子下一版打开。测试托管的候选版不做：后面不接别的版，台账用不上，
    # 还会把「出好了」的回复拖后一两个小时，测试机干等
    if "merge" in steps and not a.url_base and not a.no_eval:
        log("发布后的复测：关着、这一版过了的格子补到 3 遍，结果进台账，下一版生效")
        with ph("repeats"):
            repeat_runs(a.tag, prev, src, pins, a.template, deferred=[tuple(x) for x in state["eval"].get("deferred", [])])
    log(f"=== 内部版 {a.tag} 完成")


if __name__ == "__main__":
    main()
