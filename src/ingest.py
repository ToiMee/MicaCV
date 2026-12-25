"""
MicaCV | Step 1：冷启动简历拆解器（Resume -> 本地原子经历卡片）
产品设计意图：
1. 零摩擦冷启动：不强迫用户从零填表单，直接导入旧简历（TXT / MD / PDF），自动拆成原子卡片。
2. 本地存储解耦：输出标准 YAML Frontmatter + Markdown 文件——V1 可直接用 Obsidian 打开管理，
   同时不绑定任何第三方软件（普通用户也能直接用文本编辑器打开，V2 可无缝迁移本地 SQLite）。
3. 事实锚点提取：自动抽取原简历中真实存在的 verified_skills 和 verified_metrics，
   为后续 Step 4 的「确定性反幻觉校验器」提供唯一事实基准（Single Source of Truth）。
"""

import json
import re
from pathlib import Path
import yaml
from src.llm_client import call_llm


def load_resume_text(file_path: Path) -> str:
    """支持读取 .txt / .md / .pdf 简历文件。"""
    suffix = file_path.suffix.lower()
    if suffix in {".txt", ".md"}:
        return file_path.read_text(encoding="utf-8")
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RuntimeError("读取 PDF 需要安装 pypdf，请运行: python -m pip install pypdf") from exc
        reader = PdfReader(str(file_path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    raise ValueError(f"暂不支持的文件格式: {suffix}，目前支持 .txt / .md / .pdf")


def parse_resume_to_cards(resume_text: str, provider: str = "deepseek") -> tuple[list[dict], dict]:
    """调用轻量模型，将非结构化旧简历严格忠实拆解为原子经历 JSON 列表。"""
    prompt = f"""请将下方个人简历拆解为一条条独立的「原子经历卡片」（包括实习、项目、科研、校园/竞赛等；教育背景可作为单独一条 category='education'）。

【严格忠实原件红线】
1. 只提取原文中**明确写过**的事实、技能词和数字指标！严禁自行补充、推断或美化任何原文没有的数字或技能！
2. `verified_metrics` 仅列出原文中真实出现的具体数字/比例/规模短语（没有就留空数组 []）。
3. `verified_skills` 仅列出原文中明确出现的技术栈、工具或方法论名词。
4. 只输出合法 JSON 数组，不要输出任何额外解释文字。

JSON 每个元素的结构如下：
{{
  "slug": "简短英文标识如 mica_space",
  "title": "经历或项目名称",
  "category": "internship | project | practice | research | education",
  "org": "公司/学校/个人项目",
  "role": "担任角色",
  "period": "时间段（原文没写则留空）",
  "domain_tags": ["领域标签1", "领域标签2"],
  "verified_skills": ["原文明确出现的技能1"],
  "verified_metrics": ["原文明确出现的数字指标1"],
  "raw_facts": ["保留原意的事实条目1", "保留原意的事实条目2"]
}}

【category 严格分类规范（三类经历清晰区分）】
- `internship`：**仅限**在正式公司、研究院、博物馆等外部雇主机构的正式实习经历；
- `project` / `research`：独立软件/AI 产品开发、开源项目、课程建模与科研项目；
- `practice`：个人商业/电商实践（如 TikTok Shop / 淘宝店）、自媒体账号运营（B站/小红书等）、社团与校园组织经历（**严禁把个人电商或个人自媒体归为 `internship`！**）；
- `education`：教育背景。

【待拆解简历原文】
{resume_text}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是严谨的简历结构化解析引擎，绝对忠实于原文，严禁编造任何未出现的数据或技能。",
        provider=provider,
        temperature=0.1,
    )
    match = re.search(r"\[.*\]", res["text"], re.S)
    if not match:
        raise ValueError(f"模型未返回有效 JSON 数组，原始输出：\n{res['text'][:400]}")
    cards = json.loads(match.group())
    stats = {k: v for k, v in res.items() if k != "text"}
    return cards, stats


def _next_exp_index(vault_dir: Path) -> int:
    """扫描目录中已有 exp_NN_*.md 的最大编号，确保新增卡片顺延编号、绝不覆盖旧卡片。"""
    max_idx = 0
    if vault_dir.exists():
        for p in vault_dir.glob("exp_*.md"):
            m = re.match(r"exp_(\d+)_", p.stem)
            if m:
                max_idx = max(max_idx, int(m.group(1)))
    return max_idx + 1


def _load_existing_for_merge(vault_dir: Path) -> list[dict]:
    """读取事实库中现有卡片用于去重比对（跳过 domain_profile）。"""
    existing = []
    if not vault_dir.exists():
        return existing
    for md_file in sorted(vault_dir.glob("*.md")):
        raw = md_file.read_text(encoding="utf-8")
        meta = {}
        body = raw
        match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", raw, re.S)
        if match:
            meta = yaml.safe_load(match.group(1)) or {}
            body = match.group(2).strip()
        if meta.get("category") == "domain_profile":
            continue
        meta.setdefault("id", md_file.stem)
        existing.append({"file_path": md_file, "meta": meta, "body": body})
    return existing


def _write_single_card(card: dict, card_id: str, vault_dir: Path) -> Path:
    frontmatter = {
        "id": card_id,
        "title": card.get("title", ""),
        "category": card.get("category", "project"),
        "org": card.get("org", ""),
        "role": card.get("role", ""),
        "period": card.get("period", ""),
        "domain_tags": card.get("domain_tags", []),
        "verified_skills": card.get("verified_skills", []),
        "verified_metrics": card.get("verified_metrics", []),
        "is_core": False,
        "not_for": [],
        "user_notes": "",
    }
    yaml_block = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
    facts_md = "\n".join(f"- {fact}" for fact in card.get("raw_facts", []))
    md_content = (
        f"---\n{yaml_block}\n---\n\n"
        f"# {card.get('title', card_id)}\n\n"
        f"## 原始事实记录（Truth Ledger — 严禁 AI 越界编造）\n"
        f"{facts_md}\n\n"
        f"## 人工补充细节（可选：面试深挖背景 / 踩坑复盘）\n"
        f"- （你可以在这里自由补充未写进旧简历的真实细节，MicaCV 下次定制时会自动读取）\n"
    )
    out_path = vault_dir / f"{card_id}.md"
    out_path.write_text(md_content, encoding="utf-8")
    return out_path


def save_cards_to_vault(cards: list[dict], vault_dir: Path) -> list[Path]:
    """
    将原子经历保存为纯本地 Markdown 卡片（Obsidian 兼容，零外挂依赖）。
    自动顺延已有最大编号，避免覆盖已有卡片。
    """
    vault_dir.mkdir(parents=True, exist_ok=True)
    saved_paths = []
    next_idx = _next_exp_index(vault_dir)

    for offset, card in enumerate(cards):
        slug = re.sub(r"[^a-zA-Z0-9_\-]+", "_", str(card.get("slug", f"item_{next_idx + offset}"))).strip("_").lower()
        card_id = f"exp_{next_idx + offset:02d}_{slug or 'card'}"
        saved_paths.append(_write_single_card(card, card_id, vault_dir))

    return saved_paths


def merge_into_existing_card(
    existing_card: dict,
    new_facts: list[str],
    new_skills: list[str],
    new_metrics: list[str],
) -> dict:
    """
    无损并集融合：100% 保留旧卡片的 is_core / not_for / 历史补充，
    仅将新版本简历中多出来的去重事实、技能和指标合并追加进去。
    """
    p: Path = existing_card["file_path"]
    meta = dict(existing_card["meta"])
    body = existing_card["body"]

    # 1. 无损合并 verified_skills 与 verified_metrics（大小写无关去重）
    old_skills = list(meta.get("verified_skills") or [])
    old_skills_lower = {s.lower() for s in old_skills}
    added_skills = []
    for sk in new_skills or []:
        s = str(sk).strip()
        if s and s.lower() not in old_skills_lower:
            old_skills.append(s)
            old_skills_lower.add(s.lower())
            added_skills.append(s)
    meta["verified_skills"] = old_skills

    old_metrics = list(meta.get("verified_metrics") or [])
    old_metrics_set = set(old_metrics)
    added_metrics = []
    for mt in new_metrics or []:
        m = str(mt).strip()
        if m and m not in old_metrics_set:
            old_metrics.append(m)
            old_metrics_set.add(m)
            added_metrics.append(m)
    meta["verified_metrics"] = old_metrics

    # 2. 将不重复的新事实插入「## 原始事实记录」区块末尾（不破坏「## 人工补充细节」）
    added_facts = []
    for fact in new_facts or []:
        f_clean = str(fact).strip().lstrip("- ").strip()
        if f_clean and f_clean not in body:
            added_facts.append(f_clean)

    if added_facts:
        append_lines = "\n".join(f"- [多版本合并补充] {f}" for f in added_facts)
        marker = "## 人工补充细节"
        if marker in body:
            idx = body.index(marker)
            body = body[:idx].rstrip() + "\n" + append_lines + "\n\n" + body[idx:]
        else:
            body = body.rstrip() + "\n" + append_lines + "\n"

    yaml_block = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    p.write_text(f"---\n{yaml_block}\n---\n\n{body.strip()}\n", encoding="utf-8")

    return {
        "id": meta["id"],
        "title": meta.get("title", meta["id"]),
        "added_facts": len(added_facts),
        "added_skills": added_skills,
        "added_metrics": added_metrics,
    }


def parse_and_merge_resume_to_vault(
    resume_text: str,
    vault_dir: Path,
    provider: str = "deepseek",
) -> dict:
    """
    智能增量入库：
    - 若事实库为空：直接拆解并保存全部新卡片；
    - 若事实库已有卡片：先让模型比对已有卡片，相同经历自动无损融合，全新经历顺延编号新增。
    """
    vault_dir.mkdir(parents=True, exist_ok=True)
    existing = _load_existing_for_merge(vault_dir)

    if not existing:
        cards, stats = parse_resume_to_cards(resume_text, provider=provider)
        saved = save_cards_to_vault(cards, vault_dir)
        return {
            "merged": [],
            "created": [{"id": p.stem, "title": c.get("title", p.stem)} for p, c in zip(saved, cards)],
            "stats": stats,
        }

    existing_catalog = [
        {
            "id": e["meta"]["id"],
            "title": e["meta"].get("title", ""),
            "category": e["meta"].get("category", ""),
            "org": e["meta"].get("org", ""),
            "period": e["meta"].get("period", ""),
            "facts_preview": e["body"][:350],
        }
        for e in existing
    ]

    prompt = f"""你是严谨的个人经历事实库去重合并引擎。请将下方【新上传的简历原文】拆解为一条条原子经历，并与【事实库已有卡片】逐条比对：

【去重与忠实原件红线】
1. **识别同一段经历**：如果新简历里的某段经历/教育/实习/项目与【已有卡片】中的某一张本质上是**同一段真实经历**（哪怕标题略有不同、侧重点不同或中英文版本不同），请把 `"merge_into_id"` 设为那张已有卡片的 `id`，并在 `raw_facts` 里提取新简历中**补充出来的完整细节**（系统会做无损并集合并，不会丢失旧卡片内容）。
2. **全新经历**：如果已有卡片里完全没有这段经历，把 `"merge_into_id"` 设为 `null`。
3. **绝对忠实原文**：严禁自行编造原文中没有出现的数字、指标或硬技能！
4. 只输出合法 JSON 数组，不要输出任何额外说明：
[
  {{
    "merge_into_id": "已有卡片的 id 或 null",
    "slug": "简短英文标识（仅新卡片使用）",
    "title": "经历或项目名称",
    "category": "internship | project | practice | research | education（正式雇主实习填 internship；产品/科研项目填 project/research；个人商业/电商/自媒体/社团实践填 practice，严禁混入 internship）",
    "org": "公司/学校/个人项目",
    "role": "担任角色",
    "period": "时间段",
    "domain_tags": ["领域标签"],
    "verified_skills": ["原文明确出现的技能"],
    "verified_metrics": ["原文明确出现的数字指标"],
    "raw_facts": ["保留原意的事实条目1", "事实条目2"]
  }}
]

【事实库已有卡片】
{json.dumps(existing_catalog, ensure_ascii=False, indent=2)}

【新上传的简历原文】
{resume_text}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是严谨的简历去重合并引擎，准确判断同一段经历并忠实提取原文事实，只输出合法 JSON。",
        provider=provider,
        temperature=0.1,
    )
    match = re.search(r"\[.*\]", res["text"], re.S)
    if not match:
        raise ValueError(f"增量合并解析未返回合法 JSON 数组：\n{res['text'][:400]}")
    items = json.loads(match.group())
    stats = {k: v for k, v in res.items() if k != "text"}

    existing_map = {e["meta"]["id"]: e for e in existing}
    merged_log = []
    created_log = []
    next_idx = _next_exp_index(vault_dir)

    for item in items:
        target_id = item.get("merge_into_id")
        if target_id and target_id in existing_map:
            m_info = merge_into_existing_card(
                existing_card=existing_map[target_id],
                new_facts=item.get("raw_facts", []),
                new_skills=item.get("verified_skills", []),
                new_metrics=item.get("verified_metrics", []),
            )
            # 刷新内存快照，防止同一次上传里有多段指向同一旧卡片
            existing_map[target_id] = _load_existing_for_merge(vault_dir)[
                [e["meta"]["id"] for e in _load_existing_for_merge(vault_dir)].index(target_id)
            ]
            merged_log.append(m_info)
        else:
            slug = re.sub(r"[^a-zA-Z0-9_\-]+", "_", str(item.get("slug", f"item_{next_idx}"))).strip("_").lower()
            card_id = f"exp_{next_idx:02d}_{slug or 'card'}"
            next_idx += 1
            _write_single_card(item, card_id, vault_dir)
            created_log.append({"id": card_id, "title": item.get("title", card_id)})

    return {"merged": merged_log, "created": created_log, "stats": stats}
