"""
MicaCV | 多模型统一底座与算力可观测性封装
AI PM 核心设计：
1. 异构模型路由（Model Routing）：轻量任务（拆解、检索规划、初筛打分）走低成本快模型，
   核心综合改写与跨模型交叉评审（Cross-Model Judge）走强模型/异构厂商模型。
2. 算力账单（Observability）：每次调用自动记录 Token 消耗、预估商业成本与响应延迟。
"""

import os
import time
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

# 各模型公开 API 参考商业单价（美元 / 百万 Tokens）：(输入单价, 输出单价)
MODEL_CONFIGS = {
    "deepseek": {
        "env_key": "DEEPSEEK_API_KEY",
        "base_url": "https://api.deepseek.com",
        "default_model": "deepseek-chat",
        "pricing_per_1m": (0.27, 1.10),
    },
    "deepseek-reasoner": {
        "env_key": "DEEPSEEK_API_KEY",
        "base_url": "https://api.deepseek.com",
        "default_model": "deepseek-reasoner",
        "pricing_per_1m": (0.55, 2.19),
    },
    "gemini": {
        "env_key": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "gemini-3-flash-preview",
        "pricing_per_1m": (0.50, 3.00),
    },
    "gemini-lite": {
        "env_key": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "gemini-3.1-flash-lite",
        "pricing_per_1m": (0.10, 0.40),
    },
    "openai": {
        "env_key": "OPENAI_API_KEY",
        "base_url": None,
        "default_model": "gpt-4o",
        "pricing_per_1m": (2.50, 10.00),
    },
}


def _get_api_key(env_key: str) -> str:
    """优先读进程环境变量/.env；Windows 下自动回退读取用户注册表环境变量。"""
    val = os.getenv(env_key, "").strip()
    if val:
        return val
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg_key:
                reg_val, _ = winreg.QueryValueEx(reg_key, env_key)
                return str(reg_val).strip()
        except OSError:
            pass
    return ""


def call_llm(
    prompt: str,
    system_prompt: str = "你是 MicaCV 智能求职助手，坚持事实准确、严禁编造。",
    provider: str = "deepseek",
    model: str | None = None,
    temperature: float = 0.2,
) -> dict:
    """调用指定大模型，并返回生成文本 + Token/成本/耗时指标。"""
    if provider not in MODEL_CONFIGS:
        raise ValueError(f"不支持的 provider: {provider}，可选: {list(MODEL_CONFIGS.keys())}")

    cfg = MODEL_CONFIGS[provider]
    api_key = _get_api_key(cfg["env_key"])
    if not api_key:
        raise RuntimeError(f"未检测到 {cfg['env_key']}，请先配置系统环境变量或在 .env 中填入 Key！")

    client = OpenAI(
        api_key=api_key,
        base_url=cfg["base_url"],
        default_headers={"Accept-Encoding": "gzip"},
        timeout=45.0,
        max_retries=1,
    )
    target_model = model or cfg["default_model"]

    t0 = time.time()
    resp = client.chat.completions.create(
        model=target_model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        temperature=temperature,
    )
    latency = round(time.time() - t0, 2)

    usage = resp.usage
    in_price, out_price = cfg["pricing_per_1m"]
    cost_usd = (usage.prompt_tokens * in_price + usage.completion_tokens * out_price) / 1_000_000

    return {
        "provider": provider,
        "model": target_model,
        "text": resp.choices[0].message.content,
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens,
        "cost_usd": round(cost_usd, 6),
        "latency_sec": latency,
    }
