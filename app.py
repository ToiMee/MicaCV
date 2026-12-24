r"""
MicaCV | Local-First AI Job Copilot Workbench
启动方式：双击 launch_micacv.bat 或运行 streamlit run app.py
"""

import csv
from datetime import datetime
from pathlib import Path
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
import yaml

from src.evaluator import critique_resume, pairwise_ab_eval
from src.ingest import load_resume_text, parse_resume_to_cards, save_cards_to_vault
from src.interviewer import (
    apply_gap_answers_to_vault,
    auto_classify_jd,
    generate_gap_questions,
)
from src.llm_client import _get_api_key
from src.pdf_exporter import clean_resume_md_for_export, export_resume_pdf, render_resume_html
from src.research import run_company_research
from src.rubrics import ROLE_RUBRICS
from src.selector import load_vault_cards, score_and_tier_experiences, update_card_frontmatter
from src.tailor import _split_resume_and_advisor_notes, tailor_resume_md

ROOT_DIR = Path(__file__).resolve().parent
TRACKER_CSV = ROOT_DIR / "tracker" / "applications.csv"
STATUS_OPTIONS = [
    "待调研", "已调研(待选经历)", "已选经历(待重构MD)",
    "简历待确认(MD就绪)", "待投递(PDF就绪)", "已投递",
    "已读不回", "约面", "Offer", "已结束",
]

STEPS = [
    ("vault", "01", "事实库"),
    ("intel", "02", "情报尽调"),
    ("select", "03", "选品与采访"),
    ("tailor", "04", "定制与评审"),
    ("export", "05", "预览与导出"),
    ("tracker", "06", "投递漏斗"),
]

st.set_page_config(
    page_title="MicaCV — 求职工作台",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ======================== 克制纸面美学 CSS（去 AI 味 + 画布节点流） ========================
st.markdown(
    """
<style>
  /* 隐藏 Streamlit 顶部彩色装饰条、Deploy 按钮与冗余页脚 */
  header[data-testid="stHeader"] { background: transparent; height: 2.2rem; }
  div[data-testid="stToolbar"], .stDeployButton, #MainMenu, footer { visibility: hidden; }

  /* 暖纸白画布底色 + 点阵画布纹理 */
  .stApp {
    background-color: #F6F6F3;
    background-image: radial-gradient(#DFDFD8 1px, transparent 1px);
    background-size: 20px 20px;
    color: #18181B;
    font-family: 'Inter', 'Microsoft YaHei', 'PingFang SC', -apple-system, sans-serif;
  }

  /* 强制侧边栏及行内 code 标签清晰可读（防深色主题残留） */
  section[data-testid="stSidebar"] {
    background-color: #FFFFFF;
    border-right: 1px solid #E6E6E1;
    color: #18181B !important;
  }
  section[data-testid="stSidebar"] p,
  section[data-testid="stSidebar"] label,
  section[data-testid="stSidebar"] span,
  section[data-testid="stSidebar"] div {
    color: #27272A;
  }
  code {
    background-color: #EFEFEA !important;
    color: #27272A !important;
    padding: 2px 6px !important;
    border-radius: 5px !important;
    font-size: 12px !important;
  }

  /* 收紧主内容区顶部留白 */
  .block-container {
    padding-top: 1.6rem !important;
    padding-bottom: 3rem !important;
    max-width: 1320px;
  }

  section[data-testid="stSidebar"] .block-container {
    padding-top: 1.4rem !important;
  }

  /* 卡片容器统一样式 */
  div[data-testid="stVerticalBlockBorderWrapper"] {
    background-color: #FFFFFF;
    border: 1px solid #E6E6E1 !important;
    border-radius: 12px !important;
    box-shadow: 0 1px 2px rgba(24, 24, 27, 0.03);
  }

  /* 顶部流程画布节点按钮风格 */
  .flow-arrow {
    text-align: center;
    color: #A1A1AA;
    font-size: 16px;
    padding-top: 16px;
    user-select: none;
  }
  .flow-sub {
    font-size: 11.5px;
    color: #71717A;
    text-align: center;
    margin-top: -8px;
    margin-bottom: 4px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .flow-sub-done {
    color: #0F766E;
    font-weight: 500;
  }

  /* 按钮克制炭黑主色 */
  .stButton > button[kind="primary"] {
    background-color: #18181B !important;
    color: #FFFFFF !important;
    border: 1px solid #18181B !important;
    border-radius: 8px !important;
    font-weight: 500;
    transition: all 0.15s ease;
  }
  .stButton > button[kind="primary"]:hover {
    background-color: #27272A !important;
    border-color: #27272A !important;
  }
  .stButton > button[kind="secondary"] {
    background-color: #FFFFFF !important;
    color: #27272A !important;
    border: 1px solid #D4D4D0 !important;
    border-radius: 8px !important;
    font-weight: 500;
  }
  .stButton > button[kind="secondary"]:hover {
    border-color: #18181B !important;
    color: #18181B !important;
  }

  /* 极简徽章与状态点 */
  .pill {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11.5px;
    font-weight: 500;
    margin-right: 6px;
    border: 1px solid transparent;
  }
  .pill-strong { background: #ECFDF5; color: #065F46; border-color: #A7F3D0; }
  .pill-mid    { background: #FFFBEB; color: #92400E; border-color: #FDE68A; }
  .pill-skip   { background: #F4F4F5; color: #52525B; border-color: #E4E4E7; }
  .pill-core   { background: #18181B; color: #FFFFFF; }

  .status-bar {
    padding: 10px 14px;
    border-radius: 8px;
    font-size: 13px;
    margin-bottom: 12px;
    border: 1px solid #E4E4E7;
    background: #FAFAFA;
  }
  .status-pass { background: #F0FDF4; border-color: #BBF7D0; color: #166534; }
  .status-warn { background: #FEF2F2; border-color: #FECACA; color: #991B1B; }

  .brand-title {
    font-size: 20px;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: #18181B;
    margin-bottom: 2px;
  }
  .brand-sub {
    font-size: 12px;
    color: #71717A;
    margin-bottom: 14px;
  }
  .step-heading {
    font-size: 19px;
    font-weight: 650;
    color: #18181B;
    margin: 0 0 2px 0;
  }
  .step-desc {
    font-size: 13px;
    color: #71717A;
    margin-bottom: 14px;
  }
  .dot-ok { color: #0F766E; }
  .dot-off { color: #D4D4D8; }
</style>
""",
    unsafe_allow_html=True,
)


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
        "active_step": "vault",
        "job_id": f"job_{datetime.now().strftime('%m%d_%H%M')}",
        "platform": "BOSS直聘",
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
        "cand_name": "",
        "cand_contact": "",
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


_init_state()

# ======================== 极简侧边栏（只放配置与状态，绝不抢戏） ========================
with st.sidebar:
    st.markdown('<div class="brand-title">MicaCV</div>', unsafe_allow_html=True)
    st.markdown('<div class="brand-sub">本地优先 · 零幻觉求职工作台</div>', unsafe_allow_html=True)

    vault_mode = st.radio(
        "事实库来源",
        ["我的私人库 (vault/personal)", "示例演示库 (vault/sample)", "自定义本地目录 (如 Obsidian)"],
        index=0,
    )
    if vault_mode.startswith("我的私人库"):
        vault_dir = ROOT_DIR / "vault" / "personal"
        out_dir = ROOT_DIR / "outputs" / "personal"
    elif vault_mode.startswith("示例演示库"):
        vault_dir = ROOT_DIR / "vault" / "sample"
        out_dir = ROOT_DIR / "outputs"
    else:
        custom_path = st.text_input("本地 Markdown 文件夹路径", value=r"D:\obsidian warehouse")
        vault_dir = Path(custom_path)
        out_dir = ROOT_DIR / "outputs" / "personal"

    vault_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    cards = load_vault_cards(vault_dir)

    st.divider()
    st.caption("当前任务上下文")
    st.session_state["job_id"] = st.text_input("任务 ID", value=st.session_state["job_id"])
    st.session_state["platform"] = st.selectbox(
        "投递平台",
        ["BOSS直聘", "实习僧", "LinkedIn", "JobsDB", "小红书直推", "公司官网"],
        index=["BOSS直聘", "实习僧", "LinkedIn", "JobsDB", "小红书直推", "公司官网"].index(st.session_state["platform"]),
    )

    st.divider()
    st.caption("模型路由状态")
    ds_ok = bool(_get_api_key("DEEPSEEK_API_KEY"))
    gem_ok = bool(_get_api_key("GEMINI_API_KEY"))
    st.markdown(
        f'<div style="font-size:12.5px;line-height:1.9;">'
        f'<span class="{"dot-ok" if ds_ok else "dot-off"}">●</span> DeepSeek {"已连接" if ds_ok else "未配置"}<br/>'
        f'<span class="{"dot-ok" if gem_ok else "dot-off"}">●</span> Gemini {"已连接" if gem_ok else "未配置"}<br/>'
        f'<span class="dot-ok">●</span> 本地事实库 · {len(cards)} 张卡片'
        f'</div>',
        unsafe_allow_html=True,
    )
    st.caption("隐私保护：personal/ 目录已由 .gitignore 隔离，仅保存在本机。")


# ======================== 顶部交互式流程画布条（Node Flow Rail） ========================
def _step_summary(key: str) -> tuple[str, bool]:
    if key == "vault":
        return (f"已就绪 · {len(cards)} 张", len(cards) > 0)
    if key == "intel":
        if st.session_state["intel_result"]:
            role_k = st.session_state["jd_profile"].get("role_key", "已定岗")
            return (f"已完成 · {role_k}", True)
        return ("粘贴 JD 启动", False)
    if key == "select":
        if st.session_state["selection_result"]:
            return (f"已选 {len(st.session_state['selected_ids'])} 段", True)
        return ("分层筛选与采访", False)
    if key == "tailor":
        if st.session_state["tailor_result"]:
            passed = st.session_state["tailor_result"]["anti_hallucination_audit"]["zero_hallucination_pass"]
            return ("0 幻觉通过" if passed else "待复核提醒", passed)
        return ("MD 重构与评审", False)
    if key == "export":
        if st.session_state["pdf_result"]:
            pg = st.session_state["pdf_result"]["page_count"]
            return (f"{pg} 页 PDF 就绪", pg == 1)
        return ("确认导出 A4", False)
    if key == "tracker":
        cnt = len(pd.read_csv(TRACKER_CSV)) if TRACKER_CSV.exists() else 0
        return (f"共 {cnt} 条记录", cnt > 0)
    return ("", False)


with st.container(border=True):
    # 5 个串联主流程节点 + 分隔符 + 独立漏斗视图
    col_specs = [2, 0.4, 2, 0.4, 2, 0.4, 2, 0.4, 2, 0.5, 1.8]
    cols = st.columns(col_specs)
    node_col_indices = [0, 2, 4, 6, 8, 10]
    arrow_col_indices = [1, 3, 5, 7]

    for idx, (step_key, num, label) in enumerate(STEPS):
        c = cols[node_col_indices[idx]]
        is_active = st.session_state["active_step"] == step_key
        sub_text, is_done = _step_summary(step_key)
        prefix = "● " if is_done and not is_active else ""
        with c:
            if st.button(
                f"{prefix}{num}  {label}",
                key=f"nav_{step_key}",
                type="primary" if is_active else "secondary",
                width="stretch",
            ):
                st.session_state["active_step"] = step_key
                st.rerun()
            sub_cls = "flow-sub flow-sub-done" if is_done else "flow-sub"
            st.markdown(f'<div class="{sub_cls}">{sub_text}</div>', unsafe_allow_html=True)

    for a_idx in arrow_col_indices:
        cols[a_idx].markdown('<div class="flow-arrow">→</div>', unsafe_allow_html=True)
    cols[9].markdown('<div class="flow-arrow" style="color:#E4E4E7;">|</div>', unsafe_allow_html=True)


def _render_step_footer(prev_key: str | None, next_key: str | None, next_label: str = ""):
    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)
    f_l, _, f_r = st.columns([1.2, 4, 1.6])
    if prev_key:
        if f_l.button("← 返回上一步", width="stretch"):
            st.session_state["active_step"] = prev_key
            st.rerun()
    if next_key:
        if f_r.button(f"{next_label} →", type="primary", width="stretch"):
            st.session_state["active_step"] = next_key
            st.rerun()


active = st.session_state["active_step"]

# ======================== NODE 01: 事实库与冷启动导入 ========================
if active == "vault":
    st.markdown('<div class="step-heading">01 · 建立你的本地事实库</div>', unsafe_allow_html=True)
    st.markdown('<div class="step-desc">上传或粘贴旧简历，忠实拆解为独立 Markdown 卡片（严禁编造原文外数据），作为后续零幻觉改写的唯一事实基准。</div>', unsafe_allow_html=True)

    col_l, col_r = st.columns([1, 1.35], gap="large")
    with col_l:
        with st.container(border=True):
            st.markdown("**导入旧简历**")
            uploaded = st.file_uploader("支持 PDF / Markdown / TXT", type=["pdf", "md", "txt"])
            pasted = st.text_area("或直接粘贴简历文本", height=200, placeholder="粘贴现有简历全文...")
            ingest_provider = st.selectbox("解析引擎", ["deepseek", "gemini-lite"], index=0)

            if st.button("拆解为本地原子卡片", type="primary", width="stretch"):
                raw_text = ""
                if uploaded is not None:
                    tmp_path = out_dir / f"_tmp_{uploaded.name}"
                    tmp_path.write_bytes(uploaded.getvalue())
                    raw_text = load_resume_text(tmp_path)
                    tmp_path.unlink(missing_ok=True)
                elif pasted.strip():
                    raw_text = pasted.strip()

                if not raw_text:
                    st.warning("请先上传简历文件或粘贴文本。")
                else:
                    st.session_state["original_resume_text"] = raw_text
                    with st.spinner("正在忠实提取原始事实、技能与指标..."):
                        parsed_cards, stats = parse_resume_to_cards(raw_text, provider=ingest_provider)
                        saved = save_cards_to_vault(parsed_cards, vault_dir)
                    st.success(f"已生成 {len(saved)} 张本地卡片（耗时 {stats['latency_sec']}s · 成本 ${stats['cost_usd']}）")
                    st.rerun()

    with col_r:
        with st.container(border=True):
            st.markdown(f"**当前事实库卡片**（`{vault_dir.name}` · 共 {len(cards)} 张）")
            if not cards:
                st.caption("当前为空。请在左侧导入旧简历，或在左侧边栏切换至「示例演示库」体验。")
            else:
                for c in cards:
                    m = c["meta"]
                    tag_core = " [核心]" if m.get("is_core") else ""
                    with st.expander(f"{m.get('category', '').upper()} · {m.get('title')}{tag_core}"):
                        c1, c2 = st.columns([1, 2])
                        new_core = c1.checkbox("标为核心经历", value=bool(m.get("is_core")), key=f"core_{m['id']}")
                        if new_core != bool(m.get("is_core")):
                            update_card_frontmatter(c["file_path"], {"is_core": new_core})
                            st.rerun()
                        c2.caption(f"已核实技能：{', '.join(m.get('verified_skills', [])) or '无'}")
                        st.caption(
                            f"已核实指标：{', '.join(m.get('verified_metrics', [])) or '暂无'}  ｜  "
                            f"已记跳过：{', '.join(m.get('not_for', [])) or '无'}"
                        )
                        edited_body = st.text_area("原始事实与补充细节", value=c["body"], height=130, key=f"body_{m['id']}")
                        if st.button("保存卡片修改", key=f"save_{m['id']}"):
                            yaml_block = yaml.safe_dump(m, allow_unicode=True, sort_keys=False).strip()
                            Path(c["file_path"]).write_text(f"---\n{yaml_block}\n---\n\n{edited_body.strip()}\n", encoding="utf-8")
                            st.toast("卡片已保存至本地。")

    _render_step_footer(None, "intel", "下一步：情报尽调")


# ======================== NODE 02: 三层情报尽调 ========================
elif active == "intel":
    st.markdown('<div class="step-heading">02 · 目标岗位三层情报尽调</div>', unsafe_allow_html=True)
    st.markdown('<div class="step-desc">输入目标 JD，实时调研 L1 公司文化、L2 业务线近况与 L3 具体项目线索；涉密部分诚实留白并转为面试反问问题。</div>', unsafe_allow_html=True)

    with st.container(border=True):
        jd_input = st.text_area(
            "目标岗位 JD（支持中文 / 英文）",
            value=st.session_state["jd_text"],
            height=165,
            placeholder="粘贴来自 BOSS直聘 / 实习僧 / LinkedIn / JobsDB 的完整岗位描述...",
        )
        st.session_state["jd_text"] = jd_input

        c_f, c_btn = st.columns([3, 1.2])
        user_focus = c_f.text_input("补充关注方向（可选）", placeholder="例如：转正机会、团队氛围、是否偏落地...")
        run_intel = c_btn.button("开始三层情报尽调", type="primary", width="stretch")

        if run_intel:
            if not jd_input.strip():
                st.warning("请先粘贴岗位 JD。")
            else:
                with st.spinner("正在解析 JD 并联网核验三层公开情报（约 20–30 秒）..."):
                    res = run_company_research(
                        jd_text=jd_input,
                        user_focus=user_focus,
                        planner_provider="gemini-lite",
                        synthesizer_provider="deepseek",
                    )
                st.session_state["intel_result"] = res
                st.session_state["jd_profile"] = res["plan"]
                intel_path = out_dir / f"{st.session_state['job_id']}_intel.md"
                intel_path.write_text(res["report_md"], encoding="utf-8")
                _upsert_tracker(st.session_state["job_id"], {
                    "company": res["plan"].get("company", ""),
                    "role": res["plan"].get("role_title", ""),
                    "platform": st.session_state["platform"],
                    "location": res["plan"].get("location", ""),
                    "language": res["plan"].get("language", "ZH"),
                    "status": "已调研(待选经历)",
                    "funnel_notes": "已完成 L1/L2/L3 情报尽调",
                })
                st.rerun()

    if st.session_state["intel_result"]:
        ir = st.session_state["intel_result"]
        st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
        with st.container(border=True):
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("自动识别职能", ir["plan"].get("role_key", "general"))
            m2.metric("垂直行业语境", ir["plan"].get("domain_focus", "-"))
            m3.metric("L3 涉密披露", "已诚实披露" if ir["audit"]["has_l3_honest_disclosure"] else "待核对")
            m4.metric("本次路由成本", f"${ir['routing_stats']['total_cost_usd']}")
            st.divider()
            st.markdown(ir["report_md"])

    _render_step_footer("vault", "select", "下一步：选品与采访")


# ======================== NODE 03: 防误选筛选与主动缺口采访 ========================
elif active == "select":
    st.markdown('<div class="step-heading">03 · 经历分层筛选与主动缺口采访</div>', unsafe_allow_html=True)
    st.markdown('<div class="step-desc">拒绝黑盒一刀切：左侧由你最终决定入选经历与顺序，右侧针对缺失的真实指标与行业深度习惯做补充并自动回写事实库。</div>', unsafe_allow_html=True)

    if not st.session_state["jd_text"].strip():
        st.info("请先在「02 情报尽调」粘贴目标岗位 JD。")
    elif not cards:
        st.warning("当前事实库为空，请先在「01 事实库」导入简历或切换示例库。")
    else:
        if st.button("运行防误选分层推荐 · 生成缺口采访问题", type="primary"):
            with st.spinner("正在执行自动定岗、经历分层评分与缺口识别..."):
                if not st.session_state["jd_profile"]:
                    prof, _ = auto_classify_jd(st.session_state["jd_text"], provider="gemini-lite")
                    st.session_state["jd_profile"] = prof
                prof = st.session_state["jd_profile"]
                intel_md = st.session_state["intel_result"]["report_md"] if st.session_state["intel_result"] else ""
                sel, _ = score_and_tier_experiences(
                    cards=cards,
                    jd_text=st.session_state["jd_text"],
                    intel_summary=intel_md,
                    role_title=prof.get("role_title", ""),
                    provider="gemini-lite",
                )
                st.session_state["selection_result"] = sel
                st.session_state["selected_ids"] = [c["id"] for c in sel["candidates"] if c["selected"]]

                cmap = {c["meta"]["id"]: c for c in cards}
                init_cards = [cmap[cid] for cid in st.session_state["selected_ids"] if cid in cmap]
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
            st.rerun()

        col_sel, col_gap = st.columns([1.25, 1], gap="large")
        with col_sel:
            with st.container(border=True):
                st.markdown("**经历分层看板**（默认软上限各 ≤4 段，最终决定权归你）")
                if not st.session_state["selection_result"]:
                    st.caption("点击上方按钮，查看每条经历的推荐层级与排序理由。")
                else:
                    sel = st.session_state["selection_result"]
                    new_selected = []
                    for item in sel["candidates"]:
                        c_chk, c_body, c_btn = st.columns([0.35, 3.6, 1.1])
                        checked = c_chk.checkbox(
                            "选",
                            value=(item["id"] in st.session_state["selected_ids"]),
                            key=f"sel_{item['id']}",
                            label_visibility="collapsed",
                        )
                        if checked:
                            new_selected.append(item["id"])

                        tier_pill = {
                            "strong": '<span class="pill pill-strong">强推荐</span>',
                            "borderline": '<span class="pill pill-mid">备选</span>',
                            "skip": '<span class="pill pill-skip">建议跳过</span>',
                        }.get(item["tier"], "")
                        core_pill = '<span class="pill pill-core">核心</span>' if item["is_core"] else ""

                        c_body.markdown(
                            f"{tier_pill}{core_pill} **{item['title']}** "
                            f"<span style='color:#71717A;font-size:12px;'>({int(item['relevance_score'])}/10 · {item['category']})</span><br/>"
                            f"<span style='color:#52525B;font-size:12.5px;'>{item['reason']}</span>",
                            unsafe_allow_html=True,
                        )
                        if c_btn.button("此类岗跳过", key=f"skip_{item['id']}", width="stretch"):
                            tag = st.session_state["jd_profile"].get("role_title") or "目标岗位"
                            nf = list(item["meta"].get("not_for") or [])
                            if tag not in nf:
                                nf.append(tag)
                                update_card_frontmatter(item["file_path"], {"not_for": nf})
                            st.toast(f"已记住：{item['title']} 以后跳过「{tag}」")
                        st.markdown("<hr style='margin:8px 0;border:none;border-top:1px solid #F1F1EE;'/>", unsafe_allow_html=True)

                    st.session_state["selected_ids"] = new_selected
                    if len(new_selected) > 4:
                        st.caption(f"温和提示：当前已选 {len(new_selected)} 段经历，导出 PDF 时注意一页纸篇幅。")

        with col_gap:
            with st.container(border=True):
                st.markdown("**主动缺口采访**（填完自动回写本地事实库）")
                if not st.session_state["gap_questions"]:
                    st.caption("系统将对照你的三支柱 Profile（岗位能力 / 行业深度习惯 / AI 实践成果）自动生成 2–3 个高价值补充问题。")
                else:
                    with st.form("gap_form"):
                        payload = []
                        for q in st.session_state["gap_questions"]:
                            st.markdown(f"**{q['qid']}** · {q['question']}")
                            st.caption(f"参考：{q['example_answer']}")
                            ans = st.text_input("填写你的真实补充（没有可留空）", key=f"ans_{q['qid']}")
                            payload.append({
                                "qid": q["qid"],
                                "target_card_id": q["target_card_id"],
                                "question": q["question"],
                                "answer": ans,
                            })
                        if st.form_submit_button("保存并回写本地事实库", type="primary", width="stretch"):
                            updated = apply_gap_answers_to_vault(payload, cards, vault_dir)
                            if updated:
                                st.success(f"已回写至 {len(updated)} 张本地卡片，下一步将自动融入正文。")
                            else:
                                st.info("未填写新内容，将基于现有事实库继续。")

    _render_step_footer("intel", "tailor", "下一步：定制与评审")


# ======================== NODE 04: 零幻觉定制与跨模型毒舌评审 ========================
elif active == "tailor":
    st.markdown('<div class="step-heading">04 · 零幻觉定制重构与跨模型评审</div>', unsafe_allow_html=True)
    st.markdown('<div class="step-desc">按「职能骨架 × 垂直语境」生成三支柱 Profile 与紧凑 Markdown 简历，经确定性 Diff 拦截幻觉后，由异构模型独立评审。</div>', unsafe_allow_html=True)

    if not st.session_state["jd_text"].strip():
        st.info("请先在「02 情报尽调」粘贴目标岗位 JD。")
    else:
        prof = st.session_state["jd_profile"] or {}
        with st.container(border=True):
            c1, c2, c3, c4, c5 = st.columns([1.1, 1.4, 0.7, 1.1, 1.1])
            role_keys = list(ROLE_RUBRICS.keys())
            d_idx = role_keys.index(prof["role_key"]) if prof.get("role_key") in role_keys else 0
            role_key = c1.selectbox("职能骨架", role_keys, index=d_idx)
            domain_focus = c2.text_input("垂直行业语境", value=prof.get("domain_focus", ""))
            lang = c3.selectbox("语言", ["ZH", "EN"], index=0)
            gen_model = c4.selectbox("生成模型", ["deepseek", "deepseek-reasoner", "gemini"], index=0 if lang == "ZH" else 2)
            st.session_state["gen_model"] = gen_model

            c5.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
            if c5.button("生成定制简历", type="primary", width="stretch"):
                fresh_cards = load_vault_cards(vault_dir)
                cmap = {c["meta"]["id"]: c for c in fresh_cards}
                edu_cards = [c for c in fresh_cards if c["meta"].get("category") == "education"]
                domain_cards = [c for c in fresh_cards if c["meta"].get("category") == "domain_profile"]
                sel_ids = st.session_state["selected_ids"]
                chosen = (
                    [cmap[cid] for cid in sel_ids if cid in cmap]
                    if sel_ids
                    else [c for c in fresh_cards if c["meta"].get("category") not in {"education", "domain_profile", "campus"}]
                ) + domain_cards
                intel_md = st.session_state["intel_result"]["report_md"] if st.session_state["intel_result"] else ""

                with st.spinner("正在按双轴范式生成 Markdown 简历并执行确定性反幻觉校验..."):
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
                st.session_state["critique_result"] = None
                st.session_state["ab_result"] = None
                md_path = out_dir / f"{st.session_state['job_id']}_resume_{lang.lower()}.md"
                md_path.write_text(tres["full_md"], encoding="utf-8")
                _upsert_tracker(st.session_state["job_id"], {
                    "language": lang,
                    "status": "简历待确认(MD就绪)",
                    "resume_md_path": str(md_path.relative_to(ROOT_DIR)).replace("\\", "/"),
                })
                st.rerun()

        if st.session_state["tailor_result"]:
            tres = st.session_state["tailor_result"]
            audit = tres["anti_hallucination_audit"]
            if audit["zero_hallucination_pass"]:
                st.markdown(
                    f'<div class="status-bar status-pass"><strong>确定性反幻觉校验通过</strong> · 0 脑补数字 · 0 虚构硬技能 · 模型 {tres["stats"]["model"]} (${tres["stats"]["cost_usd"]})</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<div class="status-bar status-warn"><strong>反幻觉拦截提醒（{audit["hallucination_count"]} 处）</strong> · 疑似脑补数字: {audit["hallucinated_numbers"]} · 疑似虚构技能: {audit["hallucinated_skills"]}</div>',
                    unsafe_allow_html=True,
                )

            col_md, col_eval = st.columns([1.2, 1], gap="large")
            with col_md:
                with st.container(border=True):
                    st.markdown("**Markdown 终审编辑**（确认无误后再进入 05 导出 PDF）")
                    body_part, notes_part = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                    edited_body = st.text_area("简历正文（可直接修改）", value=body_part, height=450, label_visibility="collapsed")
                    st.session_state["edited_resume_md"] = (
                        f"{edited_body.strip()}\n\n{notes_part}" if notes_part else edited_body.strip()
                    )
                    if st.button("保存当前 Markdown 修订", width="stretch"):
                        md_path = out_dir / f"{st.session_state['job_id']}_resume_{tres['language'].lower()}.md"
                        md_path.write_text(st.session_state["edited_resume_md"], encoding="utf-8")
                        st.toast("已保存 Markdown 修订稿。")

            with col_eval:
                with st.container(border=True):
                    judge_model = "gemini" if st.session_state.get("gen_model", "deepseek").startswith("deepseek") else "deepseek"
                    st.markdown(f"**跨模型独立评审**（裁判：`{judge_model}`）")
                    if st.button("运行 15 秒 HR 毒舌初诊 · Mentor 3 追问", type="primary", width="stretch"):
                        clean_body = clean_resume_md_for_export(st.session_state["edited_resume_md"])
                        with st.spinner(f"正在调用异构模型 {judge_model} 审阅简历..."):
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
                        st.rerun()

                    sub_t1, sub_t2, sub_t3 = st.tabs(["HR 15秒速扫", "Mentor 追问与盲测", "顾问批注"])
                    with sub_t1:
                        if not st.session_state["critique_result"]:
                            st.caption("点击上方按钮启动跨厂商毒舌评审，定位最劝退的 2 个硬伤。")
                        else:
                            cr = st.session_state["critique_result"]["critique"]
                            st.markdown(f"**结论：`{cr['hr_15s_verdict']}`（{cr['hr_15s_score_out_of_10']}/10）**")
                            st.write(cr["first_impression_15s"])
                            st.markdown("**最需修正的 2 个硬伤**")
                            for d in cr["top_2_dealbreakers"]:
                                st.markdown(f"- **{d['issue']}**  \n  建议：{d['fix']}")
                    with sub_t2:
                        if not st.session_state["critique_result"]:
                            st.caption("运行评审后，此处将列出业务面试官最可能追问的 3 个深挖题与 A/B 盲测结果。")
                        else:
                            cr = st.session_state["critique_result"]["critique"]
                            for i, q in enumerate(cr["mentor_3_tough_questions"], 1):
                                st.markdown(f"**{i}. {q['question']}**")
                                st.caption(f"考察意图：{q['why_asked']}")
                            if st.session_state["ab_result"]:
                                ab = st.session_state["ab_result"]
                                st.divider()
                                st.markdown(f"**匿名 A/B 盲测胜方：`{ab['winner'].upper()}`**")
                                st.caption(f"原版 {ab['scores_original']} vs 定制版 {ab['scores_tailored']}")
                                st.write(ab["decisive_reason"])
                    with sub_t3:
                        _, notes_only = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                        st.markdown(notes_only or "暂无批注。")

    _render_step_footer("select", "export", "下一步：预览与导出 PDF")


# ======================== NODE 05: A4 实时纸面预览与导出 PDF ========================
elif active == "export":
    st.markdown('<div class="step-heading">05 · A4 纸面实时预览与导出 PDF</div>', unsafe_allow_html=True)
    st.markdown('<div class="step-desc">自动剥离内部批注与溯源标记；中文简历支持右上角证件照，英文简历按海外 ATS 规范强制隐藏照片。</div>', unsafe_allow_html=True)

    if not st.session_state["edited_resume_md"].strip():
        st.info("请先在「04 定制与评审」生成并确认你的 Markdown 简历。")
    else:
        lang = st.session_state["tailor_result"]["language"] if st.session_state["tailor_result"] else "ZH"
        col_cfg, col_sheet = st.columns([1, 1.55], gap="large")

        photo_bytes = None
        photo_mime = "image/jpeg"
        with col_cfg:
            with st.container(border=True):
                st.markdown(f"**抬头与排版设置**（当前版本：`{lang}`）")
                st.session_state["cand_name"] = st.text_input("姓名", value=st.session_state["cand_name"], placeholder="如：魏远晨")
                st.session_state["cand_contact"] = st.text_input(
                    "联系方式",
                    value=st.session_state["cand_contact"],
                    placeholder="电话 | 邮箱 | GitHub / 作品集链接",
                )
                if lang == "ZH":
                    photo_file = st.file_uploader("证件照（仅中文简历右上角显示，本地渲染）", type=["jpg", "jpeg", "png"])
                    if photo_file is not None:
                        photo_bytes = photo_file.getvalue()
                        photo_mime = photo_file.type or "image/jpeg"
                else:
                    st.caption("英文简历遵循海外/外企 ATS 规范，自动不显示照片。")

                if st.button("导出最终 1 页纸 PDF", type="primary", width="stretch"):
                    pdf_path = out_dir / f"{st.session_state['job_id']}_resume_{lang.lower()}.pdf"
                    with st.spinner("正在渲染单栏矢量 PDF 并巡检页数..."):
                        pres = export_resume_pdf(
                            full_md=st.session_state["edited_resume_md"],
                            output_pdf_path=pdf_path,
                            candidate_name=st.session_state["cand_name"],
                            contact_line=st.session_state["cand_contact"],
                            lang=lang,
                            photo_bytes=photo_bytes,
                            photo_mime=photo_mime,
                        )
                    st.session_state["pdf_result"] = pres
                    _upsert_tracker(st.session_state["job_id"], {
                        "status": "待投递(PDF就绪)",
                        "resume_pdf_path": str(pdf_path.relative_to(ROOT_DIR)).replace("\\", "/"),
                    })
                    st.rerun()

                if st.session_state["pdf_result"]:
                    pr = st.session_state["pdf_result"]
                    if pr["fits_one_page"]:
                        st.markdown(
                            f'<div class="status-bar status-pass">导出成功 · 共 <strong>1 页</strong> · ATS 文本可选中</div>',
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(
                            f'<div class="status-bar status-warn">当前共 <strong>{pr["page_count"]} 页</strong>，建议返回 04 精简 2–3 行后重导。</div>',
                            unsafe_allow_html=True,
                        )
                    st.download_button(
                        "下载 PDF 文件",
                        data=Path(pr["pdf_path"]).read_bytes(),
                        file_name=Path(pr["pdf_path"]).name,
                        mime="application/pdf",
                        width="stretch",
                    )

        with col_sheet:
            with st.container(border=True):
                st.caption("实时 A4 纸面排版预览（与最终 PDF 渲染引擎一致）")
                clean_md = clean_resume_md_for_export(st.session_state["edited_resume_md"])
                preview_html = render_resume_html(
                    clean_md=clean_md,
                    candidate_name=st.session_state["cand_name"] or ("姓名占位" if lang == "ZH" else "Your Name"),
                    contact_line=st.session_state["cand_contact"] or "Phone | Email | GitHub",
                    lang=lang,
                    photo_bytes=photo_bytes,
                    photo_mime=photo_mime,
                )
                # 将完整 HTML 注入优雅的 A4 桌面阴影纸张容器预览
                framed_html = preview_html.replace(
                    "<body>",
                    "<body style='background:#EAEAE5;padding:18px;margin:0;'><div style='background:#FFFFFF;max-width:760px;margin:0 auto;padding:30px 36px;box-shadow:0 4px 18px rgba(0,0,0,0.08);border-radius:3px;'>",
                ).replace("</body>", "</div></body>")
                components.html(framed_html, height=760, scrolling=True)

    _render_step_footer("tailor", "tracker", "前往投递漏斗表")


# ======================== NODE 06: 全流程投递漏斗表 ========================
elif active == "tracker":
    st.markdown('<div class="step-heading">06 · 全流程投递漏斗追踪</div>', unsafe_allow_html=True)
    st.markdown('<div class="step-desc">随时记录与归因每一份定制简历的去向：区分「已读不回（改简历）」与「长期未查看（换渠道/投递时机）」。</div>', unsafe_allow_html=True)

    if TRACKER_CSV.exists():
        df = pd.read_csv(TRACKER_CSV, dtype=str).fillna("")
    else:
        df = pd.DataFrame(columns=[
            "job_id", "company", "role", "platform", "location",
            "language", "status", "resume_md_path", "resume_pdf_path",
            "applied_date", "funnel_notes",
        ])

    with st.container(border=True):
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("追踪总岗位", len(df))
        k2.metric("做好待投递", int(df["status"].isin(["简历待确认(MD就绪)", "待投递(PDF就绪)"]).sum()))
        k3.metric("已投递 / 已读不回", int(df["status"].isin(["已投递", "已读不回"]).sum()))
        k4.metric("约面 / Offer", int(df["status"].isin(["约面", "Offer"]).sum()))

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        edited_df = st.data_editor(
            df,
            num_rows="dynamic",
            width="stretch",
            column_config={
                "status": st.column_config.SelectboxColumn("当前阶段", options=STATUS_OPTIONS, required=True),
                "language": st.column_config.SelectboxColumn("语言", options=["ZH", "EN"]),
            },
        )
        if st.button("保存漏斗表修改", type="primary"):
            edited_df.to_csv(TRACKER_CSV, index=False, encoding="utf-8")
            st.success("已同步保存至 tracker/applications.csv。")

    _render_step_footer("export", None)
