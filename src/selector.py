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

    prompt = f"""你是经验丰富的招聘顾问与求职策略师。请对照下方【目标岗位 JD】和【团队情报】，对候选人经历库中的每一条经历进行评估、分层与排序建议。

【极其重要的防误选原则】
1. **识破表面关键词伪相关**：如果某条项目/活动只是标题或文本里沾了“AI”“数据”“问卷”等字眼，但实质上是校园会务打杂或与目标岗核心工作脱节，必须判为 `skip` 或 `borderline`，绝不要因为字面重合判为 `strong`！
2. **正式实习单独看重职场迁移能力**：对于 `category == "internship"` 的正式实习经历，即使行业不完全垂直，也应客观评估其可迁移能力（如执行靠谱度、跨团队沟通、活动落地、结构化数据/文档整理），并在 `suggested_order_reason` 中点明可向目标岗迁移的能力点。
3. **商业/管培/运营/市场/产品岗优先「真实业务与市场闭环」**：若目标 JD 属于管培生、商业分析、运营、市场或产品方向，当候选人同时拥有「具备真实成交/用户增长/独立交付的产品或商业实践（如跨境电商店铺、自媒体账号增长、开源产品）」与「纯学术/纯科研课程实验」时，应优先把具备真实市场与用户反馈闭环的实践排在纯科研课程实验之前！
4. **尊重 `is_core: true` 标记**：用户标为 `is_core: true` 的核心经历，在相关性合理的前提下应优先给高权重并解释如何排在前面。
5. **只做透明建议，不替用户瞎编**：每条必须给出简洁的 1 句话中文理由（为什么推荐排前面 / 可迁移什么能力 / 为什么只放备选）。

请只输出合法 JSON 数组，每个元素对应一条候选经历：
[
  {{
    "id": "卡片id",
    "tier": "strong | borderline | skip",
    "relevance_score": 0到10的整数,
    "action_match_score": 0到10的整数,
    "suggested_order_reason": "简明1句话理由（若strong写为何排前；若borderline/skip写为何不建议优先放）"
  }}
]

【目标岗位 JD】
{jd_text}

【团队情报摘要（如有）】
{intel_summary[:1500]}

【候选经历列表】
{json.dumps(compact_cards, ensure_ascii=False, indent=2)}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是严谨客观的简历选品评估器，能识破表面关键词伪相关，只输出合法 JSON。",
        provider=provider,
        temperature=0.1,
    )
    match = re.search(r"\[.*\]", res["text"], re.S)
    if not match:
        raise ValueError(f"Selector 未返回有效 JSON 数组：\n{res['text'][:400]}")
    eval_list = json.loads(match.group())
    eval_map = {item["id"]: item for item in eval_list}

    ranked = []
    for c in candidate_cards:
        m = c["meta"]
        cid = m["id"]
        ev = eval_map.get(cid, {
            "tier": "borderline",
            "relevance_score": 5,
            "action_match_score": 5,
            "suggested_order_reason": "未返回评估详情，归入备选由人工确认。",
        })
        tier = ev.get("tier", "borderline")
        reason = ev.get("suggested_order_reason", "")
        rel_score = float(ev.get("relevance_score", 5))
        act_score = float(ev.get("action_match_score", 5))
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
            "reason": reason,
            "file_path": c["file_path"],
            "meta": m,
        })

    # 按分层优先级 + 综合加权分降序排列（越核心、越相关越靠前）
    tier_rank = {"strong": 0, "borderline": 1, "skip": 2}
    ranked.sort(key=lambda x: (tier_rank.get(x["tier"], 1), -x["effective_score"]))

    # 3 类分桶智能默认勾选（1.正式实习 2.项目与科研 3.个人实践/商业与自媒体，总计最多 6 条）：
    # - 正式实习（internship）保底勾选最相关的前 2 段（不垂直也提炼可迁移能力）；
    # - 个人实践（practice/campus，如电商运营、自媒体）与项目科研（project/research）同台按相关性竞争，
    #   且若存在高相关个人实践且总名额未满时确保不被埋没，充实填满一页 A4 纸！
    for item in ranked:
        item["selected"] = False

    # 正式实习（internship）：仅从非 skip 且未命中 not_for 的候选中保底勾选前 2 段，绝不强行勾入已判为 skip 的无关实习
    eligible_interns = [
        x for x in ranked
        if x["category"] == "internship"
        and x.get("tier") != "skip"
        and "[命中已记住偏好" not in x["reason"]
    ]
    # 非正式实习的项目/实践/校园经历：绝不为了凑满 6 条而强行拉入 skip 或非强相关的校园杂活干扰经历！
    eligible_non_interns = [
        x for x in ranked
        if x["category"] != "internship"
        and x.get("tier") != "skip"
        and not (x["category"] == "campus" and x.get("tier") != "strong")
        and "[命中已记住偏好" not in x["reason"]
    ]

    picked_ids: set[str] = set()
    # 1) 先保底勾选最相关的 2 段正式实习
    for it in eligible_interns[:2]:
        it["selected"] = True
        picked_ids.add(it["id"])
    # 2) 再从项目 + 个人实践中按相关性高分顺位补足至 6 条
    for it in eligible_non_interns:
        if len(picked_ids) >= 6:
            break
        it["selected"] = True
        picked_ids.add(it["id"])
    # 3) 若项目/实践不足导致总数仍小于 6，再用剩余实习补足
    for it in eligible_interns[2:]:
        if len(picked_ids) >= 6:
            break
        it["selected"] = True
        picked_ids.add(it["id"])

    stats = {k: v for k, v in res.items() if k != "text"}
    return {
        "education": education_cards,
        "candidates": ranked,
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
