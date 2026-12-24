"""
MicaCV | 第 4 & 5 关（V1.1 升级版）：
  - Step 3.5: JD 自动定岗（职能 × 垂直语境）+ 主动缺口采访（生成特定填写区 gap_form.md，填完自动回写本地事实库）
  - Step 4  : 分层 STAR/XYZ 零幻觉定向重构（MD-First，支持 ZH/EN 双语）+ 确定性反幻觉 Diff 校验
  - Step 5  : 跨模型毒舌初诊（含实时日期防时间盲区 + 15 秒 HR + Mentor 3 追问）+ 随机化 A/B 盲测

用法：
  # 1. 自动定岗 + 生成主动采访表 + 跑定制简历与跨模型评测
  python -X utf8 stage4_5_tailor_eval_demo.py
  # 2. 填完 outputs/sample_001_gap_form.md 里的 `> 填写区：` 后，自动回写事实库并重生成更强 CV：
  python -X utf8 stage4_5_tailor_eval_demo.py --apply-gap-form outputs/sample_001_gap_form.md
  # 3. 跑你自己的真实简历库 + 腾讯 SSV 等任意 JD：
  python -X utf8 stage4_5_tailor_eval_demo.py --vault vault/personal --jd-file "你的SSV_JD.txt" --job-id tencent_ssv
"""

import argparse
import csv
import json
from pathlib import Path
from src.evaluator import critique_resume, pairwise_ab_eval
from src.interviewer import (
    apply_gap_answers_to_vault,
    auto_classify_jd,
    export_gap_form_md,
    generate_gap_questions,
    parse_filled_gap_form,
)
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
    found = False
    with TRACKER_CSV.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            if row["job_id"] == job_id:
                row["status"] = new_status
                row["resume_md_path"] = resume_md_rel
                row["funnel_notes"] = note
                found = True
            rows.append(row)
    if not found:
        rows.append({
            "job_id": job_id, "company": job_id, "role": "", "platform": "自定义",
            "location": "", "language": "ZH", "status": new_status,
            "resume_md_path": resume_md_rel, "resume_pdf_path": "", "applied_date": "",
            "funnel_notes": note,
        })
    with TRACKER_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="MicaCV Step 3.5 / 4 / 5: 自动定岗 + 主动采访回写 + 零幻觉定制 + 跨模型盲测")
    parser.add_argument("--vault", type=str, default="vault/sample", help="本地事实库目录（如 vault/personal 或你的 Obsidian 子目录）")
    parser.add_argument("--jd-file", type=str, default=None, help="自定义 JD 文本路径")
    parser.add_argument("--intel-file", type=str, default="outputs/sample_001_intel.md", help="Step 2 情报路径")
    parser.add_argument("--job-id", type=str, default="sample_001", help="本次岗位任务 ID")
    parser.add_argument("--role", type=str, default=None, help="可选：手动覆盖自动定岗职能骨架")
    parser.add_argument("--domain", type=str, default=None, help="可选：手动覆盖自动识别的垂直行业语境")
    parser.add_argument("--lang", type=str, default="ZH", help="简历语言: ZH | EN")
    parser.add_argument("--apply-gap-form", type=str, default=None, help="传入你填好的 gap_form.md 路径，自动回写本地事实库后重生成 CV")
    args = parser.parse_args()

    vault_dir = Path(args.vault) if Path(args.vault).is_absolute() else (ROOT_DIR / args.vault)
    cards = load_vault_cards(vault_dir)
    if not cards:
        raise RuntimeError(f"未在 {vault_dir} 中找到任何 .md 卡片！")

    # 若传入已填写的采访补充表，先自动回写本地事实库，再重新加载最新卡片！
    if args.apply_gap_form:
        form_path = Path(args.apply_gap_form) if Path(args.apply_gap_form).is_absolute() else (ROOT_DIR / args.apply_gap_form)
        filled = parse_filled_gap_form(form_path)
        updated = apply_gap_answers_to_vault(filled, cards, vault_dir)
        print(f"📝 已从 {form_path.name} 读取 {len(filled)} 条真实补充，并自动回写至 {len(updated)} 张本地事实库卡片！")
        cards = load_vault_cards(vault_dir)

    jd_text = Path(args.jd_file).read_text(encoding="utf-8") if args.jd_file else SAMPLE_TENCENT_IEG_JD
    intel_path = ROOT_DIR / args.intel_file
    intel_summary = intel_path.read_text(encoding="utf-8") if intel_path.exists() else ""

    # Step 3.5A: 自动从 JD 定岗（职能骨架 × 垂直行业语境）
    jd_profile, cls_stats = auto_classify_jd(jd_text, provider="gemini-lite")
    role_key = args.role or jd_profile.get("role_key", "general")
    domain_focus = args.domain or jd_profile.get("domain_focus", "")
    print(
        f"🧭 [Step 3.5 自动定岗] 识别结果 -> 职能=`{role_key}` | 垂直语境=`{domain_focus}` "
        f"| 软偏好={jd_profile.get('soft_domain_preferences')} (耗时 {cls_stats['latency_sec']}s)"
    )

    card_map = {c["meta"]["id"]: c for c in cards}
    edu_cards = [c for c in cards if c["meta"].get("category") == "education"]
    domain_cards = [c for c in cards if c["meta"].get("category") == "domain_profile"]

    sel_file = OUT_DIR / f"{args.job_id}_selection.json"
    if sel_file.exists():
        sel_data = json.loads(sel_file.read_text(encoding="utf-8"))
        selected_ids = list(sel_data["selected_ids"])
        if len(selected_ids) < 2:
            for cand in sel_data["all_candidates"]:
                if cand["tier"] == "borderline" and cand["id"] not in selected_ids:
                    selected_ids.append(cand["id"])
                    break
        selected_cards = [card_map[cid] for cid in selected_ids if cid in card_map]
    else:
        # 若未单独跑 Step 3，则默认纳入所有非教育/非校园经历卡片
        selected_cards = [c for c in cards if c["meta"].get("category") not in {"education", "domain_profile", "campus"}]

    selected_cards = selected_cards + domain_cards

    # Step 3.5B: 自动生成「主动缺口采访表」（特定填写区 gap_form.md）
    out_subdir = OUT_DIR / ("personal" if "personal" in str(vault_dir).lower() else "")
    out_subdir.mkdir(parents=True, exist_ok=True)
    gap_form_path = out_subdir / f"{args.job_id}_gap_form.md"
    if not args.apply_gap_form:
        questions, q_stats = generate_gap_questions(
            selected_cards=selected_cards,
            jd_text=jd_text,
            jd_profile=jd_profile,
            intel_summary=intel_summary,
            provider="deepseek",
        )
        export_gap_form_md(questions, jd_profile, gap_form_path)
        print(f"🎤 [Step 3.5 主动采访] 已生成特定补充填写表 -> {gap_form_path}（共 {len(questions)} 题，填完可自动回写事实库并融入 CV）")

    # Step 4: 分层 STAR/XYZ 零幻觉定制重构 + 确定性反幻觉 Diff 校验
    print(f"🚀 [Step 4] 正在生成 {args.lang} 定制简历（DeepSeek 重构）| 入选卡片={[c['meta']['id'] for c in selected_cards]}")
    tailor_res = tailor_resume_md(
        selected_cards=selected_cards,
        education_cards=edu_cards,
        jd_text=jd_text,
        intel_summary=intel_summary,
        role_key=role_key,
        domain_focus=domain_focus,
        language=args.lang,
        provider="deepseek",
    )
    audit = tailor_res["anti_hallucination_audit"]
    print("🛡️ 反幻觉 Diff 校验:", json.dumps(audit, ensure_ascii=False))

    # Step 5: 跨模型毒舌初诊 + 随机化 A/B 盲测
    print("⚖️ [Step 5] 正在调用异构模型（Gemini 3 Flash）执行跨模型毒舌评审与 A/B 盲测...")
    critique_res = critique_resume(tailor_res["resume_body_md"], jd_text, judge_provider="gemini")
    ab_res = pairwise_ab_eval(SAMPLE_RESUME, tailor_res["resume_body_md"], jd_text, judge_provider="gemini", seed=42)

    lang_tag = args.lang.lower()
    resume_out = out_subdir / f"{args.job_id}_resume_{lang_tag}.md"
    resume_out.write_text(tailor_res["full_md"], encoding="utf-8")

    eval_out = out_subdir / f"{args.job_id}_eval_{lang_tag}.md"
    c = critique_res["critique"]
    eval_md = (
        f"# MicaCV Step 5 跨模型毒舌评审与 A/B 盲测报告（{args.lang} · V1.1）\n\n"
        f"- **自动定岗**: `role={role_key}` | `domain={domain_focus}`\n"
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

    rel_md = str(resume_out.relative_to(ROOT_DIR)).replace("\\", "/")
    update_tracker_resume(
        args.job_id,
        "简历待确认(MD就绪)",
        rel_md,
        f"反幻觉={'PASS' if audit['zero_hallucination_pass'] else 'ALERT'} | HR15s={c['hr_15s_verdict']}({c['hr_15s_score_out_of_10']}/10) | A/B胜方={ab_res['winner']}",
    )

    print("\n" + eval_md)
    print(f"✅ 采访填写表 (.md): {gap_form_path}")
    print(f"✅ 定制简历 (.md)  : {resume_out}")
    print(f"✅ 评审报告 (.md)  : {eval_out}")


if __name__ == "__main__":
    main()
