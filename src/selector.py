"""
MicaCV | Step 3：分层经历筛选与人机协同确认（Tiered Selector + HITL）
AI PM 核心设计（基于真实产品权衡迭代）：
1. 拒绝黑盒一刀切：模型不是 HR，硬阈值直接删经历容易误杀；改为 3 级透明分层：
   - 🟢 strong（强推荐，默认入选，按核心度+相关性排序并写清排序理由）
   - 🟡 borderline（备选/弱相关，默认不自动塞入简历以防稀释，但完整展示供用户随时捞回）
   - 🔴 skip（建议跳过/命中 not_for，写清原因，用户仍拥有最终推翻权）
2. 核心经历加权（is_core）：支持在本地卡片标记核心经历，优先保送与置顶排序。
3. 软上限不锁死（默认实习 ≤4、项目 ≤4）：尊重用户最终判断，超限时仅温和提示一页纸风险。
4. 隐式反馈记忆：审核时敲 `core N` 自动写回 is_core=true，敲 `-N!` 自动记住同类岗跳过，免去手打 YAML。
"""

import json
import re
from pathlib import Path
import yaml
from src.llm_client import call_llm

DEFAULT_SOFT_LIMITS = {
    "internship": 4,
    "project": 4,
}


def load_vault_cards(vault_dir: Path) -> list[dict]:
    """读取本地目录中所有 Markdown 原子经历卡片（解析 YAML Frontmatter + 正文）。"""
    cards = []
    if not vault_dir.exists():
        return cards

    for md_file in sorted(vault_dir.glob("*.md")):
        raw = md_file.read_text(encoding="utf-8")
        meta = {}
        body = raw
        match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", raw, re.S)
        if match:
            meta = yaml.safe_load(match.group(1)) or {}
            body = match.group(2).strip()
        meta.setdefault("id", md_file.stem)
        meta.setdefault("title", md_file.stem)
        meta.setdefault("category", "project")
        meta.setdefault("is_core", False)
        meta.setdefault("not_for", [])
        cards.append({
            "file_path": str(md_file),
            "meta": meta,
            "body": body,
        })
    return cards


def update_card_frontmatter(file_path: str, updates: dict):
    """将用户在 HITL 中确认的隐式偏好（如 is_core / not_for）自动写回本地 Markdown 卡片。"""
    p = Path(file_path)
    raw = p.read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", raw, re.S)
    if not match:
        return
    meta = yaml.safe_load(match.group(1)) or {}
    body = match.group(2)
    meta.update(updates)
    new_yaml = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    p.write_text(f"---\n{new_yaml}\n---\n\n{body.lstrip()}", encoding="utf-8")


def _matches_not_for(card_meta: dict, role_title: str) -> str | None:
    """检查是否命中卡片已记录的 not_for 负向边界。"""
    not_for = card_meta.get("not_for") or []
    role_lower = role_title.lower()
    for tag in not_for:
        if tag and tag.lower() in role_lower:
            return tag
    return None


def score_and_tier_experiences(
    cards: list[dict],
    jd_text: str,
    intel_summary: str = "",
    role_title: str = "",
    provider: str = "gemini-lite",
) -> tuple[list[dict], dict]:
    """
    调用轻量模型对所有非教育类经历卡片做多维评估与 3 级分层，
    并叠加本地 is_core 优先级标记与 not_for 历史偏好。
    """
    education_cards = [c for c in cards if c["meta"].get("category") == "education"]
    candidate_cards = [
        c for c in cards
        if c["meta"].get("category") not in {"education", "domain_profile"}
    ]

    compact_cards = []
    for c in candidate_cards:
        m = c["meta"]
        compact_cards.append({
            "id": m["id"],
            "title": m["title"],
            "category": m["category"],
            "role": m.get("role", ""),
            "is_core": bool(m.get("is_core", False)),
            "verified_skills": m.get("verified_skills", []),
            "verified_metrics": m.get("verified_metrics", []),
            "facts_preview": c["body"][:400],
        })

    prompt = f"""你是经验丰富的招聘顾问与求职策略师。请对照下方【目标岗位 JD】和【团队情报】，先拆解 JD 的核心能力要求，再对候选人经历库中的每一条经历做「岗位要求 → 具体证据」映射、分层与排序建议。

【极其重要的防误选与证据映射原则】
1. **先拆 JD 核心要求（3–5 条）**：提炼该岗位最核心的 3–5 项胜任力/业务要求（如“竞品研究与定价策略”“用户/交易数据分析与异常识别”“内容选题与社媒增长”），不要写空泛口号。
2. **严格区分「表面关键词伪相关」与「真实动作/能力可迁移」（绝不靠关键词硬凑，也不因跨行误杀强证据）**：
   - **表面关键词伪相关 → 判 `skip`**：若某条经历只是标题沾了“AI/数据/问卷/活动”字眼，但实质上是无实质方法与产出的会务打杂/社团器材清点，一律判 `skip`；
   - **真实动作/能力可迁移 → 必须识别并标出 `transfer_proof`**：对于跨行业或 `campus` / 志愿 / 个人项目，不要只看行业名词是否一致，而要判断**该经历的具体动作与产出是否真实证明了 JD 所需的核心胜任力**！例如：
     - 编写 17 项软件自动化检查并完成 14/17→17/17 缺陷修复复现 → 真实证明了「缺陷复现、异常记录与回归验证」能力（可强迁移至售后异常与商品缺陷记录岗）；
     - 社区活动用粤语解释规则、现场问答并核对 86 条登记记录 → 真实证明了「高频用户问答、信息核对与异常反馈」能力（可强迁移至知识库与服务支持岗）；
     - 实验课协助排查故障并整理 1 页操作说明、或文化馆开放日收集访客反馈转达馆员 → 真实证明了「一线问题记录、用户反馈传递与操作文档整理」能力！
   - 只要经历具备上述**有具体动作与产出支撑的可迁移证明**，必须如实给高 `action_match_score`（≥6–8）、将其填入对应 `matched_requirements`，并填写 1 句 `transfer_proof`（卡片具体动作 → 证明的岗位能力）、`must_include_evidence` 与 `must_include_anchors`；若无真实能力证明，`transfer_proof` 留空 `""`、`matched_requirements` 留空 `[]`。
3. **正式实习单独看重职场迁移能力（绝不因跨行业误删唯一实习！）**：对于 `category == "internship"` 的正式实习经历（如内容助理、零售运营、硬件测试），即使行业不垂直，通常也包含真实可迁移的职场动作（如现场签到问答、后台数据/评论记录、按审核流程协作、异常日志交接）。**只要存在这类可迁移职场动作，就必须评为 `borderline` 或 `strong`，并写清 `transfer_proof`、`must_include_evidence` 与 `must_include_anchors`，严禁仅因行业不同标为 `skip`**（只有命中 `not_for` 或完全无任何可迁移职场动作、打分 ≤ 2 时才可标 `skip`）。
4. **商业/管培/运营/市场/产品岗优先「真实业务与市场闭环」**：若目标 JD 属于管培生、商业分析、运营、市场或产品方向，当候选人同时拥有「具备真实成交/用户增长/独立交付的产品或商业实践（如跨境电商店铺、自媒体账号增长、开源产品）」与「纯学术/纯科研课程实验」时，应优先把具备真实市场与用户反馈闭环的实践排在纯科研课程实验之前！
5. **尊重 `is_core: true` 标记**：用户标为 `is_core: true` 的核心经历，在相关性合理的前提下应优先给高权重并解释如何排在前面。
6. **每条命中需求的经历必须锁定「必写核心证据」与「1–2 个必保事实锚点」**：凡是 `matched_requirements` 非空的经历（无论 `strong` 还是提供唯一/可迁移证据的 `borderline`、`campus`），都必须从该卡片真实事实中提炼 1 句最能回答“为什么招你做本岗”的硬核证据（`must_include_evidence`），再从中抽出 1–2 个**卡片原文中真实存在**的具体锚点词/数量短语（`must_include_anchors`，最好带单位或核心名词，如 `["25.1万居民", "579个"]`、`["17项自动化检查"]`、`["3次开放日"]`、`["4次基础实验课", "一页中文设备使用说明"]`、`["58单", "2,100美元"]`）；仅 `skip` 或 `matched_requirements` 为空的卡片留空 `[]`。

请只输出合法 JSON 对象（不要输出多余解释）：
{{
  "jd_core_requirements": [
    "核心能力要求1（简洁具体）",
    "核心能力要求2",
    "核心能力要求3"
  ],
  "evaluations": [
    {{
      "id": "卡片id",
      "tier": "strong | borderline | skip",
      "relevance_score": 0到10的整数（行业/场景直接相关度）,
      "action_match_score": 0到10的整数（具体动作与交付物对JD核心能力的真实证明度，跨行业但动作强迁移时可给6-9分，切忌仅按表面关键词打分）,
      "matched_requirements": ["该经历能直接或通过动作迁移真实证明的 JD 核心能力要求（从上面列表选取，无真实证据则留空[]）"],
      "transfer_proof": "1句极简证据链（卡片具体动作/产出 → 证明的JD核心能力；若无真实迁移证明则留空字符串）",
      "must_include_evidence": "1句来自该卡片真实事实的必写硬核证据（若 skip 可留空）",
      "must_include_anchors": ["仅1-2个来自卡片原文、本岗绝不可删的关键数字或核心事实锚点，如 25.1万 / 58单 / 6个佛龛；若非本岗关键可留空数组"],
      "suggested_order_reason": "简明1句话理由（写清证明了哪项JD能力；若borderline/skip写为何不建议优先放）"
    }}
  ]
}}

【目标岗位 JD】
{jd_text}

【团队情报摘要（如有）】
{intel_summary[:1500]}

【候选经历列表】
{json.dumps(compact_cards, ensure_ascii=False, indent=2)}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是严谨客观的简历选品与证据映射评估器，能拆解 JD 核心能力并识破伪相关，只输出合法 JSON。",
        provider=provider,
        temperature=0.1,
    )
    raw_text = res["text"].strip()
    jd_core_requirements: list[str] = []
    eval_list: list[dict] = []

    # 优先解析 V1.6 结构化对象 {"jd_core_requirements": [...], "evaluations": [...]}，兼容旧版纯 JSON 数组 [...]
    obj_match = re.search(r"\{.*\}", raw_text, re.S)
    arr_match = re.search(r"\[.*\]", raw_text, re.S)
    parsed_ok = False
    if obj_match:
        try:
            parsed_obj = json.loads(obj_match.group())
            if isinstance(parsed_obj, dict) and isinstance(parsed_obj.get("evaluations"), list):
                jd_core_requirements = [
                    str(r).strip() for r in parsed_obj.get("jd_core_requirements", []) if str(r).strip()
                ][:6]
                eval_list = parsed_obj["evaluations"]
                parsed_ok = True
        except Exception:
            parsed_ok = False
    if not parsed_ok:
        if not arr_match:
            raise ValueError(f"Selector 未返回有效 JSON：\n{raw_text[:400]}")
        eval_list = json.loads(arr_match.group())
    eval_map = {item["id"]: item for item in eval_list if isinstance(item, dict) and item.get("id")}

    ranked = []
    for c in candidate_cards:
        m = c["meta"]
        cid = m["id"]
        ev = eval_map.get(cid, {
            "tier": "borderline",
            "relevance_score": 5,
            "action_match_score": 5,
            "matched_requirements": [],
            "must_include_evidence": "",
            "suggested_order_reason": "未返回评估详情，归入备选由人工确认。",
        })
        tier = ev.get("tier", "borderline")
        reason = ev.get("suggested_order_reason", "")
        rel_score = float(ev.get("relevance_score", 5))
        act_score = float(ev.get("action_match_score", 5))
        matched_reqs = [str(r).strip() for r in (ev.get("matched_requirements") or []) if str(r).strip()]
        transfer_proof = str(ev.get("transfer_proof") or "").strip()
        must_ev = str(ev.get("must_include_evidence") or "").strip()
        must_anchors = [str(a).strip() for a in (ev.get("must_include_anchors") or []) if str(a).strip()][:2]
        is_core = bool(m.get("is_core", False))

        # 1. 命中历史 not_for 偏好 -> 降级为 skip 并明示原因
        hit_not_for = _matches_not_for(m, role_title)
        if hit_not_for:
            tier = "skip"
            reason = f"[命中已记住偏好 not_for='{hit_not_for}'] {reason}"

        # 2. 核心经历加权（+1.5 排序加权，确保核心项目优先靠前，但不强行把完全无关项抬进 strong）
        effective_score = round(rel_score * 0.55 + act_score * 0.45 + (1.5 if is_core else 0.0), 2)

        ranked.append({
            "id": cid,
            "title": m["title"],
            "category": m["category"],
            "is_core": is_core,
            "tier": tier,
            "relevance_score": rel_score,
            "action_match_score": act_score,
            "effective_score": effective_score,
            "matched_requirements": matched_reqs,
            "transfer_proof": transfer_proof,
            "must_include_evidence": must_ev,
            "must_include_anchors": must_anchors,
            "reason": reason,
            "file_path": c["file_path"],
            "meta": m,
        })

    # 按分层优先级 + 综合加权分降序排列（越核心、越相关越靠前）
    tier_rank = {"strong": 0, "borderline": 1, "skip": 2}
    ranked.sort(key=lambda x: (tier_rank.get(x["tier"], 1), -x["effective_score"]))

    # V3.0 需求覆盖优先选材策略（Coverage-First + 满额唯一证据置换 + 彻底取消 4 段硬凑）：
    # 1) 过滤 skip / not_for 及 0 需求命中的极低分杂活；
    # 2) Pass 1：保底至多 1 段有基本迁移力的正式实习（relevance >= 4.0 或命中需求或 strong）；
    # 3) Pass 2：【最高优先级】按 jd_core_requirements 逐项锁定最高分覆盖卡片（先于同质 strong 卡占满名额；
    #    若已达 5 张上限但仍有未覆盖核心要求，自动用唯一证据卡置换已选卡中需求已被重复覆盖的最低分冗余卡）；
    # 4) Pass 3：在 5 张上限内补充其余 strong 强相关卡片；
    # 5) Pass 4：彻底取消 min_target_cards=4 硬凑！有 2–3 段有效证据就诚实写 2–3 段；仅当已选 <2 段且存在高迁移分 (>=5.5) 卡时至多补至 2 段。
    for item in ranked:
        item["selected"] = False
        item["depth_budget"] = "concise"

    non_skip_all = [
        x for x in ranked
        if x.get("tier") != "skip" and "[命中已记住偏好" not in x["reason"]
    ]

    def _is_eligible_card(x: dict) -> bool:
        if x.get("tier") == "skip" or "[命中已记住偏好" in x["reason"]:
            return False
        if x["category"] == "campus" and x.get("tier") != "strong":
            has_strong_transfer = (
                x.get("action_match_score", 0) >= 7
                and bool(x.get("transfer_proof"))
                and bool(x.get("must_include_evidence"))
            )
            if (not x.get("matched_requirements")) and x.get("relevance_score", 0) < 5 and not has_strong_transfer:
                return False
        return True

    eligible_pool = [x for x in ranked if _is_eligible_card(x)]
    eligible_interns = [x for x in eligible_pool if x["category"] == "internship"]
    by_id_map = {x["id"]: x for x in ranked}

    picked_ids: set[str] = set()
    max_auto_cards = 5

    def _select_card(cid: str):
        by_id_map[cid]["selected"] = True
        picked_ids.add(cid)

    def _unselect_card(cid: str):
        by_id_map[cid]["selected"] = False
        picked_ids.discard(cid)

    def _norm_req_key(r: str) -> str:
        base = re.sub(r"[（(].*?[)）]", "", str(r or "")).strip().lower()
        return re.sub(r"[\s:：、，,/|\-]+", "", base)

    def _req_covered_by(req: str, card_reqs: list[str]) -> bool:
        rk = _norm_req_key(req)
        if not rk:
            return False
        for cr in (card_reqs or []):
            ck = _norm_req_key(cr)
            if ck and (rk == ck or rk in ck or ck in rk):
                return True
        return False

    def _covered_core_reqs_for_ids(id_set: set[str]) -> set[str]:
        cov: set[str] = set()
        for req in jd_core_requirements:
            if any(_req_covered_by(req, by_id_map[pid].get("matched_requirements") or []) for pid in id_set):
                cov.add(req)
        return cov

    # Pass 1 (V3.1.1 关键实习保护): 保底 1 段有可迁移职场价值的正式实习，绝不因行业不垂直误删候选人的真实实习经历！
    # 仅排除命中 not_for 或 0 职场可迁移价值的极低分实习（tier=='skip' 且 max(rel, act) < 3 且无需求/无 transfer_proof）
    protected_interns = [
        x for x in ranked
        if x["category"] == "internship"
        and "[命中已记住偏好" not in x["reason"]
        and (
            x.get("tier") != "skip"
            or max(x.get("relevance_score", 0), x.get("action_match_score", 0)) >= 3
            or bool(x.get("matched_requirements"))
            or bool(x.get("transfer_proof"))
        )
    ]
    if protected_interns:
        top_int = protected_interns[0]
        if (
            top_int.get("tier") == "strong"
            or bool(top_int.get("matched_requirements"))
            or bool(top_int.get("transfer_proof"))
            or max(top_int.get("relevance_score", 0), top_int.get("action_match_score", 0)) >= 3
        ):
            _select_card(top_int["id"])

    # Pass 2: JD 核心要求覆盖优先（Uncovered Requirement Coverage + 满额冗余置换）
    if jd_core_requirements:
        cand_by_score = sorted(eligible_pool, key=lambda x: -x["effective_score"])
        for req in jd_core_requirements:
            if req in _covered_core_reqs_for_ids(picked_ids):
                continue
            provider_card = next(
                (
                    it for it in cand_by_score
                    if it["id"] not in picked_ids
                    and _req_covered_by(req, it.get("matched_requirements") or [])
                ),
                None,
            )
            if provider_card is None:
                continue
            if len(picked_ids) < max_auto_cards:
                _select_card(provider_card["id"])
            else:
                # 已满 5 张：寻找可被安全置换的最低分冗余卡（移除后不丢失任何已覆盖的 JD 核心需求）
                before_cov = _covered_core_reqs_for_ids(picked_ids)
                picked_sorted_asc = sorted((by_id_map[pid] for pid in picked_ids), key=lambda x: x["effective_score"])
                for victim in picked_sorted_asc:
                    trial_ids = (picked_ids - {victim["id"]}) | {provider_card["id"]}
                    after_cov = _covered_core_reqs_for_ids(trial_ids)
                    if before_cov.issubset(after_cov) and len(after_cov) > len(before_cov):
                        _unselect_card(victim["id"])
                        _select_card(provider_card["id"])
                        break

    # Pass 3: 在 5 张上限内纳入剩余 strong 强相关经历（含第 2/3 段 strong 实习与 strong 项目）
    strong_pool = sorted(
        [it for it in eligible_pool if it.get("tier") == "strong" and it["id"] not in picked_ids],
        key=lambda x: -x["effective_score"],
    )
    for it in strong_pool:
        if len(picked_ids) >= max_auto_cards:
            break
        _select_card(it["id"])

    # Pass 3b (V3.1.1): 若已选不足 4 段，纳入具备真实 JD 能力证明（matched_requirements 非空且 max(行业分, 动作迁移分)>=5.5，
    # 或有明确 transfer_proof + must_include_evidence 的动作可迁移卡：已选<3段时 action>=6，否则 action>=7）；
    # 严守红线：0 需求命中且无明确 transfer_proof 的低分卡片绝不硬凑！
    if len(picked_ids) < 4:
        evidence_backed_pool = sorted(
            [
                it for it in eligible_pool
                if it["id"] not in picked_ids
                and (
                    (bool(it.get("matched_requirements")) and max(it.get("relevance_score", 0), it.get("action_match_score", 0)) >= 5.5)
                    or (
                        it.get("action_match_score", 0) >= (6 if len(picked_ids) < 3 else 7)
                        and bool(it.get("transfer_proof"))
                        and bool(it.get("must_include_evidence"))
                    )
                )
            ],
            key=lambda x: (-x["action_match_score"], -x["effective_score"]),
        )
        for it in evidence_backed_pool:
            if len(picked_ids) >= 4:
                break
            _select_card(it["id"])

    # Pass 4: 绝不硬凑 4 段！仅当极端跨行导致已选不足 2 段时，才允许补入有基本迁移力 (relevance>=5 且 effective>=5.5) 的卡片至最多 2 段
    if len(picked_ids) < 2:
        transfer_pool = sorted(
            [
                it for it in eligible_pool
                if it["id"] not in picked_ids
                and it.get("relevance_score", 0) >= 5
                and it.get("effective_score", 0) >= 5.5
            ],
            key=lambda x: -x["effective_score"],
        )
        for it in transfer_pool:
            if len(picked_ids) >= 2:
                break
            _select_card(it["id"])

    # Step D: 动态分配篇幅预算（deep = 重点写透 2–3 条高密度 Bullet；concise = 精炼 1–2 条紧扣迁移能力）
    selected_ranked = [x for x in ranked if x["selected"]]
    deep_cap = 3 if len(selected_ranked) <= 4 else 2
    deep_assigned = 0
    for item in selected_ranked:
        if item["tier"] == "strong" and deep_assigned < deep_cap:
            item["depth_budget"] = "deep"
            deep_assigned += 1
    if deep_assigned == 0:
        for item in selected_ranked[:2]:
            item["depth_budget"] = "deep"

    # Step E: 计算第二轴「机会匹配度（Opportunity Fit）」——与硬资格解耦，诚实区分垂直匹配 / 可迁移 / 弱匹配跨行
    covered_reqs_final = sorted(_covered_core_reqs_for_ids(picked_ids))
    uncovered_reqs_final = [r for r in jd_core_requirements if r not in covered_reqs_final]
    strong_sel_cnt = sum(1 for item in selected_ranked if item.get("tier") == "strong")
    cov_ratio = (len(covered_reqs_final) / len(jd_core_requirements)) if jd_core_requirements else (1.0 if strong_sel_cnt >= 2 else 0.0)

    if strong_sel_cnt >= 2 and cov_ratio >= 0.6:
        fit_level, fit_label = "vertical", "垂直匹配"
    elif covered_reqs_final or strong_sel_cnt >= 1 or any(it.get("effective_score", 0) >= 6.0 for it in selected_ranked):
        fit_level, fit_label = "transferable", "有可迁移证据"
    else:
        fit_level, fit_label = "weak", "匹配较弱（跨行缺口较大）"

    opportunity_fit = {
        "level": fit_level,
        "label": fit_label,
        "strong_selected_count": strong_sel_cnt,
        "selected_count": len(selected_ranked),
        "covered_requirements": covered_reqs_final,
        "uncovered_requirements": uncovered_reqs_final,
        "coverage_ratio": round(cov_ratio, 2),
    }

    evidence_matrix = [
        {
            "id": item["id"],
            "title": item["title"],
            "category": item["category"],
            "tier": item["tier"],
            "depth_budget": item["depth_budget"],
            "matched_requirements": item["matched_requirements"],
            "must_include_evidence": item["must_include_evidence"],
            "must_include_anchors": item.get("must_include_anchors") or [],
            "reason": item["reason"],
        }
        for item in selected_ranked
    ]

    stats = {k: v for k, v in res.items() if k != "text"}
    return {
        "education": education_cards,
        "candidates": ranked,
        "jd_core_requirements": jd_core_requirements,
        "evidence_matrix": evidence_matrix,
        "opportunity_fit": opportunity_fit,
    }, stats


def render_selection_board(candidates: list[dict]) -> str:
    """渲染清晰易读的「拟入选 / 备选 / 建议跳过」透明看板。"""
    tier_badge = {
        "strong": "🟢 强推荐",
        "borderline": "🟡 备选(默认不塞入)",
        "skip": "🔴 建议跳过",
    }
    lines = []
    lines.append("\n📋 === MicaCV 经历筛选透明看板（按核心度 + 相关性自动排序）===")
    for idx, item in enumerate(candidates, 1):
        check = "✅[拟入选]" if item["selected"] else "⬜[未入选]"
        core_tag = " ⭐核心" if item["is_core"] else ""
        badge = tier_badge.get(item["tier"], item["tier"])
        lines.append(
            f"  {idx}. {check} {badge}{core_tag} [{item['category']}] {item['title']} "
            f"(相关:{int(item['relevance_score'])}/10, 动作:{int(item['action_match_score'])}/10)"
        )
        lines.append(f"     └─ 理由：{item['reason']}")

    # 软上限提醒（不强制锁死）
    sel_intern = sum(1 for c in candidates if c["selected"] and c["category"] == "internship")
    sel_proj = sum(1 for c in candidates if c["selected"] and c["category"] == "project")
    if sel_intern > 4 or sel_proj > 4:
        lines.append(
            f"\n  ⚠️ 温和提示：当前已选 实习={sel_intern} 段、项目={sel_proj} 段，超过常见一页纸建议（各≤4段），但最终决定权归你。"
        )
    return "\n".join(lines)


def interactive_confirm_selection(candidates: list[dict], role_title: str) -> list[dict]:
    """
    ✋ 5 秒人工确认节点（HITL）：
    不锁死数量、不强制一刀切，支持快捷微调并自动回写本地卡片偏好！
    """
    while True:
        print(render_selection_board(candidates))
        print(
            "\n✋ [确认操作] 直接回车确认 | `+序号` 捞回入选 | `-序号` 本次剔除 | "
            "`-序号!` 剔除并记住以后同类岗跳过 | `core 序号` 标为核心经历 | `order 2,1` 重排顺序"
        )
        cmd = input("👉 你的指令：").strip()
        if not cmd:
            break

        if cmd.startswith("+") and cmd[1:].isdigit():
            i = int(cmd[1:]) - 1
            if 0 <= i < len(candidates):
                candidates[i]["selected"] = True
                print(f"✅ 已手动捞回：{candidates[i]['title']}")
        elif cmd.startswith("-") and cmd.endswith("!") and cmd[1:-1].isdigit():
            i = int(cmd[1:-1]) - 1
            if 0 <= i < len(candidates):
                candidates[i]["selected"] = False
                tag = role_title or "目标岗位"
                nf = list(candidates[i]["meta"].get("not_for") or [])
                if tag not in nf:
                    nf.append(tag)
                    update_card_frontmatter(candidates[i]["file_path"], {"not_for": nf})
                print(f"🚫 已剔除并自动记入卡片 not_for=['{tag}']（以后免手打）：{candidates[i]['title']}")
        elif cmd.startswith("-") and cmd[1:].isdigit():
            i = int(cmd[1:]) - 1
            if 0 <= i < len(candidates):
                candidates[i]["selected"] = False
                print(f"⬜ 本次已剔除：{candidates[i]['title']}")
        elif cmd.lower().startswith("core ") and cmd.split()[1].isdigit():
            i = int(cmd.split()[1]) - 1
            if 0 <= i < len(candidates):
                new_val = not candidates[i]["is_core"]
                candidates[i]["is_core"] = new_val
                update_card_frontmatter(candidates[i]["file_path"], {"is_core": new_val})
                print(f"⭐ 已更新本地卡片 is_core={new_val}：{candidates[i]['title']}")
        elif cmd.lower().startswith("order "):
            try:
                idxs = [int(x.strip()) - 1 for x in cmd[6:].split(",") if x.strip()]
                picked = [candidates[i] for i in idxs if 0 <= i < len(candidates)]
                rest = [c for idx, c in enumerate(candidates) if idx not in idxs]
                candidates[:] = picked + rest
                print("🔀 已按你的意图重排顺序！")
            except Exception:
                print("⚠️ 排序指令格式示例：order 2,1,3")
        else:
            print("⚠️ 未识别指令，请按提示输入或直接回车确认。")

    return candidates
