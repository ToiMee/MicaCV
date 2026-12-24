"""
MicaCV | 第 4 & 5 关演示脚本：
  - Step 4: 双轴范式零幻觉定向重构（MD-First，支持 ZH/EN 双语）+ 确定性反幻觉 Diff 校验
  - Step 5: 跨模型毒舌初诊（15 秒 HR + Mentor 3 追问）+ 匿名成对 A/B 盲测（原版 vs 定制版）

用法：
  python -X utf8 stage4_5_tailor_eval_demo.py
  python -X utf8 stage4_5_tailor_eval_demo.py --lang EN --domain "游戏/互动娱乐"
"""

import argparse
import csv
import json
from pathlib import Path
from src.evaluator import critique_resume, pairwise_ab_eval
from src.selector import load_vault_cards
from src.tailor import tailor_resume_md
from stage1_ingest_demo import SAMPLE_RESUME
from stage2_research_demo import SAMPLE_TENCENT_IEG_JD

ROOT_DIR = Path(__file__).resolve().parent
OUT_DIR = ROOT_DIR / "outputs"
TRACKER_CSV = ROOT_DIR / "tracker" / "applications.csv"


def update_tracker_resume(job_id: str, new_status: str, resume_md_rel: str, note: str):
    if not TRACKER_CSV.exists():
        return
    rows = []
    with TRACKER_CSV.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            if row["job_id"] == job_id:
                row["status"] = new_status
                row["resume_md_path"] = resume_md_rel
                row["funnel_notes"] = note
            rows.append(row)
    with TRACKER_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="MicaCV Step 4 & 5: 零幻觉定制重构 + 跨模型毒舌盲测")
    parser.add_argument("--vault", type=str, default="vault/sample", help="原子经历目录")
    parser.add_argument("--role", type=str, default="ai_pm", help="职能骨架: ai_pm | data_ds | swe_ai | ba_strategy | operations | general")
    parser.add_argument("--domain", type=str, default="游戏 / 互动娱乐（腾讯 IEG）", help="用户自定义垂直方向/行业语境")
    parser.add_argument("--lang", type=str, default="ZH", help="简历语言: ZH | EN")
    parser.add_argument("--include-borderline", action="store_true", default=True, help="演示跨岗迁移：顺带捞回备选的数据项目作第 2 段")
    args = parser.parse_args()

    cards = load_vault_cards(ROOT_DIR / args.vault)
    card_map = {c["meta"]["id"]: c for c in cards}

    sel_file = OUT_DIR / "sample_001_selection.json"
    sel_data = json.loads(sel_file.read_text(encoding="utf-8"))
    edu_cards = [card_map[cid] for cid in sel_data["education_ids"] if cid in card_map]

    # 按 Step 3 选品结果加载；若勾选演示跨岗迁移，也把排名第 2 的备选数据项目纳入以测试“非垂直经历如何迁移包装”
    selected_ids = list(sel_data["selected_ids"])
    if args.include_borderline and len(selected_ids) < 2:
        for cand in sel_data["all_candidates"]:
            if cand["tier"] == "borderline" and cand["id"] not in selected_ids:
                selected_ids.append(cand["id"])
                break
    selected_cards = [card_map[cid] for cid in selected_ids if cid in card_map]

    intel_path = OUT_DIR / "sample_001_intel.md"
    intel_summary = intel_path.read_text(encoding="utf-8") if intel_path.exists() else ""

    print(f"🚀 [Step 4] 正在生成 {args.lang} 定制简历（DeepSeek 重构）| 职能={args.role} | 垂直语境={args.domain}")
    print(f"   入选卡片顺序: {[c['meta']['id'] for c in selected_cards]}")
    tailor_res = tailor_resume_md(
        selected_cards=selected_cards,
        education_cards=edu_cards,
        jd_text=SAMPLE_TENCENT_IEG_JD,
        intel_summary=intel_summary,
        role_key=args.role,
        domain_focus=args.domain,
        language=args.lang,
        provider="deepseek",
    )

    audit = tailor_res["anti_hallucination_audit"]
    print("\n🛡️ === 确定性反幻觉 Diff 校验结果（0 LLM 成本）===")
    print(json.dumps(audit, ensure_ascii=False, indent=2))

    print("\n⚖️ [Step 5] 正在调用异构模型（Gemini 3 Flash）执行「15秒HR毒舌初诊 + Mentor 3追问 + 匿名A/B盲测」...")
    critique_res = critique_resume(tailor_res["resume_body_md"], SAMPLE_TENCENT_IEG_JD, judge_provider="gemini")
    ab_res = pairwise_ab_eval(SAMPLE_RESUME, tailor_res["resume_body_md"], SAMPLE_TENCENT_IEG_JD, judge_provider="gemini", seed=42)

    # 保存 Markdown 定制简历与完整评审报告
    lang_tag = args.lang.lower()
    resume_out = OUT_DIR / f"sample_001_resume_{lang_tag}.md"
    resume_out.write_text(tailor_res["full_md"], encoding="utf-8")

    eval_out = OUT_DIR / f"sample_001_eval_{lang_tag}.md"
    c = critique_res["critique"]
    eval_md = (
        f"# MicaCV Step 5 跨模型毒舌评审与 A/B 盲测报告（{args.lang}）\n\n"
        f"- **生成模型**: `{tailor_res['stats']['model']}` (${tailor_res['stats']['cost_usd']})\n"
        f"- **裁判模型（跨厂商防自夸）**: `{critique_res['stats']['model']}` "
        f"(${round(critique_res['stats']['cost_usd'] + ab_res['stats']['cost_usd'], 6)})\n"
        f"- **确定性反幻觉校验**: `{'PASS (0 违规)' if audit['zero_hallucination_pass'] else 'ALERT'}` "
        f"| 脑补数字: `{audit['hallucinated_numbers']}` | 虚构硬技能: `{audit['hallucinated_skills']}`\n\n"
        f"---\n\n"
        f"## 1. 15 秒 HR 速扫诊断\n"
        f"- **初筛结论**: **{c['hr_15s_verdict']}**（{c['hr_15s_score_out_of_10']}/10）\n"
        f"- **15 秒第一印象**: {c['first_impression_15s']}\n"
        f"- **最劝退的 2 个硬伤与改法**:\n"
        + "\n".join(f"  - ❌ **{d['issue']}** → 改法：{d['fix']}" for d in c["top_2_dealbreakers"])
        + "\n\n## 2. 业务 Mentor 最刁钻的 3 个深挖追问预测\n"
        + "\n".join(
            f"  {i}. **{q['question']}**\n     - *面试官真实意图*：{q['why_asked']}"
            for i, q in enumerate(c["mentor_3_tough_questions"], 1)
        )
        + f"\n\n## 3. 原版简历 vs MicaCV 定制版 匿名 A/B 盲测\n"
        f"- **盲测胜出方**: **{ab_res['winner'].upper()}**（匿名映射：`{ab_res['blind_mapping']}`）\n"
        f"- **原版得分**: `{ab_res['scores_original']}`\n"
        f"- **MicaCV 定制版得分**: `{ab_res['scores_tailored']}`\n"
        f"- **胜负手点评**: {ab_res['decisive_reason']}\n"
    )
    eval_out.write_text(eval_md, encoding="utf-8")

    update_tracker_resume(
        "sample_001",
        "简历待确认(MD就绪)",
        f"outputs/{resume_out.name}",
        f"反幻觉={'PASS' if audit['zero_hallucination_pass'] else 'ALERT'} | HR15s={c['hr_15s_verdict']}({c['hr_15s_score_out_of_10']}/10) | A/B胜方={ab_res['winner']}",
    )

    print("\n" + eval_md)
    print(f"✅ 定制简历 (.md) 已保存至: {resume_out}")
    print(f"✅ 评审报告 (.md) 已保存至: {eval_out}")
    print("✅ 全流程漏斗表 tracker/applications.csv 已同步更新为「简历待确认(MD就绪)」！")


if __name__ == "__main__":
    main()
