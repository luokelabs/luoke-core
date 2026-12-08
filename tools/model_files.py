"""出版前核对模型目录：清单只收认识的文件。

清单里每个文件的 sha256 是从出版机器上的模型目录现算的，只能证明"用户下到的和我们传上去的一样"。
目录里混进别的东西（.py、pickle、.bin、.gguf、多出来的文件），照样会被算进清单、发出去。
所以清单只收下面这些文件名，见到别的就停。
文件名对了，内容也可能让加载的库去跑目录里（或目录外）的代码，所以这些也停：
- 任一 JSON 里有 model_file：有的库见到它就直接执行那个文件，不看 trust_remote_code；
- 模型、分词器、处理器配置里有 auto_map：有的库默认或写死 trust_remote_code=True，会去导入它指的模块。

名单照已发各版清单里模型目录实际带的文件定。新模型确实要带别的文件，在这里加上，并在提交说明里写明它是什么、谁读它。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from luoke_core import download  # noqa: E402

# 模型目录顶层认识的文件
ALLOWED = frozenset({
    # 权重
    "model.safetensors",
    "model.safetensors.index.json",
    # 模型、生成、处理器配置
    "config.json",
    "generation_config.json",
    "preprocessor_config.json",
    "processor_config.json",
    "video_preprocessor_config.json",
    # 分词器和对话模板
    "tokenizer.json",
    "tokenizer.model",
    "tokenizer_config.json",
    "vocab.json",
    "merges.txt",
    "chat_template.jinja",
    "chat_template.json",
    # sentence-transformers 的结构描述（向量模型）
    "config_sentence_transformers.json",
    "modules.json",
    "sentence_bert_config.json",
    # 许可和说明
    "LICENSE",
    "README.md",
})

# 子目录里认识的文件：sentence-transformers 的池化、归一化层配置
ALLOWED_NESTED = frozenset({
    "1_Pooling/config.json",
    "2_Normalize/config.json",
})

# 分片权重：model-00001-of-00006.safetensors
SHARD = re.compile(r"model-\d{5}-of-\d{5}\.safetensors")


def known(rel: str) -> bool:
    rel = rel.replace(os.sep, "/")
    if "/" in rel:
        return rel in ALLOWED_NESTED
    return rel in ALLOWED or bool(SHARD.fullmatch(rel))


def _has_key(obj, key: str) -> bool:
    if isinstance(obj, dict):
        return key in obj or any(_has_key(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_key(v, key) for v in obj)
    return False


# 有 auto_map 就停的配置（按文件名，子目录里的同名文件也算）
AUTO_MAP_FILES = frozenset({
    "config.json",
    "tokenizer_config.json",
    "processor_config.json",
    "preprocessor_config.json",
    "video_preprocessor_config.json",
})


# 认识的 JSON 读进来最多这么大（已发的里最大的是分词器，几十 MB）
MAX_JSON = 128 * 2**20


def inspect(src_dir: str) -> tuple:
    """核对模型目录：返回（问题，核对时读过的 JSON 的 sha256）。

    问题一条一句，空表示可以出清单；只看会进清单项的文件（download.dir_files）。
    JSON 的摘要是核对时解析的那份字节算的，算完清单项后交给 drift 比对：核对和算哈希是两遍读盘，中间目录可能被改。
    """
    out, digests = [], {}
    files = download.dir_files(src_dir)
    for rel in files:
        if not known(rel):
            out.append(f"不认识的文件：{rel}")
    if "config.json" not in files:
        out.append("没有 config.json")
    for rel in files:
        if not known(rel) or not rel.endswith(".json"):
            continue
        try:
            with open(os.path.join(src_dir, rel), "rb") as f:
                data = f.read(MAX_JSON + 1)
            if len(data) > MAX_JSON:
                out.append(f"{rel} 太大（超过 {MAX_JSON // 2**20} MB），不读")
                continue
            doc = json.loads(data)
            has_model_file = _has_key(doc, "model_file")
            has_auto_map = os.path.basename(rel) in AUTO_MAP_FILES and _has_key(doc, "auto_map")
        except RecursionError:
            out.append(f"{rel} 嵌套太深，读不了")
            continue
        except (OSError, ValueError) as e:
            out.append(f"{rel} 读不了：{e}")
            continue
        digests[rel] = hashlib.sha256(data).hexdigest()
        if has_model_file:
            out.append(f"{rel} 里有 model_file：加载时会执行它指的文件，不收")
        if has_auto_map:
            out.append(f"{rel} 里有 auto_map：要跑模型仓库自带的代码，不收")
    return out, digests


def problems(src_dir: str) -> list:
    """模型目录里不该进清单的东西，一条一句；空表示可以出清单。"""
    return inspect(src_dir)[0]


def drift(item: dict, digests: dict) -> list:
    """算好的清单项和核对时看到的不一样的地方，一条一句：核对之后多出来的文件、核对过的 JSON 被改了或没了。"""
    out = []
    listed = {f["path"]: f["sha256"] for f in item["files"]}
    for rel, sha in listed.items():
        if not known(rel):
            out.append(f"不认识的文件：{rel}（核对之后才出现）")
        elif rel.endswith(".json") and rel not in digests:
            out.append(f"{rel} 核对之后才出现")
        elif rel in digests and sha != digests[rel]:
            out.append(f"{rel} 核对之后被改了")
    for rel in digests:
        if rel not in listed:
            out.append(f"{rel} 核对之后没了")
    return out
