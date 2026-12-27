"""
MicaCV V3.0 | 结构化三态资格预检引擎（Provenance-Backed Fact Store + Recursive AND/OR Condition Tree）

核心架构（Stage 1 收敛）：
  1. build_candidate_facts(...):
     - 构建带证据出处的五态事实记录（`positive` | `basic_only` | `negative` | `unknown` | `conflict`）；
     - 严格解耦语言三维度（`spoken` 口语 | `written` 书面 | `exams` 标准化考试分数），严禁从 IELTS/CET 总分直接推断流利口语；
     - 建立双语技能与子技能层级图谱（如 `Excel仅用基础筛选` -> `excel=basic_only`, `excel.pivottables=negative`, `excel.power_query=negative`；`未接触SQL` -> `sql=negative`）；
     - 完整建模时间窗（`available_from` + `available_until` + `max_days_per_week` + `max_months`）、远程正反极性（`remote_state`）及毕业年级/升学状态（`is_final_year_ug` / `continuing_study`）。
  2. extract_jd_hard_requirements(jd_text) + audit_jd_extraction_coverage(jd_text, schema):
     - 将任意中/繁/英 JD 解析为可递归嵌套 `AND / OR` 条件树（9 类强类型叶节点，每叶必带原文 `jd_quote`）；
     - 确定性覆盖审计：逐句核对 JD 原文硬性要求是否均有树节点与真实 `jd_quote` 对应；空 JSON、残缺树或遗漏硬条件一律转 `NEEDS_CONFIRMATION`，绝不静默 `PASS`。
  3. evaluate_eligibility_against_schema(jd_schema, cand, ...):
     - Kleene 三值确定性逻辑（AND: 任一 FAIL->FAIL, 全 PASS->PASS, 其余 NEEDS_CONFIRMATION；OR: 任一 PASS->PASS, 全 FAIL->FAIL, 其余 NEEDS_CONFIRMATION）；
     - 针对 `practical_evidence` 叶节点支持带原文子串校验 + Python 数值核对的证据定位器。
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date
from src.llm_client import call_llm

_EN_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_CITY_ALIASES: dict[str, list[str]] = {
    "香港": ["香港", "hong kong", "hk"],
    "深圳": ["深圳", "shenzhen", "sz"],
    "北京": ["北京", "beijing"],
    "上海": ["上海", "shanghai"],
    "广州": ["广州", "guangzhou"],
    "杭州": ["杭州", "hangzhou"],
    "新加坡": ["新加坡", "singapore"],
}

_LANG_ALIASES: dict[str, list[str]] = {
    "Cantonese": ["粤语", "粵語", "广东话", "廣東話", "cantonese"],
    "Mandarin": ["普通话", "普通話", "国语", "國語", "中文", "書面中文", "书面中文", "mandarin", "putonghua"],
    "English": ["英语", "英語", "英文", "english"],
    "Japanese": ["日语", "日語", "japanese", "jlpt"],
    "Korean": ["韩语", "韓語", "korean", "topik"],
    "Malay": ["马来语", "馬來語", "malay"],
}

# 严格词边界匹配的专业同义词组（杜绝 "ai" 误匹配 "retail"、"cs" 误匹配 "economics"）
_MAJOR_SYNONYM_GROUPS: list[set[str]] = [
    {"电子信息", "电子信息工程", "电子工程", "电子科学与技术", "电子", "通信工程", "通信", "微电子", "自动化", "electronic", "electronics", "electrical", "ee", "ece"},
    {"计算机", "计算机科学", "软件工程", "软件", "信息工程", "人工智能", "computer science", "computer", "cs", "software engineering", "software", "artificial intelligence", "ai"},
    {"数据科学", "统计学", "统计", "商业分析", "数据分析", "数学", "应用数学", "地理空间数据科学", "地理信息", "data science", "statistics", "business analytics", "data analytics", "mathematics", "geospatial", "gis"},
    {"数字媒体", "数字媒体艺术", "数字媒体技术", "新闻传播", "新闻", "传播", "广告", "视觉传达", "视觉设计", "设计", "digital media", "media arts", "communication", "design"},
    {"金融", "金融学", "经济学", "经济", "会计", "会计学", "工商管理", "商科", "管理学", "finance", "economics", "accounting", "business administration"},
]

# 双语规范化技能与子技能本体（parent -> subskills）
SKILL_ONTOLOGY: dict[str, dict] = {
    "excel": {
        "parent": None,
        "aliases": ["excel", "microsoft excel", "ms excel", "电子表格"],
    },
    "excel.pivottables": {
        "parent": "excel",
        "aliases": ["pivottables", "pivot tables", "pivot table", "excel透视表", "数据透视表", "透视表"],
    },
    "excel.power_query": {
        "parent": "excel",
        "aliases": ["power query", "powerquery", "excel power query"],
    },
    "excel.vba": {
        "parent": "excel",
        "aliases": ["vba", "excel vba", "excel宏", "excel macro"],
    },
    "sql": {
        "parent": None,
        "aliases": ["sql", "mysql", "postgresql", "postgres", "sqlite"],
    },
    "sql.basic_query": {
        "parent": "sql",
        "aliases": [
            "sql select", "sql join", "group by", "select/join/group by",
            "select、join、group by", "基础sql", "basic sql",
        ],
    },
    "sql.advanced": {
        "parent": "sql",
        "aliases": ["存储过程", "stored procedure", "sql调优", "sql性能优化", "性能优化", "query optimization", "高级sql"],
    },
    "python": {
        "parent": None,
        "aliases": ["python"],
    },
    "python.pandas": {
        "parent": "python",
        "aliases": ["pandas", "python pandas"],
    },
    "python.test_script": {
        "parent": "python",
        "aliases": [
            "pytest", "python pytest", "python测试脚本", "python编写测试脚本",
            "编写测试脚本", "python test script", "test script", "unittest",
        ],
    },
    "python.ml": {
        "parent": "python",
        "aliases": ["机器学习", "machine learning", "scikit-learn", "sklearn", "深度学习", "deep learning", "pytorch", "tensorflow"],
    },
    "power_bi": {
        "parent": None,
        "aliases": ["power bi", "powerbi"],
    },
    "tableau": {
        "parent": None,
        "aliases": ["tableau"],
    },
    "figma": {
        "parent": None,
        "aliases": ["figma"],
    },
    "photoshop": {
        "parent": None,
        "aliases": ["photoshop", "adobe photoshop"],
    },
    "premiere_pro": {
        "parent": None,
        "aliases": ["premiere pro", "adobe premiere", "premiere"],
    },
    "git": {
        "parent": None,
        "aliases": ["git"],
    },
    "c_lang": {
        "parent": None,
        "aliases": ["c语言", "c language", "c programming", "读c代码", "c code"],
    },
    "3d_modeling": {
        "parent": None,
        "aliases": ["3d建模", "三维建模", "3d modeling", "blender", "realitycapture", "capturereality", "unreal engine"],
    },
    "cloud_deploy": {
        "parent": None,
        "aliases": ["云部署", "cloud deployment", "cloud deploy", "docker", "kubernetes", "k8s", "aws"],
    },
    "arcgis": {
        "parent": None,
        "aliases": ["arcgis pro", "arcgis", "qgis"],
    },
}

ALLOWED_LEAF_TYPES = {
    "enrollment_status",
    "location",
    "work_window",
    "phased_attendance",
    "language",
    "exam_score",
    "skill",
    "major",
    "practical_evidence",
}

_NEG_CLAUSE_RE = re.compile(
    r"(?:明确不会|明确未|未接触|未曾|未使用|尚未使用|未学习|未掌握|不会|不懂|不熟悉|没有|无|不含|缺乏|"
    r"never\s+used|no\s+experience\s+(?:in|with)|no\s+practical\s+experience|without|do\s+not\s+know|cannot\s+use|not\s+familiar\s+with)",
    re.IGNORECASE,
)

_EXCEL_BASIC_ONLY_RE = re.compile(
    r"excel[^。；;\n]{0,14}(?:仅用|仅限|只会|仅会|only)[^。；;\n]{0,16}(?:基础筛选|简单汇总|basic\s+filter|simple\s+summar)",
    re.IGNORECASE,
)

_REMOTE_NEG_RE = re.compile(
    r"(?:不接受|不可|不能|无法|拒绝|不支持|排斥)[^，。；;\n]{0,6}远程|"
    r"仅(?:接受|支持|限)(?:线下|现场)|只(?:接受|去)(?:线下|现场)|"
    r"(?:no|not|cannot|never)\s+(?:accept\s+|work\s+)?remote|onsite\s+only|on-site\s+only",
    re.IGNORECASE,
)

_REMOTE_POS_RE = re.compile(r"完全远程|可接受远程|可远程|支持远程|接受远程|远程|remote", re.IGNORECASE)


def _term_in_text(term: str, text: str) -> bool:
    """严格词边界匹配：ASCII 词元必须满足非字母数字边界，彻底杜绝 'ai' 匹配 'retail' 或 'cs' 匹配 'economics'。"""
    t = str(term or "").strip().lower()
    s = str(text or "").lower()
    if not t or not s:
        return False
    if re.fullmatch(r"[a-z0-9\+\-\.# /]+", t):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", s))
    # 中英混合词（如 "c语言"、"excel透视表"、"3d建模"）：对首尾若为 ASCII 字符同样施加边界
    prefix = r"(?<![a-z0-9])" if re.match(r"^[a-z0-9]", t) else ""
    suffix = r"(?![a-z0-9])" if re.search(r"[a-z0-9]$", t) else ""
    return bool(re.search(rf"{prefix}{re.escape(t)}{suffix}", s))


def _canon_city(raw: str) -> str:
    low = str(raw or "").strip().lower()
    if not low:
        return ""
    for canon, aliases in _CITY_ALIASES.items():
        if any(_term_in_text(a, low) for a in aliases):
            return canon
    return str(raw).strip()


def _canon_lang(raw: str) -> str:
    low = str(raw or "").strip().lower()
    if not low:
        return ""
    for canon, aliases in _LANG_ALIASES.items():
        if any(_term_in_text(a, low) for a in aliases):
            return canon
    if any(k in low for k in ("ielts", "雅思", "cet-6", "cet6", "cet-4", "cet4", "toefl", "托福")):
        return "English"
    return str(raw or "").strip()


def _canon_skill_key(skill_name: str, sub_capability: str | None = None) -> str:
    """将任意中英技能名 + 子能力描述映射为规范化本体键（未知技能保留清晰归一化键）。"""
    s_raw = str(skill_name or "").strip().lower()
    sub_raw = str(sub_capability or "").strip().lower()
    combined = f"{s_raw} {sub_raw}".strip()
    if not combined:
        return ""

    # 优先匹配更具体的子技能（如 excel.pivottables / excel.power_query / python.pandas / python.test_script / sql.basic_query）
    sub_keys = [k for k, v in SKILL_ONTOLOGY.items() if v["parent"] is not None]
    root_keys = [k for k, v in SKILL_ONTOLOGY.items() if v["parent"] is None]

    for sk in sub_keys:
        if sk == s_raw or sk == combined:
            return sk
        for al in SKILL_ONTOLOGY[sk]["aliases"]:
            if _term_in_text(al, combined):
                return sk

    # 特殊组合：skill_name="Python" + sub_capability 含 test/测试/脚本
    if ("python" in s_raw or "python" in combined) and re.search(r"测试脚本|编写测试|test\s*script|pytest|automated", combined):
        return "python.test_script"
    if ("python" in s_raw or "python" in combined) and "pandas" in combined:
        return "python.pandas"
    if ("excel" in s_raw or "excel" in combined) and re.search(r"pivot|透视表", combined):
        return "excel.pivottables"
    if ("excel" in s_raw or "excel" in combined) and re.search(r"power\s*query", combined):
        return "excel.power_query"
    if ("sql" in s_raw or "sql" in combined) and re.search(r"select|join|group\s*by|基础|basic", combined):
        return "sql.basic_query"

    for rk in root_keys:
        if rk == s_raw:
            return rk
        for al in SKILL_ONTOLOGY[rk]["aliases"]:
            if _term_in_text(al, s_raw) or (not s_raw and _term_in_text(al, combined)):
                return rk

    return re.sub(r"\s+", " ", combined)


def _find_skills_in_clause(clause: str) -> list[str]:
    """在单条原子子句中识别所有命中的规范技能键。"""
    hits: list[str] = []
    # 先查子技能，再查父技能
    for sk, meta in SKILL_ONTOLOGY.items():
        if any(_term_in_text(al, clause) for al in meta["aliases"]):
            hits.append(sk)
    if _term_in_text("python", clause) and re.search(r"测试脚本|编写测试|test\s*script", clause, re.IGNORECASE):
        if "python.test_script" not in hits:
            hits.append("python.test_script")
    return hits


def _parse_iso_date(text: str, default_year: int | None = None) -> str | None:
    s = str(text or "").strip()
    if not s:
        return None
    m = re.search(r"(20\d{2})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})日?", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m_en1 = re.search(
        r"\b(\d{1,2})\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(20\d{2})\b",
        s,
        re.IGNORECASE,
    )
    if m_en1:
        return f"{int(m_en1.group(3)):04d}-{_EN_MONTH_MAP[m_en1.group(2).lower()]:02d}-{int(m_en1.group(1)):02d}"
    m_en2 = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d{2})\b",
        s,
        re.IGNORECASE,
    )
    if m_en2:
        return f"{int(m_en2.group(3)):04d}-{_EN_MONTH_MAP[m_en2.group(1).lower()]:02d}-{int(m_en2.group(2)):02d}"
    if default_year is not None:
        m_rel = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
        if m_rel:
            return f"{int(default_year):04d}-{int(m_rel.group(1)):02d}-{int(m_rel.group(2)):02d}"
    return None


def _parse_end_date_from_text(text: str, start_iso: str | None) -> str | None:
    """从候选人 duration / 卡片到岗描述中提取明确的最晚结束日期（如 '至2027年4月9日' 或 '最迟5月31日'）。"""
    s = str(text or "").strip()
    if not s:
        return None
    default_yr = int(start_iso[:4]) if start_iso else None
    start_mo = int(start_iso[5:7]) if start_iso else 1
    for m in re.finditer(r"(?:最迟|最晚|至|到|截止|until|through|by)\s*((?:20\d{2}\s*[年./-]\s*)?\d{1,2}\s*[月./-]\s*\d{1,2}日?)", s, re.IGNORECASE):
        frag = m.group(1)
        iso = _parse_iso_date(frag, default_year=default_yr)
        if iso:
            if default_yr and not re.search(r"20\d{2}", frag):
                mo = int(iso[5:7])
                if mo < start_mo:
                    iso = f"{default_yr + 1:04d}{iso[4:]}"
            return iso
    return None


def _add_months_approx(start_iso: str, months: int) -> str:
    y, m, d = int(start_iso[:4]), int(start_iso[5:7]), int(start_iso[8:10])
    total_m = (y * 12 + (m - 1)) + months
    ny = total_m // 12
    nm = (total_m % 12) + 1
    max_d = calendar.monthrange(ny, nm)[1]
    nd = min(d, max_d)
    return f"{ny:04d}-{nm:02d}-{nd:02d}"


def _parse_ym(text: str) -> str | None:
    s = str(text or "").strip()
    if not s:
        return None
    m = re.search(r"(20\d{2})\s*[年./-]\s*(\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"
    m_en = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(20\d{2})\b",
        s,
        re.IGNORECASE,
    )
    if m_en:
        return f"{int(m_en.group(2)):04d}-{_EN_MONTH_MAP[m_en.group(1).lower()]:02d}"
    m_y = re.search(r"(20\d{2})", s)
    if m_y:
        return f"{int(m_y.group(1)):04d}-06"
    return None


def _extract_exam_scores(text: str, exams_out: dict[str, float]):
    s = str(text or "")
    for m in re.finditer(r"(?:ielts|雅思)\s*(?:overall\s*)?[:：]?\s*(\d(?:\.\d)?)", s, re.IGNORECASE):
        val = float(m.group(1))
        if 1.0 <= val <= 9.0:
            exams_out["IELTS"] = max(exams_out.get("IELTS", 0.0), val)
    for m in re.finditer(r"(?:toefl|托福)\s*[:：]?\s*(\d{2,3})", s, re.IGNORECASE):
        val = float(m.group(1))
        if 30 <= val <= 120:
            exams_out["TOEFL"] = max(exams_out.get("TOEFL", 0.0), val)
    for m in re.finditer(r"cet-?6(?:\s*[:：]?\s*(\d{3}))?", s, re.IGNORECASE):
        val = float(m.group(1)) if m.group(1) else 425.0
        exams_out["CET6"] = max(exams_out.get("CET6", 0.0), val)
    for m in re.finditer(r"cet-?4(?:\s*[:：]?\s*(\d{3}))?", s, re.IGNORECASE):
        val = float(m.group(1)) if m.group(1) else 425.0
        exams_out["CET4"] = max(exams_out.get("CET4", 0.0), val)


def _update_lang_dim(lang_rec: dict, dim: str, state: str, level: str, source: str, quote: str):
    """更新单语言单维度（spoken / written），检测正反冲突并保留证据出处。"""
    slot = lang_rec[dim]
    ev = {"source": source, "quote": quote.strip()}
    if state in ("positive", "basic_only"):
        slot["pos_evidence"].append(ev)
        # fluent > basic > beginner
        rank = {"unknown": 0, "none": 0, "beginner": 1, "basic": 2, "fluent": 3}
        if rank.get(level, 0) > rank.get(slot["pos_level"], 0):
            slot["pos_level"] = level
    elif state == "negative":
        slot["neg_evidence"].append(ev)


def _finalize_lang_dim(slot: dict) -> dict:
    has_pos = bool(slot["pos_evidence"])
    has_neg = bool(slot["neg_evidence"])
    if has_pos and has_neg:
        return {
            "state": "conflict",
            "level": "conflict",
            "evidence": slot["pos_evidence"] + slot["neg_evidence"],
        }
    if has_neg:
        return {
            "state": "negative",
            "level": "none",
            "evidence": slot["neg_evidence"],
        }
    if has_pos:
        lvl = slot["pos_level"]
        st = "basic_only" if lvl == "beginner" else "positive"
        return {
            "state": st,
            "level": lvl,
            "evidence": slot["pos_evidence"],
        }
    return {"state": "unknown", "level": "unknown", "evidence": []}


def _parse_language_clause(clause: str, forced_lang: str | None, source_id: str, lang_store: dict, exams_out: dict[str, float]):
    """
    将单条语言子句精细映射到 spoken / written / exams 三维度：
      - IELTS / CET / TOEFL 总分绝不自动推导为 spoken=fluent！仅赋予 written=basic；
      - 明确写「不会X」-> spoken=negative, written=negative；
      - 明确写「初级粤语」-> spoken=basic_only(beginner)；
      - 明确写「口语未确认」-> spoken 保持 unknown，不影响同句已确认的书面阅读能力。
    """
    seg = str(clause or "").strip()
    if not seg:
        return
    _extract_exam_scores(seg, exams_out)
    low = seg.lower()

    # 处理复合句如「粤语、普通话流利」或「明确不会粤语，也不会马来语」
    matched_langs = []
    for canon, aliases in _LANG_ALIASES.items():
        if any(_term_in_text(a, low) for a in aliases):
            matched_langs.append(canon)
    if forced_lang and forced_lang not in matched_langs:
        matched_langs.insert(0, forced_lang)
    if not matched_langs and any(k in low for k in ("ielts", "雅思", "cet-6", "cet6", "cet-4", "cet4", "toefl", "托福")):
        matched_langs.append("English")
    if not matched_langs:
        return

    for canon in matched_langs:
        rec = lang_store.setdefault(canon, {
            "spoken": {"pos_level": "unknown", "pos_evidence": [], "neg_evidence": []},
            "written": {"pos_level": "unknown", "pos_evidence": [], "neg_evidence": []},
        })
        # 若一句内同时提及多门语言，尽量截取与当前语言紧邻的局部片段判断极性
        if re.search(r"未知|未提供|未确认|未確認|待确认|unknown|unconfirmed|not\s+provided", low):
            # 区分「仅口语未确认，但书面可读」（如 "IELTS 6.0，可读技术文档，英文口语流利未确认"）
            if re.search(r"口语[^，。；]{0,6}(?:未确认|未知)|spoken[^,.;]{0,12}unconfirmed", low):
                if re.search(r"可读|阅读|书面|邮件|文档|复现步骤|ielts|雅思|cet|written|read", low):
                    _update_lang_dim(rec, "written", "positive", "basic", source_id, seg)
            continue

        if re.search(r"不会|不會|不懂|无法使用|不能使用|^无$|^無$|none|cannot\s+speak|do\s+not\s+speak|zero", low):
            _update_lang_dim(rec, "spoken", "negative", "none", source_id, seg)
            _update_lang_dim(rec, "written", "negative", "none", source_id, seg)
            continue

        if re.search(r"初级|初級|入门|入門|略懂|beginner|elementary|limited", low):
            _update_lang_dim(rec, "spoken", "basic_only", "beginner", source_id, seg)
            _update_lang_dim(rec, "written", "basic_only", "beginner", source_id, seg)
            continue

        is_spoken_explicit = bool(re.search(r"口语|口頭|口头|通话|spoken|oral|speaking", low))
        is_written_only = bool(re.search(r"书面|書面|阅读|閱讀|可读|邮件|文档|written|reading|email", low)) and not is_spoken_explicit

        if re.search(r"流利|母语|母語|精通|工作语言|fluent|native|proficient|bilingual", low):
            if is_written_only:
                _update_lang_dim(rec, "written", "positive", "fluent", source_id, seg)
            elif is_spoken_explicit:
                _update_lang_dim(rec, "spoken", "positive", "fluent", source_id, seg)
                _update_lang_dim(rec, "written", "positive", "basic", source_id, seg)
            else:
                _update_lang_dim(rec, "spoken", "positive", "fluent", source_id, seg)
                _update_lang_dim(rec, "written", "positive", "fluent", source_id, seg)
            continue

        if is_written_only or re.search(r"基础|基礎|基本|basic|ielts|雅思|cet-?6|cet-?4|toefl", low):
            lvl = "fluent" if (is_written_only and "熟练" in low) else "basic"
            _update_lang_dim(rec, "written", "positive", lvl, source_id, seg)
            continue

        # 单独写「普通话」「粤语沟通」（作为 verified_skills 出现且无负面词）
        if is_spoken_explicit:
            _update_lang_dim(rec, "spoken", "positive", "fluent", source_id, seg)
        elif canon == "Mandarin":
            _update_lang_dim(rec, "spoken", "positive", "fluent", source_id, seg)
            _update_lang_dim(rec, "written", "positive", "fluent", source_id, seg)


def build_candidate_facts(
    education_cards: list[dict],
    user_profile: dict | None = None,
    all_cards: list[dict] | None = None,
    baseline_override: dict | None = None,
    reference_ym: str = "2026-12",
) -> dict:
    """
    构建带来源（provenance）的结构化候选人事实库：
      - 技能五态：`positive` | `basic_only` | `negative` | `unknown` | `conflict`（每项保留证据列表）；
      - 语言三维度：`spoken` / `written` / `exams`（总分绝不冒充流利口语，兴趣爱好绝不冒充语言能力）；
      - 完整时间区间：`available_from` / `available_until` / `implied_available_until` / `max_days_per_week` / `max_months`；
      - 远程三态：`remote_state` (`positive` | `negative` | `unknown`)。
    """
    prof = user_profile or {}
    base = baseline_override or {}
    edu_cards = education_cards or []
    cards = all_cards or []

    # 合并去重卡片列表
    seen_cids: set[str] = set()
    merged_cards: list[dict] = []
    for c in list(edu_cards) + list(cards):
        cid = str(c.get("meta", {}).get("id") or id(c))
        if cid not in seen_cids:
            seen_cids.add(cid)
            merged_cards.append(c)

    edu_blob = "\n".join(
        f"{c['meta'].get('title', '')} {c['meta'].get('org', '')} {c['meta'].get('role', '')} "
        f"{c['meta'].get('period', '')} {c.get('body', '')}"
        for c in edu_cards
    )

    # 1. 最高学历与毕业年月
    has_phd = bool(re.search(r"博士|Ph\.?D|Doctor", edu_blob, re.IGNORECASE))
    has_master = has_phd or bool(re.search(r"硕士|研究生|MSc|M\.S\.|Master|MBA|MPhil", edu_blob, re.IGNORECASE))
    has_bachelor = bool(re.search(r"本科|学士|BSc|B\.S\.|B\.A\.|Bachelor|BBA|BEng", edu_blob, re.IGNORECASE))
    if has_phd:
        degree_level = "phd"
    elif has_master:
        degree_level = "master"
    elif has_bachelor:
        degree_level = "bachelor"
    else:
        degree_level = "unknown"

    grad_yms: list[str] = []
    if base.get("graduation"):
        ym = _parse_ym(base["graduation"])
        if ym:
            grad_yms.append(ym)
    else:
        for c in edu_cards:
            pstr = str(c["meta"].get("period", "")) + " " + str(c.get("body", ""))
            rm = re.findall(r"20\d{2}(?:\.\d{1,2})?\s*[-–—至到]\s*(20\d{2}(?:\.\d{1,2})?)", pstr)
            if rm:
                for end_s in rm:
                    ym = _parse_ym(end_s)
                    if ym:
                        grad_yms.append(ym)
            else:
                ym = _parse_ym(pstr)
                if ym:
                    grad_yms.append(ym)
    grad_ym = max(grad_yms) if grad_yms else None
    grad_year = int(grad_ym[:4]) if grad_ym else None

    # 2. 在读 / 已毕业 / 本科年级 / 最后一学年 / 是否继续升学
    raw_status = str(base.get("education_status") or prof.get("education_status") or "")
    status_corpus = f"{raw_status}\n{edu_blob}"
    if re.search(r"非在读|已毕业|graduated", raw_status, re.IGNORECASE) and not re.search(r"在读硕士|硕士在读", raw_status):
        enrollment_status = "graduated"
    elif re.search(r"在读|enrolled|student", raw_status, re.IGNORECASE):
        enrollment_status = "enrolled"
    elif re.search(r"非在读|已毕业", edu_blob) and not re.search(r"在读|至今", edu_blob):
        enrollment_status = "graduated"
    elif grad_ym:
        enrollment_status = "enrolled" if grad_ym > reference_ym else "graduated"
    else:
        enrollment_status = "unknown"

    grade_map = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
    current_grade: int | None = None
    gm = re.search(r"大([一二三四1234])|本科([一二三四1234])年级|year\s*([1234])\s*undergraduate", status_corpus, re.IGNORECASE)
    if gm:
        g_tok = gm.group(1) or gm.group(2) or gm.group(3)
        current_grade = grade_map.get(g_tok)
    elif re.search(r"senior\s+undergraduate|final[- ]year\s+undergraduate|本科最后一学年", status_corpus, re.IGNORECASE):
        current_grade = 4

    is_final_year_ug: bool | None = None
    if degree_level == "bachelor" and enrollment_status == "enrolled":
        if current_grade is not None:
            is_final_year_ug = (current_grade == 4)
        elif grad_ym and reference_ym:
            ref_y, ref_m = int(reference_ym[:4]), int(reference_ym[5:7])
            acad_start_y = ref_y if ref_m >= 9 else ref_y - 1
            acad_end_min = f"{acad_start_y + 1:04d}-01"
            acad_end_max = f"{acad_start_y + 1:04d}-08"
            is_final_year_ug = (acad_end_min <= grad_ym <= acad_end_max)
    elif degree_level in ("master", "phd") or enrollment_status == "graduated":
        is_final_year_ug = False

    continuing_study: bool | None = None
    if enrollment_status == "enrolled":
        continuing_study = True
    elif re.search(r"未升学|没有继续升学|无继续深造|当前非在读|目前非在读|not\s+continuing|not\s+currently\s+enrolled", status_corpus, re.IGNORECASE):
        continuing_study = False

    # 3. 时间窗口（最早开始日 + 最晚结束日 + 周天数 + 月数）
    domain_blobs = "\n".join(
        str(c.get("body", "")) for c in merged_cards if c.get("meta", {}).get("category") == "domain_profile"
    )
    sched_text = "\n".join([
        str(base.get("start") or ""),
        str(prof.get("available_from") or ""),
        str(prof.get("duration") or ""),
        domain_blobs,
    ])
    available_from = _parse_iso_date(str(base.get("start") or prof.get("available_from") or ""))
    if not available_from:
        m_af = re.search(r"最早\s*(20\d{2}[年./-]\d{1,2}[月./-]\d{1,2}日?)", domain_blobs)
        if m_af:
            available_from = _parse_iso_date(m_af.group(1))

    available_until = _parse_iso_date(str(base.get("end") or base.get("available_until") or ""))
    if not available_until:
        available_until = _parse_end_date_from_text(str(prof.get("duration") or "") + "\n" + domain_blobs, available_from)

    max_months = base.get("max_months")
    if max_months is None:
        dur_nums = [int(x) for x in re.findall(r"(\d+)\s*个月|(\d+)\s*months?", str(prof.get("duration") or ""), re.IGNORECASE) for x in x if x]
        if not dur_nums:
            dur_nums = [int(x) for x in re.findall(r"\d+", str(prof.get("duration") or "")) if int(x) <= 24]
        max_months = max(dur_nums) if dur_nums else None

    implied_available_until = available_until
    if not implied_available_until and available_from and max_months is not None:
        implied_available_until = _add_months_approx(available_from, int(max_months))

    max_days = base.get("max_days")
    if max_days is None:
        day_nums = [int(x) for x in re.findall(r"\d+", str(prof.get("days_per_week") or "")) if 1 <= int(x) <= 7]
        max_days = max(day_nums) if day_nums else None

    # 4. 现场城市与远程三态极性（彻底修复「明确不接受远程」反被匹配为可远程的漏洞！）
    onsite_cities: set[str] = set()
    cannot_onsite_cities: set[str] = set()
    remote_pos = False
    remote_neg = False

    if base.get("can_remote") is False:
        remote_neg = True
    elif base.get("can_remote") is True:
        remote_pos = True

    loc_sources: list[str] = []
    if base.get("work_location"):
        loc_sources.extend(str(x) for x in base["work_location"])
    if prof.get("target_city"):
        loc_sources.extend(re.split(r"[；;、,/|]", str(prof["target_city"])))

    work_auth = str(base.get("work_auth") or "")
    all_loc_check_text = "\n".join(loc_sources + [work_auth, domain_blobs])
    if _REMOTE_NEG_RE.search(all_loc_check_text):
        remote_neg = True

    for ls in loc_sources:
        ls_s = ls.strip()
        if not ls_s:
            continue
        if _REMOTE_NEG_RE.search(ls_s):
            remote_neg = True
            # 同时提取该短语前可能附带的允许现场城市（如 "仅深圳现场，不接受远程"）
            cleaned_city_part = _REMOTE_NEG_RE.sub("", ls_s)
            for canon, aliases in _CITY_ALIASES.items():
                if any(_term_in_text(a, cleaned_city_part) for a in aliases):
                    onsite_cities.add(canon)
            continue
        if _REMOTE_POS_RE.search(ls_s):
            remote_pos = True
        else:
            cc = _canon_city(ls_s)
            if cc:
                onsite_cities.add(cc)

    for canon, aliases in _CITY_ALIASES.items():
        for a in aliases:
            if re.search(rf"(?:不能|不可|无法)(?:在)?{re.escape(a)}[^，。；;\n]{{0,6}}(?:现场|到岗|工作)|{re.escape(a)}[^，。；;\n]{{0,6}}(?:不可到岗|无法现场|不能到岗)", all_loc_check_text, re.IGNORECASE):
                cannot_onsite_cities.add(canon)
                onsite_cities.discard(canon)

    if remote_neg:
        remote_state = "negative"
        can_remote = False
    elif remote_pos:
        remote_state = "positive"
        can_remote = True
    else:
        remote_state = "unknown"
        can_remote = False

    base_cities: set[str] = set(onsite_cities)
    for canon, aliases in _CITY_ALIASES.items():
        if canon not in cannot_onsite_cities:
            for a in aliases:
                if re.search(rf"(?:常住|现居|位于|based\s+in)\s*{re.escape(a)}", domain_blobs, re.IGNORECASE):
                    base_cities.add(canon)

    # 5. 语言三维度（融合 baseline_override + profile + 所有非兴趣卡片行，绝不因 baseline 存在而漏扫卡片中的 "不会日语"！）
    raw_lang_store: dict[str, dict] = {}
    exams_map: dict[str, float] = {}

    if isinstance(base.get("languages"), dict):
        for k, v in base["languages"].items():
            ck = _canon_lang(k)
            for sub in re.split(r"[；;。\n]", str(v)):
                _parse_language_clause(sub, ck, "baseline_override", raw_lang_store, exams_map)

    if prof.get("languages"):
        for sub in re.split(r"[；;。\n]", str(prof["languages"])):
            _parse_language_clause(sub, None, "profile", raw_lang_store, exams_map)

    for c in merged_cards:
        cid = str(c.get("meta", {}).get("id", "card"))
        if c.get("meta", {}).get("category") == "interests":
            continue
        for met in (c.get("meta", {}).get("verified_metrics") or []):
            _extract_exam_scores(str(met), exams_map)
        for sk in (c.get("meta", {}).get("verified_skills") or []):
            sk_s = str(sk)
            if re.search(r"粤语|粵語|普通话|普通話|英语|英語|英文|日语|日語|韩语|韓語|马来语|cantonese|mandarin|english|japanese|korean", sk_s, re.IGNORECASE):
                _parse_language_clause(sk_s, None, f"{cid}:verified_skills", raw_lang_store, exams_map)
        for ln in str(c.get("body", "")).splitlines():
            if re.search(r"兴趣|愛好|爱好|喜欢听|喜歡聽|歌曲|歌单|电影|電影|追剧|动漫", ln):
                continue
            if re.search(r"语言|語言|雅思|IELTS|CET|TOEFL|粤语|粵語|Cantonese|日语|日語|Japanese|韩语|韓語|Korean|马来语|普通话|普通話|Mandarin|英语|英語|英文|English", ln, re.IGNORECASE):
                for sub in re.split(r"[。；;\n]", ln):
                    # 再按逗号切分子句，但保留「粤语、普通话流利」这类并列主语
                    for comma_part in re.split(r"[，,]", sub):
                        _parse_language_clause(comma_part, None, cid, raw_lang_store, exams_map)

    language_details: dict[str, dict] = {}
    legacy_languages: dict[str, str] = {}
    for canon, dims in raw_lang_store.items():
        sp = _finalize_lang_dim(dims["spoken"])
        wr = _finalize_lang_dim(dims["written"])
        language_details[canon] = {"spoken": sp, "written": wr}
        # 兼容摘要字段：仅当 spoken=fluent 时才标为 fluent，绝不把纯书面/IELTS 7.0 标成 fluent！
        if sp["state"] == "conflict" or wr["state"] == "conflict":
            legacy_languages[canon] = "conflict"
        elif sp["state"] == "negative" and wr["state"] in ("negative", "unknown"):
            legacy_languages[canon] = "none"
        elif sp["level"] == "fluent":
            legacy_languages[canon] = "fluent"
        elif sp["level"] == "beginner":
            legacy_languages[canon] = "beginner"
        elif wr["state"] == "positive":
            legacy_languages[canon] = "written_basic"
        else:
            legacy_languages[canon] = "unknown"

    if exams_map and "English" not in language_details:
        ev = [{"source": "verified_metrics", "quote": f"{k} {v}"} for k, v in exams_map.items()]
        language_details["English"] = {
            "spoken": {"state": "unknown", "level": "unknown", "evidence": []},
            "written": {"state": "positive", "level": "basic", "evidence": ev},
        }
        legacy_languages["English"] = "written_basic"

    # 6. 结构化五态技能事实库（带来源与正反极性，严禁整卡无脑搜词！）
    raw_skills: dict[str, dict] = {}

    def _rec_skill(key: str, polarity: str, src: str, quote: str, excluded_subs: list[str] | None = None):
        if not key:
            return
        slot = raw_skills.setdefault(key, {"pos": [], "basic_only": [], "neg": [], "excluded_subs": set()})
        ev = {"source": src, "quote": quote.strip()}
        if polarity == "positive":
            slot["pos"].append(ev)
            parent = SKILL_ONTOLOGY.get(key, {}).get("parent")
            if parent:
                p_slot = raw_skills.setdefault(parent, {"pos": [], "basic_only": [], "neg": [], "excluded_subs": set()})
                p_slot["pos"].append(ev)
        elif polarity == "basic_only":
            slot["basic_only"].append(ev)
            for ex_s in (excluded_subs or []):
                slot["excluded_subs"].add(ex_s)
                ex_slot = raw_skills.setdefault(ex_s, {"pos": [], "basic_only": [], "neg": [], "excluded_subs": set()})
                ex_slot["neg"].append(ev)
        elif polarity == "negative":
            slot["neg"].append(ev)

    for c in merged_cards:
        cid = str(c.get("meta", {}).get("id", "card"))
        # 6a. verified_skills 标签列表
        for sk in (c.get("meta", {}).get("verified_skills") or []):
            sk_str = str(sk).strip()
            if not sk_str:
                continue
            if re.search(r"excel基础筛选", sk_str, re.IGNORECASE):
                _rec_skill("excel", "basic_only", f"{cid}:verified_skills", sk_str)
                continue
            ck = _canon_skill_key(sk_str)
            _rec_skill(ck, "positive", f"{cid}:verified_skills", sk_str)
            for extra_k in _find_skills_in_clause(sk_str):
                _rec_skill(extra_k, "positive", f"{cid}:verified_skills", sk_str)

        # 6b. 正文逐子句极性解析
        for ln in str(c.get("body", "")).splitlines():
            ln_clean = ln.strip().lstrip("-*• ").strip()
            if not ln_clean:
                continue
            # 检查 Excel 显式仅限基础筛选与简单汇总
            if _EXCEL_BASIC_ONLY_RE.search(ln_clean):
                _rec_skill(
                    "excel",
                    "basic_only",
                    cid,
                    ln_clean,
                    excluded_subs=["excel.pivottables", "excel.power_query", "excel.vba"],
                )
            for sent in re.split(r"[。；;！!]", ln_clean):
                for clause in re.split(r"[，,]", sent):
                    cl = clause.strip()
                    if not cl:
                        continue
                    if _EXCEL_BASIC_ONLY_RE.search(cl):
                        continue
                    found_keys = _find_skills_in_clause(cl)
                    if not found_keys:
                        continue
                    neg_m = _NEG_CLAUSE_RE.search(cl)
                    if neg_m:
                        # 区分「前半肯定 + 后半否定」与整子句否定：按否定词位置切分
                        before_neg = cl[:neg_m.start()]
                        after_neg = cl[neg_m.start():]
                        for k_pos in _find_skills_in_clause(before_neg):
                            _rec_skill(k_pos, "positive", cid, cl)
                        for k_neg in _find_skills_in_clause(after_neg):
                            # 若被否定的是高级子技能（如 "不熟悉存储过程"），绝不连坐否定父技能 sql！
                            if k_neg == "sql" and "sql.advanced" in _find_skills_in_clause(after_neg) and not _term_in_text("sql", after_neg):
                                continue
                            _rec_skill(k_neg, "negative", cid, cl)
                    else:
                        for k_pos in found_keys:
                            _rec_skill(k_pos, "positive", cid, cl)

    skill_facts: dict[str, dict] = {}
    positive_skill_tokens: set[str] = set()
    for key, slot in raw_skills.items():
        has_pos = bool(slot["pos"])
        has_basic = bool(slot["basic_only"])
        has_neg = bool(slot["neg"])
        if (has_pos or has_basic) and has_neg:
            # 特例：若 verified_skills 写 "Excel基础筛选" 且正文写 "Excel仅用基础筛选"，均为 basic_only，不算冲突
            skill_facts[key] = {
                "state": "conflict",
                "evidence": slot["pos"] + slot["basic_only"] + slot["neg"],
                "excluded_subskills": sorted(slot["excluded_subs"]),
            }
        elif has_neg:
            skill_facts[key] = {
                "state": "negative",
                "evidence": slot["neg"],
                "excluded_subskills": [],
            }
        elif has_basic and not has_pos:
            skill_facts[key] = {
                "state": "basic_only",
                "evidence": slot["basic_only"],
                "excluded_subskills": sorted(slot["excluded_subs"]),
            }
            positive_skill_tokens.add(key)
        elif has_pos:
            skill_facts[key] = {
                "state": "positive",
                "evidence": slot["pos"],
                "excluded_subskills": [],
            }
            positive_skill_tokens.add(key)

    # 父技能明确 negative 时，向下传递至未显式声明的子技能（例如 "没有Python" -> python.pandas 也为 negative）
    for sk, meta in SKILL_ONTOLOGY.items():
        parent = meta.get("parent")
        if parent and sk not in skill_facts and parent in skill_facts:
            p_fact = skill_facts[parent]
            if p_fact["state"] == "negative":
                skill_facts[sk] = {
                    "state": "negative",
                    "evidence": p_fact["evidence"],
                    "excluded_subskills": [],
                }
            elif p_fact["state"] == "conflict":
                skill_facts[sk] = {
                    "state": "conflict",
                    "evidence": p_fact["evidence"],
                    "excluded_subskills": [],
                }

    # 7. 教育专业纯净文本（仅取教育卡标题/角色/肯定专业句，剥离否定句，防误匹配）
    major_lines: list[str] = []
    for c in edu_cards:
        major_lines.append(str(c["meta"].get("title", "")))
        major_lines.append(str(c["meta"].get("role", "")))
        for tag in (c["meta"].get("domain_tags") or []):
            major_lines.append(str(tag))
        for ln in str(c.get("body", "")).splitlines():
            for cl in re.split(r"[。；;，,]", ln):
                if not _NEG_CLAUSE_RE.search(cl):
                    major_lines.append(cl)
    major_text = "\n".join(major_lines).lower()

    non_edu_cards = [
        c for c in merged_cards
        if c.get("meta", {}).get("category") not in ("interests",)
    ]

    return {
        "enrollment_status": enrollment_status,
        "degree_level": degree_level,
        "current_grade": current_grade,
        "is_final_year_ug": is_final_year_ug,
        "continuing_study": continuing_study,
        "grad_ym": grad_ym,
        "grad_year": grad_year,
        "available_from": available_from,
        "available_until": available_until,
        "implied_available_until": implied_available_until,
        "max_months": int(max_months) if max_months is not None else None,
        "max_days_per_week": int(max_days) if max_days is not None else None,
        "onsite_cities": sorted(onsite_cities),
        "cannot_onsite_cities": sorted(cannot_onsite_cities),
        "base_cities": sorted(base_cities),
        "has_location_pref": bool(onsite_cities or remote_state != "unknown" or cannot_onsite_cities),
        "can_remote": can_remote,
        "remote_state": remote_state,
        "languages": legacy_languages,
        "language_details": language_details,
        "exams": exams_map,
        "skill_facts": skill_facts,
        "verified_skills": positive_skill_tokens,
        "major_text": major_text,
        "evidence_cards": non_edu_cards,
    }


def _collect_tree_leaves(node: dict) -> list[dict]:
    if not isinstance(node, dict):
        return []
    if "op" in node:
        out: list[dict] = []
        for ch in (node.get("children") or []):
            out.extend(_collect_tree_leaves(ch))
        return out
    if "type" in node:
        return [node]
    return []


def _norm_quote_text(s: str) -> str:
    return re.sub(r"[\s`'\"“”‘’*]+", "", str(s or "")).lower()


def _quote_grounded_in_jd(quote: str, jd_norm: str) -> bool:
    qn = _norm_quote_text(quote)
    if not qn or len(qn) < 2:
        return False
    if qn in jd_norm:
        return True
    # 兼容省略号连接的两段真实原文引用
    parts = [p for p in re.split(r"\.{2,}|…+", qn) if len(p) >= 4]
    if parts and all(p in jd_norm for p in parts):
        return True
    return False


_SOFT_PREF_CLAUSE_RE = re.compile(
    r"优先|加分|更佳|非硬性|非必需|不作要求|不限|均可申请|也可申请|非.{0,6}专业也可|"
    r"optional|preferred|advantage|not\s+required|none\s+is\s+required|not\s+essential|not\s+mandatory|helpful|desirable|welcome",
    re.IGNORECASE,
)

_NEG_DISCLAIMER_CLAUSE_RE = re.compile(
    r"不能替代|不可替代|不要求|不需要|alone\s+does\s+not|cannot\s+substitute|no\s+need\s+to\s+meet\s+both|do\s+not\s+meet",
    re.IGNORECASE,
)


def audit_jd_extraction_coverage(jd_text: str, schema: dict) -> list[dict]:
    """
    确定性抽取结构与 JD 原文硬门槛逐项覆盖审计器（Refinement #1）：
      1. 校验 JSON/AST 结构完整性（空 JSON `{}`、非法 op/type、缺失 jd_quote 直接拦截）；
      2. 校验每个叶节点的 `jd_quote` 必须真实源自 `jd_text` 原文，杜绝编造条件；
      3. 逐项核对 `jd_text` 中的硬性要求实体（固定结束日期、多路径分支、硬性语言/考试、硬性工具技能）是否均已在树中有对应叶节点覆盖；
         任何遗漏或 `unparsed_hard_clauses` 均显式转为 `NEEDS_CONFIRMATION`，绝不静默放行。
    """
    issues: list[dict] = []
    if not isinstance(schema, dict) or not schema:
        return [{
            "type": "schema_empty_or_invalid",
            "severity": "medium",
            "status": "needs_confirmation",
            "title": "资格条件抽取为空或格式无效",
            "detail": "资格结构化 JSON 为空，系统拒绝静默放行，需人工确认岗位硬门槛。",
        }]

    root = schema.get("root")
    if not isinstance(root, dict):
        return [{
            "type": "schema_missing_root",
            "severity": "medium",
            "status": "needs_confirmation",
            "title": "资格条件树缺少根节点",
            "detail": "未找到有效的条件树根节点 root，需人工确认岗位硬门槛。",
        }]

    def _validate_node(nd: dict, path: str):
        if not isinstance(nd, dict):
            issues.append({
                "type": "schema_node_invalid",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "资格条件树节点异常",
                "detail": f"节点 {path} 不是合法对象。",
            })
            return
        if "op" in nd:
            op = str(nd.get("op") or "").upper()
            children = nd.get("children")
            if op not in ("AND", "OR") or not isinstance(children, list):
                issues.append({
                    "type": "schema_op_invalid",
                    "severity": "medium",
                    "status": "needs_confirmation",
                    "title": "资格逻辑算子异常",
                    "detail": f"节点 {path} 的逻辑算子 `{op}` 或 children 列表非法。",
                })
                return
            for idx, ch in enumerate(children):
                _validate_node(ch, f"{path}.{op}[{idx}]")
        else:
            ltype = str(nd.get("type") or "")
            if ltype not in ALLOWED_LEAF_TYPES:
                issues.append({
                    "type": "schema_leaf_unknown",
                    "severity": "medium",
                    "status": "needs_confirmation",
                    "title": f"存在未识别的资格条件类型（{ltype or 'empty'}）",
                    "detail": f"节点 {path} 类型不在受控白名单中，需人工确认。",
                })

    _validate_node(root, "root")

    for up in (schema.get("unparsed_hard_clauses") or []):
        up_s = str(up).strip()
        if up_s:
            issues.append({
                "type": "unparsed_hard_clause",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "存在未能结构化解析的硬性条款",
                "detail": f"以下 JD 硬条件需人工核实：{up_s}",
            })

    leaves = _collect_tree_leaves(root)
    has_hard_flag = schema.get("has_hard_requirements", True)

    if not jd_text or not str(jd_text).strip():
        if not leaves and has_hard_flag is not False:
            issues.append({
                "type": "empty_condition_tree",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "资格条件树为空",
                "detail": "条件树未包含任何可核验叶节点，需人工确认。",
            })
        return issues

    jd_norm = _norm_quote_text(jd_text)

    # 校验每个叶节点的 jd_quote 必须真实出现在原文，并拦截将「在读或某年毕业」错误压成单个带 grad_ym_max 的 any 节点
    if not schema.get("_legacy_upgraded"):
        for lf in leaves:
            q = str(lf.get("jd_quote") or "").strip()
            if not q or not _quote_grounded_in_jd(q, jd_norm):
                issues.append({
                    "type": "ungrounded_jd_quote",
                    "severity": "medium",
                    "status": "needs_confirmation",
                    "title": f"条件节点原文引用待核实（{lf.get('type')}）",
                    "detail": f"抽取节点引用「{q[:60]}」未能与 JD 原文精确对齐，需人工复核。",
                })
            if (
                lf.get("type") == "enrollment_status"
                and str(lf.get("enrollment") or "any").lower() == "any"
                and lf.get("grad_ym_max")
                and re.search(r"在读|当前学生|student|enrolled", q, re.IGNORECASE)
                and re.search(r"毕业|graduate", q, re.IGNORECASE)
            ):
                issues.append({
                    "type": "collapsed_enrolled_and_grad_or",
                    "severity": "medium",
                    "status": "needs_confirmation",
                    "title": "「在读或某年毕业」被错误合并为单一毕业上限节点",
                    "detail": f"条款「{q[:60]}」须拆为 OR(enrolled 无毕业上限, graduated 限定毕业年份)，不可对在读生施加 grad_ym_max={lf.get('grad_ym_max')}。",
                })

    # 抽取 JD 中的硬性句子/子句（兼容中英文句号切分），核对关键硬门槛实体是否遗漏
    req_lines: list[str] = []
    in_req_block = False
    for raw_ln in str(jd_text).splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if re.match(r"^(?:任职要求|岗位要求|资格要求|硬性要求|硬性语言要求|安排|申请人须|本岗位仅|必须|必需|Requirements?|Eligibility|Availability|Hard\s+requirement|Required|Applicants\s+must)", ln, re.IGNORECASE):
            in_req_block = True
        if in_req_block or re.search(r"必须|必需|须|仅接受|仅面向|只招|硬性|must\b|required\b|mandatory\b|only\b|cannot\s+be\s+considered", ln, re.IGNORECASE):
            req_lines.append(ln)

    hard_subclauses: list[str] = []
    for ln in req_lines:
        for sent in re.split(r"[。；;]|(?<!\d)\.(?=\s+[A-Z]|\s*$)", ln):
            s = sent.strip()
            if not s:
                continue
            # 剔除「not required / none is required / 非硬性」后再看是否仍含真实硬门槛词
            s_without_neg_req = re.sub(
                r"(?:not|none\s+is|neither\s+is|non-?)\s*(?:required|mandatory|essential)|非硬性|非必需|不作要求",
                "",
                s,
                flags=re.IGNORECASE,
            )
            has_real_hard = bool(
                re.search(r"必须|必需|须|仅接受|仅面向|只招|硬性|must\b|required\b|mandatory\b", s_without_neg_req, re.IGNORECASE)
            )
            if _SOFT_PREF_CLAUSE_RE.search(s) and not has_real_hard:
                continue
            hard_subclauses.append(s)

    if hard_subclauses and not leaves:
        issues.append({
            "type": "missing_all_hard_clauses",
            "severity": "medium",
            "status": "needs_confirmation",
            "title": "JD 含硬性要求但条件树为空",
            "detail": f"检测到硬性条款（如「{hard_subclauses[0][:50]}」），但条件树未抽出任何节点。",
        })
        return issues

    # (a) 审计固定结束日期覆盖（如 "连续工作至4月9日" / "through 31 May 2027" / "持续至4月2日"）
    end_date_Leaves = [
        lf for lf in leaves
        if (lf.get("type") == "work_window" and lf.get("required_end_date"))
        or (lf.get("type") == "phased_attendance" and any(p.get("end_date") for p in (lf.get("phases") or [])))
    ]
    for sc in hard_subclauses:
        if re.search(r"(?:连续工作至|持续至|工作至)\s*\d{1,2}月\d{1,2}日|(?:through|until)\s+\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2}|leaving\s+before\s+\d{1,2}", sc, re.IGNORECASE):
            if not end_date_Leaves:
                issues.append({
                    "type": "missing_end_date_clause",
                    "severity": "medium",
                    "status": "needs_confirmation",
                    "title": "JD 固定结束日期门槛未被完整抽取",
                    "detail": f"原文要求完整覆盖结束日期（「{sc[:60]}」），但条件树缺少 required_end_date。",
                })
                break

    # (b) 审计硬性语言与考试分支覆盖（如 N05 香港粤语/深圳普通话、N06 IELTS 6.5 / Cantonese）
    tree_langs = {_canon_lang(lf.get("language", "")) for lf in leaves if lf.get("type") == "language"}
    tree_exams = {str(lf.get("exam", "")).upper() for lf in leaves if lf.get("type") == "exam_score"}
    for sc in hard_subclauses:
        for sub_comma in re.split(r"[，,]", sc):
            part = sub_comma.strip()
            if not part or _SOFT_PREF_CLAUSE_RE.search(part) or _NEG_DISCLAIMER_CLAUSE_RE.search(part):
                continue
            for canon_l, aliases in _LANG_ALIASES.items():
                if any(_term_in_text(a, part) for a in aliases):
                    if re.search(r"流利|口语|口頭|书面|書面|阅读|必须|必需|须|硬性|fluent|spoken|written|required|mandatory|must", part, re.IGNORECASE):
                        if canon_l not in tree_langs:
                            issues.append({
                                "type": "missing_language_clause",
                                "severity": "medium",
                                "status": "needs_confirmation",
                                "title": f"JD 语言门槛可能漏抽（{canon_l}）",
                                "detail": f"原文提及硬性语言条件「{part[:60]}」，但条件树未包含 {canon_l} 节点。",
                            })
            if re.search(r"(?:ielts|雅思)[^.;。；]{0,24}\d(?:\.\d)?", part, re.IGNORECASE) and "IELTS" not in tree_exams:
                issues.append({
                    "type": "missing_exam_clause",
                    "severity": "medium",
                    "status": "needs_confirmation",
                    "title": "JD 雅思分数门槛可能漏抽（IELTS）",
                    "detail": f"原文提及「{part[:60]}」，但条件树未包含 IELTS 分数节点。",
                })

    # (c) 审计硬性工具技能覆盖（如 N03 乙路径 Python 测试脚本、N04 Power BI / Figma、N07 SQL / pandas、N08 PivotTables / Power Query）
    tree_skill_text = " ".join(
        f"{lf.get('skill_name', '')} {lf.get('sub_capability', '')} {lf.get('requirement_desc', '')} {lf.get('required_tool', '')}"
        for lf in leaves
        if lf.get("type") in ("skill", "practical_evidence")
    ).lower()
    watched_hard_tools = [
        ("sql", ["sql"]),
        ("pandas", ["pandas"]),
        ("python", ["python"]),
        ("power bi", ["power bi", "powerbi"]),
        ("figma", ["figma"]),
        ("photoshop", ["photoshop"]),
        ("pivottables", ["pivottables", "pivot table", "透视表"]),
        ("power query", ["power query"]),
    ]
    for sc in hard_subclauses:
        for sub_comma in re.split(r"[，,]", sc):
            part = sub_comma.strip()
            if not part or _SOFT_PREF_CLAUSE_RE.search(part) or _NEG_DISCLAIMER_CLAUSE_RE.search(part):
                continue
            for label, toks in watched_hard_tools:
                if any(_term_in_text(t, part) for t in toks):
                    if not any(_term_in_text(t, tree_skill_text) for t in toks):
                        issues.append({
                            "type": "missing_skill_clause",
                            "severity": "medium",
                            "status": "needs_confirmation",
                            "title": f"JD 技能门槛可能漏抽（{label}）",
                            "detail": f"原文硬条件提及「{part[:60]}」，但条件树未包含 `{label}` 节点。",
                        })

    return issues


_EXTRACTION_PROMPT_TEMPLATE = """你是严谨的招聘资格硬门槛递归条件树解析器。请从下方【岗位 JD】中**只抽取明确属于硬性门槛（Must-Have）的资格条件**，构建精准的 `AND / OR` 条件树 JSON。

【绝对解析铁律】
1. **严格剔除软偏好**：凡带有「优先、加分、更佳、非硬性、非必需、不作要求、不限、optional、preferred、advantage、not required、not essential、helpful、desirable」的条件，**绝对禁止放入条件树**！
2. **用递归 `AND / OR` 完整保留路径绑定与嵌套逻辑（绝不把分支条件压平到全局！）**：
   - **「在读或某年毕业」必须拆为 `OR` 下的 2 个 `enrollment_status` 叶节点**：例如「在读或2026年毕业均可」「当前学生或2026年毕业」「Students or 2026 graduates」→ `{{"op":"OR","children":[{{"type":"enrollment_status","enrollment":"enrolled","allowed_degrees":[],"grad_ym_min":null,"grad_ym_max":null,...}}, {{"type":"enrollment_status","enrollment":"graduated","allowed_degrees":[],"grad_ym_min":"2026-01","grad_ym_max":"2026-12",...}}]}}`！**严禁写成单个 `"enrollment":"any"` 并填 `"grad_ym_max":"2026-12"`（那会把 2027/2028 届在读生误判为毕业太晚！）**。
   - 双路径任职（如「甲：本科在读+商分/统计专业；乙：2026已毕业+非在读+电子/计算机专业+会用Python编写测试脚本」）→ 外层 `OR` 包含两个 `AND` 子树，每个路径内的学历、在读、专业、技能严格留在各自 `AND` 分支内！
   - 嵌套工具组合（如 `either (a) both Excel and Power BI, or (b) Figma`）→ `{{"op":"OR","children":[{{"op":"AND","children":[skill(Excel), skill(Power BI)]}}, skill(Figma)]}}`。
   - 城市配套语言（如「香港现场须流利粤语口语；深圳现场只要求流利普通话」）→ `{{"op":"OR","children":[{{"op":"AND","children":[location(onsite,["香港"]), language(Cantonese,spoken,fluent)]}}, {{"op":"AND","children":[location(onsite,["深圳"]), language(Mandarin,spoken,fluent)]}}]}}`。
   - 语言与考试组合（如 `fluent Mandarin AND (fluent spoken Cantonese OR IELTS overall >= 6.5)`）→ `AND` 下挂 `language(Mandarin,spoken,fluent)` 与 `OR(language(Cantonese,spoken,fluent), exam_score(IELTS,6.5))`。
3. **完整捕获时间区间、固定结束日与阶段出勤**：
   - 若项目有明确起止区间且要求全程在岗（如「2027年1月10日统一开始，须连续工作至4月9日」「from 1 February through 31 May 2027... entire period」「2027年2月1日至5月31日」），必须在 `work_window` 同时填写 `latest_start_date`（如 `"2027-01-10"` / `"2027-02-01"`）和 `required_end_date`（如 `"2027-04-09"` / `"2027-05-31"`）！
   - 若要求「2027年1月3日至2月1日间入职，至少3个月」（弹性入职窗口、无固定结束日），则 `latest_start_date: "2027-02-01"`, `required_end_date: null`, `min_months: 3`。
   - 若存在分阶段出勤（如「2027年1月3日至1月7日深圳现场连续5个工作日培训，1月8日起至4月2日可远程每周3天」），使用 `phased_attendance` 节点完整列出两个阶段！
4. **精确区分语言维度（`modality`）与考试分数（`exam_score`）**：
   - 要求口语通话/现场口头沟通 → `modality: "spoken"`, `min_level: "fluent"`；
   - 要求书面读写/阅读英文文档/写基础邮件 → `modality: "written"`, `min_level: "basic"`；
   - 既要求流利口语又要求阅读业务资料（如「流利日语口语并能阅读日语业务资料」）→ 拆成 2 个 `language` 叶节点（1 个 `spoken` + `fluent`，1 个 `written` + `basic`）；
   - 标准化考试分数门槛（如 `IELTS >= 6.5`）→ 必须用 `exam_score` 叶节点（`exam: "IELTS"`, `min_score: 6.5`）；
   - 斜杠或“或”并列的工作语言（如「普通话/英语可工作」）表示满足其一即可，必须放入 `OR` 节点，切勿写成 `AND`；而「普通话或英文不能替代粤语 / cannot substitute」是对硬门槛的排他解释，切勿把被排除的替代项抽成硬条件！
5. **精确区分本科年级、最后一学年与毕业未升学**：
   - 「仅面向正在读本科最后一学年的学生」→ `enrollment_status` 设 `enrollment: "enrolled"`, `allowed_degrees: ["bachelor"]`, `final_year_undergrad_only: true`；
   - 「2026年1月至12月已取得学士学位、现在没有继续升学」→ `enrollment: "graduated"`, `allowed_degrees: ["bachelor"]`, `grad_ym_min: "2026-01"`, `grad_ym_max: "2026-12"`, `no_continuing_study: true`；
   - 「预期毕业在 2027年9月1日至2028年8月31日之间的本科在读生」→ `enrollment: "enrolled"`, `allowed_degrees: ["bachelor"]`, `grad_ym_min: "2027-09"`, `grad_ym_max: "2028-08"`。
6. **精确区分「工具子能力 (`skill`)」与「具体项目/数量实操证据 (`practical_evidence`)」**：
   - 工具或子功能要求（如 `Excel PivotTables`、`Power Query`、`SQL SELECT/JOIN/GROUP BY`、`Python pandas`、`Python编写测试脚本`）→ 用 `skill` 叶节点（`skill_name: "Excel"`, `sub_capability: "PivotTables"`）；
   - 要求做过某类具体产出或达到某数量门槛（如「做过电子表格运营报表 / 收集过内容账号数据 / 用脚本记录过设备日志 三选一」，或「用Figma完成可点击原型并组织不少于5人试用 OR 编写过不少于15项软件自动化检查」）→ 用 `practical_evidence` 叶节点（填入 `requirement_desc`, 可选 `required_tool`, 可选 `min_count` 整数）。
7. **每个叶节点必须附带 `jd_quote`（直接摘自 JD 原文的真实连续原句片段，严禁改写编造！）**。若遇到极特殊无法用以下 9 类叶节点表达的硬性要求，放入顶层 `"unparsed_hard_clauses": ["原文句子"]`。

【允许的 9 类叶节点格式参考】
- `{{"type":"enrollment_status","enrollment":"enrolled|graduated|any","allowed_degrees":["bachelor","master","phd"],"specific_grade":null,"final_year_undergrad_only":false,"no_continuing_study":false,"grad_ym_min":null,"grad_ym_max":null,"excluded_grad_years":[],"jd_quote":"原文片段"}}`
- `{{"type":"location","mode":"onsite|remote","allowed_cities":["香港","深圳"],"jd_quote":"原文片段"}}`
- `{{"type":"work_window","latest_start_date":"YYYY-MM-DD或null","required_end_date":"YYYY-MM-DD或null","min_days_per_week":3,"min_months":3,"jd_quote":"原文片段"}}`
- `{{"type":"phased_attendance","phases":[{{"start_date":"2027-01-03","end_date":"2027-01-07","mode":"onsite","allowed_cities":["深圳"],"min_days_per_week":5}},{{"start_date":"2027-01-08","end_date":"2027-04-02","mode":"remote","allowed_cities":[],"min_days_per_week":3}}],"jd_quote":"原文片段"}}`
- `{{"type":"language","language":"Cantonese|Mandarin|English|Japanese|Korean","modality":"spoken|written","min_level":"fluent|basic","jd_quote":"原文片段"}}`
- `{{"type":"exam_score","exam":"IELTS|TOEFL|CET6|CET4","min_score":6.5,"jd_quote":"原文片段"}}`
- `{{"type":"skill","skill_name":"Excel","sub_capability":"PivotTables或null","min_level":"basic|practical","jd_quote":"原文片段"}}`
- `{{"type":"major","allowed_majors":["电子信息","计算机"],"jd_quote":"原文片段"}}`
- `{{"type":"practical_evidence","requirement_desc":"使用Figma完成可点击原型并实际组织不少于5人进行任务试用","required_tool":"Figma或null","min_count":5,"jd_quote":"原文片段"}}`

请只输出严格合法的 JSON 对象：
{{
  "has_hard_requirements": true,
  "root": {{
    "op": "AND",
    "children": [ ... ]
  }},
  "unparsed_hard_clauses": []
}}

【岗位 JD】
{jd_text}
"""


def _merge_stats(st1: dict, st2: dict | None) -> dict:
    if not st2:
        return st1
    out = dict(st1)
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        out[k] = int(out.get(k, 0)) + int(st2.get(k, 0))
    out["latency_sec"] = round(float(out.get("latency_sec", 0.0)) + float(st2.get("latency_sec", 0.0)), 2)
    out["cost_usd"] = round(float(out.get("cost_usd", 0.0)) + float(st2.get("cost_usd", 0.0)), 6)
    out["coverage_repair_used"] = True
    return out


def extract_jd_hard_requirements(jd_text: str, provider: str = "deepseek") -> tuple[dict, dict]:
    """
    抽取递归 `AND / OR` 硬门槛条件树，并执行确定性覆盖自检：
    若第一遍抽取漏掉了 JD 原文已识别出的硬门槛子句或 `jd_quote` 失配，自动基于原文缺口补齐 1 次；
    仍未覆盖项将由下游评估器确定性转为 `NEEDS_CONFIRMATION`。
    """
    res = call_llm(
        prompt=_EXTRACTION_PROMPT_TEMPLATE.format(jd_text=jd_text),
        system_prompt="你是精准的 JD 资格硬门槛递归条件树解析器，严格区分硬门槛与软偏好，只输出合法 JSON。",
        provider=provider,
        temperature=0.0,
    )
    m = re.search(r"\{.*\}", res["text"], re.S)
    if not m:
        raise ValueError(f"资格硬门槛抽取未返回合法 JSON: {res['text'][:300]}")
    schema = json.loads(m.group())
    stats = {k: v for k, v in res.items() if k != "text"}

    cov_issues = audit_jd_extraction_coverage(jd_text, schema)
    if cov_issues:
        issue_lines = "\n".join(f"- {it['title']}: {it['detail']}" for it in cov_issues)
        repair_prompt = f"""你在上一遍抽取【岗位 JD】的条件树时，确定性覆盖审计发现了以下遗漏或引用偏差：
{issue_lines}

请对照【岗位 JD】原文修正条件树 JSON：
1. 补齐遗漏的硬门槛分支/节点，确保每条硬条件都有精准叶节点；
2. 确保每个叶节点的 `jd_quote` 都是【岗位 JD】中的**原文连续子串**（一字不改）；
3. 严禁把“优先/加分/preferred/optional/helpful”软偏好写进条件树。只输出修正后的完整 JSON。

【上一遍 JSON】
{json.dumps(schema, ensure_ascii=False, indent=2)}

【岗位 JD】
{jd_text}
"""
        res2 = call_llm(
            prompt=repair_prompt,
            system_prompt="你是严谨的条件树修正器，确保 100% 覆盖 JD 硬条件且 jd_quote 精确匹配原文，只输出合法 JSON。",
            provider=provider,
            temperature=0.0,
        )
        m2 = re.search(r"\{.*\}", res2["text"], re.S)
        st2 = {k: v for k, v in res2.items() if k != "text"}
        stats = _merge_stats(stats, st2)
        if m2:
            try:
                schema2 = json.loads(m2.group())
                if len(audit_jd_extraction_coverage(jd_text, schema2)) <= len(cov_issues):
                    schema = schema2
            except Exception:
                pass

    return schema, stats


def _upgrade_legacy_flat_schema(flat: dict) -> dict | None:
    """兼容旧版 V2.2 扁平单元测试 Schema（仅当非空且含有效旧字段时转换；空 `{}` 绝不转换，必须判待确认！）。"""
    legacy_keys = {
        "status_or_clauses", "location", "start_date_latest", "min_days_per_week",
        "min_months", "hard_languages", "hard_skills", "hard_skill_or_groups", "hard_majors",
    }
    if not isinstance(flat, dict) or "root" in flat or not (set(flat.keys()) & legacy_keys):
        return None

    children: list[dict] = []
    st_clauses = flat.get("status_or_clauses") or []
    if st_clauses:
        or_kids = []
        for cl in st_clauses:
            or_kids.append({
                "type": "enrollment_status",
                "enrollment": cl.get("enrollment", "any"),
                "allowed_degrees": cl.get("allowed_degrees") or [],
                "specific_grade": cl.get("specific_grade"),
                "final_year_undergrad_only": bool(cl.get("final_year_undergrad_only", False)),
                "no_continuing_study": bool(cl.get("no_continuing_study", False)),
                "grad_ym_min": cl.get("grad_ym_min"),
                "grad_ym_max": cl.get("grad_ym_max"),
                "excluded_grad_years": cl.get("excluded_grad_years") or [],
                "jd_quote": "legacy_status_clause",
            })
        children.append(or_kids[0] if len(or_kids) == 1 else {"op": "OR", "children": or_kids})

    loc = flat.get("location") or {}
    loc_mode = str(loc.get("mode") or "any").lower()
    if loc_mode in ("onsite", "remote"):
        children.append({
            "type": "location",
            "mode": loc_mode,
            "allowed_cities": loc.get("allowed_cities") or [],
            "jd_quote": "legacy_location",
        })

    if any(flat.get(k) is not None for k in ("start_date_latest", "min_days_per_week", "min_months")):
        children.append({
            "type": "work_window",
            "latest_start_date": flat.get("start_date_latest"),
            "required_end_date": flat.get("required_end_date"),
            "min_days_per_week": flat.get("min_days_per_week"),
            "min_months": flat.get("min_months"),
            "jd_quote": "legacy_work_window",
        })

    for hl in (flat.get("hard_languages") or []):
        if isinstance(hl, dict) and hl.get("language"):
            req_lvl = str(hl.get("required_level") or "fluent").lower()
            children.append({
                "type": "language",
                "language": hl["language"],
                "modality": hl.get("modality") or ("written" if req_lvl == "basic" else "spoken"),
                "min_level": "basic" if req_lvl == "basic" else "fluent",
                "jd_quote": "legacy_language",
            })

    for sk in (flat.get("hard_skills") or []):
        if str(sk).strip():
            children.append({
                "type": "skill",
                "skill_name": str(sk).strip(),
                "sub_capability": None,
                "min_level": "basic",
                "jd_quote": "legacy_skill",
            })

    for grp in (flat.get("hard_skill_or_groups") or []):
        clean_g = [str(x).strip() for x in (grp or []) if str(x).strip()]
        if clean_g:
            children.append({
                "op": "OR",
                "children": [
                    {"type": "skill", "skill_name": x, "sub_capability": None, "min_level": "basic", "jd_quote": "legacy_skill_or"}
                    for x in clean_g
                ],
            })

    hm = [str(m).strip() for m in (flat.get("hard_majors") or []) if str(m).strip()]
    if hm:
        children.append({
            "type": "major",
            "allowed_majors": hm,
            "jd_quote": "legacy_major",
        })

    if not children:
        return None
    return {
        "has_hard_requirements": True,
        "_legacy_upgraded": True,
        "root": {"op": "AND", "children": children},
        "unparsed_hard_clauses": [],
    }


def _major_matches(allowed_majors: list[str], major_text: str) -> bool:
    """严格词边界专业匹配：彻底杜绝 'ai' 误匹配 'retail' 或 'cs' 误匹配 'statistics'。"""
    m_low = (major_text or "").lower()
    if not m_low.strip():
        return False
    for hm in allowed_majors:
        h_low = str(hm).strip().lower()
        if not h_low:
            continue
        if _term_in_text(h_low, m_low):
            return True
        for grp in _MAJOR_SYNONYM_GROUPS:
            if any(_term_in_text(g, h_low) or _term_in_text(h_low, g) for g in grp):
                if any(_term_in_text(g, m_low) for g in grp):
                    return True
    return False


def _locate_practical_evidence_batch(
    ev_leaves: list[dict],
    cand: dict,
    provider: str = "deepseek",
    allow_llm: bool = True,
) -> tuple[dict[int, dict], dict]:
    """
    针对 `practical_evidence` 叶节点在候选人事实卡中定位真实证据片段：
      - 模型只负责跨语言/同义定位 `card_id` + `verbatim_quote` + `observed_count`；
      - Python 强制执行原文子串核对（防幻觉）与 `int(observed_count) >= int(min_count)` 确定性比较！
    """
    cards = cand.get("evidence_cards") or []
    card_text_map: dict[str, str] = {}
    compact_cards = []
    for c in cards:
        cid = str(c.get("meta", {}).get("id", ""))
        if not cid:
            continue
        full_c = (
            f"{c['meta'].get('title', '')} | {c['meta'].get('role', '')}\n"
            f"verified_skills: {', '.join(str(x) for x in (c['meta'].get('verified_skills') or []))}\n"
            f"verified_metrics: {', '.join(str(x) for x in (c['meta'].get('verified_metrics') or []))}\n"
            f"{c.get('body', '')}"
        )
        card_text_map[cid] = full_c
        compact_cards.append({"card_id": cid, "content": full_c})

    results: dict[int, dict] = {}
    if not ev_leaves:
        return results, {"cost_usd": 0.0}

    # 零 API 模式回退（供纯离线单测使用）：在卡片中做确定性工具 + 数量核对
    if not allow_llm or not compact_cards:
        for idx, lf in enumerate(ev_leaves):
            req_tool = str(lf.get("required_tool") or "").strip()
            min_cnt = lf.get("min_count")
            desc = str(lf.get("requirement_desc") or "")
            matched_rec = None
            for cid, ctxt in card_text_map.items():
                if req_tool and not _term_in_text(req_tool, ctxt):
                    continue
                if min_cnt is not None:
                    nums = [int(n) for n in re.findall(r"\d+", ctxt)]
                    valid_nums = [n for n in nums if n >= int(min_cnt) and not (2018 <= n <= 2035)]
                    if valid_nums and any(tok in ctxt.lower() for tok in re.findall(r"[a-z]{4,}|[\u4e00-\u9fff]{2}", desc.lower())):
                        matched_rec = {"status": "matched", "card_id": cid, "observed_count": max(valid_nums), "quote": ctxt[:80]}
                        break
                elif req_tool and _term_in_text(req_tool, ctxt):
                    matched_rec = {"status": "matched", "card_id": cid, "observed_count": None, "quote": ctxt[:80]}
                    break
            results[idx] = matched_rec or {"status": "unrecorded"}
        return results, {"cost_usd": 0.0}

    items_payload = [
        {
            "leaf_index": idx,
            "requirement_desc": lf.get("requirement_desc", ""),
            "required_tool": lf.get("required_tool"),
            "min_count": lf.get("min_count"),
            "jd_quote": lf.get("jd_quote", ""),
        }
        for idx, lf in enumerate(ev_leaves)
    ]
    prompt = f"""你是严谨的事实库证据定位器。请针对下方每一项【实操证据要求】，在【候选人事实卡】中查找是否存在**直接、真实的实操证据**。

【严格判定准则】
1. `status`:
   - `"matched"`: 某张事实卡中明确做过该类实操工作（允许学术课程、个人项目、志愿活动或实习；跨语种同义描述如 `preparing a spreadsheet-based operational report` 对应 `用 Excel 制作每周异常汇总/缺货看板`、`collecting performance metrics for a content account` 对应 `通过账号后台记录播放评论和关注数`、`documenting device logs with a script` 对应 `使用Python整理串口日志记入测试表` 均算匹配）；
   - `"explicitly_negated"`: 候选人事实卡中**明确声明从未做过/完全没有该项经历**；
   - `"unrecorded"`: 事实卡中未记录对应实操证据（或数量不足且无其他记录）。
2. 当 `status == "matched"` 时：
   - `card_id` 必须填写真实存在的卡片 ID；
   - `verbatim_quote` **必须一字不改摘抄该卡片 `content` 中的连续原文片段**（严禁改写！）；
   - 若该要求有数量门槛（`min_count` 非空，如 `>=5人试用` 或 `>=15项自动化检查`），请从该卡片原文片段中提取真实完成整数填入 `observed_count`（不要自己比较大小，如实填原文数字！）。

请只输出严格合法 JSON：
{{
  "matches": [
    {{
      "leaf_index": 0,
      "status": "matched | explicitly_negated | unrecorded",
      "card_id": "卡片id或null",
      "verbatim_quote": "一字不改的卡片原文子串或空字符串",
      "observed_count": null
    }}
  ]
}}

【实操证据要求】
{json.dumps(items_payload, ensure_ascii=False, indent=2)}

【候选人事实卡】
{json.dumps(compact_cards, ensure_ascii=False, indent=2)}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是零幻觉的证据原文定位器，只返回卡片中真实存在的原文子串与观测整数，只输出合法 JSON。",
        provider=provider,
        temperature=0.0,
    )
    stats = {k: v for k, v in res.items() if k != "text"}
    m = re.search(r"\{.*\}", res["text"], re.S)
    parsed_matches = []
    if m:
        try:
            parsed_matches = json.loads(m.group()).get("matches") or []
        except Exception:
            parsed_matches = []

    raw_by_idx = {int(it["leaf_index"]): it for it in parsed_matches if isinstance(it, dict) and "leaf_index" in it}
    for idx, lf in enumerate(ev_leaves):
        it = raw_by_idx.get(idx) or {}
        st = str(it.get("status") or "unrecorded")
        cid = str(it.get("card_id") or "")
        quote = str(it.get("verbatim_quote") or "").strip()
        obs = it.get("observed_count")
        min_cnt = lf.get("min_count")
        req_tool = str(lf.get("required_tool") or "").strip()

        if st == "matched":
            c_txt = card_text_map.get(cid, "")
            # Python 铁面核验 1：卡片必须存在且 verbatim_quote 必须是卡片真实子串！
            if not c_txt or not _quote_grounded_in_jd(quote, _norm_quote_text(c_txt)):
                results[idx] = {"status": "unrecorded"}
                continue
            # Python 铁面核验 2：若指定了必备工具（如 Figma），候选人该工具不能是 negative 且卡片须涉及该工具
            if req_tool:
                ck = _canon_skill_key(req_tool)
                if cand.get("skill_facts", {}).get(ck, {}).get("state") == "negative" or not _term_in_text(req_tool, c_txt):
                    results[idx] = {"status": "unrecorded"}
                    continue
            # Python 铁面核验 3：若指定了数量门槛（如 >=5 或 >=15），由 Python 核验数字在原文中且 >= min_count！
            if min_cnt is not None:
                try:
                    obs_int = int(obs)
                except (TypeError, ValueError):
                    results[idx] = {"status": "unrecorded"}
                    continue
                if str(obs_int) not in quote and str(obs_int) not in c_txt:
                    results[idx] = {"status": "unrecorded"}
                    continue
                if obs_int < int(min_cnt):
                    results[idx] = {"status": "unrecorded"}
                    continue
            results[idx] = {"status": "matched", "card_id": cid, "quote": quote, "observed_count": obs}
        elif st == "explicitly_negated":
            c_txt = card_text_map.get(cid, "")
            if c_txt and quote and _quote_grounded_in_jd(quote, _norm_quote_text(c_txt)) and _NEG_CLAUSE_RE.search(quote):
                results[idx] = {"status": "explicitly_negated", "card_id": cid, "quote": quote}
            else:
                results[idx] = {"status": "unrecorded"}
        else:
            results[idx] = {"status": "unrecorded"}

    return results, stats


def _eval_leaf(leaf: dict, cand: dict, ev_cache: dict[int, dict], leaf_id_map: dict[int, int]) -> dict:
    """
    评估单个强类型叶节点，返回:
      {"verdict": "PASS" | "FAIL" | "NEEDS_CONFIRMATION", "failed": [...], "confirm": [...], "passed": [...]}
    """
    ltype = str(leaf.get("type") or "")

    def _pass(msg: str) -> dict:
        return {"verdict": "PASS", "failed": [], "confirm": [], "passed": [msg]}

    def _fail(wtype: str, title: str, detail: str) -> dict:
        return {
            "verdict": "FAIL",
            "failed": [{"type": wtype, "severity": "high", "status": "fail", "title": title, "detail": detail}],
            "confirm": [],
            "passed": [],
        }

    def _unk(wtype: str, title: str, detail: str) -> dict:
        return {
            "verdict": "NEEDS_CONFIRMATION",
            "failed": [],
            "confirm": [{"type": wtype, "severity": "medium", "status": "needs_confirmation", "title": title, "detail": detail}],
            "passed": [],
        }

    # 1. 在读 / 学历 / 年级 / 届别 / 未升学
    if ltype == "enrollment_status":
        fails: list[str] = []
        unks: list[str] = []

        req_enr = str(leaf.get("enrollment") or "any").lower()
        cand_enr = cand.get("enrollment_status", "unknown")
        if req_enr in ("enrolled", "graduated"):
            if cand_enr == "unknown":
                unks.append(f"需确认在读/毕业状态（要求 {req_enr}）")
            elif cand_enr != req_enr:
                fails.append(f"在读状态不符（要求 {req_enr}，候选人为 {cand_enr}）")

        allowed_deg = [str(d).lower() for d in (leaf.get("allowed_degrees") or []) if str(d).strip()]
        cand_deg = cand.get("degree_level", "unknown")
        if allowed_deg:
            if cand_deg == "unknown":
                unks.append(f"需确认学历层次（要求 {'/'.join(allowed_deg)}）")
            elif cand_deg not in allowed_deg:
                fails.append(f"学历不符（要求 {'/'.join(allowed_deg)}，候选人为 {cand_deg}）")

        req_grade_raw = leaf.get("specific_grade")
        req_grade = None
        if isinstance(req_grade_raw, int):
            req_grade = req_grade_raw
        elif req_grade_raw is not None:
            s_rg = str(req_grade_raw).strip()
            if s_rg.isdigit():
                req_grade = int(s_rg)
            else:
                m_rg = re.search(r"([一二三四1234])", s_rg)
                if m_rg:
                    req_grade = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}.get(m_rg.group(1))
        if req_grade is not None:
            if cand_deg in ("master", "phd"):
                fails.append(f"年级不符（仅限本科大{req_grade}，候选人为研究生）")
            elif cand.get("current_grade") is None:
                unks.append(f"需确认当前本科年级是否为大{req_grade}")
            elif int(cand["current_grade"]) != int(req_grade):
                fails.append(f"年级不符（要求大{req_grade}，候选人为大{cand['current_grade']}）")

        if leaf.get("final_year_undergrad_only"):
            fy = cand.get("is_final_year_ug")
            if fy is False:
                fails.append(f"非本科最后一学年（候选人当前年级={cand.get('current_grade') or cand_deg}，毕业时间={cand.get('grad_ym')}）")
            elif fy is None:
                unks.append("需确认是否为本科最后一学年在读生")

        if leaf.get("no_continuing_study"):
            cs = cand.get("continuing_study")
            if cs is True:
                fails.append("岗位要求已毕业且当前未继续升学，候选人当前在读")
            elif cs is None:
                unks.append("需确认毕业后是否未继续升学")

        cand_ym = cand.get("grad_ym")
        cand_yr = cand.get("grad_year")
        excl_yrs = [int(y) for y in (leaf.get("excluded_grad_years") or []) if str(y).isdigit()]
        if excl_yrs and cand_yr in excl_yrs:
            fails.append(f"届别被明确排除（{cand_yr}届不接受）")

        ym_min = _parse_ym(leaf.get("grad_ym_min") or "") if leaf.get("grad_ym_min") else None
        ym_max = _parse_ym(leaf.get("grad_ym_max") or "") if leaf.get("grad_ym_max") else None
        if ym_min or ym_max:
            if not cand_ym:
                unks.append(f"需确认毕业年月（要求 {ym_min or ''}~{ym_max or ''}）")
            else:
                if ym_min and cand_ym < ym_min:
                    fails.append(f"毕业时间过早（要求≥{ym_min}，候选人 {cand_ym}）")
                if ym_max and cand_ym > ym_max:
                    fails.append(f"毕业时间过晚（要求≤{ym_max}，候选人 {cand_ym}）")

        if fails:
            return _fail("status_or_degree", "在读状态/学历/届别不符合硬门槛", "；".join(fails))
        if unks:
            return _unk("status_or_degree", "在读/学历/届别待确认", "；".join(unks))
        return _pass("学历/在读/届别符合")

    # 2. 办公地点与现场/远程模式
    if ltype == "location":
        mode = str(leaf.get("mode") or "any").lower()
        allowed_cities = [_canon_city(c) for c in (leaf.get("allowed_cities") or []) if _canon_city(c)]
        onsite_cities = cand.get("onsite_cities") or []
        cannot_cities = cand.get("cannot_onsite_cities") or []
        base_cities = cand.get("base_cities") or onsite_cities
        remote_state = cand.get("remote_state", "unknown")

        if mode == "onsite":
            if allowed_cities:
                if all(c in cannot_cities for c in allowed_cities):
                    return _fail("location", "现场办公城市明确不可到岗", f"JD 要求 {'/'.join(allowed_cities)} 现场办公，候选人明确无法在该城市现场到岗。")
                if any(c in onsite_cities for c in allowed_cities):
                    return _pass(f"现场办公城市符合（{'/'.join(allowed_cities)}）")
                if cand.get("has_location_pref") and (onsite_cities or remote_state == "positive"):
                    return _fail("location", "办公地点不匹配（要求现场办公）", f"JD 要求在 {'/'.join(allowed_cities)} 现场办公，候选人仅支持现场城市：{onsite_cities or '无'}。")
                return _unk("location", "现场办公地点待确认", f"JD 要求在 {'/'.join(allowed_cities)} 现场办公，请确认可到岗城市。")
            else:
                if remote_state == "positive" and not onsite_cities and cannot_cities:
                    return _unk("location", "现场办公城市待确认", "JD 要求现场办公，请确认现场可到岗城市。")
                return _pass("现场办公模式符合")

        if mode == "remote":
            if remote_state == "negative":
                return _fail("location", "候选人明确不接受远程办公", "JD 为远程办公岗位，但候选人明确设定不接受远程/仅限现场。")
            if allowed_cities and base_cities and not any(c in base_cities for c in allowed_cities):
                return _fail("location", "远程所在地范围不匹配", f"JD 要求远程所在地为 {'/'.join(allowed_cities)}，候选人所在地为 {base_cities}。")
            if remote_state == "positive":
                return _pass("远程办公符合")
            return _unk("location", "远程办公意向待确认", "JD 为远程岗位，候选人资料未明确确认是否接受远程办公。")

        return _pass("办公地点无限制")

    # 3. 工作时间窗口（最晚开始日 + 固定结束日 + 每周天数 + 最短月数）
    if ltype == "work_window":
        sub_nodes = []
        latest_start = _parse_iso_date(str(leaf.get("latest_start_date") or ""))
        req_end = _parse_iso_date(str(leaf.get("required_end_date") or ""))
        min_days = leaf.get("min_days_per_week")
        min_months = leaf.get("min_months")

        if latest_start:
            cs = cand.get("available_from")
            if not cs:
                sub_nodes.append(_unk("start_date", "可到岗日期未填写", f"JD 要求最晚 {latest_start} 到岗，请确认最早可到岗日期。"))
            elif cs > latest_start:
                sub_nodes.append(_fail("start_date", "最晚到岗时间早于可到岗日", f"JD 要求最晚 {latest_start} 到岗，候选人最早可到岗日为 {cs}。"))
            else:
                sub_nodes.append(_pass("到岗日期符合"))

        if req_end:
            ce = cand.get("available_until") or cand.get("implied_available_until")
            if not ce:
                sub_nodes.append(_unk("end_date", "可实习结束日期未确认", f"JD 要求必须连续工作至 {req_end}，请确认最晚可工作至何时。"))
            elif ce < req_end:
                sub_nodes.append(_fail("end_date", "可实习结束时间早于岗位硬性要求", f"JD 要求持续工作至 {req_end}，候选人最晚仅可工作至 {ce}。"))
            else:
                sub_nodes.append(_pass(f"持续工作至 {req_end} 符合"))

        if min_days is not None:
            md = int(min_days)
            cd = cand.get("max_days_per_week")
            if cd is None:
                sub_nodes.append(_unk("days_per_week", "每周可出勤天数未填写", f"JD 要求每周至少 {md} 天，请确认每周可出勤天数。"))
            elif cd < md:
                sub_nodes.append(_fail("days_per_week", "每周可出勤天数低于 JD 要求", f"JD 要求每周至少 {md} 天，候选人最多每周 {cd} 天。"))
            else:
                sub_nodes.append(_pass("每周出勤天数符合"))

        if min_months is not None:
            mm = int(min_months)
            cm = cand.get("max_months")
            if cm is None:
                sub_nodes.append(_unk("duration", "可连续实习时长未填写", f"JD 要求连续实习至少 {mm} 个月，请确认时长。"))
            elif cm < mm:
                sub_nodes.append(_fail("duration", "可实习时长低于 JD 硬性要求", f"JD 要求至少连续 {mm} 个月，候选人最长可实习 {cm} 个月。"))
            else:
                sub_nodes.append(_pass("实习时长符合"))

        return _combine_and(sub_nodes) if sub_nodes else _pass("时间安排符合")

    # 4. 分阶段出勤（如首周连续5个工作日现场培训 + 后续远程）
    if ltype == "phased_attendance":
        phases = leaf.get("phases") or []
        if not phases:
            return _unk("phased_attendance", "分阶段出勤条件待确认", "分阶段出勤节点缺少阶段明细。")
        p_results = []
        for idx, ph in enumerate(phases):
            w_res = _eval_leaf({
                "type": "work_window",
                "latest_start_date": ph.get("start_date") if idx == 0 else None,
                "required_end_date": ph.get("end_date"),
                "min_days_per_week": ph.get("min_days_per_week"),
                "min_months": None,
            }, cand, ev_cache, leaf_id_map)
            l_res = _eval_leaf({
                "type": "location",
                "mode": ph.get("mode", "any"),
                "allowed_cities": ph.get("allowed_cities") or [],
            }, cand, ev_cache, leaf_id_map)
            p_results.append(_combine_and([w_res, l_res]))
        return _combine_and(p_results)

    # 5. 硬性语言（严格区分 spoken vs written，总分绝不冒充流利口语！）
    if ltype == "language":
        lname = _canon_lang(leaf.get("language") or "")
        modality = str(leaf.get("modality") or "spoken").lower()
        min_lvl = str(leaf.get("min_level") or "fluent").lower()
        ldet = (cand.get("language_details") or {}).get(lname)
        if not ldet:
            return _unk("language", f"硬性语言水平未知需确认（{lname}）", f"JD 强制要求 {lname}（{modality}/{min_lvl}），候选人资料未记录该语言能力。")

        dim_key = "written" if modality == "written" else "spoken"
        slot = ldet[dim_key]
        st = slot["state"]
        lvl = slot["level"]

        if st == "conflict":
            return _unk("language", f"{lname} 能力记录存在冲突需确认", f"候选人资料对 {lname} 存在正反冲突记录：{slot['evidence']}")
        if st == "negative":
            return _fail("language", f"硬性语言门槛不满足（要求 {lname}）", f"JD 要求 {lname}（{modality}/{min_lvl}），候选人明确记录为不会（{slot['evidence'][0]['quote']}）。")
        if st == "basic_only" or lvl == "beginner":
            if min_lvl == "fluent":
                return _fail("language", f"{lname} 熟练度不足（要求流利）", f"JD 要求流利 {lname}，候选人仅具备初级水平。")
            return _pass(f"{lname} 基础水平符合")
        if st == "positive":
            if min_lvl == "fluent" and lvl != "fluent":
                return _unk("language", f"{lname} 流利度待确认", f"JD 要求流利 {lname}（{dim_key}），候选人目前仅确认基础水平（{lvl}）。")
            return _pass(f"{lname}（{dim_key}/{lvl}）符合")
        return _unk("language", f"{lname}（{dim_key}）能力待确认", f"JD 要求 {lname} {dim_key} 达到 {min_lvl}，当前资料仅能确认书面/考试或未单独验证口语，需向候选人核实。")

    # 6. 标准化考试分数门槛（如 IELTS >= 6.5）
    if ltype == "exam_score":
        exam = str(leaf.get("exam") or "").strip().upper().replace("-", "")
        min_sc = float(leaf.get("min_score") or 0.0)
        cand_exams = cand.get("exams") or {}
        if exam not in cand_exams:
            return _unk("exam_score", f"{exam} 成绩未提供需确认", f"JD 要求 {exam} ≥ {min_sc}，候选人资料未记录 {exam} 成绩。")
        actual = float(cand_exams[exam])
        if actual < min_sc:
            return _fail("exam_score", f"{exam} 分数未达标", f"JD 要求 {exam} ≥ {min_sc}，候选人成绩为 {actual}。")
        return _pass(f"{exam} {actual} ≥ {min_sc} 符合")

    # 7. 硬性技能与子技能（五态精确判定）
    if ltype == "skill":
        sk_name = str(leaf.get("skill_name") or "").strip()
        sub_cap = leaf.get("sub_capability")
        min_lvl = str(leaf.get("min_level") or "basic").lower()
        ck = _canon_skill_key(sk_name, sub_cap)
        label = f"{sk_name} ({sub_cap})" if sub_cap else sk_name
        sfacts = cand.get("skill_facts") or {}
        fact = sfacts.get(ck)

        # 若查的是 sql.basic_query / python.test_script 等子技能而父技能已证实 positive
        if not fact and ck == "sql.basic_query" and sfacts.get("sql", {}).get("state") == "positive":
            return _pass(f"技能 {label} 符合")

        if not fact:
            parent = SKILL_ONTOLOGY.get(ck, {}).get("parent")
            p_fact = sfacts.get(parent) if parent else None
            if p_fact:
                if p_fact["state"] == "negative":
                    return _fail("hard_skill", f"必备技能明确不具备（{label}）", f"JD 要求「{label}」，候选人资料明确无 {parent} 经验（{p_fact['evidence'][0]['quote']}）。")
                if p_fact["state"] == "basic_only" and ck in (p_fact.get("excluded_subskills") or []):
                    return _fail("hard_skill", f"必备高阶子技能不满足（{label}）", f"JD 要求「{label}」，候选人资料明确仅限基础操作（{p_fact['evidence'][0]['quote']}）。")
            return _unk("hard_skill", f"必备技能未在事实库确认（{label}）", f"JD 要求必备「{label}」，事实库无相关记录，需向候选人确认。")

        st = fact["state"]
        if st == "conflict":
            return _unk("hard_skill", f"技能记录冲突待确认（{label}）", f"事实库对「{label}」存在正反冲突记录，需人工确认。")
        if st == "negative":
            return _fail("hard_skill", f"必备技能明确不具备（{label}）", f"JD 要求必备「{label}」，候选人资料明确记录未掌握（{fact['evidence'][0]['quote']}）。")
        if st == "basic_only":
            if sub_cap or min_lvl == "advanced":
                return _fail("hard_skill", f"技能深度不满足硬性要求（{label}）", f"JD 要求「{label}」，候选人资料明确仅限基础筛选/入门（{fact['evidence'][0]['quote']}）。")
            return _pass(f"基础技能 {label} 符合")
        return _pass(f"技能 {label} 符合")

    # 8. 硬性专业限定（严格词边界匹配）
    if ltype == "major":
        majors = [str(m).strip() for m in (leaf.get("allowed_majors") or []) if str(m).strip()]
        if not majors:
            return _pass("专业不限")
        mtext = cand.get("major_text") or ""
        if not mtext.strip():
            return _unk("major", "专业背景待确认", f"JD 限定专业：{'/'.join(majors)}，未读取到候选人专业信息。")
        if _major_matches(majors, mtext):
            return _pass(f"专业方向符合（{'/'.join(majors)}）")
        return _fail("major", "专业背景不符合 JD 硬性限定", f"JD 明确要求 {'/'.join(majors)} 等专业，候选人专业未命中。")

    # 9. 实操产出与数量证据节点（practical_evidence）
    if ltype == "practical_evidence":
        idx = leaf_id_map.get(id(leaf), -1)
        ev_res = ev_cache.get(idx) or {"status": "unrecorded"}
        desc = str(leaf.get("requirement_desc") or leaf.get("jd_quote") or "实操经验")
        if ev_res["status"] == "matched":
            return _pass(f"实操证据符合（[{ev_res.get('card_id')}] {ev_res.get('quote', '')[:45]}）")
        if ev_res["status"] == "explicitly_negated":
            return _fail("practical_evidence", "实操经验明确不具备", f"JD 要求「{desc}」，候选人卡片明确记录无此经历（{ev_res.get('quote', '')}）。")
        return _unk("practical_evidence", "实操证据未记录需向申请人核实", f"JD 要求「{desc}」，当前事实库未见完整匹配记录，需向候选人确认。")

    return _unk("unknown_leaf", f"未知条件节点待确认（{ltype}）", "存在未识别条件类型，需人工确认。")


def _combine_and(results: list[dict]) -> dict:
    """Kleene 三值 AND：任一 FAIL -> FAIL；全部 PASS -> PASS；其余 NEEDS_CONFIRMATION。"""
    failed = [w for r in results for w in r["failed"]]
    confirm = [w for r in results for w in r["confirm"]]
    passed = [p for r in results for p in r["passed"]]
    if failed:
        verdict = "FAIL"
    elif confirm:
        verdict = "NEEDS_CONFIRMATION"
    else:
        verdict = "PASS"
    return {"verdict": verdict, "failed": failed, "confirm": confirm, "passed": passed}


def _combine_or(results: list[dict]) -> dict:
    """Kleene 三值 OR：任一完整路径 PASS -> PASS；全部路径明确 FAIL -> FAIL；否则 NEEDS_CONFIRMATION。"""
    if not results:
        return {
            "verdict": "NEEDS_CONFIRMATION",
            "failed": [],
            "confirm": [{"type": "empty_or_group", "severity": "medium", "status": "needs_confirmation", "title": "OR 分支为空", "detail": "可选分支为空，需人工确认。"}],
            "passed": [],
        }
    for r in results:
        if r["verdict"] == "PASS":
            return {"verdict": "PASS", "failed": [], "confirm": [], "passed": r["passed"]}

    if all(r["verdict"] == "FAIL" for r in results):
        branch_summaries = [
            " / ".join(w["detail"] for w in r["failed"])
            for r in results
        ]
        return {
            "verdict": "FAIL",
            "failed": [{
                "type": results[0]["failed"][0]["type"] if results[0]["failed"] else "or_condition",
                "severity": "high",
                "status": "fail",
                "title": "所有可选资格路径均不满足",
                "detail": " ｜ ".join(f"路径{i+1}: {s}" for i, s in enumerate(branch_summaries)),
            }],
            "confirm": [],
            "passed": [],
        }

    # 存在至少一条 NEEDS_CONFIRMATION 分支（且无任何 PASS 分支）
    unk_items = [w for r in results if r["verdict"] == "NEEDS_CONFIRMATION" for w in r["confirm"]]
    return {
        "verdict": "NEEDS_CONFIRMATION",
        "failed": [],
        "confirm": unk_items,
        "passed": [],
    }


def _eval_node(node: dict, cand: dict, ev_cache: dict[int, dict], leaf_id_map: dict[int, int]) -> dict:
    if "op" in node:
        op = str(node.get("op") or "AND").upper()
        children = node.get("children") or []
        if not children:
            return {"verdict": "PASS", "failed": [], "confirm": [], "passed": []}
        child_res = [_eval_node(ch, cand, ev_cache, leaf_id_map) for ch in children]
        return _combine_or(child_res) if op == "OR" else _combine_and(child_res)
    return _eval_leaf(node, cand, ev_cache, leaf_id_map)


def evaluate_eligibility_against_schema(
    jd_schema: dict,
    cand: dict,
    jd_text: str = "",
    provider: str = "deepseek",
    allow_llm_evidence: bool = True,
) -> dict:
    """
    统一确定性 Kleene 三值条件树评估器：
      - 空 JSON `{}`、非法节点或 JD 硬条件漏抽 -> 强制附带 `NEEDS_CONFIRMATION`（绝不静默 `PASS`）；
      - 若存在全局硬门槛 `FAIL`，则 `FAIL` 优先于 `NEEDS_CONFIRMATION`；
      - 兼容非空 V2.2 扁平单元测试 Schema 自动升级为条件树求值。
    """
    eff_schema = jd_schema
    upgraded = _upgrade_legacy_flat_schema(jd_schema)
    if upgraded is not None:
        eff_schema = upgraded

    coverage_issues = audit_jd_extraction_coverage(jd_text, eff_schema)
    if not isinstance(eff_schema, dict) or not isinstance(eff_schema.get("root"), dict):
        return {
            "verdict": "NEEDS_CONFIRMATION",
            "failed_clauses": [],
            "needs_confirmation_clauses": coverage_issues,
            "passed_clauses": [],
            "coverage_issues": coverage_issues,
            "warnings": coverage_issues,
            "evidence_stats": {"cost_usd": 0.0},
        }

    root = eff_schema["root"]
    all_leaves = _collect_tree_leaves(root)
    ev_leaves = [lf for lf in all_leaves if lf.get("type") == "practical_evidence"]
    leaf_id_map = {id(lf): idx for idx, lf in enumerate(ev_leaves)}
    ev_cache, ev_stats = _locate_practical_evidence_batch(
        ev_leaves, cand, provider=provider, allow_llm=allow_llm_evidence
    )

    tree_res = _eval_node(root, cand, ev_cache, leaf_id_map)
    failed = list(tree_res["failed"])
    confirm = list(tree_res["confirm"]) + list(coverage_issues)
    passed = list(tree_res["passed"])

    # 若树为空且未显式经过原文无硬门槛验证，绝不允许直接 PASS
    if not all_leaves and eff_schema.get("has_hard_requirements", True) is not False and not confirm and not failed:
        confirm.append({
            "type": "empty_condition_tree",
            "severity": "medium",
            "status": "needs_confirmation",
            "title": "资格条件树未包含有效节点",
            "detail": "条件树为空且未验证为无门槛岗位，需人工确认资格条件。",
        })

    if failed:
        verdict = "FAIL"
    elif confirm:
        verdict = "NEEDS_CONFIRMATION"
    else:
        verdict = "PASS"

    return {
        "verdict": verdict,
        "failed_clauses": failed,
        "needs_confirmation_clauses": confirm,
        "passed_clauses": passed,
        "coverage_issues": coverage_issues,
        "warnings": failed + confirm,
        "evidence_stats": ev_stats,
    }


def evaluate_jd_eligibility_structured(
    jd_text: str,
    education_cards: list[dict],
    user_profile: dict | None = None,
    all_cards: list[dict] | None = None,
    baseline_override: dict | None = None,
    provider: str = "deepseek",
    cached_schema: dict | None = None,
    allow_llm_evidence: bool = True,
) -> tuple[dict, dict, dict]:
    """
    端到端 V3.0 结构化资格预检（绝不静默吞掉抽取异常回退为 PASS！）：
      - 若抽取抛出异常或返回非法 JSON，显式返回 `verdict = "NEEDS_CONFIRMATION"` 与错误明细；
      - 返回 `(eval_result, jd_schema, llm_stats)`。
    """
    extract_err = None
    if cached_schema is not None:
        jd_schema, stats = cached_schema, {"cost_usd": 0.0, "cached": True}
    else:
        try:
            jd_schema, stats = extract_jd_hard_requirements(jd_text, provider=provider)
        except Exception as exc:
            extract_err = str(exc)
            jd_schema, stats = {}, {"cost_usd": 0.0, "error": extract_err}

    cand = build_candidate_facts(
        education_cards=education_cards,
        user_profile=user_profile,
        all_cards=all_cards,
        baseline_override=baseline_override,
    )
    eval_res = evaluate_eligibility_against_schema(
        jd_schema,
        cand,
        jd_text=jd_text,
        provider=provider,
        allow_llm_evidence=allow_llm_evidence,
    )
    if extract_err:
        err_warn = {
            "type": "extraction_exception",
            "severity": "medium",
            "status": "needs_confirmation",
            "title": "资格硬门槛自动抽取失败，需人工确认",
            "detail": f"抽取异常：{extract_err[:160]}",
        }
        eval_res["needs_confirmation_clauses"].insert(0, err_warn)
        eval_res["warnings"].insert(0, err_warn)
        if eval_res["verdict"] == "PASS":
            eval_res["verdict"] = "NEEDS_CONFIRMATION"

    ev_st = eval_res.get("evidence_stats") or {}
    if ev_st.get("cost_usd"):
        stats = _merge_stats(stats, ev_st)
    return eval_res, jd_schema, stats
