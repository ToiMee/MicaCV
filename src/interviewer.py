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
from datetime import datetime
from pathlib import Path
import yaml
from src.llm_client import call_llm
from src.selector import update_card_frontmatter

DATED_SUPP_RE = re.compile(r"^- \[(\d{4}-\d{2}-\d{2})\]\s+(.+)$")

METRIC_EXTRACT_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|％|倍|万|萬|千|亿|k\+|M\+|名|人|份|家|个|區|区|天|周|月|小时|ms|s|star|stars|条|轮))",
    re.IGNORECASE,
)


def check_jd_eligibility(
    jd_text: str,
    education_cards: list[dict],
    user_profile: dict | None = None,
) -> list[dict]:
    """
    0 成本确定性岗位硬门槛预检（在花钱生成简历前提前提示，不阻塞用户最终决定）：
    1. 毕业届别（如 JD 要求 2027 届在读 / 2026 届应届 vs 候选人教育卡片毕业年份）；
    2. 最低学历门槛（如 JD 要求博士 / 硕士及以上 vs 候选人最高学历）；
    3. 最短实习时长（如 JD 要求连续实习 6 个月以上 vs 个人资料可实习时长）。
    """
    warnings: list[dict] = []
    jd = jd_text or ""
    edu_text = "\n".join(
        f"{c['meta'].get('title', '')} {c['meta'].get('period', '')} {c.get('body', '')}"
        for c in (education_cards or [])
    )

    # 1. 毕业届别核验（精准区分硬门槛 vs “优先/毕业年份不限”等软偏好，并支持“2025届–2027届”年份区间展开！）
    no_cohort_limit = bool(re.search(r"毕业年份不限|届别不限|不限届别|毕业时间不限|年级不限", jd))
    jd_hard_cohorts: set[int] = set()
    if not no_cohort_limit:
        # 先展开届别区间（如 "2025届–2027届" / "2025-2027届" -> {2025, 2026, 2027}）
        range_spans: list[tuple[int, int]] = []
        for rm in re.finditer(r"(202[4-9])\s*届?\s*[-–—至到~]\s*(202[4-9])\s*届?", jd):
            y1, y2 = int(rm.group(1)), int(rm.group(2))
            range_spans.append((rm.start(), rm.end()))
            tail = jd[rm.end(): rm.end() + 10]
            if re.search(r"^(?:[\u4e00-\u9fa5]{0,4})?(?:优先|加分|更佳)", tail):
                continue
            for yr in range(min(y1, y2), max(y1, y2) + 1):
                jd_hard_cohorts.add(yr)

        for m in re.finditer(
            r"(202[5-9])\s*(?:届|年(?:全日制)?(?:应届|毕业))|(?:class\s+of\s+)(202[5-9])|(?<!\d)(2[5-9])\s*届",
            jd,
            re.IGNORECASE,
        ):
            if any(rs <= m.start() < re_ for rs, re_ in range_spans):
                continue
            raw_y = m.group(1) or m.group(2) or m.group(3)
            yr = int(raw_y) if len(raw_y) == 4 else 2000 + int(raw_y)
            tail = jd[m.end(): m.end() + 10]
            # 若紧跟“优先 / 加分 / 佳”，属于软加分项而非硬门槛，不发硬拦截预警
            if re.search(r"^(?:[\u4e00-\u9fa5]{0,4})?(?:优先|加分|更佳)", tail):
                continue
            jd_hard_cohorts.add(yr)

    cand_grad_years: list[int] = []
    for c in (education_cards or []):
        period_str = str(c["meta"].get("period", "")) + " " + str(c.get("body", ""))
        # 取每段学历起止时间的结束年份（如 2026.09–2027.12 -> 2027，或 2025.09–2026.11 -> 2026）
        range_matches = re.findall(r"(20\d{2})(?:\.\d{1,2})?\s*[-–—至到]\s*(20\d{2})(?:\.\d{1,2})?", period_str)
        if range_matches:
            cand_grad_years.append(max(int(end_y) for _, end_y in range_matches))
        else:
            yrs = [int(y) for y in re.findall(r"20\d{2}", period_str)]
            if yrs:
                cand_grad_years.append(max(yrs))

    if jd_hard_cohorts and cand_grad_years:
        highest_grad = max(cand_grad_years)
        # 若 JD 明确限定届别且候选人最高学历毕业年份不在要求集合内，提前预警
        if highest_grad not in jd_hard_cohorts:
            req_str = " / ".join(f"{y}届" for y in sorted(jd_hard_cohorts))
            all_str = "、".join(f"{y}" for y in sorted(set(cand_grad_years)))
            warnings.append({
                "type": "graduation_cohort",
                "severity": "high",
                "title": "毕业届别可能不匹配",
                "detail": f"JD 提及届别要求为【{req_str}】，而你事实库中最高学历预计毕业年份为 **{highest_grad}**（全部学历结束年份：{all_str}）。建议先核实是否接受当前届别，再决定是否花钱生成简历。",
            })

    # 2. 学历门槛核验（排除“本科或博士在读均可 / 硕博优先 / 本硕博”等可选或优先表述）
    has_phd = bool(re.search(r"博士|Ph\.?D|Doctor", edu_text, re.IGNORECASE))
    has_master = has_phd or bool(re.search(r"硕士|研究生|MSc|M\.S\.|Master|MBA|MPhil", edu_text, re.IGNORECASE))
    phd_required = False
    for pm in re.finditer(r"(?:博士(?:学历|研究生|在读|及以上)|Ph\.?D\s+required)", jd, re.IGNORECASE):
        ctx_before = jd[max(0, pm.start() - 8): pm.start()]
        ctx_after = jd[pm.end(): pm.end() + 8]
        if re.search(r"(?:本科|硕士|研究生|本硕)[或/、及与]\s*$", ctx_before):
            continue
        if re.search(r"^(?:均可|优先|加分|更佳)", ctx_after):
            continue
        phd_required = True
        break

    master_required = False
    for mm in re.finditer(r"(?:硕士及以上|研究生及以上|Master'?s?\s+(?:degree\s+)?required)", jd, re.IGNORECASE):
        ctx_before = jd[max(0, mm.start() - 8): mm.start()]
        ctx_after = jd[mm.end(): mm.end() + 8]
        if re.search(r"(?:本科)[或/、]\s*$", ctx_before) or re.search(r"^(?:优先|加分|更佳)", ctx_after):
            continue
        master_required = True
        break

    if phd_required and not has_phd:
        warnings.append({
            "type": "degree",
            "severity": "high",
            "title": "学历门槛预警（要求博士）",
            "detail": "JD 明确要求博士学历/在读，事实库中暂未检测到博士教育经历，建议确认是否放宽至硕士。",
        })
    elif master_required and not has_master:
        warnings.append({
            "type": "degree",
            "severity": "high",
            "title": "学历门槛预警（要求硕士及以上）",
            "detail": "JD 要求硕士及以上学历，事实库中暂未检测到硕士教育经历。",
        })

    # 3. 实习时长硬门槛核验（若个人资料填了可实习时长）
    prof = user_profile or {}
    dur_str = str(prof.get("duration") or "")
    jd_min_months_m = re.search(r"(?:至少|不少于|连续实习|实习满)\s*(\d+)\s*个月", jd)
    if jd_min_months_m and dur_str:
        req_m = int(jd_min_months_m.group(1))
        cand_ms = [int(x) for x in re.findall(r"\d+", dur_str)]
        if cand_ms and max(cand_ms) < req_m:
            warnings.append({
                "type": "duration",
                "severity": "medium",
                "title": "可实习时长低于 JD 要求",
                "detail": f"JD 要求至少实习 {req_m} 个月，你的个人资料当前填写为「{dur_str}」，请核实能否满足出勤时长。",
            })

    return warnings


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
    "target_card_id": "优先填写入选事实库卡片中完全一致的 id（直接追加回该老卡片，不新建碎文件）；仅当属于跨经历的个人行业兴趣/通用AI实践时填 domain_profile",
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


def resolve_target_card(target_id: str, cards: list[dict]) -> dict | None:
    """
    将采访题的 target_card_id 精准映射到事实库中已有的老卡片文件（支持精确 id、前缀与标题模糊匹配），
    避免因模型 id 写法微差而误建新文件或错放进通用卡。
    """
    tid = str(target_id or "").strip()
    if not tid or tid.lower() in {"domain_profile", "exp_00_domain_profile", "general", "profile"}:
        return None
    card_map = {c["meta"]["id"]: c for c in cards}
    if tid in card_map:
        return card_map[tid]
    tid_low = tid.lower()
    for c in cards:
        cid = str(c["meta"].get("id", "")).lower()
        title = str(c["meta"].get("title", "")).lower()
        if cid.startswith(tid_low) or tid_low in cid or (title and (tid_low in title or title in tid_low)):
            if c["meta"].get("category") != "domain_profile":
                return c
    return None


def _append_line_under_supplement(raw_text: str, line: str) -> str:
    """在老卡片的 `## 人工补充细节` 小节下原位追加一行（不破坏原结构，不新建文件）。"""
    marker = "## 人工补充细节"
    if marker in raw_text:
        return raw_text.rstrip() + f"\n{line}\n"
    return raw_text.rstrip() + f"\n\n{marker}\n{line}\n"


def _sync_verified_metrics(card_path: Path, new_metrics: list[str]):
    """将补充回答中的新数字无损合并进该卡片 YAML 的 verified_metrics。"""
    if not new_metrics or not card_path.exists():
        return
    raw = card_path.read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw, re.S)
    if not m:
        return
    meta = yaml.safe_load(m.group(1)) or {}
    merged = list(meta.get("verified_metrics") or [])
    changed = False
    for nm in new_metrics:
        if nm not in merged:
            merged.append(nm)
            changed = True
    if changed:
        update_card_frontmatter(str(card_path), {"verified_metrics": merged})


def extract_dated_supplements(card_body: str) -> list[dict]:
    """提取卡片中所有带日期标签的沉淀补充（如 `- [2026-12-25] ...`），便于展示与单条撤回。"""
    items = []
    for ln in card_body.splitlines():
        m = DATED_SUPP_RE.match(ln.strip())
        if m:
            items.append({
                "date": m.group(1),
                "text": m.group(2).strip(),
                "raw_line": ln.strip(),
            })
    return items


def rollback_dated_supplement(card_path: str | Path, raw_line: str) -> dict:
    """从卡片中精确撤回一条带日期的补充，并自动清理仅由该条带入的 verified_metrics。"""
    p = Path(card_path)
    if not p.exists():
        return {"removed": False, "removed_metrics": []}
    raw = p.read_text(encoding="utf-8")
    target = raw_line.strip()
    new_lines = []
    removed = False
    for ln in raw.splitlines():
        if not removed and ln.strip() == target:
            removed = True
            continue
        new_lines.append(ln)
    if not removed:
        return {"removed": False, "removed_metrics": []}

    new_raw = "\n".join(new_lines).rstrip() + "\n"
    p.write_text(new_raw, encoding="utf-8")

    # 若该条补充曾带入新指标且在剩余正文中已不再出现，则一并从 YAML verified_metrics 中回退
    removed_metrics = []
    cand_metrics = METRIC_EXTRACT_RE.findall(target)
    if cand_metrics:
        m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", new_raw, re.S)
        if m:
            meta = yaml.safe_load(m.group(1)) or {}
            body_rest = m.group(2)
            cur_metrics = list(meta.get("verified_metrics") or [])
            kept = []
            for mt in cur_metrics:
                if mt in cand_metrics and mt not in body_rest:
                    removed_metrics.append(mt)
                else:
                    kept.append(mt)
            if removed_metrics:
                update_card_frontmatter(str(p), {"verified_metrics": kept})

    return {"removed": True, "removed_metrics": removed_metrics}


def apply_gap_answers_to_vault(
    answers: list[dict],
    cards: list[dict],
    vault_dir: Path,
) -> list[str]:
    """
    将用户勾选沉淀的真实补充信息原位追加回对应的老卡片文件（绝不新建零散文件、自动去重、只标纯日期、绝不夹带 JD 文本）：
    - 若对应已有实习/项目/教育卡片：追加 `- [YYYY-MM-DD] ...` 至该老文件的 `## 人工补充细节`，并同步 `verified_metrics`；
    - 若属于跨经历的通用行业兴趣/AI 实践：统一追加 `- [YYYY-MM-DD] ...` 至唯一的 `exp_00_domain_profile.md` 并同步指标。
    """
    updated_files = []
    today = datetime.now().strftime("%Y-%m-%d")

    for item in answers:
        ans_text = str(item.get("answer", "")).strip()
        if not ans_text:
            continue
        target_id = item.get("target_card_id", "domain_profile")
        new_metrics = METRIC_EXTRACT_RE.findall(ans_text)
        target_card = resolve_target_card(target_id, cards)
        line = f"- [{today}] {ans_text}"

        if target_card is not None:
            p = Path(target_card["file_path"])
            raw = p.read_text(encoding="utf-8")
            if ans_text not in raw:
                p.write_text(_append_line_under_supplement(raw, line), encoding="utf-8")
                updated_files.append(str(p))
            _sync_verified_metrics(p, new_metrics)
        else:
            # 跨经历通用背景/行业洞察：始终只复用唯一的 exp_00_domain_profile.md，只写纯日期+纯事实
            profile_path = vault_dir / "exp_00_domain_profile.md"
            if not profile_path.exists():
                fm = {
                    "id": "exp_00_domain_profile",
                    "title": "个人垂直领域深度体验与行业洞察（长期沉淀总卡）",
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
                    f"## 人工补充细节\n"
                    f"{line}\n",
                    encoding="utf-8",
                )
                updated_files.append(str(profile_path))
            else:
                raw = profile_path.read_text(encoding="utf-8")
                if ans_text not in raw:
                    profile_path.write_text(_append_line_under_supplement(raw, line), encoding="utf-8")
                    updated_files.append(str(profile_path))
                _sync_verified_metrics(profile_path, new_metrics)

    return list(dict.fromkeys(updated_files))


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
