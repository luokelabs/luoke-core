"""tools/model_files.py 和出清单那一步的测试：只用临时目录，不算真模型的哈希、不碰网络。
  python3 -m unittest tests.test_model_files"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import model_files  # noqa: E402

# 已发清单（beta2）里各模型目录实际带的文件
SHIPPED = {
    "Qwen3.5-9B-4bit": ["LICENSE", "README.md", "chat_template.jinja", "config.json", "model-00001-of-00002.safetensors",
                        "model-00002-of-00002.safetensors", "model.safetensors.index.json", "preprocessor_config.json",
                        "processor_config.json", "tokenizer.json", "tokenizer_config.json", "video_preprocessor_config.json",
                        "vocab.json"],
    "Qwen3.5-0.8B-Base-4bit": ["LICENSE", "README.md", "chat_template.jinja", "config.json", "model.safetensors",
                               "model.safetensors.index.json", "tokenizer.json", "tokenizer_config.json"],
    "embeddinggemma-2-bf16": ["README.md", "chat_template.jinja", "config.json", "config_sentence_transformers.json",
                              "model.safetensors", "modules.json", "preprocessor_config.json", "processor_config.json",
                              "sentence_bert_config.json", "tokenizer.json", "tokenizer.model", "tokenizer_config.json",
                              "2_Normalize/config.json", "1_Pooling/config.json"],
    "Qwen3-ASR-0.6B-8bit": ["chat_template.json", "config.json", "generation_config.json", "merges.txt", "model.safetensors",
                            "model.safetensors.index.json", "preprocessor_config.json", "tokenizer_config.json", "vocab.json"],
    "Qwen3-ASR-1.7B-8bit": ["README.md", "chat_template.json", "config.json", "generation_config.json", "merges.txt",
                            "model.safetensors", "model.safetensors.index.json", "preprocessor_config.json",
                            "tokenizer_config.json", "vocab.json"],
    "gemma-4-26b-a4b-it-8bit": ["LICENSE", "README.md", "chat_template.jinja", "config.json", "generation_config.json"] +
                               [f"model-0000{i}-of-00006.safetensors" for i in range(1, 7)] +
                               ["model.safetensors.index.json", "processor_config.json", "tokenizer.json", "tokenizer_config.json"],
}


def make_dir(parent: str, name: str, files, config=None) -> str:
    d = os.path.join(parent, name)
    for rel in files:
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            if rel == "config.json":
                f.write(json.dumps(config if config is not None else {"model_type": "x"}))
            else:
                f.write("{}" if rel.endswith(".json") else "x")
    return d


class ModelFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_shipped_models_pass(self):
        for name, files in SHIPPED.items():
            with self.subTest(name):
                self.assertEqual(model_files.problems(make_dir(self.tmp, name, files)), [])

    def test_unknown_file_names_fail_and_are_named(self):
        base = SHIPPED["Qwen3.5-0.8B-Base-4bit"]
        for extra in ("modeling_qwen.py", "pytorch_model.bin", "model.gguf", "weights.pkl", "model.pt", "notes.txt",
                      "model.safetensors.py", "model-1-of-2.safetensors", "model-00001-of-00002.safetensors.bak",
                      "sub/config.json", "1_Pooling/model.py", "__pycache__/x.pyc"):
            with self.subTest(extra):
                d = make_dir(tempfile.mkdtemp(dir=self.tmp), "m", base + [extra])
                self.assertEqual(model_files.problems(d), [f"不认识的文件：{extra}"])

    def test_files_left_out_of_the_manifest_are_not_checked(self):
        # 隐藏文件和下载留下的半截文件不进清单项（download.dir_files），不算
        d = make_dir(self.tmp, "m", SHIPPED["Qwen3.5-0.8B-Base-4bit"] + [".gitattributes", "model.safetensors.part", "x.lock"])
        self.assertEqual(model_files.problems(d), [])

    def write(self, d: str, rel: str, doc) -> None:
        with open(os.path.join(d, rel), "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def test_auto_map_in_model_tokenizer_or_processor_config_fails(self):
        files = SHIPPED["embeddinggemma-2-bf16"]
        for rel in ("config.json", "tokenizer_config.json", "processor_config.json", "preprocessor_config.json",
                    "1_Pooling/config.json"):
            for doc in ({"auto_map": {"AutoTokenizer": ["tokenization_x.XTokenizer", None]}},
                        {"model_type": "x", "text_config": {"auto_map": {"AutoConfig": "configuration_x.XConfig"}}}):
                with self.subTest(rel=rel, doc=doc):
                    d = make_dir(tempfile.mkdtemp(dir=self.tmp), "m", files)
                    self.write(d, rel, doc)
                    self.assertEqual(model_files.problems(d), [f"{rel} 里有 auto_map：要跑模型仓库自带的代码，不收"])
        d = make_dir(self.tmp, "vocab", files)
        self.write(d, "tokenizer.json", {"model": {"vocab": {"auto_map": 1}}})        # 词表里的词不是配置
        self.assertEqual(model_files.problems(d), [])

    def test_model_file_in_any_json_fails(self):
        files = SHIPPED["embeddinggemma-2-bf16"]
        for rel in ("config.json", "tokenizer_config.json", "modules.json", "generation_config.json",
                    "2_Normalize/config.json", "model.safetensors.index.json"):
            for doc in ({"model_file": "/tmp/x.py"}, {"text_config": {"model_file": "x.py"}}, [{"model_file": "x.py"}]):
                with self.subTest(rel=rel, doc=doc):
                    d = make_dir(tempfile.mkdtemp(dir=self.tmp), "m", files + [rel])
                    self.write(d, rel, doc)
                    self.assertEqual(model_files.problems(d), [f"{rel} 里有 model_file：加载时会执行它指的文件，不收"])
        d = make_dir(self.tmp, "both", files)
        self.write(d, "config.json", {"model_file": "x.py", "auto_map": {}})
        self.assertEqual(len(model_files.problems(d)), 2)

    def test_missing_or_broken_config_fails(self):
        files = [f for f in SHIPPED["Qwen3.5-0.8B-Base-4bit"] if f != "config.json"]
        self.assertEqual(model_files.problems(make_dir(self.tmp, "a", files)), ["没有 config.json"])
        d = make_dir(self.tmp, "b", files)
        with open(os.path.join(d, "config.json"), "w") as f:
            f.write("{not json")
        with open(os.path.join(d, "tokenizer_config.json"), "w") as f:
            f.write("[")
        bad = model_files.problems(d)
        self.assertEqual(len(bad), 2)
        self.assertTrue(bad[0].startswith("config.json 读不了") and bad[1].startswith("tokenizer_config.json 读不了"), bad)

    def test_hidden_dirs_are_skipped(self):
        # huggingface_hub 下到 local_dir 时在 .cache/huggingface/ 下留元数据：不核对，也不进清单项
        d = make_dir(self.tmp, "m", SHIPPED["Qwen3.5-0.8B-Base-4bit"] + [
            ".cache/huggingface/CACHEDIR.TAG", ".cache/huggingface/.gitignore",
            ".cache/huggingface/download/config.json.metadata", ".cache/huggingface/download/model.safetensors.lock",
            ".cache/huggingface/trees/0123abcd.json", ".git/objects/ab/cdef"])
        self.assertEqual(model_files.problems(d), [])
        item = model_files.download.make_item_from_dir(d, "m", "model", "t", "file://" + d)
        self.assertEqual(sorted(f["path"] for f in item["files"]), sorted(SHIPPED["Qwen3.5-0.8B-Base-4bit"]))

    def test_case_and_hidden_files(self):
        d = make_dir(self.tmp, "m", SHIPPED["Qwen3.5-0.8B-Base-4bit"] + ["MODEL.PY", "MERGES.TXT", ".x.py"])
        self.assertEqual(sorted(model_files.problems(d)), ["不认识的文件：MERGES.TXT", "不认识的文件：MODEL.PY"])
        os.remove(os.path.join(d, "MODEL.PY"))
        os.remove(os.path.join(d, "MERGES.TXT"))
        self.assertEqual(model_files.problems(d), [])       # 隐藏文件不核对，也不进清单项
        item = model_files.download.make_item_from_dir(d, "m", "model", "t", "file://" + d)
        self.assertNotIn(".x.py", [f["path"] for f in item["files"]])

    def test_symlinks(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        self.write(outside, "evil.json", {"auto_map": {"AutoTokenizer": "x.Tok"}})
        self.write(outside, "config.json", {"model_type": "x"})
        with open(os.path.join(outside, "evil.py"), "w") as f:
            f.write("x")
        # 文件链接：按链接名核对，读和算哈希都穿过去
        d = make_dir(self.tmp, "a", SHIPPED["Qwen3.5-0.8B-Base-4bit"])
        os.symlink(os.path.join(outside, "evil.py"), os.path.join(d, "helper.py"))
        os.symlink(os.path.join(outside, "evil.json"), os.path.join(d, "processor_config.json"))
        self.assertEqual(sorted(model_files.problems(d)),
                         ["processor_config.json 里有 auto_map：要跑模型仓库自带的代码，不收", "不认识的文件：helper.py"])
        # 目录链接：两边都不跟，里面的东西既不核对也不进清单项
        d = make_dir(self.tmp, "b", SHIPPED["Qwen3.5-0.8B-Base-4bit"])
        os.symlink(outside, os.path.join(d, "1_Pooling"))
        self.assertEqual(model_files.problems(d), [])
        item = model_files.download.make_item_from_dir(d, "b", "model", "t", "file://" + d)
        self.assertFalse([f for f in item["files"] if f["path"].startswith("1_Pooling")])

    def test_model_file_as_a_vocab_entry_also_fails(self):
        # 偏严：词表里正好有个词叫 model_file 也停（已发的词表里没有），真碰上了在这里开例外
        d = make_dir(self.tmp, "m", SHIPPED["Qwen3-ASR-0.6B-8bit"])
        self.write(d, "vocab.json", {"model_file": 7, "hello": 8})
        self.assertEqual(model_files.problems(d), ["vocab.json 里有 model_file：加载时会执行它指的文件，不收"])

    def test_too_big_or_too_deep_json_is_reported_with_the_rest(self):
        d = make_dir(self.tmp, "m", SHIPPED["Qwen3.5-9B-4bit"] + ["extra.bin"])
        with open(os.path.join(d, "tokenizer_config.json"), "w") as f:
            f.write("[" * 100000 + "]" * 100000)
        with open(os.path.join(d, "vocab.json"), "w") as f:
            f.write("{" + " " * 300000 + "}")
        with mock.patch.object(model_files, "MAX_JSON", 250000):
            got = model_files.problems(d)
        self.assertIn("不认识的文件：extra.bin", got)
        self.assertIn("tokenizer_config.json 嵌套太深，读不了", got)
        self.assertTrue(any(p.startswith("vocab.json 太大") for p in got), got)
        self.assertEqual(len(got), 3)


class DriftTest(unittest.TestCase):
    """核对和算哈希之间目录被改了：算好的清单项和核对时看到的对不上。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.d = make_dir(self.tmp, "m", SHIPPED["Qwen3.5-9B-4bit"])
        bad, self.digests = model_files.inspect(self.d)
        self.assertEqual(bad, [])
        self.assertIn("config.json", self.digests)

    def drift(self):
        return model_files.drift(model_files.download.make_item_from_dir(self.d, "m", "model", "t", "file://" + self.d), self.digests)

    def write(self, rel, text):
        with open(os.path.join(self.d, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def test_unchanged(self):
        self.assertEqual(self.drift(), [])

    def test_file_added(self):
        self.write("modeling.py", "x")
        self.assertEqual(self.drift(), ["不认识的文件：modeling.py（核对之后才出现）"])

    def test_config_rewritten(self):
        self.write("config.json", json.dumps({"model_type": "x", "auto_map": {"AutoConfig": "c.C"}}))
        self.assertEqual(self.drift(), ["config.json 核对之后被改了"])

    def test_known_json_added_or_removed(self):
        self.write("generation_config.json", json.dumps({"model_file": "/tmp/x.py"}))
        os.remove(os.path.join(self.d, "tokenizer_config.json"))
        self.assertEqual(sorted(self.drift()), ["generation_config.json 核对之后才出现", "tokenizer_config.json 核对之后没了"])


class StageManifestTest(unittest.TestCase):
    """出清单那一步：模型目录里有不认识的文件就停，而且停在算任何哈希之前。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def run_stage(self, extra: dict, hash_with=None):
        import release
        recipe = os.path.join(self.tmp, "recipe.json")
        shutil.copy(os.path.join(ROOT, "recipes", "dev.json"), recipe)
        src = os.path.join(self.tmp, "models")
        for d in ("Qwen3.5-9B-4bit", "Qwen3.5-0.8B-Base-4bit", "embeddinggemma-2-bf16", "Qwen3-ASR-0.6B-8bit"):
            make_dir(src, d, SHIPPED[d] + extra.get(d, []))
        a = types.SimpleNamespace(tiers="16", model_source=src, url_base="", modelscope="", huggingface="", accessory=[])
        paths = types.SimpleNamespace(recipe=recipe, acc_dir=os.path.join(self.tmp, "acc"))
        err = io.StringIO()
        with mock.patch.object(release.download, "make_item_from_dir", side_effect=hash_with or AssertionError("hashed")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                release.stage_manifest(a, paths)
            except SystemExit as e:
                return e.code, err.getvalue()
            except AssertionError as e:
                return str(e), err.getvalue()
        return None, err.getvalue()

    def test_unknown_file_stops_before_hashing(self):
        code, err = self.run_stage({"Qwen3-ASR-0.6B-8bit": ["modeling_asr.py"], "embeddinggemma-2-bf16": ["model.gguf"]})
        self.assertEqual(code, 1)
        self.assertIn("qwen3-asr-0.6b-8bit", err)
        self.assertIn("不认识的文件：modeling_asr.py", err)
        self.assertIn("embeddinggemma-2", err)
        self.assertIn("不认识的文件：model.gguf", err)
        self.assertNotIn("qwen3.5-9b-4bit", err)

    def test_clean_dirs_go_on_to_hashing(self):
        self.assertEqual(self.run_stage({})[0], "hashed")

    def test_dir_changed_while_hashing_stops(self):
        import release
        real = release.download.make_item_from_dir

        def hash_after_rewrite(src, *args):
            with open(os.path.join(src, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"model_type": "x", "auto_map": {"AutoConfig": "c.C"}}, f)
            return real(src, *args)

        code, err = self.run_stage({}, hash_with=hash_after_rewrite)
        self.assertEqual(code, 1)
        self.assertIn("在核对之后变了", err)
        self.assertIn("config.json 核对之后被改了", err)


class StageEvalTest(unittest.TestCase):
    """评测那一步：模型目录先核对，过不了就停在起实验室实例、加载模型之前。"""

    def run_eval(self, extra: dict):
        import release
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        src = os.path.join(tmp, "models")
        for d in ("Qwen3.5-9B-4bit", "embeddinggemma-2-bf16", "Qwen3-ASR-0.6B-8bit"):
            make_dir(src, d, SHIPPED[d] + extra.get(d, []))
        recipe = release.Recipe.load(os.path.join(ROOT, "recipes", "dev.json"))
        a = types.SimpleNamespace(model_source=src, tasks=None, tiers="16")
        err = io.StringIO()
        with mock.patch.object(release, "load_evals", side_effect=AssertionError("evals")), \
                mock.patch.object(release, "LabHub", side_effect=AssertionError("lab")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                release.stage_eval(a, types.SimpleNamespace(), recipe)
            except SystemExit as e:
                return e.code, err.getvalue()
            except AssertionError as e:
                return str(e), err.getvalue()
        return None, err.getvalue()

    def test_bad_dir_stops_before_anything_loads(self):
        code, err = self.run_eval({"embeddinggemma-2-bf16": ["modeling_gemma.py"]})
        self.assertEqual(code, 1)
        self.assertIn("拿来评测", err)
        self.assertIn("不认识的文件：modeling_gemma.py", err)

    def test_clean_dirs_go_on(self):
        self.assertEqual(self.run_eval({})[0], "evals")


class MakeReleaseManifestTest(unittest.TestCase):
    def test_unknown_file_fails(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        d = make_dir(tmp, "m", SHIPPED["Qwen3.5-0.8B-Base-4bit"] + ["extra.bin"])
        out = os.path.join(tmp, "release.json")
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_release_manifest.py"), "--out", out,
                            "--release", "t", "--model", f"m={d}=file://{d}"], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("不认识的文件：extra.bin", p.stderr)
        self.assertFalse(os.path.exists(out))
        os.remove(os.path.join(d, "extra.bin"))
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_release_manifest.py"), "--out", out,
                            "--release", "t", "--model", f"m={d}=file://{d}"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(out, encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["items"]["m"]["files"]), len(SHIPPED["Qwen3.5-0.8B-Base-4bit"]))

    def test_dir_changed_while_hashing_fails(self):
        import make_release_manifest
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        d = make_dir(tmp, "m", SHIPPED["Qwen3.5-0.8B-Base-4bit"])
        out = os.path.join(tmp, "release.json")
        real = make_release_manifest.download.make_item_from_dir

        def hash_after_adding(src, *args):
            with open(os.path.join(src, "processor_config.json"), "w", encoding="utf-8") as f:
                json.dump({"auto_map": {"AutoProcessor": "p.P"}}, f)
            return real(src, *args)

        argv = ["make_release_manifest.py", "--out", out, "--release", "t", "--model", f"m={d}=file://{d}"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(make_release_manifest.download, "make_item_from_dir", side_effect=hash_after_adding), \
                self.assertRaises(SystemExit) as cm:
            make_release_manifest.main()
        self.assertIn("在核对之后变了", str(cm.exception.code))
        self.assertIn("processor_config.json 核对之后才出现", str(cm.exception.code))
        self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
