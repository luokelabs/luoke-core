"""引擎包是螺壳引擎（luoke-engine）时：引擎和三个工作进程起的都是那一个可执行文件。"""
import os
import tempfile
import unittest

from luoke_core.engine import LUOKE_ENGINE_SERVE_ARGS, Engine, engine_package, is_engine_version, native_engine, drop_flag
from luoke_core.scorer import EmbedWorker, ScoreWorker, TranscribeWorker

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def package(root: str, name: str, binary: str) -> str:
    app = os.path.join(root, name)
    os.makedirs(os.path.join(app, "Contents", "MacOS"))
    open(os.path.join(app, "Contents", "MacOS", binary), "w").close()
    return app


class NativeEngineTest(unittest.TestCase):
    def test_native_package_is_detected(self):
        with tempfile.TemporaryDirectory() as d:
            native = package(d, "LuokeEngine.app", "luoke-engine")
            omlx = package(d, "oMLX.app", "omlx-cli")
            self.assertEqual(native_engine(native), os.path.join(native, "Contents", "MacOS", "luoke-engine"))
            self.assertIsNone(native_engine(omlx))
            self.assertIsNone(native_engine(os.path.join(d, "missing.app")))
            self.assertEqual(Engine(native, os.path.join(d, "b"), d, 8).cli, os.path.join(native, "Contents", "MacOS", "luoke-engine"))
            self.assertEqual(Engine(omlx, os.path.join(d, "b"), d, 8).cli, os.path.join(omlx, "Contents/MacOS/omlx-cli"))

    def test_recipe_version_names_the_package(self):
        self.assertEqual(engine_package("luoke-engine-0.1.0"),
                         {"app": "LuokeEngine.app", "bundle_id": "ai.luoke.engine", "name": "螺壳引擎", "max_body": 8 << 20,
                          "version": "0.1.0"})
        self.assertEqual(engine_package("omlx-0.7.2"), {"app": "oMLX.app", "bundle_id": "app.omlx", "name": "oMLX", "max_body": 32 << 20,
                                                           "version": "0.7.2"})
        self.assertEqual(engine_package("0.7.0")["app"], "oMLX.app")          # 早期没有前缀的配方
        self.assertTrue(is_engine_version("omlx-0.7.0") and is_engine_version("luoke-engine-0.1.0"))
        self.assertFalse(is_engine_version("notes"))

    def test_workers_start_the_engine_subcommands(self):
        exe = "/x/LuokeEngine.app/Contents/MacOS/luoke-engine"
        self.assertEqual(ScoreWorker("", "", "/m/score", 16, cache_mb=1024, native=exe)._argv(),
                         [exe, "score-worker", "/m/score", "--snapshots", "16", "--cache-mb", "1024"])
        self.assertEqual(EmbedWorker("", "", "/m/embed", cache_mb=512, native=exe)._argv(), [exe, "embed-worker", "/m/embed", "--cache-mb", "512"])
        self.assertEqual(EmbedWorker("", "", "/m/embed", cache_mb=512, media=True, native=exe)._argv(),
                         [exe, "embed-worker", "/m/embed", "--cache-mb", "512", "--media"])
        self.assertEqual(TranscribeWorker("", "", "/m/asr", cache_mb=512, native=exe)._argv(), [exe, "transcribe-worker", "/m/asr", "--cache-mb", "512"])

    def test_python_workers_are_unchanged_without_it(self):
        argv = ScoreWorker("/p/python3", "/p/site", "/m/score", 8, cache_mb=256)._argv()
        self.assertEqual(argv[:2], ["/p/python3", "-B"])
        self.assertTrue(argv[2].endswith("score_worker.py"))
        self.assertEqual(argv[3:], ["/m/score", "--snapshots", "8", "--cache-mb", "256"])
        self.assertTrue(EmbedWorker("/p/python3", "/p/site", "/m/e", media=True)._argv()[-1] == "--media")
        self.assertTrue(TranscribeWorker("/p/python3", "/p/site", "/m/a")._argv()[2].endswith("transcribe_worker.py"))


    def test_serve_args_default_only_for_the_native_engine(self):
        with tempfile.TemporaryDirectory() as d:
            native = package(d, "LuokeEngine.app", "luoke-engine")
            omlx = package(d, "oMLX.app", "omlx-cli")
            self.assertEqual(Engine(native, d, d, 8).serve_args, list(LUOKE_ENGINE_SERVE_ARGS))
            self.assertEqual(Engine(native, d, d, 8, serve_args=["--json-compact"]).serve_args, ["--json-compact"])     # 配方给了用配方的
            self.assertEqual(Engine(omlx, d, d, 8, serve_args=["--json-compact"]).serve_args, [])

    def test_engine_guard_follows_this_machines_memory(self):
        """开发配方：32、128 档的引擎上限按这台机器算 = min(内存 − 4 GB, Metal 默认工作集上限)，16 档写死 10"""
        import json
        from luoke_core import machine
        from luoke_core.recipe import Recipe, RecipeError
        r = Recipe.load(os.path.join(ROOT, "recipes", "dev.json"))
        self.assertEqual(r.tiers["16"]["guard_gb"], 10)
        self.assertEqual({t: r.tiers[t].get("guard_reserve_gb") for t in ("32", "128")}, {"32": 4, "128": 4})
        table = {16: ("16", 10), 24: ("32", 18.2), 32: ("32", 25.0), 48: ("32", 37.9), 64: ("128", 51.2),
                 128: ("128", 107.5), 256: ("128", 215.0)}
        for mem, (tier, gb) in table.items():
            with self.subTest(mem=mem):
                self.assertEqual(r.tier_for(mem), tier)
                self.assertEqual(r.guard_gb(tier, mem), gb)
                self.assertEqual(r.tier(tier, mem)["guard_gb"], gb)
                self.assertLessEqual(gb, machine.metal_cap_gb(mem))
        for mem, tier, gb in ((128, "32", 25.0), (64, "32", 25.0), (256, "32", 25.0), (24, "32", 18.2), (32, "128", 25.0)):
            with self.subTest(mem=mem, tier=tier):             # 选了别的档：内存封在那一档的标称内存，比档小的机器照真机
                self.assertEqual(r.guard_gb(tier, mem, at_tier=True), gb)
                self.assertEqual(r.tier(tier, mem, at_tier=True)["guard_gb"], gb)
        self.assertEqual(r.guard_gb("32", 128), 107.5)        # 不封顶时只看真机和 Metal 上限
        self.assertEqual(r.guard_gb("16", 128), 10)           # 写死的档不看机器
        self.assertEqual(r.guard_gb("16", 128, at_tier=True), 10)
        self.assertEqual(r.guard_gb("32", 3), 1.0)            # 算不出正数也不给 0（0 是不设上限）
        self.assertIs(r.tier("32"), r.tiers["32"])            # 不给内存：配方原样
        # 档里同时写 guard_gb 和 guard_reserve_gb、两个都不写、写负数、布尔值、字符串：配方不合法
        with open(os.path.join(ROOT, "recipes", "dev.json"), encoding="utf-8") as f:
            data = json.load(f)
        for change in ({"guard_gb": 24}, {"guard_reserve_gb": None}, {"guard_reserve_gb": -1}, {"guard_reserve_gb": True},
                       {"guard_reserve_gb": "4"}):
            d = json.loads(json.dumps(data))
            for k, v in change.items():
                if v is None:
                    d["tiers"]["32"].pop(k)
                else:
                    d["tiers"]["32"][k] = v
            with self.subTest(change=change), self.assertRaises(RecipeError):
                Recipe(d)
        d = json.loads(json.dumps(data))
        d["tiers"]["small"] = dict(d["tiers"].pop("32"))       # 按机器算的档，档名要是标称内存
        with self.assertRaises(RecipeError):
            Recipe(d)

    def test_release_recipe_keeps_fixed_guards(self):
        """出版配方写死的 guard_gb 照用，不管这台机器多大"""
        from luoke_core.recipe import Recipe, RecipeError
        r = Recipe.load(os.path.join(ROOT, "recipes", "beta0.json"))
        for mem, (tier, gb) in {16: ("16", 10), 24: ("32", 20), 48: ("32", 20), 64: ("128", 100), 256: ("128", 100)}.items():
            with self.subTest(mem=mem):
                self.assertEqual(r.tier_for(mem), tier)
                self.assertEqual(r.guard_gb(tier, mem), gb)
                self.assertEqual(r.tier(tier, mem)["guard_gb"], gb)
        self.assertEqual(r.guard_gb("32", 128, at_tier=True), 20)       # 选低档也照用写死的值

    def test_omlx_starts_with_the_computed_guard(self):
        """oMLX 也拿算出来的上限（带小数，oMLX 按正的小数收）：照常起来，命令行里是这个数，不带螺壳引擎的开关"""
        from luoke_core.recipe import Recipe, RecipeError
        guard = Recipe.load(os.path.join(ROOT, "recipes", "dev.json")).guard_gb("128", 64)
        self.assertEqual(guard, 51.2)
        with tempfile.TemporaryDirectory() as d:
            omlx = package(d, "oMLX.app", "omlx-cli")
            exe = os.path.join(omlx, "Contents", "MacOS", "omlx-cli")
            argv_log = os.path.join(d, "argv.txt")
            with open(exe, "w") as f:          # 照 oMLX 的命令行收 --memory-guard-gb（正的小数），答 /v1/models
                f.write(f"""#!/usr/bin/python3
import argparse, http.server, json, sys
def positive(v):
    x = float(v)
    if x <= 0:
        raise argparse.ArgumentTypeError(v)
    return x
p = argparse.ArgumentParser()
p.add_argument("cmd")
p.add_argument("--port", type=int)
p.add_argument("--memory-guard-gb", type=positive)
a, rest = p.parse_known_args()
open({argv_log!r}, "w").write(json.dumps({{"argv": sys.argv[1:], "guard": a.memory_guard_gb}}))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({{"data": []}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", a.port), H).serve_forever()
""")
            os.chmod(exe, 0o755)
            os.makedirs(os.path.join(d, "m"))
            e = Engine(omlx, os.path.join(d, "b"), os.path.join(d, "m"), guard)
            try:
                self.assertEqual(e.start(timeout=20), [])
                self.assertTrue(e.ready)
            finally:
                e.stop()
            import json
            with open(argv_log) as f:
                got = json.load(f)
            self.assertEqual(got["guard"], 51.2)
            self.assertEqual(got["argv"][got["argv"].index("--memory-guard-gb") + 1], "51.2")
            self.assertFalse(any(a in got["argv"] for a in LUOKE_ENGINE_SERVE_ARGS))

    def test_flags_the_engine_does_not_know_are_left_out(self):
        """763abf3 之前的引擎不认 --calibrate-drafts，传了就退出、日志写「不认识的参数：--calibrate-drafts」：去掉它再起"""
        self.assertEqual(drop_flag(["--draft-tokens", "16", "--calibrate-drafts", "--json-compact"], "--calibrate-drafts"),
                         ["--draft-tokens", "16", "--json-compact"])
        self.assertEqual(drop_flag(["--draft-tokens", "16", "--json-compact"], "--draft-tokens"), ["--json-compact"])
        with tempfile.TemporaryDirectory() as d:
            native = package(d, "LuokeEngine.app", "luoke-engine")
            e = Engine(native, d, d, 8)
            log = os.path.join(d, "engine.log")
            with open(log, "w") as f:
                f.write("x\n不认识的参数：--calibrate-drafts\n")
            self.assertEqual(e._unknown_serve_flag(log), "--calibrate-drafts")
            with open(log, "w") as f:
                f.write("不认识的参数：--base-path\n")          # 不是主控多给的开关：照常报引擎没起来
            self.assertIsNone(e._unknown_serve_flag(log))

if __name__ == "__main__":
    unittest.main()
