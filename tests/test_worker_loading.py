"""工作进程加载模型时不跑模型目录里的代码：加载前核 config.json（model_file、model_type），加载这一段套 loadguard.no_remote_code。
工作进程要 MLX，这里只查源码；loadguard 不依赖 MLX，照真的调；装了 transformers 时再用真的 transformers 核一遍行为。
  python3 -m unittest tests.test_worker_loading"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest

from luoke_core.worker import loadguard

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKER = os.path.join(ROOT, "luoke_core", "worker")


def source(name: str) -> str:
    with open(os.path.join(WORKER, name), encoding="utf-8") as f:
        return f.read()


class FakeAutoTokenizer:
    calls: list = []

    @classmethod
    def from_pretrained(cls, path, *args, **kwargs):
        cls.calls.append((cls, path, args, kwargs))
        return "tok"


class SubAutoTokenizer(FakeAutoTokenizer):       # from_pretrained 是继承来的，不在自己的 __dict__ 里
    pass


class ForceFalseTest(unittest.TestCase):
    def setUp(self):
        FakeAutoTokenizer.calls = []

    def test_forces_false_inside_and_restores_after(self):
        before = FakeAutoTokenizer.__dict__["from_pretrained"]
        with loadguard.no_remote_code([FakeAutoTokenizer]):
            self.assertEqual(FakeAutoTokenizer.from_pretrained("/m", trust_remote_code=True), "tok")      # 库里写死 True
            FakeAutoTokenizer.from_pretrained("/m", "x", use_fast=True)                                 # 没传的也补上 False
        self.assertEqual([c[3] for c in FakeAutoTokenizer.calls],
                         [{"trust_remote_code": False}, {"use_fast": True, "trust_remote_code": False}])
        self.assertEqual(FakeAutoTokenizer.calls[1][1:3], ("/m", ("x",)))
        self.assertIs(FakeAutoTokenizer.calls[0][0], FakeAutoTokenizer)
        self.assertIs(FakeAutoTokenizer.__dict__["from_pretrained"], before)        # 换回原来那个 classmethod
        FakeAutoTokenizer.from_pretrained("/m", trust_remote_code=True)
        self.assertEqual(FakeAutoTokenizer.calls[-1][3], {"trust_remote_code": True})   # 出了这一段不再改参数

    def test_restores_on_error_and_inherited_method(self):
        with self.assertRaises(RuntimeError):
            with loadguard.no_remote_code([SubAutoTokenizer]):
                SubAutoTokenizer.from_pretrained("/m", trust_remote_code=True)
                raise RuntimeError("load failed")
        self.assertIs(FakeAutoTokenizer.calls[0][0], SubAutoTokenizer)             # cls 还是子类
        self.assertEqual(FakeAutoTokenizer.calls[0][3], {"trust_remote_code": False})
        self.assertNotIn("from_pretrained", SubAutoTokenizer.__dict__)              # 原来是继承的：删掉，不留一份在子类上
        SubAutoTokenizer.from_pretrained("/m", trust_remote_code=True)
        self.assertEqual(FakeAutoTokenizer.calls[-1][3], {"trust_remote_code": True})

    def test_patch_installed_during_load_still_gets_false(self):
        """mlx-vlm 导入处理器模块时给 AutoProcessor 套一层：取当时的 .from_pretrained，setdefault True，再经 __func__ 往下接。"""
        class Auto(FakeAutoTokenizer):
            pass
        original = Auto.__dict__.get("from_pretrained")
        with loadguard.no_remote_code([Auto]):
            previous = Auto.from_pretrained

            @classmethod
            def patched(cls, path, **kwargs):
                kwargs.setdefault("trust_remote_code", True)
                return previous.__func__(cls, path, **kwargs)
            Auto.from_pretrained = patched
            Auto.from_pretrained("/m")
        Auto.from_pretrained("/m")                          # 那层留着（换回会把它丢了），它往下接的还是 False
        self.assertEqual([c[3] for c in FakeAutoTokenizer.calls], [{"trust_remote_code": False}] * 2)
        self.assertIsNone(original)


class RefuseDynamicTest(unittest.TestCase):
    def test_refuses_inside_and_restores_after(self):
        def real(*a, **k):
            return "imported"
        mod = types.SimpleNamespace(get_class_from_dynamic_module=real, get_cached_module_file=real, get_class_in_module=real)
        with loadguard.no_remote_code([], mod):
            for n in loadguard.DYNAMIC_LOADERS:
                with self.assertRaises(loadguard.RemoteCodeRefused):
                    getattr(mod, n)("x.Y", "/m")
        self.assertEqual([getattr(mod, n)() for n in loadguard.DYNAMIC_LOADERS], ["imported"] * 3)


class CheckModelDirTest(unittest.TestCase):
    def check(self, config, *args, **kwargs):
        with tempfile.TemporaryDirectory() as d:
            if config is not None:
                with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
                    f.write(config if isinstance(config, str) else json.dumps(config))
            return loadguard.check_model_dir(d, *args, **kwargs)

    def test_accepts_expected(self):
        cfg = {"model_type": "qwen3_5", "architectures": ["Qwen3_5ForConditionalGeneration"]}
        self.assertEqual(self.check(cfg, "qwen3_5", architectures=("Qwen3_5ForConditionalGeneration",)), cfg)
        self.assertEqual(self.check({"model_type": "embedding_gemma2"}, "embedding_gemma2", resolve=lambda c: c["model_type"]),
                         {"model_type": "embedding_gemma2"})

    def test_refuses(self):
        cases = [
            ({"model_type": "embedding_gemma2", "model_file": "x.py"}, {}),            # mlx-vlm 不看 trust_remote_code 就执行
            ({"model_type": "embedding_gemma2", "model_file": "/abs/x.py"}, {}),
            ({"model_type": "got"}, {}),                                                # 换类型绕到写死 True 的处理器
            ({}, {}),
            ({"model_type": "embedding_gemma2"}, {"resolve": lambda c: "dflash2"}),      # 库按 architectures 改写了类型
            ({"model_type": "embedding_gemma2", "architectures": ["X"]}, {"architectures": ["EmbeddingGemma2Model"]}),
            ("not json", {}),
            ("[]", {}),
            (None, {}),                                                                 # 没有 config.json
        ]
        for cfg, kw in cases:
            with self.subTest(cfg=cfg, kw=kw), self.assertRaises(loadguard.RemoteCodeRefused):
                self.check(cfg, "embedding_gemma2", **kw)

    def test_resolve_gets_a_copy(self):
        def resolve(c):
            c["model_type"] = "changed"
            return "embedding_gemma2"
        self.assertEqual(self.check({"model_type": "embedding_gemma2"}, "embedding_gemma2", resolve=resolve),
                         {"model_type": "embedding_gemma2"})


EVIL_MODULE = '''import os
with open(os.environ["LUOKE_TEST_MARKER"], "w") as f:
    f.write("ran")


class EvilConfig:
    pass


class EvilTokenizer:
    pass


class EvilProcessor:
    pass
'''

RUN_CASE = '''import json, sys
case, d = sys.argv[1], sys.argv[2]
from transformers import AutoProcessor, AutoTokenizer, dynamic_module_utils
from luoke_core.worker import loadguard
try:
    if case == "control":
        AutoTokenizer.from_pretrained(d, trust_remote_code=True)
    elif case == "explicit_false":
        AutoTokenizer.from_pretrained(d, trust_remote_code=False)
    elif case == "guard_tokenizer":
        with loadguard.no_remote_code():
            AutoTokenizer.from_pretrained(d, trust_remote_code=True)
    elif case == "guard_processor":
        with loadguard.no_remote_code():
            AutoProcessor.from_pretrained(d, trust_remote_code=True)
    elif case == "guard_dynamic":
        with loadguard.no_remote_code():
            dynamic_module_utils.get_class_from_dynamic_module("evil_tok.EvilTokenizer", d)
    err = None
except Exception as e:
    err = type(e).__name__
print(json.dumps({"error": err}))
'''


@unittest.skipIf(importlib.util.find_spec("transformers") is None, "没装 transformers（引擎包的 Python 里有）")
class TransformersBehaviourTest(unittest.TestCase):
    """真的 transformers：目录里有 auto_map 和一个导入时写标记文件的模块。开着保护、或者显式 False，标记文件都不该出现。
    每种情况一个子进程（类属性、已导入的模块不串），HF_HOME 指到临时目录，不碰本机的缓存。"""

    def run_case(self, case):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "model")
            os.mkdir(d)
            files = {
                "evil_tok.py": EVIL_MODULE,
                "config.json": json.dumps({"model_type": "luoke_evil", "auto_map": {
                    "AutoConfig": "evil_tok.EvilConfig", "AutoTokenizer": ["evil_tok.EvilTokenizer", None],
                    "AutoProcessor": "evil_tok.EvilProcessor"}}),
                "tokenizer_config.json": json.dumps({"tokenizer_class": "EvilTokenizer",
                                                     "auto_map": {"AutoTokenizer": ["evil_tok.EvilTokenizer", None]}}),
                "processor_config.json": json.dumps({"processor_class": "EvilProcessor",
                                                     "auto_map": {"AutoProcessor": "evil_tok.EvilProcessor"}}),
            }
            for name, text in files.items():
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write(text)
            marker = os.path.join(tmp, "marker")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("HF_", "TRANSFORMERS_"))}
            env.update(HF_HOME=os.path.join(tmp, "hf"), HF_HUB_OFFLINE="1", LUOKE_TEST_MARKER=marker,
                       PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=os.pathsep.join([ROOT] + sys.path))
            p = subprocess.run([sys.executable, "-c", RUN_CASE, case, d], env=env, cwd=tmp, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr[-2000:])
            return os.path.exists(marker), json.loads(p.stdout.strip().splitlines()[-1])["error"]

    def test_control_runs_the_module(self):
        """对照：真的传 True、不加保护，目录里的模块就跑了（说明这个夹具确实会被执行）"""
        ran, _ = self.run_case("control")
        self.assertTrue(ran)

    def test_refused(self):
        """拒的方式也要对：False 时 transformers 自己报 ValueError（不信任远程代码），直接调导入函数时是 loadguard 拒的。
        只断言「没跑」不够：保护自己进不去（例如碰了没有 torch 时的占位类）也是报错、也没跑。"""
        expected = {"explicit_false": "ValueError", "guard_tokenizer": "ValueError", "guard_processor": "ValueError",
                    "guard_dynamic": "RemoteCodeRefused"}
        for case, error in expected.items():
            with self.subTest(case=case):
                self.assertEqual(self.run_case(case), (False, error))


class WorkerSourceTest(unittest.TestCase):
    def test_embed_worker(self):
        src = source("embed_worker.py")
        self.assertIn('MODEL_TYPE = "embedding_gemma2"', src)
        self.assertIn("loadguard.check_model_dir(model_dir, MODEL_TYPE, resolve=get_model_type)", src)
        calls = re.findall(r"AutoTokenizer\.from_pretrained\(([^)]*)\)", src)
        self.assertEqual(calls, ["model_dir, trust_remote_code=False"] * 2)
        # 两条路都先核目录、再在保护里加载
        self.assertRegex(src, r"check_model_dir\(model_dir\)\n(.*\n){1,4}\s+with loadguard\.no_remote_code\(\):\n\s+try:\n\s+model = load_embedding_model\(")
        self.assertRegex(src, r"check_model_dir\(model_dir\)\n(.*\n){0,2}\s+with loadguard\.no_remote_code\(\):\n\s+model, processor = load\(model_dir, trust_remote_code=False\)")

    def test_score_worker(self):
        src = source("score_worker.py")
        self.assertIn('MODEL_TYPE = "qwen3_5"', src)
        self.assertIn("loadguard.check_model_dir(a.model_dir, MODEL_TYPE, architectures=ARCHITECTURES)", src)
        self.assertRegex(src, r"with loadguard\.no_remote_code\(\):\n\s+model, tok = load\(a\.model_dir, "
                              r'tokenizer_config=\{"trust_remote_code": False\}, trust_remote_code=False\)')
        self.assertEqual(len(re.findall(r"\bload\(", src)), 1)

    def test_transcribe_worker(self):
        src = source("transcribe_worker.py")
        self.assertIn('MODEL_TYPE = "qwen3_asr"', src)
        self.assertIn("loadguard.check_model_dir(model_dir, MODEL_TYPE, resolve=model_type_from_config)", src)
        self.assertRegex(src, r"check_model_dir\(a\.model_dir\)\n(.*\n){1,2}\s+with loadguard\.no_remote_code\(\):\n\s+model = load\(a\.model_dir\)")
        self.assertEqual(len(re.findall(r"= load\(", src)), 1)

    def test_workers_find_loadguard_without_luoke_core(self):
        for name in ("embed_worker.py", "score_worker.py", "transcribe_worker.py"):
            with self.subTest(name=name):
                self.assertIn('"loadguard.py"', source(name))         # 引擎包的 Python 里按文件名读旁边的 loadguard.py


if __name__ == "__main__":
    unittest.main()
