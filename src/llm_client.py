"""
MicaCV | 多模型统一底座与算力可观测性封装
AI PM 核心设计：
1. 异构模型路由（Model Routing）：轻量任务（拆解、检索规划、初筛打分）走低成本快模型，
   核心综合改写与跨模型交叉评审（Cross-Model Judge）走强模型/异构厂商模型。
2. 算力账单（Observability）：每次调用自动记录 Token 消耗、预估商业成本与响应延迟。
"""

import base64
import json
import os
import re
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
    allow_fallback: bool = True,
) -> dict:
    """
    调用指定大模型，并返回生成文本 + Token/成本/耗时指标。
    内置多厂商容灾降级：若主模型遭遇 429 限流 / 503 过载 / 超时，自动无缝切换备用厂商并透明标记。
    """
    if provider not in MODEL_CONFIGS:
        raise ValueError(f"不支持的 provider: {provider}，可选: {list(MODEL_CONFIGS.keys())}")

    fallback_chain = [provider]
    if allow_fallback:
        if provider.startswith("gemini") and _get_api_key("DEEPSEEK_API_KEY"):
            fallback_chain.append("deepseek")
        elif provider.startswith("deepseek") and _get_api_key("GEMINI_API_KEY"):
            fallback_chain.append("gemini")

    last_err = None
    for attempt_idx, cur_provider in enumerate(fallback_chain):
        cfg = MODEL_CONFIGS[cur_provider]
        api_key = _get_api_key(cfg["env_key"])
        if not api_key:
            last_err = RuntimeError(f"未检测到 {cfg['env_key']}，请先配置系统环境变量或在 .env 中填入 Key！")
            continue

        client = OpenAI(
            api_key=api_key,
            base_url=cfg["base_url"],
            default_headers={"Accept-Encoding": "gzip"},
            timeout=35.0,
            max_retries=1,
        )
        target_model = model if (attempt_idx == 0 and model) else cfg["default_model"]

        try:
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
                "provider": cur_provider,
                "model": target_model,
                "fallback_used": attempt_idx > 0,
                "text": resp.choices[0].message.content,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "cost_usd": round(cost_usd, 6),
                "latency_sec": latency,
            }
        except Exception as e:
            last_err = e
            time.sleep(1.5)

    raise last_err


def extract_jd_from_images(images: list[tuple[bytes, str]]) -> dict:
    """
    使用原生多模态模型（Gemini 3 Flash / Flash Lite 容灾）从 1 张或多张招聘截图中提取：
    - company: 识别到的公司名称（未出现则留空）
    - jd_text: 完整忠实还原的岗位名称、职责与要求文本（支持中/英文）
    注：DeepSeek 当前为纯文本接口，因此多模态识图专属路由至 Gemini。
    """
    api_key = _get_api_key("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("截图识图需要 GEMINI_API_KEY（多模态 MLLM 能力），请先配置免费 Gemini Key！")

    cfg = MODEL_CONFIGS["gemini"]
    client = OpenAI(
        api_key=api_key,
        base_url=cfg["base_url"],
        default_headers={"Accept-Encoding": "gzip"},
        timeout=45.0,
        max_retries=1,
    )

    content_parts = [
        {
            "type": "text",
            "text": (
                "请仔细阅读以下招聘岗位截图（可能是小红书帖子、BOSS直聘/实习僧/LinkedIn/JobsDB 截屏或招聘海报），"
                "忠实完整地提取其中的公司名称和岗位 JD 全文（岗位名称、地点、工作职责、任职要求、加分项等），严禁自行脑补截图中没有的内容。\n"
                '只输出合法 JSON 对象：{"company": "识别出的公司名（没写则空字符串）", "jd_text": "整理清晰、保留原意的完整 JD 文本"}'
            ),
        }
    ]
    for img_bytes, mime in images:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        content_parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime or 'image/png'};base64,{b64}"},
        })

    last_err = None
    for model_name in ("gemini-3-flash-preview", "gemini-3.1-flash-lite"):
        try:
            t0 = time.time()
            resp = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": content_parts}],
                temperature=0.1,
            )
            latency = round(time.time() - t0, 2)
            raw_text = resp.choices[0].message.content or ""
            match = re.search(r"\{.*\}", raw_text, re.S)
            if match:
                parsed = json.loads(match.group())
            else:
                parsed = {"company": "", "jd_text": raw_text.strip()}
            return {
                "company": str(parsed.get("company", "")).strip(),
                "jd_text": str(parsed.get("jd_text", "")).strip(),
                "model": model_name,
                "latency_sec": latency,
            }
        except Exception as e:
            last_err = e
            time.sleep(1.0)
    raise last_err
