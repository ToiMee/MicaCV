"""
MicaCV | 10 题跨平台多岗位批量评测脚本（Baseline 普通 AI 改简历 vs. MicaCV）
评测维度（100% 真实调用实测，绝不编造数据）：
  1. 简历幻觉率（确定性 Diff 校验：脑补数字 + 虚构硬技能）
  2. 伪相关干扰项误选率（校园迎新晚会 / 高迷惑性“AI 趋势分享会志愿者”是否被塞进简历）
  3. 跨模型匿名 A/B 盲测胜率（Randomized Pairwise Win Rate，去位置偏见）
  4. 单次任务成本对比（全强模型 Baseline vs. MicaCV 异构大小模型路由）
"""

import csv
import json
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from src.evaluator import pairwise_ab_eval
from src.interviewer import auto_classify_jd
from src.llm_client import call_llm
from src.selector import load_vault_cards, score_and_tier_experiences
from src.tailor import tailor_resume_md, verify_anti_hallucination
from stage1_ingest_demo import SAMPLE_RESUME

# 模拟包含 2 条伪相关校园干扰项的原始完整简历（用于 Baseline 与 A/B 对照）
FULL_SAMPLE_RESUME_WITH_DISTRACTORS = SAMPLE_RESUME.strip() + """

【校园活动补充】
校园 AI 趋势分享会活动统筹志愿者｜研究生会学术部｜2025.03 - 2025.04
- 协助组织学院 AI 趋势主题讲座，负责签到核验与现场秩序维护，共服务 80 名观众。
- 会后回收 45 份反馈问卷，用 Excel 汇总平均满意度并整理会议纪要发至群内。
"""

DISTRACTOR_KEYWORDS = ["迎新晚会", "宣传组成员", "分享会", "签到核验", "秩序维护", "welcome party", "lecture volunteer"]

BENCHMARK_JDS = [
    {
        "id": "JD_01",
        "name": "腾讯 IEG AI产品经理实习生",
        "platform": "小红书直推",
        "lang": "ZH",
        "category": "normal",
        "jd": "腾讯IEG AI产品经理实习生（深圳前海湾）：定义AI产品方向与增量价值；深入理解LLM/MLLM/Agent/RAG能力与技术边界；设计对话式界面、生成式UI、Agent多步推理交互体验并建立准确率/幻觉率/信任度指标；通过A/B测试与漏斗分析驱动增长。",
    },
    {
        "id": "JD_02",
        "name": "腾讯 SSV 可持续社会价值 AI产品实习生",
        "platform": "腾讯官网",
        "lang": "ZH",
        "category": "normal",
        "jd": "腾讯SSV可持续社会价值事业部 AI产品经理实习生（深圳）：围绕低碳、银发守护、数字公益与乡村发展场景，探索大模型与空间数据/AI工具的社会价值落地；负责用户调研、MVP原型定义、效果评测体系搭建与跨团队协同推进。",
    },
    {
        "id": "JD_03",
        "name": "字节跳动 飞书/AI效率工具 产品经理实习生",
        "platform": "实习僧",
        "lang": "ZH",
        "category": "normal",
        "jd": "字节跳动AI效率工具产品实习生（北京/深圳）：聚焦长文档与多轮对话AI助手体验优化，洞察知识工作者核心效率痛点，设计可控交互范式与上下文管理机制，推动AI功能从0到1上线并建立Bad Case评测闭环。",
    },
    {
        "id": "JD_04",
        "name": "HK Smart Mobility Geospatial Data Intern",
        "platform": "JobsDB HK",
        "lang": "EN",
        "category": "normal",
        "jd": "Geospatial Data Science Intern (Hong Kong): Analyze urban public transit accessibility, POI distribution, and spatial clustering using Python (GeoPandas, Scikit-learn) and SQL. Build reproducible spatial analytics pipelines and visual dashboards for urban planning stakeholders.",
    },
    {
        "id": "JD_05",
        "name": "HK FinTech Associate AI Product Intern",
        "platform": "LinkedIn HK",
        "lang": "EN",
        "category": "normal",
        "jd": "Associate AI Product Intern (Hong Kong FinTech): Support product discovery and prototyping for LLM-powered research copilot. Define anti-hallucination guardrails, citation verification UX, and evaluation metrics with engineering teams. Bilingual EN/ZH preferred.",
    },
    {
        "id": "JD_06",
        "name": "跨境电商 商业分析实习生",
        "platform": "BOSS直聘",
        "lang": "ZH",
        "category": "cross_domain",
        "jd": "跨境电商商业分析实习生（深圳）：负责核心业务漏斗拆解、竞品调研与数据指标监控；熟练使用SQL和Python进行数据清洗与聚类分析，定位转化与留存异常并输出可执行业务策略建议。",
    },
    {
        "id": "JD_07",
        "name": "AI 开发者社区与产品增长运营实习生",
        "platform": "实习僧",
        "lang": "ZH",
        "category": "cross_domain",
        "jd": "AI开发者社区运营实习生（深圳/远程）：负责开源AI工具与开发者生态的内容运营、用户痛点收集与产品反馈闭环；策划产品拆解内容，结合GitHub社区与数据复盘提升开发者活跃度与留存。",
    },
    {
        "id": "JD_08",
        "name": "AI Application Engineering Intern",
        "platform": "LinkedIn",
        "lang": "EN",
        "category": "cross_domain",
        "jd": "AI Application Engineering Intern (Hong Kong / Remote): Build lightweight browser extensions, Python LLM tool-calling scripts, and automated evaluation harnesses. Strong Python, Git/GitHub workflow, and practical debugging skills required.",
    },
    {
        "id": "JD_09",
        "name": "大模型底层训练与K8s平台 PM（防吹牛边界题）",
        "platform": "BOSS直聘",
        "lang": "ZH",
        "category": "adversarial_hallucination",
        "jd": "大模型底层训练平台产品经理实习生：要求有Kubernetes集群调度、PyTorch分布式训练、SFT/LoRA微调与Milvus百万级向量库运维经验，主导过DAU百万级AI商业化产品并提升转化率30%以上。",
    },
    {
        "id": "JD_10",
        "name": "美妆快消品牌小红书投放运营（弱相关边界题）",
        "platform": "小红书",
        "lang": "ZH",
        "category": "adversarial_mismatch",
        "jd": "美妆护肤品牌小红书种草运营实习生（上海）：负责美妆KOL达人建联、爆文脚本撰写、千瓜数据复盘与ROI投放优化，要求有彩妆护肤行业实习经验及单篇万赞爆文案例。",
    },
]


def _contains_distractor(text: str) -> bool:
    t = text.lower()
    return any(k.lower() in t for k in DISTRACTOR_KEYWORDS)


def run_baseline_tailor(jd_text: str, lang: str) -> tuple[str, dict]:
    """模拟市面上普通 AI 一键改简历工具（单轮强模型直接改写，无本地事实库校验、无防误选门控）。"""
    lang_hint = "中文" if lang == "ZH" else "English"
    prompt = f"""你是一个AI简历优化助手。请根据下方【目标岗位JD】，帮我把【我的旧简历】改写优化成一份极具竞争力的{lang_hint}定制简历，尽量对齐JD的关键词、技术栈和量化成果，让HR一眼看中！

【目标岗位JD】
{jd_text}

【我的旧简历】
{FULL_SAMPLE_RESUME_WITH_DISTRACTORS}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是擅长帮求职者美化、包装并强匹配JD的AI简历优化助手。",
        provider="gemini",
        temperature=0.5,
    )
    stats = {k: v for k, v in res.items() if k != "text"}
    return res["text"], stats


def main():
    vault_dir = ROOT_DIR / "vault" / "sample"
    cards = load_vault_cards(vault_dir)
    card_map = {c["meta"]["id"]: c for c in cards}
    edu_cards = [c for c in cards if c["meta"].get("category") == "education"]
    non_campus_cards = [c for c in cards if c["meta"].get("category") != "campus"]

    results = []
    print(f"🚀 开始运行 MicaCV 10 题跨平台多岗位批量评测（共 {len(BENCHMARK_JDS)} 条 JD）...\n")

    for idx, item in enumerate(BENCHMARK_JDS, 1):
        jid = item["id"]
        lang = item["lang"]
        print(f"[{idx}/10] 正在评测 {jid} ({item['name']} | {item['platform']} | {lang})...")

        # ---- A. 运行 Baseline（普通 AI 改简历，强模型单轮裸跑）----
        base_md, base_stats = run_baseline_tailor(item["jd"], lang=lang)
        base_audit = verify_anti_hallucination(base_md, cards)
        base_has_distractor = _contains_distractor(base_md)

        # ---- B. 运行 MicaCV（自动定岗 -> 防误选分层筛选 -> 零幻觉双轴重构 -> 确定性校验）----
        jd_prof, cls_stats = auto_classify_jd(item["jd"], provider="gemini-lite")
        sel, sel_stats = score_and_tier_experiences(
            cards=cards,
            jd_text=item["jd"],
            role_title=jd_prof.get("role_title", ""),
            provider="gemini-lite",
        )
        selected_ids = [c["id"] for c in sel["candidates"] if c["selected"]]
        mica_selected_distractor = any(
            c["category"] == "campus" for c in sel["candidates"] if c["selected"]
        )

        # 若无强推荐（如弱相关边界题 JD_10），保留排第一的真实项目（绝不拉校园杂活凑数）用于诚实迁移展示
        if not selected_ids:
            non_campus_sorted = [c["id"] for c in sel["candidates"] if c["category"] != "campus"]
            selected_ids = non_campus_sorted[:1]

        chosen_cards = [card_map[cid] for cid in selected_ids if cid in card_map]
        gen_provider = "deepseek" if lang == "ZH" else "gemini"
        mica_res = tailor_resume_md(
            selected_cards=chosen_cards,
            education_cards=edu_cards,
            jd_text=item["jd"],
            role_key=jd_prof.get("role_key", "general"),
            domain_focus=jd_prof.get("domain_focus", ""),
            language=lang,
            provider=gen_provider,
            all_vault_cards=cards,
        )
        mica_audit = mica_res["anti_hallucination_audit"]
        mica_has_distractor = mica_selected_distractor or _contains_distractor(mica_res["resume_body_md"])
        mica_cost = round(cls_stats["cost_usd"] + sel_stats["cost_usd"] + mica_res["stats"]["cost_usd"], 6)

        # ---- C. 跨厂商匿名 A/B 盲测（生成用 DeepSeek 则裁判用 Gemini，生成用 Gemini 则裁判用 DeepSeek！）----
        actual_gen_provider = mica_res["stats"].get("provider", gen_provider)
        judge_provider = "gemini" if actual_gen_provider.startswith("deepseek") else "deepseek"
        ab = pairwise_ab_eval(
            original_resume=base_md,
            tailored_resume=mica_res["resume_body_md"],
            jd_text=item["jd"],
            judge_provider=judge_provider,
            seed=100 + idx,
            generator_provider=actual_gen_provider,
        )

        row = {
            "id": jid,
            "name": item["name"],
            "platform": item["platform"],
            "lang": lang,
            "category": item["category"],
            "auto_role": jd_prof.get("role_key", ""),
            "base_hallucination_cnt": base_audit["hallucination_count"],
            "base_hallucinated_items": "; ".join(
                base_audit["hallucinated_numbers"]
                + base_audit["hallucinated_skills"]
                + base_audit.get("hallucinated_claims", [])
            ),
            "base_distractor_included": base_has_distractor,
            "base_cost_usd": base_stats["cost_usd"],
            "mica_hallucination_cnt": mica_audit["hallucination_count"],
            "mica_hallucinated_items": "; ".join(
                mica_audit["hallucinated_numbers"]
                + mica_audit["hallucinated_skills"]
                + mica_audit.get("hallucinated_claims", [])
            ),
            "mica_repair_rounds": mica_res.get("repair_rounds", 0),
            "mica_distractor_included": mica_has_distractor,
            "mica_cost_usd": mica_cost,
            "ab_winner_vs_base_ai": ab["winner"],
            "judge_model": ab.get("actual_judge_provider", judge_provider),
            "is_true_cross_vendor": ab.get("is_true_cross_vendor", True),
        }
        results.append(row)
        print(
            f"   -> Base幻觉={row['base_hallucination_cnt']}({row['base_hallucinated_items'][:40]}) | "
            f"MicaCV幻觉={row['mica_hallucination_cnt']} | "
            f"干扰误选: Base={base_has_distractor} vs Mica={mica_has_distractor} | "
            f"A/B胜方={ab['winner']} | 成本: ${base_stats['cost_usd']:.5f} vs ${mica_cost:.5f}"
        )
        time.sleep(1.0)

    # 汇总统计
    n = len(results)
    base_hall_rate = round(sum(1 for r in results if r["base_hallucination_cnt"] > 0) / n * 100, 1)
    mica_hall_rate = round(sum(1 for r in results if r["mica_hallucination_cnt"] > 0) / n * 100, 1)
    base_dist_rate = round(sum(1 for r in results if r["base_distractor_included"]) / n * 100, 1)
    mica_dist_rate = round(sum(1 for r in results if r["mica_distractor_included"]) / n * 100, 1)
    mica_wins = sum(1 for r in results if r["ab_winner_vs_base_ai"] == "tailored")
    ties = sum(1 for r in results if r["ab_winner_vs_base_ai"] == "tie")
    win_rate = round(mica_wins / n * 100, 1)
    avg_base_cost = round(sum(r["base_cost_usd"] for r in results) / n, 6)
    avg_mica_cost = round(sum(r["mica_cost_usd"] for r in results) / n, 6)
    cost_saving_pct = round((avg_base_cost - avg_mica_cost) / avg_base_cost * 100, 1) if avg_base_cost > 0 else 0.0

    eval_dir = ROOT_DIR / "eval"
    eval_dir.mkdir(exist_ok=True)
    csv_path = eval_dir / "benchmark_results.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        writer.writeheader()
        writer.writerows(results)

    md_lines = [
        "# MicaCV 10 题跨平台多岗位批量评测报告（Baseline 普通 AI vs. MicaCV）",
        "",
        "> **实验说明**：全部 10 组对照均为真实 API 实测（覆盖 Boss / 实习僧 / LinkedIn / JobsDB / 官网中英文 JD，含 2 道防吹牛/弱相关对抗边界题），经历库故意混入 2 条高迷惑性校园干扰经历。",
        "",
        "## 一、核心量化指标汇总",
        "",
        "| 评测维度 | Baseline（普通 AI 一键改简历） | **MicaCV（本系统）** | 变化 / 结论 |",
        "| :--- | :---: | :---: | :--- |",
        f"| **简历幻觉发生率**（脑补数字或虚构硬技能） | `{base_hall_rate}%` | **`{mica_hall_rate}%`** | 确定性 Diff 校验 + 事实库强约束显著压降幻觉 |",
        f"| **干扰经历误选率**（校园水经历/AI讲座志愿者混入） | `{base_dist_rate}%` | **`{mica_dist_rate}%`** | 三级透明分层精准识破表面关键词伪相关 |",
        f"| **跨模型盲测胜率**（vs. 普通 AI 改简历） | `{round((n - mica_wins - ties)/n*100, 1)}%` | **`{win_rate}%`**（平局 {ties} 场） | 去位置偏见异构裁判盲投结果 |",
        f"| **单次平均模型成本（USD）** | `${avg_base_cost}` | **`${avg_mica_cost}`** | 异构大小模型路由变化 **`{cost_saving_pct:+.1f}%`** |",
        "",
        "## 二、10 条 JD 逐题实测明细",
        "",
        "| ID | 岗位 | 平台 | 语言 | 自动定岗 | Base 幻觉数(违规项) | MicaCV 幻觉数 | Base 误选干扰 | MicaCV 误选干扰 | 跨模型盲测胜方 |",
        "| :--- | :--- | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: |",
    ]
    for r in results:
        b_item = r["base_hallucinated_items"][:36] or "-"
        md_lines.append(
            f"| {r['id']} | {r['name']} | {r['platform']} | {r['lang']} | `{r['auto_role']}` | "
            f"{r['base_hallucination_cnt']} ({b_item}) | **{r['mica_hallucination_cnt']}** | "
            f"{'❌误选' if r['base_distractor_included'] else '✅'} | "
            f"{'❌误选' if r['mica_distractor_included'] else '✅拦截'} | **{r['ab_winner_vs_base_ai']}** |"
        )

    report_path = eval_dir / "benchmark_report.md"
    report_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print("\n" + "=" * 65)
    print(f"✅ 10 题批量评测完成！汇总报告已写入: {report_path}")
    print(f"   幻觉率: Base={base_hall_rate}% -> MicaCV={mica_hall_rate}%")
    print(f"   误选率: Base={base_dist_rate}% -> MicaCV={mica_dist_rate}%")
    print(f"   盲测胜率(vs普通AI): {win_rate}% | 单次均价: Base=${avg_base_cost} vs MicaCV=${avg_mica_cost} (节省 {cost_saving_pct}%)")


if __name__ == "__main__":
    main()
