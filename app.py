r"""
MicaCV | Local-First Progressive AI Job Copilot Canvas
启动方式：双击 launch_micacv.bat 或运行 streamlit run app.py
"""

import csv
import difflib
import html as html_lib
import io
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
import pandas as pd
from PIL import Image
try:
    from PIL import ImageGrab
except Exception:
    ImageGrab = None
import streamlit as st
import streamlit.components.v1 as components
import yaml

from src.eligibility import evaluate_jd_eligibility_structured
from src.evaluator import critique_resume, pairwise_ab_eval
from src.ingest import load_resume_text, merge_into_existing_card, parse_and_merge_resume_to_vault
from src.interviewer import (
    METRIC_EXTRACT_RE,
    apply_gap_answers_to_vault,
    check_jd_eligibility,
    extract_dated_supplements,
    generate_gap_questions,
    resolve_target_card,
    rollback_dated_supplement,
)
from src.llm_client import _get_api_key, extract_jd_from_images
from src.pdf_exporter import clean_resume_md_for_export, export_resume_pdf, render_resume_html
from src.research import run_company_research
from src.rubrics import ROLE_RUBRICS
from src.selector import load_vault_cards, score_and_tier_experiences, update_card_frontmatter
from src.tailor import (
    _split_resume_and_advisor_notes,
    refine_resume_with_critique,
    tailor_resume_md,
    verify_anti_hallucination,
    verify_resume_integrity,
    verify_semantic_fact_grounding,
)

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
    initial_sidebar_state="collapsed",
)

# ======================== 极简无侧边栏 + 顶栏细下划线导航 + 纸面点阵画布 ========================
st.markdown(
    """
<style>
  /* 隐藏默认顶栏装饰、Deploy、页脚、侧边栏，以及会与输入文字重叠的 Press Enter to apply 提示 */
  header[data-testid="stHeader"] { display: none !important; }
  div[data-testid="InputInstructions"] { display: none !important; }
  section[data-testid="stSidebar"],
  button[data-testid="stExpandSidebarButton"],
  div[data-testid="collapsedControl"],
  .stDeployButton, [data-testid="stAppDeployButton"], #MainMenu, footer {
    display: none !important;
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
    max-width: 1280px;
  }

  /* 顶部三分区：无边框、透明底、放大字号、选中态底部炭黑细线 */
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] {
    align-items: flex-end !important;
    border-bottom: 1px solid #E2E2DC;
    padding-bottom: 0px;
    margin-bottom: 22px;
  }
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button {
    background: transparent !important;
    border: none !important;
    border-radius: 0 !important;
    box-shadow: none !important;
    padding: 8px 4px 10px 4px !important;
    min-height: 0 !important;
    font-size: 16px !important;
    letter-spacing: 0.01em;
    transition: color 0.15s ease, border-color 0.15s ease;
  }
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button p {
    font-size: 16px !important;
  }
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button[kind="secondary"],
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button[kind="secondary"] * {
    color: #71717A !important;
    font-weight: 500 !important;
    border-bottom: 2px solid transparent !important;
  }
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button[kind="secondary"]:hover,
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button[kind="secondary"]:hover * {
    color: #18181B !important;
  }
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button[kind="primary"],
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button[kind="primary"] * {
    color: #18181B !important;
    font-weight: 700 !important;
    background: transparent !important;
  }
  div[data-testid="stElementContainer"]:has(.top-nav-anchor) + div[data-testid="stHorizontalBlock"] .stButton > button[kind="primary"] {
    border-bottom: 2px solid #18181B !important;
    margin-bottom: -1px;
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

  /* 正文区主次按钮（明确锁定黑底白字，永不发暗） */
  .stButton > button[kind="primary"] {
    background-color: #18181B !important;
    color: #FFFFFF !important;
    border: 1px solid #18181B !important;
    border-radius: 8px !important;
    font-weight: 500;
  }
  .stButton > button[kind="primary"] * {
    color: #FFFFFF !important;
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

  /* 历史留档下拉菜单（Popover）：每行词条点击即恢复、右侧 × 即删除 */
  [data-testid="stPopover"] > button {
    background-color: #FFFFFF !important;
    color: #18181B !important;
    border: 1px solid #D4D4CE !important;
    border-radius: 8px !important;
    justify-content: space-between !important;
    font-weight: 400 !important;
    padding: 0.45rem 0.85rem !important;
  }
  [data-testid="stPopover"] > button:hover {
    border-color: #18181B !important;
  }
  [data-testid="stPopoverBody"] {
    background-color: #FFFFFF !important;
    border: 1px solid #E4E4DE !important;
    border-radius: 10px !important;
    min-width: 480px !important;
    padding: 8px 10px !important;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.08) !important;
  }
  [data-testid="stPopoverBody"] button[kind="tertiary"] {
    justify-content: flex-start !important;
    text-align: left !important;
    color: #18181B !important;
    padding: 6px 10px !important;
    border-radius: 6px !important;
    font-size: 13.5px !important;
    font-weight: 400 !important;
  }
  [data-testid="stPopoverBody"] button[kind="tertiary"]:hover {
    background-color: #F3F3EE !important;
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
  .brand-title { font-size: 21px; font-weight: 750; letter-spacing: -0.02em; color: #18181B; }
  .brand-pill {
    font-size: 10.5px;
    font-weight: 600;
    color: #71717A;
    background: #ECECE7;
    padding: 2px 7px;
    border-radius: 999px;
    margin-left: 7px;
    vertical-align: middle;
  }
  .env-status {
    text-align: right;
    font-size: 12px;
    color: #71717A;
    padding-bottom: 11px;
    white-space: nowrap;
  }
  .dot-ok { color: #0F766E; }
  .dot-off { color: #D4D4D8; }
</style>
""",
    unsafe_allow_html=True,
)


def _upsert_tracker(tracker_csv: Path, job_id: str, updates: dict):
    tracker_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "job_id", "company", "role", "platform", "source_url", "deadline", "location",
        "language", "status", "resume_md_path", "resume_pdf_path",
        "applied_date", "funnel_notes",
    ]
    rows = []
    found = False
    if tracker_csv.exists():
        with tracker_csv.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                for fn in reader.fieldnames:
                    if fn not in fieldnames:
                        fieldnames.append(fn)
            for row in reader:
                normalized = {k: row.get(k, "") for k in fieldnames}
                if normalized["job_id"] == job_id:
                    normalized.update(updates)
                    found = True
                rows.append(normalized)
    if not found:
        base = {k: "" for k in fieldnames}
        base["job_id"] = job_id
        base.update(updates)
        rows.append(base)
    with tracker_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _compose_contact_line(data: dict) -> str:
    """将拆分的电话、邮箱与各类个人链接自动拼成简洁单行简历页眉。"""
    parts = []
    for k in ("phone", "email", "github", "linkedin", "portfolio", "social"):
        val = str(data.get(k) or "").strip()
        if val:
            parts.append(val)
    if parts:
        return " | ".join(parts)
    return str(data.get("contact") or "").strip()


def _compose_availability_line(data: dict, lang: str = "ZH", job_type: str = "intern") -> str:
    """当投递类型为「实习」时，将可选的到岗时间/周期/每周天数/意向城市拼成清爽的第二行页眉；正式全职自动隐藏。"""
    if job_type != "intern":
        return ""
    avail = str(data.get("available_from") or "").strip()
    dur = str(data.get("duration") or "").strip()
    days = str(data.get("days_per_week") or "").strip()
    city = str(data.get("target_city") or "").strip()
    parts = []
    if avail:
        parts.append(f"{avail}到岗" if (lang.upper() == "ZH" and "到岗" not in avail) else (f"Available: {avail}" if lang.upper() != "ZH" else avail))
    dur_days = "，".join(x for x in (dur, days) if x) if lang.upper() == "ZH" else ", ".join(x for x in (dur, days) if x)
    if dur_days:
        parts.append(dur_days)
    if city:
        parts.append(f"意向{city}" if (lang.upper() == "ZH" and not city.startswith("意向")) else (f"Preferred: {city}" if lang.upper() != "ZH" else city))
    sep = " ｜ " if lang.upper() == "ZH" else " | "
    return sep.join(parts)


def _auto_fill_profile_from_resume_text(v_dir: Path, raw_text: str):
    """导入旧简历时，若事实库个人资料中的电话/邮箱/GitHub 仍为空，自动从简历原文补齐（不覆盖已有内容）。"""
    cur = _load_vault_profile(v_dir)
    changed = False
    phone = cur.get("phone", "")
    email = cur.get("email", "")
    github = cur.get("github", "")
    if not email:
        m_em = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text)
        if m_em:
            email = m_em.group(0)
            changed = True
    if not phone:
        m_ph = re.search(r"(?:\+?86[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}|\+?852[\s-]?\d{4}[\s-]?\d{4}", raw_text)
        if m_ph:
            phone = m_ph.group(0).strip()
            changed = True
    if not github:
        m_gh = re.search(r"(?:https?://)?github\.com/[A-Za-z0-9_.-]+", raw_text)
        if m_gh:
            github = m_gh.group(0).strip()
            changed = True
    if changed:
        _save_vault_profile(
            v_dir,
            name=cur.get("name", ""),
            phone=phone,
            email=email,
            github=github,
            linkedin=cur.get("linkedin", ""),
            portfolio=cur.get("portfolio", ""),
            social=cur.get("social", ""),
            available_from=cur.get("available_from", ""),
            duration=cur.get("duration", ""),
            days_per_week=cur.get("days_per_week", ""),
            target_city=cur.get("target_city", ""),
            interests=cur.get("interests", ""),
        )


def _read_clipboard_images() -> list[tuple[bytes, str]]:
    """读取本机 Windows 剪贴板中的截图或复制的图片文件（无需先存桌面再拖拽）。"""
    if ImageGrab is None:
        return []
    try:
        cb = ImageGrab.grabclipboard()
    except Exception:
        return []
    out: list[tuple[bytes, str]] = []
    if isinstance(cb, Image.Image):
        buf = io.BytesIO()
        cb.save(buf, format="PNG")
        out.append((buf.getvalue(), "image/png"))
    elif isinstance(cb, list):
        mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
        for item in cb:
            p = Path(str(item))
            ext = p.suffix.lower()
            if p.is_file() and ext in mime_map:
                out.append((p.read_bytes(), mime_map[ext]))
    return out


def _load_vault_profile(v_dir: Path) -> dict:
    """从当前本地事实库读取持久化个人基础信息（姓名、分项联系方式/个人链接、实习到岗信息、证件照），免去每次重填。"""
    p_file = v_dir / "_profile.json"
    data = {
        "name": "",
        "phone": "",
        "email": "",
        "github": "",
        "linkedin": "",
        "portfolio": "",
        "social": "",
        "available_from": "",
        "duration": "",
        "days_per_week": "",
        "target_city": "",
        "interests": "",
        "contact": "",
        "photo_filename": "",
        "photo_mime": "image/jpeg",
    }
    if p_file.exists():
        try:
            saved = json.loads(p_file.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                data.update(saved)
        except Exception:
            pass
    data["contact"] = _compose_contact_line(data)
    photo_bytes = None
    if data.get("photo_filename"):
        img_p = v_dir / data["photo_filename"]
        if img_p.exists():
            photo_bytes = img_p.read_bytes()
    data["photo_bytes"] = photo_bytes
    return data


def _save_vault_profile(
    v_dir: Path,
    name: str,
    phone: str = "",
    email: str = "",
    github: str = "",
    linkedin: str = "",
    portfolio: str = "",
    social: str = "",
    available_from: str = "",
    duration: str = "",
    days_per_week: str = "",
    target_city: str = "",
    interests: str = "",
    contact: str = "",
    photo_bytes: bytes | None = None,
    photo_mime: str = "image/jpeg",
    clear_photo: bool = False,
):
    """将个人基础信息与中文证件照持久化保存在本地事实库目录（personal/ 已被 git 忽略）。"""
    v_dir.mkdir(parents=True, exist_ok=True)
    cur = _load_vault_profile(v_dir)
    photo_filename = cur.get("photo_filename", "")
    saved_mime = cur.get("photo_mime", "image/jpeg")

    if clear_photo and photo_filename:
        (v_dir / photo_filename).unlink(missing_ok=True)
        photo_filename = ""
    elif photo_bytes:
        if photo_filename:
            (v_dir / photo_filename).unlink(missing_ok=True)
        ext = "png" if "png" in (photo_mime or "").lower() else "jpg"
        photo_filename = f"_photo.{ext}"
        saved_mime = photo_mime or "image/jpeg"
        (v_dir / photo_filename).write_bytes(photo_bytes)

    payload = {
        "name": name.strip(),
        "phone": phone.strip(),
        "email": email.strip(),
        "github": github.strip(),
        "linkedin": linkedin.strip(),
        "portfolio": portfolio.strip(),
        "social": social.strip(),
        "available_from": available_from.strip(),
        "duration": duration.strip(),
        "days_per_week": days_per_week.strip(),
        "target_city": target_city.strip(),
        "interests": interests.strip(),
        "photo_filename": photo_filename,
        "photo_mime": saved_mime,
    }
    payload["contact"] = _compose_contact_line(payload) or contact.strip()
    (v_dir / "_profile.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


SESSION_PERSIST_KEYS = [
    "flow_stage", "job_id", "company_name", "source_url", "platform",
    "target_lang", "job_type", "jd_text", "user_focus", "jd_profile", "intel_result", "eligibility_result",
    "selection_result", "selection_model", "selected_ids", "active_evidence_matrix", "user_interests", "gap_questions",
    "gap_answers", "ephemeral_gap_notes", "gap_model", "tailor_result", "edited_resume_md",
    "v1_resume_md", "v2_resume_md", "active_resume_ver", "refine_done",
    "refine_meta", "critique_result", "ab_result", "pdf_result",
    "last_saved_md_path",
]


def _build_ephemeral_gap_cards(ephemeral_notes: list[str] | None) -> list[dict]:
    """将本次投递临时补充（未写入事实库）构建为临时事实卡，确保 V1、V2 与导出门锁全程一致不误报。"""
    cleaned = [str(x).strip() for x in (ephemeral_notes or []) if str(x).strip()]
    if not cleaned:
        return []
    lines = [f"- {t}" for t in cleaned]
    metrics = []
    for t in cleaned:
        metrics.extend(METRIC_EXTRACT_RE.findall(t))
    return [{
        "meta": {
            "id": "ephemeral_gap_note",
            "title": "本次投递临时补充事实（不写入本地事实库）",
            "category": "domain_profile",
            "verified_skills": [],
            "verified_metrics": list(dict.fromkeys(metrics)),
        },
        "body": "\n".join(lines),
    }]


def _write_session_snapshot_dict(o_dir: Path, snap: dict):
    """线程安全地将任务画布快照写入本地 _sessions/ 目录。"""
    job_id = snap.get("job_id")
    if not job_id or snap.get("flow_stage", 0) == 0:
        return
    sess_dir = o_dir / "_sessions"
    sess_dir.mkdir(parents=True, exist_ok=True)
    payload = {k: snap.get(k) for k in SESSION_PERSIST_KEYS}
    payload["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    (sess_dir / f"{job_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def _save_session_snapshot(o_dir: Path):
    """每次完成关键节点后，自动将完整任务画布状态留档至本地 _sessions/，刷新或重启不丢失！"""
    snap = {k: st.session_state.get(k) for k in SESSION_PERSIST_KEYS}
    _write_session_snapshot_dict(o_dir, snap)


@st.cache_resource
def _get_bg_store() -> dict:
    """进程级后台任务存储：跨页面切换（投递漏斗/事实库）和 F5 刷新均不中断正在运行的流水线。"""
    return {"job": None, "lock": threading.Lock()}


def _start_bg_job(kind: str, title: str, worker_fn, kwargs: dict):
    store = _get_bg_store()
    job = {
        "kind": kind,
        "title": title,
        "status": "running",  # running | done | error
        "logs": [],
        "started_at": time.time(),
        "result": None,
        "error": None,
        "applied": False,
    }
    store["job"] = job

    def _runner():
        try:
            res = worker_fn(job, store["lock"], **kwargs)
            job["result"] = res
            job["status"] = "done"
        except Exception as exc:
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["status"] = "error"

    threading.Thread(target=_runner, daemon=True).start()


def _apply_bg_job_if_done() -> bool:
    """若后台任务已完成，立即将结果回填至当前画布状态并返回 True。"""
    store = _get_bg_store()
    job = store.get("job")
    if job and job.get("status") == "done" and not job.get("applied"):
        for k in list(st.session_state.keys()):
            if str(k).startswith(("node05_editor_", "ans_")):
                del st.session_state[k]
        for k, v in (job.get("result") or {}).items():
            st.session_state[k] = v
        job["applied"] = True
        store["job"] = None
        return True
    return False


def _worker_stage0(
    job: dict,
    lock: threading.Lock,
    *,
    comp_name: str,
    jd_text: str,
    user_focus: str,
    platform: str,
    source_url: str,
    target_lang: str,
    cards: list,
    vault_dir: Path,
    out_dir: Path,
    tracker_csv: Path,
    base_snap: dict,
) -> dict:
    # Step 01 (V3.0 入口资格预检)：在联网调研与经历评分前率先完成递归条件树资格核验；解析失败一律显式转 NEEDS_CONFIRMATION，绝不静默回退旧正则 PASS！
    job["logs"].append("01 · 正在执行入口资格硬门槛核验（三态事实库 + 递归 AND/OR 条件树 + 原文覆盖审计）...")
    _edu_cards_s0 = [c for c in cards if c["meta"].get("category") == "education"]
    _vp_s0 = _load_vault_profile(vault_dir)
    try:
        elig_res, _, _ = evaluate_jd_eligibility_structured(
            jd_text=jd_text,
            education_cards=_edu_cards_s0,
            user_profile=_vp_s0,
            all_cards=cards,
            provider="deepseek",
        )
    except Exception as exc:
        _err_clause = {
            "type": "entry_eligibility_error",
            "severity": "medium",
            "status": "needs_confirmation",
            "title": "入口资格自动解析异常，需人工核实岗位硬门槛",
            "detail": f"异常详情：{str(exc)[:160]}",
        }
        elig_res = {
            "verdict": "NEEDS_CONFIRMATION",
            "failed_clauses": [],
            "needs_confirmation_clauses": [_err_clause],
            "passed_clauses": [],
            "warnings": [_err_clause],
        }
    job["logs"].append(f"   ↳ 入口资格结论：`{elig_res.get('verdict', 'NEEDS_CONFIRMATION')}`")

    jd_with_company = f"目标公司：{comp_name}\n\n{jd_text.strip()}"
    job["logs"].append(f"02 · 正在针对「{comp_name}」解析 JD 并联网核验三层公开情报...")
    intel_res = run_company_research(
        jd_text=jd_with_company,
        user_focus=user_focus,
        platform=platform,
        planner_provider="gemini-lite",
        synthesizer_provider="deepseek",
    )
    intel_res["plan"]["company"] = comp_name
    job_id = _make_auto_job_id(comp_name, intel_res["plan"].get("role_title", ""))
    (out_dir / f"{job_id}_intel.md").write_text(intel_res["report_md"], encoding="utf-8")

    job["logs"].append(
        f"03 · 自动定岗完成（`{intel_res['plan'].get('role_key')}` × `{intel_res['plan'].get('domain_focus')}`），"
        f"正在按需求覆盖优先策略评估 {len(cards)} 张本地卡片..."
    )
    sel_res, sel_stats = score_and_tier_experiences(
        cards=cards,
        jd_text=jd_with_company,
        intel_summary=intel_res["report_md"],
        role_title=intel_res["plan"].get("role_title", ""),
        provider="gemini-lite",
    )
    sel_model = sel_stats["model"] + (" (容灾)" if sel_stats.get("fallback_used") else "")
    selected_ids = [c["id"] for c in sel_res["candidates"] if c["selected"]]

    job["logs"].append("04 · 正在生成针对性缺口补充问题...")
    cmap = {c["meta"]["id"]: c for c in cards}
    init_cards = [cmap[cid] for cid in selected_ids if cid in cmap]
    if not init_cards:
        init_cards = [c for c in cards if c["meta"].get("category") != "education"][:2]
    qs, gap_stats = generate_gap_questions(
        selected_cards=init_cards,
        jd_text=jd_with_company,
        jd_profile=intel_res["plan"],
        intel_summary=intel_res["report_md"],
        provider="deepseek",
    )
    gap_model = gap_stats["model"] + (" (容灾)" if gap_stats.get("fallback_used") else "")

    with lock:
        _upsert_tracker(tracker_csv, job_id, {
            "company": comp_name,
            "role": intel_res["plan"].get("role_title", ""),
            "platform": platform,
            "source_url": source_url.strip(),
            "deadline": intel_res["plan"].get("deadline", "不确定截止日期"),
            "location": intel_res["plan"].get("location", ""),
            "language": target_lang,
            "status": "已调研(待选经历)",
            "funnel_notes": "已完成情报与初筛，等待确认经历",
        })

    updates = {
        "flow_stage": 1,
        "job_id": job_id,
        "company_name": comp_name,
        "jd_text": jd_text,
        "intel_result": intel_res,
        "eligibility_result": elig_res,
        "jd_profile": intel_res["plan"],
        "selection_result": sel_res,
        "selection_model": sel_model,
        "selected_ids": selected_ids,
        "gap_questions": qs,
        "gap_answers": {},
        "gap_model": gap_model,
    }
    _write_session_snapshot_dict(out_dir, {**base_snap, **updates})
    job["logs"].append("情报与经历初筛已完成，正在载入确认画布...")
    return updates


def _worker_stage2(
    job: dict,
    lock: threading.Lock,
    *,
    job_id: str,
    jd_text: str,
    intel_report_md: str,
    role_key: str,
    domain_focus: str,
    lang: str,
    job_type: str,
    selected_ids: list,
    user_interests: str,
    answers_payload: list,
    gap_answers: dict,
    cards: list,
    vault_dir: Path,
    out_dir: Path,
    tracker_csv: Path,
    original_resume_text: str,
    base_snap: dict,
    jd_core_requirements: list | None = None,
    evidence_matrix: list | None = None,
    include_exemplars: bool = False,
) -> dict:
    auto_gen_provider = "deepseek" if lang == "ZH" else "gemini"
    auto_judge_provider = "gemini" if auto_gen_provider == "deepseek" else "deepseek"

    to_vault = [a for a in answers_payload if a.get("save_to_vault") and str(a.get("answer", "")).strip()]
    ephemeral_only = [a for a in answers_payload if not a.get("save_to_vault") and str(a.get("answer", "")).strip()]

    updated = apply_gap_answers_to_vault(to_vault, cards, vault_dir) if to_vault else []
    ephemeral_notes = [str(a["answer"]).strip() for a in ephemeral_only]
    ephemeral_cards = _build_ephemeral_gap_cards(ephemeral_notes)

    if updated and ephemeral_only:
        job["logs"].append(f"01 · 已带日期沉淀进 {len(updated)} 张老卡片；另有 {len(ephemeral_only)} 条仅用于本次简历，未改动事实库。")
    elif updated:
        job["logs"].append(f"01 · 已带日期原位沉淀进 {len(updated)} 张老卡片（可在事实库随时单条撤回）。")
    elif ephemeral_only:
        job["logs"].append(f"01 · {len(ephemeral_only)} 条补充仅用于本次简历生成，未写入本地事实库。")

    fresh_cards = load_vault_cards(vault_dir)
    cmap = {c["meta"]["id"]: c for c in fresh_cards}
    edu_cards = [c for c in fresh_cards if c["meta"].get("category") == "education"]
    domain_cards = [c for c in fresh_cards if c["meta"].get("category") == "domain_profile"]
    chosen = [cmap[cid] for cid in selected_ids if cid in cmap] + domain_cards + ephemeral_cards

    job["logs"].append(f"02 · 正在生成 {lang} 三支柱 Profile 与零幻觉 Markdown 简历，并执行反幻觉校验...")
    tres = tailor_resume_md(
        selected_cards=chosen,
        education_cards=edu_cards,
        jd_text=jd_text,
        intel_summary=intel_report_md,
        role_key=role_key,
        domain_focus=domain_focus,
        language=lang,
        provider=auto_gen_provider,
        job_type=job_type,
        all_vault_cards=fresh_cards,
        interests_text=user_interests,
        jd_core_requirements=jd_core_requirements,
        evidence_matrix=evidence_matrix,
        include_exemplars=include_exemplars,
    )
    md_path = out_dir / f"{job_id}_resume_{lang.lower()}.md"
    md_path.write_text(tres["full_md"], encoding="utf-8")

    job["logs"].append("03 · 正在切换异构裁判模型执行 15 秒 HR 速扫与 Mentor 3 追问预测...")
    clean_body = clean_resume_md_for_export(tres["full_md"])
    # 将顶部页眉的真实联系方式与实习到岗信息一并传给裁判，防止裁判因“没看到页眉”而误报缺到岗时间并逼出 V2 幻觉！
    vp_cur = _load_vault_profile(vault_dir)
    hdr_meta = " | ".join(
        x for x in (
            vp_cur.get("name", ""),
            vp_cur.get("contact", ""),
            _compose_availability_line(vp_cur, lang=lang, job_type=job_type),
        )
        if x
    )
    judge_resume_view = f"[简历顶部页眉已展示：{hdr_meta}]\n\n{clean_body}" if hdr_meta else clean_body
    actual_gen_provider = tres["stats"].get("provider", auto_gen_provider)
    cres = critique_resume(
        judge_resume_view,
        jd_text,
        judge_provider=auto_judge_provider,
        job_type=job_type,
        generator_provider=actual_gen_provider,
    )
    ab = None
    if (original_resume_text or "").strip():
        ab = pairwise_ab_eval(
            original_resume_text,
            judge_resume_view,
            jd_text,
            judge_provider=auto_judge_provider,
            job_type=job_type,
            generator_provider=actual_gen_provider,
        )

    audit = tres["anti_hallucination_audit"]
    cr = cres["critique"]
    with lock:
        _upsert_tracker(tracker_csv, job_id, {
            "language": lang,
            "status": "简历待确认(MD就绪)",
            "resume_md_path": str(md_path.relative_to(ROOT_DIR)).replace("\\", "/"),
            "funnel_notes": f"反幻觉={'PASS' if audit['zero_hallucination_pass'] else 'ALERT'} | HR15s={cr['hr_15s_verdict']}({cr['hr_15s_score_out_of_10']}/10)",
        })

    updates = {
        "flow_stage": 2,
        "selected_ids": selected_ids,
        "active_evidence_matrix": list(evidence_matrix or []),
        "user_interests": user_interests,
        "gap_answers": gap_answers,
        "ephemeral_gap_notes": ephemeral_notes,
        "tailor_result": tres,
        "edited_resume_md": tres["full_md"],
        "v1_resume_md": tres["full_md"],
        "v2_resume_md": "",
        "active_resume_ver": "V1",
        "refine_done": False,
        "refine_meta": None,
        "last_saved_md_path": str(md_path.resolve()),
        "critique_result": cres,
        "ab_result": ab,
    }
    _write_session_snapshot_dict(out_dir, {**base_snap, **updates})
    job["logs"].append("定制简历与独立评审已完成，正在载入审阅与预览区...")
    return updates


def _worker_refine(
    job: dict,
    lock: threading.Lock,
    *,
    job_id: str,
    jd_text: str,
    lang: str,
    job_type: str,
    approved: list,
    selected_ids: list,
    user_interests: str,
    ephemeral_gap_notes: list,
    v1_resume_md: str,
    vault_dir: Path,
    out_dir: Path,
    tailor_result: dict,
    base_snap: dict,
    evidence_matrix: list | None = None,
) -> dict:
    auto_gen_p = "deepseek" if lang == "ZH" else "gemini"
    auto_judge_p = "gemini" if auto_gen_p == "deepseek" else "deepseek"
    fresh_cards = load_vault_cards(vault_dir)
    cmap = {c["meta"]["id"]: c for c in fresh_cards}
    edu_cards = [c for c in fresh_cards if c["meta"].get("category") == "education"]
    domain_cards = [c for c in fresh_cards if c["meta"].get("category") == "domain_profile"]
    interest_cards = (
        [{
            "meta": {"id": "user_interests", "title": "候选人主动填写的个人兴趣爱好", "category": "interests", "verified_skills": [], "verified_metrics": []},
            "body": f"- 个人兴趣爱好：{user_interests.strip()}",
        }]
        if (user_interests or "").strip()
        else []
    )
    ephemeral_cards = _build_ephemeral_gap_cards(ephemeral_gap_notes)
    selected_exp_cards = [cmap[cid] for cid in selected_ids if cid in cmap]
    src_cards = edu_cards + selected_exp_cards + domain_cards + interest_cards + ephemeral_cards
    eff_vault_cards = list(fresh_cards) + interest_cards + ephemeral_cards

    v1_body, notes_tail = _split_resume_and_advisor_notes(v1_resume_md)
    job["logs"].append("01 · 正在按批准的修改建议生成 V2 精修版并执行统一完整性核验（反幻觉 + 入选卡 + 锁定证据锚点）...")
    ref = refine_resume_with_critique(
        v1_body_md=v1_body,
        approved_fixes=approved,
        source_cards=src_cards,
        jd_text=jd_text,
        language=lang,
        provider=auto_gen_p,
        all_vault_cards=eff_vault_cards,
        evidence_matrix=evidence_matrix,
        selected_cards=selected_exp_cards,
    )
    v2_full = f"{ref['refined_body_md'].strip()}\n\n{notes_tail}" if notes_tail else ref["refined_body_md"].strip()

    job["logs"].append("02 · 正在调用异构裁判模型执行 V1 vs V2 防退化盲测验收...")
    vp_cur = _load_vault_profile(vault_dir)
    hdr_meta = " | ".join(
        x for x in (
            vp_cur.get("name", ""),
            vp_cur.get("contact", ""),
            _compose_availability_line(vp_cur, lang=lang, job_type=job_type),
        )
        if x
    )
    hdr_prefix = f"[简历顶部页眉已展示：{hdr_meta}]\n\n" if hdr_meta else ""
    v1_clean = hdr_prefix + clean_resume_md_for_export(v1_resume_md)
    v2_clean = hdr_prefix + clean_resume_md_for_export(v2_full)
    actual_gen_p = ref["stats"].get("provider", auto_gen_p)
    reg_ab = pairwise_ab_eval(
        original_resume=v1_clean,
        tailored_resume=v2_clean,
        jd_text=jd_text,
        judge_provider=auto_judge_p,
        job_type=job_type,
        generator_provider=actual_gen_p,
    )

    refine_meta = {
        "model": ref["stats"]["model"],
        "cost_usd": ref["stats"]["cost_usd"],
        "audit": ref["anti_hallucination_audit"],
        "ab": reg_ab,
        "judge_model": reg_ab["stats"]["model"],
        "is_true_cross_vendor": reg_ab.get("is_true_cross_vendor", True),
        "judge_fallback_used": reg_ab.get("judge_fallback_used", False),
    }
    ref_aud = ref["anti_hallucination_audit"]
    v2_integrity_ok = bool(ref_aud.get("integrity_pass", ref_aud["zero_hallucination_pass"]))
    use_v2 = v2_integrity_ok and (reg_ab["winner"] != "original")
    new_tailor = dict(tailor_result)
    saved_md_path = base_snap.get("last_saved_md_path", "")
    if use_v2:
        edited_md = v2_full
        active_ver = "V2"
        new_tailor["anti_hallucination_audit"] = ref_aud
        refine_meta["auto_rollback_reason"] = ""
        md_path = out_dir / f"{job_id}_resume_{lang.lower()}.md"
        md_path.write_text(v2_full, encoding="utf-8")
        saved_md_path = str(md_path.resolve())
    else:
        if not v2_integrity_ok:
            miss_ev_labels = [f"{m['title']}:{m['anchor']}" for m in (ref_aud.get("missing_key_evidence") or [])]
            reason = (
                f"V2 触发统一完整性硬门控拦截（数字: {ref_aud.get('hallucinated_numbers', [])} · "
                f"技能: {ref_aud.get('hallucinated_skills', [])} · "
                f"越界声明: {ref_aud.get('hallucinated_claims', [])} · "
                f"漏选经历: {ref_aud.get('missing_selected_cards', [])} · "
                f"丢失关键证据锚点: {miss_ev_labels}）"
            )
        else:
            reason = "跨模型防退化盲测判定 V1 初稿整体优于 V2"
        edited_md = v1_resume_md
        active_ver = "V1"
        refine_meta["auto_rollback_reason"] = reason

    updates = {
        "v2_resume_md": v2_full,
        "refine_done": True,
        "refine_meta": refine_meta,
        "edited_resume_md": edited_md,
        "active_resume_ver": active_ver,
        "tailor_result": new_tailor,
        "last_saved_md_path": saved_md_path,
    }
    _write_session_snapshot_dict(out_dir, {**base_snap, **updates})
    job["logs"].append("V1/V2 精修与验收已完成，正在进入对比修改区...")
    return updates


@st.fragment(run_every=1.5)
def _render_bg_job_panel():
    """后台任务实时进度面板（局部自动刷新，切换去投递漏斗/事实库不中断后台执行）。"""
    store = _get_bg_store()
    cur = store.get("job")
    if cur is None:
        return
    if cur["status"] == "done":
        st.rerun(scope="app")
    if cur["status"] == "running":
        elapsed = int(time.time() - cur["started_at"])
        with st.container(border=True):
            st.markdown(
                f'<div class="node-kicker">BACKGROUND RUNNING · 已用时 {elapsed}s</div>'
                f'<div class="node-title">{cur["title"]}</div>',
                unsafe_allow_html=True,
            )
            st.caption("后台持续运行中，你可以放心切换去查看「投递漏斗」或「事实库」，不会中断当前任务。")
            for ln in cur["logs"]:
                st.markdown(f"- {ln}")
    elif cur["status"] == "error":
        with st.container(border=True):
            st.error(f"后台任务执行中断：{cur['error']}")
            if st.button("清除提示并重试", key="clear_bg_err_btn"):
                store["job"] = None
                st.rerun(scope="app")


def _list_session_snapshots(o_dir: Path) -> list[dict]:
    """列出本地已留档的历史任务快照（按最新保存时间倒序）。"""
    sess_dir = o_dir / "_sessions"
    if not sess_dir.exists():
        return []
    items = []
    for f in sorted(sess_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            stage_tag = "待人工确认" if d.get("flow_stage") == 1 else "已完成/可回溯"
            comp = d.get("company_name") or (d.get("jd_profile") or {}).get("company") or d.get("job_id")
            role = (d.get("jd_profile") or {}).get("role_title") or ""
            label = f"{comp} {role}".strip() + f" · {stage_tag} ({d.get('saved_at', '')[5:16]})"
            items.append({"path": f, "job_id": d.get("job_id", f.stem), "label": label, "data": d})
        except Exception:
            continue
    return items


def _restore_session_snapshot(data: dict):
    """一键将本地历史留档恢复回当前任务画布。"""
    for k in list(st.session_state.keys()):
        if str(k).startswith(("node05_editor_", "ans_")):
            del st.session_state[k]
    for k in SESSION_PERSIST_KEYS:
        if k in data:
            st.session_state[k] = data[k]


def _render_v1_v2_diff_html(v1_md: str, v2_md: str) -> str:
    """将 V1 与 V2 简历正文生成高可读性红绿逐行 Diff HTML（避免窄列塞两栏导致字体爆行）。"""
    v1_lines = [ln.strip() for ln in v1_md.splitlines() if ln.strip()]
    v2_lines = [ln.strip() for ln in v2_md.splitlines() if ln.strip()]
    rows = []
    changed_cnt = 0
    for line in difflib.ndiff(v1_lines, v2_lines):
        code = line[:2]
        text = html_lib.escape(line[2:])
        if code == "- ":
            changed_cnt += 1
            rows.append(
                f"<div style='background:#FEF2F2;color:#991B1B;border-left:3px solid #DC2626;"
                f"padding:5px 9px;margin:4px 0;border-radius:4px;font-size:12.8px;line-height:1.55;text-decoration:line-through;'>"
                f"<strong>V1 删：</strong>{text}</div>"
            )
        elif code == "+ ":
            changed_cnt += 1
            rows.append(
                f"<div style='background:#ECFDF5;color:#065F46;border-left:3px solid #059669;"
                f"padding:5px 9px;margin:4px 0;border-radius:4px;font-size:12.8px;line-height:1.55;'>"
                f"<strong>V2 增：</strong>{text}</div>"
            )
        elif code == "  ":
            rows.append(
                f"<div style='color:#71717A;padding:3px 9px;margin:2px 0;font-size:12.2px;line-height:1.5;'>"
                f"{text}</div>"
            )
    if changed_cnt == 0:
        return "<div style='padding:12px;color:#52525B;font-size:13px;'>V1 与 V2 正文完全一致。</div>"
    return (
        "<div style='background:#FFFFFF;border:1px solid #E4E4DE;border-radius:8px;padding:10px 12px;"
        "max-height:430px;overflow-y:auto;font-family:Inter,Microsoft YaHei,sans-serif;'>"
        + "".join(rows)
        + "</div>"
    )


def _fmt_ab_scores(scores: dict | None) -> str:
    """将 A/B 评审原始字典格式化为简洁中文评分，避免前端露出 Python `{}` 字典字符。"""
    if not isinstance(scores, dict):
        return "-"
    rel = scores.get("relevance", "-")
    imp = scores.get("impact_clarity", "-")
    fluff = scores.get("anti_fluff", "-")
    return f"相关性 {rel} · 清晰度 {imp} · 去水度 {fluff}"


def _fmt_blind_mapping(ab: dict | None, orig_label: str = "V1 初稿", tail_label: str = "V2 精修版") -> str:
    bm = (ab or {}).get("blind_mapping") or {}
    if not bm:
        return ""
    a_lbl = tail_label if bm.get("A") == "tailored" else orig_label
    b_lbl = tail_label if bm.get("B") == "tailored" else orig_label
    return f"（盲测对应：A = {a_lbl}，B = {b_lbl}）"


def _make_auto_job_id(company: str, role_title: str) -> str:
    """后台自动按「公司_岗位_日期时分」生成易读且安全的任务编号，避免暴露给用户手填。"""
    raw = f"{company}_{role_title}".strip("_")
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", raw).strip("_")[:28]
    stamp = datetime.now().strftime("%m%d_%H%M")
    return f"{safe}_{stamp}" if safe else f"job_{stamp}"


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
        "company_name": "",
        "source_url": "",
        "platform": "BOSS直聘",
        "target_lang": "ZH",
        "job_type": "intern",
        "jd_text": "",
        "user_focus": "",
        "jd_profile": {},
        "intel_result": None,
        "eligibility_result": None,
        "selection_result": None,
        "selection_model": "",
        "selected_ids": [],
        "active_evidence_matrix": [],
        "user_interests": "",
        "gap_questions": [],
        "gap_answers": {},
        "ephemeral_gap_notes": [],
        "gap_model": "",
        "tailor_result": None,
        "edited_resume_md": "",
        "v1_resume_md": "",
        "v2_resume_md": "",
        "active_resume_ver": "V1",
        "refine_done": False,
        "refine_meta": None,
        "critique_result": None,
        "ab_result": None,
        "original_resume_text": "",
        "pdf_result": None,
        "last_saved_md_path": "",
        "pasted_jd_images": [],
        "vault_mode": "我的私人库 (personal)",
        "custom_vault_path": r"D:\obsidian warehouse",
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _reset_agent_flow():
    for k in [
        "company_name", "source_url", "jd_text", "user_focus", "jd_profile", "intel_result", "eligibility_result",
        "selection_result", "selection_model", "selected_ids", "active_evidence_matrix", "user_interests", "gap_questions", "gap_answers",
        "ephemeral_gap_notes", "gap_model", "tailor_result", "edited_resume_md", "v1_resume_md", "v2_resume_md",
        "refine_meta", "critique_result", "ab_result", "pdf_result", "last_saved_md_path",
    ]:
        if k in {"selected_ids", "active_evidence_matrix", "gap_questions", "ephemeral_gap_notes"}:
            st.session_state[k] = []
        elif k in {"jd_profile", "gap_answers"}:
            st.session_state[k] = {}
        elif k in {"company_name", "source_url", "jd_text", "user_focus", "user_interests", "edited_resume_md", "v1_resume_md", "v2_resume_md", "selection_model", "gap_model", "last_saved_md_path"}:
            st.session_state[k] = ""
        else:
            st.session_state[k] = None
    st.session_state["pasted_jd_images"] = []
    st.session_state["refine_done"] = False
    st.session_state["active_resume_ver"] = "V1"
    st.session_state["flow_stage"] = 0
    st.session_state["job_id"] = f"job_{datetime.now().strftime('%m%d_%H%M')}"


_init_state()
_apply_bg_job_if_done()
_cur_bg_job = _get_bg_store().get("job")
_bg_running = bool(_cur_bg_job and _cur_bg_job.get("status") == "running")

# ======================== 解析当前事实库路径 ========================
vault_mode = st.session_state["vault_mode"]
if vault_mode.startswith("我的私人库"):
    vault_dir = ROOT_DIR / "vault" / "personal"
    out_dir = ROOT_DIR / "outputs" / "personal"
    active_tracker_csv = out_dir / "applications.csv"
elif vault_mode.startswith("示例演示库"):
    vault_dir = ROOT_DIR / "vault" / "sample"
    out_dir = ROOT_DIR / "outputs"
    active_tracker_csv = TRACKER_CSV
else:
    vault_dir = Path(st.session_state["custom_vault_path"])
    out_dir = ROOT_DIR / "outputs" / "personal"
    active_tracker_csv = out_dir / "applications.csv"

vault_dir.mkdir(parents=True, exist_ok=True)
out_dir.mkdir(parents=True, exist_ok=True)
cards = load_vault_cards(vault_dir)
user_profile = _load_vault_profile(vault_dir)
tracker_cnt = len(pd.read_csv(active_tracker_csv)) if active_tracker_csv.exists() else 0
ds_ok = bool(_get_api_key("DEEPSEEK_API_KEY"))
gem_ok = bool(_get_api_key("GEMINI_API_KEY"))

# ======================== 顶部无框大字细下划线导航栏（零侧边栏，主画布居中通透） ========================
st.markdown('<div class="top-nav-anchor"></div>', unsafe_allow_html=True)
tn_brand, tn_agent, tn_vault, tn_tracker, tn_status = st.columns([2.1, 1.15, 1.35, 1.3, 2.3])
tn_brand.markdown(
    '<div style="padding-bottom:9px;">'
    '<span class="brand-title">MicaCV</span>'
    '<span class="brand-pill">LOCAL</span>'
    '</div>',
    unsafe_allow_html=True,
)
if tn_agent.button(
    "任务画布 · 运行中" if _bg_running else "任务画布",
    type="primary" if st.session_state["view_mode"] == "agent" else "secondary",
    key="top_agent",
    width="stretch",
):
    st.session_state["view_mode"] = "agent"
    st.rerun()
if tn_vault.button(f"事实库 · {len(cards)}", type="primary" if st.session_state["view_mode"] == "vault" else "secondary", key="top_vault", width="stretch"):
    st.session_state["view_mode"] = "vault"
    st.rerun()
if tn_tracker.button(f"投递漏斗 · {tracker_cnt}", type="primary" if st.session_state["view_mode"] == "tracker" else "secondary", key="top_tracker", width="stretch"):
    st.session_state["view_mode"] = "tracker"
    st.rerun()
tn_status.markdown(
    f'<div class="env-status">'
    f'<span class="{"dot-ok" if ds_ok else "dot-off"}">●</span> DeepSeek &nbsp; '
    f'<span class="{"dot-ok" if gem_ok else "dot-off"}">●</span> Gemini &nbsp;·&nbsp; '
    f'<code>{vault_dir.name}</code>'
    f'</div>',
    unsafe_allow_html=True,
)

# 若有后台任务运行中且用户正在浏览事实库/投递漏斗，给一条不打扰的运行中提示条
if _bg_running and st.session_state["view_mode"] != "agent":
    st.info(f"后台正在执行：{_cur_bg_job['title']}（可放心继续浏览，完成后会自动保存；随时切回「任务画布」即可查看结果）")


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

    # 后台任务进度面板（若有任务在跑或出错，置顶显示并自动每 1.5s 局部刷新，不阻断页面切换）
    if _cur_bg_job and _cur_bg_job.get("status") in ("running", "error"):
        _render_bg_job_panel()

    # 历史任务留档下拉栏（点击展开菜单：点击词条直接恢复，点击词条右侧 × 直接删除）
    saved_sessions = _list_session_snapshots(out_dir)
    if saved_sessions:
        with st.container(border=True):
            st.caption("历史任务留档（每次生成已自动保存在本地，点开下方列表可点击恢复，或点词条右侧 × 删除）")
            cur_match = next(
                (s for s in saved_sessions if s["job_id"] == st.session_state.get("job_id")),
                saved_sessions[0],
            )
            sh_pop, sh_new = st.columns([4.1, 1.1])
            with sh_pop:
                pop_label = f"{cur_match['label']}（共 {len(saved_sessions)} 条）" if len(saved_sessions) > 1 else cur_match["label"]
                with st.popover(pop_label, width="stretch"):
                    for s_item in saved_sessions:
                        row_l, row_x = st.columns([9.2, 0.8], gap="small")
                        is_cur = s_item["job_id"] == st.session_state.get("job_id")
                        item_text = f"● {s_item['label']}" if is_cur else s_item["label"]
                        if row_l.button(
                            item_text,
                            key=f"pop_open_{s_item['job_id']}",
                            type="tertiary",
                            width="stretch",
                        ):
                            _restore_session_snapshot(s_item["data"])
                            st.toast(f"已恢复历史留档：{s_item['label']}")
                            st.rerun()
                        if row_x.button(
                            "×",
                            key=f"pop_del_{s_item['job_id']}",
                            type="tertiary",
                            help="删除此条历史留档",
                            width="stretch",
                        ):
                            Path(s_item["path"]).unlink(missing_ok=True)
                            st.toast(f"已删除留档：{s_item['label']}")
                            st.rerun()
            if sh_new.button("＋ 新建任务", width="stretch", key="new_task_top_bar"):
                _reset_agent_flow()
                st.rerun()
        st.markdown("<div style='height:6px;'></div>", unsafe_allow_html=True)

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
    if stage > 0:
        r_l, r_r = st.columns([5.2, 1.1])
        r_l.markdown(rail_html, unsafe_allow_html=True)
        if r_r.button("＋ 新建任务", width="stretch"):
            _reset_agent_flow()
            st.rerun()
    else:
        st.markdown(rail_html, unsafe_allow_html=True)

    # ---------- STAGE 0：极简启动卡（仅当尚未启动时居中展示；启动后自动收纳进回溯区） ----------
    if stage == 0:
        with st.container(border=True):
            st.markdown('<div class="node-kicker">START · AUTONOMOUS PIPELINE</div>', unsafe_allow_html=True)
            st.markdown('<div class="node-title">粘贴目标岗位 JD，启动 MicaCV Agent</div>', unsafe_allow_html=True)
            st.caption(
                f"已就绪本地事实库（{len(cards)} 张卡片）。点击启动后，Agent 将自动完成「JD 定岗 → 三层情报尽调 → 防误选分层筛选 → 生成缺口采访」，仅在需要你拍板时暂停一次。"
            )

            c1, c2, c3, c4 = st.columns([1.25, 1.0, 0.85, 0.72])
            st.session_state["company_name"] = c1.text_input(
                "公司名称 *（必填）",
                value=st.session_state["company_name"],
                placeholder="如：腾讯 SSV / 字节跳动 / 汇丰银行",
            )
            cur_plat = st.session_state["platform"]
            plat_idx = PLATFORM_OPTIONS.index(cur_plat) if cur_plat in PLATFORM_OPTIONS else PLATFORM_OPTIONS.index("其他")
            picked_plat = c2.selectbox("岗位平台", PLATFORM_OPTIONS, index=plat_idx)
            if picked_plat == "其他":
                custom_plat = c2.text_input("填写其他渠道名称", value="" if cur_plat in PLATFORM_OPTIONS else cur_plat, placeholder="如：HKU Career / 公众号 / 微信群")
                st.session_state["platform"] = custom_plat.strip() or "其他"
            else:
                st.session_state["platform"] = picked_plat
            jt_map = {"intern": "实习 (Intern)", "fulltime": "正式全职 (校招/社招)"}
            jt_keys = ["intern", "fulltime"]
            cur_jt = st.session_state.get("job_type", "intern")
            st.session_state["job_type"] = c3.selectbox(
                "求职类型（决定评审尺度）",
                jt_keys,
                index=jt_keys.index(cur_jt) if cur_jt in jt_keys else 0,
                format_func=lambda k: jt_map[k],
            )
            st.session_state["target_lang"] = c4.selectbox("目标简历语言", ["ZH", "EN"], index=0 if st.session_state.get("target_lang", "ZH") == "ZH" else 1)

            st.session_state["source_url"] = st.text_input(
                "来源网址（选填，将存入漏斗表方便一键回跳投递）",
                value=st.session_state["source_url"],
                placeholder="https://...",
            )

            with st.expander("网站不让复制？剪贴板粘贴或上传 JD 截图自动识图（Gemini MLLM）", expanded=bool(st.session_state.get("pasted_jd_images"))):
                pasted_imgs = st.session_state.get("pasted_jd_images") or []
                cb1, cb2 = st.columns([2.4, 1.0])
                if cb1.button("从剪贴板粘贴截图（截完图直接点此，可连贴多张）", type="secondary", width="stretch", key="paste_jd_clip_btn"):
                    got = _read_clipboard_images()
                    if got:
                        st.session_state["pasted_jd_images"] = pasted_imgs + got
                        st.toast(f"已从剪贴板贴入 {len(got)} 张截图（当前共 {len(pasted_imgs) + len(got)} 张）")
                        st.rerun()
                    else:
                        st.warning("剪贴板里当前没有图片。请先用 Win+Shift+S 或微信/QQ 截图复制到剪贴板，再点此按钮。")
                if pasted_imgs and cb2.button(f"清空已贴截图（{len(pasted_imgs)}）", width="stretch", key="clear_jd_clip_btn"):
                    st.session_state["pasted_jd_images"] = []
                    st.rerun()

                if pasted_imgs:
                    thumb_cols = st.columns(min(len(pasted_imgs), 4))
                    for idx_p, (img_b, _) in enumerate(pasted_imgs):
                        thumb_cols[idx_p % 4].image(img_b, caption=f"剪贴板截图 #{idx_p + 1}", width=150)

                jd_imgs = st.file_uploader(
                    "或拖拽/选择本地截图 (PNG / JPG / WEBP，可一次选多张长截图)",
                    type=["png", "jpg", "jpeg", "webp"],
                    accept_multiple_files=True,
                )
                total_img_payload = list(pasted_imgs) + [(f.getvalue(), f.type or "image/png") for f in (jd_imgs or [])]
                if total_img_payload and st.button(
                    f"识图提取公司名与 JD 文本（共 {len(total_img_payload)} 张）",
                    type="primary",
                    key="run_jd_ocr_btn",
                ):
                    with st.spinner("正在调用 Gemini 多模态模型识别截图中的招聘信息..."):
                        ocr_res = extract_jd_from_images(total_img_payload)
                    if ocr_res["company"] and not st.session_state["company_name"].strip():
                        st.session_state["company_name"] = ocr_res["company"]
                    if ocr_res["jd_text"]:
                        st.session_state["jd_text"] = ocr_res["jd_text"]
                    st.session_state["pasted_jd_images"] = []
                    st.toast(f"识图完成（{ocr_res['model']} · {ocr_res['latency_sec']}s），已回填下方输入框！")
                    st.rerun()

            jd_val = st.text_area(
                "目标岗位 JD *（必填，中 / 英文均可）",
                value=st.session_state["jd_text"],
                height=180,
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
            can_start = bool(st.session_state["company_name"].strip() and jd_val.strip()) and not _bg_running
            start_btn = btn_col.button(
                "后台运行中..." if _bg_running else "启动 Agent →",
                type="primary",
                width="stretch",
                disabled=not can_start,
            )
            if not _bg_running and not can_start:
                st.caption("请先填写「公司名称」与「目标岗位 JD」后，即可启动 Agent。")

            if start_btn:
                comp_name = st.session_state["company_name"].strip()
                base_snap = {k: st.session_state.get(k) for k in SESSION_PERSIST_KEYS}
                _start_bg_job(
                    kind="stage0",
                    title=f"正在分析「{comp_name}」岗位情报、梳理经历与识别补充项...",
                    worker_fn=_worker_stage0,
                    kwargs={
                        "comp_name": comp_name,
                        "jd_text": jd_val.strip(),
                        "user_focus": st.session_state["user_focus"],
                        "platform": st.session_state["platform"],
                        "source_url": st.session_state["source_url"],
                        "target_lang": st.session_state["target_lang"],
                        "cards": cards,
                        "vault_dir": vault_dir,
                        "out_dir": out_dir,
                        "tracker_csv": active_tracker_csv,
                        "base_snap": base_snap,
                    },
                )
                st.rerun()

    # ---------- STAGE >= 1：节点 01（已完成情报，可折叠回溯） + 节点 02（HITL 确认点） ----------
    if stage >= 1:
        ir = st.session_state["intel_result"]
        prof = st.session_state["jd_profile"] or {}

        # 已完成节点 01：明确展示执行模型（规划 + 综合）、检测未命中层级提供一键重搜按钮
        p_m = ir["routing_stats"]["planner"]["model"]
        s_m = ir["routing_stats"]["synthesizer"]["model"]
        failed_layers = [
            layer for layer, ev in (ir.get("evidence") or {}).items()
            if isinstance(ev, dict) and ev.get("status") != "ok"
        ]
        role_k_cur = prof.get("role_key", "general")
        role_zh_cur = ROLE_RUBRICS.get(role_k_cur, ROLE_RUBRICS["general"])["name"]
        with st.container(border=True):
            c_h1, c_h2 = st.columns([2.5, 2.3])
            c_h1.markdown(
                f'<div class="node-kicker">NODE 01 · COMPLETED</div>'
                f'<div class="node-title">三层情报尽调 · {prof.get("company", "")} {prof.get("role_title", "")}</div>',
                unsafe_allow_html=True,
            )
            deadline_str = prof.get("deadline") or "不确定截止日期"
            c_h2.markdown(
                f'<div style="text-align:right;font-size:12px;color:#52525B;padding-top:4px;line-height:1.75;">'
                f'执行模型 <code>{p_m}</code> → <code>{s_m}</code><br/>'
                f'职能 <code>{role_zh_cur} ({role_k_cur})</code> · 截止 <code>{deadline_str}</code> · '
                f'${ir["routing_stats"]["total_cost_usd"]}'
                f'</div>',
                unsafe_allow_html=True,
            )

            # 若 L1/L2/L3 有任一层检索未命中或接口波动，提供就地一键重试按钮（不丢失当前步骤！）
            if failed_layers:
                rt1, rt2 = st.columns([3.5, 1.3])
                rt1.caption(f"检测到部分情报层公开检索未命中或网络波动（{', '.join(failed_layers)}），可点击右侧一键重新检索。")
                if rt2.button("重新联网检索情报", key="retry_intel_btn", width="stretch"):
                    comp_name = st.session_state["company_name"].strip() or prof.get("company", "")
                    jd_with_company = f"目标公司：{comp_name}\n\n{st.session_state['jd_text'].strip()}"
                    with st.spinner("正在使用优化短关键词重新联网检索三层情报..."):
                        new_ir = run_company_research(
                            jd_text=jd_with_company,
                            user_focus=st.session_state["user_focus"],
                            platform=st.session_state["platform"],
                            planner_provider="gemini-lite",
                            synthesizer_provider="deepseek",
                        )
                        new_ir["plan"]["company"] = comp_name
                        st.session_state["intel_result"] = new_ir
                        st.session_state["jd_profile"] = new_ir["plan"]
                        (out_dir / f"{st.session_state['job_id']}_intel.md").write_text(new_ir["report_md"], encoding="utf-8")
                        _save_session_snapshot(out_dir)
                    st.toast("三层情报已重新检索更新！")
                    st.rerun()

            with st.expander("展开查看完整 L1 / L2 / L3 情报简报与面试反问弹药", expanded=(stage == 1)):
                st.markdown(ir["report_md"])

        _flow_connector("情报已自动注入选品与缺口识别")

        # 节点 02：Stage 1 时作为当前核心暂停交互点展开；Stage 2 跑完后自动收为可回溯折叠块
        if stage == 1:
            with st.container(border=True):
                n2_l, n2_r = st.columns([2.8, 1.8])
                n2_l.markdown(
                    '<div class="node-kicker">NODE 02 · HUMAN CHECKPOINT（唯一暂停确认点）</div>'
                    '<div class="node-title">确认入选经历与补充细节</div>',
                    unsafe_allow_html=True,
                )
                n2_r.markdown(
                    f'<div style="text-align:right;font-size:12px;color:#52525B;padding-top:8px;">'
                    f'选品 <code>{st.session_state.get("selection_model") or "gemini-lite"}</code> · '
                    f'采访 <code>{st.session_state.get("gap_model") or "deepseek-chat"}</code>'
                    f'</div>',
                    unsafe_allow_html=True,
                )
                st.caption("V3.0 按「JD 核心要求覆盖优先 + 满额冗余置换」动态精选，拒绝硬凑低相关经历；你拥有最终增删决定权。")

                # V3.0 双轴投前诊断（轴 1 = 硬资格 PASS/FAIL/待确认；轴 2 = 机会匹配度 垂直/可迁移/较弱）
                _elig_struct = st.session_state.get("eligibility_result")
                _sel_for_fit = st.session_state.get("selection_result") or {}
                _opp_fit = _sel_for_fit.get("opportunity_fit") or {}
                _fit_lbl = _opp_fit.get("label") or "评估中"
                _fit_cov = _opp_fit.get("covered_requirements") or []
                _fit_all = _sel_for_fit.get("jd_core_requirements") or []
                _fit_note = f"（核心需求覆盖 {len(_fit_cov)}/{len(_fit_all)}）" if _fit_all else ""

                if isinstance(_elig_struct, dict) and _elig_struct.get("verdict"):
                    _v = _elig_struct["verdict"]
                    st.markdown(
                        f"<div style='background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;padding:7px 11px;margin-bottom:8px;font-size:12.5px;color:#1E293B;'>"
                        f"<b>双轴投前诊断</b> · 轴1 硬资格：<code>{_v}</code> ｜ 轴2 机会匹配度：<code>{html_lib.escape(_fit_lbl)}</code> {html_lib.escape(_fit_note)}"
                        f"</div>",
                        unsafe_allow_html=True,
                    )
                    if _v == "FAIL":
                        _fl = [f"- **{w['title']}**：{w['detail']}" for w in (_elig_struct.get("failed_clauses") or [])]
                        _cl = [f"- *[待确认]* **{w['title']}**：{w['detail']}" for w in (_elig_struct.get("needs_confirmation_clauses") or [])]
                        st.error("🚫 **岗位硬门槛不满足（FAIL — 建议核实硬性条件后再决定是否继续生成）**\n\n" + "\n".join(_fl + _cl))
                    elif _v == "NEEDS_CONFIRMATION":
                        _cl = [f"- **{w['title']}**：{w['detail']}" for w in (_elig_struct.get("needs_confirmation_clauses") or [])]
                        st.warning("⚠️ **部分硬门槛信息未知或待核实（NEEDS_CONFIRMATION — 绝不静默放行）**\n\n" + "\n".join(_cl))
                else:
                    st.warning("⚠️ **入口资格硬门槛尚未完成结构化核验（NEEDS_CONFIRMATION）**：请先人工核对岗位届别、语言与时间要求。")

                if _opp_fit.get("level") == "weak":
                    st.info("💡 **跨行诚实提示**：当前事实库与本岗核心要求直接重叠较少，系统已拒绝硬凑无关卡片；若确认继续，将生成保守可迁移版本并明确提示缺口。")

                col_sel, col_gap = st.columns([1.28, 1], gap="large")
                with col_sel:
                    st.markdown("**1. 经历分层建议**（动态精选 3–5 段写透，最终决定权归你）")
                    sel = st.session_state["selection_result"]
                    _jd_reqs = sel.get("jd_core_requirements") or []
                    if _jd_reqs:
                        _req_pills = " ".join(
                            f"<span style='display:inline-block;background:#F4F4F5;color:#27272A;border:1px solid #E4E4E7;"
                            f"border-radius:999px;padding:1px 8px;font-size:11.5px;margin:2px 4px 2px 0;'>{html_lib.escape(r)}</span>"
                            for r in _jd_reqs
                        )
                        st.markdown(
                            f"<div style='margin:2px 0 8px 0;font-size:12px;color:#52525B;'>"
                            f"<b>JD 核心能力拆解：</b><br/>{_req_pills}</div>",
                            unsafe_allow_html=True,
                        )
                    new_selected = []

                    def _render_candidate_list(group_items: list[dict], group_title: str, group_hint: str):
                        if not group_items:
                            return
                        st.markdown(
                            f"<div style='font-size:13px;font-weight:650;color:#18181B;margin:8px 0 2px 0;'>{group_title}</div>"
                            f"<div style='font-size:12px;color:#71717A;margin-bottom:6px;'>{group_hint}</div>",
                            unsafe_allow_html=True,
                        )
                        for item in group_items:
                            c_chk, c_body, c_btn = st.columns([0.32, 3.85, 0.78])
                            checked = c_chk.checkbox(
                                "选",
                                value=(item["id"] in st.session_state["selected_ids"]),
                                key=f"sel_{item['id']}",
                                label_visibility="collapsed",
                            )
                            if checked:
                                new_selected.append(item["id"])

                            tier_pill = (
                                '<span class="pill pill-strong">强推荐</span>'
                                if item["tier"] == "strong"
                                else '<span class="pill pill-mid">备选</span>'
                            )
                            core_pill = '<span class="pill pill-core">核心</span>' if item["is_core"] else ""
                            budget_pill = (
                                '<span style="display:inline-block;background:#EFF6FF;color:#1D4ED8;border-radius:4px;'
                                'padding:0 5px;font-size:11px;margin-left:4px;">重点写透</span>'
                                if checked and item.get("depth_budget") == "deep"
                                else ""
                            )
                            _mreqs = item.get("matched_requirements") or []
                            _mreq_html = (
                                f"<br/><span style='color:#0F766E;font-size:11.5px;'>证明能力：{html_lib.escape(' · '.join(_mreqs[:3]))}</span>"
                                if _mreqs
                                else ""
                            )
                            c_body.markdown(
                                f"{tier_pill}{core_pill}{budget_pill} **{item['title']}** "
                                f"<span style='color:#71717A;font-size:12px;'>({int(item['relevance_score'])}/10)</span><br/>"
                                f"<span style='color:#52525B;font-size:12.5px;'>{item['reason']}</span>{_mreq_html}",
                                unsafe_allow_html=True,
                            )
                            if c_btn.button("跳过", key=f"skip_{item['id']}", help="记住此类岗位以后自动跳过此经历", width="stretch"):
                                tag = prof.get("role_title") or "目标岗位"
                                nf = list(item["meta"].get("not_for") or [])
                                if tag not in nf:
                                    nf.append(tag)
                                    update_card_frontmatter(item["file_path"], {"not_for": nf})
                                st.toast(f"已记住：{item['title']} 以后跳过「{tag}」")
                            st.markdown("<hr style='margin:7px 0;border:none;border-top:1px solid #F1F1EE;'/>", unsafe_allow_html=True)

                    intern_items = [x for x in sel["candidates"] if x.get("category") == "internship"]
                    proj_items = [x for x in sel["candidates"] if x.get("category") in {"project", "research"}]
                    practice_items = [
                        x for x in sel["candidates"]
                        if x.get("category") not in {"internship", "project", "research"}
                    ]
                    _render_candidate_list(
                        intern_items,
                        f"1. 正式实习（共 {len(intern_items)} 段）",
                        "外部企业/机构正式实习；默认动态保底最相关的 1 段，仅当第 2 段也强相关时自动选入 2 段（宁精勿杂）。",
                    )
                    _render_candidate_list(
                        proj_items,
                        f"2. 项目与科研（共 {len(proj_items)} 段）",
                        "独立软件/AI 产品、开源项目、数据分析与课程研究项目。",
                    )
                    _render_candidate_list(
                        practice_items,
                        f"3. 个人实践与校园经历（共 {len(practice_items)} 段）",
                        "跨境电商运营、自媒体内容创作、社团与个人商业实践（不占用正式实习名额，与项目同台按相关性入选）。",
                    )

                    st.session_state["selected_ids"] = new_selected
                    if len(new_selected) > 7:
                        st.caption(f"温和提示：当前勾选 {len(new_selected)} 段经历，导出时请注意一页纸篇幅。")

                    st.markdown("<div style='height:4px;'></div>", unsafe_allow_html=True)
                    _include_interests = st.checkbox(
                        "本次简历写入「兴趣爱好」（可选项，仅当爱好与目标岗位相关时勾选，避免无关爱好分散聚焦）",
                        value=bool(st.session_state.get("user_interests")),
                        key=f"include_interests_{st.session_state['job_id']}",
                    )
                    if _include_interests:
                        _default_interests = st.session_state.get("user_interests") or user_profile.get("interests", "")
                        user_interests_val = st.text_input(
                            "兴趣爱好内容（可按本次岗位微调）",
                            value=_default_interests,
                            placeholder="如：摄影与短视频创作、博物馆与历史人文、主机/移动端游戏体验",
                            key=f"interests_input_{st.session_state['job_id']}",
                        )
                        st.session_state["user_interests"] = user_interests_val
                    else:
                        st.session_state["user_interests"] = ""

                    _include_exemplars = st.checkbox(
                        "启用权威简历微案例风格引导（实验性可选项，默认关闭以优先保真关键证据）",
                        value=False,
                        key=f"include_exemplars_{st.session_state['job_id']}",
                    )

                with col_gap:
                    st.markdown("**2. 主动缺口采访**（可选：默认仅用于本次简历，勾选才带日期沉淀入库）")
                    answers_payload = []
                    saved_gap_map = st.session_state.get("gap_answers") or {}
                    for q in st.session_state["gap_questions"]:
                        qid = q["qid"]
                        matched_card = resolve_target_card(q.get("target_card_id", ""), cards)
                        dest_short = (
                            matched_card["meta"].get("title")
                            if matched_card
                            else "个人背景总卡"
                        )
                        st.markdown(f"**{qid}** · {q['question']}")
                        st.caption(f"参考：{q['example_answer']}")
                        ans = st.text_area(
                            "你的真实补充（留空即跳过）",
                            value=saved_gap_map.get(qid, ""),
                            height=78,
                            key=f"ans_{st.session_state['job_id']}_{qid}",
                        )
                        save_this = st.checkbox(
                            f"同步沉淀进老卡片「{dest_short}」（带日期标记，后续可单条撤回）",
                            value=False,
                            key=f"save_q_{st.session_state['job_id']}_{qid}",
                        )
                        saved_gap_map[qid] = ans
                        answers_payload.append({
                            "qid": qid,
                            "target_card_id": q["target_card_id"],
                            "question": q["question"],
                            "answer": ans,
                            "save_to_vault": save_this,
                        })
                    st.session_state["gap_answers"] = saved_gap_map

                st.divider()
                p_c1, p_c2, p_c3 = st.columns([1.45, 1.35, 1.5])
                role_keys = list(ROLE_RUBRICS.keys())
                d_idx = role_keys.index(prof["role_key"]) if prof.get("role_key") in role_keys else 0
                role_key = p_c1.selectbox(
                    "职能骨架（已自动识别）",
                    role_keys,
                    index=d_idx,
                    format_func=lambda k: f"{ROLE_RUBRICS[k]['name']} ({k})",
                )
                domain_focus = p_c2.text_input("垂直行业语境（可微调）", value=prof.get("domain_focus", ""))
                lang = st.session_state["target_lang"]
                # 自动路由分工：中文重构用 DeepSeek，英文重构用 Gemini，裁判自动切换异构模型，用户零心智负担
                auto_gen_provider = "deepseek" if lang == "ZH" else "gemini"
                auto_judge_provider = "gemini" if auto_gen_provider == "deepseek" else "deepseek"

                p_c3.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                if p_c3.button(
                    "后台生成中..." if _bg_running else "确认并生成定制简历 →",
                    type="primary",
                    width="stretch",
                    disabled=_bg_running,
                ):
                    if not st.session_state["selected_ids"]:
                        st.warning("请至少勾选 1 段经历再继续。")
                    else:
                        base_snap = {k: st.session_state.get(k) for k in SESSION_PERSIST_KEYS}
                        _sel_obj = st.session_state.get("selection_result") or {}
                        _cand_by_id = {c["id"]: c for c in (_sel_obj.get("candidates") or [])}
                        _final_ev_matrix = []
                        for _cid in st.session_state["selected_ids"]:
                            _ci = _cand_by_id.get(_cid)
                            if _ci:
                                _final_ev_matrix.append({
                                    "id": _ci["id"],
                                    "title": _ci["title"],
                                    "category": _ci.get("category", ""),
                                    "tier": _ci.get("tier", "borderline"),
                                    "depth_budget": _ci.get("depth_budget", "concise"),
                                    "matched_requirements": _ci.get("matched_requirements") or [],
                                    "must_include_evidence": _ci.get("must_include_evidence") or "",
                                    "must_include_anchors": _ci.get("must_include_anchors") or [],
                                    "reason": _ci.get("reason", ""),
                                })
                        _start_bg_job(
                            kind="stage2",
                            title=f"正在为「{prof.get('company', '')}」生成定制简历并完成独立评审...",
                            worker_fn=_worker_stage2,
                            kwargs={
                                "job_id": st.session_state["job_id"],
                                "jd_text": st.session_state["jd_text"],
                                "intel_report_md": ir["report_md"],
                                "role_key": role_key,
                                "domain_focus": domain_focus,
                                "lang": lang,
                                "job_type": st.session_state.get("job_type", "intern"),
                                "selected_ids": list(st.session_state["selected_ids"]),
                                "user_interests": st.session_state.get("user_interests", ""),
                                "answers_payload": answers_payload,
                                "gap_answers": dict(st.session_state.get("gap_answers") or {}),
                                "cards": cards,
                                "vault_dir": vault_dir,
                                "out_dir": out_dir,
                                "tracker_csv": active_tracker_csv,
                                "original_resume_text": st.session_state.get("original_resume_text", ""),
                                "base_snap": base_snap,
                                "jd_core_requirements": list(_sel_obj.get("jd_core_requirements") or []),
                                "evidence_matrix": _final_ev_matrix,
                                "include_exemplars": bool(_include_exemplars),
                            },
                        )
                        st.rerun()
        else:
            # Stage == 2：节点 02 收纳为可回溯历史块，明确标出选品与采访执行模型
            with st.container(border=True):
                r1, r2 = st.columns([3.8, 1.4])
                r1.markdown(
                    f'<div class="node-kicker">NODE 02 · COMPLETED</div>'
                    f'<div class="node-title">选品与事实补充 · 已入选 {len(st.session_state["selected_ids"])} 段经历</div>'
                    f'<div style="font-size:12px;color:#52525B;">选品模型 <code>{st.session_state.get("selection_model") or "gemini-lite"}</code> · '
                    f'采访模型 <code>{st.session_state.get("gap_model") or "deepseek-chat"}</code></div>',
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

        _flow_connector("已完成零幻觉定制、反幻觉校验与跨模型独立评审")

        # 节点 03 & 04：跨模型诊断与可选 1 轮精修（点击生成 V2 后自动收起为已完成摘要，直达 NODE 05 对比修改）
        gen_m_name = tres["stats"]["model"] + (" (容灾)" if tres["stats"].get("fallback_used") else "")
        judge_m_name = (
            st.session_state["critique_result"]["stats"]["model"]
            + (" (容灾)" if st.session_state["critique_result"]["stats"].get("fallback_used") else "")
            if st.session_state["critique_result"]
            else "-"
        )
        with st.container(border=True):
            n3_l, n3_r = st.columns([2.6, 2.2])
            n3_l.markdown(
                f'<div class="node-kicker">NODE 03 & 04 · {"COMPLETED" if st.session_state["refine_done"] else "REVIEW & REFINE"}</div>'
                f'<div class="node-title">跨模型独立诊断与精修建议</div>',
                unsafe_allow_html=True,
            )
            n3_r.markdown(
                f'<div style="text-align:right;font-size:12px;color:#52525B;padding-top:8px;">'
                f'重构模型 <code>{gen_m_name}</code> · 独立裁判 <code>{judge_m_name}</code>'
                f'</div>',
                unsafe_allow_html=True,
            )

            if audit.get("integrity_pass", audit["zero_hallucination_pass"]):
                st.markdown(
                    f'<div class="status-bar status-pass"><strong>V3.0 统一完整性校验通过</strong> · 0 硬幻觉 · 已选经历与关键证据锚点 100% 保留 · 重构成本 ${tres["stats"]["cost_usd"]}</div>',
                    unsafe_allow_html=True,
                )
            else:
                _miss_ev_bar = [f"{m['title']}({m['anchor']})" for m in (audit.get("missing_key_evidence") or [])]
                st.markdown(
                    f'<div class="status-bar status-warn"><strong>完整性/反幻觉拦截提醒</strong> · '
                    f'数字: {audit.get("hallucinated_numbers", [])} · '
                    f'技能: {audit.get("hallucinated_skills", [])} · '
                    f'越界声明: {audit.get("hallucinated_claims", [])} · '
                    f'漏选卡片: {audit.get("missing_selected_cards", [])} · '
                    f'缺失关键锚点: {_miss_ev_bar}</div>',
                    unsafe_allow_html=True,
                )

            _cres_cur = st.session_state.get("critique_result") or {}
            _ab_cur = st.session_state.get("ab_result") or {}
            if (_cres_cur and not _cres_cur.get("is_true_cross_vendor", True)) or (_ab_cur and not _ab_cur.get("is_true_cross_vendor", True)):
                _fb_model = (_cres_cur.get("stats") or {}).get("model") or judge_m_name
                st.warning(
                    f"⚠️ **评审降级诚实提示**：独立裁判触发容灾回退至同源模型（`{_fb_model}`），"
                    "当前并非真正的跨厂商异构盲测，评分与胜负结论仅供参考。"
                )

            if not st.session_state["refine_done"]:
                col_hr, col_side = st.columns([1.2, 1], gap="large")
                with col_hr:
                    if st.session_state["critique_result"]:
                        cr = st.session_state["critique_result"]["critique"]
                        st.markdown(f"**HR 15秒速扫结论：`{cr['hr_15s_verdict']}`（{cr['hr_15s_score_out_of_10']}/10）**")
                        st.write(cr["first_impression_15s"])
                        st.markdown("**最需修正的 2 个硬伤（默认全选，取消勾选可跳过）**")

                        approved = []
                        for idx_d, d in enumerate(cr["top_2_dealbreakers"]):
                            use_fix = st.checkbox(
                                f"采纳：{d['issue']}",
                                value=True,
                                key=f"approve_fix_{st.session_state['job_id']}_{idx_d}",
                            )
                            st.caption(f"建议改法：{d['fix']}")
                            if use_fix:
                                approved.append(d)

                        st.markdown("<div style='height:6px;'></div>", unsafe_allow_html=True)
                        if st.button(
                            "后台精修中..." if _bg_running else "批准所选建议，生成 V2 精修版并进入下方对比 →",
                            type="primary",
                            width="stretch",
                            disabled=_bg_running,
                        ):
                            if not approved:
                                st.warning("请至少勾选 1 条建议再精修。")
                            else:
                                base_snap = {k: st.session_state.get(k) for k in SESSION_PERSIST_KEYS}
                                _start_bg_job(
                                    kind="refine",
                                    title="正在生成 V2 精修版并完成 V1 vs V2 防退化盲测验收...",
                                    worker_fn=_worker_refine,
                                    kwargs={
                                        "job_id": st.session_state["job_id"],
                                        "jd_text": st.session_state["jd_text"],
                                        "lang": lang,
                                        "job_type": st.session_state.get("job_type", "intern"),
                                        "approved": approved,
                                        "selected_ids": list(st.session_state["selected_ids"]),
                                        "user_interests": st.session_state.get("user_interests", ""),
                                        "ephemeral_gap_notes": list(st.session_state.get("ephemeral_gap_notes") or []),
                                        "v1_resume_md": st.session_state["v1_resume_md"],
                                        "vault_dir": vault_dir,
                                        "out_dir": out_dir,
                                        "tailor_result": st.session_state["tailor_result"],
                                        "base_snap": base_snap,
                                        "evidence_matrix": list(st.session_state.get("active_evidence_matrix") or []),
                                    },
                                )
                                st.rerun()

                with col_side:
                    t_mentor, t_notes = st.tabs(["Mentor 3追问", "顾问批注"])
                    with t_mentor:
                        if st.session_state["critique_result"]:
                            cr = st.session_state["critique_result"]["critique"]
                            for i, q in enumerate(cr["mentor_3_tough_questions"], 1):
                                st.markdown(f"**{i}. {q['question']}**")
                                st.caption(f"考察意图：{q['why_asked']}")
                            if st.session_state["ab_result"]:
                                ab = st.session_state["ab_result"]
                                st.divider()
                                winner_lbl = {"tailored": "定制版胜出", "original": "原版胜出", "tie": "持平"}.get(ab["winner"], ab["winner"])
                                _ab_tag = "跨模型匿名 A/B 盲测" if ab.get("is_true_cross_vendor", True) else "同源回退 A/B 对比（非跨模型，仅供参考）"
                                st.markdown(f"**{_ab_tag}：{winner_lbl}**")
                                st.caption(
                                    f"原版（{_fmt_ab_scores(ab.get('scores_original'))}） vs "
                                    f"定制版（{_fmt_ab_scores(ab.get('scores_tailored'))}）"
                                )
                    with t_notes:
                        _, notes_only = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                        st.markdown(notes_only or "暂无批注。")
            else:
                # 已完成 V2 精修：自动收起诊断区，直接引导进入下方 NODE 05 进行 V1/V2 对比与在线修改
                rm = st.session_state["refine_meta"]
                st.caption(
                    f"已完成 1 轮精修与 V1/V2 防退化验收（精修 `{rm['model']}` · 裁判 `{rm['judge_model']}`），"
                    f"请直接在下方 NODE 05 对比、选择或上手修改简历正文。"
                )
                with st.expander("展开回溯 HR 15秒速扫、Mentor 3追问与顾问批注", expanded=False):
                    rc1, rc2 = st.columns([1, 1], gap="large")
                    if st.session_state["critique_result"]:
                        cr = st.session_state["critique_result"]["critique"]
                        rc1.markdown(f"**HR 15秒速扫：`{cr['hr_15s_verdict']}`（{cr['hr_15s_score_out_of_10']}/10）**")
                        rc1.write(cr["first_impression_15s"])
                        for i, q in enumerate(cr["mentor_3_tough_questions"], 1):
                            rc2.markdown(f"**{i}. {q['question']}**")
                            rc2.caption(f"考察意图：{q['why_asked']}")
                    _, notes_only = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                    if notes_only:
                        st.divider()
                        st.markdown(notes_only)

        _flow_connector("对比版本、在线精修正文，确认后导出 1 页纸 PDF")

        # 节点 05：V1 / V2 对比切换 + 在线修改 Markdown + 实时 A4 纸面预览与导出 PDF（个人资料完全从事实库读取）
        exp_name = user_profile.get("name", "").strip()
        exp_contact = user_profile.get("contact", "").strip()
        photo_bytes = user_profile.get("photo_bytes")
        photo_mime = user_profile.get("photo_mime", "image/jpeg")

        with st.container(border=True):
            n5_l, n5_r = st.columns([2.5, 2.3])
            n5_l.markdown(
                f'<div class="node-kicker">NODE 05 · COMPARE, EDIT & EXPORT</div>'
                f'<div class="node-title">版本对比、在线修改与导出 A4 PDF（{lang}）</div>',
                unsafe_allow_html=True,
            )
            photo_tag = (
                "已载入中文证件照" if (lang == "ZH" and photo_bytes)
                else ("英文版自动隐藏照片" if lang == "EN" else "未上传证件照")
            )
            n5_r.markdown(
                f'<div style="text-align:right;font-size:12px;color:#52525B;padding-top:8px;">'
                f'事实库个人资料：<code>{exp_name or "未填写"}</code> · {photo_tag}'
                f'</div>',
                unsafe_allow_html=True,
            )

            if not exp_name or not exp_contact:
                w1, w2 = st.columns([3.5, 1.3])
                w1.info("姓名、联系方式与中文证件照统一保存在「事实库」，当前尚未完善，导出前建议先补充一次（永久生效）。")
                if w2.button("前往「事实库」完善资料", width="stretch", key="goto_vault_profile"):
                    st.session_state["view_mode"] = "vault"
                    st.rerun()

            col_edit, col_sheet = st.columns([1.0, 1.52], gap="large")
            with col_edit:
                # 若已生成 V2，在左侧直接给出 V1 vs V2 验收结论、切换按钮与并排原文对比
                if st.session_state["refine_done"] and st.session_state.get("v2_resume_md"):
                    rm = st.session_state["refine_meta"]
                    reg_winner = rm["ab"]["winner"]
                    rollback_reason = rm.get("auto_rollback_reason", "")
                    auto_picked = "V1" if rollback_reason else "V2"
                    if rollback_reason:
                        st.warning(f"已自动回退保留 V1 初稿（原因：{rollback_reason}）。你仍可在下方并排对比或手动切换到 V2。")
                    verdict_zh = (
                        "V2 精修版胜出（默认采用 V2）" if (reg_winner == "tailored" and auto_picked == "V2")
                        else ("V1 / V2 持平（默认采用 V2）" if (reg_winner == "tie" and auto_picked == "V2")
                              else f"默认保留 V1（{rollback_reason}）")
                    )
                    _rm_ok = rm["audit"].get("integrity_pass", rm["audit"]["zero_hallucination_pass"])
                    cls_bar = "status-pass" if (_rm_ok and reg_winner != "original") else "status-warn"
                    audit_str = (
                        "PASS (0违规·关键证据完整)"
                        if _rm_ok
                        else f"完整性未通过 (幻觉 {rm['audit']['hallucination_count']} 处 / 缺失锚点 {len(rm['audit'].get('missing_key_evidence') or [])} 处)"
                    )
                    v1_sc = _fmt_ab_scores(rm["ab"].get("scores_original"))
                    v2_sc = _fmt_ab_scores(rm["ab"].get("scores_tailored"))
                    blind_note = _fmt_blind_mapping(rm["ab"], "V1 初稿", "V2 精修版")
                    st.markdown(
                        f'<div class="status-bar {cls_bar}">'
                        f'<strong>V1 vs V2 验收结果：{verdict_zh}</strong> · 反幻觉：<strong>{audit_str}</strong><br/>'
                        f'评分对比：V1（{v1_sc}） vs V2（{v2_sc}）<br/>'
                        f'<span style="font-size:12px;">{rm["ab"]["decisive_reason"]}{blind_note}</span>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )

                    sw1, sw2 = st.columns(2)
                    cur_ver = st.session_state["active_resume_ver"]
                    if sw1.button(
                        "当前采用：V1 初稿" if cur_ver == "V1" else "切换采用 V1 初稿",
                        type="primary" if cur_ver == "V1" else "secondary",
                        width="stretch",
                        key="pick_v1_node05",
                    ):
                        st.session_state["edited_resume_md"] = st.session_state["v1_resume_md"]
                        st.session_state["active_resume_ver"] = "V1"
                        st.rerun()
                    if sw2.button(
                        "当前采用：V2 精修版" if cur_ver == "V2" else "切换采用 V2 精修版",
                        type="primary" if cur_ver == "V2" else "secondary",
                        width="stretch",
                        key="pick_v2_node05",
                    ):
                        st.session_state["edited_resume_md"] = st.session_state["v2_resume_md"]
                        st.session_state["active_resume_ver"] = "V2"
                        st.rerun()

                    tab_ed, tab_cmp = st.tabs([f"直接修改当前正文（{cur_ver}）", "V1 vs V2 差异对比"])
                    with tab_ed:
                        body_part, notes_part = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                        ed_key = f"node05_editor_{st.session_state['job_id']}_{cur_ver}"
                        edited_body = st.text_area(
                            "简历正文（可直接修改）",
                            value=body_part,
                            height=440,
                            key=ed_key,
                            label_visibility="collapsed",
                        )
                        st.caption("修改完成后点击文本框外或按 Ctrl+Enter，右侧 A4 预览即刻刷新。")
                        merged_md = f"{edited_body.strip()}\n\n{notes_part}" if notes_part else edited_body.strip()
                        st.session_state["edited_resume_md"] = merged_md
                    with tab_cmp:
                        v1_clean_cmp = clean_resume_md_for_export(st.session_state["v1_resume_md"])
                        v2_clean_cmp = clean_resume_md_for_export(st.session_state["v2_resume_md"])
                        st.caption("红底删除线为 V1 原文，绿底为 V2 新增/改写内容，一眼定位改动点：")
                        st.markdown(_render_v1_v2_diff_html(v1_clean_cmp, v2_clean_cmp), unsafe_allow_html=True)
                        st.checkbox("在页面最下方全宽并排查看 V1 vs V2 完整 A4 对比", value=False, key="full_v1v2_side_toggle")
                else:
                    st.markdown("**直接修改简历正文（Markdown，实时联动右侧 A4 预览）**")
                    body_part, notes_part = _split_resume_and_advisor_notes(st.session_state["edited_resume_md"])
                    ed_key = f"node05_editor_{st.session_state['job_id']}_V1"
                    edited_body = st.text_area(
                        "简历正文（可直接修改）",
                        value=body_part,
                        height=470,
                        key=ed_key,
                        label_visibility="collapsed",
                    )
                    st.caption("修改完成后点击文本框外或按 Ctrl+Enter，右侧 A4 预览即刻刷新。")
                    merged_md = f"{edited_body.strip()}\n\n{notes_part}" if notes_part else edited_body.strip()
                    st.session_state["edited_resume_md"] = merged_md

                st.markdown("<div style='height:6px;'></div>", unsafe_allow_html=True)
                md_filename = f"{st.session_state['job_id']}_resume_{lang.lower()}.md"
                b_md1, b_md2 = st.columns(2)
                if b_md1.button("保存 Markdown 修订", width="stretch", key="save_md_node05"):
                    md_path = out_dir / md_filename
                    md_path.write_text(st.session_state["edited_resume_md"], encoding="utf-8")
                    st.session_state["last_saved_md_path"] = str(md_path.resolve())
                    _save_session_snapshot(out_dir)
                    st.toast(f"已保存至：{md_path.resolve()}")
                b_md2.download_button(
                    "下载 .md 文件",
                    data=clean_resume_md_for_export(st.session_state["edited_resume_md"]).encode("utf-8"),
                    file_name=md_filename,
                    mime="text/markdown",
                    width="stretch",
                    key="dl_md_node05",
                )
                saved_md_display = st.session_state.get("last_saved_md_path") or str((out_dir / md_filename).resolve())
                st.caption(f"Markdown 本地保存位置：`{saved_md_display}`")

                # 导出前实时 0 成本硬幻觉门锁（数字 / 硬技能 / 未授权到岗承诺必须归 0 或由用户显式核实解锁）
                _live_sel_ids = set(st.session_state.get("selected_ids", []))
                _live_interest_txt = (st.session_state.get("user_interests") or "").strip()
                _live_interest_cards = (
                    [{
                        "meta": {"id": "user_interests", "title": "候选人主动填写的个人兴趣爱好", "category": "interests", "verified_skills": [], "verified_metrics": []},
                        "body": f"- 个人兴趣爱好：{_live_interest_txt}",
                    }]
                    if _live_interest_txt
                    else []
                )
                _live_ephemeral_cards = _build_ephemeral_gap_cards(st.session_state.get("ephemeral_gap_notes") or [])
                _live_source_cards = (
                    [
                        c for c in cards
                        if c["meta"]["id"] in _live_sel_ids or c["meta"].get("category") in ("education", "domain_profile")
                    ]
                    or list(cards)
                ) + _live_interest_cards + _live_ephemeral_cards
                _live_sel_exp_cards = [c for c in cards if c["meta"]["id"] in _live_sel_ids]
                _live_ev_matrix = (
                    st.session_state.get("active_evidence_matrix")
                    or [
                        em for em in ((st.session_state.get("selection_result") or {}).get("evidence_matrix") or [])
                        if em.get("id") in _live_sel_ids
                    ]
                )
                _live_audit = verify_resume_integrity(
                    st.session_state["edited_resume_md"],
                    _live_source_cards,
                    selected_cards=_live_sel_exp_cards,
                    evidence_matrix=_live_ev_matrix,
                    all_vault_cards=list(cards) + _live_interest_cards + _live_ephemeral_cards,
                    language=lang,
                    jd_text=st.session_state.get("jd_text", ""),
                )
                # V3.1.1 逐句语义事实复核（支持手动一键复检，并把未清零的语义越界并入导出门锁）
                _sem_cache_key = f"sem_audit_{st.session_state['job_id']}"
                if st.button("🔍 逐句语义事实复核（查交付物虚构与动词偷换）", width="stretch", key="btn_sem_audit_node05"):
                    with st.spinner("正在执行跨模型逐句语义事实核验..."):
                        _sv, _ = verify_semantic_fact_grounding(
                            st.session_state["edited_resume_md"],
                            _live_source_cards,
                            jd_text=st.session_state.get("jd_text", ""),
                            language=lang,
                            provider="gemini-lite",
                        )
                        st.session_state[_sem_cache_key] = {
                            "text_hash": hash(st.session_state["edited_resume_md"]),
                            "violations": _sv,
                        }
                _sem_entry = st.session_state.get(_sem_cache_key) or {}
                _live_sem_viols = (
                    _sem_entry.get("violations") or []
                    if _sem_entry.get("text_hash") == hash(st.session_state["edited_resume_md"])
                    else (
                        (st.session_state.get("tailor_result") or {}).get("anti_hallucination_audit", {}).get("semantic_violations") or []
                        if st.session_state["edited_resume_md"].strip() == ((st.session_state.get("tailor_result") or {}).get("resume_body_md") or "").strip()
                        else []
                    )
                )
                _export_locked = (not _live_audit["integrity_pass"]) or bool(_live_sem_viols)
                _override_export = False
                if _export_locked:
                    _flagged_parts = []
                    if _live_audit.get("hallucinated_numbers"):
                        _flagged_parts.append(f"未入库/错位数字：`{', '.join(_live_audit['hallucinated_numbers'])}`")
                    if _live_audit.get("hallucinated_skills"):
                        _flagged_parts.append(f"未入库/已否定硬技能：`{', '.join(_live_audit['hallucinated_skills'])}`")
                    if _live_audit.get("hallucinated_claims"):
                        _flagged_parts.append(f"越界声明/中英混杂：`{', '.join(_live_audit['hallucinated_claims'])}`")
                    if _live_sem_viols:
                        _sem_txt = "；".join(f"「{v['claim']}」({v['reason']})" for v in _live_sem_viols)
                        _flagged_parts.append(f"逐句语义事实越界：`{_sem_txt}`")
                    if _live_audit.get("missing_selected_card_titles"):
                        _flagged_parts.append(f"漏写已选经历：`{', '.join(_live_audit['missing_selected_card_titles'])}`")
                    if _live_audit.get("missing_key_evidence"):
                        _mev_txt = ", ".join(f"{m['title']}「{m['anchor']}」" for m in _live_audit["missing_key_evidence"])
                        _flagged_parts.append(f"丢失锁定核心证据锚点：`{_mev_txt}`")
                    st.error(
                        "导出前统一完整性硬门锁已拦截："
                        + "；".join(_flagged_parts)
                        + "。请先在上方文本框修正/补回，或人工核实后勾选下方临时解锁。"
                    )
                    _override_export = st.checkbox(
                        "我已人工核实上述内容/证据取舍无误，临时解锁导出 PDF",
                        value=False,
                        key=f"unlock_export_{st.session_state['job_id']}",
                    )
                else:
                    st.success("导出前统一完整性实时复检通过（0 幻觉 · 已选经历与核心证据锚点完整，可放心导出）")

                if st.button(
                    "确认无误，导出最终 1 页纸 PDF",
                    type="primary",
                    width="stretch",
                    disabled=_export_locked and not _override_export,
                    key="export_pdf_node05",
                ):
                    md_path = out_dir / md_filename
                    md_path.write_text(st.session_state["edited_resume_md"], encoding="utf-8")
                    st.session_state["last_saved_md_path"] = str(md_path.resolve())
                    pdf_path = out_dir / f"{st.session_state['job_id']}_resume_{lang.lower()}.pdf"
                    exp_sub = _compose_availability_line(user_profile, lang=lang, job_type=st.session_state.get("job_type", "intern"))
                    with st.spinner("正在渲染单栏矢量 PDF 并巡检页数..."):
                        pres = export_resume_pdf(
                            full_md=st.session_state["edited_resume_md"],
                            output_pdf_path=pdf_path,
                            candidate_name=exp_name,
                            contact_line=exp_contact,
                            subtitle_line=exp_sub,
                            lang=lang,
                            photo_bytes=photo_bytes,
                            photo_mime=photo_mime,
                        )
                    st.session_state["pdf_result"] = pres
                    _upsert_tracker(active_tracker_csv, st.session_state["job_id"], {
                        "status": "待投递(PDF就绪)",
                        "resume_pdf_path": str(pdf_path.relative_to(ROOT_DIR)).replace("\\", "/"),
                    })
                    _save_session_snapshot(out_dir)
                    st.rerun()

                if st.session_state["pdf_result"]:
                    pr = st.session_state["pdf_result"]
                    if pr["fits_one_page"]:
                        st.markdown('<div class="status-bar status-pass">导出成功 · <strong>1 页纸</strong> · ATS 文本可选中</div>', unsafe_allow_html=True)
                    else:
                        st.markdown(f'<div class="status-bar status-warn">当前共 <strong>{pr["page_count"]} 页</strong>，建议在左侧精简 2–3 行后重新导出。</div>', unsafe_allow_html=True)
                    st.caption(f"PDF 本地保存位置：`{Path(pr['pdf_path']).resolve()}`")
                    st.download_button(
                        "下载 PDF 简历",
                        data=Path(pr["pdf_path"]).read_bytes(),
                        file_name=Path(pr["pdf_path"]).name,
                        mime="application/pdf",
                        width="stretch",
                        key="dl_pdf_node05",
                    )

            with col_sheet:
                clean_md = clean_resume_md_for_export(st.session_state["edited_resume_md"])
                exp_sub = _compose_availability_line(user_profile, lang=lang, job_type=st.session_state.get("job_type", "intern"))
                preview_html = render_resume_html(
                    clean_md=clean_md,
                    candidate_name=exp_name or ("姓名" if lang == "ZH" else "Your Name"),
                    contact_line=exp_contact or "Phone | Email | GitHub",
                    subtitle_line=exp_sub,
                    lang=lang,
                    photo_bytes=photo_bytes,
                    photo_mime=photo_mime,
                )
                # 真实 A4 尺寸（794px × 1123px = 210mm × 297mm @96dpi）按列宽等比缩放，保证每一行断行与导出 PDF 100% 一致
                a4_shell_start = (
                    "<body style='background:#EAEAE5;margin:0;padding:14px 0;overflow-x:hidden;'>"
                    "<div id='a4-stage' style='width:100%;display:flex;justify-content:center;'>"
                    "<div id='a4-wrap' style='position:relative;transform-origin:top center;'>"
                    "<div id='a4-paper' style='position:relative;width:794px;min-height:1123px;background:#FFFFFF;"
                    "padding:36px 49px;box-shadow:0 4px 20px rgba(0,0,0,0.10);border-radius:2px;'>"
                    "<div style='position:absolute;left:0;right:0;top:1123px;border-top:1px dashed #D4D4CE;"
                    "pointer-events:none;text-align:right;font-size:10px;color:#A1A1AA;padding:2px 8px 0 0;'>"
                    "A4 第 1 页底线</div>"
                )
                a4_shell_end = (
                    "</div></div></div>"
                    "<script>"
                    "function fitA4(){"
                    "  var stage=document.getElementById('a4-stage');"
                    "  var wrap=document.getElementById('a4-wrap');"
                    "  var paper=document.getElementById('a4-paper');"
                    "  if(!stage||!wrap||!paper)return;"
                    "  var avail=Math.max(320, stage.clientWidth - 24);"
                    "  var scale=Math.min(1, avail / 794);"
                    "  wrap.style.transform='scale('+scale+')';"
                    "  wrap.style.width='794px';"
                    "  stage.style.height=Math.ceil(paper.offsetHeight * scale + 24) + 'px';"
                    "}"
                    "window.addEventListener('resize', fitA4);"
                    "window.addEventListener('load', fitA4);"
                    "setTimeout(fitA4, 50); setTimeout(fitA4, 250);"
                    "</script></body>"
                )
                framed_html = preview_html.replace("<body>", a4_shell_start).replace("</body>", a4_shell_end)
                full_a4_mode = st.checkbox("下方展开 1:1 全宽原比例 A4 纸面", value=False, key="full_a4_toggle")
                if not full_a4_mode:
                    components.html(framed_html, height=960, scrolling=True)
                else:
                    st.caption("已切换至下方全宽 1:1 真实 A4 纸面预览。")

            if st.session_state.get("full_a4_toggle"):
                st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
                components.html(framed_html, height=1180, scrolling=True)

            if st.session_state.get("full_v1v2_side_toggle") and st.session_state.get("v2_resume_md"):
                st.markdown("<div style='height:10px;'></div>", unsafe_allow_html=True)
                st.markdown("**全宽 V1 初稿 vs V2 精修版 并排 A4 对比**")
                fw1, fw2 = st.columns(2, gap="medium")
                for col_w, ver_lbl, ver_md in (
                    (fw1, "V1 初稿", st.session_state["v1_resume_md"]),
                    (fw2, "V2 精修版", st.session_state["v2_resume_md"]),
                ):
                    with col_w:
                        st.caption(ver_lbl)
                        v_html = render_resume_html(
                            clean_md=clean_resume_md_for_export(ver_md),
                            candidate_name=exp_name or ("姓名" if lang == "ZH" else "Your Name"),
                            contact_line=exp_contact or "Phone | Email | GitHub",
                            subtitle_line=exp_sub,
                            lang=lang,
                            photo_bytes=photo_bytes,
                            photo_mime=photo_mime,
                        )
                        v_framed = v_html.replace("<body>", a4_shell_start).replace("</body>", a4_shell_end)
                        components.html(v_framed, height=860, scrolling=True)


# ======================== 视图 B：事实库管理（含事实库来源切换） ========================
elif st.session_state["view_mode"] == "vault":
    vh1, vh2 = st.columns([3, 1.6])
    vh1.markdown('<div class="node-kicker">KNOWLEDGE BASE</div><div class="node-title">本地事实库管理</div>', unsafe_allow_html=True)
    v_opts = ["我的私人库 (personal)", "示例演示库 (sample)", "自定义目录 (Obsidian)"]
    picked_vm = vh2.selectbox(
        "切换事实库来源",
        v_opts,
        index=v_opts.index(st.session_state["vault_mode"]) if st.session_state["vault_mode"] in v_opts else 0,
    )
    if picked_vm != st.session_state["vault_mode"]:
        st.session_state["vault_mode"] = picked_vm
        st.rerun()
    if picked_vm.startswith("自定义目录"):
        new_path = st.text_input("本地 Obsidian / Markdown 目录路径", value=st.session_state["custom_vault_path"])
        if new_path != st.session_state["custom_vault_path"]:
            st.session_state["custom_vault_path"] = new_path
            st.rerun()
    st.caption("事实库维护好后切回顶部「任务画布」，后续每次投递直接粘贴 JD 即可，无需重复上传。personal/ 隐私目录绝不入库。")

    # 长期个人基础信息卡（分项填写姓名 / 电话 / 邮箱 / GitHub / 领英 / 作品集 / 自媒体链接 + 中文证件照）
    with st.container(border=True):
        st.markdown("**个人基础资料（长期保存在本地事实库，导出 PDF 自动拼接成规范页眉，无需每次重填）**")
        col_fields, col_photo = st.columns([2.4, 1.1], gap="large")
        with col_fields:
            r1a, r1b, r1c = st.columns([1.0, 1.15, 1.35])
            p_name = r1a.text_input("姓名 *", value=user_profile.get("name", ""), placeholder="如：魏远晨", key="vp_name")
            p_phone = r1b.text_input("电话", value=user_profile.get("phone", ""), placeholder="如：+86 138-xxxx-xxxx", key="vp_phone")
            p_email = r1c.text_input("邮箱", value=user_profile.get("email", ""), placeholder="如：name@connect.hku.hk", key="vp_email")

            r2a, r2b = st.columns(2)
            p_github = r2a.text_input("GitHub（选填）", value=user_profile.get("github", ""), placeholder="如：github.com/ToiMee", key="vp_github")
            p_linkedin = r2b.text_input("领英 LinkedIn（选填）", value=user_profile.get("linkedin", ""), placeholder="如：linkedin.com/in/yourname", key="vp_linkedin")

            r3a, r3b = st.columns(2)
            p_portfolio = r3a.text_input("作品集链接（选填）", value=user_profile.get("portfolio", ""), placeholder="个人网站 / Behance / Notion 作品集", key="vp_portfolio")
            p_social = r3b.text_input("自媒体 / 个人主页（选填）", value=user_profile.get("social", ""), placeholder="如：B站 / 小红书 / 公众号主页链接", key="vp_social")

            r4a, r4b, r4c, r4d = st.columns(4)
            p_avail = r4a.text_input("可到岗时间（实习选填）", value=user_profile.get("available_from", ""), placeholder="如：2027年1月3日起", key="vp_avail")
            p_dur = r4b.text_input("可实习时长（选填）", value=user_profile.get("duration", ""), placeholder="如：3–6个月", key="vp_dur")
            p_days = r4c.text_input("每周出勤（选填）", value=user_profile.get("days_per_week", ""), placeholder="如：每周4–5天", key="vp_days")
            p_city = r4d.text_input("意向城市（选填）", value=user_profile.get("target_city", ""), placeholder="如：深圳 / 香港", key="vp_city")
            p_interests = st.text_input(
                "默认个人兴趣爱好（选填，每次筛选经历时会自动带入，可按岗微调）",
                value=user_profile.get("interests", ""),
                placeholder="如：摄影与短视频创作、博物馆与历史人文、户外徒步",
                key="vp_interests",
            )

            preview_contact = _compose_contact_line({
                "phone": p_phone, "email": p_email, "github": p_github,
                "linkedin": p_linkedin, "portfolio": p_portfolio, "social": p_social,
                "contact": user_profile.get("contact", ""),
            })
            preview_avail = _compose_availability_line({
                "available_from": p_avail, "duration": p_dur,
                "days_per_week": p_days, "target_city": p_city,
            }, lang="ZH", job_type="intern")
            if preview_contact or preview_avail:
                st.caption(f"简历页眉预览：`{preview_contact}`" + (f" ｜ 实习行：`{preview_avail}`" if preview_avail else ""))

        with col_photo:
            p_photo = st.file_uploader("中文证件照 (JPG/PNG)", type=["jpg", "jpeg", "png"], key="vp_photo")
            if user_profile.get("photo_bytes"):
                st.image(user_profile["photo_bytes"], caption=f"当前证件照（{user_profile.get('photo_filename')}，仅中文 PDF 显示）", width=96)
                if st.button("清除已存照片", width="stretch", key="clear_vp_photo"):
                    _save_vault_profile(
                        vault_dir,
                        name=p_name, phone=p_phone, email=p_email,
                        github=p_github, linkedin=p_linkedin,
                        portfolio=p_portfolio, social=p_social,
                        available_from=p_avail, duration=p_dur,
                        days_per_week=p_days, target_city=p_city,
                        interests=p_interests,
                        clear_photo=True,
                    )
                    st.rerun()

        if st.button("保存个人资料", type="primary", key="save_vp_btn"):
            _save_vault_profile(
                vault_dir,
                name=p_name,
                phone=p_phone,
                email=p_email,
                github=p_github,
                linkedin=p_linkedin,
                portfolio=p_portfolio,
                social=p_social,
                available_from=p_avail,
                duration=p_dur,
                days_per_week=p_days,
                target_city=p_city,
                interests=p_interests,
                photo_bytes=p_photo.getvalue() if p_photo else None,
                photo_mime=(p_photo.type or "image/jpeg") if p_photo else "image/jpeg",
            )
            st.success("个人资料已长期保存至本地事实库！")
            st.rerun()

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

    col_l, col_r = st.columns([1, 1.35], gap="large")
    with col_l:
        with st.container(border=True):
            st.markdown("**导入或合并多份旧简历（自动去重无损融合，绝不覆盖旧卡片）**")
            uploaded_list = st.file_uploader(
                "支持一次上传 1 份或多份不同版本简历 (PDF / Markdown / TXT)",
                type=["pdf", "md", "txt"],
                accept_multiple_files=True,
            )
            pasted = st.text_area("或粘贴一份简历全文", height=170, placeholder="粘贴现有简历全文...")

            if st.button("智能拆解并去重合并入库", type="primary", width="stretch"):
                raw_sources = []
                for uf in uploaded_list or []:
                    tmp_path = out_dir / f"_tmp_{uf.name}"
                    tmp_path.write_bytes(uf.getvalue())
                    raw_sources.append((uf.name, load_resume_text(tmp_path)))
                    tmp_path.unlink(missing_ok=True)
                if pasted.strip():
                    raw_sources.append(("粘贴文本", pasted.strip()))

                if not raw_sources:
                    st.warning("请先上传至少 1 份简历文件或粘贴简历内容。")
                else:
                    st.session_state["original_resume_text"] = raw_sources[0][1]
                    total_merged = []
                    total_created = []
                    last_model = "deepseek-chat"
                    with st.spinner(f"正在处理 {len(raw_sources)} 份简历并自动与现有事实库去重无损融合..."):
                        for src_name, raw_text in raw_sources:
                            _auto_fill_profile_from_resume_text(vault_dir, raw_text)
                            res_m = parse_and_merge_resume_to_vault(raw_text, vault_dir, provider="deepseek")
                            total_merged.extend(res_m["merged"])
                            total_created.extend(res_m["created"])
                            last_model = res_m["stats"]["model"]
                    st.success(
                        f"已完成 {len(raw_sources)} 份简历智能入库（执行模型：`{last_model}`）："
                        f"无损融合更新 **{len(total_merged)}** 张已有经历，新增 **{len(total_created)}** 张全新经历！"
                    )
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
                    period_str = str(m.get("period") or "").strip()
                    period_tag = f" · {period_str}" if period_str else " · 未填时间"
                    with st.expander(f"{m.get('category', '').upper()} · {m.get('title')}{period_tag}{tag_core}"):
                        c1, c2, c3 = st.columns([1.0, 1.35, 1.15])
                        new_core = c1.checkbox("标为核心经历", value=bool(m.get("is_core")), key=f"core_{m['id']}")
                        if new_core != bool(m.get("is_core")):
                            update_card_frontmatter(c["file_path"], {"is_core": new_core})
                            st.rerun()
                        new_period = c2.text_input(
                            "时间段",
                            value=period_str,
                            placeholder="如：2025.06–2025.08",
                            key=f"period_{m['id']}",
                        )
                        cat_opts = ["internship", "project", "practice", "research", "campus", "education", "domain_profile"]
                        cur_cat = m.get("category", "project")
                        if cur_cat not in cat_opts:
                            cat_opts.append(cur_cat)
                        cat_labels = {
                            "internship": "1. 正式实习 (internship)",
                            "project": "2. 项目经历 (project)",
                            "practice": "3. 个人实践/商业与自媒体 (practice)",
                            "research": "2. 学术研究 (research)",
                            "campus": "3. 校园/自媒体经历 (campus)",
                            "education": "教育背景 (education)",
                            "domain_profile": "个人背景总卡 (domain_profile)",
                        }
                        new_cat = c3.selectbox(
                            "分类",
                            cat_opts,
                            index=cat_opts.index(cur_cat),
                            format_func=lambda k: cat_labels.get(k, k),
                            key=f"cat_{m['id']}",
                        )
                        st.caption(
                            f"已核实技能：{', '.join(m.get('verified_skills', [])) or '无'}  ｜  "
                            f"已核实指标：{', '.join(m.get('verified_metrics', [])) or '暂无'}  ｜  "
                            f"已记跳过：{', '.join(m.get('not_for', [])) or '无'}"
                        )
                        dated_supps = extract_dated_supplements(c["body"])
                        if dated_supps:
                            st.markdown("**已沉淀的带日期补充（点右侧 × 撤回，不影响原始底稿）**")
                            for idx_s, ds_item in enumerate(dated_supps):
                                sc1, sc2 = st.columns([4.4, 0.85])
                                sc1.markdown(
                                    f"<div style='padding-top:5px;font-size:13px;'><code>{ds_item['date']}</code> {ds_item['text']}</div>",
                                    unsafe_allow_html=True,
                                )
                                if sc2.button("× 撤回", key=f"rb_{m['id']}_{idx_s}", width="stretch"):
                                    rb_res = rollback_dated_supplement(c["file_path"], ds_item["raw_line"])
                                    st.session_state.pop(f"body_{m['id']}", None)
                                    extra = f"（已联动清理指标：{', '.join(rb_res['removed_metrics'])}）" if rb_res.get("removed_metrics") else ""
                                    st.toast(f"已撤回 {ds_item['date']} 的补充{extra}")
                                    st.rerun()
                        edited_body = st.text_area("原始事实与补充细节", value=c["body"], height=130, key=f"body_{m['id']}")
                        if st.button("保存卡片修改", key=f"save_{m['id']}"):
                            updated_meta = dict(m)
                            updated_meta["period"] = new_period.strip()
                            updated_meta["category"] = new_cat
                            yaml_block = yaml.safe_dump(updated_meta, allow_unicode=True, sort_keys=False).strip()
                            Path(c["file_path"]).write_text(f"---\n{yaml_block}\n---\n\n{edited_body.strip()}\n", encoding="utf-8")
                            st.toast("已保存时间、分类与正文至本地卡片。")
                            st.rerun()

                if len(cards) >= 2:
                    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
                    with st.expander("手动合并两张经历卡片（如：合并同机构两段不同时间的实习）"):
                        st.caption("默认建议拆开存储，方便按不同岗位灵活选品；如果你希望把同公司的两段经历永久合为一张，可在此无损合并。")
                        card_labels = [f"{c['meta'].get('title')} ({c['meta'].get('period') or c['meta'].get('id')})" for c in cards]
                        mc1, mc2 = st.columns(2)
                        idx_a = mc1.selectbox("主卡片（保留并合入）", range(len(cards)), format_func=lambda i: card_labels[i], key="merge_card_a")
                        idx_b = mc2.selectbox(
                            "被合并卡片（合入主卡片后移除）",
                            range(len(cards)),
                            index=1 if len(cards) > 1 else 0,
                            format_func=lambda i: card_labels[i],
                            key="merge_card_b",
                        )
                        mt1, mt2 = st.columns(2)
                        new_title = mt1.text_input("合并后标题（留空沿用主卡片）", placeholder="如：洛阳市考古研究院 实习生（活动运营 / GIS）", key="merge_new_title")
                        new_period = mt2.text_input("合并后时间段（留空沿用主卡片）", placeholder="如：2023.07 - 2024.08", key="merge_new_period")
                        if st.button("确认无损合并两张卡片", width="stretch", key="confirm_manual_merge"):
                            if idx_a == idx_b:
                                st.warning("请选择两张不同的卡片。")
                            else:
                                ca, cb = cards[idx_a], cards[idx_b]
                                sec_title = cb["meta"].get("title", "")
                                sec_period = cb["meta"].get("period", "")
                                sec_facts = []
                                for ln in cb["body"].splitlines():
                                    s = ln.strip()
                                    if s.startswith("- "):
                                        sec_facts.append(f"【{sec_title} {sec_period}】{s[2:].strip()}")
                                if not sec_facts and cb["body"].strip():
                                    sec_facts.append(f"【{sec_title} {sec_period}】{cb['body'].strip()[:300]}")
                                merge_into_existing_card(
                                    existing_card=ca,
                                    new_facts=sec_facts,
                                    new_skills=cb["meta"].get("verified_skills") or [],
                                    new_metrics=cb["meta"].get("verified_metrics") or [],
                                )
                                patch = {}
                                if new_title.strip():
                                    patch["title"] = new_title.strip()
                                if new_period.strip():
                                    patch["period"] = new_period.strip()
                                if patch:
                                    update_card_frontmatter(ca["file_path"], patch)
                                Path(cb["file_path"]).unlink(missing_ok=True)
                                st.success(f"已将「{sec_title}」无损合并至「{patch.get('title') or ca['meta'].get('title')}」！")
                                st.rerun()


# ======================== 视图 C：全流程投递漏斗表 ========================
elif st.session_state["view_mode"] == "tracker":
    st.markdown('<div class="node-kicker">PIPELINE TRACKER</div>', unsafe_allow_html=True)
    st.markdown('<div class="node-title">全流程投递漏斗追踪</div>', unsafe_allow_html=True)
    st.caption("记录每家岗位状态，区分「已读不回（优化简历）」与「长期未查看（调整投递渠道/时机）」。")

    if active_tracker_csv.exists():
        df = pd.read_csv(active_tracker_csv, dtype=str).fillna("")
        if "source_url" not in df.columns:
            df.insert(4, "source_url", "")
        if "deadline" not in df.columns:
            df.insert(5, "deadline", "不确定截止日期")
    else:
        df = pd.DataFrame(columns=[
            "job_id", "company", "role", "platform", "source_url", "deadline", "location",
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
                "source_url": st.column_config.LinkColumn("来源网址"),
                "status": st.column_config.SelectboxColumn("当前阶段", options=STATUS_OPTIONS, required=True),
                "language": st.column_config.SelectboxColumn("语言", options=["ZH", "EN"]),
            },
        )
        if st.button("保存漏斗表修改", type="primary"):
            active_tracker_csv.parent.mkdir(parents=True, exist_ok=True)
            edited_df.to_csv(active_tracker_csv, index=False, encoding="utf-8")
            st.success(f"已同步保存至 `{active_tracker_csv.resolve()}`。")
