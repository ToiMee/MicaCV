"""
MicaCV | Step 5：跨模型毒舌评审官 & 匿名成对 A/B 盲测（Cross-Model LLM-as-a-Judge）
AI PM 核心设计：
1. 跨厂商交叉评审（防止模型“自己夸自己”）：DeepSeek 负责改写简历，强制换 Gemini 3 Flash 当毒舌裁判！
2. 打破求职黑盒：输出「15 秒 HR 速扫初筛结论（含最劝退的 2 个硬伤）」+「业务 Mentor 最刁钻的 3 个深挖追问」。
3. 去位置偏见的匿名 A/B 盲测（Randomized Pairwise Eval）：随机把原版简历与定制版打乱为 A/B 两份匿名盲评，
   量化验证 MicaCV 改写到底有没有变强（Win Rate）。
"""

import json
import random
import re
from datetime import datetime
from src.llm_client import call_llm


def _base_vendor(provider_name: str | None) -> str:
    p = (provider_name or "").strip().lower()
    if p.startswith("gemini"):
        return "gemini"
    if p.startswith("deepseek"):
        return "deepseek"
    if p.startswith("openai"):
        return "openai"
    return p


def critique_resume(
    resume_body_md: str,
    jd_text: str,
    judge_provider: str = "gemini",
    job_type: str = "intern",
    generator_provider: str | None = None,
) -> dict:
    """
    毒舌双视角诊断（Cross-Model Judge）：
    - 视角 1：15 秒 HR 速扫（过 / 边缘 / 淘汰 + 最劝退的 2 个硬伤 + 具体改法）
    - 视角 2：业务 Mentor 最可能深挖的 3 个追问（自动区分「实习生」与「全职校招/社招」真实评判尺度）
    """
    today_str = datetime.now().strftime("%Y-%m-%d")
    if job_type == "intern":
        bar_guidance = (
            "【评判尺度：实习生岗位（Intern）】\n"
            "- 必须按真实大厂**实习生一面/二面尺度**评审：重点看学习敏锐度、执行靠谱度、实操作品/自驱潜力、基础方法论与到岗稳定性；\n"
            "- **严禁拿 3–5 年资深全职专家的标准“上纲上线”刁难在校生**（例如不要强求实习生掌握后台完整归因报表或全盘商业操盘，也不要无端指责跨专业高学历学生“拿实习当跳板”）；\n"
            "- 3 个 Mentor 追问应聚焦候选人简历上实际做过的项目细节、思考过程与可迁移潜力，务实、具体、贴合真实实习面试。"
        )
    else:
        bar_guidance = (
            "【评判尺度：正式全职岗位（校招/社招 Full-time）】\n"
            "- 按大厂正式 HC 严苛标准评审：重点看独立业务闭环、关键 KPI/ROI 归因、复杂跨团队推进能力、技术/业务深度及长期职业契合度。"
        )

    prompt = f"""请你严格切换为**真实一线大厂招聘双视角裁判**（不要客套、不要说空泛夸奖，直接一针见血指问题），对照下方【目标岗位 JD】审阅这份【候选人简历】。

{bar_guidance}

【重要时间基准】当前真实系统日期是 `{today_str}`。所有早于 `{today_str}` 的入学与项目日期均为真实已发生经历，切勿因模型自身知识截止日期而误判为“未来时间”！

请只输出合法 JSON 对象：
{{
  "hr_15s_verdict": "PASS | BORDERLINE | REJECT",
  "hr_15s_score_out_of_10": 1到10的数字,
  "first_impression_15s": "模拟 HR 扫完前 1/3 版面后 15 秒内的真实内心 OS（2 句话）",
  "top_2_dealbreakers": [
    {{"issue": "最劝退硬伤 1", "fix": "可直接落地的具体改法（绝不建议造假，也绝不建议擅自承诺“可提前某年入职”等与学籍不符的表述）"}},
    {{"issue": "最劝退硬伤 2", "fix": "可直接落地的具体改法（绝不建议造假，也绝不建议编造未授权入职承诺）"}}
  ],
  "mentor_3_tough_questions": [
    {{"question": "业务 Mentor 看完简历后最刁钻的追问 1", "why_asked": "面试官真正想考察什么/怀疑哪里写虚了"}},
    {{"question": "追问 2", "why_asked": "考察点"}},
    {{"question": "追问 3", "why_asked": "考察点"}}
  ]
}}

【目标岗位 JD】
{jd_text}

【待评审简历】
{resume_body_md}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是极度挑剔的一线科技大厂 HR 与业务面试官，拒绝客套废话，只输出合法 JSON。",
        provider=judge_provider,
        temperature=0.2,
    )
    match = re.search(r"\{.*\}", res["text"], re.S)
    if not match:
        raise ValueError(f"Critique Judge 未输出合法 JSON：\n{res['text'][:400]}")
    data = json.loads(match.group())
    stats = {k: v for k, v in res.items() if k != "text"}
    actual_judge = stats.get("provider", judge_provider)
    fallback_used = bool(stats.get("fallback_used", False))
    is_cross = (
        _base_vendor(actual_judge) != _base_vendor(generator_provider)
        if generator_provider
        else not fallback_used
    )
    return {
        "critique": data,
        "requested_judge_provider": judge_provider,
        "actual_judge_provider": actual_judge,
        "judge_fallback_used": fallback_used,
        "is_true_cross_vendor": is_cross,
        "stats": stats,
    }


def pairwise_ab_eval(
    original_resume: str,
    tailored_resume: str,
    jd_text: str,
    judge_provider: str = "gemini",
    seed: int | None = None,
    job_type: str = "intern",
    generator_provider: str | None = None,
) -> dict:
    """
    匿名成对 A/B 盲测（去位置偏见）：
    随机决定原版与定制版谁是 A、谁是 B，让异构裁判模型投票选出唯一进一面的人选。
    """
    rng = random.Random(seed)
    tailored_is_a = rng.choice([True, False])
    resume_a = tailored_resume if tailored_is_a else original_resume
    resume_b = original_resume if tailored_is_a else tailored_resume
    stage_note = "（实习生岗位：重点看岗位相关性、实操潜力、简洁度与真实可信度）" if job_type == "intern" else "（正式全职岗位：重点看业务深度、量化结果与岗位硬匹配度）"

    prompt = f"""你是目标岗位的招聘负责人{stage_note}。现在只有 **1 个一面名额**，请严格对照下方【目标岗位 JD】，匿名盲评【简历 A】和【简历 B】两份简历，选出你更愿意发面试邀约的那一份。

评分维度（各 1-10 分）：
- relevance（与 JD 核心诉求的贴合度与排序聚焦度）
- impact_clarity（是否用清晰的问题→方案→结果逻辑讲清个人贡献，而非流水账）
- anti_fluff（去水分程度：没有无关水经历、没有空洞套话）

只输出合法 JSON 对象：
{{
  "winner": "A | B | TIE",
  "scores_A": {{"relevance": 0, "impact_clarity": 0, "anti_fluff": 0}},
  "scores_B": {{"relevance": 0, "impact_clarity": 0, "anti_fluff": 0}},
  "decisive_reason": "为什么选这份进一面而不是另一份（3 句话内说清核心胜负手）"
}}

【目标岗位 JD】
{jd_text}

【简历 A】
{resume_a}

【简历 B】
{resume_b}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是公正严苛的招聘负责人，执行匿名 A/B 盲评，只输出合法 JSON。",
        provider=judge_provider,
        temperature=0.1,
    )
    match = re.search(r"\{.*\}", res["text"], re.S)
    if not match:
        raise ValueError(f"A/B Judge 未输出合法 JSON：\n{res['text'][:400]}")
    raw = json.loads(match.group())

    raw_winner = raw.get("winner", "TIE").upper()
    if raw_winner == "A":
        mapped_winner = "tailored" if tailored_is_a else "original"
    elif raw_winner == "B":
        mapped_winner = "original" if tailored_is_a else "tailored"
    else:
        mapped_winner = "tie"

    scores_tailored = raw["scores_A"] if tailored_is_a else raw["scores_B"]
    scores_original = raw["scores_B"] if tailored_is_a else raw["scores_A"]

    stats = {k: v for k, v in res.items() if k != "text"}
    actual_judge = stats.get("provider", judge_provider)
    fallback_used = bool(stats.get("fallback_used", False))
    is_cross = (
        _base_vendor(actual_judge) != _base_vendor(generator_provider)
        if generator_provider
        else not fallback_used
    )
    return {
        "winner": mapped_winner,
        "blind_mapping": {"A": "tailored" if tailored_is_a else "original", "B": "original" if tailored_is_a else "tailored"},
        "scores_original": scores_original,
        "scores_tailored": scores_tailored,
        "decisive_reason": raw.get("decisive_reason", ""),
        "requested_judge_provider": judge_provider,
        "actual_judge_provider": actual_judge,
        "judge_fallback_used": fallback_used,
        "is_true_cross_vendor": is_cross,
        "stats": stats,
    }
