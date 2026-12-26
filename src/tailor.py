"""
MicaCV | Step 4：零幻觉定向简历重构 + 确定性反幻觉 Diff 校验器
AI PM 核心设计：
1. Markdown-First + 中/英双语：所有中间定制版本一律先输出纯净 .md，最终人工确认后再导 PDF。
2. 纯净正文 + 文末顾问批注（用户拍板方案 A）：简历正文绝不编造数字、绝不插入碍眼占位符；
   针对缺少量化指标的原始卡片，在文末单列「可补充量化建议清单」引导用户补充真实数据。
3. 确定性反幻觉校验器（0 大模型成本）：逐项比对生成简历 vs 原始事实库卡片，
   自动拦截 AI 擅自脑补的「数字/百分比」和「未出现过的硬技术栈」，守死零吹牛红线！
"""

import re
from src.llm_client import call_llm
from src.rubrics import build_rubric_guidance

# 高风险硬技能/工具词典（用于确定性校验 AI 是否擅自塞入用户原始库中不存在的技能）
HARD_SKILL_LEXICON = [
    "Kubernetes", "K8s", "Docker", "PyTorch", "TensorFlow", "Spark", "Hadoop", "Kafka",
    "Milvus", "Pinecone", "FAISS", "LangChain", "LangGraph", "LlamaIndex", "vLLM",
    "SFT", "LoRA", "RLHF", "DPO", "RAG", "Fine-tuning", "微调",
    "SQL", "MySQL", "PostgreSQL", "Redis", "MongoDB",
    "Python", "Java", "C++", "Go", "Rust", "TypeScript", "JavaScript", "React", "Vue",
    "GeoPandas", "ArcGIS", "QGIS", "Scikit-learn", "Pandas", "Tableau", "PowerBI",
    "Figma", "Axure", "Jira", "Mixpanel", "Amplitude", "A/B测试", "A/B Testing",
    "Chrome Extension", "GitHub", "Excel",
]

# 提取商业/量化指标数字（排除常见年份 2018-2030 与日期格式，支持千分位逗号如 $2,100）
METRIC_NUM_PATTERN = re.compile(
    r"(?<!\d)(?:HK\$\s*\d+(?:,\d{3})*(?:\.\d+)?|\$\s*\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:,\d{3})*(?:\.\d+)?\s*(?:个百分点|百分点|pp|%|％|倍|万|萬|千|亿|k\+|M\+|名|人|份|家|个月|个|區|区|周|天|小时|ms|s|star|stars))",
    re.IGNORECASE,
)

# 高风险未授权承诺/到岗/现居地捏造模式（防止模型为了迎合 HR 评审擅自编造到岗时间、出勤天数或居住地）
UNAUTHORIZED_CLAIM_PATTERNS = [
    re.compile(r"可提前.{0,8}入职"),
    re.compile(r"提前.{0,4}转正|接受.{0,6}实习转正"),
    re.compile(r"已协调.{0,6}课程"),
    re.compile(r"现居[\u4e00-\u9fa5A-Za-z]{2,8}"),
    re.compile(r"(?:随时|立即|即刻)到岗"),
    re.compile(r"每周.{0,6}[1-7一二三四五六七]\s*天"),
    re.compile(r"(?:可持续|连续实习)\s*\d+\s*个月"),
]

# 指标单位语义组：防止原库里的 "3%" 误放行简历里编造的 "3天" 或 "3个月"
UNIT_GROUPS = [
    {"%", "％", "pp", "个百分点", "百分点"},
    {"天"},
    {"个月"},
    {"周"},
    {"小时"},
    {"万", "萬"},
    {"千"},
    {"亿"},
    {"倍"},
    {"名", "人"},
    {"份"},
    {"家"},
    {"个", "处", "单", "条"},
    {"$", "hk$", "美元", "usd"},
]


def _unit_compatible_in_source(num_core: str, unit_raw: str, source_corpus: str) -> bool:
    """要求数字与语义兼容单位在原始事实库中同时贴近出现，杜绝 3% 误放行 3天 / 6个佛龛误放行 6个月。"""
    num_plain = num_core.replace(",", "")
    source_norm = re.sub(r"(?<=\d),(?=\d{3}\b)", "", source_corpus)
    u = unit_raw.strip().lower()
    if not u:
        return num_plain in source_norm
    allowed_units = {u}
    for grp in UNIT_GROUPS:
        if u in grp:
            allowed_units = grp
            break
    for m in re.finditer(rf"(?<!\d){re.escape(num_plain)}(?!\d)", source_norm):
        line_start = source_norm.rfind("\n", 0, m.start()) + 1
        line_end = source_norm.find("\n", m.end())
        if line_end == -1:
            line_end = len(source_norm)
        # 仅在同行且紧邻数字的 5 字符内匹配单位，绝不跨行误认
        left_seg = source_norm[max(line_start, m.start() - 4): m.start()].lower()
        right_seg = source_norm[m.end(): min(line_end, m.end() + 5)].lower()
        window = left_seg + right_seg
        if any(au in window for au in allowed_units):
            return True
    return False


def _format_cards_as_truth_ledger(cards: list[dict]) -> str:
    """将入选的本地原子卡片拼接为结构化唯一事实源（Truth Ledger）。"""
    blocks = []
    for idx, c in enumerate(cards, 1):
        m = c["meta"]
        blocks.append(
            f"### [卡片 {idx} | id={m['id']}]\n"
            f"- 标题: {m.get('title')}\n"
            f"- 分类: {m.get('category')} | 机构: {m.get('org')} | 角色: {m.get('role')} | 时间: {m.get('period')}\n"
            f"- 已核实技能 (verified_skills): {m.get('verified_skills', [])}\n"
            f"- 已核实数字 (verified_metrics): {m.get('verified_metrics', [])}\n"
            f"- 原始事实正文:\n{c['body']}\n"
        )
    return "\n".join(blocks)


def _split_resume_and_advisor_notes(full_md: str) -> tuple[str, str]:
    """拆分「纯净定制简历正文」与「文末 MicaCV 顾问批注区」，确保反幻觉校验聚焦在可投递简历正文。"""
    marker = "## 🧭 MicaCV 顾问批注区"
    en_marker = "## 🧭 MicaCV Advisor Notes"
    for m in (marker, en_marker):
        if m in full_md:
            idx = full_md.index(m)
            return full_md[:idx].strip(), full_md[idx:].strip()
    return full_md.strip(), ""


def verify_anti_hallucination(
    tailored_full_md: str,
    source_cards: list[dict],
    all_vault_cards: list[dict] | None = None,
) -> dict:
    """
    确定性反幻觉 Diff 校验器（0 大模型调用）：
    仅扫描「纯净定制简历正文」，与唯一事实库逐项比对：
      1. 脑补数字检测：严格比对本次入选卡片（绝不允许跨卡片乱挪数字或编造数字）；
      2. 虚构硬技能检测：比对全量事实库卡片（若候选人在事实库其他卡片中真实掌握 Python/SQL 等技能，不误报为虚构）。
    """
    resume_body, _ = _split_resume_and_advisor_notes(tailored_full_md)

    # 1) 数字/指标严格锚定本次入选卡片
    source_corpus_parts = []
    for c in source_cards:
        m = c["meta"]
        source_corpus_parts.append(str(m.get("title", "")))
        source_corpus_parts.append(" ".join(str(x) for x in m.get("verified_skills", [])))
        source_corpus_parts.append(" ".join(str(x) for x in m.get("verified_metrics", [])))
        source_corpus_parts.append(c["body"])
    source_corpus = "\n".join(source_corpus_parts)

    # 2) 硬技能白名单覆盖全量事实库（避免因某张含 Python 的项目未入选而误杀技能栏）
    skill_cards = all_vault_cards if all_vault_cards else source_cards
    skill_corpus_parts = []
    for c in skill_cards:
        m = c["meta"]
        skill_corpus_parts.append(str(m.get("title", "")))
        skill_corpus_parts.append(" ".join(str(x) for x in m.get("verified_skills", [])))
        skill_corpus_parts.append(c["body"])
    source_lower = "\n".join(skill_corpus_parts).lower()

    # 1. 检测脑补数字（数字 + 语义单位联合比对，杜绝原库 3% 误放行编造的 3天 / 6个佛龛误放行 6个月）
    hallucinated_numbers = []
    # 剔除 Markdown 溯源注释/链接干扰（含无协议前缀的 github.com/...）
    clean_body = re.sub(r"\[溯源:[^\]]+\]", "", resume_body)
    clean_body = re.sub(r"https?://\S+", "", clean_body)
    clean_body = re.sub(r"(?:www\.)?github\.com/\S+", "", clean_body, flags=re.IGNORECASE)
    for m in METRIC_NUM_PATTERN.finditer(clean_body):
        token = m.group().strip()
        num_m = re.search(r"\d+(?:,\d{3})*(?:\.\d+)?", token)
        num_core = num_m.group()
        num_plain = num_core.replace(",", "")
        unit_part = token.replace(num_core, "").strip()
        # 跳过纯年份数字（2018-2030）以及 "0到1" / "0-1" 常见产品惯用表达
        if num_plain.isdigit() and 2018 <= int(num_plain) <= 2030:
            continue
        if token in {"1个", "1名"} and "0" in clean_body[max(0, m.start() - 5):m.end() + 5]:
            continue
        if not _unit_compatible_in_source(num_core, unit_part, source_corpus):
            if token not in hallucinated_numbers:
                hallucinated_numbers.append(token)

    # 2. 检测虚构硬技能（词典中出现在正文但未出现在全量事实库的技能词）
    hallucinated_skills = []
    body_lower = clean_body.lower()
    for skill in HARD_SKILL_LEXICON:
        sk_lower = skill.lower()
        # 英文词用单词边界防止子串误伤（如 "Go" 误伤 "Google"）
        if re.fullmatch(r"[a-zA-Z0-9\+\-\.\/# ]+", skill):
            pattern = re.compile(rf"(?<![a-zA-Z0-9]){re.escape(sk_lower)}(?![a-zA-Z0-9])")
            in_body = bool(pattern.search(body_lower))
            in_source = bool(pattern.search(source_lower))
        else:
            in_body = sk_lower in body_lower
            in_source = sk_lower in source_lower

        if in_body and not in_source:
            hallucinated_skills.append(skill)

    # 3. 检测未授权到岗/现居地/提前入职承诺（严防 V2 为了迎合 HR 批评擅自编造“现居深圳/随时到岗/每周3天/可提前入职”）
    hallucinated_claims = []
    for pat in UNAUTHORIZED_CLAIM_PATTERNS:
        for cm in pat.finditer(clean_body):
            phrase = cm.group(0).strip()
            if phrase not in source_corpus and phrase not in hallucinated_claims:
                hallucinated_claims.append(phrase)

    total_violations = len(hallucinated_numbers) + len(hallucinated_skills) + len(hallucinated_claims)
    return {
        "zero_hallucination_pass": total_violations == 0,
        "hallucination_count": total_violations,
        "hallucinated_numbers": hallucinated_numbers,
        "hallucinated_skills": hallucinated_skills,
        "hallucinated_claims": hallucinated_claims,
    }


def _auto_repair_hard_hallucinations(
    resume_body: str,
    guardrail: dict,
    source_cards: list[dict],
    language: str = "ZH",
    provider: str = "deepseek",
    all_vault_cards: list[dict] | None = None,
    max_rounds: int = 2,
) -> tuple[str, dict, list[dict]]:
    """
    硬幻觉自动回炉自愈闭环（Auto-Repair Loop）：
    仅当确定性校验器检测到未授权数字 / 虚构硬技能 / 未授权到岗承诺时触发，
    精准定向删改违规词并复检，目标将硬幻觉出口压至严格 0（不压制正常的表达润色）。
    """
    repair_stats: list[dict] = []
    cur_body = resume_body
    cur_guard = guardrail
    truth_ledger = _format_cards_as_truth_ledger(source_cards)
    lang_note = "保持原中文结构与流畅度" if language.upper() == "ZH" else "Keep original English structure and crispness"

    for _ in range(max_rounds):
        if cur_guard["zero_hallucination_pass"]:
            break
        issues = []
        if cur_guard.get("hallucinated_numbers"):
            issues.append(f"- 事实库未出现的数字/指标：{', '.join(cur_guard['hallucinated_numbers'])}")
        if cur_guard.get("hallucinated_skills"):
            issues.append(f"- 事实库未出现的硬技能词：{', '.join(cur_guard['hallucinated_skills'])}")
        if cur_guard.get("hallucinated_claims"):
            issues.append(f"- 未授权的到岗/现居/提前入职承诺：{', '.join(cur_guard['hallucinated_claims'])}")
        issue_block = "\n".join(issues)

        repair_prompt = f"""你是 MicaCV 硬幻觉外科手术修复器。确定性校验器在下方【当前简历正文】中拦截到了以下【严禁出现的违规项】：
{issue_block}

请执行**最小范围定向删除/替换**，将上述每一项违规内容从正文中彻底消除，且严格遵守：
1. 仅移除或替换为下方【唯一事实库】中真实存在的数字与工具词；若原库没有对应数字/工具，直接删去该数字/技能词并用自然通顺的事实句衔接；
2. 严禁引入任何新的未授权数字、硬技能词或到岗/现居/提前入职承诺；
3. 保留原有模块顺序、标题日期格式、`[溯源: ...]` 标签与流畅度，不要无故缩水或改写无关段落；{lang_note}；
4. 只输出修复后的纯净 Markdown 简历正文（不要输出解释文字或顾问批注区）。

【唯一事实库】
{truth_ledger}

【当前简历正文】
{cur_body}
"""
        r = call_llm(
            prompt=repair_prompt,
            system_prompt="你是精准的硬幻觉修复器，只定向消除违禁数字、虚构硬技能和未授权承诺，绝不引入新违规。",
            provider=provider,
            temperature=0.0,
        )
        repair_stats.append({k: v for k, v in r.items() if k != "text"})
        cand_body = _split_resume_and_advisor_notes(r["text"])[0].strip()
        cand_guard = verify_anti_hallucination(cand_body, source_cards, all_vault_cards=all_vault_cards)
        if cand_guard["hallucination_count"] <= cur_guard["hallucination_count"]:
            cur_body = cand_body
            cur_guard = cand_guard
        if cur_guard["zero_hallucination_pass"]:
            break

    return cur_body, cur_guard, repair_stats


def _merge_llm_stats(base_stats: dict, extra_stats: list[dict]) -> dict:
    """合并主生成与自动自愈轮次的 token / 耗时 / 成本，确保评测账单 100% 透明真实。"""
    merged = dict(base_stats)
    merged["repair_rounds"] = len(extra_stats)
    for st in extra_stats:
        merged["input_tokens"] = merged.get("input_tokens", 0) + st.get("input_tokens", 0)
        merged["output_tokens"] = merged.get("output_tokens", 0) + st.get("output_tokens", 0)
        merged["latency_s"] = round(merged.get("latency_s", 0.0) + st.get("latency_s", 0.0), 3)
        merged["cost_usd"] = round(merged.get("cost_usd", 0.0) + st.get("cost_usd", 0.0), 6)
    return merged


def tailor_resume_md(
    selected_cards: list[dict],
    education_cards: list[dict],
    jd_text: str,
    intel_summary: str = "",
    role_key: str = "ai_pm",
    domain_focus: str = "",
    language: str = "ZH",
    provider: str = "deepseek",
    job_type: str = "intern",
    all_vault_cards: list[dict] | None = None,
    interests_text: str = "",
) -> dict:
    """
    执行 Step 4：基于双轴标杆范式 + 团队情报 + 唯一事实库，生成 Markdown 定制简历与顾问批注，
    并自动跑确定性反幻觉 Diff 校验器。
    """
    interests_clean = (interests_text or "").strip()
    interest_cards = []
    if interests_clean:
        interest_cards.append({
            "meta": {
                "id": "user_interests",
                "title": "候选人主动填写的个人兴趣爱好",
                "category": "interests",
                "verified_skills": [],
                "verified_metrics": [],
            },
            "body": f"- 个人兴趣爱好：{interests_clean}",
        })
    all_source_cards = education_cards + selected_cards + interest_cards
    eff_vault_cards = (list(all_vault_cards) + interest_cards) if all_vault_cards else None
    has_direct_internship = any(c["meta"].get("category") == "internship" for c in selected_cards)
    rubric_text = build_rubric_guidance(
        role_key=role_key,
        domain_focus=domain_focus,
        has_direct_internship=has_direct_internship,
    )
    truth_ledger = _format_cards_as_truth_ledger(all_source_cards)
    interests_prompt_note = (
        f"\n     - **个人兴趣爱好（用户本次主动填写）**：`{interests_clean}` —— 请在底部模块（如 `## 技能与兴趣` / `## Skills & Interests`）单列 1 行简洁的 `- **兴趣爱好**：...`（英文 `- **Interests**: ...`），并可按需自然呼应「个人简介」第 2 要素，绝不编造未填写的爱好。"
        if interests_clean
        else ""
    )

    lang_instruction = (
        "请使用专业、地道的**中文**撰写简历（保留必要英文技术专有名词）。顾问批注标题必须严格使用 `## 🧭 MicaCV 顾问批注区`。"
        if language.upper() == "ZH"
        else "Write the resume in crisp, ATS-friendly **English** using strong action verbs (Google XYZ style). Use exact heading `## 🧭 MicaCV Advisor Notes` for the bottom notes section."
    )

    prompt = f"""你是 MicaCV 零幻觉定制简历架构师。请严格基于下方【唯一事实库（Truth Ledger）】，结合【目标岗位 JD】、【团队隐性偏好情报】与【双轴标杆范式】，输出一份**一页纸密度、纯净可直接微调的 Markdown 定制简历**。

【绝对红线 — 违背任意一条即判定失败】
1. **严禁脑补任何数字/指标**：简历正文中**绝对不许**出现唯一事实库里没有的任何百分比、用户数、金额、时间降幅或规模数字！如果某张卡片 `verified_metrics` 为空，就用扎实的“痛点→方案取舍→真实交付形态”写清楚，**严禁在简历正文里塞 `[待补充]` 占位符**，把可补充量化建议放到文末的顾问批注区！
2. **严禁虚构硬技能或未经授权的入职承诺**：简历正文中**绝对不许**添加唯一事实库里没出现过的技术栈或工具词；**也严禁擅自编造「可提前至某年入职」「可提前全职转正」等事实库中未明确授权的入职/学籍承诺**！JD 要求但原库缺失的能力，统一放进文末批注区的「硬缺口与面试应对建议」。
3. **保留排序与溯源指针**：严格按照【唯一事实库】里入选经历的先后顺序排版，每段经历标题末尾用轻量化标签标出溯源卡片，如 `[溯源: exp_02_mica_space]`。
4. **严格一页纸铁律（绝不超 1 页）与「单行 > 8 字」防短尾排版纪律**：
   - **严格 1 页 A4 上限（全量保留但极致紧凑）**：入选的每一段实习/项目/实践都必须写入正文，同时全文必须严格控制在 **1 页 A4 以内**（总中文字数建议 `660–780` 字，总 Bullet 条数 ≤ 12 条，确保最终渲染稳落一页内、绝不跨页！）。
   - **分层篇幅分配**：最核心的前 2 段写 **2–3 条紧凑 Bullet**；其余 3–4 段（含非垂直实习）严格写 **1–2 条精炼短句**；`教育背景` 每段学历用 **1 行紧凑概括**（不拆多条啰嗦列表）；`技能` 严格压缩在 **2 行以内**。
   - **标题行规范（确保日期自动右对齐）**：每段学历、实习、项目的标题行必须独占一行，有起止时间时写成 `**机构或项目名｜角色或学位** | 202X.XX–202X.XX`（**严禁加注「预计」「预计毕业」**）；若该卡片无起止时间，末尾严禁多打孤立的 `|` 或 `｜`；标题行与下方内容之间空一行！
   - **「最后一行必须超过 8 个字」硬性防短尾规则**：每条中文 Bullet 换行后，**最后一行绝不允许只剩 1–8 个字**（A4 每行约 44–48 个中文字：单行请控制在 **20–43 字**，双行请控制在 **55–88 字**，避开 45–53 字的短尾雷区！若只多出几个字，必须精简删去虚词压缩回上一行）。
   - **永久禁词规范**：严禁出现「观摩」「中外合作」「网页版」「预计」等字样（协作参与写「协作/协助」而非「观摩」）。
   - **按岗位受众翻译表达视角（拒绝生硬堆砌技术黑话）**：面向管培生、产品、运营、市场等非纯研发岗写 AI/数据项目时，**必须突出“发现业务痛点 → 方案取舍与推进 → 可验证业务/效率结果”的解决思路**，而非罗列技术架构与模型术语；小组合作项目必须写明**个人明确分工**（如“负责建模与验证”），量化降幅须交代清晰基线（如“MAE 由 9.132 降至 6.264 个百分点”）。
   - 当前求职类型为 **{"实习生岗位（侧重快速上手、执行靠谱度、实操作品与可迁移潜力）" if job_type == "intern" else "正式全职岗位（侧重业务闭环、量化产出与独立负责深度）"}**。
   - 如果事实库中包含 `exp_00_domain_profile`（用户主动采访补充的行业体验/游戏理解等真实积累），请自然融入「个人简介」或对应模块，增强团队贴合度。
5. {lang_instruction}

请严格按以下两部分输出：
- **第一部分：纯净定制简历正文（Markdown）**，严格遵守以下**黄金模块顺序**（绝不乱改顺序，绝不把大块作品集塞到最顶部，绝不写「本人专业不对口」类自我减分说明，正文绝不出现 `[待补充]`）：
  1. **`## 个人简介`（英文版用 `## Profile` — 必须是 1 段极简连贯的纯文本短段落，绝对禁止分点 `-`/`•`，绝对禁止出现「岗位匹配能力：」「行业经验：」「AI 实践与成果：」等小标题！）**：
     - **中文严格控制在 75–105 字以内（A4 纸面严格 2 行内）**，英文 **40–55 词以内（2 行内）**；
     - 用 2–3 句极简干练的话自然融合三要素（① 与目标岗最贴合的核心能力；② 对目标行业的真实体验/习惯，事实库没写绝不编造；③ 用 AI 开发/验证产品的具体事实，严禁只写“熟练使用 AI”）。
     - 风格示例（仅学精炼节奏，内容必须100%忠于事实库）：`港大硕士在读，具备跨境电商、内容运营与数据分析经验；长期关注港台游戏社区与用户评论，善于从反馈中优化内容；独立用 AI 开发并评测开源求职 Agent 与对话插件，具备完整产品迭代能力。`
  2. **`## 教育背景`（英文版 `## Education`）**：在校生/应届生固定紧跟个人简介排第 2；日期直接写 `2026.09–2027.12`（**严禁写「预计」「预计毕业」**），不写「中外合作」；**必须保留各校具体专业与学位名称**（如事实库中的理学学士 / 管理学学士），每段学历正文紧凑控制在 1 行（含专业学位 + 总 GPA/均分 + 3–4 门相关课程名，**严禁单科分数**）。
  3. **实习经历与项目经历（分开呈现、全量保留）**：当同时入选了正式实习（`internship`）与项目实践（`project`）时，**必须分成 `## 项目与实践经历` 和 `## 实习经历` 两个清晰模块**（英文 `## Projects & Practice` 与 `## Internship Experience`），谁与目标 JD 更强相关就把哪个模块放前面，确保正式实习不被项目淹没、也不会被遗漏！每段标题行（`**名称｜角色** | 时间`）与下方 `- ` 要点之间务必空一行。
  4. **`## 技能`（英文版 `## Skills`；若事实库确有已核实作品集链接/代表作，可用 `## 技能与作品` 在底部紧凑占 1–2 行收尾）**：
     - 只列行业通用的真实工具、技术栈与专业方法论（且必须源自事实库）；
     - **严禁出现「已核实技能」等内部术语，严禁出现「观摩」「初步了解」等显弱措辞，严禁把「ERP」或单项目具体功能名（如“ATS PDF 导出”“反幻觉 Diff 校验”“MLLM 识图”）塞进技能栏**（可概括为事实库已有的通用技术如 `Streamlit、AI Agent 工作流、多模态 API 集成`）；
     - **语言栏保持极简**：只写考试或等级名称（如 `雅思 6.5、CET-6`），**严禁**在语言后附加任何括号解释或“普通话母语 / 具备全英文汇报实践”等冗余描述。{interests_prompt_note}
- **第二部分：`## 🧭 MicaCV 顾问批注区`（英文版用 `## 🧭 MicaCV Advisor Notes`）**，包含 4 小节：
  1. **排序与迁移意图说明**（解释为何把第 1 段经历置顶、以及非垂直经历如何向目标岗迁移）；
  2. **可补充量化建议清单**（针对 `verified_metrics` 较薄的卡片，提示用户自己还能补充哪些真实数据）；
  3. **硬缺口（Gap）与面试诚实应对建议**（列出 JD 要求但事实库缺失的硬技能，绝不造假写入简历，给出诚实应对思路）；
  4. **导出 PDF 前人工终审清单**。

{rubric_text}

【目标岗位 JD】
{jd_text}

【Step 2 团队隐性偏好情报摘要】
{intel_summary[:1500]}

【唯一事实库（Truth Ledger — 唯一允许使用的事实来源）】
{truth_ledger}
"""

    res = call_llm(
        prompt=prompt,
        system_prompt="你是绝对忠实于事实的顶级简历重构顾问，擅长 Google XYZ 写法，绝不编造任何不存在的数字或硬技能。",
        provider=provider,
        temperature=0.2,
    )
    stats = {k: v for k, v in res.items() if k != "text"}
    body_md, notes_md = _split_resume_and_advisor_notes(res["text"])
    guardrail = verify_anti_hallucination(body_md, all_source_cards, all_vault_cards=eff_vault_cards)
    repair_stats: list[dict] = []
    if not guardrail["zero_hallucination_pass"]:
        body_md, guardrail, repair_stats = _auto_repair_hard_hallucinations(
            body_md,
            guardrail,
            all_source_cards,
            language=language,
            provider=provider,
            all_vault_cards=eff_vault_cards,
            max_rounds=2,
        )
    full_md = f"{body_md.strip()}\n\n{notes_md}".strip() if notes_md else body_md.strip()
    stats = _merge_llm_stats(stats, repair_stats)

    return {
        "language": language.upper(),
        "role_key": role_key,
        "domain_focus": domain_focus,
        "full_md": full_md,
        "resume_body_md": body_md,
        "advisor_notes_md": notes_md,
        "anti_hallucination_audit": guardrail,
        "repair_rounds": len(repair_stats),
        "stats": stats,
    }


def refine_resume_with_critique(
    v1_body_md: str,
    approved_fixes: list[dict],
    source_cards: list[dict],
    jd_text: str,
    language: str = "ZH",
    provider: str = "deepseek",
    all_vault_cards: list[dict] | None = None,
) -> dict:
    """
    有界 1 轮精修（Bounded Self-Refinement, max_rounds=1）：
    仅按用户勾选批准的毒舌建议定向修订 V1 初稿，严防裁判把模型逼出幻觉，
    修订后立即复跑 0 LLM 成本确定性反幻觉 Diff 校验。
    """
    truth_ledger = _format_cards_as_truth_ledger(source_cards)
    fixes_text = "\n".join(
        f"- 硬伤：{item['issue']}\n  批准改法：{item['fix']}"
        for item in approved_fixes
    )
    lang_note = "使用简洁专业的中文输出" if language.upper() == "ZH" else "Output in crisp, ATS-friendly English"

    prompt = f"""你是 MicaCV 零幻觉定向精修引擎。请严格基于下方【用户批准采纳的修订意见】，对【V1 简历正文】进行**唯一 1 轮精准优化**，输出改进后的纯净 Markdown 简历正文（不要输出顾问批注区，不要输出额外解释）。

【绝对反幻觉与版式红线 — 防止被毒舌建议逼出造假或破坏版式！】
1. **绝不因裁判催促“缺数据”而编造任何事实库里不存在的数字、百分比、用户量或时间！** 如果某条建议希望补充数字但下方【唯一事实库】里没有对应数据，请改为强化痛点、方案取舍与业务迁移逻辑的清晰度，严禁虚构数字！
2. **绝不塞入事实库里不存在的硬技术栈/工具词，也绝不编造「可提前至某年入职」「可接受提前转正」等事实库未明确授权的入职/学籍承诺！**
3. **严禁破坏简历黄金模块顺序、一页纸上限与防短尾行纪律**：
   - 必须保持 `个人简介 → 教育背景 → 实习/项目/实践经历 → 技能` 的固定顺序，**整份简历必须严格落在一页 A4 内（绝不超页！）**；
   - **`## 个人简介` / `## Profile` 必须保持为 1 段 70–95 中文字（严格 2 行内）的连贯纯文本短段落，严禁拆成多个 `- ` 分点或加粗小标题！**
   - **严禁出现「预计」「中外合作」「观摩」「网页版」及 `[待补充]` 占位符**，也绝不写“本人非XX专业”类自贬声明；
   - **「最后一行必须超过 8 个字」**：每条 Bullet 换行后末尾一行必须 > 8 个中文字（单行 20–43 字，双行 55–88 字），若冒出 1–8 个字必须删去虚词压缩回上一行！
4. 每段标题与下方 `- ` 列表之间保留空行，保留原有的 `[溯源: ...]` 标签，{lang_note}。

【用户批准采纳的修订意见】
{fixes_text}

【目标岗位 JD】
{jd_text}

【唯一事实库（Truth Ledger — 唯一允许使用的事实来源）】
{truth_ledger}

【V1 简历正文】
{v1_body_md}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是严谨的零幻觉简历精修专家，只按用户批准的意见优化表达与聚焦度，绝不被压力逼出编造数字或技能。",
        provider=provider,
        temperature=0.2,
    )
    refined_body = _split_resume_and_advisor_notes(res["text"])[0]
    guardrail = verify_anti_hallucination(refined_body, source_cards, all_vault_cards=all_vault_cards)
    repair_stats: list[dict] = []
    if not guardrail["zero_hallucination_pass"]:
        refined_body, guardrail, repair_stats = _auto_repair_hard_hallucinations(
            refined_body,
            guardrail,
            source_cards,
            language=language,
            provider=provider,
            all_vault_cards=all_vault_cards,
            max_rounds=2,
        )
    stats = _merge_llm_stats({k: v for k, v in res.items() if k != "text"}, repair_stats)
    return {
        "refined_body_md": refined_body,
        "anti_hallucination_audit": guardrail,
        "repair_rounds": len(repair_stats),
        "stats": stats,
    }
