r"""
MicaCV | Local-First Progressive AI Job Copilot Canvas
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
PLATFORM_OPTIONS = [
    "BOSS直聘", "实习僧", "LinkedIn", "JobsDB", "牛客",
    "小红书直推", "公司官网", "内推/邮箱", "Indeed", "猎聘/脉脉", "其他",
]

st.set_page_config(
    page_title="MicaCV — 求职 Agent 画布",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ======================== 纸面点阵画布 + 强制浅色控件 CSS（彻底根治深色缓存） ========================
st.markdown(
    """
<style>
  /* 仅隐藏 Deploy 按钮与页脚，严格保留左上角侧边栏展开/收起按钮并美化 */
  header[data-testid="stHeader"] { background: transparent !important; }
  .stDeployButton, [data-testid="stAppDeployButton"], #MainMenu, footer { display: none !important; }
  button[data-testid="stExpandSidebarButton"],
  div[data-testid="collapsedControl"] button {
    visibility: visible !important;
    background-color: #FFFFFF !important;
    color: #18181B !important;
    border: 1px solid #DCDCD6 !important;
    border-radius: 8px !important;
    box-shadow: 0 1px 3px rgba(24, 24, 27, 0.08) !important;
  }

  .stApp {
    background-color: #F6F6F3;
    background-image: radial-gradient(#DFDFD8 1px, transparent 1px);
    background-size: 20px 20px;
    color: #18181B !important;
    font-family: 'Inter', 'Microsoft YaHei', 'PingFang SC', -apple-system, sans-serif;
  }

  .block-container {
    padding-top: 1.4rem !important;
    padding-bottom: 4rem !important;
    max-width: 1180px;
  }

  /* 侧边栏精修：极简工作室质感（柔和暖灰白底 + 精致内边距） */
  section[data-testid="stSidebar"] {
    background-color: #FBFBF9 !important;
    border-right: 1px solid #E7E7E2;
  }
  section[data-testid="stSidebar"] > div:first-child {
    padding-top: 1.2rem;
  }
  section[data-testid="stSidebar"] * {
    color: #27272A;
  }
  /* 侧边栏导航按钮改为无边框极简菜单项 */
  section[data-testid="stSidebar"] .stButton > button[kind="secondary"] {
    background-color: transparent !important;
    border: 1px solid transparent !important;
    color: #52525B !important;
    text-align: left !important;
    justify-content: flex-start !important;
    padding: 0.48rem 0.75rem !important;
    border-radius: 8px !important;
    font-size: 13.5px !important;
    font-weight: 500 !important;
    box-shadow: none !important;
  }
  section[data-testid="stSidebar"] .stButton > button[kind="secondary"]:hover {
    background-color: #F0F0EC !important;
    color: #18181B !important;
  }
  section[data-testid="stSidebar"] .stButton > button[kind="primary"] {
    background-color: #18181B !important;
    border: 1px solid #18181B !important;
    color: #FFFFFF !important;
    text-align: left !important;
    justify-content: flex-start !important;
    padding: 0.48rem 0.75rem !important;
    border-radius: 8px !important;
    font-size: 13.5px !important;
    font-weight: 500 !important;
  }
  .sb-section-label {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.06em;
    color: #8A8A84 !important;
    text-transform: uppercase;
    margin: 14px 0 6px 4px;
  }
  .sb-inset-card {
    background: #F3F3EF;
    border: 1px solid #E6E6E0;
    border-radius: 10px;
    padding: 11px 13px;
    margin-top: 10px;
    font-size: 12px;
    line-height: 1.85;
    color: #52525B !important;
  }
  .sb-brand-row {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 2px;
  }
  .sb-version-pill {
    font-size: 10.5px;
    font-weight: 600;
    color: #52525B !important;
    background: #EFEFEA;
    border: 1px solid #E2E2DC;
    padding: 1px 7px;
    border-radius: 999px;
  }
  .top-mini-nav {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 10px;
  }

  /* 强制覆盖浏览器深色模式残留：所有输入控件统一纯净白底浅灰边框 */
  textarea, input[type="text"], input[type="search"],
  div[data-baseweb="input"] > div,
  div[data-baseweb="textarea"] > div,
  div[data-baseweb="select"] > div,
  section[data-testid="stFileUploaderDropzone"] {
    background-color: #FFFFFF !important;
    color: #18181B !important;
    border-color: #D9D9D3 !important;
    border-radius: 8px !important;
  }
  textarea::placeholder, input::placeholder {
    color: #A1A1AA !important;
  }
  div[data-baseweb="select"] span,
  div[data-baseweb="select"] div,
  section[data-testid="stFileUploaderDropzone"] span,
  section[data-testid="stFileUploaderDropzone"] small,
  section[data-testid="stFileUploaderDropzone"] p,
  section[data-testid="stFileUploaderDropzone"] button {
    color: #27272A !important;
  }
  section[data-testid="stFileUploaderDropzone"] button {
    background-color: #F4F4F1 !important;
    border: 1px solid #D9D9D3 !important;
  }
  ul[role="listbox"], ul[role="listbox"] li {
    background-color: #FFFFFF !important;
    color: #18181B !important;
  }

  /* 画布节点卡片 */
  div[data-testid="stVerticalBlockBorderWrapper"] {
    background-color: #FFFFFF !important;
    border: 1px solid #E5E5DF !important;
    border-radius: 12px !important;
    box-shadow: 0 2px 6px rgba(24, 24, 27, 0.03);
  }

  /* 节点之间的画布连接线 */
  .flow-connector {
    display: flex;
    flex-direction: column;
    align-items: center;
    margin: 4px 0 6px 0;
    user-select: none;
  }
  .flow-line {
    width: 1.5px;
    height: 22px;
    background: #D4D4CE;
  }
  .flow-node-badge {
    font-size: 11px;
    color: #71717A;
    background: #F6F6F3;
    border: 1px solid #E4E4DE;
    padding: 1px 10px;
    border-radius: 999px;
  }

  /* 顶部动态进度条（只展示已到达阶段） */
  .progress-rail {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 18px;
    font-size: 12.5px;
  }
  .rail-chip {
    padding: 4px 12px;
    border-radius: 999px;
    background: #FFFFFF;
    border: 1px solid #E4E4DE;
    color: #52525B;
    font-weight: 500;
  }
  .rail-chip-done {
    background: #ECFDF5;
    border-color: #A7F3D0;
    color: #065F46;
  }
  .rail-chip-active {
    background: #18181B;
    border-color: #18181B;
    color: #FFFFFF;
  }
  .rail-sep { color: #C4C4BC; font-size: 13px; }

  /* 按钮样式 */
  .stButton > button[kind="primary"] {
    background-color: #18181B !important;
    color: #FFFFFF !important;
    border: 1px solid #18181B !important;
    border-radius: 8px !important;
    font-weight: 500;
  }
  .stButton > button[kind="primary"]:hover {
    background-color: #2E2E32 !important;
  }
  .stButton > button[kind="secondary"] {
    background-color: #FFFFFF !important;
    color: #27272A !important;
    border: 1px solid #D4D4CE !important;
    border-radius: 8px !important;
    font-weight: 500;
  }
  .stButton > button[kind="secondary"]:hover {
    border-color: #18181B !important;
    color: #18181B !important;
  }

  code {
    background-color: #EFEFEA !important;
    color: #27272A !important;
    padding: 2px 6px !important;
    border-radius: 5px !important;
    font-size: 12px !important;
  }

  .pill {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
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

  .node-kicker {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.06em;
    color: #71717A;
    text-transform: uppercase;
    margin-bottom: 2px;
  }
  .node-title {
    font-size: 17px;
    font-weight: 650;
    color: #18181B;
    margin-bottom: 8px;
  }
  .brand-title { font-size: 20px; font-weight: 700; letter-spacing: -0.02em; color: #18181B; }
  .brand-sub { font-size: 12px; color: #71717A; margin-bottom: 14px; }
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


def _flow_connector(label: str):
    st.markdown(
        f'<div class="flow-connector">'
        f'<div class="flow-line"></div>'
        f'<div class="flow-node-badge">{label}</div>'
        f'<div class="flow-line" style="height:14px;"></div>'
        f'</div>',
        unsafe_allow_html=True,
    )


def _init_state():
    defaults = {
        # 左侧主视图切换：agent（高频主场） | vault（低频事实库管理） | tracker（投递漏斗）
        "view_mode": "agent",
        # Agent 流阶段状态机：
        #   0 = idle (仅显示 JD 输入启动卡)
        #   1 = awaiting_hitl (Agent 已自动完成情报+选品+采访题，停在唯一人工确认节点)
        #   2 = completed (Agent 已自动完成回写+零幻觉重构+反幻觉校验+跨模型毒舌评审，全部历史节点可回溯，进入终审与A4导出)
        "flow_stage": 0,
        "job_id": f"job_{datetime.now().strftime('%m%d_%H%M')}",
        "platform": "BOSS直聘",
        "target_lang": "ZH",
        "jd_text": "",
        "user_focus": "",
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
        "gen_model": "deepseek",
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _reset_agent_flow():
    for k in [
        "jd_text", "user_focus", "jd_profile", "intel_result",
        "selection_result", "selected_ids", "gap_questions",
        "tailor_result", "edited_resume_md", "critique_result",
        "ab_result", "pdf_result",
    ]:
        st.session_state[k] = [] if k in {"selected_ids", "gap_questions"} else ("" if k in {"jd_text", "user_focus", "edited_resume_md"} else ({} if k == "jd_profile" else None))
    st.session_state["flow_stage"] = 0
    st.session_state["job_id"] = f"job_{datetime.now().strftime('%m%d_%H%M')}"


_init_state()

# ======================== 侧边栏：极简工作室导航（Linear / Notion 质感） ========================
with st.sidebar:
    st.markdown(
        '<div class="sb-brand-row">'
        '<span class="brand-title">MicaCV</span>'
        '<span class="sb-version-pill">v1.1 · LOCAL</span>'
        '</div>'
        '<div class="brand-sub">本地优先 · 零幻觉求职工作台</div>',
        unsafe_allow_html=True,
    )

    st.markdown('<div class="sb-section-label">工作区</div>', unsafe_allow_html=True)
    if st.button(
        "◦  任务画布（贴 JD 执行）",
        type="primary" if st.session_state["view_mode"] == "agent" else "secondary",
        width="stretch",
    ):
        st.session_state["view_mode"] = "agent"
        st.rerun()

    # 先解析事实库路径，方便下方展示准确卡片数
    st.markdown('<div class="sb-section-label">本地事实库</div>', unsafe_allow_html=True)
    vault_mode = st.selectbox(
        "事实库来源",
        ["我的私人库 (personal)", "示例演示库 (sample)", "自定义目录 (Obsidian)"],
        index=0,
        label_visibility="collapsed",
    )
    if vault_mode.startswith("我的私人库"):
        vault_dir = ROOT_DIR / "vault" / "personal"
        out_dir = ROOT_DIR / "outputs" / "personal"
    elif vault_mode.startswith("示例演示库"):
        vault_dir = ROOT_DIR / "vault" / "sample"
        out_dir = ROOT_DIR / "outputs"
    else:
        custom_path = st.text_input("本地目录路径", value=r"D:\obsidian warehouse")
        vault_dir = Path(custom_path)
        out_dir = ROOT_DIR / "outputs" / "personal"

    vault_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    cards = load_vault_cards(vault_dir)
    tracker_cnt = len(pd.read_csv(TRACKER_CSV)) if TRACKER_CSV.exists() else 0

    if st.button(
        f"◦  事实库管理（{len(cards)} 张）",
        type="primary" if st.session_state["view_mode"] == "vault" else "secondary",
        width="stretch",
    ):
        st.session_state["view_mode"] = "vault"
        st.rerun()

    if st.button(
        f"◦  投递漏斗表（{tracker_cnt} 条）",
        type="primary" if st.session_state["view_mode"] == "tracker" else "secondary",
        width="stretch",
    ):
        st.session_state["view_mode"] = "tracker"
        st.rerun()

    if st.session_state["view_mode"] == "agent" and st.session_state["flow_stage"] > 0:
        st.markdown("<div style='height:6px;'></div>", unsafe_allow_html=True)
        if st.button("＋  开启新岗位任务", type="secondary", width="stretch"):
            _reset_agent_flow()
            st.rerun()

    ds_ok = bool(_get_api_key("DEEPSEEK_API_KEY"))
    gem_ok = bool(_get_api_key("GEMINI_API_KEY"))
    st.markdown(
        f'<div class="sb-inset-card">'
        f'<div style="font-weight:600;color:#27272A;margin-bottom:3px;">运行环境</div>'
        f'<span class="{"dot-ok" if ds_ok else "dot-off"}">●</span> DeepSeek {"已就绪" if ds_ok else "未配置"}<br/>'
        f'<span class="{"dot-ok" if gem_ok else "dot-off"}">●</span> Gemini {"已就绪" if gem_ok else "未配置"}<br/>'
        f'<span class="dot-ok">●</span> 隐私隔离：personal/ 仅留本地'
        f'</div>',
        unsafe_allow_html=True,
    )


# ======================== 主画布顶部极简切换栏（即使收起侧边栏也能随时切视图） ========================
tn1, tn2, tn3, tn4 = st.columns([4.2, 1.15, 1.25, 1.25])
tn1.markdown(
    f'<div style="font-size:12.5px;color:#71717A;padding-top:6px;">'
    f'<strong style="color:#18181B;">MicaCV</strong> &nbsp;/&nbsp; '
    f'{"任务画布" if st.session_state["view_mode"]=="agent" else ("事实库管理" if st.session_state["view_mode"]=="vault" else "投递漏斗")} '
    f'&nbsp;·&nbsp; 当前库 <code>{vault_dir.name}</code>（{len(cards)} 张）'
    f'</div>',
    unsafe_allow_html=True,
)
if tn2.button("任务画布", type="primary" if st.session_state["view_mode"] == "agent" else "secondary", key="top_agent", width="stretch"):
    st.session_state["view_mode"] = "agent"
    st.rerun()
if tn3.button(f"事实库 ({len(cards)})", type="primary" if st.session_state["view_mode"] == "vault" else "secondary", key="top_vault", width="stretch"):
    st.session_state["view_mode"] = "vault"
    st.rerun()
if tn4.button(f"漏斗 ({tracker_cnt})", type="primary" if st.session_state["view_mode"] == "tracker" else "secondary", key="top_tracker", width="stretch"):
    st.session_state["view_mode"] = "tracker"
    st.rerun()
st.markdown("<div style='height:6px;'></div>", unsafe_allow_html=True)


# ======================== 视图 A：主任务画布（渐进式自主 Agent 流） ========================
if st.session_state["view_mode"] == "agent":

    # 若当前事实库为空，首屏给出轻量冷启动引导，避免空跑
    if not cards:
        with st.container(border=True):
            st.markdown('<div class="node-kicker">SETUP REQUIRED</div>', unsafe_allow_html=True)
            st.markdown('<div class="node-title">先初始化你的本地事实库（只需一次）</div>', unsafe_allow_html=True)
            st.caption("当前所选事实库还没有经历卡片。导入一次旧简历后，以后每次打开都会直接进入贴 JD 任务画布。")
            if st.button("前往导入旧简历 →", type="primary"):
                st.session_state["view_mode"] = "vault"
                st.rerun()
        st.stop()

    stage = st.session_state["flow_stage"]

    # 顶部动态进度轨：严格只呈现「已发生 + 当前所在」节点，绝不剧透未开始步骤！
    rail_html = '<div class="progress-rail">'
    if stage == 0:
        rail_html += '<span class="rail-chip rail-chip-active">01 输入目标 JD</span>'
    elif stage == 1:
        rail_html += (
            '<span class="rail-chip rail-chip-done">● 01 情报尽调完成</span>'
            '<span class="rail-sep">→</span>'
            '<span class="rail-chip rail-chip-active">02 人工确认选品与补充事实（暂停等待）</span>'
        )
    else:
        rail_html += (
            '<span class="rail-chip rail-chip-done">● 01 情报尽调</span>'
            '<span class="rail-sep">→</span>'
            '<span class="rail-chip rail-chip-done">● 02 选品与补充</span>'
            '<span class="rail-sep">→</span>'
            '<span class="rail-chip rail-chip-done">● 03 零幻觉定制</span>'
            '<span class="rail-sep">→</span>'
            '<span class="rail-chip rail-chip-done">● 04 跨模型毒舌评审</span>'
            '<span class="rail-sep">→</span>'
            '<span class="rail-chip rail-chip-active">05 终审与导出 A4 PDF（全流程可回溯）</span>'
        )
    rail_html += '</div>'
    st.markdown(rail_html, unsafe_allow_html=True)

    # ---------- STAGE 0：极简启动卡（仅当尚未启动时居中展示；启动后自动收纳进回溯区） ----------
    if stage == 0:
        with st.container(border=True):
            st.markdown('<div class="node-kicker">START · AUTONOMOUS PIPELINE</div>', unsafe_allow_html=True)
            st.markdown('<div class="node-title">粘贴目标岗位 JD，启动 MicaCV Agent</div>', unsafe_allow_html=True)
            st.caption(
                f"已就绪本地事实库（{len(cards)} 张卡片）。点击启动后，Agent 将自动完成「JD 定岗 → 三层情报尽调 → 防误选分层筛选 → 生成缺口采访」，仅在需要你拍板时暂停一次。"
            )

            c1, c2, c3 = st.columns([1.1, 1, 0.8])
            st.session_state["job_id"] = c1.text_input("任务 ID", value=st.session_state["job_id"])
            cur_plat = st.session_state["platform"]
            plat_idx = PLATFORM_OPTIONS.index(cur_plat) if cur_plat in PLATFORM_OPTIONS else PLATFORM_OPTIONS.index("其他")
            picked_plat = c2.selectbox("岗位平台", PLATFORM_OPTIONS, index=plat_idx)
            if picked_plat == "其他":
                custom_plat = c2.text_input("填写其他渠道名称", value="" if cur_plat in PLATFORM_OPTIONS else cur_plat, placeholder="如：HKU Career / 公众号 / 微信群")
                st.session_state["platform"] = custom_plat.strip() or "其他"
            else:
                st.session_state["platform"] = picked_plat
            st.session_state["target_lang"] = c3.selectbox("目标简历语言", ["ZH", "EN"], index=0)

            jd_val = st.text_area(
                "目标岗位 JD（中 / 英文均可）",
                value=st.session_state["jd_text"],
                height=190,
                placeholder="把来自 BOSS直聘 / 实习僧 / LinkedIn / JobsDB 的 JD 原文粘贴在这里...",
            )
            st.session_state["jd_text"] = jd_val

            f_col, btn_col = st.columns([3, 1.3])
            st.session_state["user_focus"] = f_col.text_input(
                "额外调研重点（可选）",
                value=st.session_state["user_focus"],
                placeholder="例如：转正率、是否偏落地、所在业务线近况...",
            )
            btn_col.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
            start_btn = btn_col.button("启动 Agent →", type="primary", width="stretch")

            if start_btn:
                if not jd_val.strip():
                    st.warning("请先粘贴目标岗位 JD。")
                else:
                    # Agent 自主连跑 Phase 1：三层情报尽调 -> 分层选品 -> 生成主动采访问题
                    with st.status("Agent 正在自主执行前半段流水线...", expanded=True) as status:
                        st.write("01 · 正在解析 JD 并联网调研 L1 公司文化 / L2 业务线 / L3 具体项目线索...")
                        intel_res = run_company_research(
                            jd_text=jd_val,
                            user_focus=st.session_state["user_focus"],
                            planner_provider="gemini-lite",
                            synthesizer_provider="deepseek",
                        )
                        st.session_state["intel_result"] = intel_res
                        st.session_state["jd_profile"] = intel_res["plan"]
                        intel_path = out_dir / f"{st.session_state['job_id']}_intel.md"
                        intel_path.write_text(intel_res["report_md"], encoding="utf-8")

                        st.write(f"02 · 自动定岗完成（`{intel_res['plan'].get('role_key')}` × `{intel_res['plan'].get('domain_focus')}`），正在对 {len(cards)} 张本地卡片做防误选分层评分...")
                        sel_res, _ = score_and_tier_experiences(
                            cards=cards,
                            jd_text=jd_val,
                            intel_summary=intel_res["report_md"],
                            role_title=intel_res["plan"].get("role_title", ""),
                            provider="gemini-lite",
                        )
                        st.session_state["selection_result"] = sel_res
                        st.session_state["selected_ids"] = [c["id"] for c in sel_res["candidates"] if c["selected"]]

                        st.write("03 · 正在对照三支柱 Profile 识别事实缺口，生成针对性采访问题...")
                        cmap = {c["meta"]["id"]: c for c in cards}
                        init_cards = [cmap[cid] for cid in st.session_state["selected_ids"] if cid in cmap]
                        if not init_cards:
                            init_cards = [c for c in cards if c["meta"].get("category") != "education"][:2]
                        qs, _ = generate_gap_questions(
                            selected_cards=init_cards,
                            jd_text=jd_val,
                            jd_profile=intel_res["plan"],
                            intel_summary=intel_res["report_md"],
                            provider="deepseek",
                        )
                        st.session_state["gap_questions"] = qs

                        _upsert_tracker(st.session_state["job_id"], {
                            "company": intel_res["plan"].get("company", ""),
                            "role": intel_res["plan"].get("role_title", ""),
                            "platform": st.session_state["platform"],
                            "location": intel_res["plan"].get("location", ""),
                            "language": st.session_state["target_lang"],
                            "status": "已调研(待选经历)",
                            "funnel_notes": "Agent 已自动完成情报与初筛，等待人工确认",
                        })
                        status.update(label="前半段执行完成，已暂停等待你做关键确认", state="complete")

                    st.session_state["flow_stage"] = 1
                    st.rerun()

    # ---------- STAGE >= 1：节点 01（已完成情报，可折叠回溯） + 节点 02（HITL 确认点） ----------
    if stage >= 1:
        ir = st.session_state["intel_result"]
        prof = st.session_state["jd_profile"] or {}

        # 已完成节点 01：完成态默认清爽折叠（Stage 2 时更紧凑，随时点开回溯）
        with st.container(border=True):
            c_h1, c_h2 = st.columns([3, 1.5])
            c_h1.markdown(
                f'<div class="node-kicker">NODE 01 · COMPLETED</div>'
                f'<div class="node-title">三层情报尽调 · {prof.get("company", "")} {prof.get("role_title", "")}</div>',
                unsafe_allow_html=True,
            )
            c_h2.markdown(
                f'<div style="text-align:right;font-size:12px;color:#52525B;padding-top:8px;">'
                f'职能 <code>{prof.get("role_key", "general")}</code> · 语境 <code>{prof.get("domain_focus", "-")}</code> · '
                f'${ir["routing_stats"]["total_cost_usd"]}'
                f'</div>',
                unsafe_allow_html=True,
            )
            with st.expander("展开查看完整 L1 / L2 / L3 情报简报与面试反问弹药", expanded=(stage == 1)):
                st.markdown(ir["report_md"])

        _flow_connector("情报已自动注入选品与缺口识别")

        # 节点 02：Stage 1 时作为当前核心暂停交互点展开；Stage 2 跑完后自动收为可回溯折叠块
        if stage == 1:
            with st.container(border=True):
                st.markdown('<div class="node-kicker">NODE 02 · HUMAN CHECKPOINT（唯一暂停确认点）</div>', unsafe_allow_html=True)
                st.markdown('<div class="node-title">确认入选经历与真实补充，交还 Agent 完成后续全流程</div>', unsafe_allow_html=True)
                st.caption("确认后，Agent 将自动执行：回写本地事实库 → 双轴范式零幻觉定制 → 确定性反幻觉核验 → 跨模型毒舌评审 → 生成 A4 预览。")

                col_sel, col_gap = st.columns([1.25, 1], gap="large")
                with col_sel:
                    st.markdown("**1. 经历分层建议**（默认软上限各 ≤4 段，最终决定权归你）")
                    sel = st.session_state["selection_result"]
                    new_selected = []
                    for item in sel["candidates"]:
                        c_chk, c_body, c_btn = st.columns([0.35, 3.7, 1.05])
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
                            tag = prof.get("role_title") or "目标岗位"
                            nf = list(item["meta"].get("not_for") or [])
                            if tag not in nf:
                                nf.append(tag)
                                update_card_frontmatter(item["file_path"], {"not_for": nf})
                            st.toast(f"已记住：{item['title']} 以后跳过「{tag}」")
                        st.markdown("<hr style='margin:7px 0;border:none;border-top:1px solid #F1F1EE;'/>", unsafe_allow_html=True)

                    st.session_state["selected_ids"] = new_selected
                    if len(new_selected) > 4:
                        st.caption(f"温和提示：当前勾选 {len(new_selected)} 段经历，导出时请注意一页纸篇幅。")

                with col_gap:
                    st.markdown("**2. 主动缺口采访**（可选：填完自动沉淀回本地事实库）")
                    answers_payload = []
                    for q in st.session_state["gap_questions"]:
                        st.markdown(f"**{q['qid']}** · {q['question']}")
                        st.caption(f"参考：{q['example_answer']}")
                        ans = st.text_input("你的真实补充（留空即跳过）", key=f"ans_{q['qid']}")
                        answers_payload.append({
                            "qid": q["qid"],
                            "target_card_id": q["target_card_id"],
                            "question": q["question"],
                            "answer": ans,
                        })

                st.divider()
                p_c1, p_c2, p_c3, p_c4 = st.columns([1, 1.3, 1, 1.5])
                role_keys = list(ROLE_RUBRICS.keys())
                d_idx = role_keys.index(prof["role_key"]) if prof.get("role_key") in role_keys else 0
                role_key = p_c1.selectbox("职能骨架", role_keys, index=d_idx)
                domain_focus = p_c2.text_input("垂直行业语境", value=prof.get("domain_focus", ""))
                lang = st.session_state["target_lang"]
                gen_model = p_c3.selectbox("重构模型", ["deepseek", "deepseek-reasoner", "gemini"], index=0 if lang == "ZH" else 2)
                st.session_state["gen_model"] = gen_model

                p_c4.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                if p_c4.button("确认并让 Agent 自动完成后续流程 →", type="primary", width="stretch"):
                    if not st.session_state["selected_ids"]:
                        st.warning("请至少勾选 1 段经历再继续。")
                    else:
                        with st.status("Agent 正在自动执行后半段全流程...", expanded=True) as status:
                            # 1. 回写采访补充
                            updated = apply_gap_answers_to_vault(answers_payload, cards, vault_dir)
                            if updated:
                                st.write(f"已将真实补充自动回写进 {len(updated)} 张本地事实库卡片。")

                            # 2. 重新读取最新事实库并运行 Step 4 零幻觉定制
                            fresh_cards = load_vault_cards(vault_dir)
                            cmap = {c["meta"]["id"]: c for c in fresh_cards}
                            edu_cards = [c for c in fresh_cards if c["meta"].get("category") == "education"]
                            domain_cards = [c for c in fresh_cards if c["meta"].get("category") == "domain_profile"]
                            chosen = [cmap[cid] for cid in st.session_state["selected_ids"] if cid in cmap] + domain_cards

                            st.write(f"03 · 正在用 `{gen_model}` 生成 {lang} 三支柱 Profile 与零幻觉 Markdown 简历，并执行确定性反幻觉 Diff 校验...")
                            tres = tailor_resume_md(
                                selected_cards=chosen,
                                education_cards=edu_cards,
                                jd_text=st.session_state["jd_text"],
                                intel_summary=ir["report_md"],
                                role_key=role_key,
                                domain_focus=domain_focus,
                                language=lang,
                                provider=gen_model,
                            )
                            st.session_state["tailor_result"] = tres
                            st.session_state["edited_resume_md"] = tres["full_md"]
                            md_path = out_dir / f"{st.session_state['job_id']}_resume_{lang.lower()}.md"
                            md_path.write_text(tres["full_md"], encoding="utf-8")

                            # 3. 自动切换异构模型执行 Step 5 毒舌初诊 + A/B 盲测
                            judge_model = "gemini" if gen_model.startswith("deepseek") else "deepseek"
                            st.write(f"04 · 正在切换异构裁判模型 `{judge_model}` 执行 15 秒 HR 速扫与 Mentor 3 追问预测...")
                            clean_body = clean_resume_md_for_export(tres["full_md"])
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

                            audit = tres["anti_hallucination_audit"]
                            cr = cres["critique"]
                            _upsert_tracker(st.session_state["job_id"], {
                                "language": lang,
                                "status": "简历待确认(MD就绪)",
                                "resume_md_path": str(md_path.relative_to(ROOT_DIR)).replace("\\", "/"),
                                "funnel_notes": f"反幻觉={'PASS' if audit['zero_hallucination_pass'] else 'ALERT'} | HR15s={cr['hr_15s_verdict']}({cr['hr_15s_score_out_of_10']}/10)",
                            })
                            status.update(label="全流程执行完毕，所有步骤已解锁可回溯", state="complete")

                        st.session_state["flow_stage"] = 2
                        st.rerun()
        else:
            # Stage == 2：节点 02 收纳为可回溯历史块，支持点击回到节点 02 重选
            with st.container(border=True):
                r1, r2 = st.columns([4, 1.2])
                r1.markdown(
                    f'<div class="node-kicker">NODE 02 · COMPLETED</div>'
                    f'<div class="node-title">选品与事实补充 · 已入选 {len(st.session_state["selected_ids"])} 段核心经历</div>',
                    unsafe_allow_html=True,
                )
                if r2.button("返回重选经历", width="stretch"):
                    st.session_state["flow_stage"] = 1
                    st.rerun()

    # ---------- STAGE == 2：Agent 全流程跑完 -> 呈现 03/04 终审与毒舌诊断 + 05 实时 A4 导出 ----------
    if stage >= 2 and st.session_state["tailor_result"]:
        tres = st.session_state["tailor_result"]
        audit = tres["anti_hallucination_audit"]
        lang = tres["language"]

        _flow_connector("已自动完成零幻觉重构、Diff 校验与跨模型毒舌评审")

        # 节点 03 & 04：定制终审与跨模型评审
        with st.container(border=True):
            st.markdown('<div class="node-kicker">NODE 03 & 04 · COMPLETED · REVIEW & REFINE</div>', unsafe_allow_html=True)
            st.markdown('<div class="node-title">零幻觉 Markdown 终审与跨模型独立诊断</div>', unsafe_allow_html=True)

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

            col_md, col_ev = st.columns([1.2, 1], gap="large")
            with col_md:
                st.markdown("**Markdown 简历正文**（支持直接微调，右侧与下方 A4 预览实时联动）")
                body_part, notes_part = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                edited_body = st.text_area("简历正文", value=body_part, height=420, label_visibility="collapsed")
                st.session_state["edited_resume_md"] = (
                    f"{edited_body.strip()}\n\n{notes_part}" if notes_part else edited_body.strip()
                )
                if st.button("保存 Markdown 修订", width="stretch"):
                    md_path = out_dir / f"{st.session_state['job_id']}_resume_{lang.lower()}.md"
                    md_path.write_text(st.session_state["edited_resume_md"], encoding="utf-8")
                    st.toast("已保存 Markdown 修订稿。")

            with col_ev:
                t_hr, t_mentor, t_notes = st.tabs(["HR 15秒速扫", "Mentor 3追问", "顾问批注"])
                with t_hr:
                    if st.session_state["critique_result"]:
                        cr = st.session_state["critique_result"]["critique"]
                        st.markdown(f"**初筛结论：`{cr['hr_15s_verdict']}`（{cr['hr_15s_score_out_of_10']}/10）**")
                        st.write(cr["first_impression_15s"])
                        st.markdown("**最需修正的 2 个硬伤**")
                        for d in cr["top_2_dealbreakers"]:
                            st.markdown(f"- **{d['issue']}**  \n  建议：{d['fix']}")
                with t_mentor:
                    if st.session_state["critique_result"]:
                        cr = st.session_state["critique_result"]["critique"]
                        for i, q in enumerate(cr["mentor_3_tough_questions"], 1):
                            st.markdown(f"**{i}. {q['question']}**")
                            st.caption(f"考察意图：{q['why_asked']}")
                        if st.session_state["ab_result"]:
                            ab = st.session_state["ab_result"]
                            st.divider()
                            st.markdown(f"**匿名 A/B 盲测胜方：`{ab['winner'].upper()}`**")
                            st.caption(f"原版 {ab['scores_original']} vs 定制版 {ab['scores_tailored']}")
                with t_notes:
                    _, notes_only = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                    st.markdown(notes_only or "暂无批注。")

        _flow_connector("确认 Markdown 无误后，实时预览并导出 1 页纸 PDF")

        # 节点 05：实时 A4 纸张预览与最终导出 PDF
        with st.container(border=True):
            st.markdown('<div class="node-kicker">NODE 05 · FINAL EXPORT</div>', unsafe_allow_html=True)
            st.markdown(f'<div class="node-title">实时 A4 纸面预览与导出 PDF（{lang}）</div>', unsafe_allow_html=True)

            col_cfg, col_sheet = st.columns([1, 1.6], gap="large")
            photo_bytes = None
            photo_mime = "image/jpeg"
            with col_cfg:
                st.session_state["cand_name"] = st.text_input("姓名", value=st.session_state["cand_name"], placeholder="如：魏远晨")
                st.session_state["cand_contact"] = st.text_input(
                    "联系方式",
                    value=st.session_state["cand_contact"],
                    placeholder="电话 | 邮箱 | GitHub / 作品集链接",
                )
                if lang == "ZH":
                    photo_file = st.file_uploader("证件照（仅中文简历右上角显示）", type=["jpg", "jpeg", "png"])
                    if photo_file is not None:
                        photo_bytes = photo_file.getvalue()
                        photo_mime = photo_file.type or "image/jpeg"
                else:
                    st.caption("英文简历遵循海外/外企 ATS 规范，自动隐藏照片。")

                if st.button("确认无误，导出最终 PDF", type="primary", width="stretch"):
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
                        st.markdown('<div class="status-bar status-pass">导出成功 · <strong>1 页纸</strong> · ATS 文本可选中</div>', unsafe_allow_html=True)
                    else:
                        st.markdown(f'<div class="status-bar status-warn">当前共 <strong>{pr["page_count"]} 页</strong>，建议在上方微调精简 2–3 行后重导。</div>', unsafe_allow_html=True)
                    st.download_button(
                        "下载 PDF 简历",
                        data=Path(pr["pdf_path"]).read_bytes(),
                        file_name=Path(pr["pdf_path"]).name,
                        mime="application/pdf",
                        width="stretch",
                    )

            with col_sheet:
                clean_md = clean_resume_md_for_export(st.session_state["edited_resume_md"])
                preview_html = render_resume_html(
                    clean_md=clean_md,
                    candidate_name=st.session_state["cand_name"] or ("姓名" if lang == "ZH" else "Your Name"),
                    contact_line=st.session_state["cand_contact"] or "Phone | Email | GitHub",
                    lang=lang,
                    photo_bytes=photo_bytes,
                    photo_mime=photo_mime,
                )
                framed_html = preview_html.replace(
                    "<body>",
                    "<body style='background:#EAEAE5;padding:18px;margin:0;'><div style='background:#FFFFFF;max-width:760px;margin:0 auto;padding:30px 36px;box-shadow:0 4px 18px rgba(0,0,0,0.08);border-radius:3px;'>",
                ).replace("</body>", "</div></body>")
                components.html(framed_html, height=740, scrolling=True)


# ======================== 视图 B：低频事实库管理（按需从左侧进入） ========================
elif st.session_state["view_mode"] == "vault":
    st.markdown('<div class="node-kicker">KNOWLEDGE BASE</div>', unsafe_allow_html=True)
    st.markdown('<div class="node-title">本地事实库管理（导入旧简历 / 标记核心经历）</div>', unsafe_allow_html=True)
    st.caption("事实库维护好后即可切回左侧「任务画布」，后续每次投递无需重复上传。")

    col_l, col_r = st.columns([1, 1.35], gap="large")
    with col_l:
        with st.container(border=True):
            st.markdown("**导入或追加旧简历**")
            uploaded = st.file_uploader("上传 PDF / Markdown / TXT", type=["pdf", "md", "txt"])
            pasted = st.text_area("或粘贴简历全文", height=180, placeholder="粘贴现有简历全文...")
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
                    st.warning("请先上传或粘贴简历内容。")
                else:
                    st.session_state["original_resume_text"] = raw_text
                    with st.spinner("正在忠实提取原始事实、技能与指标..."):
                        parsed_cards, stats = parse_resume_to_cards(raw_text, provider=ingest_provider)
                        saved = save_cards_to_vault(parsed_cards, vault_dir)
                    st.success(f"已生成 {len(saved)} 张本地卡片（耗时 {stats['latency_sec']}s · ${stats['cost_usd']}）")
                    st.rerun()

    with col_r:
        with st.container(border=True):
            st.markdown(f"**已沉淀卡片**（`{vault_dir.name}` · 共 {len(cards)} 张）")
            if not cards:
                st.caption("当前为空，请在左侧导入你的旧简历。")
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
                            st.toast("已保存至本地卡片。")


# ======================== 视图 C：全流程投递漏斗表 ========================
elif st.session_state["view_mode"] == "tracker":
    st.markdown('<div class="node-kicker">PIPELINE TRACKER</div>', unsafe_allow_html=True)
    st.markdown('<div class="node-title">全流程投递漏斗追踪</div>', unsafe_allow_html=True)
    st.caption("记录每家岗位状态，区分「已读不回（优化简历）」与「长期未查看（调整投递渠道/时机）」。")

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
