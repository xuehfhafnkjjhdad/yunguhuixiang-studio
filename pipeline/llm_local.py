# -*- coding: utf-8 -*-
"""本地 LLM 推理（transformers + bitsandbytes 4-bit，GPU/CPU 自适应）。

为什么不用 Ollama：Ollama 安装包走 GitHub 下载（本机 2KB/s 超时），
llama-cpp-python 源码编译失败（无 CMake 工具链）。
venv 已有 torch 2.8 cu128 + transformers 4.52 + accelerate，只补了
bitsandbytes——7B 模型 4-bit 量化加载约 5.5GB 显存，与 TTS 错峰使用
（流水线先写稿后渲染，llm_local.unload() 在渲染前释放显存）。

模型：Qwen/Qwen2.5-7B-Instruct（ModelScope 镜像，国内直连快）。
"""
import json
import os
from typing import List, Optional

# 默认模型目录（可由统一配置 pipeline/config.json 的 local_model_dir 覆盖）
_DEFAULT_DIR = r"D:\ai-tts\tmp\hf_models\qwen2.5-7b"


def _model_dir() -> str:
    """解析模型目录：环境变量 > 统一配置 > 默认。"""
    env = os.environ.get("PODCAST_LOCAL_LLM_DIR")
    if env:
        return env
    try:
        from . import config as _pc
        d = _pc.load().get("local_model_dir")
        if d:
            return d
    except Exception:  # noqa: BLE001
        pass
    return _DEFAULT_DIR


_model = None
_tokenizer = None


class LocalLLMError(RuntimeError):
    """本地模型加载/推理失败。"""


def _load():
    """惰性加载 4-bit 模型（进程级单例）。"""
    global _model, _tokenizer
    if _model is not None:
        return
    _dir = _model_dir()
    if not os.path.isdir(_dir):
        raise LocalLLMError(
            f"本地模型目录不存在：{_dir}。"
            "请在页面「⚙ 设置」中填写本地模型目录，"
            "或执行：python -m modelscope download "
            "--model Qwen/Qwen2.5-7B-Instruct "
            f"--local_dir {_dir}")
    import torch
    from transformers import (AutoModelForCausalLM, AutoTokenizer,
                              BitsAndBytesConfig)

    print("[llm_local] 加载本地模型（4-bit）…", flush=True)
    bnb = BitsAndBytesConfig(load_in_4bit=True,
                             bnb_4bit_compute_dtype=torch.bfloat16,
                             bnb_4bit_quant_type="nf4")
    _tokenizer = AutoTokenizer.from_pretrained(_dir)
    _model = AutoModelForCausalLM.from_pretrained(
        _dir, quantization_config=bnb, device_map="auto",
        torch_dtype="bfloat16", trust_remote_code=True)
    _model.eval()
    print("[llm_local] 模型就绪", flush=True)


def chat_local(messages: List[dict], temperature: float = 0.8,
               max_tokens: int = 4096,
               json_mode: bool = False) -> str:
    """进程内 chat 推理，返回助手回复文本。"""
    _load()
    import torch
    prompt = _tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True)
    inputs = _tokenizer(prompt, return_tensors="pt").to(_model.device)
    with torch.inference_mode():
        out = _model.generate(
            **inputs, max_new_tokens=max_tokens,
            temperature=temperature if temperature > 0 else None,
            do_sample=temperature > 0, top_p=0.9,
            pad_token_id=_tokenizer.eos_token_id)
    text = _tokenizer.decode(out[0][inputs["input_ids"].shape[1]:],
                             skip_special_tokens=True)
    if json_mode:
        # 与 topic._strip_fence 同策略：剥掉顺手加的围栏
        import re
        m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
        if m:
            text = m.group(1).strip()
    return text


def unload() -> None:
    """释放显存（渲染 TTS 前调用，避免两模型抢显存）。"""
    global _model, _tokenizer
    if _model is None:
        return
    import gc
    import torch
    del _model, _tokenizer
    _model = _tokenizer = None
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    print("[llm_local] 显存已释放", flush=True)


def health() -> bool:
    """模型目录是否就绪（不做真实加载）。"""
    d = _model_dir()
    return os.path.isdir(d) and os.path.isfile(
        os.path.join(d, "config.json"))