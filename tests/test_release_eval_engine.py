"""出版评测按配方的引擎起：oMLX 照旧，螺壳引擎评这一版编好、要打进主控的那份（tools/release.py 的 eval 阶段和差异报告，
tools/internal_build.py 的 check_engine_eval、eval_engine_bin、eval_args、eval_remote、reusable）。
    python3 -m unittest tests.test_release_eval_engine"""
import importlib.util
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import release as rel  # noqa: E402
from luoke_core.recipe import Recipe  # noqa: E402

_spec = importlib.util.spec_from_file_location("internal_build", os.path.join(ROOT, "tools", "internal_build.py"))
ib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ib)

C1, C2 = "1" * 40, "2" * 40
RERANK_OUT = ("n=600  先给的首选 88.0%  不标 more 的首选 89.5%  最终首选 90.5%  补发改了 3 条\n"
              "最后一个键到第一份答复：p50 10 ms  p90 17 ms  p99 22 ms  最长 26 ms\n"
              "最后一个键到不标 more 的答复：p50 78 ms  p90 102 ms  p99 150 ms  最长 300 ms\n主控打分 1200 次：前缀缓存命中 71.2%，")


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def recipe_data(version, commit=None):
    with open(os.path.join(ROOT, "recipes", "dev.json"), encoding="utf-8") as f:
        data = json.load(f)
    data["engine"] = dict(data["engine"], version=version)
    data["engine"].pop("commit", None)
    if commit is not None:
        data["engine"]["commit"] = commit
    return data


def recipe(version, commit=None):
    return Recipe(recipe_data(version, commit))


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)

    def template(self, version, commit=None, name="template.json"):
        p = os.path.join(self.d, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(recipe_data(version, commit), f)
        return p

    def engine_repo(self, version="0.1.0"):
        """假的引擎仓库：tools/package.sh 出 luoke-engine-<版本>-macos-arm64/，每编一次在仓库外的 builds 里记一行"""
        src = os.path.join(self.d, "engine-src")
        os.makedirs(os.path.join(src, "tools"))
        self.builds = os.path.join(self.d, "builds")
        with open(os.path.join(src, "tools", "package.sh"), "w") as f:
            f.write(f"""#!/bin/sh
set -eu
echo built >> "{self.builds}"
n=$(wc -l < "{self.builds}" | tr -d ' ')
d="$1/luoke-engine-{version}-macos-arm64"
mkdir -p "$d"
printf '#!/bin/sh\\n# build %s\\n[ "$1" = --version ] && echo {version}\\n' "$n" > "$d/luoke-engine"
chmod 755 "$d/luoke-engine"
for f in LICENSE NOTICE THIRD-PARTY-PACKAGES.txt THIRD-PARTY-LICENSES.txt; do echo x > "$d/$f"; done
""")
        git(self.d, "init", "-q", "-b", "main", src)
        git(src, "add", "-A")
        git(src, "commit", "-q", "-m", "engine")
        return src, git(src, "rev-parse", "HEAD")

    def n_builds(self):
        if not os.path.exists(self.builds):
            return 0
        with open(self.builds) as f:
            return len(f.read().splitlines())


class EngineBuildTest(Base):
    def test_eval_and_build_share_one_build(self):
        """评测时编好的那份带 built.json；build 阶段（bundled_engine_env）沿用它，不再编"""
        src, commit = self.engine_repo()
        out = os.path.join(self.d, "out")
        built = rel.prepare_bundled_engine(src, "0.1.0", commit, out)
        exe = os.path.join(built, "luoke-engine")
        with open(os.path.join(out, "engine.noindex", "built.json")) as f:
            self.assertEqual(json.load(f), {"version": "0.1.0", "commit": commit, "sha256": rel.download.sha256_file(exe)})
        self.assertEqual(rel.built_engine_problem(exe, "0.1.0", commit), "")
        env = rel.bundled_engine_env(src, recipe("luoke-engine-0.1.0", commit), out)
        self.assertEqual(env, {"LUOKE_ENGINE_PKG": built, "LUOKE_ENGINE_VERSION": "0.1.0"})
        self.assertEqual(self.n_builds(), 1)
        # 程序被换过：哈希对不上，重编
        with open(exe, "a") as f:
            f.write("# changed\n")
        self.assertIn("哈希", rel.built_engine_problem(exe, "0.1.0", commit))
        rel.prepare_bundled_engine(src, "0.1.0", commit, out)
        self.assertEqual(self.n_builds(), 2)
        # 源码照样每次核：有改动就停，不拿编好的那份混过去
        with open(os.path.join(src, "extra.txt"), "w") as f:
            f.write("x")
        with self.assertRaises(SystemExit):
            rel.prepare_bundled_engine(src, "0.1.0", commit, out)

    def test_build_stops_when_the_bundled_engine_is_not_the_evaluated_one(self):
        """证据记评测跑的程序的 sha256（built.json 里的）；打包时编好的目录被清掉、重编了，程序就不是评过的那份：对不上"""
        src, commit = self.engine_repo()
        out = os.path.join(self.d, "out")
        exe = os.path.join(rel.prepare_bundled_engine(src, "0.1.0", commit, out), "luoke-engine")
        sha = rel.built_engine_sha256(exe)
        self.assertEqual(sha, rel.download.sha256_file(exe))
        ev = {("t", "k", "128"): {"engine_sha256": sha}, ("t", "k", "32"): {"engine_sha256": sha}}
        env = rel.bundled_engine_env(src, recipe("luoke-engine-0.1.0", commit), out)       # 沿用评过的那份
        self.assertEqual(rel.evaluated_engine_problem(ev, os.path.join(env["LUOKE_ENGINE_PKG"], "luoke-engine")), "")
        shutil.rmtree(os.path.join(out, "engine.noindex"))
        env = rel.bundled_engine_env(src, recipe("luoke-engine-0.1.0", commit), out)       # 目录没了：重编
        self.assertEqual(self.n_builds(), 2)
        why = rel.evaluated_engine_problem(ev, os.path.join(env["LUOKE_ENGINE_PKG"], "luoke-engine"))
        self.assertIn(sha[:12], why)
        self.assertIn(rel.download.sha256_file(exe)[:12], why)
        # 沿用、拷来的证据（reused_from）和没记哈希的旧证据不核；这一版自己评的几份对不上也停
        self.assertEqual(rel.evaluated_engine_problem({("t", "k", "128"): {"engine_sha256": sha, "reused_from": "internal-1201"},
                                                       ("u", "k", "128"): {}}, exe), "")
        self.assertNotEqual(rel.evaluated_engine_problem({("t", "k", "128"): {"engine_sha256": rel.download.sha256_file(exe)},
                                                          ("u", "k", "128"): {"engine_sha256": sha}}, exe), "")
        self.assertIn("不在", rel.evaluated_engine_problem(ev, exe + "-x"))

    def test_built_engine_problems(self):
        src, commit = self.engine_repo()
        out = os.path.join(self.d, "out")
        exe = os.path.join(rel.prepare_bundled_engine(src, "0.1.0", commit, out), "luoke-engine")
        self.assertIn("0.2.0", rel.built_engine_problem(exe, "0.2.0", commit))           # 不是这一版
        self.assertIn(C2[:7], rel.built_engine_problem(exe, "0.1.0", C2))                # 不是按钉的提交编的
        self.assertIn("不在", rel.built_engine_problem(exe + "-x", "0.1.0", commit))
        stamp = os.path.join(out, "engine.noindex", "built.json")
        with open(stamp) as f:
            s = json.load(f)
        with open(stamp, "w") as f:
            json.dump(dict(s, version="0.0.9"), f)
        self.assertIn("0.0.9", rel.built_engine_problem(exe, "0.1.0", commit))
        os.remove(stamp)
        self.assertIn("built.json", rel.built_engine_problem(exe, "0.1.0", commit))
        # built.json 对、程序自己说的版本不对（改了程序又改了哈希）
        with open(exe, "w") as f:
            f.write("#!/bin/sh\necho 0.0.9\n")
        with open(stamp, "w") as f:
            json.dump(dict(s, sha256=rel.download.sha256_file(exe)), f)
        self.assertIn("它说自己是 0.0.9", rel.built_engine_problem(exe, "0.1.0", commit))


class StageEvalTest(Base):
    """eval 阶段：oMLX 照配方 engine.app 起（和以前一样），螺壳引擎起 --engine-bin 那份"""

    def run_eval(self, rcp, a_extra, tag="internal-1202"):
        root = os.path.join(self.d, "root")
        repo = os.path.join(root, "luoke-ime")
        os.makedirs(repo, exist_ok=True)
        with open(os.path.join(repo, "m.json"), "w") as f:
            json.dump({"version": "0.1.0"}, f)
        with open(os.path.join(repo, "set.tsv"), "w") as f:
            f.write("a\tb\n")
        spec = {"accessory": "luoke-ime", "repo": "../luoke-ime", "version": {"manifest": "m.json"}, "command": ["true"],
                "summary": "ime-rerank-stdout", "evalset": "set.tsv", "hard": "x"}
        hubs = []

        class Hub:
            def __init__(self, paths, recipe_path, recipe_, tier, model_source, **kw):
                hubs.append(kw)
                self.env = os.path.join(root, "lab", tier)
                self.hub_log = os.path.join(self.env, "logs", "hub.log")
                self.sock = "/nonexistent.sock"
                self.ready = {}

            def start(self):
                return {"base": "qwen3.5-9b-4bit", "phase": "running"}

            def stop(self):
                pass
        a = types.SimpleNamespace(tasks="luoke-ime.rerank", tiers="128", template="x.json", model_source=root, ime_corpus="",
                                  repo_override={"luoke-ime": repo}, keep_accessory_results=False, **a_extra)
        with unittest.mock.patch.object(rel, "ROOT", root), unittest.mock.patch.object(rel, "LabHub", Hub), \
                unittest.mock.patch.object(rel, "run_watched", lambda *x, **k: rel.EvalResult(0, RERANK_OUT, "")), \
                unittest.mock.patch.object(rel, "machine_summary", lambda: {}), \
                unittest.mock.patch.object(rel, "load_evals", lambda: {"luoke-ime.rerank": spec}), \
                unittest.mock.patch.object(rel.lab_config, "PATH", os.path.join(root, "no-lab.json")):
            paths = rel.Paths(tag)
            rel.stage_eval(a, paths, rcp)
            ev = rel.load_evidence(paths.rec)
        return hubs, next(iter(ev.values())) if ev else None

    def omlx_app(self, rcp):
        app = os.path.join(self.d, "oMLX.app")
        os.makedirs(os.path.join(app, "Contents"), exist_ok=True)
        with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
            plistlib.dump({"CFBundleShortVersionString": rcp.engine["version"].replace("omlx-", "")}, f)
        rcp.engine = dict(rcp.engine, app=app)
        return rcp

    def test_omlx_recipe_runs_as_before(self):
        rcp = self.omlx_app(recipe("omlx-0.7.2"))
        hubs, ev = self.run_eval(rcp, {})
        self.assertEqual(hubs, [{}])                    # LabHub 的参数和以前一样，不带引擎
        self.assertEqual((ev["engine_actual"], ev["engine"]), ("omlx-0.7.2", "omlx-0.7.2"))
        self.assertNotIn("engine_commit", ev)
        self.assertNotIn("engine_sha256", ev)
        # oMLX 的配方给了 --engine-bin：停，不悄悄不用它
        with self.assertRaises(SystemExit):
            self.run_eval(rcp, {"engine_bin": "/nonexistent"}, tag="internal-1202-4")
        # 装的 oMLX 不是配方的版本：照旧不评
        with open(os.path.join(rcp.engine["app"], "Contents", "Info.plist"), "wb") as f:
            plistlib.dump({"CFBundleShortVersionString": "0.7.3"}, f)
        with self.assertRaises(SystemExit):
            self.run_eval(rcp, {}, tag="internal-1202-2")

    def test_luoke_engine_recipe_runs_the_built_engine(self):
        src, commit = self.engine_repo()
        exe = os.path.join(rel.prepare_bundled_engine(src, "0.1.0", commit, os.path.join(self.d, "out")), "luoke-engine")
        hubs, ev = self.run_eval(recipe("luoke-engine-0.1.0", commit), {"engine_bin": exe})
        self.assertEqual(hubs, [{"engine_bin": exe}])
        self.assertEqual((ev["engine_actual"], ev["engine"], ev["engine_commit"]), ("luoke-engine-0.1.0", "luoke-engine-0.1.0", commit))
        self.assertEqual(ev["engine_sha256"], rel.download.sha256_file(exe))
        # 不是按钉的提交编的、没给引擎：不评
        for extra in ({"engine_bin": exe}, {}):
            with self.assertRaises(SystemExit, msg=extra):
                self.run_eval(recipe("luoke-engine-0.1.0", C2 if extra else commit), extra, tag="internal-1202-3")
        # 没给 --engine-bin、给了引擎源码：在这里现编（放在这一版的 engine.noindex，build 阶段接着用）
        a = types.SimpleNamespace(engine_bin="", repo_override={"luoke-engine": src})
        paths = types.SimpleNamespace(out=os.path.join(self.d, "out2"))
        got = rel.eval_engine(a, paths, recipe("luoke-engine-0.1.0", commit))
        built = os.path.join(paths.out, "engine.noindex", "luoke-engine-0.1.0-macos-arm64", "luoke-engine")
        self.assertEqual(got, (built, "luoke-engine-0.1.0", commit, rel.download.sha256_file(built)))

    def test_lab_hub_starts_the_bundled_engine(self):
        """实验室实例：螺壳引擎的配方带 --bundled-engine 和版本（主控只在配方要的正是这一版时用它）；oMLX 的命令和以前一样"""
        cmds = []

        class Gone:
            returncode = 1

            def __init__(self, cmd, **kw):
                cmds.append(cmd)

            def poll(self):
                return 1
        paths = types.SimpleNamespace(out=self.d, release="internal-1202")
        with unittest.mock.patch.object(rel.subprocess, "Popen", Gone):
            for rcp, kw in ((recipe("omlx-0.7.2"), {}), (recipe("luoke-engine-0.1.0", C1), {"engine_bin": "/x/luoke-engine"})):
                with self.assertRaises(SystemExit):
                    rel.LabHub(paths, "t.json", rcp, "128", self.d, **kw).start()
        omlx, luoke = cmds
        self.assertNotIn("--bundled-engine", omlx)
        self.assertEqual(omlx[-2:], ["--socket", omlx[-1]])
        self.assertEqual(luoke[:len(omlx)], omlx)
        self.assertEqual(luoke[len(omlx):], ["--bundled-engine", "/x/luoke-engine", "--bundled-engine-version", "0.1.0"])


class DiffTest(Base):
    """和上一版比：换了一种引擎的格子照样比总分（降过容差算回退，原因写明引擎换了，--accept 放行；升了放行），报告写明；同一种引擎照旧比"""

    def ev(self, engine, score, commit=None, hard_ok=True):
        d = {"task": "t", "model": "m", "tiers": ["128"], "score": score, "score_max": 100, "hard_ok": hard_ok,
             "evalset": {"sha256": "s"}, "engine_actual": engine, "engine": engine}
        if commit:
            d["engine_commit"] = commit
        return d

    def test_judge(self):
        spec = {"tolerance": 1}
        omlx, omlx2 = self.ev("omlx-0.7.2", 80), self.ev("omlx-0.7.3", 70)
        luoke = self.ev("luoke-engine-0.1.2", 70, C1)
        # oMLX 对 oMLX（换了版本也一样）：和以前一样比总分
        self.assertEqual(rel.judge(omlx2, omlx, spec), {"verdict": "regression", "reasons": ["总分 70 比上次 80 低，超过容差 1"]})
        # oMLX → 螺壳引擎、降过容差：回退，原因写明引擎换了（底线是 0 或没有的任务靠它挡大跌）
        self.assertEqual(rel.judge(luoke, omlx, spec),
                         {"verdict": "regression", "reasons": ["引擎换了（oMLX 0.7.2 → 螺壳引擎 0.1.2（1111111））",
                                                               "总分 70 比上次 80 低，超过容差 1（引擎换了：看过 diff.md 确认是引擎的差别，再加 --accept 放行）"]})
        self.assertEqual(rel.judge(luoke, omlx, {"tolerance": 1, "floor": 0})["verdict"], "regression")
        # 在容差里、升了：放行，照样写明引擎换了
        self.assertEqual(rel.judge(self.ev("luoke-engine-0.1.2", 79, C1), omlx, spec),
                         {"verdict": "pass", "reasons": ["引擎换了（oMLX 0.7.2 → 螺壳引擎 0.1.2（1111111））"]})
        self.assertEqual(rel.judge(self.ev("omlx-0.7.2", 95), luoke, spec),
                         {"verdict": "pass", "reasons": ["引擎换了（螺壳引擎 0.1.2（1111111） → oMLX 0.7.2）"]})
        self.assertEqual(rel.judge(self.ev("omlx-0.7.2", 60), luoke, spec)["verdict"], "regression")
        # 硬性条目照常判
        self.assertEqual(rel.judge(self.ev("luoke-engine-0.1.2", 90, C1, hard_ok=False), omlx, spec)["verdict"], "fail")
        # 螺壳引擎换了提交：照常比，写明引擎变了
        j = rel.judge(self.ev("luoke-engine-0.1.2", 60, C2), luoke, spec)
        self.assertEqual(j["verdict"], "regression")
        self.assertEqual(j["reasons"][0], "引擎 螺壳引擎 0.1.2（1111111） → 螺壳引擎 0.1.2（2222222）（同一种引擎，照常比总分）")
        self.assertEqual(rel.judge(self.ev("luoke-engine-0.1.2", 70, C1), luoke, spec), {"verdict": "pass", "reasons": []})

    def test_diff_report_says_the_engine_changed(self):
        key = ("t", "k", "128")
        tpl = {"tasks": {"t": {}}, "assignment": {"128": {}}}
        with unittest.mock.patch.object(rel.support, "previous", lambda *a: {}):
            md, verdict, _ = rel.diff_report("internal-1203", "internal-1202", {key: self.ev("luoke-engine-0.1.2", 50, C1)},
                                             {key: self.ev("omlx-0.7.2", 90)}, {"t": {"tolerance": 1}}, tpl)
            self.assertEqual(verdict, "regression")
            self.assertEqual(md.splitlines()[2], "引擎换了（oMLX 0.7.2 → 螺壳引擎 0.1.2（1111111））：这些格子的总分照样和上一版比，"
                                                 "降过容差算回退，看过报告确认是引擎的差别再加 --accept 放行；硬性条目、底线和支持台账照常判。")
            self.assertIn("| 回退 |", md)
            md, verdict, _ = rel.diff_report("internal-1203", "internal-1202", {key: self.ev("luoke-engine-0.1.2", 95, C1)},
                                             {key: self.ev("omlx-0.7.2", 90)}, {"t": {"tolerance": 1}}, tpl)
            self.assertEqual(verdict, "pass")
            self.assertIn("引擎换了", md)
            md, verdict, _ = rel.diff_report("internal-1203", "internal-1202", {key: self.ev("omlx-0.7.2", 50)},
                                             {key: self.ev("omlx-0.7.2", 90)}, {"t": {"tolerance": 1}}, tpl)
            self.assertEqual(verdict, "regression")
            self.assertNotIn("引擎", md)


    def test_stage_diff_stops_on_an_engine_switch_drop_until_accepted(self):
        """换了引擎、总分大跌（底线 0）：diff 阶段停下；看过报告加 --accept 放行"""
        root = os.path.join(self.d, "root")

        def write(release, d):
            ev = os.path.join(root, "releases", release, "evidence")
            os.makedirs(ev, exist_ok=True)
            with open(os.path.join(ev, "t.k.128.json"), "w", encoding="utf-8") as f:
                json.dump(dict(d, combo={"key": "k", "model": "m", "tiers": ["128"], "params": {}}, tier_run="128"), f)
        write("internal-1202", self.ev("omlx-0.7.2", 90))
        write("internal-1203", self.ev("luoke-engine-0.1.2", 20, C1))
        tpl = os.path.join(self.d, "tpl.json")
        with open(tpl, "w") as f:
            json.dump({"tasks": {"t": {}}, "assignment": {"128": {}}}, f)
        with unittest.mock.patch.object(rel, "ROOT", root), unittest.mock.patch.object(rel.support, "previous", lambda *a: {}), \
                unittest.mock.patch.object(rel, "load_evals", lambda: {"t": {"tolerance": 1, "floor": 0}}):
            paths = rel.Paths("internal-1203")
            with self.assertRaises(SystemExit) as cm:
                rel.stage_diff(types.SimpleNamespace(prev="internal-1202", template=tpl, accept=False), paths)
            self.assertEqual(cm.exception.code, 2)
            rel.stage_diff(types.SimpleNamespace(prev="internal-1202", template=tpl, accept=True), paths)
            with open(paths.diff, encoding="utf-8") as f:
                self.assertIn("结论：有总分回退", f.read())


class InternalBuildTest(Base):
    def test_check_engine_eval_only_stops_what_cannot_run(self):
        omlx, engine = self.template("omlx-0.7.2", name="omlx.json"), self.template("luoke-engine-0.1.0", C1)
        for no_eval in (False, True):
            ib.check_engine_eval(omlx, no_eval)
            ib.check_engine_eval(engine, no_eval)        # 内部版、beta、候选版都照常评（不再要 --no-eval）
        bad = self.template("luoke-engine-0.1.0", "abc", name="bad.json")
        with self.assertRaises(SystemExit):              # 没钉完整的提交：评测和打包都编不了
            ib.check_engine_eval(bad, False)
        ib.check_engine_eval(bad, True)                  # 不评测时这里不管（打包冻结时照旧停）
        old = os.path.join(self.d, "old-core")
        os.makedirs(os.path.join(old, "luoke_core"))
        with open(os.path.join(old, "luoke_core", "__main__.py"), "w") as f:
            f.write("# a core that cannot start the bundled engine\n")
        with unittest.mock.patch.object(ib, "ROOT", old):
            with self.assertRaises(SystemExit):
                ib.check_engine_eval(engine, False)
            ib.check_engine_eval(omlx, False)
            ib.check_engine_eval(engine, True)
            # 只在注释、帮助文字里提到不算：要真有 add_argument("--bundled-engine-version", …)
            with open(os.path.join(old, "luoke_core", "__main__.py"), "w") as f:
                f.write('# TODO: --bundled-engine-version\nimport argparse\nap = argparse.ArgumentParser()\n'
                        'ap.add_argument("--bundled-engine", help="see --bundled-engine-version")\n')
            with self.assertRaises(SystemExit):
                ib.check_engine_eval(engine, False)
            with open(os.path.join(old, "luoke_core", "__main__.py"), "a") as f:
                f.write('ap.add_argument("--bundled-engine-version", default=None)\n')
            ib.check_engine_eval(engine, False)

    def test_eval_args(self):
        base = ["tools/release.py", "--release", "internal-1202", "--stage", "eval", "--tiers", "128", "--tasks", "a,b", "--template", "t.json",
                "--model-source", "/m", "--ime-corpus", "/c", "--repo", "luoke-mem=/s/luoke-mem"]
        self.assertEqual(ib.eval_args("internal-1202", "128", ["a", "b"], "t.json", "/m", "/c", {"luoke-mem": "/s/luoke-mem"}), base)
        self.assertEqual(ib.eval_args("internal-1202", "128", ["a", "b"], "t.json", "/m", "/c", {"luoke-mem": "/s/luoke-mem"}, ""), base)
        self.assertEqual(ib.eval_args("internal-1202", "128", ["a", "b"], "t.json", "/m", "/c", {"luoke-mem": "/s/luoke-mem"}, "/e/luoke-engine"),
                         base + ["--engine-bin", "/e/luoke-engine"])

    def test_eval_engine_is_built_once(self):
        calls = []

        def prepare(src, version, commit, out):
            calls.append((src, version, commit, out))
            return os.path.join(out, "engine.noindex", "luoke-engine-0.1.0-macos-arm64")
        with unittest.mock.patch.dict(ib.EVAL_ENGINE, clear=True), unittest.mock.patch.object(ib, "log", lambda m: None):
            self.assertEqual(ib.eval_engine_bin(), "")       # oMLX 的配方
            ib.EVAL_ENGINE.update(template=self.template("luoke-engine-0.1.0", C1), out="/o")
            with unittest.mock.patch.object(ib, "freeze_engine", lambda t: "/frozen"), \
                    unittest.mock.patch.object(ib.release, "prepare_bundled_engine", prepare):
                ts = [threading.Thread(target=ib.eval_engine_bin) for _ in range(4)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join()
                self.assertEqual(ib.eval_engine_bin(), "/o/engine.noindex/luoke-engine-0.1.0-macos-arm64/luoke-engine")
        self.assertEqual(calls, [("/frozen", "0.1.0", C1, "/o")])

    def run_remote(self, engine_bin):
        rsyncs, ssh = [], []

        def run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, "/remote-home\n" if cmd[-1] == "echo $HOME" else "", "")

        def sub_run(cmd, **kw):
            ssh.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        os.makedirs(os.path.join(self.d, "recipes"), exist_ok=True)
        m = {"host": "box", "core": "luoke-coexist/core", "repos": {"luoke-mem": "luoke-coexist/internal/luoke-mem"}, "extra_sync": {},
             "engine_app": "/Applications/oMLX.app", "models": "models", "corpus": "c/corpus.tsv"}
        with unittest.mock.patch.object(ib, "MACHINES", {"16": m}), unittest.mock.patch.object(ib, "ROOT", self.d), \
                unittest.mock.patch.object(ib, "rsync", lambda s, d, e=(): rsyncs.append((s, d))), \
                unittest.mock.patch.object(ib, "run", run), unittest.mock.patch.object(ib, "stop_remote_eval", lambda h: None), \
                unittest.mock.patch.object(ib.subprocess, "run", sub_run), unittest.mock.patch.object(ib, "log", lambda m: None), \
                unittest.mock.patch.object(ib.release, "load_evals", lambda: {"t": {}}), \
                unittest.mock.patch.object(ib, "eval_engine_bin", lambda: engine_bin):
            ib.eval_remote("internal-1202", "16", ["t"], {"luoke-mem": "/frozen/luoke-mem"}, self.template("omlx-0.7.2"), C1)
        return rsyncs, next(c[-1] for c in ssh if "tools/release.py" in c[-1])

    def test_remote_eval_gets_the_same_engine(self):
        rsyncs, cmd = self.run_remote("")
        self.assertNotIn("--engine-bin", cmd)
        self.assertNotIn("luoke-engine-build", " ".join(d for _s, d in rsyncs))
        built = "/rel/internal-1202/engine.noindex"
        rsyncs, cmd = self.run_remote(f"{built}/luoke-engine-0.1.0-macos-arm64/luoke-engine")
        self.assertIn((built, "box:luoke-coexist/internal/luoke-engine-build"), rsyncs)        # 连同 built.json 拷过去
        self.assertIn("'--engine-bin' '/remote-home/luoke-coexist/internal/luoke-engine-build/luoke-engine-0.1.0-macos-arm64/luoke-engine'", cmd)

    def test_reusable_needs_the_same_engine(self):
        """沿用上一版的证据：引擎版本要是配方的；螺壳引擎还要是同一个提交"""
        src = os.path.join(self.d, "luoke-mem")
        os.makedirs(src)
        with open(os.path.join(src, "set.json"), "w") as f:
            f.write("{}")
        spec = {"accessory": "luoke-mem", "command": ["x"], "evalset": "set.json"}

        def old(engine, commit=None):
            d = {"accessory_commit": "a", "hub_commit": "h", "engine_actual": engine, "evalset": {"path": "set.json", "sha256": "s"},
                 "eval_spec_sha256": rel.sha256_text(json.dumps(spec, sort_keys=True, ensure_ascii=False))}
            return dict(d, engine_commit=commit) if commit else d
        with unittest.mock.patch.object(ib, "unchanged_since", lambda *a, **k: True):
            def ok(o, r):
                return ib.reusable(o, spec, {"luoke-mem": src}, {"luoke-mem": "a", "luoke-core": "c"}, r, ignore_hub=True)
            self.assertTrue(ok(old("omlx-0.7.2"), recipe("omlx-0.7.2")))
            self.assertFalse(ok(old("omlx-0.7.2"), recipe("luoke-engine-0.1.2", C1)))     # 换了引擎：重评
            self.assertTrue(ok(old("luoke-engine-0.1.2", C1), recipe("luoke-engine-0.1.2", C1)))
            self.assertFalse(ok(old("luoke-engine-0.1.2", C1), recipe("luoke-engine-0.1.2", C2)))   # 同一个版本号换了提交
            self.assertFalse(ok(old("luoke-engine-0.1.2"), recipe("luoke-engine-0.1.2", C1)))


class ResumeAfterRebuildTest(Base):
    """续跑时编好的引擎被清掉、重编了：plan_eval 拿现在这份的 sha256 核这一版先前评的证据，用旧的那份评的格子重评；
    没变的照旧留着；绕过计划直接打包，build 阶段照旧停（兜底）。"""
    TAG, PREV, TIER = "internal-1203", "internal-1202", "128"

    def setUp(self):
        super().setUp()
        self.evals = rel.load_evals()
        tpl = os.path.join(ROOT, "recipes", "dev.json")
        combos = rel.plan_combos(Recipe.load(tpl), [self.TIER], [t for t in self.evals if not t.startswith("_")])
        seen: dict = {}
        for (task, key), c in combos.items():
            if c["model"] == Recipe.load(tpl).base_for(self.TIER) and task not in seen:
                seen[task] = (key, c)
        self.cells = list(seen.items())[:4]
        self.assertEqual(len(self.cells), 4)
        self.tpl = tpl
        self.root = os.path.join(self.d, "core")
        self.ev_dir = os.path.join(self.root, "releases", self.TAG, "evidence")
        os.makedirs(self.ev_dir)

    def write(self, task, sha, release=None, **extra):
        key, c = dict(self.cells)[task]
        d = {"release": release or self.TAG, "task": task, "tier_run": self.TIER, "score": 1, "score_max": 1, "hard_ok": True,
             "combo": {"key": key, "model": c["model"], "base": c["base"], "tiers": c["tiers"], "params": c["params"]}, **extra}
        if sha:
            d["engine_sha256"] = sha
        ev_dir = os.path.join(self.root, "releases", release, "evidence") if release else self.ev_dir
        os.makedirs(ev_dir, exist_ok=True)
        with open(os.path.join(ev_dir, f"{task}.{key.replace(':', '.')}.{self.TIER}.json"), "w", encoding="utf-8") as f:
            json.dump(d, f)

    def plan(self, sha, only=None):
        with unittest.mock.patch.object(ib, "ROOT", self.root), unittest.mock.patch.object(ib, "log", lambda m: None), \
                unittest.mock.patch.object(ib, "reusable", lambda *a, **k: True):
            to_run, reused, deferred, canary = ib.plan_eval(self.TAG, {}, {r: "/s" for r in {s["accessory"] for s in self.evals.values()
                                                                                              if isinstance(s, dict) and "accessory" in s}},
                                                            self.PREV, self.tpl, [self.TIER], self.evals, only=only or [t for t, _ in self.cells],
                                                            engine_sha256=sha)
        self.assertEqual(canary, {})
        self.reused = sorted(x["task"] for _t, x in reused)
        self.deferred = deferred
        return {t: sorted(v) for t, v in to_run.items()}

    def test_resume_after_rebuild_reevaluates_only_the_old_sha_cells(self):
        src, commit = self.engine_repo()
        out = os.path.join(self.d, "out")
        exe = os.path.join(rel.prepare_bundled_engine(src, "0.1.0", commit, out), "luoke-engine")
        old = rel.built_engine_sha256(exe)
        (a, _), (b, _), (c, _), (d, _) = self.cells
        self.write(a, old)
        self.write(b, old)
        self.write(c, "0" * 64, release=self.PREV)          # 上一版评的（另一份程序）
        self.write(c, "0" * 64, reused_from=self.PREV)      # 这一版沿用、拷来的：不按这一版的引擎核，照 #287 的规矩走上一版那条
        self.write(d, "")                                   # 没记这个字段的旧证据：照旧
        self.assertEqual(self.plan(old), {})               # 引擎没重编：全留着
        self.assertEqual(self.reused, [c])
        self.assertEqual(self.plan(""), {})                # oMLX 的配方（没有 sha）：不核
        shutil.rmtree(os.path.join(out, "engine.noindex"))
        exe = os.path.join(rel.prepare_bundled_engine(src, "0.1.0", commit, out), "luoke-engine")     # 续跑：目录没了，重编
        new = rel.built_engine_sha256(exe)
        self.assertNotEqual(new, old)
        self.assertEqual(self.plan(new), {self.TIER: sorted([a, b])})
        self.assertEqual(self.reused, [c])
        # 绕过计划、旧的格子没重评就打包：build 阶段照旧对不上、停
        ev = rel.load_evidence(os.path.join(self.root, "releases", self.TAG))
        self.assertIn(old[:12], rel.evaluated_engine_problem(ev, exe))
        # 重评了（证据记现在这份）：计划没有要跑的，build 阶段核得上
        self.write(a, new)
        self.write(b, new)
        self.assertEqual(self.plan(new), {})
        self.assertEqual(rel.evaluated_engine_problem(rel.load_evidence(os.path.join(self.root, "releases", self.TAG)), exe), "")

    def test_stale_cell_is_rerun_even_when_it_would_be_deferred(self):
        """用旧引擎评的格子不挪到发布后：留着它 build 阶段就过不去"""
        (a, _), (b, _), _c, _d = self.cells
        self.write(a, "1" * 64)
        self.write(b, "2" * 64)
        with unittest.mock.patch.object(ib, "closed_cant_open", lambda *a, **k: True):
            self.assertEqual(self.plan("2" * 64, only=[a, b]), {self.TIER: [a]})
            self.assertEqual(self.deferred, [])
        self.assertFalse(ib.stale_engine({"engine_sha256": "1" * 64}, ""))
        self.assertFalse(ib.stale_engine({}, "2" * 64))
        self.assertTrue(ib.stale_engine({"engine_sha256": "1" * 64}, "2" * 64))

    def test_main_builds_the_engine_before_planning_and_build_keeps_the_check(self):
        with open(os.path.join(ROOT, "tools", "internal_build.py"), encoding="utf-8") as f:
            main_src = f.read().split("def main()", 1)[1]
        sha_at = main_src.index("engine_sha = release.built_engine_sha256(eval_engine_bin())")
        self.assertLess(main_src.index("EVAL_ENGINE.update("), sha_at)
        self.assertLess(sha_at, main_src.index("plan_eval(a.tag, pins, src, eval_from,"))
        self.assertIn("engine_sha256=engine_sha)", main_src)
        import inspect
        build_src = inspect.getsource(rel.stage_build)
        self.assertLess(build_src.index("evaluated_engine_problem("), build_src.index("要打进主控的螺壳引擎不是评测过的那份"))


if __name__ == "__main__":
    unittest.main()
