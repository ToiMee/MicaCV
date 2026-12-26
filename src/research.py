"""
MicaCV | Step 2：三层公司与项目组情报尽调引擎（L1 / L2 / L3 + 确定性来源核验）
AI PM 核心设计：
1. 招聘本质还原：岗位背后是具体项目组缺人，因此将情报拆为 L1 公司使命文化 / L2 业务线近况 / L3 具体项目线索。
2. 涉密与不确定性信任设计：L3 项目信息往往涉密或未公开，严禁模型凭记忆脑补，必须标出
   `[🔒 L3具体项目未公开/可能涉密]` 并自动转化为高情商的「面试反问问题」。
3. 跨厂商大小模型路由：用极速低价的 `gemini-lite` ($0.10/1M) 做 JD 结构化解析与检索规划，
   用中文综合能力强的 `deepseek-chat` 做多源情报融合与策略提炼。
"""

import json
import re
from datetime import datetime
from urllib.parse import parse_qs, unquote, urlparse
from ddgs import DDGS
from src.llm_client import call_llm

# 匹配包含具体数字/时间线/产品发布/规模声明的事实句，要求附带 URL + 年份
FACTUAL_CLAIM_PATTERN = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|％|亿|万|千|家|款|个|名|年|月|人|倍|元|美元|港币|HKD|\+))"
)
URL_PATTERN = re.compile(r"https?://[^\s\)\]>\"']+")
YEAR_PATTERN = re.compile(r"\b20\d{2}\b")
FLAG_TAG = " **[⚠️待核验:缺来源或年份]**"
FAKE_URL_TAG = " **[⚠️待核验:链接未命中真实检索结果]**"


def _normalize_url(u: str) -> str:
    """规范化 URL（去尾部标点/斜杠/锚点），用于核对引用链接是否真实来自本次检索返回。"""
    u = u.strip().rstrip(".,;:)）]》>\"'")
    u = u.split("#", 1)[0].rstrip("/")
    return u.lower()


def _extract_allowed_urls(evidence: dict) -> set[str]:
    urls: set[str] = set()
    for layer_data in (evidence or {}).values():
        if isinstance(layer_data, dict):
            for item in layer_data.get("results", []) or []:
                u = item.get("url", "")
                if u:
                    urls.add(_normalize_url(u))
    return urls


def _url_in_allowed(raw_url: str, allowed_urls: set[str]) -> bool:
    nu = _normalize_url(raw_url)
    if not nu:
        return False
    if nu in allowed_urls:
        return True
    # 兼容检索结果返回带 query 参数而模型引用去除了追踪参数的同一篇文章
    base_nu = nu.split("?", 1)[0].rstrip("/")
    for au in allowed_urls:
        base_au = au.split("?", 1)[0].rstrip("/")
        if base_nu == base_au:
            return True
    return False

# 确定性信任声明横幅（由代码硬注入每份情报顶部，绝不依赖大模型概率输出）
INTEL_DISCLAIMER_BANNER = (
    "> ⚠️ **信息来源与免责声明**：本报告所有公开信息均标注出处与年份，"
    "**仅供参考，可能已过时或因公司内部调整发生变化，不代表完全事实**。"
    "涉及具体项目组与团队归属请以官方招聘渠道及面试官一手沟通为准。\n\n"
)


def _resolve_clean_search_url(href: str) -> str:
    """解析并过滤搜索引擎返回的相对跳转链接（如 /go/v1/...）与包装重定向，确保只保留真实 http(s) 来源 URL。"""
    u = (href or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    parsed = urlparse(u)
    if parsed.scheme in ("http", "https"):
        qs = parse_qs(parsed.query)
        for key in ("uddg", "u", "url", "target"):
            if qs.get(key):
                inner = unquote(qs[key][0]).strip()
                if inner.startswith(("http://", "https://")):
                    return inner
        if parsed.netloc:
            return u
    return ""


def _ddgs_text_once(query: str, max_results: int = 4) -> list[dict]:
    with DDGS() as ddgs:
        raw = list(ddgs.text(query, max_results=max_results))
    cleaned = []
    for item in raw:
        real_url = _resolve_clean_search_url(item.get("href", ""))
        if real_url:
            cleaned.append({
                "title": item.get("title", ""),
                "url": real_url,
                "snippet": item.get("body", ""),
            })
    return cleaned


def web_search(query: str, max_results: int = 4) -> dict:
    """
    免费公开网页检索（DuckDuckGo / ddgs）：
    - 治本优化：若长搜索词无结果，自动截短为前 2-3 个核心关键词再试一次，大幅提高中文公司命中率；
    - 失败时诚实降级不编造，并标记 retryable=True 供前端一键重试。
    """
    tokens = [t for t in query.split() if t.strip()]
    candidates = [query]
    if len(tokens) > 3:
        candidates.append(" ".join(tokens[:3]))
    if len(tokens) > 2:
        candidates.append(" ".join(tokens[:2]))

    last_err = ""
    for q in candidates:
        try:
            results = _ddgs_text_once(q, max_results=max_results)
            if results:
                return {"status": "ok", "query": q, "results": results}
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"

    if last_err and "No results found" not in last_err:
        return {
            "status": "api_unavailable",
            "query": query,
            "results": [],
            "retryable": True,
            "message": "公开网页检索接口当前限流或网络波动，可点击上方重试按钮再跑一次（严禁模型凭记忆编造）。",
        }
    return {
        "status": "empty",
        "query": query,
        "results": [],
        "retryable": True,
        "message": "公开网络暂未检索到对应资料，可点击重试或更换关键词后再查（严禁模型脑补）。",
    }


def plan_jd_research(jd_text: str, user_focus: str = "", provider: str = "gemini-lite") -> tuple[dict, dict]:
    """
    阶段 2A（Planner 小模型）：解析任意中英文 JD，提炼招聘意图并生成 L1/L2/L3 检索词。
    """
    current_year = datetime.now().year
    focus_note = f"\n用户特别关注点：{user_focus}" if user_focus else ""
    prompt = f"""你是资深求职情报分析 Planner。请解析下方岗位 JD（可能是中文或英文），提取关键信息并设计 3 条高精准搜索词，用于调研该岗位背后的三层背景：
- L1：公司使命、核心价值观与用人文化
- L2：该部门/事业群在 {current_year - 1}-{current_year} 年的公开业务动态、新产品或 AI 战略
- L3：该岗位对应的具体项目组线索、近期面经或团队业务场景

只输出合法 JSON 对象，不要包含额外说明：
{{
  "company": "公司名",
  "department": "部门或事业群（没写则填未知）",
  "role_title": "岗位名称",
  "role_key": "从以下 7 个里选最匹配的一个: ai_pm | data_ds | swe_ai | ba_strategy | operations | aigc_design | general",
  "domain_focus": "该岗位所属的垂直行业/业务语境，如 游戏/互动娱乐、社会价值/公益科技(SSV)、影视/AIGC设计、地理空间、金融科技等",
  "location": "地点（没写则填未知）",
  "deadline": "投递/网申截止日期（若 JD 写了具体日期或‘招满即止/尽快到岗’请如实提取；未提及则固定填‘不确定截止日期’）",
  "language": "ZH 或 EN",
  "core_requirements": ["核心硬要求1", "核心硬要求2", "核心硬要求3"],
  "hidden_project_clues": ["从JD字里行间推断出该团队可能在做的方向线索1", "线索2"],
  "search_queries": {{
    "L1_culture": "简短精准 2-3 个词，如：丝路视觉 公司介绍 文化",
    "L2_department": "简短精准 2-3 个词（勿堆砌超过 4 个词），如：丝路视觉 AIGC 2025",
    "L3_project_and_interview": "简短精准 2-3 个词，如：丝路视觉 面试 经验"
  }}
}}
{focus_note}

【原始 JD】
{jd_text}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是精准的 JD 解析与检索规划引擎，只输出严格 JSON。",
        provider=provider,
        temperature=0.1,
    )
    match = re.search(r"\{.*\}", res["text"], re.S)
    if not match:
        raise ValueError(f"Planner 未输出合法 JSON，原始返回：\n{res['text'][:400]}")
    plan = json.loads(match.group())
    stats = {k: v for k, v in res.items() if k != "text"}
    return plan, stats


def verify_intel_citations(report_text: str, allowed_urls: set[str] | None = None) -> dict:
    """
    阶段 2D（确定性规则校验器，0 LLM 调用）：
    1. 核查报告中的具体事实/数据声明是否同时包含来源 URL 和年份；
    2. 若传入本次检索真实返回的 `allowed_urls`，严格核验链接是否真实出自检索结果，拦截“格式正确但凭空捏造的假 URL”；
    3. 检查是否对 L3 未知/涉密项目做了诚实披露标记。
    """
    checked_lines = []
    total_claims = 0
    verified_claims = 0
    flagged_claims = []
    fabricated_urls = []

    in_questions_section = False
    for line in report_text.splitlines():
        stripped = line.strip()
        if "面试反问" in stripped or "团队隐性偏好" in stripped:
            in_questions_section = True
        if not stripped or in_questions_section or stripped.startswith("#"):
            checked_lines.append(line)
            continue

        # 跳过已显式声明涉密/无公开数据的行
        if "🔒" in stripped or "暂无公开" in stripped or "未公开" in stripped:
            checked_lines.append(line)
            continue

        found_urls = URL_PATTERN.findall(stripped)
        if FACTUAL_CLAIM_PATTERN.search(stripped):
            total_claims += 1
            has_year = bool(YEAR_PATTERN.search(stripped))
            if not found_urls or not has_year:
                flagged_claims.append(stripped)
                checked_lines.append(line + FLAG_TAG)
            elif allowed_urls is not None:
                valid_urls = [u for u in found_urls if _url_in_allowed(u, allowed_urls)]
                bad_urls = [u for u in found_urls if u not in valid_urls]
                # 逐个链接严格核验：同一句中只要混入任意 1 个未命中真实检索结果的假链接，即整行拦截告警！
                if valid_urls and not bad_urls:
                    verified_claims += 1
                    checked_lines.append(line)
                else:
                    fabricated_urls.extend(_normalize_url(u) for u in bad_urls)
                    flagged_claims.append(stripped)
                    checked_lines.append(line + FAKE_URL_TAG)
            else:
                verified_claims += 1
                checked_lines.append(line)
        elif found_urls and allowed_urls is not None:
            bad_urls = [u for u in found_urls if not _url_in_allowed(u, allowed_urls)]
            if bad_urls:
                fabricated_urls.extend(_normalize_url(u) for u in bad_urls)
                flagged_claims.append(stripped)
                checked_lines.append(line + FAKE_URL_TAG)
            else:
                checked_lines.append(line)
        else:
            checked_lines.append(line)

    rate = round((verified_claims / total_claims) * 100, 1) if total_claims > 0 else 100.0
    has_l3_honest_disclosure = ("🔒" in report_text) or ("未公开" in report_text) or ("可能涉密" in report_text)
    return {
        "total_factual_claims": total_claims,
        "verified_claims": verified_claims,
        "verifiability_rate_pct": rate,
        "has_l3_honest_disclosure": has_l3_honest_disclosure,
        "flagged_claims": flagged_claims,
        "fabricated_urls": fabricated_urls,
        "checked_report": "\n".join(checked_lines),
    }


def run_company_research(
    jd_text: str,
    user_focus: str = "",
    platform: str = "",
    planner_provider: str = "gemini-lite",
    synthesizer_provider: str = "deepseek",
    interactive: bool = False,
) -> dict:
    """执行完整 Step 2 三层情报尽调流水线。"""
    # 1. Planner 拆解 JD 与检索计划
    plan, p_stats = plan_jd_research(jd_text, user_focus=user_focus, provider=planner_provider)
    queries = plan.get("search_queries", {})

    if interactive:
        print("\n📋 [Planner] 生成的三层情报检索计划：")
        for layer, q in queries.items():
            print(f"  - {layer}: {q}")
        extra = input("\n✋ [计划确认] 直接回车开搜；或输入你想追加检索的重点（如“转正率 团队氛围”）：").strip()
        if extra:
            queries["user_extra"] = f"{plan.get('company', '')} {plan.get('department', '')} {extra}"

    # 2. Researcher 联网实查（L1 / L2 / L3）
    evidence = {}
    for layer, q in queries.items():
        if q:
            evidence[layer] = web_search(q, max_results=4)

    # 3. Synthesizer 综合输出三层情报简报
    platform_note = (
        f"本次 JD 来源渠道为「{platform}」。若是「公司官网」等官方一手渠道，JD 本身的岗位要求与技术栈属于**官方一手信息（高可信）**，仅在缺少外部新闻/年报佐证其商业进展时注明“待第三方公开报道交叉验证”，切勿将官方 JD 贬低为低可信自述。"
        if platform
        else ""
    )
    synth_prompt = f"""你是 MicaCV 投前情报分析师。请严格基于下方的【JD 解析结果】和【实时联网检索素材】，生成一份「三层公司与项目组情报简报」，帮助求职者判断该岗位值不值得投、以及简历该往哪个方向发力。

【核心红线（必须严格遵守）】
1. **自然中文表达，严禁泄露内部程序变量名**：报告正文中**绝对不要出现** `hidden_project_clues`、`core_requirements`、`api_unavailable`、`DDGSException`、`empty` 等程序内部英文变量名或报错类名！请全部翻译为自然中文（如“JD 职责线索”、“核心任职要求”、“公开检索暂未命中或接口波动”）。
2. **来源与年份强制标注**：凡是引用了公开新闻/网站事实与数据，必须在同一行末尾附带素材中的真实链接与年份，格式：(来源: https://xxx, 2025)。
3. **渠道权威性说明**：{platform_note}
4. **绝不捏造 L3 保密项目**：如果联网素材中没有确凿披露该岗位对应的具体内部项目名称或保密细节，**严禁靠记忆瞎编**！必须明确标注 `**[🔒 L3具体项目未公开/可能涉密]**`，只列出从 JD 职责提取的合理方向推断（并标明“基于 JD 推断，非公开实锤”）。
5. **检索未命中诚实披露**：如果某层搜索未拿到有效结果，请简洁提示“该层公开资料暂未检索到或接口波动，可点击页面重试按钮再次检索”。

请严格按以下结构输出 Markdown（顶部先用 1 行标出投递截止日期）：
- **投递截止日期**：结合 JD 与公开检索结果写出明确截止时间（附来源与年份）或标注「招满即止」；若 JD 与公开资料均未提及，必须明确写出 **「不确定截止日期（建议尽早投递，具体以官网/招聘通道为准）」**，严禁编造日期！

### 一、L1 公司使命与用人文化
### 二、L2 部门/业务线近期动态（2025-2026）
### 三、L3 具体项目组线索与涉密留白披露
### 四、面试反问弹药清单（把 L3 未知缺口转化为 3 个高情商反问问题）
### 五、给 Step 4 简历定制的「团队隐性偏好指南」（3 条可落地建议）

【JD 解析结果】
{json.dumps(plan, ensure_ascii=False, indent=2)}

【实时联网检索素材】
{json.dumps(evidence, ensure_ascii=False, indent=2)}
"""
    s_res = call_llm(
        prompt=synth_prompt,
        system_prompt="你是严谨的求职情报分析师，坚持证据优先、涉密诚实留白、绝不编造内部信息。",
        provider=synthesizer_provider,
        temperature=0.2,
    )
    s_stats = {k: v for k, v in s_res.items() if k != "text"}

    # 4. 确定性规则核验（对照本次真实检索返回的 URL 白名单，拦截格式正确但捏造的假网址）
    allowed_urls = _extract_allowed_urls(evidence)
    audit = verify_intel_citations(s_res["text"], allowed_urls=allowed_urls)

    total_cost = round(p_stats["cost_usd"] + s_stats["cost_usd"], 6)
    total_tokens = p_stats["total_tokens"] + s_stats["total_tokens"]
    total_latency = round(p_stats["latency_sec"] + s_stats["latency_sec"], 2)

    return {
        "plan": plan,
        "evidence": evidence,
        "report_md": INTEL_DISCLAIMER_BANNER + audit["checked_report"],
        "audit": {k: v for k, v in audit.items() if k != "checked_report"},
        "routing_stats": {
            "planner": p_stats,
            "synthesizer": s_stats,
            "total_tokens": total_tokens,
            "total_cost_usd": total_cost,
            "total_latency_sec": total_latency,
        },
    }
