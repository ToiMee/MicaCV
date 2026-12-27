"""
MicaCV V2.2 | 结构化资格预检引擎（Structured Eligibility Engine: PASS / FAIL / NEEDS_CONFIRMATION）

核心架构（告别脆弱正则补丁堆砌）：
  1. extract_jd_hard_requirements(jd_text): 调用轻量 LLM 一次性将任意中/繁/英 JD 拆解为结构化硬门槛 Schema，
     天然支持 AND / OR 逻辑（如「在读或2026年1月之后毕业」「熟悉Photoshop或Figma」），严格剔除“优先/加分/非硬性”软偏好；
  2. build_candidate_facts(...): 将候选人教育卡片、个人资料与事实库组装为结构化客观事实（明确区分“已证实具备 / 明确不具备 / 未知未提供”）；
  3. evaluate_eligibility_against_schema(jd_schema, cand_facts): 100% 确定性规则引擎逐条评估 AND / OR 门槛，
     精准输出三态结论 `PASS` | `FAIL` | `NEEDS_CONFIRMATION` 及逐条可解释依据。
"""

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

_CITY_ALIASES = {
    "香港": ["香港", "hong kong", "hk"],
    "深圳": ["深圳", "shenzhen", "sz"],
    "北京": ["北京", "beijing"],
    "上海": ["上海", "shanghai"],
    "广州": ["广州", "guangzhou"],
    "杭州": ["杭州", "hangzhou"],
    "新加坡": ["新加坡", "singapore"],
}

_LANG_ALIASES = {
    "Cantonese": ["粤语", "粵語", "广东话", "廣東話", "cantonese"],
    "Mandarin": ["普通话", "普通話", "国语", "國語", "中文", "mandarin", "putonghua"],
    "English": ["英语", "英語", "英文", "english", "ielts", "雅思", "cet-6", "cet6", "toefl"],
    "Japanese": ["日语", "日語", "japanese", "jlpt"],
    "Korean": ["韩语", "韓語", "korean", "topik"],
}

_MAJOR_SYNONYM_GROUPS = [
    {"电子信息", "电子工程", "电子", "electronic", "electrical", "ee", "通信", "微电子", "自动化"},
    {"计算机", "软件", "信息工程", "computer", "cs", "software", "人工智能", "ai"},
    {"数据科学", "统计", "商业分析", "数学", "data", "statistics", "analytics", "business analytics", "gis", "地理空间", "geospatial"},
    {"数字媒体", "新闻", "传播", "广告", "设计", "media", "design", "communication"},
    {"金融", "经济", "会计", "商科", "管理", "finance", "economics", "accounting", "business"},
]


def _canon_city(raw: str) -> str:
    low = str(raw or "").strip().lower()
    if not low:
        return ""
    for canon, aliases in _CITY_ALIASES.items():
        if any(a in low for a in aliases):
            return canon
    return str(raw).strip()


def _canon_lang(raw: str) -> str:
    low = str(raw or "").strip().lower()
    for canon, aliases in _LANG_ALIASES.items():
        if any(a in low for a in aliases):
            return canon
    return str(raw or "").strip()


def _parse_iso_date(text: str) -> str | None:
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
    return None


def _parse_ym(text: str) -> str | None:
    s = str(text or "").strip()
    m = re.search(r"(20\d{2})\s*[年./-]\s*(\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"
    m_y = re.search(r"(20\d{2})", s)
    if m_y:
        return f"{int(m_y.group(1)):04d}-06"
    return None


def _classify_lang_level(desc: str, lang_name: str) -> str:
    """将单段语言描述归一为 fluent | written_basic | beginner | none | unknown。"""
    s = str(desc or "").strip()
    low = s.lower()
    if not low:
        return "unknown"
    if re.search(r"不会|不會|不懂|无|無|none|cannot|zero", low):
        return "none"
    if re.search(r"初级|初級|入门|入門|略懂|beginner|elementary|limited", low):
        return "beginner"
    # 若同时包含“口语流利未确认”与明确读写/考试证据（如 IELTS 6.0 / 可读技术文档），判定为 written_basic（满足 basic 读写，但不算流利口语）
    spoken_unconfirmed = bool(re.search(r"口语.{0,4}未确认|spoken.{0,12}unconfirmed", low))
    if not spoken_unconfirmed and re.search(r"未知|未提供|未确认|未確認|待确认|unknown|unconfirmed|n/a|not\s+provided", low):
        return "unknown"
    if not spoken_unconfirmed and re.search(r"流利|母语|母語|熟练|熟練|精通|工作语言|fluent|native|proficient|bilingual", low):
        return "fluent"
    # 英语常见分数/书面表达归类
    if lang_name == "English":
        ielts_m = re.search(r"(?:ielts|雅思)\s*(\d(?:\.\d)?)", low)
        if ielts_m:
            score = float(ielts_m.group(1))
            if score >= 7.0 and not spoken_unconfirmed and not re.search(r"仅书面", low):
                return "fluent"
            return "written_basic"
        if re.search(r"cet-?6|cet-?4|书面|邮件|文档|可读|written|read|basic", low):
            return "written_basic"
    if re.search(r"基础|基礎|基本|basic", low):
        return "written_basic"
    return "unknown"


def build_candidate_facts(
    education_cards: list[dict],
    user_profile: dict | None = None,
    all_cards: list[dict] | None = None,
    baseline_override: dict | None = None,
    reference_ym: str = "2026-12",
) -> dict:
    """
    从教育卡、个人资料与事实库提取候选人结构化客观事实（明确区分 known / unknown / none）。
    绝不读取兴趣爱好字段来冒充语言能力！
    """
    prof = user_profile or {}
    base = baseline_override or {}
    edu_cards = education_cards or []
    cards = all_cards or []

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

    # 解析最高学历结束年月
    grad_yms: list[str] = []
    if base.get("graduation"):
        ym = _parse_ym(base["graduation"])
        if ym:
            grad_yms.append(ym)
    else:
        for c in edu_cards:
            pstr = str(c["meta"].get("period", "")) + " " + str(c.get("body", ""))
            # 优先匹配起止区间右侧结束时间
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

    # 2. 在读 / 已毕业状态
    raw_status = str(base.get("education_status") or prof.get("education_status") or "")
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

    # 具体年级（仅当明确写明如大二/本科二年级）
    grade_map = {"一": 1, "二": 2, "三": 3, "四": 4}
    current_grade = None
    gm = re.search(r"大([一二三四])|本科([一二三四])年级", raw_status + " " + edu_blob)
    if gm:
        current_grade = grade_map.get(gm.group(1) or gm.group(2))

    # 3. 可到岗日期、最长实习月数、每周最大出勤天数
    available_from = _parse_iso_date(str(base.get("start") or prof.get("available_from") or ""))
    max_months = base.get("max_months")
    if max_months is None:
        dur_nums = [int(x) for x in re.findall(r"\d+", str(prof.get("duration") or ""))]
        max_months = max(dur_nums) if dur_nums else None
    max_days = base.get("max_days")
    if max_days is None:
        day_nums = [int(x) for x in re.findall(r"\d+", str(prof.get("days_per_week") or ""))]
        max_days = max(day_nums) if day_nums else None

    # 4. 可现场办公城市与远程支持
    onsite_cities: set[str] = set()
    can_remote = False
    loc_sources: list[str] = []
    if base.get("work_location"):
        loc_sources.extend(str(x) for x in base["work_location"])
    if prof.get("target_city"):
        loc_sources.extend(re.split(r"[；;、,/|]", str(prof["target_city"])))
    for ls in loc_sources:
        if re.search(r"远程|remote", ls, re.IGNORECASE):
            can_remote = True
        else:
            cc = _canon_city(ls)
            if cc:
                onsite_cities.add(cc)
    # 若未填写 target_city，则 onsite_cities 为空表示“未知/未限制”
    work_auth = str(base.get("work_auth") or "")
    for canon, aliases in _CITY_ALIASES.items():
        if any(re.search(rf"{a}[^，。；\n]{{0,6}}(?:不可到岗|无法现场)", work_auth, re.IGNORECASE) for a in aliases):
            onsite_cities.discard(canon)

    # 5. 语言熟练度结构化映射（绝不读取 interests！）
    languages: dict[str, str] = {}
    if isinstance(base.get("languages"), dict):
        for k, v in base["languages"].items():
            ck = _canon_lang(k)
            languages[ck] = _classify_lang_level(str(v), ck)
    else:
        lang_lines = []
        if prof.get("languages"):
            lang_lines.append(str(prof["languages"]))
        for c in cards + edu_cards:
            for ln in str(c.get("body", "")).splitlines():
                if re.search(r"兴趣|愛好|爱好|喜欢听|喜歡聽|歌曲|电影|電影|追剧|动漫", ln):
                    continue
                if re.search(r"语言|語言|雅思|IELTS|CET|TOEFL|粤语|粵語|Cantonese|日语|日語|Japanese|韩语|韓語|Korean|普通话|普通話|Mandarin|英语|英語|English", ln, re.IGNORECASE):
                    lang_lines.append(ln)
        for seg in re.split(r"[。；;、,\n]", "\n".join(lang_lines)):
            for canon, aliases in _LANG_ALIASES.items():
                if any(a in seg.lower() for a in aliases):
                    lvl = _classify_lang_level(seg, canon)
                    # 明确值优先于 unknown
                    if canon not in languages or languages[canon] == "unknown":
                        languages[canon] = lvl

    # 6. 已核实硬技能与专业背景文本（绝不跨候选人）
    skill_tokens: set[str] = set()
    all_body_parts = [edu_blob]
    for c in cards:
        for sk in (c["meta"].get("verified_skills") or []):
            skill_tokens.add(str(sk).strip().lower())
        all_body_parts.append(str(c.get("body", "")))
        all_body_parts.append(str(c["meta"].get("title", "")))
    full_skill_corpus = "\n".join(all_body_parts).lower()

    return {
        "enrollment_status": enrollment_status,
        "degree_level": degree_level,
        "current_grade": current_grade,
        "grad_ym": grad_ym,
        "grad_year": grad_year,
        "available_from": available_from,
        "max_months": int(max_months) if max_months is not None else None,
        "max_days_per_week": int(max_days) if max_days is not None else None,
        "onsite_cities": sorted(onsite_cities),
        "has_location_pref": bool(onsite_cities or can_remote),
        "can_remote": can_remote,
        "languages": languages,
        "verified_skills": skill_tokens,
        "full_skill_corpus": full_skill_corpus,
        "major_text": edu_blob.lower(),
    }


def extract_jd_hard_requirements(jd_text: str, provider: str = "deepseek") -> tuple[dict, dict]:
    """
    轻量结构化 JD 硬门槛抽取器（仅抽取明确硬性要求，严格剔除优先/加分/非硬性软偏好，支持 AND / OR 逻辑）。
    """
    prompt = f"""你是严谨的招聘资格硬门槛结构化解析器。请从下方【岗位 JD】中**只抽取明确属于硬性门槛（Must-Have）的资格条件**，输出严格 JSON 对象。

【绝对解析原则 — 防止误拦或漏检】
1. **严格剔除软偏好**：凡是带有「优先、加分、更佳、非硬性、非必需、不作要求、optional、preferred、advantage、not required、not essential、helpful、desirable」的条件，**绝对不要写入硬门槛**！
2. **精准表达 OR 逻辑（`status_or_clauses`）**：
   - `status_or_clauses` 是一个列表，列表内各对象之间是 **OR（满足任意一条即可）** 关系！
   - 例如「在读或2026年1月之后毕业的学生」→ 写 2 个对象：`[{{"enrollment":"enrolled","allowed_degrees":[],"specific_grade":null,"grad_ym_min":null,"grad_ym_max":null,"excluded_grad_years":[]}}, {{"enrollment":"graduated","allowed_degrees":[],"specific_grade":null,"grad_ym_min":"2026-01","grad_ym_max":null,"excluded_grad_years":[]}}]`。
   - 例如「2026届毕业生或相关专业在读」→ 写 2 个对象：分支1 `{{"enrollment":"graduated","grad_ym_min":"2026-01","grad_ym_max":"2026-12"}}` OR 分支2 `{{"enrollment":"enrolled"}}`。
   - 例如「必须是2028届本科全日制在读」→ 1 个对象：`[{{"enrollment":"enrolled","allowed_degrees":["bachelor"],"grad_ym_min":"2028-01","grad_ym_max":"2028-12"}}]`。
   - 例如「仅接受2027年7月1日至12月31日毕业的全日制硕士在读；本科及已毕业人士不接受」→ `[{{"enrollment":"enrolled","allowed_degrees":["master"],"grad_ym_min":"2027-07","grad_ym_max":"2027-12"}}]`。
   - 例如「只招全日制本科二年级在读，研究生均不接受」→ `[{{"enrollment":"enrolled","allowed_degrees":["bachelor"],"specific_grade":2}}]`。
   - 例如「Bachelor's degree completed between Jan and Dec 2026; not currently enrolled」→ `[{{"enrollment":"graduated","allowed_degrees":["bachelor"],"grad_ym_min":"2026-01","grad_ym_max":"2026-12"}}]`。
   - 若 JD 对在读/毕业/届别/学历无硬性限制，填 `[]`。
3. **办公地点（`location`）**：
   - `mode`: `"onsite"`（明确写现场办公/on-site，不可远程）| `"remote"`（明确写完全远程/Remote）| `"any"`（未强制限制）。
   - `allowed_cities`: 仅填允许的城市标准名（如 `["香港"]`、`["深圳"]`、`["香港", "深圳"]`），无限制填 `[]`。
4. **最晚到岗日期（`start_date_latest`）**：
   - 仅当 JD 明确要求最晚到岗/固定开始日期（如「必须2027年1月3日开始」「最晚2027年1月10日入职」「Start between 3 Jan and 1 Feb 2027」→ `"2027-02-01"`; 「2027年2月1日到岗」→ `"2027-02-01"`；「不晚于2026年12月29日到岗」→ `"2026-12-29"`）时填 `YYYY-MM-DD`；
   - 若写「2027年1月3日后到岗」（没有最晚截止日）填 `null`。
5. **硬性语言（`hard_languages`）**：
   - 仅当明确写「必须/必需/required/mandatory/不能替代」时填入，如 `{{"language":"Cantonese","required_level":"fluent"}}` 或 `{{"language":"English","required_level":"basic"}}`；
   - `language` 必须是 `"Cantonese" | "Mandarin" | "English" | "Japanese" | "Korean"` 之一；`required_level` 为 `"fluent"`（要求流利口语/fluent spoken）或 `"basic"`（要求基础读写/basic written）。
6. **硬性技能（`hard_skills` 与 `hard_skill_or_groups`）**：
   - 仅当明确写「必需/必须掌握/熟悉X/掌握Python/Excel基础必需」时才填入（严禁把“优先/加分/preferred/helpful”的技能放进来！）；
   - 「熟悉 Photoshop 或 Figma」这类二选一要求放进 `hard_skill_or_groups: [["Photoshop", "Figma"]]`；单项硬性技能如「Excel基础必需」「掌握Python」放进 `hard_skills: ["Excel"]`。
7. **硬性专业（`hard_majors`）**：仅当明确限定必须某类专业（且不是“相关专业优先/专业不限”）时填入关键词数组（如 `["电子信息", "计算机"]`），否则填 `[]`。

请只输出合法 JSON：
{{
  "status_or_clauses": [
    {{
      "enrollment": "enrolled | graduated | any",
      "allowed_degrees": ["bachelor", "master", "phd"],
      "specific_grade": null,
      "grad_ym_min": null,
      "grad_ym_max": null,
      "excluded_grad_years": []
    }}
  ],
  "location": {{
    "mode": "onsite | remote | any",
    "allowed_cities": []
  }},
  "start_date_latest": null,
  "min_days_per_week": null,
  "min_months": null,
  "hard_languages": [],
  "hard_skills": [],
  "hard_skill_or_groups": [],
  "hard_majors": []
}}

【岗位 JD】
{jd_text}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是精准的 JD 资格硬门槛结构化抽取器，严格区分硬门槛与软偏好，精准建模 OR/AND 逻辑，只输出合法 JSON。",
        provider=provider,
        temperature=0.0,
    )
    m = re.search(r"\{.*\}", res["text"], re.S)
    if not m:
        raise ValueError(f"资格硬门槛抽取未返回合法 JSON: {res['text'][:300]}")
    schema = json.loads(m.group())
    stats = {k: v for k, v in res.items() if k != "text"}
    return schema, stats


def _eval_single_status_clause(clause: dict, cand: dict) -> tuple[str, str]:
    """评估单条在读/学历/届别 OR 分支，返回 ('PASS' | 'FAIL' | 'NEEDS_CONFIRMATION', reason)。"""
    reasons_fail: list[str] = []
    reasons_unk: list[str] = []

    req_enr = str(clause.get("enrollment") or "any").lower()
    cand_enr = cand.get("enrollment_status", "unknown")
    if req_enr in ("enrolled", "graduated"):
        if cand_enr == "unknown":
            reasons_unk.append(f"需确认在读/毕业状态（要求 {req_enr}）")
        elif cand_enr != req_enr:
            reasons_fail.append(f"在读状态不符（要求 {req_enr}，候选人为 {cand_enr}）")

    allowed_deg = [str(d).lower() for d in (clause.get("allowed_degrees") or []) if str(d).strip()]
    cand_deg = cand.get("degree_level", "unknown")
    if allowed_deg:
        if cand_deg == "unknown":
            reasons_unk.append(f"需确认学历层次（要求 {allowed_deg}）")
        elif cand_deg not in allowed_deg:
            reasons_fail.append(f"学历不符（要求 {'/'.join(allowed_deg)}，候选人为 {cand_deg}）")

    req_grade = clause.get("specific_grade")
    if req_grade is not None:
        if cand.get("degree_level") in ("master", "phd"):
            reasons_fail.append(f"年级不符（仅限本科大{req_grade}，候选人为研究生）")
        elif cand.get("current_grade") is None:
            reasons_unk.append(f"需确认当前年级是否为大{req_grade}")
        elif int(cand["current_grade"]) != int(req_grade):
            reasons_fail.append(f"年级不符（要求大{req_grade}，候选人为大{cand['current_grade']}）")

    cand_ym = cand.get("grad_ym")
    cand_yr = cand.get("grad_year")
    excl_yrs = [int(y) for y in (clause.get("excluded_grad_years") or []) if str(y).isdigit()]
    if excl_yrs and cand_yr in excl_yrs:
        reasons_fail.append(f"届别被明确排除（{cand_yr}届不接受）")

    ym_min = _parse_ym(clause.get("grad_ym_min") or "") if clause.get("grad_ym_min") else None
    ym_max = _parse_ym(clause.get("grad_ym_max") or "") if clause.get("grad_ym_max") else None
    if ym_min or ym_max:
        if not cand_ym:
            reasons_unk.append(f"需确认毕业年月（要求 {ym_min or ''}~{ym_max or ''}）")
        else:
            if ym_min and cand_ym < ym_min:
                reasons_fail.append(f"毕业时间过早（要求≥{ym_min}，候选人 {cand_ym}）")
            if ym_max and cand_ym > ym_max:
                reasons_fail.append(f"毕业时间过晚（要求≤{ym_max}，候选人 {cand_ym}）")

    if reasons_fail:
        return "FAIL", "；".join(reasons_fail)
    if reasons_unk:
        return "NEEDS_CONFIRMATION", "；".join(reasons_unk)
    return "PASS", "满足学历与在读/届别条件"


def _skill_in_candidate(skill_name: str, cand: dict) -> bool:
    s = str(skill_name or "").strip().lower()
    if not s:
        return True
    if s in (cand.get("verified_skills") or set()):
        return True
    corpus = cand.get("full_skill_corpus") or ""
    if re.fullmatch(r"[a-z0-9\+\-\.# ]+", s):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", corpus))
    return s in corpus


def _major_matches(hard_majors: list[str], major_text: str) -> bool:
    m_low = (major_text or "").lower()
    for hm in hard_majors:
        h_low = str(hm).strip().lower()
        if not h_low:
            continue
        if h_low in m_low:
            return True
        for grp in _MAJOR_SYNONYM_GROUPS:
            if any(g in h_low or h_low in g for g in grp):
                if any(g in m_low for g in grp):
                    return True
    return False


def evaluate_eligibility_against_schema(jd_schema: dict, cand: dict) -> dict:
    """
    100% 确定性结构化资格判定器：
    - 任一 AND 硬门槛明确违背 -> verdict = 'FAIL'
    - 无明确违背，但存在任一硬门槛所需事实在候选人资料中为未知/未提供 -> verdict = 'NEEDS_CONFIRMATION'
    - 全部硬门槛满足 -> verdict = 'PASS'
    """
    failed: list[dict] = []
    confirm: list[dict] = []
    passed: list[str] = []

    # 1. 在读 / 学历 / 届别（OR 列表：任一分支 PASS 即整项 PASS）
    status_clauses = jd_schema.get("status_or_clauses") or []
    if status_clauses:
        branch_res = [_eval_single_status_clause(cl, cand) for cl in status_clauses]
        if any(st == "PASS" for st, _ in branch_res):
            passed.append("学历/在读/届别符合")
        elif any(st == "NEEDS_CONFIRMATION" for st, _ in branch_res):
            unk_reasons = [r for st, r in branch_res if st == "NEEDS_CONFIRMATION"]
            confirm.append({
                "type": "status_or_degree",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "在读/学历/届别待确认",
                "detail": "；".join(unk_reasons),
            })
        else:
            fail_reasons = [r for _, r in branch_res]
            failed.append({
                "type": "status_or_degree",
                "severity": "high",
                "status": "fail",
                "title": "在读状态/学历/届别不符合 JD 硬门槛",
                "detail": " | ".join(fail_reasons),
            })

    # 2. 工作地点与现场/远程模式
    loc = jd_schema.get("location") or {}
    loc_mode = str(loc.get("mode") or "any").lower()
    allowed_cities = [_canon_city(c) for c in (loc.get("allowed_cities") or []) if _canon_city(c)]
    if loc_mode == "onsite" and allowed_cities:
        if not cand.get("has_location_pref"):
            confirm.append({
                "type": "location",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "现场办公地点待确认",
                "detail": f"JD 要求在 {'/'.join(allowed_cities)} 现场办公，候选人未填写可到岗城市。",
            })
        elif not any(c in (cand.get("onsite_cities") or []) for c in allowed_cities):
            failed.append({
                "type": "location",
                "severity": "high",
                "status": "fail",
                "title": "办公地点不匹配（要求现场办公）",
                "detail": f"JD 要求在 {'/'.join(allowed_cities)} 现场办公，候选人仅支持现场城市：{cand.get('onsite_cities') or '无'}。",
            })
        else:
            passed.append("现场办公城市符合")
    elif loc_mode == "remote":
        if cand.get("has_location_pref") and not cand.get("can_remote") and allowed_cities and not any(c in (cand.get("onsite_cities") or []) for c in allowed_cities):
            failed.append({
                "type": "location",
                "severity": "high",
                "status": "fail",
                "title": "远程地点范围不匹配",
                "detail": f"JD 要求 {'/'.join(allowed_cities)} 远程，与候选人地点设定不符。",
            })
        else:
            passed.append("远程办公符合")

    # 3. 最晚到岗日期
    latest_start = _parse_iso_date(str(jd_schema.get("start_date_latest") or ""))
    cand_start = cand.get("available_from")
    if latest_start:
        if not cand_start:
            confirm.append({
                "type": "start_date",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "可到岗日期未填写",
                "detail": f"JD 要求最晚 {latest_start} 到岗，请先确认你的最早可到岗日期。",
            })
        elif cand_start > latest_start:
            failed.append({
                "type": "start_date",
                "severity": "high",
                "status": "fail",
                "title": "最晚到岗时间早于可到岗日",
                "detail": f"JD 要求最晚 {latest_start} 到岗，候选人最早可到岗日为 {cand_start}。",
            })
        else:
            passed.append("到岗日期符合")

    # 4. 每周出勤天数
    min_days = jd_schema.get("min_days_per_week")
    if min_days is not None:
        min_d = int(min_days)
        cand_d = cand.get("max_days_per_week")
        if cand_d is None:
            confirm.append({
                "type": "days_per_week",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "每周可出勤天数未填写",
                "detail": f"JD 要求每周至少出勤 {min_d} 天，请先确认可出勤天数。",
            })
        elif cand_d < min_d:
            failed.append({
                "type": "days_per_week",
                "severity": "high",
                "status": "fail",
                "title": "每周可出勤天数低于 JD 要求",
                "detail": f"JD 要求每周至少 {min_d} 天，候选人最多每周 {cand_d} 天。",
            })
        else:
            passed.append("每周出勤天数符合")

    # 5. 最短实习月数
    min_months = jd_schema.get("min_months")
    if min_months is not None:
        min_m = int(min_months)
        cand_m = cand.get("max_months")
        if cand_m is None:
            confirm.append({
                "type": "duration",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "可连续实习时长未填写",
                "detail": f"JD 要求连续实习至少 {min_m} 个月，请先确认时长。",
            })
        elif cand_m < min_m:
            failed.append({
                "type": "duration",
                "severity": "high",
                "status": "fail",
                "title": "可实习时长低于 JD 硬性要求",
                "detail": f"JD 要求至少连续 {min_m} 个月，候选人最长可实习 {cand_m} 个月。",
            })
        else:
            passed.append("实习时长符合")

    # 6. 硬性语言门槛（明确区分 PASS / FAIL / NEEDS_CONFIRMATION）
    cand_langs = cand.get("languages") or {}
    for hl in (jd_schema.get("hard_languages") or []):
        if not isinstance(hl, dict):
            continue
        lname = _canon_lang(hl.get("language") or "")
        req_lvl = str(hl.get("required_level") or "fluent").lower()
        if not lname:
            continue
        cand_lvl = cand_langs.get(lname, "unknown")
        if cand_lvl == "fluent":
            passed.append(f"{lname} 符合")
        elif cand_lvl == "written_basic":
            if req_lvl == "basic":
                passed.append(f"{lname} 基础读写符合")
            else:
                confirm.append({
                    "type": "language",
                    "severity": "medium",
                    "status": "needs_confirmation",
                    "title": f"{lname} 流利度待确认",
                    "detail": f"JD 要求流利 {lname}，候选人目前仅记录基础/书面水平（{cand_lvl}），需人工确认。",
                })
        elif cand_lvl in ("none", "beginner"):
            failed.append({
                "type": "language",
                "severity": "high",
                "status": "fail",
                "title": f"硬性语言门槛不满足（要求 {lname}）",
                "detail": f"JD 强制要求 {lname}（{req_lvl}），候选人资料记录为「{cand_lvl}」。",
            })
        else:
            confirm.append({
                "type": "language",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": f"硬性语言水平未知需确认（要求 {lname}）",
                "detail": f"JD 强制要求 {lname}（{req_lvl}），候选人资料未提供或标注未知，不可自动放行。",
            })

    # 7. 硬性技能（单项 AND + 二选一 OR 组；事实库未提及 -> NEEDS_CONFIRMATION，绝不自动 PASS！）
    for sk in (jd_schema.get("hard_skills") or []):
        sk_s = str(sk).strip()
        if not sk_s:
            continue
        if _skill_in_candidate(sk_s, cand):
            passed.append(f"技能 {sk_s} 符合")
        else:
            confirm.append({
                "type": "hard_skill",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": f"必备技能未在事实库确认（{sk_s}）",
                "detail": f"JD 明确要求必备「{sk_s}」，但事实库中未查到该技能使用记录，请确认是否真实掌握。",
            })

    for grp in (jd_schema.get("hard_skill_or_groups") or []):
        clean_grp = [str(x).strip() for x in (grp or []) if str(x).strip()]
        if not clean_grp:
            continue
        if any(_skill_in_candidate(x, cand) for x in clean_grp):
            passed.append(f"技能组 {'/'.join(clean_grp)} 符合")
        else:
            confirm.append({
                "type": "hard_skill",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": f"必备工具二选一未确认（{' 或 '.join(clean_grp)}）",
                "detail": f"JD 明确要求熟悉 {' 或 '.join(clean_grp)}，事实库中均未查到相关记录，请先确认。",
            })

    # 8. 硬性专业限定（仅当明确限定必须某类专业且与候选人专业明显不符时 FAIL）
    hard_majors = [str(m).strip() for m in (jd_schema.get("hard_majors") or []) if str(m).strip()]
    if hard_majors:
        if not cand.get("major_text"):
            confirm.append({
                "type": "major",
                "severity": "medium",
                "status": "needs_confirmation",
                "title": "专业要求待确认",
                "detail": f"JD 明确限定专业：{'/'.join(hard_majors)}，未读取到候选人专业信息。",
            })
        elif _major_matches(hard_majors, cand["major_text"]):
            passed.append("专业方向符合")
        else:
            failed.append({
                "type": "major",
                "severity": "high",
                "status": "fail",
                "title": "专业背景不符合 JD 硬性限定",
                "detail": f"JD 明确要求 {'/'.join(hard_majors)} 等相关专业，候选人教育背景未命中。",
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
        "warnings": failed + confirm,
    }


def evaluate_jd_eligibility_structured(
    jd_text: str,
    education_cards: list[dict],
    user_profile: dict | None = None,
    all_cards: list[dict] | None = None,
    baseline_override: dict | None = None,
    provider: str = "deepseek",
    cached_schema: dict | None = None,
) -> tuple[dict, dict, dict]:
    """
    端到端结构化资格预检（支持外部按 JD 缓存 schema，同一 JD 测多个候选人只调用 1 次 LLM！）。
    返回: (eval_result, jd_schema, llm_stats)
    """
    if cached_schema is not None:
        jd_schema, stats = cached_schema, {"cost_usd": 0.0, "cached": True}
    else:
        jd_schema, stats = extract_jd_hard_requirements(jd_text, provider=provider)
    cand = build_candidate_facts(
        education_cards=education_cards,
        user_profile=user_profile,
        all_cards=all_cards,
        baseline_override=baseline_override,
    )
    eval_res = evaluate_eligibility_against_schema(jd_schema, cand)
    return eval_res, jd_schema, stats
