r"""
MicaCV | 本地优先 AI 求职工作台（独立浏览器窗口）
启动方式：
  cd D:\MicaCV
  streamlit run app.py
数据隐私：100% 本地运行，个人简历与经历卡片存于 vault/personal/（.gitignore 已隔离），绝不上传云端表单。
"""

import csv
import json
from datetime import datetime
from pathlib import Path
import pandas as pd
import streamlit as st

from src.evaluator import critique_resume, pairwise_ab_eval
from src.ingest import load_resume_text, parse_resume_to_cards, save_cards_to_vault
from src.interviewer import (
    apply_gap_answers_to_vault,
    auto_classify_jd,
    generate_gap_questions,
)
from src.llm_client import _get_api_key
from src.pdf_exporter import clean_resume_md_for_export, export_resume_pdf
from src.research import run_company_research
from src.rubrics import ROLE_RUBRICS
from src.selector import load_vault_cards, score_and_tier_experiences, update_card_frontmatter
from src.tailor import tailor_resume_md, verify_anti_hallucination

ROOT_DIR = Path(__file__).resolve().parent
TRACKER_CSV = ROOT_DIR / "tracker" / "applications.csv"
STATUS_OPTIONS = [
    "待调研", "已调研(待选经历)", "已选经历(待重构MD)",
    "简历待确认(MD就绪)", "待投递(PDF就绪)", "已投递",
    "已读不回", "约面", "Offer", "已结束",
]

st.set_page_config(page_title="MicaCV · 本地零幻觉求职工作台", page_icon="🧭", layout="wide")


def _upsert_tracker(job_id: str, updates: dict):
    TRACKER_CSV.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "job_id", "company", "role", "platform", "location",
        "language", "status", "resume_md_path", "resume_pdf_path",
        "applied_date", "funnel_notes",
    ]
    rows = []
    found = False
    if TRACKER_CSV.exists():
        with TRACKER_CSV.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                fieldnames = reader.fieldnames
            for row in reader:
                if row["job_id"] == job_id:
                    row.update(updates)
                    found = True
                rows.append(row)
    if not found:
        base = {k: "" for k in fieldnames}
        base["job_id"] = job_id
        base.update(updates)
        rows.append(base)
    with TRACKER_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _init_state():
    defaults = {
        "job_id": f"job_{datetime.now().strftime('%m%d_%H%M')}",
        "jd_text": "",
        "jd_profile": {},
        "intel_result": None,
        "selection_result": None,
        "selected_ids": [],
        "gap_questions": [],
        "tailor_result": None,
        "edited_resume_md": "",
        "critique_result": None,
        "ab_result": None,
        "original_resume_text": "",
        "pdf_result": None,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


_init_state()

# ======================== 侧边栏：事实库与环境状态 ========================
with st.sidebar:
    st.title("🧭 MicaCV")
    st.caption("Local-First · 反幻觉 · 可核验求职 Agent")
    st.divider()

    vault_mode = st.radio(
        "📂 选择本地事实库",
        ["🔒 我的私人库 (vault/personal)", "🧪 示例演示库 (vault/sample)", "📁 自定义路径 (如 Obsidian 目录)"],
        index=0,
    )
    if vault_mode.startswith("🔒"):
        vault_dir = ROOT_DIR / "vault" / "personal"
        out_dir = ROOT_DIR / "outputs" / "personal"
    elif vault_mode.startswith("🧪"):
        vault_dir = ROOT_DIR / "vault" / "sample"
        out_dir = ROOT_DIR / "outputs"
    else:
        custom_path = st.text_input("输入本地 Markdown 文件夹路径", value=r"D:\obsidian warehouse")
        vault_dir = Path(custom_path)
        out_dir = ROOT_DIR / "outputs" / "personal"

    vault_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    cards = load_vault_cards(vault_dir)
    st.metric("已加载本地原子卡片", f"{len(cards)} 张")

    st.divider()
    st.subheader("🔑 双模型连通状态")
    ds_ok = bool(_get_api_key("DEEPSEEK_API_KEY"))
    gem_ok = bool(_get_api_key("GEMINI_API_KEY"))
    st.write(f"- DeepSeek: {'✅ 已就绪' if ds_ok else '❌ 未配置'}")
    st.write(f"- Gemini: {'✅ 已就绪' if gem_ok else '❌ 未配置'}")
    st.caption("💡 隐私承诺：所有个人卡片与导出简历均留在本地 `personal/`，不会被 git 上传。")


# ======================== 主工作区：5 大闭环 Tab ========================
tab1, tab2, tab3, tab4, tab5 = st.tabs([
    "1️⃣ 事实库与冷启动导入",
    "2️⃣ 三层情报尽调 (L1/L2/L3)",
    "3️⃣ 防误选 & 主动缺口采访",
    "4️⃣ 零幻觉定制 · 毒舌评审 · 导PDF",
    "5️⃣ 全流程投递漏斗表",
])

# ---------- TAB 1: Step 1 冷启动导入与本地卡片管理 ----------
with tab1:
    st.header("Step 1｜冷启动简历拆解与本地事实库")
    col_l, col_r = st.columns([1, 1.3])

    with col_l:
        st.subheader("📥 导入旧简历自动拆卡片")
        uploaded = st.file_uploader("上传现有简历 (.pdf / .md / .txt)", type=["pdf", "md", "txt"])
        pasted = st.text_area("或者直接粘贴旧简历全文", height=180, placeholder="把你现有的简历全文粘进来，MicaCV 会忠实拆成一条条本地原子卡片...")
        ingest_provider = st.selectbox("拆解模型", ["deepseek", "gemini-lite"], index=0)

        if st.button("✨ 一键拆解为本地原子卡片", type="primary", use_container_width=True):
            raw_text = ""
            if uploaded is not None:
                tmp_path = out_dir / f"_tmp_{uploaded.name}"
                tmp_path.write_bytes(uploaded.getvalue())
                raw_text = load_resume_text(tmp_path)
                tmp_path.unlink(missing_ok=True)
            elif pasted.strip():
                raw_text = pasted.strip()

            if not raw_text:
                st.warning("请先上传简历文件或粘贴简历文本。")
            else:
                st.session_state["original_resume_text"] = raw_text
                with st.spinner("正在忠实拆解原子经历卡片（绝不编造任何原文外的数字或技能）..."):
                    parsed_cards, stats = parse_resume_to_cards(raw_text, provider=ingest_provider)
                    saved = save_cards_to_vault(parsed_cards, vault_dir)
                st.success(f"✅ 已拆解并保存 {len(saved)} 张本地 Markdown 卡片！（成本 ${stats['cost_usd']}，耗时 {stats['latency_sec']}s）")
                st.rerun()

    with col_r:
        st.subheader(f"🗂️ 当前事实库卡片（`{vault_dir}`）")
        if not cards:
            st.info("当前目录还没有经历卡片。请在左侧上传/粘贴你的旧简历一键拆解，或切换到左侧「示例演示库」体验。")
        else:
            for c in cards:
                m = c["meta"]
                badge = "⭐核心" if m.get("is_core") else ""
                with st.expander(f"[{m.get('category')}] {m.get('title')} {badge}"):
                    c1, c2 = st.columns([1, 2])
                    new_core = c1.checkbox("⭐ 标为核心经历（提高推荐权重）", value=bool(m.get("is_core")), key=f"core_{m['id']}")
                    if new_core != bool(m.get("is_core")):
                        update_card_frontmatter(c["file_path"], {"is_core": new_core})
                        st.toast(f"已更新核心标记: {m['title']}")
                        st.rerun()
                    c2.write(f"**已核实技能**：`{m.get('verified_skills', [])}`")
                    st.write(f"**已核实指标**：`{m.get('verified_metrics', [])}` | **已记跳过**：`{m.get('not_for', [])}`")
                    edited_body = st.text_area("原始事实与补充细节（可直接编辑保存）", value=c["body"], height=140, key=f"body_{m['id']}")
                    if st.button("💾 保存此卡片修改", key=f"save_{m['id']}"):
                        import yaml
                        yaml_block = yaml.safe_dump(m, allow_unicode=True, sort_keys=False).strip()
                        Path(c["file_path"]).write_text(f"---\n{yaml_block}\n---\n\n{edited_body.strip()}\n", encoding="utf-8")
                        st.success("已保存到本地卡片！")


# ---------- TAB 2: Step 2 三层情报尽调 ----------
with tab2:
    st.header("Step 2｜贴入目标 JD → 三层公司与项目组情报尽调")
    c_top1, c_top2, c_top3 = st.columns([1, 1, 1])
    job_id = c_top1.text_input("任务 ID（用于追踪漏斗）", value=st.session_state["job_id"])
    st.session_state["job_id"] = job_id
    platform = c_top2.selectbox("来源平台", ["BOSS直聘", "实习僧", "LinkedIn", "JobsDB", "小红书直推", "公司官网"], index=0)
    user_focus = c_top3.text_input("额外关注点（可选）", placeholder="如：转正机会、团队氛围、具体业务线")

    jd_input = st.text_area(
        "📋 粘贴目标岗位 JD（支持中/英文）",
        value=st.session_state["jd_text"],
        height=180,
        placeholder="把腾讯 SSV / 腾讯 IEG / JobsDB / LinkedIn 的 JD 原文粘贴到这里...",
    )
    st.session_state["jd_text"] = jd_input

    if st.button("🔍 启动 L1 / L2 / L3 三层情报尽调", type="primary"):
        if not jd_input.strip():
            st.warning("请先粘贴岗位 JD。")
        else:
            with st.spinner("正在用 gemini-lite 拆解 JD、实时联网查三层情报并由 deepseek 综合核验（约 20–30 秒）..."):
                res = run_company_research(
                    jd_text=jd_input,
                    user_focus=user_focus,
                    planner_provider="gemini-lite",
                    synthesizer_provider="deepseek",
                )
            st.session_state["intel_result"] = res
            st.session_state["jd_profile"] = res["plan"]
            intel_path = out_dir / f"{job_id}_intel.md"
            intel_path.write_text(res["report_md"], encoding="utf-8")
            _upsert_tracker(job_id, {
                "company": res["plan"].get("company", ""),
                "role": res["plan"].get("role_title", ""),
                "platform": platform,
                "location": res["plan"].get("location", ""),
                "language": res["plan"].get("language", "ZH"),
                "status": "已调研(待选经历)",
                "funnel_notes": "已完成L1/L2/L3三层情报尽调",
            })
            st.success(f"✅ 情报尽调完成！已保存至 `{intel_path.name}` 并同步漏斗表。")

    if st.session_state["intel_result"]:
        ir = st.session_state["intel_result"]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("自动识别职能", ir["plan"].get("role_key", "general"))
        m2.metric("垂直行业语境", ir["plan"].get("domain_focus", "-"))
        m3.metric("L3 涉密诚实披露", "✅ 已披露" if ir["audit"]["has_l3_honest_disclosure"] else "⚠️ 待检查")
        m4.metric("跨模型路由总成本", f"${ir['routing_stats']['total_cost_usd']}")
        st.markdown(ir["report_md"])


# ---------- TAB 3: Step 3 防误选 + Step 3.5 主动缺口采访 ----------
with tab3:
    st.header("Step 3 & 3.5｜防误选分层筛选 + 主动缺口采访回写")
    if not st.session_state["jd_text"].strip():
        st.info("请先在「2️⃣ 三层情报尽调」里粘贴目标岗位 JD（即使跳过联网尽调，粘贴 JD 也能直接跑本步骤）。")
    elif not cards:
        st.warning("当前事实库为空，请先在 Tab 1 导入你的旧简历或切换示例库。")
    else:
        if st.button("🎯 运行防误选 3 级分层推荐 + 生成主动缺口采访问题", type="primary"):
            with st.spinner("正在自动定岗并对所有本地卡片做防误选分层打分..."):
                if not st.session_state["jd_profile"]:
                    prof, _ = auto_classify_jd(st.session_state["jd_text"], provider="gemini-lite")
                    st.session_state["jd_profile"] = prof
                prof = st.session_state["jd_profile"]
                intel_md = st.session_state["intel_result"]["report_md"] if st.session_state["intel_result"] else ""
                sel, s_stats = score_and_tier_experiences(
                    cards=cards,
                    jd_text=st.session_state["jd_text"],
                    intel_summary=intel_md,
                    role_title=prof.get("role_title", ""),
                    provider="gemini-lite",
                )
                st.session_state["selection_result"] = sel
                st.session_state["selected_ids"] = [c["id"] for c in sel["candidates"] if c["selected"]]

                # 自动生成主动缺口采访题
                card_map = {c["meta"]["id"]: c for c in cards}
                init_cards = [card_map[cid] for cid in st.session_state["selected_ids"] if cid in card_map]
                if not init_cards:
                    init_cards = [c for c in cards if c["meta"].get("category") != "education"][:2]
                qs, _ = generate_gap_questions(
                    selected_cards=init_cards,
                    jd_text=st.session_state["jd_text"],
                    jd_profile=prof,
                    intel_summary=intel_md,
                    provider="deepseek",
                )
                st.session_state["gap_questions"] = qs
            st.success(f"✅ 分层筛选与主动采访生成完成！（筛选耗时 {s_stats['latency_sec']}s，成本 ${s_stats['cost_usd']}）")

        if st.session_state["selection_result"]:
            st.subheader("1. 勾选最终入选经历（软上限默认各≤4段，最终决定权归你）")
            sel = st.session_state["selection_result"]
            tier_map = {"strong": "🟢 强推荐", "borderline": "🟡 备选", "skip": "🔴 建议跳过"}
            new_selected = []
            for item in sel["candidates"]:
                c_chk, c_info, c_act = st.columns([0.5, 4, 1.3])
                checked = c_chk.checkbox(
                    "选", value=(item["id"] in st.session_state["selected_ids"]),
                    key=f"sel_{item['id']}", label_visibility="collapsed",
                )
                if checked:
                    new_selected.append(item["id"])
                core_s = " ⭐核心" if item["is_core"] else ""
                c_info.markdown(
                    f"**{tier_map.get(item['tier'])} {core_s} [{item['category']}] {item['title']}** "
                    f"*(相关 {int(item['relevance_score'])}/10 · 动作 {int(item['action_match_score'])}/10)*  \n"
                    f"理由：{item['reason']}"
                )
                if c_act.button("🚫 此类岗以后跳过", key=f"skip_{item['id']}"):
                    tag = st.session_state["jd_profile"].get("role_title") or "目标岗位"
                    nf = list(item["meta"].get("not_for") or [])
                    if tag not in nf:
                        nf.append(tag)
                        update_card_frontmatter(item["file_path"], {"not_for": nf})
                    st.toast(f"已记住：{item['title']} 以后跳过「{tag}」")
            st.session_state["selected_ids"] = new_selected

            if len(new_selected) > 4:
                st.warning(f"⚠️ 当前已勾选 {len(new_selected)} 段经历，超过一页纸常见建议，导出 PDF 时注意篇幅（最终决定权归你）。")

        if st.session_state["gap_questions"]:
            st.divider()
            st.subheader("2. 🎤 主动缺口采访（特定补充区 → 自动回写本地事实库再融入 CV）")
            st.caption("把你真实记得的数据或垂直领域体验（比如玩过的游戏、关注过的 SSV 场景）填在下面，没有就留空，绝不造假。")
            with st.form("gap_interview_form"):
                answers_payload = []
                for q in st.session_state["gap_questions"]:
                    st.markdown(f"**{q['qid']}｜[{q['gap_type']}]** {q['question']}")
                    st.caption(f"参考示例：{q['example_answer']}")
                    ans = st.text_input("你的真实补充（留空表示跳过）", key=f"ans_{q['qid']}")
                    answers_payload.append({
                        "qid": q["qid"],
                        "target_card_id": q["target_card_id"],
                        "question": q["question"],
                        "answer": ans,
                    })
                submitted = st.form_submit_button("💾 保存真实补充并自动回写本地事实库", type="primary")
                if submitted:
                    updated_files = apply_gap_answers_to_vault(answers_payload, cards, vault_dir)
                    if updated_files:
                        st.success(f"✅ 已将真实补充自动回写进 {len(updated_files)} 张本地事实库卡片！下一步生成简历时会自动融入正文。")
                    else:
                        st.info("本次未填写新补充，将直接使用现有事实库进入 Step 4。")


# ---------- TAB 4: Step 4 零幻觉定制 + Step 5 毒舌评审 + Step 6 导 PDF ----------
with tab4:
    st.header("Step 4 / 5 / 6｜零幻觉定制简历 → 跨模型毒舌评审 → 确认导出 1 页纸 PDF")
    if not st.session_state["jd_text"].strip():
        st.info("请先在 Tab 2 粘贴目标 JD。")
    else:
        prof = st.session_state["jd_profile"] or {}
        c1, c2, c3, c4 = st.columns([1, 1.3, 0.8, 1])
        role_keys = list(ROLE_RUBRICS.keys())
        default_idx = role_keys.index(prof["role_key"]) if prof.get("role_key") in role_keys else 0
        role_key = c1.selectbox("职能骨架（已自动识别）", role_keys, index=default_idx)
        domain_focus = c2.text_input("垂直行业语境（可微调）", value=prof.get("domain_focus", ""))
        lang = c3.selectbox("简历语言", ["ZH", "EN"], index=0)
        gen_model = c4.selectbox(
            "生成模型（中文推 DeepSeek / 英文推 Gemini）",
            ["deepseek", "deepseek-reasoner", "gemini"],
            index=0 if lang == "ZH" else 2,
        )

        if st.button("✍️ 生成零幻觉 Markdown 定制简历", type="primary"):
            fresh_cards = load_vault_cards(vault_dir)
            cmap = {c["meta"]["id"]: c for c in fresh_cards}
            edu_cards = [c for c in fresh_cards if c["meta"].get("category") == "education"]
            domain_cards = [c for c in fresh_cards if c["meta"].get("category") == "domain_profile"]
            sel_ids = st.session_state["selected_ids"]
            if sel_ids:
                chosen = [cmap[cid] for cid in sel_ids if cid in cmap]
            else:
                chosen = [c for c in fresh_cards if c["meta"].get("category") not in {"education", "domain_profile", "campus"}]
            chosen = chosen + domain_cards
            intel_md = st.session_state["intel_result"]["report_md"] if st.session_state["intel_result"] else ""

            with st.spinner(f"正在用 {gen_model} 按双轴标杆范式生成 {lang} 定制简历并执行确定性反幻觉校验..."):
                tres = tailor_resume_md(
                    selected_cards=chosen,
                    education_cards=edu_cards,
                    jd_text=st.session_state["jd_text"],
                    intel_summary=intel_md,
                    role_key=role_key,
                    domain_focus=domain_focus,
                    language=lang,
                    provider=gen_model,
                )
            st.session_state["tailor_result"] = tres
            st.session_state["edited_resume_md"] = tres["full_md"]
            md_path = out_dir / f"{st.session_state['job_id']}_resume_{lang.lower()}.md"
            md_path.write_text(tres["full_md"], encoding="utf-8")
            _upsert_tracker(st.session_state["job_id"], {
                "language": lang,
                "status": "简历待确认(MD就绪)",
                "resume_md_path": str(md_path.relative_to(ROOT_DIR)).replace("\\", "/"),
            })
            st.success(f"✅ 已生成 Markdown 定制简历（成本 ${tres['stats']['cost_usd']}），请审阅下方反幻觉校验与正文！")

        if st.session_state["tailor_result"]:
            tres = st.session_state["tailor_result"]
            audit = tres["anti_hallucination_audit"]
            if audit["zero_hallucination_pass"]:
                st.success("🛡️ 确定性反幻觉 Diff 校验：PASS（0 脑补数字 · 0 虚构硬技能）")
            else:
                st.error(
                    f"🚨 确定性反幻觉校验拦截到 {audit['hallucination_count']} 处越界风险！"
                    f" 疑似脑补数字: `{audit['hallucinated_numbers']}` | 疑似虚构技能: `{audit['hallucinated_skills']}`"
                )

            col_edit, col_preview = st.columns([1.15, 1])
            with col_edit:
                st.subheader("📝 Markdown 简历终审微调（MD-First）")
                edited_md = st.text_area(
                    "可直接在此修改任何一句话，确认无误后再导 PDF",
                    value=st.session_state["edited_resume_md"],
                    height=460,
                )
                st.session_state["edited_resume_md"] = edited_md
                if st.button("💾 保存 Markdown 修改"):
                    md_path = out_dir / f"{st.session_state['job_id']}_resume_{tres['language'].lower()}.md"
                    md_path.write_text(edited_md, encoding="utf-8")
                    st.toast("已保存 Markdown 修订稿！")

            with col_preview:
                st.subheader("⚖️ Step 5｜跨模型毒舌评审与 A/B 盲测")
                judge_model = "gemini" if gen_model.startswith("deepseek") else "deepseek"
                if st.button(f"🔥 启动跨模型毒舌初诊（裁判：{judge_model}，绝不自己夸自己）", use_container_width=True):
                    clean_body = clean_resume_md_for_export(st.session_state["edited_resume_md"])
                    with st.spinner(f"正在调用异构模型 {judge_model} 执行 15 秒 HR 速扫与 Mentor 3 追问..."):
                        cres = critique_resume(clean_body, st.session_state["jd_text"], judge_provider=judge_model)
                        st.session_state["critique_result"] = cres
                        if st.session_state["original_resume_text"].strip():
                            ab = pairwise_ab_eval(
                                st.session_state["original_resume_text"],
                                clean_body,
                                st.session_state["jd_text"],
                                judge_provider=judge_model,
                            )
                            st.session_state["ab_result"] = ab

                if st.session_state["critique_result"]:
                    cr = st.session_state["critique_result"]["critique"]
                    st.info(f"**15 秒 HR 结论：{cr['hr_15s_verdict']}（{cr['hr_15s_score_out_of_10']}/10）**  \n{cr['first_impression_15s']}")
                    st.markdown("**最劝退的 2 个硬伤与改法：**")
                    for d in cr["top_2_dealbreakers"]:
                        st.markdown(f"- ❌ **{d['issue']}** → {d['fix']}")
                    st.markdown("**业务 Mentor 3 个最刁钻追问预测：**")
                    for i, q in enumerate(cr["mentor_3_tough_questions"], 1):
                        st.markdown(f"{i}. **{q['question']}** *(考察：{q['why_asked']})*")

                if st.session_state["ab_result"]:
                    ab = st.session_state["ab_result"]
                    st.success(
                        f"🏆 **匿名 A/B 盲测胜出方：{ab['winner'].upper()}**  \n"
                        f"原版：`{ab['scores_original']}` vs 定制版：`{ab['scores_tailored']}`  \n"
                        f"{ab['decisive_reason']}"
                    )

            st.divider()
            st.subheader("📄 Step 6｜确认无误后一键导出 1 页纸 ATS 友好 PDF")
            p1, p2 = st.columns([1, 2])
            cand_name = p1.text_input("你的姓名（仅用于本地 PDF 抬头）", value="")
            cand_contact = p2.text_input("联系方式（电话 | 邮箱 | GitHub 链接）", value="")

            photo_bytes = None
            photo_mime = "image/jpeg"
            if tres["language"] == "ZH":
                photo_file = st.file_uploader(
                    "📷 上传证件照（仅中文简历右上角显示，本地渲染绝不上传云端）",
                    type=["jpg", "jpeg", "png"],
                )
                if photo_file is not None:
                    photo_bytes = photo_file.getvalue()
                    photo_mime = photo_file.type or "image/jpeg"
            else:
                st.caption("ℹ️ 英文简历遵循海外/外企 ATS 合规标准，已自动关闭证件照显示。")

            if st.button("🚀 导出最终 PDF", type="primary"):
                pdf_path = out_dir / f"{st.session_state['job_id']}_resume_{tres['language'].lower()}.pdf"
                with st.spinner("正在剥离内部批注/溯源标签并渲染单栏矢量 PDF..."):
                    pres = export_resume_pdf(
                        full_md=st.session_state["edited_resume_md"],
                        output_pdf_path=pdf_path,
                        candidate_name=cand_name,
                        contact_line=cand_contact,
                        lang=tres["language"],
                        photo_bytes=photo_bytes,
                        photo_mime=photo_mime,
                    )
                st.session_state["pdf_result"] = pres
                _upsert_tracker(st.session_state["job_id"], {
                    "status": "待投递(PDF就绪)",
                    "resume_pdf_path": str(pdf_path.relative_to(ROOT_DIR)).replace("\\", "/"),
                })

            if st.session_state["pdf_result"]:
                pr = st.session_state["pdf_result"]
                if pr["fits_one_page"]:
                    st.success(f"✅ 导出成功！共 **{pr['page_count']} 页**（完美一页纸 · ATS 文本可选中）→ `{pr['pdf_path']}`")
                else:
                    st.warning(f"⚠️ 已导出但当前占 **{pr['page_count']} 页**，建议在上方 Markdown 框微调精简 2–3 行后重新导出！")
                st.download_button(
                    "⬇️ 下载最终 PDF 简历",
                    data=Path(pr["pdf_path"]).read_bytes(),
                    file_name=Path(pr["pdf_path"]).name,
                    mime="application/pdf",
                )


# ---------- TAB 5: Step 6 全流程投递漏斗表 ----------
with tab5:
    st.header("Step 6｜全流程投递漏斗追踪表（随时编辑更新）")
    if TRACKER_CSV.exists():
        df = pd.read_csv(TRACKER_CSV, dtype=str).fillna("")
    else:
        df = pd.DataFrame(columns=[
            "job_id", "company", "role", "platform", "location",
            "language", "status", "resume_md_path", "resume_pdf_path",
            "applied_date", "funnel_notes",
        ])

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("追踪总岗位", len(df))
    k2.metric("简历做好待投递", int(df["status"].isin(["简历待确认(MD就绪)", "待投递(PDF就绪)"]).sum()))
    k3.metric("已投递 / 已读不回", int(df["status"].isin(["已投递", "已读不回"]).sum()))
    k4.metric("约面 / Offer", int(df["status"].isin(["约面", "Offer"]).sum()))

    edited_df = st.data_editor(
        df,
        num_rows="dynamic",
        use_container_width=True,
        column_config={
            "status": st.column_config.SelectboxColumn("当前阶段", options=STATUS_OPTIONS, required=True),
            "language": st.column_config.SelectboxColumn("语言", options=["ZH", "EN"]),
        },
    )
    if st.button("💾 保存漏斗表更改至本地 CSV", type="primary"):
        edited_df.to_csv(TRACKER_CSV, index=False, encoding="utf-8")
        st.success("✅ 已保存至 `tracker/applications.csv`！")
