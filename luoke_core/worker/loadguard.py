"""加载模型时不跑模型目录里的代码（不依赖 MLX，便于测试）。

两层，工作进程加载前后都用：
- check_model_dir：加载前读 config.json。有 model_file 就拒（mlx-vlm 不看 trust_remote_code，照样执行它）；model_type 不是这个
  工作进程预期的就拒。加载用哪个类由 model_type 决定，换个类型就会走到库里别的、写死 trust_remote_code=True 的处理器，
  所以每个工作进程钉死自己的类型；库有自己的类型解析（按 architectures 等改写）的，用库的解析再核一遍。
- no_remote_code：加载这一段里，transformers 的 Auto* 类不管谁调、传什么，都按 trust_remote_code=False 调；transformers
  导入目录里模块的那两个函数直接拒。有的库在里面写死了 True、调用方传不进参数（mlx-audio 的 qwen3_asr、mlx-vlm 的 gemma4 等），
  靠这一层挡。

no_remote_code 改的是整个进程里的类属性和模块属性：只能在起来时、还没有请求线程的那一段用。
"""
from __future__ import annotations

import contextlib
import json
import os

AUTO_CLASSES = ("AutoConfig", "AutoTokenizer", "AutoProcessor", "AutoImageProcessor", "AutoFeatureExtractor",
                "AutoVideoProcessor")
DYNAMIC_LOADERS = ("get_class_from_dynamic_module", "get_cached_module_file", "get_class_in_module")
_MISSING = object()


class RemoteCodeRefused(RuntimeError):
    pass


def check_model_dir(model_dir, model_type: str, architectures=None, resolve=None) -> dict:
    """加载前核 config.json，不对就抛 RemoteCodeRefused；返回读到的 config。
    architectures：给了就要完全一致（mlx-lm 按 (model_type, architecture) 改写加载类）。
    resolve：库自己的类型解析（如 mlx_vlm.utils.get_model_type），解析出的也得是 model_type。"""
    path = os.path.join(model_dir, "config.json")
    try:
        with open(path, encoding="utf-8") as f:
            config = json.load(f)
    except (OSError, ValueError) as e:
        raise RemoteCodeRefused(f"读不了 config.json：{type(e).__name__}") from e
    if not isinstance(config, dict):
        raise RemoteCodeRefused("config.json 不是对象")
    if "model_file" in config:
        raise RemoteCodeRefused("config.json 有 model_file：不加载带代码的模型目录")
    if config.get("model_type") != model_type:
        raise RemoteCodeRefused(f"model_type 是 {config.get('model_type')!r}，这个工作进程只加载 {model_type!r}")
    if architectures is not None and list(config.get("architectures") or ()) != list(architectures):
        raise RemoteCodeRefused(f"architectures 是 {config.get('architectures')!r}，这个工作进程只加载 {list(architectures)!r}")
    if resolve is not None and (got := resolve(dict(config))) != model_type:
        raise RemoteCodeRefused(f"库把这个目录解析成 {got!r}，这个工作进程只加载 {model_type!r}")
    return config


def transformers_targets():
    """引擎包里 transformers 的 Auto* 类（这一版有的）和 dynamic_module_utils。
    引擎包没有 torch：AutoImageProcessor、AutoVideoProcessor 是占位类，碰一下属性就抛 ImportError，本来也加载不了东西，跳过。"""
    import transformers
    from transformers import dynamic_module_utils
    classes = []
    for n in AUTO_CLASSES:
        try:
            cls = getattr(transformers, n)
            cls.from_pretrained
        except (AttributeError, ImportError):
            continue
        classes.append(cls)
    return classes, dynamic_module_utils


@contextlib.contextmanager
def no_remote_code(classes=None, dynamic=None):
    """这一段里：classes 的 from_pretrained 一律按 trust_remote_code=False 调；dynamic（transformers.dynamic_module_utils）
    里导入目录模块的函数一律拒。出来以后原样换回。不给参数就用引擎包的 transformers。"""
    if classes is None and dynamic is None:
        classes, dynamic = transformers_targets()
    with contextlib.ExitStack() as stack:
        for cls in classes or ():
            stack.enter_context(_force_false(cls))
        if dynamic is not None:
            stack.enter_context(_refuse_dynamic(dynamic))
        yield


@contextlib.contextmanager
def _force_false(auto_cls):
    saved = auto_cls.__dict__.get("from_pretrained", _MISSING)
    original = auto_cls.from_pretrained.__func__          # classmethod 底下的函数：子类经它调时 cls 还是子类

    def from_pretrained(cls, *args, **kwargs):
        kwargs["trust_remote_code"] = False
        return original(cls, *args, **kwargs)

    ours = classmethod(from_pretrained)       # 还是 classmethod：mlx-vlm 的补丁会取 .from_pretrained.__func__ 往下接
    auto_cls.from_pretrained = ours
    try:
        yield
    finally:
        if auto_cls.__dict__.get("from_pretrained") is ours:     # 加载中途别人又套了一层（mlx-vlm 导入处理器时会）：留着，它往下接的还是 False
            if saved is _MISSING:
                del auto_cls.from_pretrained
            else:
                auto_cls.from_pretrained = saved


@contextlib.contextmanager
def _refuse_dynamic(module):
    """transformers 只经这几个函数导入目录里的模块（get_class_from_dynamic_module 在同一模块里按全局名调后两个）。"""
    saved = {n: module.__dict__[n] for n in DYNAMIC_LOADERS if n in module.__dict__}

    def refuse(*args, **kwargs):
        raise RemoteCodeRefused("加载时要导入模型目录里的代码：拒绝")

    for n in saved:
        setattr(module, n, refuse)
    try:
        yield
    finally:
        for n, fn in saved.items():
            setattr(module, n, fn)
