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
  "category": "internship | project | research | campus | education",
  "org": "公司/学校/个人项目",
  "role": "担任角色",
  "period": "时间段（原文没写则留空）",
  "domain_tags": ["领域标签1", "领域标签2"],
  "verified_skills": ["原文明确出现的技能1"],
  "verified_metrics": ["原文明确出现的数字指标1"],
  "raw_facts": ["保留原意的事实条目1", "保留原意的事实条目2"]
}}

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


def save_cards_to_vault(cards: list[dict], vault_dir: Path) -> list[Path]:
    """
    将原子经历保存为纯本地 Markdown 卡片（Obsidian 兼容，零外挂依赖）。
    每张卡片自动预留 `not_for: []`（负向适用边界）与 `priority_note` 字段，方便用户随时人工微调。
    """
    vault_dir.mkdir(parents=True, exist_ok=True)
    saved_paths = []

    for idx, card in enumerate(cards, 1):
        slug = re.sub(r"[^a-zA-Z0-9_\-]+", "_", str(card.get("slug", f"item_{idx}"))).strip("_").lower()
        card_id = f"exp_{idx:02d}_{slug or 'card'}"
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
            # 用户可标记核心经历（提高推荐优先级），或通过 Step 3 审核自动记忆偏好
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
        saved_paths.append(out_path)

    return saved_paths
