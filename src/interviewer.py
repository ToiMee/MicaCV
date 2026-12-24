"""
MicaCV | Step 3.5（V1.1 升级）：JD 自动定岗 + 主动缺口采访（Active Gap Interview）
产品设计意图（源自真实用户 Review 迭代）：
1. 不再要求用户手动指定 --role / --domain，自动从 JD 判定「职能骨架 × 垂直行业语境」。
2. 解决“事实库缺量化指标”与“JD 隐性软偏好（如爱玩游戏/关注社会价值 SSV）未记录在旧简历里”的问题：
   - 动笔写简历前，系统主动生成一份包含特定 `[填写区]` 的补充采访表单（gap_form.md）或终端问答；
   - 用户只在特定区域填写真实补充信息 → 自动回写进本地事实库卡片（更新 verified_metrics 与人工补充区）
     → Step 4 重新读入最新事实库，自然融入定制 CV，且 100% 通过确定性反幻觉校验！
"""

import json
import re
from pathlib import Path
import yaml
from src.llm_client import call_llm
from src.selector import update_card_frontmatter

METRIC_EXTRACT_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|％|倍|万|萬|千|亿|k\+|M\+|名|人|份|家|个|區|区|天|周|月|小时|ms|s|star|stars|条|轮))",
    re.IGNORECASE,
)


def auto_classify_jd(jd_text: str, provider: str = "gemini-lite") -> tuple[dict, dict]:
    """根据粘贴进来的 JD 自动定岗（职能骨架 role_key × 垂直行业语境 domain_focus）。"""
    prompt = f"""请快速分析下方岗位 JD，自动判定它的「通用职能骨架」和「垂直行业/业务语境」。只输出合法 JSON 对象：
{{
  "company": "公司名（没写填未知）",
  "department": "部门/事业群（没写填未知）",
  "role_title": "岗位名称",
  "role_key": "必须是以下之一: ai_pm | data_ds | swe_ai | ba_strategy | operations | aigc_design | general",
  "domain_focus": "垂直行业或业务语境（如：游戏/互动娱乐、可持续社会价值/公益科技、地理空间、电商零售等）",
  "soft_domain_preferences": ["该岗位隐性看重的领域兴趣或背景1", "偏好2"]
}}

【JD 原文】
{jd_text}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是精准的岗位分类器，只输出严格 JSON。",
        provider=provider,
        temperature=0.1,
    )
    match = re.search(r"\{.*\}", res["text"], re.S)
    if not match:
        raise ValueError(f"自动定岗未返回合法 JSON：\n{res['text'][:300]}")
    data = json.loads(match.group())
    stats = {k: v for k, v in res.items() if k != "text"}
    return data, stats


def generate_gap_questions(
    selected_cards: list[dict],
    jd_text: str,
    jd_profile: dict,
    intel_summary: str = "",
    provider: str = "deepseek",
) -> tuple[list[dict], dict]:
    """
    对比「JD + 团队情报」与「当前入选事实库卡片」，主动生成 2-4 个高价值补充采访问题：
      - metric_gap: 针对某张卡片缺少量化指标或项目背景（S）单薄，追问真实数据/规模；
      - domain_gap: 针对 JD 隐性看重但事实库未提及的垂直背景（如游戏体验/SSV社会价值/美妆洞察），主动询问用户真实积累。
    """
    cards_brief = [
        {
            "id": c["meta"]["id"],
            "title": c["meta"]["title"],
            "verified_metrics": c["meta"].get("verified_metrics", []),
            "verified_skills": c["meta"].get("verified_skills", []),
            "body_preview": c["body"][:350],
        }
        for c in selected_cards
    ]

    prompt = f"""你是 MicaCV 主动采访助手。在动笔写定制简历之前，请对比下方【目标岗位 JD 与定岗画像】、【团队情报】以及【候选人当前入选的真实事实库卡片】，找出最影响简历含金量的 3 个信息缺口，并向用户提出精准、好回答的采访问题。

要求：
1. 至少 1 个问题针对 `metric_gap`（追问缺少真实数字或 S 背景偏薄的核心卡片，例如：开发耗时、自测样本数、处理数据规模、Star/用户数等）。
2. 至少 1 个问题针对 `domain_gap`（直接服务于简历顶部的 **Profile 支柱②「行业经验或深度爱好」**：当事实库未体现目标行业理解时，主动追问用户具体、真实的行业习惯——例如应聘游戏岗追问游戏偏好、关注版本更新或主动反馈 Bug 的习惯；应聘 SSV/金融/美妆等追问真实关注或拆解经历）。
3. 若事实库缺少 **Profile 支柱③「AI 实践与成果」**（即用 AI 解决实际工作/项目问题并产出成果的具体案例，而非仅会用工具），也应针对性追问 1 题。
4. 问题要具体、友善，并给用户 1 句简短填写示例，降低思考负担。
5. 只输出合法 JSON 数组（2-4 题）：
[
  {{
    "qid": "Q1",
    "gap_type": "metric_gap | domain_gap | context_gap",
    "target_card_id": "对应卡片的 id；若属于个人行业兴趣/通用背景则填 domain_profile",
    "question": "向用户提问的具体问题",
    "example_answer": "简短的真实填写示例（提醒用户按自己真实情况填，没有可留空）"
  }}
]

【JD 自动定岗画像】
{json.dumps(jd_profile, ensure_ascii=False, indent=2)}

【目标 JD】
{jd_text}

【团队情报摘要】
{intel_summary[:1000]}

【入选事实库卡片】
{json.dumps(cards_brief, ensure_ascii=False, indent=2)}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是严谨的求职采访顾问，只追问真实可补充的高价值事实，只输出合法 JSON。",
        provider=provider,
        temperature=0.2,
    )
    match = re.search(r"\[.*\]", res["text"], re.S)
    if not match:
        raise ValueError(f"采访问题生成未返回合法 JSON：\n{res['text'][:300]}")
    questions = json.loads(match.group())
    stats = {k: v for k, v in res.items() if k != "text"}
    return questions, stats


def export_gap_form_md(questions: list[dict], jd_profile: dict, out_path: Path) -> Path:
    """
    将采访问题导出为结构化特定填写区 Markdown（gap_form.md）。
    用户在 `> 填写区：` 后面填完真实数据后，系统可一键读取并回写进本地事实库卡片，再自动融入 CV。
    """
    lines = [
        f"# MicaCV 主动缺口采访表（{jd_profile.get('company', '')} · {jd_profile.get('role_title', '')}）",
        "",
        f"- **自动识别职能骨架**: `{jd_profile.get('role_key')}`",
        f"- **自动识别垂直语境**: `{jd_profile.get('domain_focus')}`",
        "- **填写说明**：请在每题下方的 `> 填写区：` 后填写真实补充信息（没有就留空，绝不造假）；填完保存后运行回写，MicaCV 会自动存入你的本地事实库并自然揉进定制简历！",
        "",
        "---",
        "",
    ]
    for q in questions:
        lines.extend([
            f"## {q['qid']}｜[{q['gap_type']}] 目标卡片：`{q['target_card_id']}`",
            f"- **问题**：{q['question']}",
            f"- *参考示例*：{q['example_answer']}",
            "",
            "> 填写区：",
            "",
            "---",
            "",
        ])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def apply_gap_answers_to_vault(
    answers: list[dict],
    cards: list[dict],
    vault_dir: Path,
) -> list[str]:
    """
    将用户在特定区域填写的真实补充信息，自动回写至对应的本地事实库 Markdown 卡片：
    - 若对应具体经历卡片：追加至 `## 人工补充细节` 并自动提取新数字并入 YAML `verified_metrics`；
    - 若对应 `domain_profile`（行业兴趣/垂直背景）：自动创建/追加至 `exp_00_domain_profile.md`。
    """
    card_map = {c["meta"]["id"]: c for c in cards}
    updated_files = []

    for item in answers:
        ans_text = str(item.get("answer", "")).strip()
        if not ans_text:
            continue
        target_id = item.get("target_card_id", "domain_profile")
        new_metrics = METRIC_EXTRACT_RE.findall(ans_text)

        if target_id in card_map:
            card = card_map[target_id]
            p = Path(card["file_path"])
            raw = p.read_text(encoding="utf-8")
            addition = f"\n- [主动采访补充 · {item.get('qid', '')}] {ans_text}\n"
            p.write_text(raw.rstrip() + addition, encoding="utf-8")

            if new_metrics:
                merged = list(card["meta"].get("verified_metrics") or [])
                for nm in new_metrics:
                    if nm not in merged:
                        merged.append(nm)
                update_card_frontmatter(str(p), {"verified_metrics": merged})
            updated_files.append(str(p))
        else:
            # 写入通用垂直背景/行业兴趣事实卡片（如游戏体验/SSV社会价值关注点）
            profile_path = vault_dir / "exp_00_domain_profile.md"
            if not profile_path.exists():
                fm = {
                    "id": "exp_00_domain_profile",
                    "title": "个人垂直领域深度体验与行业洞察（主动采访沉淀）",
                    "category": "domain_profile",
                    "org": "个人真实积累",
                    "role": "深度用户 / 行业观察者",
                    "period": "",
                    "domain_tags": ["行业理解", "产品体验"],
                    "verified_skills": [],
                    "verified_metrics": new_metrics,
                    "is_core": False,
                    "not_for": [],
                }
                yaml_block = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False).strip()
                profile_path.write_text(
                    f"---\n{yaml_block}\n---\n\n"
                    f"# 个人垂直领域深度体验与行业洞察\n\n"
                    f"## 原始事实记录（Truth Ledger — 由用户主动采访亲口确认）\n"
                    f"- [{item.get('question', '')[:30]}] {ans_text}\n",
                    encoding="utf-8",
                )
            else:
                raw = profile_path.read_text(encoding="utf-8")
                profile_path.write_text(
                    raw.rstrip() + f"\n- [{item.get('question', '')[:30]}] {ans_text}\n",
                    encoding="utf-8",
                )
            updated_files.append(str(profile_path))

    return updated_files


def parse_filled_gap_form(form_path: Path) -> list[dict]:
    """解析用户手动编辑保存后的 gap_form.md 中的 `> 填写区：` 内容。"""
    text = form_path.read_text(encoding="utf-8")
    blocks = re.split(r"(?=^## Q\d+｜)", text, flags=re.M)
    parsed = []
    for b in blocks:
        header = re.search(r"^## (Q\d+)｜\[([^\]]+)\]\s*目标卡片：`([^`]+)`", b, re.M)
        if not header:
            continue
        q_match = re.search(r"^- \*\*问题\*\*：(.+)$", b, re.M)
        ans_match = re.search(r"^> 填写区：(.*)$", b, re.M)
        ans = ans_match.group(1).strip() if ans_match else ""
        if ans:
            parsed.append({
                "qid": header.group(1),
                "gap_type": header.group(2),
                "target_card_id": header.group(3),
                "question": q_match.group(1).strip() if q_match else "",
                "answer": ans,
            })
    return parsed
