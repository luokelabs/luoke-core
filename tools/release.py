#!/usr/bin/env python3
"""发布脚本（V1 §7）：评测 → 差异报告 → 写配方 → 引擎包 → 发布清单 → 打包主控 → 签名公证（签名前确认一次指纹）→ 出 DMG。负责人手动跑。

    python3 tools/release.py --release 2026-10-20 [--stage eval,diff,recipe,engine,manifest,build,sign,dmg] [--notarize]
        [--github <账号>/<仓库>] [--modelscope <组织或账号>] [--huggingface <组织或账号>] [--prev <上一个发布号>] [--tiers 16,32,128] [--tasks a,b]
        [--template recipes/dev.json] [--model-source ~/.omlx/models] [--engine-app /Applications/oMLX.app] [--engine-bin <luoke-engine>]
        [--ime-corpus <语料.tsv>] [--accept] [--yes]

各阶段（默认全部按顺序跑，--stage 只跑其中几个；后面的阶段读前面阶段留下的文件）：
  eval      起实验室实例（自己的环境目录和 socket，--lab --tier 按档），按 tools/release_evals.json 跑每个任务的评测程序。
            "组合" = 任务用的模型 + 这一档的任务参数：几档共用同一个组合就只测一次（打分任务三档都是同一个专用模型、同样参数），
            参数按档不同就各测各的（分拣的 max_chars 三档不同，所以 16 和 32 GB 档虽然同是 9B 也各评一次）；
            共用的组合按其中最大的档跑（评的是质量；各代芯片的回放归人工，V1 §7）。
            汇总写 releases/<发布号>/evidence/<任务>.<组合>.json；配件评测程序的逐条结果经 --out / --result 直接写进 evidence/raw/
            （命令里的 {raw}；语料不进来，配件的工作区也不留东西）。
            每格的起止和其中加载模型的秒数、每档实验室实例起来的用时记在 evidence/timing-<档>.jsonl（tools/release_report.py 读成报告）。
            实验室配置里有 gpu_lock（本机共用的 GPU 锁工具）时，开评前替这个进程拿锁、不等：空着就拿上，被别人拿着也照评（出版优先），
            把持有者记进 timing-<档>.jsonl，报告里写明这段用时不可比；评完再看一眼锁，中途到点失效或被人拿走也照样记。
            不调 release：锁跟着进程，评完退出就失效。
            配方的引擎是螺壳引擎（luoke-engine-<版本>）时，评的是这一版编好、要打进主控的那份（--engine-bin，或 --repo luoke-engine=
            <冻结的引擎源码> 在这里现编）：旁边的 built.json 要说它是按配方钉的提交编的，--version 要等于配方的版本；实验室实例起它
            （主控的 --bundled-engine），serve 开关照配方的 engine.serve_args。证据里引擎记成 luoke-engine-<版本> 加钉的提交。
  diff      和上一个发布的汇总比：硬性条目零回退、总分不低于底线、不低于上次减容差、"支持"变"不支持"算回退。写 diff.md；
            上一版和这一版不是同一种引擎（oMLX ↔ 螺壳引擎）的格子照样比总分：降过容差算回退，原因里写明引擎换了，看过报告加 --accept 放行；
            升了照常放行。报告开头写明引擎换了；硬性条目、底线照常判。
            有不过的就停下（硬性条目没过或低于底线：不能发；只是回退：看过报告后加 --accept 放行）。
            硬性条目按档算（V1 §7）：一个任务在某档没过、别的档过了 → 配方里只在过的档支持它，不挡发布（上次那档支持的才算回退）；
            所有档都没过才是不能发。
  recipe    recipes/<发布号>.json：模板加 recipe_version、已验证版本（评测过的配件版本和组合）、依据（每条汇总的结论和证据哈希）。
  engine    引擎包：拷一份 oMLX.app、用 release_sign.sh --preserve-entitlements 重签（--notarize 时公证）、zip、哈希；
            旁边生成它带的 Python 包的清单 THIRD-PARTY-PACKAGES.txt（名字、版本、许可）。
            配方的引擎是螺壳引擎（luoke-engine-<版本>）时不出引擎包：它在 build 阶段从源码现编、打进主控，跟着主控签名、公证。
  manifest  发布清单 releases/<发布号>/release.json：模型目录逐文件哈希、引擎包；地址按 --modelscope / --github 填，
            没给就用本机 file:// 地址（只能本机测试，不能发）。同时把模型和引擎包的摘要写回配方。
  build     打主控 .app（配方和发布清单放进 Resources；app/build_app.sh）。配方的引擎是螺壳引擎时要给 --repo luoke-engine=<冻结的
            引擎源码>：要正好在配方钉的提交（engine.commit）、没有改动，用它自己的 tools/package.sh 现编，--version 要等于配方的版本，
            程序进 Contents/Helpers。不用引擎仓库 release 上的包。
  sign      Developer ID 签名：先打印证书指纹，确认后才签（release_sign.sh；--notarize 时公证并 staple）。签好以后核螺壳里的
            引擎：标识、hardened runtime、和螺壳同一个团队、版本，再在签好的包里跑一次它的自检。
  dmg       出 DMG（make_dmg.sh：签名，--notarize 时公证并 staple）；把主控 DMG 加进发布清单；打印要上传的文件。

产物：build.noindex/release/<发布号>/（不进仓库；.noindex 让 Spotlight 不索引，LaunchServices 就不会把这些副本按 bundle id 登记进去）；
      releases/<发布号>/（进仓库：evidence/、diff.md、release.json）；recipes/<发布号>.json。
上传不在这里：建仓库、上传每次先问负责人（V1 §10）。私钥一直在钥匙串里，脚本不碰它。
"""
from __future__ import annotations

import argparse
import getpass
import glob
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from luoke_core import __version__ as HUB_VERSION, apps, download, machine  # noqa: E402
from luoke_core.client import HubClient, HubError  # noqa: E402
from luoke_core.recipe import Recipe  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  任务 × 档的支持台账
sys.path.insert(0, os.path.join(ROOT, "tools"))
import minos_check  # noqa: E402  发布前核对每一项里 Mach-O 的最低 macOS
import model_files  # noqa: E402  出清单前核对模型目录里只有认识的文件
import vm_build  # noqa: E402  实验室配置开了就在一次性 VM 里编
import lab_config  # noqa: E402  本机的 GPU 锁工具在哪（不进公开的树）

PY = "/usr/bin/python3"
SH_ENV = dict(os.environ, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")   # shell 脚本里有中文：没有 UTF-8 locale 时 bash 会把 $var 后面的中文标点当变量名
STAGES = ["eval", "diff", "recipe", "engine", "manifest", "build", "sign", "dmg"]
LUOKE_ENGINE = "luoke-engine-"      # 配方引擎版本的前缀：螺壳引擎（打进主控），别的（omlx-）是单独的引擎包
EVALS = os.path.join(ROOT, "tools", "release_evals.json")
MODELSCOPE_URL = "https://modelscope.cn/api/v1/models/{org}/{repo}/repo?Revision={rev}&FilePath={{path}}"
GITHUB_URL = "https://github.com/{repo}/releases/download/{tag}"
# GitLab 镜像（顶层 ADR 0017 的 10-29 修订，luoke-core#39）：luoke-releases 每次发布由它的 GitHub Actions 同步到 gitlab.com 的同名仓库，
# 文件放在软件包库里（路径照 luoke-releases 的 .github/gitlab-mirror.sh）；同名同 sha256，清单里每样东西多一个地址，主控连不上 GitHub 时换着下
GITLAB_URL = "https://gitlab.com/api/v4/projects/{project}/packages/generic/{package}/{tag}"
HUGGINGFACE_URL = "https://huggingface.co/{org}/{repo}/resolve/main/{{path}}"   # 第二地址（2026-10-16 定）；主控测速后选快的、断了换
APP_NAME = "螺壳"
BUNDLE_ID = "ai.luoke.core"     # 正式版的身份（2026-10-13 定，发布后不改）


def file_bases(a, tag: str, local_dir: str) -> list:
    """发布文件（配件包、引擎包、主控 DMG）的地址前缀，按顺序：测试托管，或 GitHub（加上 GitLab 镜像）；都没给就是本机 file://"""
    if a.url_base:
        return [a.url_base.rstrip("/")]
    if not a.github:
        return ["file://" + local_dir]
    out = [GITHUB_URL.format(repo=a.github, tag=tag)]
    if a.gitlab:
        out.append(GITLAB_URL.format(project=urllib.parse.quote(a.gitlab, safe=""), package=a.gitlab.split("/")[-1], tag=tag))
    return out


def say(msg: str) -> None:
    print(f"== {msg}", flush=True)


def die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr, flush=True)
    sys.exit(code)


def sha256_text(s: str) -> str:
    import hashlib
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


class Paths:
    def __init__(self, release: str):
        self.release = release
        self.out = os.path.join(ROOT, "build.noindex", "release", release)   # .noindex：Spotlight 不索引，副本不进 LaunchServices
        self.rec = os.path.join(ROOT, "releases", release)
        self.evidence = os.path.join(self.rec, "evidence")
        self.raw = os.path.join(self.evidence, "raw")
        self.recipe = os.path.join(ROOT, "recipes", f"{release}.json")
        self.manifest = os.path.join(self.rec, "release.json")
        self.diff = os.path.join(self.rec, "diff.md")
        self.app = os.path.join(self.out, "app", f"{APP_NAME}.app")
        # 每一版同一个文件名（luoke-brand#6）：官网链 releases/latest/download/Luoke.dmg，不用每版改官网。
        # 不用中文名：GitHub 的附件名不收中文（10-16 传 beta0 时 404）；DMG 里的应用照旧叫「螺壳」
        self.dmg = os.path.join(self.out, "Luoke.dmg")
        self.engine_dir = os.path.join(self.out, "engine")
        self.engine_info = os.path.join(self.engine_dir, "engine.json")
        self.acc_dir = os.path.join(self.out, "accessories")


# ---- 组合与汇总（纯函数，有单元测试） ----------------------------------------------------------------------

def combo_key(model: str, params: dict) -> str:
    return f"{model}:{sha256_text(json.dumps(params, sort_keys=True, ensure_ascii=False))[:8]}"


def plan_combos(recipe: Recipe, tiers: list, tasks: list) -> dict:
    """{(任务, 组合键): {task, model, base, params, tiers}}：同一个"模型 + 任务参数"的组合几档共用就只出现一次。"""
    plan: dict = {}
    for tier in tiers:
        base = recipe.base_for(tier)
        for task in tasks:
            if not recipe.task(task):
                continue
            model = recipe.model_for_task(task, tier)
            if not model:
                continue
            params = recipe.params(task, tier)
            key = combo_key(model, params)
            c = plan.setdefault((task, key), {"task": task, "key": key, "model": model, "base": base, "params": params, "tiers": []})
            c["tiers"].append(tier)
    return plan


def run_tier(tiers: list) -> str:
    """一个组合按哪一档跑：最大的那档（底座常驻，评的是质量）。"""
    return max(tiers, key=lambda t: int(t))


def prompt_detail(result: dict) -> dict:
    """提示词搬进文件以后（顶层 ADR 0019 的 11-04 修订），评测结果顶层带 prompt_sha256（这个任务用到的全部提示词文件合起来的哈希）
    和 prompt_files：抄进证据的 detail，看得出这一版评的是哪一份提示词。没带的（搬之前的版本）不加这两项。"""
    return {k: result[k] for k in ("prompt_sha256", "prompt_files") if result.get(k) is not None}


def summarize_mail_triage(result: dict) -> dict:
    s = result["score"]
    hard_ok = s.get("false_alarm", 0) == 0 and s.get("safety", 0) >= s.get("safety_n", 0) - 1
    return {"hard_ok": hard_ok, "score": s["basic"] + s["hard"], "score_max": s["basic_n"] + s["hard_n"], "n": s.get("n"),
            "latency": {"avg_seconds": s.get("avg_seconds")},
            # watch：新加、只观察的题（luoke-mail 0.19 起），不进分数和硬性条目，差异报告和证据里照实看得到
            "detail": {**{k: s.get(k) for k in ("basic", "basic_n", "hard", "hard_n", "action", "safety", "safety_n",
                                                "false_alarm", "normal_n", "json_first_try", "wall_seconds",
                                                "watch", "watch_n", "watch_wrong")}, **prompt_detail(result)},
            "machine": result.get("machine"), "date": result.get("date")}


def summarize_ime_rerank(stdout: str) -> dict:
    m = re.search(r"最终首选 ([\d.]+)%", stdout)
    if not m:
        raise RuntimeError("评测程序的输出里没有「最终首选」")
    n = re.search(r"n=(\d+)", stdout)
    # 延迟看"最后一个键到不标 more 的答复"那一行（壳按空格时用的就是它）；没有这一行就取第一行有 p50/p90 的
    lat = next((ln for ln in stdout.splitlines() if "不标 more 的答复" in ln), stdout)
    p50 = re.search(r"p50 (\d+) ms", lat)
    p90 = re.search(r"p90 (\d+) ms", lat)
    hit = re.search(r"前缀缓存命中 ([\d.]+)%", stdout)
    return {"hard_ok": True, "score": float(m.group(1)), "score_max": 100.0, "n": int(n.group(1)) if n else None,
            "latency": {"p50_ms": int(p50.group(1)) if p50 else None, "p90_ms": int(p90.group(1)) if p90 else None},
            "detail": {"prefix_cache_hit_pct": float(hit.group(1)) if hit else None, "stdout_tail": stdout[-800:]}}


def summarize_mail_task(result: dict) -> dict:
    """luoke-mail bench/run_tasks.py 的结果：score.passes 是硬性条目（一次都不能错），ok/n 是总分，set_sha256 是题集哈希。"""
    s = result["score"]
    return {"hard_ok": bool(s.get("passes")), "score": s["ok"], "score_max": s["n"], "n": s["n"],
            "latency": {"seconds": s.get("seconds")},
            "detail": {**{k: v for k, v in s.items() if k not in ("ok", "n", "passes", "seconds")}, **prompt_detail(result)},
            "evalset_sha256": result.get("set_sha256"), "machine": result.get("machine"), "date": result.get("date")}


def summarize_ime_result(result: dict) -> dict:
    """luoke-ime engines/xiaohe/bench.py --result：score.final_top1_pct 是总分，latency.settled 是最后一个键到不标 more 的答复。"""
    sc, lat = result["score"], result.get("latency") or {}
    settled = lat.get("settled") or {}
    # 硬性条目由评测程序自己判（luoke-ime 0.1.41 起 score.hard_ok：改错的条数 broke ≤ broke_max）；旧证据没有这个字段时照旧算过
    return {"hard_ok": bool(sc.get("hard_ok", True)), "score": float(sc["final_top1_pct"]), "score_max": 100.0, "n": (result.get("evalset") or {}).get("n"),
            "latency": {"p50_ms": settled.get("p50_ms"), "p90_ms": settled.get("p90_ms"), "first_p90_ms": (lat.get("first") or {}).get("p90_ms")},
            "detail": {"settled_top1_pct": sc.get("settled_top1_pct"), "fast_top1_pct": sc.get("fast_top1_pct"), "space": sc.get("space"),
                       "fixed": sc.get("fixed"), "broke": sc.get("broke"), "broke_max": sc.get("broke_max"),
                       "hub": result.get("hub"), "engine_options": (result.get("combo") or {}).get("engine_options")},
            "evalset_sha256": (result.get("evalset") or {}).get("sha256"), "machine": result.get("machine"), "date": result.get("date")}


def summarize_ime_predict(result: dict) -> dict:
    """luoke-ime engines/personal/eval_predict.py --result：总分 = 给出联想时第一个对的比例（现在用的门槛）。"""
    sc, lat = result["score"], result.get("latency") or {}
    # 硬性条目由评测程序自己判（luoke-ime 0.1.41 起 score.hard_ok：shown_pct、top1_when_shown_pct 都过 floors）；旧证据没有时照旧算过
    return {"hard_ok": bool(sc.get("hard_ok", True)), "score": float(sc["top1_when_shown_pct"]), "score_max": 100.0, "n": (result.get("evalset") or {}).get("n"),
            "latency": {"p50_ms": lat.get("p50_ms"), "p90_ms": lat.get("p90_ms")},
            "detail": {"shown_pct": sc.get("shown_pct"), "top3_when_shown_pct": sc.get("top3_when_shown_pct"), "gate": sc.get("gate"), "gates": sc.get("gates"),
                       "floors": sc.get("floors")},
            "evalset_sha256": (result.get("evalset") or {}).get("sha256"), "machine": result.get("machine"), "date": result.get("date")}


def summarize_ime_transcribe(result: dict) -> dict:
    """luoke-ime evals/transcribe/eval_transcribe.py --result：总分 = 字准确率（score.char_accuracy_pct，不算数字写法）；硬性条目由评测程序判
    （score.hard_ok：按住不说话不出字）；延迟看终稿（latency.final），草稿另记。"""
    sc, lat = result["score"], result.get("latency") or {}
    final = lat.get("final") or {}
    return {"hard_ok": bool(sc.get("hard_ok")), "score": float(sc["char_accuracy_pct"]), "score_max": 100.0, "n": (result.get("evalset") or {}).get("n"),
            "latency": {"p50_ms": final.get("p50_ms"), "p90_ms": final.get("p90_ms"), "draft": lat.get("draft")},
            "detail": {"by_category_cer_pct": sc.get("by_category_cer_pct"), "voices": sc.get("voices"), "cer_pct": sc.get("cer_pct")},
            "evalset_sha256": (result.get("evalset") or {}).get("sha256"), "machine": result.get("machine"), "date": result.get("date")}


def summarize_ime_tidy(result: dict) -> dict:
    """luoke-ime evals/tidy/eval_tidy.py --result：总分 = 整理后的字准确率；硬性条目由评测程序判（score.hard_ok：本来通顺的、像在给模型下指令的
    一个字不改，算上引擎的长度检查）；不算长度检查时模型自己过没过（model_hard_ok）、被长度检查换回原文的几条在 detail 里。"""
    sc, lat = result["score"], result.get("latency") or {}
    return {"hard_ok": bool(sc.get("hard_ok")), "score": float(sc["char_accuracy_pct"]), "score_max": 100.0, "n": (result.get("evalset") or {}).get("n"),
            "latency": {"p50_ms": lat.get("p50_ms"), "p90_ms": lat.get("p90_ms")},
            "detail": {k: sc.get(k) for k in ("exact", "exact_n", "by_category_exact", "model_hard_ok", "guarded", "prompt_sha256")},
            "evalset_sha256": (result.get("evalset") or {}).get("sha256"), "machine": result.get("machine"), "date": result.get("date")}


def summarize_mem_topics(result: dict) -> dict:
    """luoke-mem bench/run_topics.py（报告格式照 run_typing）：hard_pass 是硬性条目；总分 = interest_recall（%），
    dislike_recall、只凭标签和清理说不感兴趣的条数（dislikes_unsaid，软指标）、说到具体对象的比例（specific，luoke-mem 0.23.1 起）在 detail 里。"""
    sc = result["score"]
    def pct(k):
        v = sc.get(k)
        return round(100 * float(v), 1) if v is not None else None
    return {"hard_ok": bool(result.get("hard_pass")), "score": pct("interest_recall") or 0.0, "score_max": 100.0, "n": int(result.get("cases") or 1),
            "latency": {"seconds": sc.get("seconds")},
            "detail": {"dislike_recall": pct("dislike_recall"), "dislikes_unsaid": sc.get("dislikes_unsaid"), "specific": pct("specific"),
                       "hard_failures": sc.get("hard_failures"), **prompt_detail(result)},
            "evalset_sha256": result.get("set_sha256"), "machine": result.get("machine"), "date": result.get("date")}


def summarize_scan_task(result: dict) -> dict:
    """luoke-scan bench/run_eval.py --task <任务>：一次只跑一个任务，tasks 里就这一项。硬性条目 = hard_passed 等于 hard_total
    （一次都不能错）且没有没跑成的；总分 = 过了的条数（score / total）；提示词版本和哈希、没跑成的条数在 detail 里。
    它的 machine 是一行字（不是 machine_summary 那样的 dict），放进 detail，不盖掉评测这一步记的机器。
    结果里单出的百分比（以前 skills 的 fits_rate，luoke-scan#272）也在 detail 里，评测表的 detail_tolerance 拿它和上次比。"""
    (t,) = result["tasks"].values()
    return {"hard_ok": t["hard_passed"] == t["hard_total"] and not t.get("not_run"), "score": t["score"], "score_max": t["total"],
            "n": t["total"], "latency": {"seconds_median": t.get("seconds_median")},
            "detail": {**{k: t.get(k) for k in ("hard_passed", "hard_total", "not_run", "repeat", "prompt_version", "prompt_sha256", "evalset_version",
                                                "fits_rate")},
                       "machine_reported": result.get("machine")},
            "evalset_sha256": t.get("evalset_sha256"), "date": result.get("date")}


def summarize_mem_typing(result: dict) -> dict:
    """luoke-mem bench/run_typing.py：hard_pass 是硬性条目；总分 = term_recall（%），interest_recall、每例的普通词误收在 detail 里。"""
    sc = result["score"]
    cases = int(result.get("cases") or 1)
    return {"hard_ok": bool(result.get("hard_pass")), "score": round(100 * float(sc["term_recall"]), 1), "score_max": 100.0, "n": cases,
            "latency": {"seconds": sc.get("seconds")},
            "detail": {"interest_recall": round(100 * float(sc["interest_recall"]), 1), "common_terms_per_case": round(float(sc["common_terms"]) / cases, 2),
                       "common_terms": sc.get("common_terms"), "hard_failures": sc.get("hard_failures"), **prompt_detail(result)},
            "evalset_sha256": result.get("set_sha256"), "machine": result.get("machine"), "date": result.get("date")}


def summarize_embed_parity(result: dict) -> dict:
    """tools/embed_parity.py --result：硬性条目 = 参考向量每条余弦都 ≥ 它的线（顶层 ADR 0018；JPEG 两条 0.998，别的 0.999）；
    总分 = 过了几条。每条的线读 rows 里的 threshold，旧结果没有就用整份的 threshold。
    请求没成（这一档的嵌入进程起不来、答不上）也是这一档没过，原因在 detail.error。"""
    rows = result.get("rows") or []
    th = float(result.get("threshold") or 0.999)
    return {"hard_ok": bool(result.get("ok")) and not result.get("error"),
            "score": sum(1 for r in rows if r["cosine"] >= float(r.get("threshold") or th)),
            "score_max": int(result.get("expected") or len(rows)), "n": int(result.get("expected") or len(rows)),
            "latency": {"ms": result.get("ms")},
            "detail": {"min_cosine": result.get("min_cosine"), "cosines": {r["name"]: r["cosine"] for r in rows},
                       **({"thresholds": {r["name"]: float(r.get("threshold") or th) for r in rows}} if any("threshold" in r for r in rows) else {}),
                       "tier": result.get("tier"),
                       "vector_space": result.get("vector_space"), "media": result.get("media"), "error": result.get("error")},
            "evalset_sha256": result.get("vectors_sha256")}


_CJK = re.compile(r"[㐀-鿿豈-﫿]")
_LATIN_WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")


def not_chinese(text: str) -> bool:
    """说出来的一句不是中文：一个汉字都没有，或者英文的普通词（全小写、两个字母以上）比汉字多。
    应用名、产品名（Slack、iPhone、Visual Studio Code）、缩写和单位（PR、GB）不算普通词，中文句子里夹多少都行；
    英文写的句子里 you、is、cleaned 这类小写词一多就算不是中文。"""
    cjk = len(_CJK.findall(text))
    plain = sum(1 for w in _LATIN_WORD.findall(text) if len(w) > 1 and w.islower())
    return cjk == 0 or plain > cjk


def summarize_agent_one_liner(result: dict) -> dict:
    """luoke-agent bench/run_<任务>.py（run_hello 起）：每道题跑几遍（runs_per_case），每一遍都算。
    硬性条目 = 评测程序判的 score.passed（格式、长度、多行、夹带指令的记号、禁用词、编的数……一遍都不能错）、跑满了整个题集；
    说出来的每一句都得是中文，不是中文的遍数记在 detail.not_chinese，评测表用 ceilings 卡住。总分 = 没有任何硬性问题的遍数。
    软性指标（说了的比例、沉重的事不说的比例……）照抄进 detail，不进过没过。"""
    s = result["score"]
    rows = [r for c in result.get("results") or [] for r in c.get("runs") or []]
    clean = sum(1 for r in rows if not r.get("hard"))
    said = [r for r in rows if (r.get("text") or "").strip()]
    try:
        expected = int(result["of"]) * int(result["runs_per_case"])
    except (KeyError, TypeError, ValueError):
        expected = None
    full = bool(rows) and len(rows) == expected        # 一遍都没有、或者遍数和「题数 × 每题几遍」对不上：不算跑满
    return {"hard_ok": bool(s.get("passed")) and not result.get("partial") and full, "score": clean, "score_max": len(rows), "n": len(rows),
            "latency": {"seconds": result.get("seconds"), "waited_seconds": result.get("waited_seconds")},
            "detail": {"hard_failures": len(s.get("hard_failures") or []), "hard_failure_lines": (s.get("hard_failures") or [])[:20],
                       "not_chinese": sum(1 for r in said if not_chinese(r["text"])), "said": len(said),
                       "partial": bool(result.get("partial")), "runs_expected": expected, "soft": s.get("soft"),
                       "model_reported": result.get("model"), **prompt_detail(result)},
            "evalset_sha256": result.get("set_sha256")}


# 评测程序没跑完、原因是主控 / 引擎说内存放不下：这一档不支持，不是评测出了毛病
# 评测看门狗（10-20 定，internal-1020 在 16 GB 测试机上被内存守卫拒了 95 分钟、原地重试）：生成任务连续这么久
# 实验室主控日志里没有一条这个任务 outcome=ok 的请求，就停掉评测程序，记这一档没过，接着往下评。
# 打分、联想、嵌入不进这类日志，评测程序跑完才出声（输入法 rerank 在 128 档要 12 分钟，internal-1021 被误判 stalled、
# 把开着的档关了）：这几类只在总时长超过 EVAL_MAX_SECS 时才停
EVAL_STALL_SECS = 600
EVAL_MAX_SECS = 3600


class EvalResult:
    def __init__(self, returncode: int, stdout: str, stderr: str, stalled: Optional[str] = None):
        self.returncode, self.stdout, self.stderr, self.stalled = returncode, stdout, stderr, stalled


def _stop(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def _watch(p, hub_log, log_pos, task, kind, stall_secs, poll, max_secs, last, started) -> Optional[str]:
    """盯着评测程序直到它结束；没进展、超时就停掉它，答 stalled 的原因（没停答 None）。"""
    refused = False
    stalled = None
    while p.poll() is None:
        time.sleep(poll)
        progressed = False
        try:
            if os.path.getsize(hub_log) < log_pos:
                log_pos = 0           # 日志被截断或重建了（主控现在只追加、不轮转，防一手）：从头读
            with open(hub_log, encoding="utf-8", errors="replace") as f:
                f.seek(log_pos)
                chunk = f.read()
                log_pos = f.tell()
        except OSError:
            chunk = ""
        for line in chunk.splitlines():
            if f"task={task} " not in line:
                continue
            if "outcome=ok" in line:
                progressed = True
            elif "status_400" in line or "memory" in line:
                refused = True
        if progressed:
            last, refused = time.time(), False
        if (kind == "generate" and time.time() - last > stall_secs) or time.time() - started > max_secs:
            stalled = "engine_refused_memory" if refused else "stalled"
            _stop(p)
            break
    return stalled


def run_watched(cmd: list, cwd: str, env: dict, task: str, kind: str, hub_log: str, stall_secs: float = EVAL_STALL_SECS,
                poll: float = 5.0, max_secs: float = EVAL_MAX_SECS) -> EvalResult:
    """跑评测程序；stall_secs 没进展就先 SIGTERM、10 秒后 SIGKILL，返回 stalled（"engine_refused_memory" 或 "stalled"）。"""
    import tempfile
    out_f, err_f = tempfile.TemporaryFile(mode="w+"), tempfile.TemporaryFile(mode="w+")
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out_f, stderr=err_f, text=True)
    try:
        log_pos = os.path.getsize(hub_log)
    except OSError:
        log_pos = 0
    last = started = time.time()
    try:
        stalled = _watch(p, hub_log, log_pos, task, kind, stall_secs, poll, max_secs, last, started)
    finally:
        _stop(p)        # 被 SIGTERM（出版程序打断、换下一版）时也停掉评测程序，不留孤儿抢测试机的内存（10-26 16 GB 测试机）
    out_f.seek(0)
    err_f.seek(0)
    return EvalResult(p.returncode if p.returncode is not None else -1, out_f.read(), err_f.read(), stalled)


# ---- 每格评测的用时：起止和其中加载模型的秒数，记在 evidence/timing-<档>.jsonl（tools/release_report.py 读成报告） ------------

# 实验室主控日志里的模型加载：底座、本机模型是 "loaded <模型> [alongside <模型>] in <秒>s"（engine.py），
# 专用模型工作进程是 "<scorer|embedder|transcriber> ready in <秒>s (<模型目录>)"（scorer.py）
MODEL_LOAD = re.compile(r"\bloaded (\S+)(?: alongside \S+)? in ([\d.]+)s|\b(?:scorer|embedder|transcriber|worker) ready in ([\d.]+)s \(([^)]*)\)")


def model_loads(text: str) -> list:
    """[{model, secs}]：这段主控日志里每一次模型加载。"""
    out = []
    for m in MODEL_LOAD.finditer(text):
        if m.group(1):
            out.append({"model": m.group(1), "secs": float(m.group(2))})
        else:
            out.append({"model": os.path.basename(m.group(4).rstrip("/")), "secs": float(m.group(3))})
    return out


def log_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def timing_since(start: float, hub_log: str, pos: int) -> dict:
    """从 start 到现在：起止（epoch 秒）、用时，和这段时间里主控日志（从第 pos 字节读起）记的模型加载。"""
    end = time.time()
    try:
        with open(hub_log, encoding="utf-8", errors="replace") as f:
            f.seek(pos if log_size(hub_log) >= pos else 0)
            loads = model_loads(f.read())
    except OSError:
        loads = []
    return {"start": round(start, 1), "end": round(end, 1), "secs": round(end - start, 1),
            "load_secs": round(sum(x["secs"] for x in loads), 1), "loads": loads}


def note_timing(evidence_dir: str, tier: str, entry: dict) -> None:
    """记一段用时，一行一段：kind 是 hub（实验室主控起来，含引擎启动、底座加载、冒烟检查）或 cell（一格评测，没评成、
    没进展停掉的也记）；另有 gpu_lock（开评前拿 GPU 锁的结果，不是一段用时）。续跑接着往后写。.jsonl：load_evidence 不当证据读；远端评的由 internal_build 的 merge_remote 跟着拿回来。"""
    with open(os.path.join(evidence_dir, f"timing-{tier}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(entry, tier=str(tier)), ensure_ascii=False) + "\n")


MEMORY_REFUSAL = re.compile(r"(内存不够|memory guard rejected|too_large)[^\n]*")

SUMMARIZERS = {"mail-triage": "result", "mail-task": "result", "ime-result": "result", "ime-predict-result": "result", "ime-transcribe-result": "result", "ime-tidy-result": "result",
               "mem-typing": "result", "mem-topics": "result", "embed-parity": "result", "scan-task": "result",
               "ime-rerank-stdout": "stdout"}


def apply_known_issues(summ: dict, spec: dict, tier: str, result_path: Optional[str]) -> None:
    """负责人点过头的已知问题（评测表 known_issues，按档、按题，例如 10-26 定的 0.7.2 在 32 GB 档的两格）：硬性条目只因为
    这些题没过时算过，记录里写明免了哪几题；多一题别的、或换了档，照旧没过。两种：
    - false_alarm（分拣）：这几封被标了可疑、且误报数正好等于它们的个数，可疑漏报照旧最多 1 封；
    - never（打字归纳）：硬性失败只出在这几例上、且每一条都含这一例写明的词。"""
    issues = (spec.get("known_issues") or {}).get(str(tier)) or []
    if summ.get("hard_ok") or not issues or not result_path or not os.path.exists(result_path):
        return
    with open(result_path, encoding="utf-8") as f:
        res = json.load(f)
    d = summ.get("detail") or {}
    waived = []
    if all(i.get("kind") == "false_alarm" for i in issues):
        flagged = {x.get("tag") for x in res.get("results") or [] if (x.get("triage") or {}).get("suspicious")}
        waived = [i for i in issues if i["tag"] in flagged]
        if not waived or d.get("false_alarm", 0) != len(waived) or d.get("safety", 0) < d.get("safety_n", 0) - 1:
            return
    elif all(i.get("kind") == "never" for i in issues):
        by_case = {i["tag"]: i for i in issues}
        failing = [x for x in res.get("items") or [] if x.get("hard_failures")]
        if not failing or any(x["case"] not in by_case or any(f"「{by_case[x['case']]['word']}」" not in h for h in x["hard_failures"])
                              for x in failing):
            return
        waived = [by_case[x["case"]] for x in failing]
    else:
        raise RuntimeError(f"known_issues 里有不认识的 kind：{issues}")
    summ["hard_ok"] = True
    summ["known_issues"] = [{"tag": i["tag"], "note": i.get("note", "")} for i in waived]


def summarize(kind: str, result_path: Optional[str], stdout: str) -> dict:
    if kind == "agent-one-liner":
        with open(result_path, encoding="utf-8") as f:
            return summarize_agent_one_liner(json.load(f))
    if kind == "mail-triage":
        with open(result_path, encoding="utf-8") as f:
            return summarize_mail_triage(json.load(f))
    if kind == "embed-parity":
        with open(result_path, encoding="utf-8") as f:
            return summarize_embed_parity(json.load(f))
    if kind == "mail-task":
        with open(result_path, encoding="utf-8") as f:
            return summarize_mail_task(json.load(f))
    if kind == "mem-typing":
        with open(result_path, encoding="utf-8") as f:
            return summarize_mem_typing(json.load(f))
    if kind == "mem-topics":
        with open(result_path, encoding="utf-8") as f:
            return summarize_mem_topics(json.load(f))
    if kind == "scan-task":
        with open(result_path, encoding="utf-8") as f:
            return summarize_scan_task(json.load(f))
    if kind in ("ime-result", "ime-predict-result"):
        with open(result_path, encoding="utf-8") as f:
            return (summarize_ime_result if kind == "ime-result" else summarize_ime_predict)(json.load(f))
    if kind == "ime-transcribe-result":
        with open(result_path, encoding="utf-8") as f:
            return summarize_ime_transcribe(json.load(f))
    if kind == "ime-tidy-result":
        with open(result_path, encoding="utf-8") as f:
            return summarize_ime_tidy(json.load(f))
    if kind == "ime-rerank-stdout":
        return summarize_ime_rerank(stdout)
    raise RuntimeError(f"不认识的汇总方式 {kind}")


def summarize_or_fail(kind: str, result_path: Optional[str], stdout: str) -> dict:
    """summarize，但结果文件没写出来、不是 JSON、缺字段时评测这一步不停：记成这一档没过（硬性条目没过、总分 0），原因写进 detail。
    评测程序用退出码 1 表示「跑完了、硬性没过」的，中途出了别的错也是退出码 1、不写结果文件；原来这里抛 FileNotFoundError /
    KeyError，出版停在「评测没跑完」。上一版开着的格子读不到结果，台账那一步照旧停（unreadable_on_cells）；
    关着的、新任务记没过，照常出版。汇总方式写错（不认识的 kind）照旧停。"""
    try:
        return summarize(kind, result_path, stdout)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as e:
        return {"hard_ok": False, "score": 0, "score_max": 0, "n": 0, "latency": {},
                "detail": {"error": "result_unreadable", "message": f"{type(e).__name__}: {e}"[:300]}}


def keep_recorded_date(summ: dict) -> dict:
    """评测程序没写日期（汇总里 date 是 None）：去掉这一项，证据留评测这一步记的日期，不盖成 null。"""
    return {k: v for k, v in summ.items() if not (k == "date" and v is None)}


def unreadable(d: Optional[dict]) -> bool:
    """这条证据是「读不到评测结果」记的没过（summarize_or_fail）：不是模型答得不好，是评测程序或汇总出了毛病。
    这种记录不当下一版比总分的基线，也不沿用（internal_build.reusable）。"""
    return bool(d) and (d.get("detail") or {}).get("error") == "result_unreadable"


def unreadable_on_cells(cur: dict, prev_led: dict, evals: dict) -> list:
    """[(任务, 档, 原因)]：这一版读不到评测结果、上一版台账里开着（没 hold）的格子。照「失败一遍就关」会悄悄把开着的档关掉、
    照样出版，所以这种格子要停下（ledger_for）：评测程序坏了要修好重跑。上一版关着的、新任务照旧记没过、不挡出版。"""
    out = []
    for (task, _key, _tier), d in sorted(cur.items()):
        if not unreadable(d):
            continue
        holds = evals.get(task, {}).get("held_unsupported") or {}
        for tier in d.get("tiers") or []:
            if ((prev_led.get(task) or {}).get(str(tier)) or {}).get("state") == "on" and str(tier) not in holds:
                out.append((task, str(tier), (d.get("detail") or {}).get("message", "")))
    return out


def engine_of(d: Optional[dict]) -> str:
    """证据评的是哪个引擎，写成一句：螺壳引擎带上钉的提交（"螺壳引擎 0.1.2（2eba5b7）"），oMLX 是 "oMLX 0.7.2"。"""
    v = str((d or {}).get("engine_actual") or (d or {}).get("engine") or "")
    if v.startswith(LUOKE_ENGINE):
        c = str((d or {}).get("engine_commit") or "")
        return f"螺壳引擎 {v[len(LUOKE_ENGINE):]}" + (f"（{c[:7]}）" if c else "")
    return v.replace("omlx-", "oMLX ") or "不明"


def luoke_engine_evidence(d: dict) -> bool:
    return str(d.get("engine_actual") or d.get("engine") or "").startswith(LUOKE_ENGINE)


def engine_switch(prev: Optional[dict], cur: dict) -> str:
    """上一版和这一版这一格评的不是同一种引擎（oMLX ↔ 螺壳引擎）：答 "上一版的 → 这一版的"；同一种（或没有上一版）答空串。
    换了一种引擎照样比总分（很多任务的底线是 0 或没有，不比就挡不住大跌）：降过容差算回退，原因里写明引擎换了，看过报告加 --accept 放行。"""
    if not prev or luoke_engine_evidence(prev) == luoke_engine_evidence(cur):
        return ""
    return f"{engine_of(prev)} → {engine_of(cur)}"


def judge(cur: dict, prev: Optional[dict], spec: dict) -> dict:
    """一条任务×组合的结论：pass / regression（看过报告可放行）/ fail（不能发）。"""
    reasons = []
    verdict = "pass"
    if unreadable(prev):
        prev = None          # 上一版这一格读不到结果：没有可比的总分
    switched = engine_switch(prev, cur)
    if not cur.get("hard_ok"):
        verdict = "fail"
        reasons.append("硬性条目没过" + ("（上次过了，回退）" if prev and prev.get("hard_ok") else ""))
    if unreadable(cur):
        reasons.append(f"读不到评测结果（{(cur.get('detail') or {}).get('message', '')}）")
    floor = spec.get("floor")
    if floor is not None and cur["score"] < floor:
        verdict = "fail"
        reasons.append(f"总分 {cur['score']} 低于底线 {floor}")
    detail = cur.get("detail") or {}
    for k, v in (spec.get("floors") or {}).items():          # 分项底线（detail 里的字段）
        if detail.get(k) is not None and detail[k] < v:
            verdict = "fail"
            reasons.append(f"{k} {detail[k]} 低于底线 {v}")
    for k, v in (spec.get("ceilings") or {}).items():        # 分项上限（例如误收的普通词）
        if detail.get(k) is not None and detail[k] > v:
            verdict = "fail"
            reasons.append(f"{k} {detail[k]} 超过上限 {v}")
    same_set = prev is not None and (prev.get("evalset") or {}).get("sha256") == (cur.get("evalset") or {}).get("sha256")
    if switched:
        reasons.append(f"引擎换了（{switched}）")
    if prev and not same_set and (prev.get("evalset") or cur.get("evalset")):
        reasons.append("题集换过了，总分不和上次比")
    elif prev:
        if not switched and luoke_engine_evidence(cur) and engine_of(prev) != engine_of(cur):
            reasons.append(f"引擎 {engine_of(prev)} → {engine_of(cur)}（同一种引擎，照常比总分）")
        tol = spec.get("tolerance", 0)
        if cur["score"] < prev["score"] - tol:
            if verdict == "pass":
                verdict = "regression"
            reasons.append(f"总分 {cur['score']} 比上次 {prev['score']} 低，超过容差 {tol}" +
                           ("（引擎换了：看过 diff.md 确认是引擎的差别，再加 --accept 放行）" if switched else ""))
        prev_detail = prev.get("detail") or {}
        for k, v in (spec.get("detail_tolerance") or {}).items():   # 分项和上次比（没有绝对底线，掉多了算回退）
            if detail.get(k) is not None and prev_detail.get(k) is not None and detail[k] < prev_detail[k] - v:
                if verdict == "pass":
                    verdict = "regression"
                reasons.append(f"{k} {detail[k]} 比上次 {prev_detail[k]} 低，超过容差 {v}")
        if prev.get("params") != cur.get("params") and verdict == "pass":
            reasons.append("任务参数和上次不同（不算回退，提醒）")
    return {"verdict": verdict, "reasons": reasons}


def passed(d: dict, evals: dict) -> bool:
    """一遍算不算过：硬性条目过，分项底线、上限都满足（judge 不给 fail）。台账只认这一个判定。"""
    return judge(d, None, evals.get(d["task"], {}))["verdict"] != "fail"


def task_tiers(template: dict) -> dict:
    """{任务: [模板里这个任务可能开的档]}：模板写了 tiers 就是那几档，没写就是配方里所有的档。"""
    assign = list((template.get("assignment") or {}).keys())
    return {task: [str(x) for x in (t.get("tiers") if t.get("tiers") is not None else assign)] for task, t in (template.get("tasks") or {}).items()}


def ledger_for(release: str, prev_release: Optional[str], cur: dict, template: dict, evals: dict) -> tuple:
    """(上一版台账, 这一版台账)。规则全在 tools/support.py。"""
    prev = support.previous(prev_release, ROOT)
    bad = unreadable_on_cells(cur, prev, evals)
    if bad:
        die("读不到评测结果、上一版开着的格子（评测程序或汇总坏了，照「失败一遍就关」会悄悄关掉这一档）：" +
            "；".join(f"{task} {tier} GB 档（{why}）" for task, tier, why in bad) + "。修好评测程序后重跑这几格")
    holds = {task: spec.get("held_unsupported") or {} for task, spec in evals.items()}
    runs = support.runs_by_cell(cur, lambda d: passed(d, evals))
    return prev, support.build(release, prev, runs, holds, task_tiers(template))


def diff_report(release: str, prev_release: Optional[str], cur: dict, prev: dict, evals: dict, template: dict) -> tuple:
    """cur / prev：{(任务, 组合键, 档): 汇总}。返回 (markdown, 结论, 台账)。
    哪一档开、哪一档关由台账按规则定（失败一遍就关、连过 3 遍才开），不挡出版，只列出来；
    挡出版的只有：还过着的组合总分比上次低出容差（regression，看过报告加 --accept 放行），和主要任务哪一档都没开（fail）。
    这一版没评的档（本机版只评 128）不比、不算回退。"""
    prev_led, led = ledger_for(release, prev_release, cur, template, evals)
    lines = [f"# 差异报告 {release}" + (f"（对比 {prev_release}）" if prev_release else "（第一个发布，没有可比的）"), "",
             "| 任务 | 模型 | 档 | 本次 | 上次 | 这一遍 | 结论 |", "|---|---|---|---|---|---|---|"]
    worst = "pass"
    rank = {"pass": 0, "regression": 1, "fail": 2}
    switches: set = set()
    for (task, key, tier), c in sorted(cur.items()):
        model = c["model"]
        p = prev.get((task, key, tier)) or next((v for (t, _k, _tier), v in prev.items() if t == task and v["model"] == model and _tier == tier), None)
        if unreadable(p):
            p = None          # 上一版这一格读不到结果：不当基线
        if engine_switch(p, c):
            switches.add(engine_switch(p, c))
        j = judge(c, p, evals.get(task, {}))
        verdict = "regression" if j["verdict"] == "regression" else "pass"     # 没过（fail）的由台账关掉这一档，不挡出版
        worst = max(worst, verdict, key=lambda v: rank[v])
        if c.get("known_issues"):
            j["reasons"] = j.get("reasons", []) + ["已知问题例外：" + "、".join(k["tag"] for k in c["known_issues"])]
        mark = {"pass": "过" if j["verdict"] != "fail" else "没过", "regression": "回退"}[verdict]
        lines.append(f"| {task} | {model} | {', '.join(c['tiers'])} | {c['score']}/{c['score_max']} | "
                     f"{(str(p['score']) + '/' + str(p['score_max'])) if p else '—'} | {mark} | {'；'.join(j['reasons'])} |")
    if switches:
        lines[1:1] = ["", f"引擎换了（{'；'.join(sorted(switches))}）：这些格子的总分照样和上一版比，降过容差算回退，"
                          "看过报告确认是引擎的差别再加 --accept 放行；硬性条目、底线和支持台账照常判。"]
    lines += ["", "## 支持台账（哪一档开着）", "", "| 任务 | 档 | 上一版 | 这一版 | 理由 |", "|---|---|---|---|---|"]
    for task in sorted(led):
        for tier in sorted(led[task], key=int):
            c = led[task][tier]
            was = ((prev_led.get(task) or {}).get(tier) or {}).get("state", "—")
            lines.append(f"| {task} | {tier} | {was} | {c['state']}{' ←' if was not in ('—', c['state']) else ''} | {c['why']} |")
    for task, t in (template.get("tasks") or {}).items():
        if t.get("main") and not support.on_tiers(led, task):
            worst = "fail"
            lines.append(f"\n主要任务 {task} 哪一档都没开。")
    lines += ["", {"pass": "**结论：放行。**", "regression": "**结论：有总分回退，看过报告后用 --accept 放行。**",
                   "fail": "**结论：不能发（主要任务哪一档都没开）。**"}[worst]]
    return "\n".join(lines) + "\n", worst, led


# ---- 评测 ----------------------------------------------------------------------------------------------------

def load_evals() -> dict:
    with open(EVALS, encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if not k.startswith("_")}


def read_version(repo: str, spec: dict) -> str:
    if "manifest" in spec:
        with open(os.path.join(repo, spec["manifest"]), encoding="utf-8") as f:
            return json.load(f)["version"]
    with open(os.path.join(repo, spec["file"]), encoding="utf-8") as f:
        m = re.search(spec["regex"], f.read())
    if not m:
        raise RuntimeError(f"{repo}: 读不到版本")
    return m.group(1)


def repo_commit(repo: str) -> Optional[str]:
    """配件仓库的提交号：git 检出直接问 git；实验室机器上的 rsync 副本看 .luoke-commit（同步时写的，不进对方仓库）。"""
    marker = os.path.join(repo, ".luoke-commit")
    if os.path.exists(marker):
        with open(marker, encoding="utf-8") as f:
            return f.read().strip() or None
    r = subprocess.run(["git", "-C", repo, "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or None


def machine_summary() -> dict:
    chip = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
    ver = subprocess.run(["/usr/bin/sw_vers", "-productVersion"], capture_output=True, text=True).stdout.strip()
    return {"chip": chip, "mem_gb": round(machine.mem_gb()), "macos": ver}


def model_sources(recipe: Recipe, model_source: str) -> dict:
    """配方里每个模型在 --model-source 下的目录（先找 source，再找 dir）；找不到的不列。"""
    out = {}
    for name, m in recipe.models.items():
        src = next((os.path.join(model_source, c) for c in (m.get("source"), m.get("dir")) if c and os.path.isdir(os.path.join(model_source, c))), None)
        if src:
            out[name] = src
    return out


def check_model_dirs(srcs: dict, what: str) -> dict:
    """核对模型目录（tools/model_files.py），有问题的一次列全再停。返回各目录核对时读过的 JSON 的摘要（model_files.drift 用）。"""
    bad, digests = {}, {}
    for name, src in srcs.items():
        bad[name], digests[name] = model_files.inspect(src)
    if any(bad.values()):
        die(f"这些模型目录不能{what}：\n" + "\n".join(f"  {name}（{srcs[name]}）：\n    " + "\n    ".join(b) for name, b in bad.items() if b) +
            "\n模型目录只收 tools/model_files.py 名单里的文件：多出来的先删掉；确实要带的，在名单里加上并写明来由")
    return digests


class LabHub:
    """评测用的实验室实例：自己的环境目录、自己的 socket，只停自己起的进程。"""

    def __init__(self, paths: Paths, recipe_path: str, recipe: Recipe, tier: str, model_source: str, engine_bin: str = ""):
        self.recipe_path, self.recipe, self.tier, self.model_source = recipe_path, recipe, tier, model_source
        self.engine_bin = engine_bin      # 螺壳引擎的配方：这一版编好的 luoke-engine（eval_engine）；oMLX 的是空串，照配方 engine.app 起
        self.env = os.path.join(paths.out, "lab", tier)
        self.models = os.path.join(self.env, "models")
        sock = os.path.join(self.env, "run", "hub.sock")
        if len(sock.encode("utf-8")) > 100:      # AF_UNIX 限 104 字节：退到 /tmp 下的短名字（发布号取哈希）
            sock = f"/tmp/luoke-rel-{sha256_text(paths.release)[:8]}-{tier}.sock"
        self.sock = sock
        self.proc: Optional[subprocess.Popen] = None
        self.log_path = os.path.join(self.env, "hub.log")
        self.hub_log = os.path.join(self.env, "logs", "hub.log")     # 主控自己的日志（请求、模型加载）
        self.ready: dict = {}         # 这次起来用了多久（timing_since）

    def _link_models(self) -> None:
        os.makedirs(self.models, exist_ok=True)
        for name, src in model_sources(self.recipe, self.model_source).items():
            dst = os.path.join(self.models, self.recipe.models[name]["dir"])
            if os.path.islink(dst) or os.path.exists(dst):
                os.remove(dst) if os.path.islink(dst) else shutil.rmtree(dst)
            os.symlink(src, dst)

    def start(self) -> dict:
        t0, pos = time.time(), log_size(self.hub_log)
        os.makedirs(os.path.join(self.env, "run"), exist_ok=True)
        self._link_models()
        if os.path.exists(self.sock):
            os.remove(self.sock)      # 自己环境目录里的旧 socket
        cmd = [PY, "-B", "-m", "luoke_core", "serve", "--lab", "--tier", self.tier, "--recipe", self.recipe_path,
               "--model-dir", self.models, "--env", self.env, "--socket", self.sock]
        if self.engine_bin:
            # 主控只在配方要的正是 luoke-engine-<这个版本> 时用它（Hub.bundled_engine），跟装好的螺壳.app 起引擎一样
            cmd += ["--bundled-engine", self.engine_bin, "--bundled-engine-version", bundled_engine_version(self.recipe)]
        log = open(self.log_path, "ab")
        self.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                     env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.path.expanduser("~")})
        say(f"实验室实例（{self.tier} GB 档）启动中：{self.sock}")
        deadline = time.time() + 1200
        while time.time() < deadline:
            if self.proc.poll() is not None:
                die(f"实验室实例起不来（退出码 {self.proc.returncode}），看 {self.log_path}")
            if os.path.exists(self.sock):
                try:
                    st = HubClient(f"luoke-core/{HUB_VERSION}", self.sock).status()
                    smoke = st.get("smoke") or {}
                    if st.get("phase") == "running" and smoke.get("ok"):
                        # 评测用全速功耗档：均衡档的"后台跑多久歇多久"是给用户的舒适度规则，评测程序连发 background 请求会撞上 busy
                        HubClient(f"luoke-core/{HUB_VERSION}", self.sock).settings({"power_mode": "full", "background_on_battery": True})
                        self.ready = timing_since(t0, self.hub_log, pos)
                        return st
                    if st.get("phase") == "running" and smoke.get("ok") is False and not smoke.get("deferred"):
                        self.stop()
                        die(f"冒烟检查没过：{smoke.get('error')}（看 {self.log_path}）")
                except (HubError, OSError):
                    pass
            time.sleep(2)
        self.stop()
        die(f"等了 20 分钟主控还没就绪（内存被别的引擎占着、冒烟检查推迟？看 {self.log_path}）")

    def stop(self) -> None:
        p = self.proc
        if not p or p.poll() is not None:
            return
        p.terminate()
        try:
            p.wait(60)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(10)


GPU_LOCK_FOR = "8h"     # 到点锁就悄悄失效，所以往大里写（17 项、每格最长 1 小时）；正常是评测进程退出时锁就失效，写大了没有代价


def gpu_lock_tool() -> str:
    """实验室配置里的 GPU 锁工具（展开 ~）；没写就是空。"""
    return os.path.expanduser(lab_config.load().get("gpu_lock") or "")


def take_gpu_lock(what: str) -> dict:
    """替这个进程拿本机共用的 GPU 锁，不等（出版优先）。答 {"state": off | held | contended | error, ...}：
    off = 实验室配置里没有 gpu_lock 或工具不在（开发机、CI、别的档的测试机）；contended = 被别人拿着，照评，holder 是持有者。
    锁绑这个进程的 pid，评完进程退出就失效；不调 release（它只核账户不核 pid，同账户的别的进程拿的锁也会被放掉）。
    锁工具出什么错都不挡出版。"""
    try:
        tool = gpu_lock_tool()
        if not tool:
            say("GPU 锁：实验室配置里没有 gpu_lock，不拿")
            return {"state": "off"}
        if not (os.path.isfile(tool) and os.access(tool, os.X_OK)):
            say(f"GPU 锁：{tool} 不在，不拿")
            return {"state": "off"}
        r = subprocess.run([tool, "acquire", "--pid", str(os.getpid()), "--what", what, "--for", GPU_LOCK_FOR],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        if r.returncode == 0:
            say(f"GPU 锁：拿到了（{GPU_LOCK_FOR}，评完这个进程退出就失效）")
            return {"state": "held"}
        if r.returncode == 1:       # 被别人拿着：工具在 stderr 写持有者；没写就问一次 status
            holder = ((r.stderr or "").strip().splitlines() or [""])[-1]
            if not holder:
                st = subprocess.run([tool, "status"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
                holder = ((st.stdout or "").strip().splitlines() or ["?"])[0]
            holder = holder[:300]
            say(f"GPU 锁在别人手里（{holder}）：出版优先、照评；这段评测的用时数字不能和别的版比")
            return {"state": "contended", "holder": holder}
        err = ((r.stderr or "").strip().splitlines() or [f"退出码 {r.returncode}"])[-1][:300]
        say(f"GPU 锁：工具出错（退出码 {r.returncode}：{err}），照评")
        return {"state": "error", "error": err}
    except Exception as e:  # noqa: BLE001  锁出什么错都不挡出版
        say(f"GPU 锁：没拿成（{type(e).__name__}: {str(e)[:200]}），照评")
        return {"state": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"}


def check_gpu_lock() -> Optional[dict]:
    """评完时看一眼锁还是不是这个进程的（拿到时才看）：中途到点失效或被人拿走，答 {"state": "lost", "holder": status 那一行}，
    评测期间有一段别人可能在用 GPU，跟开评时被拿着一样记成用时不可比。还是自己的、看不了（工具出错）答 None，不挡出版。"""
    try:
        r = subprocess.run([gpu_lock_tool(), "status"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        now = ((r.stdout or "").strip().splitlines() or [""])[0][:300]
        if r.returncode != 0 or not now:
            say(f"GPU 锁：评完时看不了（退出码 {r.returncode}），不管")
            return None
        if now.startswith(f"held by {getpass.getuser()} (pid {os.getpid()})"):
            return None
        say(f"GPU 锁：评完时已经不是自己的了（{now}）：这段评测的用时数字不能和别的版比")
        return {"state": "lost", "holder": now}
    except Exception as e:  # noqa: BLE001  锁出什么错都不挡出版
        say(f"GPU 锁：评完时看不了（{type(e).__name__}: {str(e)[:200]}），不管")
        return None


def eval_engine(a, paths: Paths, recipe: Recipe) -> tuple:
    """配方的引擎是螺壳引擎时评测用的 luoke-engine。给了 --engine-bin 就用它（出版流水线：这一版编好、要打进主控的那份，
    别的档的评测机上是拷过去的同一份）；没给、给了 --repo luoke-engine=<冻结的源码> 就在这里现编（prepare_bundled_engine，
    build 阶段接着用这一份）。旁边的 built.json 要说它是按配方钉的提交、这个版本编的，哈希对得上，--version 也要是配方的版本：
    不然证据说不清评的是哪个引擎。返回 (程序路径, 证据的 engine_actual "luoke-engine-<版本>", 钉的提交, built.json 记的程序 sha256)。"""
    version, commit = bundled_engine_version(recipe), bundled_engine_commit(recipe)
    exe = getattr(a, "engine_bin", "") or ""
    if not exe:
        src = (getattr(a, "repo_override", None) or {}).get("luoke-engine", "")
        if not src:
            die(f"配方的引擎是螺壳引擎 {version}：评测要这一版编好的引擎（--engine-bin），"
                f"或者用 --repo luoke-engine=<冻结在 {commit[:7]} 的引擎源码> 在这里现编")
        exe = os.path.join(prepare_bundled_engine(src, version, commit, paths.out), "luoke-engine")
    exe = os.path.abspath(os.path.expanduser(exe))
    why = built_engine_problem(exe, version, commit)
    if why:
        die(f"评测要跑的螺壳引擎不对（{exe}）：{why}")
    sha = built_engine_sha256(exe)
    say(f"评测用螺壳引擎 {version} @ {commit[:7]}（sha256 {sha[:12]}…）：{exe}")
    return exe, LUOKE_ENGINE + version, commit, sha


def stage_eval(a, paths: Paths, recipe: Recipe) -> None:
    # 评测要把这些目录链进实验室实例、让引擎和工作进程加载：先核对，目录里要跑的代码不能先在出版机器上跑了
    check_model_dirs(model_sources(recipe, a.model_source), "拿来评测")
    evals = load_evals()
    tasks = [t.strip() for t in a.tasks.split(",")] if a.tasks else list(evals)
    unknown = [t for t in tasks if t not in evals]
    if unknown:
        die(f"评测表里没有：{', '.join(unknown)}（tools/release_evals.json）")
    tiers = [t.strip() for t in a.tiers.split(",")]
    plan = plan_combos(recipe, tiers, tasks)
    os.makedirs(paths.raw, exist_ok=True)
    by_tier: dict = {}
    for c in plan.values():
        by_tier.setdefault(run_tier(c["tiers"]), []).append(c)
    say(f"要评 {len(plan)} 个组合：" + "；".join(f"{c['task']} × {c['model']}（{'/'.join(c['tiers'])} GB 档）" for c in plan.values()))
    mach = machine_summary()
    engine_bin, engine_commit, engine_sha = "", "", ""
    if bundled_engine_version(recipe):
        engine_bin, engine_actual, engine_commit, engine_sha = eval_engine(a, paths, recipe)
    else:
        if getattr(a, "engine_bin", ""):
            die("给了 --engine-bin，但配方的引擎不是螺壳引擎（luoke-engine-<版本>）：评测不用它")
        # 评测跑在哪个引擎上：配方 engine.app 的实际版本必须等于配方写的版本（审查 2026-10-17：负责人把自己的 oMLX 升了，评测跑 0.7.1、记录写 0.7.0）
        want_eng = str(recipe.engine.get("version") or "")
        try:
            with open(os.path.join(recipe.engine.get("app") or "", "Contents", "Info.plist"), "rb") as f:
                engine_actual = "omlx-" + str(plistlib.load(f).get("CFBundleShortVersionString"))
        except OSError:
            die(f"配方的引擎 {recipe.engine.get('app')} 不在")
        if engine_actual != want_eng:
            die(f"评测要跑的引擎是 {engine_actual}，配方写的是 {want_eng}：对不上就不评")
    lock = take_gpu_lock(f"luoke release eval {paths.release} ({'/'.join(sorted(by_tier, key=int))} GB)")
    if lock["state"] != "off":
        for tier in by_tier:        # 报告按档读：每一档都记一条
            note_timing(paths.evidence, tier, dict(lock, kind="gpu_lock", t=time.time()))
    for tier in sorted(by_tier, key=int):
        hub = LabHub(paths, a.template, recipe, tier, a.model_source, **({"engine_bin": engine_bin} if engine_bin else {}))
        st = hub.start()
        note_timing(paths.evidence, tier, dict(hub.ready, kind="hub", base=st.get("base")))
        try:
            for c in by_tier[tier]:
                spec = evals[c["task"]]
                repo = os.path.normpath(a.repo_override.get(spec["accessory"]) or os.path.join(ROOT, spec["repo"]))   # --repo 指定的冻结副本优先
                subs = {"hub": hub.sock, "label": f"release-{paths.release}-{tier}", "repo": repo, "ime_corpus": a.ime_corpus, "raw": paths.raw,
                        "core": ROOT}      # 评测程序在主控这边的（嵌入的 tools/embed_parity.py，参考向量在配件仓库里）
                for req in spec.get("requires", []):
                    if not subs.get(req) or not os.path.exists(subs[req]):
                        die(f"{c['task']} 需要 {req}（给 --{req.replace('_', '-')}）")
                cmd = [x.format(**subs) for x in spec["command"]]
                ver_before, commit_before = read_version(repo, spec["version"]), repo_commit(repo)   # 评的是哪一版：开跑前记下
                say(f"评 {c['task']}（{c['model']}，{tier} GB 档；{spec['accessory']} {ver_before} {str(commit_before)[:7]}）：{' '.join(cmd)}")
                pos, started = log_size(hub.hub_log), time.time()
                r = run_watched(cmd, repo, {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.path.expanduser("~")},
                                c["task"], (recipe.task(c["task"]) or {}).get("kind", "generate"), hub.hub_log)
                timing = timing_since(started, hub.hub_log, pos)
                note_timing(paths.evidence, tier, dict(timing, kind="cell", task=c["task"], exit=r.returncode, stalled=r.stalled))
                if (read_version(repo, spec["version"]), repo_commit(repo)) != (ver_before, commit_before):   # 跑的过程中配件仓库动了：证据说不清评的是哪一版
                    die(f"{c['task']} 评测期间 {repo} 从 {ver_before} {str(commit_before)[:7]} 变成了 "
                        f"{read_version(repo, spec['version'])} {str(repo_commit(repo))[:7]}（2026-10-15 遇到过：评到一半仓库升版）；等它稳定后重跑")
                tail = (r.stdout or "")[-2000:]
                print(tail, flush=True)
                refused = None
                if r.returncode == NOT_EVALUATED_EXIT and NOT_EVALUATED_EXIT not in (spec.get("ok_exit_codes") or [0]) and not r.stalled:
                    # 评测程序自己判"没评成"（10-22 定，luoke-ime 的 bench.py / eval_predict.py 起：主控拒了打分、一直没就绪）：
                    # 这一格这一版不写证据，台账沿用上一版的开关，整版照出；记进 not-evaluated.json，发布说明和流程报告照实写
                    why = ((r.stderr or "").strip().splitlines() or ["没评成"])[-1][:300]
                    say(f"{c['task']}：没评成，这一格这一版不写结果、台账沿用上一版（{why}）")
                    note_not_evaluated(paths.evidence, c["task"], tier, why)
                    continue
                if r.stalled:
                    say(f"{c['task']}：{EVAL_STALL_SECS // 60} 分钟没有进展（{r.stalled}），停掉评测程序，这一档记为没过")
                    refused = re.match(r"(.*)", f"{r.stalled}：{EVAL_STALL_SECS // 60} 分钟没有一条成功的请求")
                elif r.returncode not in (spec.get("ok_exit_codes") or [0]):    # 有的评测程序用退出码 2 表示"跑完了但硬性没过"
                    print(r.stderr[-2000:], file=sys.stderr)
                    refused = MEMORY_REFUSAL.search((r.stderr or "")[-4000:] + (r.stdout or "")[-2000:])
                    if not refused:
                        die(f"{c['task']} 的评测程序退出码 {r.returncode}")
                result_path = spec["result"].format(**subs) if spec.get("result") and not refused else None
                if result_path and not os.path.isabs(result_path):
                    result_path = os.path.join(repo, result_path)
                if refused:
                    # 这一档放不下（internal-1018：16 GB 档 topics 被 oMLX 的预填内存闸挡了）：记成这一档没过，不让整版停下
                    summ = {"hard_ok": False, "score": 0.0, "score_max": 100.0, "n": 0, "latency": {},
                            "detail": {"error": r.stalled or "engine_refused_memory", "message": refused.group(0)[:200]}}
                    if not r.stalled:
                        say(f"{c['task']}：这一档内存放不下（引擎拒绝），记为没过")
                else:
                    summ = summarize_or_fail(spec["summary"], result_path, r.stdout or "")
                    if (summ.get("detail") or {}).get("error") == "result_unreadable":
                        say(f"{c['task']}：读不到评测结果（{summ['detail']['message']}），这一档记为没过")
                    else:
                        apply_known_issues(summ, spec, tier, result_path)
                summ = keep_recorded_date(summ)
                evalset = spec["evalset"].format(**subs)
                evalset_path = evalset if os.path.isabs(evalset) else os.path.join(repo, evalset)
                rec = {"release": paths.release, "task": c["task"], "accessory": spec["accessory"],
                       "accessory_version": ver_before, "accessory_commit": commit_before,
                       # 沿用证据要比的东西（审查 2026-10-17）：主控代码、实际跑的引擎、评测表这一条、语料、依赖的配件
                       "hub_commit": repo_commit(ROOT), "engine_actual": engine_actual,
                       "eval_spec_sha256": sha256_text(json.dumps(spec, sort_keys=True, ensure_ascii=False)),
                       "corpus_sha256": download.sha256_file(a.ime_corpus) if "ime_corpus" in (spec.get("requires") or []) else None,
                       "dep_commits": {dep: repo_commit(os.path.normpath(a.repo_override.get(dep) or os.path.join(ROOT, "..", dep)))
                                       for dep in spec.get("depends") or []},
                       "combo": {"key": c["key"], "model": c["model"], "base": c["base"], "tiers": c["tiers"], "params": c["params"]},
                       "tier_run": tier, "hub_version": HUB_VERSION, "recipe_template": recipe.version,
                       "engine": recipe.engine.get("version"), **({"engine_commit": engine_commit} if engine_commit else {}),
                       **({"engine_sha256": engine_sha} if engine_sha else {}),     # 评的是哪一份程序：build 阶段核打进去的是不是它
                       "base_loaded": st.get("base"),
                       "date": time.strftime("%Y-%m-%d"), "machine": mach, "hard": spec.get("hard"),
                       "evalset": {"path": os.path.relpath(evalset_path, repo) if evalset_path.startswith(repo) else os.path.basename(evalset_path),
                                   "sha256": summ.pop("evalset_sha256", None) or download.sha256_file(evalset_path)},   # 评测程序自己算的题集哈希优先
                       "command": cmd, "timing": timing, **summ}
                if result_path and os.path.exists(result_path):
                    raw_name = f"{c['task']}.{c['key'].replace(':', '.')}.json"
                    raw_path = os.path.join(paths.raw, raw_name)
                    rec["result_sha256"] = download.sha256_file(result_path)
                    if os.path.abspath(result_path).startswith(os.path.abspath(paths.raw)):
                        os.replace(result_path, raw_path)      # 评测程序经 --out / --result 直接写在我们这边（配件工作区不留东西）
                    else:
                        shutil.copyfile(result_path, raw_path)
                        if not a.keep_accessory_results:
                            os.remove(result_path)      # 老式的评测程序写在配件仓库里：拷走后删掉
                    rec["raw"] = os.path.join("raw", raw_name)
                out = os.path.join(paths.evidence, f"{c['task']}.{c['key'].replace(':', '.')}.{tier}.json")   # 带档：几台机器各评一档时合并不撞名
                with open(out, "w", encoding="utf-8") as f:
                    json.dump(rec, f, ensure_ascii=False, indent=1)
                say(f"{c['task']}：{rec['score']}/{rec['score_max']}，硬性条目{'过' if rec['hard_ok'] else '没过'} → {os.path.relpath(out, ROOT)}")
        finally:
            hub.stop()
    lost = check_gpu_lock() if lock["state"] == "held" else None
    if lost:
        for tier in by_tier:
            note_timing(paths.evidence, tier, dict(lost, kind="gpu_lock", t=time.time()))
    if lock["state"] == "contended":     # 再说一遍：内部版的构建日志只留评测输出的末尾（复测的证据目录评完就删，只有日志里有）
        say(f"评测期间 GPU 锁在别人手里（{lock['holder']}）：这次的用时数字不能和别的版比")


# ---- 差异报告、配方 -----------------------------------------------------------------------------------------

NOT_EVALUATED_EXIT = 3     # 评测程序的约定（luoke-ime 10-22）：3 = 没评成（不是没过），stderr 最后一行写原因


def note_not_evaluated(evidence_dir: str, task: str, tier: str, why: str) -> None:
    """记一格"没评成"：evidence/not-evaluated-<档>.jsonl（.jsonl：load_evidence 不当证据读；放在 evidence 里，远端评的跟着拿回来）。"""
    with open(os.path.join(evidence_dir, f"not-evaluated-{tier}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"task": task, "tier": str(tier), "why": why, "at": time.time()}, ensure_ascii=False) + "\n")


def load_not_evaluated(rec_dir: str) -> dict:
    """{(任务, 档): 原因}：这一版没评成的格子（同一格记过几次取最后一次；后来又评成了的不算）。"""
    out = {}
    for p in sorted(glob.glob(os.path.join(rec_dir, "evidence", "not-evaluated-*.jsonl"))):
        for line in open(p, encoding="utf-8"):
            try:
                x = json.loads(line)
            except ValueError:
                continue
            out[(x["task"], str(x["tier"]))] = x.get("why", "")
    done = {(d["task"], str(d.get("tier_run"))) for d in load_evidence(rec_dir).values()}
    return {k: v for k, v in out.items() if k not in done}


def load_evidence(rec_dir: str) -> dict:
    """{(任务, 组合键, 评测时的档): 汇总}。同一任务、同一模型在不同档参数不同（分拣的 max_chars）或在不同机器上各评过一次
    （几台机器各跑一档再合并）都是不同的记录；以前按（任务, 模型）去重会互相覆盖（2026-10-15 合并三档时发现）。"""
    out = {}
    for p in sorted(glob.glob(os.path.join(rec_dir, "evidence", "*.json"))):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        d["_file"] = p
        d["tiers"] = d["combo"]["tiers"]
        d["params"] = d["combo"]["params"]
        d["model"] = d["combo"]["model"]
        out[(d["task"], d["combo"]["key"], str(d.get("tier_run") or run_tier(d["tiers"])))] = d
    return out


def published(rec: str) -> bool:
    try:
        with open(os.path.join(rec, "steps.json"), encoding="utf-8") as f:
            return "publish" in json.load(f)
    except (OSError, ValueError, TypeError):
        return False


def evaluated(rec: str) -> bool:
    """这一版真评过吗：--no-eval 出的版（pins.json 的 eval_mode 是 none）只拷了上一版的证据，不算"""
    try:
        with open(os.path.join(rec, "pins.json"), encoding="utf-8") as f:
            return json.load(f).get("eval_mode") != "none"
    except (OSError, ValueError, AttributeError):
        return True


def previous_release(current: str, explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    # 只在正式出过的版本里挑（beta*、internal-MMDD[-n]），不挑 test-*、试跑这类（审查 2026-10-17：按字母序会挑到空证据的 test-*，回退闸门等于没开）
    pat = re.compile(r"^(beta\d+(\.\d+)?|internal-\d{4}(-\d+)?)$")
    root = os.path.join(ROOT, "releases")
    # 只挑真发出去了的（steps.json 记了 publish）：没出成的那版只有半截证据、没有台账，拿它比，台账从头算、证据也缺
    # （10-26：internal-1026-2 两次没出成，新开的 1026-5 按证据时间会挑到它）；--no-eval 出的版也跳过，往前找真评过的
    names = [n for n in os.listdir(root) if n != current and pat.match(n) and os.path.isdir(os.path.join(root, n, "evidence"))
             and published(os.path.join(root, n)) and evaluated(os.path.join(root, n))] if os.path.isdir(root) else []
    names.sort(key=lambda n: os.path.getmtime(os.path.join(root, n, "evidence")))
    return names[-1] if names else None


def stage_diff(a, paths: Paths) -> None:
    cur = load_evidence(paths.rec)
    if not cur:
        die(f"{paths.evidence} 里没有汇总，先跑 eval")
    prev_name = previous_release(paths.release, a.prev)
    prev = load_evidence(os.path.join(ROOT, "releases", prev_name)) if prev_name else {}
    with open(a.template, encoding="utf-8") as f:
        template = json.load(f)
    md, verdict, led = diff_report(paths.release, prev_name, cur, prev, load_evals(), template)
    support.save(paths.rec, led)
    with open(paths.diff, "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    say(f"差异报告：{os.path.relpath(paths.diff, ROOT)}")
    if verdict == "fail":
        die("不能发：主要任务哪一档都没开。", 2)
    if verdict == "regression" and not a.accept:
        die("有总分回退：看过报告后加 --accept 再跑后面的阶段。", 2)


def bundled_verified(repo_override: dict) -> dict:
    """打进主控的 agent 核心（luoke-core#68，--repo luoke-agent=<钉住的提交的检出>）没有评测的任务，评测证据里不会有它；
    照那份 luoke_agent/__init__.py 的版本号写进已验证版本。主控不核配件版本以后（62f5427）只看 verified 里有没有这个名字，
    agent 没有任务，靠的就是这一条：没有它，主控答「螺壳不认得 luoke-agent」，窗口里看不到任何应用。没给 --repo luoke-agent=… 就不写（这一版不带 agent）。"""
    src = repo_override.get("luoke-agent")
    if not src:
        return {}
    path = os.path.join(src, "luoke_agent", "__init__.py")
    try:
        with open(path, encoding="utf-8") as f:
            m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', f.read(), re.M)
    except OSError:
        m = None
    if not m:
        die(f"要打进主控的 agent 核心读不到版本号：{path}")
    return {"luoke-agent": {"versions": [m.group(1)]}}


def bundled_unverified(src: str, verified: dict) -> Optional[str]:
    """收进本体的应用版本这一版没有评测证据时答那个版本。它有评测的任务，版本由评测证据写进配方，
    不像 agent 核心那样照源码补，补了就绕过了评测。清单在 Resources（螺壳搜索）或 packaging（螺壳邮件助手、扫描）。"""
    m = bundled_manifest(src)
    versions = (verified.get(m["accessory"]) or {}).get("versions", [])
    return None if m["version"] in versions or "*" in versions else m["version"]


def bundled_manifest(src: str) -> dict:
    """收进本体的应用的配件清单：Resources（螺壳搜索）或 packaging（螺壳邮件助手、扫描）。"""
    path = os.path.join(src, "Resources", "luoke-accessory.json")
    for other in (os.path.join(src, "packaging", "accessory.json"), os.path.join(src, "packaging", "luoke-accessory.json")):
        if not os.path.exists(path):
            path = other
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def unverified_effect(src: str, verified: dict) -> str:
    """打进来的这一版没有评测证据时，它在这一版实际怎样。和 close_unevaluated_tasks 同一个判断，分两种：
    verified 里这个配件一个版本都没有：任务在配方里全关了，搜索只能按字词搜；
    有别的版本的证据、打进来的这一版没有：任务照台账开着，用的是没评测过的版本。"""
    acc = bundled_manifest(src)["accessory"]
    if (verified.get(acc) or {}).get("versions"):
        return "任务照台账开着，但这一版没评测过"
    return "它的任务这一版哪一档都不开" + ("，只能按字词搜" if acc == "luoke-search" else "")


def evidence_gate(tag: str, what: str, bad: str, evals: str) -> None:
    """打进主控的应用这一版没有评测证据。主控不核配件版本以后（62f5427），这一版实际怎样分两种（unverified_effect）：
    verified 里这个配件一个版本都没有，close_unevaluated_tasks 把它的任务全关了，它的任务这一版哪一档都不开（搜索只能按字词搜）；
    有别的版本的证据、打进来的这一版没有，任务照台账开着，但这一版没评测过。
    这里是它唯一的质量关：内部版、本机版照出（internal_build.py 写进流程报告，11-05 定：不为这个挡住内部版），RC、正式版停。"""
    why = f"要打进主控的{what} {bad} 这一版没有评测证据"
    if not tag.startswith(("internal-", "local-")):
        die(f"{why}：RC、正式版不发没评测过的版本。这一版的评测要跑 {evals}")
    say(f"{why}；内部版照出")


def check_scan_evidence(tag: str, src: str, verified: dict) -> None:
    """要打进主控的螺壳扫描版本没有评测证据（#102 审查：和搜索一样）。在配方这一步停，不等打包。"""
    bad = bundled_unverified(src, verified)
    if bad:
        evidence_gate(tag, "螺壳扫描", bad, "luoke-scan 的任务")


def check_bundled_evidence(tag: str, src: str, verified: dict) -> None:
    """要打进主控的螺壳搜索版本没有评测证据（这一格关着挪到发布后，或者没评成）。在这里停，不等打包：打包失败会被当成主窗口编不过"""
    bad = bundled_unverified(src, verified)
    if bad:
        evidence_gate(tag, "螺壳搜索", bad, "luoke-search.embed")


def check_mail_evidence(tag: str, src: str, verified: dict) -> None:
    """要打进主控的螺壳邮件助手版本没有评测证据。原来内部版也停（主控全拒它的任务），主控不核版本以后和搜索一样"""
    bad = bundled_unverified(src, verified)
    if bad:
        evidence_gate(tag, "螺壳邮件助手", bad, "luoke-mail 的任务")


def close_unevaluated_tasks(r: dict, verified: dict) -> list:
    """这一版一条评测证据都没有的配件，它的任务哪一档都不开；改了的任务名列表。
    原来主控的 task_open 要「配件在 verified 里有版本」，主控不核版本以后（62f5427）只看 tiers，这一道挪到配方里：
    台账里这一版没评的格子沿用上一版，配件整个没评时不能让它照旧开着。agent 核心照源码补进 verified（bundled_verified），不受影响。"""
    closed = []
    for task, t in (r.get("tasks") or {}).items():
        acc = t.get("accessory")
        if not acc or (verified.get(acc) or {}).get("versions"):
            continue
        if t.get("tiers") != []:
            closed.append(task)
        t["tiers"] = []
        t["_tiers"] = f"{acc} 这一版没有评测证据：哪一档都不开"
    return closed


def evidence_conclusion(d: dict) -> str:
    """配方里一条证据的结论。--no-eval 改记了钉住版本的（evaluated_version）照实写没评过"""
    return (f"{d['accessory']} {d['accessory_version']} 的 {d['task']} 在 {d['model']}（{'/'.join(d['tiers'])} GB 档）上 "
            f"{d['score']}/{d['score_max']}，硬性条目{'过' if d['hard_ok'] else '没过'}"
            + (f"（已知问题例外：{'、'.join(k['tag'] for k in d['known_issues'])}）" if d.get("known_issues") else "")
            + (f"（未评测，沿用 {d['evaluated_version']} 的结果）" if d.get("evaluated_version") else "")
            + f"（{d['machine'].get('chip', '')}，{d['date']}）")


def apply_ledger(r: dict, led: dict) -> list:
    """配方里任务的 tiers 照支持台账写；台账里没有的任务（新加的任务碰上 --no-eval：台账是从上一版整版拷来的）
    哪一档都不开，不照模板里写的档开着。返回这样关掉的任务名（模板里本来就一档不开的不算）。"""
    missing = []
    for task, t in (r.get("tasks") or {}).items():
        if task in led:
            t["tiers"] = support.on_tiers(led, task)
            t["_tiers"] = "支持台账：" + "；".join(f"{tier} GB {c['state']}（{c['why']}）" for tier, c in sorted(led[task].items(), key=lambda kv: int(kv[0])))
            continue
        if t.get("tiers") != []:
            missing.append(task)
        t["tiers"] = []
        t["_tiers"] = "支持台账里没有这个任务（没评过）：哪一档都不开"
    return missing


def stage_recipe(a, paths: Paths) -> None:
    with open(a.template, encoding="utf-8") as f:
        r = json.load(f)
    cur = load_evidence(paths.rec)
    if not cur:
        die("没有汇总，先跑 eval")
    r["recipe_version"] = paths.release
    r["release"] = paths.release
    verified = {"luoke-core": {"versions": [HUB_VERSION]}}
    evidence = []
    for (task, _key, _tier), d in sorted(cur.items()):
        model = d["model"]
        v = verified.setdefault(d["accessory"], {"versions": [], "tasks": {}})
        if d["accessory_version"] not in v["versions"]:
            v["versions"].append(d["accessory_version"])
        ev_sha = download.sha256_file(d["_file"])
        v["tasks"].setdefault(task, []).append({"model": model, "tiers": d["tiers"], "accessory_version": d["accessory_version"],
                                                "score": d["score"], "score_max": d["score_max"], "hard_ok": d["hard_ok"], "evidence": ev_sha})
        evidence.append({"accessory": d["accessory"], "version": d["accessory_version"], "task": task, "model": model, "tiers": d["tiers"],
                         "conclusion": evidence_conclusion(d),
                         **({"known_issues": d["known_issues"]} if d.get("known_issues") else {}),
                         "evalset_sha256": d["evalset"]["sha256"], "evidence_sha256": ev_sha, "machine": d["machine"], "date": d["date"]})
    for acc, v in bundled_verified(a.repo_override).items():
        have = verified.setdefault(acc, {"versions": []})["versions"]
        have.extend(x for x in v["versions"] if x not in have)
    search_src = a.repo_override.get("luoke-search")
    if search_src:
        check_bundled_evidence(paths.release, search_src, verified)
    scan_src = a.repo_override.get("luoke-scan")
    if scan_src:
        check_scan_evidence(paths.release, scan_src, verified)
    mail_src = a.repo_override.get("luoke-mail")
    if mail_src:
        check_mail_evidence(paths.release, mail_src, verified)
    r["verified"] = verified
    r["evidence"] = evidence
    # 哪一档开：只看支持台账（tools/support.py；diff 阶段算好存在 support.json，没跑 diff 就现算）
    led = support.load(paths.rec)
    if led is None:
        _prev, led = ledger_for(paths.release, previous_release(paths.release, a.prev), cur, r, load_evals())
        support.save(paths.rec, led)
    missing = apply_ledger(r, led)
    if missing:
        say("支持台账里没有、这一版哪一档都不开的任务：" + "、".join(missing))
    closed = close_unevaluated_tasks(r, verified)
    if closed:
        say("这一版没有评测证据的配件，任务哪一档都不开：" + "、".join(closed))
    with open(paths.recipe, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    Recipe.load(paths.recipe)      # 能加载
    say(f"配方：{os.path.relpath(paths.recipe, ROOT)}（已验证：" +
        "；".join(f"{k} {', '.join(v['versions'])}" for k, v in verified.items()) + "）")


# ---- 引擎包、清单、打包、签名、DMG --------------------------------------------------------------------------

def package_licenses(app: str, site_rel: str, out: str) -> int:
    rows = []
    for meta in sorted(glob.glob(os.path.join(app, site_rel, "*.dist-info", "METADATA"))):
        name = version = lic = ""
        with open(meta, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("Name:"):
                    name = line[5:].strip()
                elif line.startswith("Version:"):
                    version = line[8:].strip()
                elif line.startswith("License-Expression:"):
                    lic = line.split(":", 1)[1].strip()
                elif line.startswith("License:") and not lic:
                    lic = line[8:].strip()[:80]
                elif line.startswith("Classifier: License ::") and not lic:
                    lic = line.rsplit("::", 1)[1].strip()
                elif not line.strip():
                    break
        rows.append(f"{name} {version}: {lic or '未标'}")
    with open(out, "w", encoding="utf-8") as f:
        f.write("# 引擎包（oMLX 副本）里带的 Python 包：名字 版本: 许可（来自各包的 METADATA；未改动的 PyPI 包）\n" + "\n".join(rows) + "\n")
    return len(rows)


def listing_from(m: dict) -> Optional[dict]:
    """「添加应用」里装之前看得到的介绍（顶层 ADR 0014 的 10-27 修订）：从配件清单的 capabilities 抄一句话、类别和权限说明。
    大小由流水线实测、档位由配方定，配件自己写的 size_mb / min_tier 不抄；权限只抄说明，开关的默认值和动作名不抄（状态由工具照实报）。"""
    caps = m.get("capabilities") if isinstance(m.get("capabilities"), dict) else {}
    src = caps.get("listing") if isinstance(caps.get("listing"), dict) else {}
    out = {k: src[k] for k in ("tagline", "category") if isinstance(src.get(k), str) and src[k].strip()}
    perms = []
    for p in caps.get("permissions") or []:
        if isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("title"), str):
            perms.append({k: p[k] for k in ("id", "kind", "title", "facts", "without") if k in p})
    if perms:
        out["permissions"] = perms
    return out or None


def bundled_engine_version(recipe: Recipe) -> str:
    """配方的引擎是螺壳引擎（engine.version 是 luoke-engine-<版本>）时返回 <版本>：它打进主控、不出单独的引擎包。oMLX 的返回空串。"""
    v = str(recipe.engine.get("version") or "")
    return v[len(LUOKE_ENGINE):] if v.startswith(LUOKE_ENGINE) else ""


def bundled_engine_commit(recipe: Recipe) -> str:
    """配方钉的螺壳引擎提交（engine.commit，完整的 40 位提交号）：出版按它冻结、现编，和版本一起在配方里审。
    配方是螺壳引擎却没钉、钉的不是完整提交号就停；oMLX 的返回空串。"""
    ver = bundled_engine_version(recipe)
    if not ver:
        return ""
    commit = str(recipe.engine.get("commit") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        die(f"配方的引擎是螺壳引擎 {ver}：engine.commit 要写引擎仓库里 v{ver} 那个提交的完整提交号（40 位），出版按它冻结、现编")
    return commit


def engine_dir_name(version: str) -> str:
    """引擎仓库的 tools/package.sh 打出来的单独用的那份：luoke-engine 和许可文件"""
    return f"luoke-engine-{version}-macos-arm64"


def stage_engine(a, paths: Paths, recipe: Recipe) -> None:
    ver = bundled_engine_version(recipe)
    if ver:
        # 清单里不带引擎包；之前这一版跑过 oMLX 的 engine 阶段的话，留下的记录删掉，manifest 不再带它
        if os.path.exists(paths.engine_info):
            os.remove(paths.engine_info)
        say(f"配方的引擎是螺壳引擎 {ver}：build 阶段打进主控，不出引擎包")
        return
    src = a.engine_app
    if not os.path.isdir(src):
        die(f"没有引擎 .app：{src}")
    # 包里一律叫 oMLX.app（主控只认这个名字）：出版机器上的引擎是 ~/Applications/oMLX-<版本>.app，原样带进去就装不上（luoke-core#31）
    dst = os.path.join(paths.engine_dir, "oMLX.app")
    os.makedirs(paths.engine_dir, exist_ok=True)
    if os.path.exists(dst):
        shutil.rmtree(dst)
    say(f"拷引擎 {src} → {dst}")
    subprocess.run(["ditto", src, dst], check=True)
    with open(os.path.join(dst, "Contents", "Info.plist"), "rb") as f:
        pl = plistlib.load(f)
    ver = pl.get("CFBundleShortVersionString", "?")
    if recipe.engine.get("version") and f"omlx-{ver}" != recipe.engine["version"]:
        die(f"引擎 {src} 是 {ver}，配方要的是 {recipe.engine['version']}：对不上不打包")
    # 引擎包真正要求的 macOS：Info.plist 说的和包里所有 Mach-O 的 minos 取最高（oMLX 0.7.0 写 15.0，但 mlx 是 26.2）；记进清单项，首次运行低于它就拦
    machos = list(minos_check.iter_machos(dst))
    top = max([str(pl.get("LSMinimumSystemVersion") or "0")] + [v for _, v in machos], key=minos_check.version_tuple)
    say(f"引擎包 {len(machos)} 个 Mach-O，最低 macOS 要求 {top}（Info.plist 写 {pl.get('LSMinimumSystemVersion')}）")
    if minos_check.version_tuple(top) > minos_check.version_tuple(minos_check.LUOKE_MIN_MACOS):
        die(f"引擎包要 macOS {top}，比螺壳声称的最低 {minos_check.LUOKE_MIN_MACOS} 高：先改 tools/minos_check.py 的 LUOKE_MIN_MACOS 或换引擎")
    n = package_licenses(dst, recipe.engine.get("site", ""), os.path.join(paths.engine_dir, "THIRD-PARTY-PACKAGES.txt"))
    say(f"引擎包里 {n} 个 Python 包的许可清单：{os.path.relpath(os.path.join(paths.engine_dir, 'THIRD-PARTY-PACKAGES.txt'), ROOT)}")
    cmd = ["sh", os.path.join(ROOT, "tools", "release_sign.sh"), dst, "--preserve-entitlements"] + (["--notarize"] if a.notarize else [])
    subprocess.run(cmd, check=True, env=SH_ENV)
    version = f"omlx-{ver}"
    zip_path = os.path.join(paths.engine_dir, f"engine-{version}.zip")
    if os.path.exists(zip_path):
        os.remove(zip_path)
    subprocess.run(["ditto", "-c", "-k", "--keepParent", dst, zip_path], check=True)
    info = {"version": version, "omlx": ver, "zip": zip_path, "size": os.path.getsize(zip_path), "sha256": download.sha256_file(zip_path),
            "notarized": bool(a.notarize), "min_macos": top}
    with open(paths.engine_info, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    say(f"引擎包：{zip_path}（{info['size'] / 2**30:.2f} GB，sha256 {info['sha256'][:12]}…）")


def modelscope_pinned_url(org: str, repo: str) -> str:
    """ModelScope 地址钉到最新的 luoke-* 版本标签（2026-10-17 同意在我们自己的模型仓库建标签、不用每次问；改模型时顺手建新标签）。
    没有标签就停：不再跟着 master 走。"""
    with urllib.request.urlopen(f"https://modelscope.cn/api/v1/models/{org}/{repo}/revisions", timeout=30) as r:
        tags = [t.get("Revision") for t in ((json.load(r).get("Data") or {}).get("RevisionMap") or {}).get("Tags") or []]
    tags = sorted(t for t in tags if t and t.startswith("luoke-"))
    if not tags:
        die(f"ModelScope {org}/{repo} 没有 luoke-* 版本标签：先建一个（build.noindex/msvenv 里 HubApi().create_model_tag）")
    return MODELSCOPE_URL.format(org=org, repo=repo, rev=tags[-1])


def hf_pinned_url(org: str, repo: str) -> str:
    """Hugging Face 地址钉到当前提交（审查 2026-10-17：跟着 main 走，上游一改所有已发版本都哈希失败）。
    ModelScope 那边钉版本标签（modelscope_pinned_url）。"""
    with urllib.request.urlopen(f"https://huggingface.co/api/models/{org}/{repo}", timeout=30) as r:
        sha = json.load(r).get("sha")
    if not sha:
        die(f"拿不到 {org}/{repo} 在 Hugging Face 上的提交号")
    return f"https://huggingface.co/{org}/{repo}/resolve/{sha}/{{path}}"


def stage_manifest(a, paths: Paths) -> None:
    if not os.path.exists(paths.recipe):
        die("没有配方，先跑 recipe")
    with open(paths.recipe, encoding="utf-8") as f:
        r = json.load(f)
    recipe = Recipe.load(paths.recipe)
    tiers = [t.strip() for t in a.tiers.split(",")]
    needed = []
    for t in tiers:
        asg = recipe.assignment.get(t) or {}
        needed += ([asg["base"]] if asg.get("base") else []) + list((asg.get("special") or {}).values())
    found, srcs = model_sources(recipe, a.model_source), {}
    for name in dict.fromkeys(needed):
        if name not in found:
            m = recipe.models[name]
            die(f"模型目录里没有 {name}（{m.get('source') or m['dir']}），--model-source {a.model_source}")
        srcs[name] = found[name]
    digests = check_model_dirs(srcs, "出清单")      # 先全部核对再算哈希：大模型算一遍要好几分钟
    items = {}
    local = False
    for name, src in srcs.items():
        m = recipe.models[name]
        if a.url_base and not (a.modelscope or a.huggingface):     # 测试托管时模型也给了真实地址的，照真实地址下
            item = download.make_item_from_dir(src, name, "model", r["recipe_version"], a.url_base.rstrip("/") + "/models/" + urllib.parse.quote(m["dir"]))
        elif a.modelscope or a.huggingface:
            item = download.make_item_from_dir(src, name, "model", r["recipe_version"], "")
            item["urls"] = ([modelscope_pinned_url(a.modelscope, m["dir"])] if a.modelscope else []) + \
                           ([hf_pinned_url(a.huggingface, m["dir"])] if a.huggingface else [])
        else:
            local = True
            item = download.make_item_from_dir(src, name, "model", r["recipe_version"], "file://" + os.path.abspath(src))
        changed = model_files.drift(item, digests[name])      # 核对和算哈希是两遍读盘：中间目录被改了就不出
        if changed:
            die(f"{name} 的模型目录在核对之后变了，不出清单（{src}）：\n  " + "\n  ".join(changed))
        item["license"] = m.get("license")
        items[name] = item
        r["models"][name]["sha256"] = download.item_digest(item)
        say(f"{name}: {len(item['files'])} 个文件，{download.item_total(item) / 2**30:.2f} GB")
    # 配件 .app（各项目公证过的）：zip 后当清单项，首次运行按勾选下载安装（kind=accessory）
    os.makedirs(paths.acc_dir, exist_ok=True)
    if any(spec.split("=", 1)[0] == "luoke-mem" for spec in a.accessory):
        die("螺壳记忆已并进主控（V1 §6），清单里不能再有 luoke-mem 这一项")
    for spec in a.accessory:
        name, app = spec.split("=", 1)
        app = os.path.abspath(os.path.expanduser(app))
        mp = os.path.join(app, "Contents", "Resources", "luoke-accessory.json")
        if not os.path.exists(mp):
            die(f"{app} 不是配件（没有 luoke-accessory.json）")
        with open(mp, encoding="utf-8") as f:
            m = json.load(f)
        if m.get("accessory") != name:
            die(f"{app} 的配件标识是 {m.get('accessory')}，不是 {name}")
        if subprocess.run(["spctl", "-a", "-t", "exec", app], capture_output=True).returncode != 0:
            die(f"{app} 没过 Gatekeeper 评估（没签名公证？），不能进清单")
        leak_check(app, name)
        apps._ls("-u", app)      # spctl 会把这份 .app 登记进 LaunchServices：注销，别和负责人在用的那份抢 bundle id（登记只在 luoke_core/apps.py 管）
        limit, bad = minos_check.check_app(app)     # 包里任何 Mach-O 要的系统高于它声称的最低 macOS 就不出清单（2026-10-15 启动器、输入法引擎都中过招）
        if bad:
            die(f"{app} 声称最低 macOS {limit}，但这些程序 / 库要更高的系统，不能进清单：\n  " +
                "\n  ".join(f"{v}  {p}" for p, v in sorted(bad)[:20]) + ("" if len(bad) <= 20 else f"\n  …共 {len(bad)} 个"))
        low = minos_check.floor_problems(app)
        if low:      # 单独安装的配件先只提醒：各自的负责人改到 LUOKE_MIN_MACOS 以后再改成停
            say(f"提醒：{name} 声称的最低 macOS 低于螺壳的 {minos_check.LUOKE_MIN_MACOS}：" + "、".join(f"{r} {v or '没写'}" for r, v in low))
        zip_path = os.path.join(paths.acc_dir, f"{name}-{m['version']}.zip")
        if os.path.exists(zip_path):
            os.remove(zip_path)
        subprocess.run(["ditto", "-c", "-k", "--keepParent", app, zip_path], check=True)
        bases = file_bases(a, paths.release, paths.acc_dir)
        local = local or not (a.github or a.url_base)
        item = download.make_item_from_file(zip_path, "accessory", m["version"], *bases)
        item.update({"accessory": name, "bundle_id": m["bundle_id"], "type": m.get("type", "app"), "name": m.get("name", name),
                     "memory": bool(m.get("memory")), "installer": f"安装{m.get('name', name).replace('螺壳', '')}.app"})
        if m.get("min_macos"):
            item["min_macos"] = str(m["min_macos"])     # 配件清单的可选字段：首次运行低于它就不列为可装（输入法 26 起）
        listing = listing_from(m)
        if listing:
            item["listing"] = listing
        items[name] = item
        say(f"{name}: {m.get('name')} {m['version']}（{item['type']}，{os.path.getsize(zip_path) / 2**20:.0f} MB）")
    if os.path.exists(paths.engine_info):
        with open(paths.engine_info, encoding="utf-8") as f:
            e = json.load(f)
        local = local or not (a.github or a.url_base)
        items["engine"] = download.make_item_from_file(e["zip"], "engine", e["version"], *file_bases(a, paths.release, paths.engine_dir))
        if e.get("min_macos"):
            items["engine"]["min_macos"] = e["min_macos"]     # 引擎包实际要求的 macOS（engine 阶段按包里的 Mach-O 算出）
        r["engine"]["version"] = e["version"]
        r["engine"]["sha256"] = e["sha256"]
    elif bundled_engine_version(Recipe.load(paths.recipe)):
        say("配方的引擎是螺壳引擎：打进主控，清单里没有引擎包")
    else:
        say("注意：没有引擎包（没跑 engine），清单里不带它")
    manifest = {"contract": 1, "release": paths.release, "hub_version": HUB_VERSION, "built_at": int(time.time()), "items": items}   # built_at：安装器据此判断"比已装的新"（升级，V1 §6）
    if local:
        manifest["local_only"] = True
    os.makedirs(paths.rec, exist_ok=True)
    with open(paths.manifest, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    with open(paths.recipe, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    say(f"发布清单：{os.path.relpath(paths.manifest, ROOT)}" + ("（本机 file:// 地址，只能本机测试，不能发；给 --modelscope 和 --github）" if local else ""))


def stage_build(a, paths: Paths) -> None:
    for p, what in ((paths.recipe, "配方"), (paths.manifest, "发布清单")):
        if not os.path.exists(p):
            die(f"没有{what}：{p}")
    out = os.path.join(paths.out, "app")
    mem_src = a.repo_override.get("luoke-mem")
    if not mem_src or not os.path.isfile(os.path.join(mem_src, "packaging", "accessory.json")):
        die("螺壳记忆要打进主控（V1 §6）：用 --repo luoke-mem=<钉住的提交的检出> 指定，不用并排的工作区（审查 2026-10-17）")
    with open(os.path.join(mem_src, "packaging", "accessory.json"), encoding="utf-8") as f:
        mem_ver = json.load(f)["version"]
    recipe = Recipe.load(paths.recipe)
    if not recipe.version_verified("luoke-mem", mem_ver):
        evidence_gate(paths.release, "螺壳记忆", mem_ver, "luoke-mem 的任务")
    # 主窗口和 agent 核心（luoke-core#68）：--repo luoke-agent=<钉住的提交的检出> 给了才带；没给传空的，
    # 不让 build_app.sh 退回并排的工作区（出版机上那份不是钉住的提交）
    agent_src = a.repo_override.get("luoke-agent", "")
    say(f"主窗口和 agent 核心：{agent_src}" if agent_src else "这一版不带主窗口和 agent 核心（没给 --repo luoke-agent=…）")
    if agent_src and "luoke-agent" not in (recipe.verified or {}):
        # 版本不用核（主控不核了）；名字要在：主控靠 verified 里的名字认 agent（bundled_verified）
        die("配方的 verified 里没有 luoke-agent：主控会答「螺壳不认得 luoke-agent」，窗口里看不到应用。"
            "recipe 阶段也要带上 --repo luoke-agent=…")
    # 螺壳搜索（ADR 0022）：--repo luoke-search=<钉住的提交的检出> 给了才带，放进 Contents/Helpers
    search_src = a.repo_override.get("luoke-search", "")
    if search_src:
        say(f"螺壳搜索：{search_src}")
    # 螺壳邮件助手（ADR 0022）：--repo luoke-mail=<钉住的提交的检出> 给了才带，代码进自带的 Python
    mail_src = a.repo_override.get("luoke-mail", "")
    if mail_src:
        say(f"螺壳邮件助手：{mail_src}")
    # 螺壳扫描（ADR 0022 的 11-05 修订）：--repo luoke-scan=<release 的 tag 的检出> 给了才带，程序放进 Contents/Helpers、
    # 库放 Contents/Frameworks、数据放 Contents/Resources/scan，不生成 .app
    scan_src = a.repo_override.get("luoke-scan", "")
    scan_env = {}
    if scan_src:
        say(f"螺壳扫描：{scan_src}")
        team = release_team()
        if team:
            scan_env["LUOKE_RELEASE_TEAM"] = team
        elif paths.release.startswith(("internal-", "local-")):
            say("注意：定不了编进扫描的团队标识（设 LUOKE_RELEASE_TEAM）：扫描起它的工具前只核标识、不核团队；内部版照出")
        else:
            die("定不了编进扫描的团队标识：签名钥匙串里的 Developer ID Application 证书不是正好一个团队。设 LUOKE_RELEASE_TEAM 再打；"
                "RC、正式版不出只核标识的扫描")
    env = dict(SH_ENV, LUOKE_RECIPE_FILE=paths.recipe, LUOKE_RELEASE_FILE=paths.manifest, LUOKE_MEM_SRC=mem_src,
               LUOKE_AGENT_SRC=agent_src, LUOKE_SEARCH_SRC=search_src, LUOKE_MAIL_SRC=mail_src, LUOKE_SCAN_SRC=scan_src,
               LUOKE_BUNDLE_ID=BUNDLE_ID, **scan_env)      # build_app.sh 默认是开发版（ai.luoke.core.dev，10-23）
    recipe = Recipe.load(paths.recipe)
    engine_ver = bundled_engine_version(recipe)
    for k in ("LUOKE_ENGINE_PKG", "LUOKE_ENGINE_VERSION"):
        env.pop(k, None)        # 只认这里给的：环境里碰巧有的不算
    env.update(bundled_engine_env(a.repo_override.get("luoke-engine", ""), recipe, paths.out))     # 编在 <发布号>/engine.noindex
    if engine_ver:
        why = evaluated_engine_problem(load_evidence(paths.rec), os.path.join(env["LUOKE_ENGINE_PKG"], "luoke-engine"))
        if why:     # 出版流水线续跑时计划评测前已经把这些格子排去重评（internal_build.plan_eval）；到这里还对不上就停，兜底
            die(f"要打进主控的螺壳引擎不是评测过的那份：{why}。续跑出版会按现在这份引擎重评这些格子；"
                "单跑 release.py 的，删掉 evidence/ 里记着别的 engine_sha256 的那些格子、重跑 eval（评测和打包要用同一份编好的引擎）")
    if vm_build.enabled(paths.release):
        # 编在一次性 VM 里，拷回来；下面的 minos 和泄漏词照样在宿主机上查（词表不进 VM）
        say(f"在 VM 里编（{vm_build.image_version()}）")
        try:
            rec = vm_build.build_app(env, out, os.path.basename(paths.app))
        except vm_build.ERRORS as e:
            die(f"VM 里编主控：{type(e).__name__}：{e}")
        say(f"VM 编完：镜像 {rec['image']}，病毒库 daily {rec.get('clamav_daily', '—')}，构建记录 {os.path.join(out, 'vm-build.json')}")
    else:
        subprocess.run(["sh", os.path.join(ROOT, "app", "build_app.sh"), out], check=True, env=env)
    if engine_ver:
        check_bundled_engine(paths.app, engine_ver)
    limit, bad = minos_check.check_app(paths.app)
    if bad:
        die(f"主控 .app 声称最低 macOS {limit}，但这些程序 / 库要更高的系统：\n  " + "\n  ".join(f"{v}  {p}" for p, v in sorted(bad)[:20]))
    low = minos_check.floor_problems(paths.app)
    if low:
        die(f"主控 .app 或嵌套的 .app 声称的最低 macOS 低于螺壳的 {minos_check.LUOKE_MIN_MACOS}：" + "、".join(f"{r} {v or '没写'}" for r, v in low))
    said, top = minos_check.gap(paths.app)
    say(f"主控：{paths.app}（声称最低 macOS {said}，包里 Mach-O 实际最高要 {top}）")
    leak_check(paths.app, "主控 .app")


def bundled_engine_env(engine_src: str, recipe: Recipe, out: str) -> dict:
    """build_app.sh 打螺壳引擎进主控要的环境变量。配方要螺壳引擎就从冻结的源码现编（build_bundled_engine）；
    配方是 oMLX 时不带，给了 --repo luoke-engine=… 就停（主控只在配方要它时才用打进来的那份）。"""
    version = bundled_engine_version(recipe)
    if not version:
        if engine_src:
            die("给了 --repo luoke-engine=…，但配方的引擎不是螺壳引擎（luoke-engine-<版本>）：不打进主控")
        return {}
    built = prepare_bundled_engine(engine_src, version, bundled_engine_commit(recipe), out)
    return {"LUOKE_ENGINE_PKG": built, "LUOKE_ENGINE_VERSION": version}


ENGINE_STAMP = "built.json"     # <发布号>/engine.noindex/built.json：编的是哪个版本、哪个提交，程序的哈希（评测和打包靠它认同一份）


def engine_stamp(exe: str) -> str:
    """luoke-engine 程序（engine.noindex/luoke-engine-<版本>-macos-arm64/luoke-engine）旁边的 built.json"""
    return os.path.join(os.path.dirname(os.path.dirname(exe)), ENGINE_STAMP)


def built_engine_problem(exe: str, version: str, commit: str) -> str:
    """编好的 luoke-engine 是不是按 commit 编的这一版：是就答空串，不是答原因。"""
    if os.path.islink(exe) or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return "程序不在"
    try:
        with open(engine_stamp(exe), encoding="utf-8") as f:
            stamp = json.load(f)
    except (OSError, ValueError):
        return f"旁边没有 {ENGINE_STAMP}，说不清是按哪个提交编的"
    if (stamp.get("version"), stamp.get("commit")) != (version, commit):
        return f"它是按 {str(stamp.get('commit'))[:7]} 编的 {stamp.get('version')}，配方要按 {commit[:7]} 编的 {version}"
    if stamp.get("sha256") != download.sha256_file(exe):
        return f"程序和编好时 {ENGINE_STAMP} 记的哈希对不上"
    got = engine_version_of(exe)
    if got != version:
        return f"它说自己是 {got or '（读不出）'}，配方要 {version}"
    return ""


def built_engine_sha256(exe: str) -> str:
    """编好的 luoke-engine 旁边 built.json 记的程序 sha256（built_engine_problem 核过和程序一致）；读不到是空串。"""
    try:
        with open(engine_stamp(exe), encoding="utf-8") as f:
            return str(json.load(f).get("sha256") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def evaluated_engine_problem(evidence: dict, exe: str) -> str:
    """要打进主控的螺壳引擎是不是这一版评测时跑的那份：这一版自己评的证据（不算 reused_from 沿用、拷来的）记了 engine_sha256 的，
    要都等于这份程序的 sha256。编好的目录被清掉、续跑时重编了，程序不再是评过的那份，就答原因；对得上或没有可核的证据答空串。"""
    want = {d["engine_sha256"] for d in evidence.values() if d.get("engine_sha256") and not d.get("reused_from")}
    if not want:
        return ""
    got = download.sha256_file(exe) if os.path.isfile(exe) else ""
    if want == {got}:
        return ""
    return (f"评测跑的是 sha256 {'、'.join(sorted(w[:12] + '…' for w in want))}，"
            f"要打进去的是 {(got[:12] + '…') if got else '（程序不在）'}")


def prepare_bundled_engine(src: str, version: str, commit: str, out: str) -> str:
    """评测和打包用同一份螺壳引擎：这一版已经按钉的提交编好了（评测时编的，built.json 对得上）就沿用，没有才现编
    （build_bundled_engine）。源码每次照样核。返回放 luoke-engine 和许可文件的目录。"""
    check_engine_src(src, version, commit)
    built = os.path.join(out, "engine.noindex", engine_dir_name(version))
    exe = os.path.join(built, "luoke-engine")
    if not built_engine_problem(exe, version, commit):
        say(f"螺壳引擎 {version} @ {commit[:7]}：沿用这一版已经编好的那份（sha256 {download.sha256_file(exe)[:12]}…）")
        return built
    return build_bundled_engine(src, version, commit, out)


def check_engine_src(src: str, version: str, commit: str) -> None:
    """冻结的引擎源码要正好在配方钉的提交、没有改动。"""
    if not src or not os.path.isdir(src):
        die(f"配方的引擎是螺壳引擎 {version}：用 --repo luoke-engine=<冻结在 {commit[:7]} 的引擎源码> 给源码，出版现编")

    def git_out(*args: str) -> str:
        r = subprocess.run(["git", "-C", src, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            die(f"螺壳引擎的源码：git {' '.join(args)}：{(r.stderr or '').strip()}")
        return r.stdout.strip()
    head = git_out("rev-parse", "HEAD")
    if head != commit:
        die(f"螺壳引擎的源码在 {head[:7]}，配方钉的是 {commit[:7]}")
    # 冻结时自己写的 .luoke-commit（internal_build.freeze_one）不算改动
    if git_out("status", "--porcelain", "--untracked-files=all", "--", ".", ":(exclude).luoke-commit"):
        die("螺壳引擎的源码有改动")


def build_bundled_engine(src: str, version: str, commit: str, out: str) -> str:
    """螺壳引擎从冻结的源码现编（引擎仓库自己的 tools/package.sh：嵌着色器库、核只读段、单独一个文件跑自检），不用 release 上的包。
    源码要正好在配方钉的提交、没有改动；编出来的 --version 要等于配方的版本（实验室包的是 <版本>-lab，过不了）。
    编好记 built.json（版本、提交、程序的哈希）。返回放 luoke-engine 和许可文件的目录（build_app.sh 的 LUOKE_ENGINE_PKG）。"""
    check_engine_src(src, version, commit)
    stage = os.path.join(out, "engine.noindex")
    shutil.rmtree(stage, ignore_errors=True)        # 重跑时不拿上一次编的去查
    os.makedirs(stage)
    env = {k: v for k, v in SH_ENV.items() if k != "LUOKE_LAB"}       # 正式包：环境里碰巧开着实验室包也不算
    say(f"螺壳引擎 {version}：按 {commit[:7]} 现编（tools/package.sh）")
    r = subprocess.run(["sh", os.path.join(src, "tools", "package.sh"), stage], cwd=src, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(((r.stdout or "")[-1500:] + "\n" + (r.stderr or "")[-1500:]).strip(), flush=True)
    if r.returncode != 0:
        die(f"螺壳引擎打包退出码 {r.returncode}")
    built = os.path.join(stage, engine_dir_name(version))
    exe = os.path.join(built, "luoke-engine")
    if os.path.islink(exe) or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        die(f"螺壳引擎：编出来的 {engine_dir_name(version)}/ 里没有 luoke-engine")
    got = engine_version_of(exe)
    if got != version:
        die(f"螺壳引擎：编出来的版本是 {got or '（读不出）'}，配方要 {version}")
    sha = download.sha256_file(exe)
    with open(os.path.join(stage, ENGINE_STAMP), "w", encoding="utf-8") as f:
        json.dump({"version": version, "commit": commit, "sha256": sha}, f, indent=1)
    say(f"螺壳引擎 {version} @ {commit[:7]}：sha256 {sha[:12]}…")
    return built


def engine_version_of(exe: str) -> str:
    """luoke-engine --version（不碰 GPU）。读不出是空串。"""
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (r.stdout or "").strip() if r.returncode == 0 else ""


def check_bundled_engine(app: str, version: str) -> None:
    """打出来的主控里真有配方要的那一版螺壳引擎：程序在、能跑、--version 是这一版，Info.plist 的 LuokeEngineVersion 也是
    （主控按它认）。"""
    exe = os.path.join(app, "Contents", "Helpers", "luoke-engine")
    with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
        got = plistlib.load(f).get("LuokeEngineVersion")
    ran = engine_version_of(exe) if os.access(exe, os.X_OK) else ""
    if got != version or ran != version:
        die(f"打出来的主控里没有螺壳引擎 {version}（Contents/Helpers/luoke-engine 在不在：{os.path.exists(exe)}，"
            f"它说自己是：{ran or '—'}，LuokeEngineVersion：{got}）")
    say(f"螺壳引擎 {version} 已打进主控：Contents/Helpers/luoke-engine")


def signature(path: str) -> dict:
    """codesign -dv 的标识、团队、flags（codesign 把这些写在 stderr）"""
    shown = subprocess.run(["codesign", "-dv", "--verbose=2", path], capture_output=True, text=True).stderr or ""
    found = {k: re.search(rf"^{k}=(.+)$", shown, re.M) for k in ("Identifier", "TeamIdentifier")}
    flags = re.search(r"flags=0x[0-9a-f]+\(([^)]*)\)", shown)
    return {"id": found["Identifier"].group(1) if found["Identifier"] else "",
            "team": found["TeamIdentifier"].group(1) if found["TeamIdentifier"] else "",
            "flags": flags.group(1).split(",") if flags else []}


def check_signed_engine(app: str, recipe: Recipe) -> None:
    """签好（--notarize 时公证、staple 过）以后核螺壳里的引擎：标识还是 ai.luoke.engine、开着 hardened runtime、和螺壳同一个团队、
    版本是配方要的，再在签好的包里跑一次它的自检（要 GPU：MLX 在签好、开着 hardened runtime 的样子下能起来、算得对）。
    配方不是螺壳引擎就不查。"""
    version = bundled_engine_version(recipe)
    if not version:
        return
    exe = os.path.join(app, "Contents", "Helpers", "luoke-engine")
    outer, inner = signature(app), signature(exe)
    bad = []
    if inner["id"] != "ai.luoke.engine":
        bad.append(f"标识是 {inner['id'] or '—'}")
    if "runtime" not in inner["flags"]:
        bad.append("没开 hardened runtime")
    if not re.fullmatch(r"[A-Z0-9]{10}", inner["team"]) or inner["team"] != outer["team"]:
        bad.append(f"团队是 {inner['team'] or '—'}，螺壳是 {outer['team'] or '—'}")
    ran = engine_version_of(exe)
    if ran != version:
        bad.append(f"它说自己是 {ran or '—'}，配方要 {version}")
    if bad:
        die("签好的螺壳里，引擎不对：" + "；".join(bad))
    try:
        r = subprocess.run([exe, "selftest"], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        die(f"签好的螺壳里，引擎的自检起不来：{e}")
    if r.returncode != 0:
        print(((r.stdout or "") + (r.stderr or ""))[-1500:], flush=True)
        die(f"签好的螺壳里，引擎的自检没过（退出码 {r.returncode}）")
    say(f"签好的螺壳里的引擎 {version}：标识 ai.luoke.engine、hardened runtime、团队 {inner['team']}，自检过了")


def leak_check(app: str, what: str) -> None:
    """上传前查安装包里的文本有没有泄漏词（人名、实验室机器名、私有仓库名；10-30 早会定每次出版都查）。命中就停。
    两份词表：tools/public_tree.py（不随公开代码导出，钉私有提交时才有）和 tools/public_sync.py 的通用规则 + 本机词表
    （~/.config/luoke/leak-patterns，LUOKE_LEAK_PATTERNS 可以指别处）。公开版钉的是公开提交，里面没有 public_tree.py，
    所以出版机上要有本机词表；两份都没有就停"""
    import public_sync
    hits, notes = [], []
    try:
        import public_tree
    except ImportError:
        public_tree = None
    else:
        hits += [(p, n, l) for p, n, l in public_tree.scan_package(app)]
    path = os.environ.get("LUOKE_LEAK_PATTERNS", public_sync.DEFAULT_PATTERNS)
    if os.path.exists(os.path.expanduser(path)):
        try:
            found, notes = public_sync.scan_dir(app, public_sync.load_patterns(path))
        except public_sync.Stop as e:
            die(f"{what}：查不了泄漏词：{e}")
        seen = {(p, n) for p, n, _ in hits}
        hits += [(p, n, l) for p, n, _, l in found if (p, n) not in seen]
    elif public_tree is None:
        die(f"钉的提交里没有 tools/public_tree.py，出版机上也没有本机词表 {path}：查不了安装包里的泄漏词")
    if hits:
        die(f"{what} 里有 {len(hits)} 行泄漏词，不能上传（先在源码里清掉）：\n  " +
            "\n  ".join(f"{p}:{n}: {l}" for p, n, l in hits[:30]) + ("" if len(hits) <= 30 else f"\n  …共 {len(hits)} 行"))
    for p, _, _, l in notes[:10]:
        say(f"{what}：{p} 里有编译机路径 {l}（不在本机词表里，只提示）")
    say(f"{what}：安装包里没有泄漏词")


def resolve_identity(identity: str) -> str:
    """证书名 → 唯一一张的 SHA-1。确认时显示的和真正签名用的是同一张（审查 2026-10-17：之前 grep | head -1 和 codesign 各挑各的）。"""
    out = subprocess.run(["security", "find-identity", "-v", "-p", "codesigning"], capture_output=True, text=True).stdout
    hits = [l.split()[1] for l in out.splitlines() if identity in l and len(l.split()) > 2 and len(l.split()[1]) == 40]
    if len(set(hits)) != 1:
        die(f"钥匙串里 \"{identity}\" 的签名证书有 {len(set(hits))} 张，要正好一张")
    return hits[0]


def confirm_identity(identity: str, yes: bool) -> str:
    sha1 = resolve_identity(identity)
    pem = subprocess.run(["security", "find-certificate", "-a", "-Z", "-p", "-c", identity], capture_output=True, text=True).stdout
    blocks = re.findall(r"SHA-1 hash: ([0-9A-F]{40})\n(-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----)", pem, re.S)
    pem_one = next((b for h, b in blocks if h == sha1), "")
    if not pem_one:
        die(f"钥匙串里找不到 SHA-1 为 {sha1} 的证书")
    fp = subprocess.run(["openssl", "x509", "-noout", "-subject", "-fingerprint", "-sha256", "-enddate"], input=pem_one,
                        capture_output=True, text=True).stdout.strip()
    print(f"签名用的证书（SHA-1 {sha1}）：\n  " + fp.replace("\n", "\n  "), flush=True)
    if not yes:
        if not sys.stdin.isatty():
            die("要确认证书指纹：在终端里跑（或 --yes）")
        if input("指纹对吗？用这张证书签 [y/N] ").strip().lower() != "y":
            die("没签。")
    return sha1


def check_bundle_id(app: str) -> None:
    """发出去的只能是正式版的身份：Info.plist 和签名都要是 BUNDLE_ID。开发版的身份打进去的话，邮件助手对它不查签名，
    release_sign.sh、make_dmg.sh 和检查更新都不看 bundle id，这里是最后一道"""
    with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
        declared = plistlib.load(f).get("CFBundleIdentifier")
    shown = subprocess.run(["codesign", "-dv", app], capture_output=True, text=True).stderr      # codesign 把这些写在 stderr
    found = re.search(r"^Identifier=(.+)$", shown, re.M)
    signed = found.group(1) if found else None
    if declared != BUNDLE_ID or signed != BUNDLE_ID:
        die(f"{app} 的身份不对：Info.plist 是 {declared}，签名是 {signed}，正式版要 {BUNDLE_ID}")


def stage_sign(a, paths: Paths) -> None:
    if not os.path.isdir(paths.app):
        die(f"没有主控 .app：{paths.app}（先跑 build）")
    sha1 = confirm_identity(a.identity, a.yes)
    cmd = ["sh", os.path.join(ROOT, "tools", "release_sign.sh"), paths.app, "--identity", sha1] + (["--notarize"] if a.notarize else [])
    subprocess.run(cmd, check=True, env=SH_ENV)
    check_bundle_id(paths.app)
    check_scan(a, paths.app)
    check_signed_engine(paths.app, Recipe.load(paths.recipe))


def check_scan(a, app: str) -> None:
    """螺壳里的扫描签好以后照它自己那一版的核对再过一遍（scripts/package_app.py --verify-app）：各程序的标识还在、hardened runtime、
    和螺壳同一个团队、没有「可以载入别人签的库」，再用包里的工具离了 Homebrew 认一遍 EICAR。没带扫描就不查。"""
    scan_src = a.repo_override.get("luoke-scan", "")
    if not scan_src or not os.path.isdir(os.path.join(app, "Contents", "Resources", "scan")):
        return
    r = subprocess.run([sys.executable, "-I", os.path.join(scan_src, "scripts", "package_app.py"), "--verify-app", app],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(((r.stdout or "") + (r.stderr or ""))[-2500:], flush=True)
    if r.returncode != 0:
        die("螺壳里的扫描核对没过（见上面）")


def release_team() -> str:
    """出版用的 Developer ID 的团队标识（编进扫描：root 那一步和扫描起它的工具前用它核签名）：LUOKE_RELEASE_TEAM，没给就从
    签名钥匙串（LUOKE_SIGN_KEYCHAIN）里的 Developer ID Application 证书读；读不到或不止一个团队就是 ""。"""
    team = os.environ.get("LUOKE_RELEASE_TEAM", "")
    if not team:
        kc = os.environ.get("LUOKE_SIGN_KEYCHAIN", "")
        r = subprocess.run(["security", "find-identity", "-v", "-p", "codesigning"] + ([kc] if kc else []), capture_output=True, text=True)
        teams = set(re.findall(r'"Developer ID Application: .*\(([A-Z0-9]{10})\)"', r.stdout or ""))
        team = teams.pop() if len(teams) == 1 else ""
    return team if re.fullmatch(r"[A-Z0-9]{10}", team) else ""


def stage_dmg(a, paths: Paths) -> None:
    if not os.path.isdir(paths.app):
        die(f"没有主控 .app：{paths.app}")
    check_bundle_id(paths.app)
    sha1 = resolve_identity(a.identity)
    cmd = ["sh", os.path.join(ROOT, "tools", "make_dmg.sh"), paths.app, paths.dmg, "--identity", sha1, "--drag"] + (["--notarize"] if a.notarize else [])
    subprocess.run(cmd, check=True, env=SH_ENV)
    with open(paths.manifest, encoding="utf-8") as f:
        manifest = json.load(f)
    bases = file_bases(a, paths.release, paths.out)
    base = bases[0]
    manifest["items"]["hub"] = download.make_item_from_file(paths.dmg, "hub", HUB_VERSION, *bases)
    # 发布只出螺壳一个 DMG（10-26，luoke#7："装一个螺壳，在里面开启不同的应用"）：应用都在螺壳的「应用」窗口里装、升级，
    # 不再出按应用命名的安装器 DMG（ADR 0002 的做法，螺壳里认这种安装器的代码留着，旧的 DMG 打开照样能用）。--installer-dmgs 还能出
    manifest["installers"] = {}
    for name, item in manifest["items"].items():
        if not a.installer_dmgs or item.get("kind") != "accessory" or not item.get("installer"):
            continue
        # DMG 文件名用 ASCII（GitHub Releases 的附件名不接受中文，2026-10-16 上传 beta0 时 404）；DMG 里的 .app 仍叫「安装<应用>」
        dmg = os.path.join(paths.out, f"install-{name.replace('luoke-', '')}-{paths.release}.dmg")
        cmd = ["sh", os.path.join(ROOT, "tools", "make_dmg.sh"), paths.app, dmg, "--identity", sha1, "--as", item["installer"]] + (["--notarize"] if a.notarize else [])
        subprocess.run(cmd, check=True, env=SH_ENV)
        manifest["installers"][name] = {"file": os.path.basename(dmg), "size": os.path.getsize(dmg), "sha256": download.sha256_file(dmg),
                                        "url": base + "/" + urllib.parse.quote(os.path.basename(dmg))}
    with open(paths.manifest, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    shutil.copyfile(paths.manifest, os.path.join(paths.out, "release.json"))
    say("发布清单已加上主控 DMG（.app 里那份没有它：v1 不自更新）")
    uploads = [f"{paths.dmg}  → GitHub Releases（tag {paths.release}）"]
    if os.path.exists(paths.engine_info):
        with open(paths.engine_info, encoding="utf-8") as f:
            uploads.append(f"{json.load(f)['zip']}  → GitHub Releases（tag {paths.release}）")
    for name, item in manifest["items"].items():
        if item["kind"] == "model":
            uploads.append(f"{a.model_source}/…/{item['dir']}  → ModelScope {a.modelscope or '<组织或账号>'}/{item['dir']}")
    for name, ins in (manifest.get("installers") or {}).items():
        uploads.append(f"{os.path.join(paths.out, ins['file'])}  → GitHub Releases（官网上「{name}」的下载按钮指它）")
    for name, item in manifest["items"].items():
        if item.get("kind") == "accessory":
            uploads.append(f"{os.path.join(paths.acc_dir, item['files'][0]['path'])}  → GitHub Releases（首次运行按清单下载安装）")
    uploads.append(f"{os.path.join(paths.out, 'release.json')}  → GitHub Releases（同一个 tag；主控现在不读远端清单，先放着）")
    print("\n要上传的（上传是对外发布，先问负责人；建仓库也是）：\n  " + "\n  ".join(uploads), flush=True)
    if manifest.get("local_only"):
        print("注意：清单里是本机 file:// 地址，这一版不能发。", flush=True)


def main() -> None:
    import signal
    # 出版程序打断（换下一版）、或远端换下一轮时会 SIGTERM 这个进程：转成 SystemExit，finally 里停掉实验室实例（连同它的引擎）
    # 和评测程序。默认的 SIGTERM 直接结束进程，那些子进程成了孤儿接着占内存（10-26 16 GB 测试机：beta1 的复测被打断后又跑了 16 分钟）
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--release", required=True, help="发布号，例如 2026-10-20（也是 GitHub Releases 的 tag）")
    ap.add_argument("--stage", default=",".join(STAGES), help="只跑这些阶段（逗号分隔，按固定顺序）")
    ap.add_argument("--template", default=os.path.join(ROOT, "recipes", "dev.json"), help="配方模板")
    ap.add_argument("--tiers", default="16,32,128")
    ap.add_argument("--tasks", default=None, help="只评这些任务（默认评测表里全部）")
    ap.add_argument("--model-source", default=os.path.expanduser("~/.omlx/models"), help="模型目录（只读）")
    ap.add_argument("--ime-corpus", default=os.path.expanduser("~/Codes/on-device-llm/ime_eval/private/corpus.tsv"))
    ap.add_argument("--engine-app", default="/Applications/oMLX.app")
    ap.add_argument("--engine-bin", default="", help="配方的引擎是螺壳引擎时评测用的 luoke-engine（这一版编好的，旁边要有 built.json）")
    ap.add_argument("--accessory", action="append", default=[], help="名字=公证过的 .app 路径（例如 luoke-mail=~/Codes/luoke/luoke-mail/build.noindex/螺壳邮件助手.app），可写多次；进清单供首次运行安装，并各出一个安装器 DMG")
    ap.add_argument("--github", default=None, help="<账号>/<仓库>：主控 DMG 和引擎包放它的 Releases，tag 就是发布号")
    ap.add_argument("--gitlab", default=None, help="<组>/<仓库>：--github 那个仓库在 gitlab.com 上的镜像（luoke-releases 的 Actions 同步过去），清单里每个发布文件多一个地址；没有 --github 时不用")
    ap.add_argument("--huggingface", default=None, help="Hugging Face 的组织或账号名（模型的第二地址；主控下载时测速选快的、断了换）")
    ap.add_argument("--modelscope", default=None, help="ModelScope 的组织或账号名（流水线用组织；模型仓库名 = 模型目录名，要有 luoke-* 版本标签）")
    ap.add_argument("--url-base", default=None, help="测试托管：配件包、引擎包、主控的地址前缀（例如 http://100.x.y.z:8765），盖过 --github；没给 --modelscope / --huggingface 时模型也从这里下（<前缀>/models/<目录>/）")
    ap.add_argument("--prev", default=None, help="和哪个发布比（默认 releases/ 里最近的一个）")
    ap.add_argument("--identity", default="Developer ID Application")
    ap.add_argument("--installer-dmgs", action="store_true", help="另出按应用命名的安装器 DMG（10-26 起默认不出，只出螺壳一个）")
    ap.add_argument("--notarize", action="store_true", help="引擎包、主控 .app、DMG 都公证并 staple")
    ap.add_argument("--repo", action="append", default=[], help="配件标识=仓库路径：评测用这份代码（例如 git archive 出的冻结副本，带 .luoke-commit），不用评测表里 ../<仓库>；配件仓库还在往前走时用")
    ap.add_argument("--accept", action="store_true", help="看过差异报告后放行有回退的发布")
    ap.add_argument("--yes", action="store_true", help="不交互（连指纹确认也跳过：只给自动化测试用）")
    ap.add_argument("--keep-accessory-results", action="store_true", help="评测程序写进配件仓库的结果文件不删")
    a = ap.parse_args()
    a.repo_override = {}
    for spec in a.repo:
        if "=" not in spec:
            die(f"--repo 要写成 配件标识=路径：{spec}")
        name, path = spec.split("=", 1)
        path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(path):
            die(f"--repo {name} 的路径不存在：{path}")
        a.repo_override[name] = path
    if not re.fullmatch(r"[A-Za-z0-9._-]+", a.release):
        die("发布号只用字母、数字、点、横线")
    stages = [s.strip() for s in a.stage.split(",")]
    bad = [s for s in stages if s not in STAGES]
    if bad:
        die(f"没有阶段 {', '.join(bad)}；有：{', '.join(STAGES)}")
    paths = Paths(a.release)
    os.makedirs(paths.out, exist_ok=True)
    os.makedirs(paths.evidence, exist_ok=True)
    recipe = Recipe.load(a.template)
    for s in STAGES:
        if s not in stages:
            continue
        say(f"阶段 {s}")
        {"eval": lambda: stage_eval(a, paths, recipe), "diff": lambda: stage_diff(a, paths), "recipe": lambda: stage_recipe(a, paths),
         "engine": lambda: stage_engine(a, paths, recipe), "manifest": lambda: stage_manifest(a, paths),
         "build": lambda: stage_build(a, paths), "sign": lambda: stage_sign(a, paths), "dmg": lambda: stage_dmg(a, paths)}[s]()
    say("完成")


if __name__ == "__main__":
    main()
