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
2. **识破表面关键词伪相关，同时绝不歧视有实证的校园/志愿实践**：
   - 若某条经历只是标题沾了“AI/数据/问卷”字眼但实质上是无实质产出的会务打杂，判为 `skip`；
   - **反之，若某条 `campus` / 志愿 / 实验课 / 开放日经历提供了目标 JD 明确要求的唯一直接证据（如现场活动协助、访客反馈记录、操作说明书、实验设备支持），绝不可因它是校园/志愿经历就随意压低或判 `skip`，必须如实标出它命中的 `matched_requirements`、`must_include_evidence` 与 `must_include_anchors`！**
3. **正式实习单独看重职场迁移能力**：对于 `category == "internship"` 的正式实习经历，即使行业不完全垂直，也应客观评估其可迁移能力（如执行靠谱度、跨团队沟通、活动落地、结构化数据/文档整理），并在 `suggested_order_reason` 中点明可向目标岗迁移的能力点。
4. **商业/管培/运营/市场/产品岗优先「真实业务与市场闭环」**：若目标 JD 属于管培生、商业分析、运营、市场或产品方向，当候选人同时拥有「具备真实成交/用户增长/独立交付的产品或商业实践（如跨境电商店铺、自媒体账号增长、开源产品）」与「纯学术/纯科研课程实验」时，应优先把具备真实市场与用户反馈闭环的实践排在纯科研课程实验之前！
5. **尊重 `is_core: true` 标记**：用户标为 `is_core: true` 的核心经历，在相关性合理的前提下应优先给高权重并解释如何排在前面。
6. **每条经历给出「必写核心证据」与「1–2 个必保事实锚点」**：从该卡片真实事实中提炼 1 句最能回答“为什么招你做本岗”的硬核证据（`must_include_evidence`），再从中抽出 1–2 个卡片原文中真实存在的具体锚点词/数字（`must_include_anchors`，如 `["25.1 万", "579"]`、`["6 个佛龛"]`、`["58 单", "2,100"]`；**仅锁定对本 JD 真正关键的证据，不相关数字不锁，skip 或低相关卡留空 `[]`**）。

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
      "relevance_score": 0到10的整数,
      "action_match_score": 0到10的整数,
      "matched_requirements": ["该经历能直接证明的 JD 核心能力要求（从上面列表选取）"],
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
            "must_include_evidence": must_ev,
            "must_include_anchors": must_anchors,
            "reason": reason,
            "file_path": c["file_path"],
            "meta": m,
        })

    # 按分层优先级 + 综合加权分降序排列（越核心、越相关越靠前）
    tier_rank = {"strong": 0, "borderline": 1, "skip": 2}
    ranked.sort(key=lambda x: (tier_rank.get(x["tier"], 1), -x["effective_score"]))

    # V2.3 跨候选人泛化选材策略（彻底移除对 campus 标签的一刀切歧视，引入「JD 核心能力覆盖缺口补齐」）：
    # 1) 剔除 skip / not_for，以及明显无关的极低分校园杂活（campus 且非 strong 且 relevance<5 且 0 命中核心需求）；
    # 2) 正式实习动态保底至少 1 段（强相关/高分>=6.5 时纳入 2 段）；
    # 3) 纳入全部 strong 强相关经历（上限 5 段）；
    # 4) 【新增 Requirement-Coverage Pass】检查尚未被已选经历覆盖的 JD 核心能力要求，
    #    优先从剩余合规 borderline 卡片（含 campus/志愿/个人实践）中捞回补齐缺口的最高分卡片（上限 5 段）！
    # 5) 若总数仍不足 4 段，按综合分从剩余合规候选中补足至 4 段即止，绝不硬凑 6 段。
    for item in ranked:
        item["selected"] = False
        item["depth_budget"] = "concise"

    non_skip_all = [
        x for x in ranked
        if x.get("tier") != "skip" and "[命中已记住偏好" not in x["reason"]
    ]
    small_vault = len(non_skip_all) <= 5

    def _is_eligible_non_intern(x: dict) -> bool:
        if x["category"] == "internship" or x.get("tier") == "skip" or "[命中已记住偏好" in x["reason"]:
            return False
        if x["category"] == "campus" and x.get("tier") != "strong":
            # 仅拦截真正无关的校园杂活（0 命中 JD 要求且相关性 < 5 且非小库）；有真实 JD 证据的 campus 卡片必须放行！
            if (not x.get("matched_requirements")) and x.get("relevance_score", 0) < 5 and not small_vault:
                return False
        return True

    eligible_interns = [x for x in non_skip_all if x["category"] == "internship"]
    eligible_non_interns = [x for x in ranked if _is_eligible_non_intern(x)]

    picked_ids: set[str] = set()
    max_auto_cards = 5
    min_target_cards = 4

    # Step A: 正式实习动态保底 1 段（第 2 段强相关或高分 >= 6.5 时一并纳入）
    if eligible_interns:
        eligible_interns[0]["selected"] = True
        picked_ids.add(eligible_interns[0]["id"])
        if len(eligible_interns) >= 2 and (
            eligible_interns[1].get("tier") == "strong" or eligible_interns[1].get("effective_score", 0) >= 6.5
        ):
            eligible_interns[1]["selected"] = True
            picked_ids.add(eligible_interns[1]["id"])

    # Step B: 纳入全部 strong 强相关经历（含第 3 段及以上 strong 实习与全部 strong 项目/实践/校园）
    strong_pool = sorted(
        [it for it in (eligible_interns + eligible_non_interns) if it.get("tier") == "strong" and it["id"] not in picked_ids],
        key=lambda x: -x["effective_score"],
    )
    for it in strong_pool:
        if len(picked_ids) >= max_auto_cards:
            break
        it["selected"] = True
        picked_ids.add(it["id"])

    # Step B2 (V2.3): JD 核心能力覆盖缺口补齐——若仍有未覆盖的 JD 核心要求，从剩余合规候选中优先补入能覆盖该缺口的卡片！
    if jd_core_requirements and len(picked_ids) < max_auto_cards:
        covered_reqs: set[str] = set()
        for it in ranked:
            if it["id"] in picked_ids:
                covered_reqs.update(it.get("matched_requirements") or [])
        uncovered = [r for r in jd_core_requirements if r not in covered_reqs]
        rem_pool = sorted(
            [it for it in (eligible_non_interns + eligible_interns) if it["id"] not in picked_ids],
            key=lambda x: -x["effective_score"],
        )
        for req in uncovered:
            if len(picked_ids) >= max_auto_cards:
                break
            for it in rem_pool:
                if it["id"] in picked_ids:
                    continue
                if req in (it.get("matched_requirements") or []):
                    it["selected"] = True
                    picked_ids.add(it["id"])
                    covered_reqs.update(it.get("matched_requirements") or [])
                    break

    # Step C: 若已入选数量仍不足 4 段，从剩余合规候选中按高分补足至 4 段即止
    for it in eligible_non_interns:
        if len(picked_ids) >= min_target_cards:
            break
        if it["id"] not in picked_ids:
            it["selected"] = True
            picked_ids.add(it["id"])
    for it in eligible_interns:
        if len(picked_ids) >= min_target_cards:
            break
        if it["id"] not in picked_ids:
            it["selected"] = True
            picked_ids.add(it["id"])

    # Step D: 动态分配篇幅预算（deep = 重点写透 2–3 条高密度 Bullet；concise = 精炼 1–2 条紧扣迁移能力）
    selected_ranked = [x for x in ranked if x["selected"]]
    deep_cap = 3 if len(selected_ranked) <= 4 else 2
    deep_assigned = 0
    for item in selected_ranked:
        if item["tier"] == "strong" and deep_assigned < deep_cap:
            item["depth_budget"] = "deep"
            deep_assigned += 1
    # 若没有任何 strong（如纯跨行投递），则把排名最靠前的 2 段设为 deep
    if deep_assigned == 0:
        for item in selected_ranked[:2]:
            item["depth_budget"] = "deep"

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
