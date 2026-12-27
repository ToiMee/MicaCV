"""
MicaCV | Step 4：零幻觉定向简历重构 + 确定性反幻觉 Diff 校验器
AI PM 核心设计：
1. Markdown-First + 中/英双语：所有中间定制版本一律先输出纯净 .md，最终人工确认后再导 PDF。
2. 纯净正文 + 文末顾问批注（用户拍板方案 A）：简历正文绝不编造数字、绝不插入碍眼占位符；
   针对缺少量化指标的原始卡片，在文末单列「可补充量化建议清单」引导用户补充真实数据。
3. 确定性反幻觉校验器（0 大模型成本）：逐项比对生成简历 vs 原始事实库卡片，
   自动拦截 AI 擅自脑补的「数字/百分比」和「未出现过的硬技术栈」，守死零吹牛红线！
"""

import json
import re
from src.eligibility import SKILL_ONTOLOGY, _NEG_CLAUSE_RE, _term_in_text, build_candidate_facts
from src.llm_client import call_llm
from src.rubrics import build_rubric_guidance

# 高风险硬技能/工具词典（用于确定性校验 AI 是否擅自塞入用户原始库中不存在的技能）
HARD_SKILL_LEXICON = [
    "Kubernetes", "K8s", "Docker", "PyTorch", "TensorFlow", "Spark", "Hadoop", "Kafka",
    "Milvus", "Pinecone", "FAISS", "LangChain", "LangGraph", "LlamaIndex", "vLLM",
    "SFT", "LoRA", "RLHF", "DPO", "RAG", "Fine-tuning", "微调",
    "SQL", "MySQL", "PostgreSQL", "Redis", "MongoDB",
    "Python", "Java", "C++", "Go", "Rust", "TypeScript", "JavaScript", "React", "Vue",
    "GeoPandas", "ArcGIS", "QGIS", "Scikit-learn", "Pandas", "Tableau", "PowerBI",
    "Figma", "Axure", "Jira", "Mixpanel", "Amplitude", "A/B测试", "A/B Testing",
    "Chrome Extension", "GitHub", "Excel",
]

# 提取商业/量化指标数字（排除常见年份 2018-2030 与日期格式，支持千分位逗号如 $2,100；英文单位加 \b 边界防 10 server-side tests 误判为 10 s）
METRIC_NUM_PATTERN = re.compile(
    r"(?<!\d)(?:HK\$\s*\d+(?:,\d{3})*(?:\.\d+)?|\$\s*\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:,\d{3})*(?:\.\d+)?\s*(?:个百分点|百分点|pp\b|%|％|倍|万|萬|千|亿|k\+|M\+|名|人|份|家|个月|个|區|区|周|天|小时|ms\b|s\b|sec\b|secs\b|stars?\b))",
    re.IGNORECASE,
)

# 高风险未授权承诺/到岗/现居地捏造模式（防止模型为了迎合 HR 评审擅自编造到岗时间、出勤天数或居住地）
UNAUTHORIZED_CLAIM_PATTERNS = [
    re.compile(r"可提前.{0,8}入职"),
    re.compile(r"提前.{0,4}转正|接受.{0,6}实习转正"),
    re.compile(r"已协调.{0,6}课程"),
    re.compile(r"现居[\u4e00-\u9fa5A-Za-z]{2,8}"),
    re.compile(r"(?:随时|立即|即刻)到岗"),
    re.compile(r"每周.{0,6}[1-7一二三四五六七]\s*天"),
    re.compile(r"(?:可持续|连续实习)\s*\d+\s*个月"),
]

# 无依据行业兴趣/热爱编造模式（当事实库与兴趣栏均未提供该领域依据时，拦截模型擅自编造“对XX有真实兴趣”）
UNGROUNDED_INTEREST_PATTERNS = [
    re.compile(r"对([\u4e00-\u9fa5A-Za-z0-9+＋/、]{2,16}?)(?:有真实兴趣|有浓厚兴趣|有深入兴趣|抱有极大热情|充满热情|极具热情)"),
    re.compile(r"长期关注([\u4e00-\u9fa5A-Za-z0-9+＋/、]{2,14})"),
    re.compile(r"(?:genuine|strong|deep)\s+(?:interest|passion)\s+(?:in|for)\s+([A-Za-z0-9 &/\-]{3,32})", re.IGNORECASE),
]

# V1.6 / V2.1 语义事实边界校验（0 LLM 成本，支持中英文）：
# 1) 拦截将“模拟/测算”夸大为“实际落地”；2) 拦截将“协助/带领下参与”夸大为“独立运营/全权负责/independently operated”；
# 3) 拦截将“随机森林预测模型”与“社区服务缺口识别”发生因果方法混淆。
SIMULATION_ACTUAL_CLAIM_RE = re.compile(r"(实际覆盖|已覆盖|真实覆盖|成功覆盖|落地覆盖|实际服务|已服务)")
SIMULATION_QUALIFIER_RE = re.compile(r"(模拟|仿真|测算|预估|假设|沙盘|理论)")
OWNERSHIP_ESCALATION_RE = re.compile(
    r"(独立运营|独立负责全盘|独自操盘|独立主导全流程|全权负责|一人独立完成|"
    r"independently\s+(?:operated|managed|ran)|solely\s+(?:operated|managed|ran))",
    re.IGNORECASE,
)
SOURCE_COLLAB_MARKER_RE = re.compile(r"(在他人带领下|在导师指导下|协助|辅助|小组分工|组内负责|共同完成|配合|参与[^。\n]{0,36}运营)")
CAUSAL_RF_GAP_CONFUSION_RE = re.compile(
    r"(?:随机森林|Random\s+Forest)[^。\n]{0,24}(?:识别|发现|测算|定位)[^。\n]{0,14}(?:服务缺口|覆盖缺口|缺口街区|service\s+gaps?)",
    re.IGNORECASE,
)

# V2.0 无依据 JD 方法论热词拦截（防止模型把 JD 原文里候选人未实际做过的方法论黑话硬抄进 Profile 或正文）
UNGROUNDED_METHOD_BUZZWORDS = [
    "漏斗拆解",
    "转化漏斗搭建",
    "全链路增长模型",
    "A/B实验体系",
    "归因模型搭建",
]

# V3.1 无依据定性效果断言拦截（不禁止真实的定性交付物/反馈/用途，只拦截原卡未证实的效果/收益断言！）
UNGROUNDED_EFFECT_PATTERNS: list[tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"(?:减少|降低|缩短|节省|节约|有效避免|避免|显著提升|有效提升|大幅提升|提高|提升|加快)(?:了)?"
            r"(重复答疑|答疑次数|答疑成本|沟通成本|人工成本|排查时间|响应时间|工作量|出错率|错误率|差错率|漏检率|流失率|"
            r"团队效率|工作效率|运营效率|处理效率|转化率|留存率|完成率|满意度|复用率)"
        ),
        "zh_effect",
    ),
    (
        re.compile(r"(?:供|便于|方便)(?:后续|团队|新人|其他)[\u4e00-\u9fff]{0,8}(直接取用|直接使用|直接复用|参考复用)"),
        "zh_reuse",
    ),
    (
        re.compile(r"(?:剔除|过滤|筛选掉)(?:了)?(无效问卷|异常问卷|无效样本)"),
        "zh_clean",
    ),
    (
        re.compile(
            r"\b(?:reduc(?:e|ed|ing)|cut(?:ting)?|sav(?:e|ed|ing)|improv(?:e|ed|ing)|boost(?:ed|ing)?|increas(?:e|ed|ing))\s+"
            r"(repeat(?:ed)?\s+(?:questions|inquiries)|communication\s+costs?|troubleshooting\s+time|response\s+time|"
            r"error\s+rates?|defect\s+rates?|team\s+efficiency|operational\s+efficiency|workflow\s+efficiency|"
            r"conversion\s+rates?|completion\s+rates?|user\s+satisfaction)\b",
            re.IGNORECASE,
        ),
        "en_effect",
    ),
    (
        re.compile(r"\b(?:removed|filtered\s+out|excluded)\s+(invalid\s+(?:questionnaires?|surveys?|responses?))\b", re.IGNORECASE),
        "en_clean",
    ),
    (
        re.compile(r"\bfor\s+(direct\s+reuse)\s+by\s+(?:subsequent|future)\s+(?:courses?|teams?|cohorts?)\b", re.IGNORECASE),
        "en_reuse",
    ),
]

_GENERIC_JD_OBJECTS = {
    "报告", "总结", "文档", "记录", "表格", "数据", "内容", "脚本", "方案", "流程",
    "清单", "问题", "材料", "资料", "说明", "结果", "分析", "汇报", "文案", "信息",
    "周报", "日报", "月报", "指标", "需求", "反馈", "用户", "客户", "团队", "项目",
    "分析报告", "调研报告", "工作文档", "数据表", "数据整理", "汇报材料", "使用说明", "操作说明",
    "项目文档", "活动方案", "内容策划", "数据分析", "市场分析", "竞品分析", "问题记录",
}


def _extract_jd_exclusive_action_phrases(jd_text: str) -> list[tuple[str, str]]:
    """
    从 JD 原文提取高辨识度职责动宾短语 `(exact_phrase, object_core)`，用于拦截模型把 JD 独有动作
    （如「注明调查局限」「剔除无效问卷」「建立数据字典」）反抄进事实库并无此事的过往卡片。
    """
    if not jd_text or not jd_text.strip():
        return []
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    # 高特异度中文动作（2–6 字宾语）
    for m in re.finditer(r"(注明|剔除|抽样|核销|回访|质检|标定)([\u4e00-\u9fff]{2,6})", jd_text):
        phrase = m.group(0).strip()
        obj = m.group(2).strip()
        if obj in _GENERIC_JD_OBJECTS or phrase in seen:
            continue
        seen.add(phrase)
        found.append((phrase, obj))
    # 常见动词 + 高特异度宾语（3–6 字且不在通用词表内）
    for m in re.finditer(r"(撰写|编写|建立|搭建|制定|输出)([\u4e00-\u9fff]{3,6})", jd_text):
        phrase = m.group(0).strip()
        obj = m.group(2).strip()
        if obj in _GENERIC_JD_OBJECTS or any(obj.endswith(g) for g in ("报告", "文档", "说明", "记录", "材料", "资料", "清单", "方案")) or phrase in seen:
            continue
        seen.add(phrase)
        found.append((phrase, obj))
    # 英文高特异度 JD 职责短语
    jd_low = jd_text.lower()
    for en_phrase, en_obj in [
        ("note survey limitations", "limitations"),
        ("document survey limitations", "limitations"),
        ("survey limitations", "limitations"),
        ("data limitations", "limitations"),
        ("invalid questionnaires", "invalid"),
        ("invalid responses", "invalid"),
        ("attribution model", "attribution"),
        ("pricing strategy", "pricing"),
    ]:
        if en_phrase in jd_low and en_phrase not in seen:
            seen.add(en_phrase)
            found.append((en_phrase, en_obj))
    return found

_INTEREST_STOP_TOKENS = {"行业", "领域", "方向", "产品", "技术", "工作", "发展", "生态", "体验", "数字", "数字化", "the", "and", "for", "with"}


_BILINGUAL_INTEREST_SYNONYMS: dict[str, list[str]] = {
    "photography": ["摄影", "影像"],
    "street": ["街景", "城市"],
    "cultural": ["文化", "文博", "历史", "艺术"],
    "culture": ["文化", "文博", "历史", "艺术"],
    "museum": ["博物馆", "石窟", "展陈"],
    "heritage": ["遗产", "文物", "石窟"],
    "narrative": ["叙事", "互动"],
    "interactive": ["互动", "交互"],
    "smart": ["智能家居"],
    "open": ["开源"],
    "running": ["跑步"],
    "retail": ["零售"],
    "community": ["社区", "公共服务"],
}


def _topic_supported_in_source(topic: str, source_corpus: str) -> bool:
    """检查兴趣声明中的核心领域关键词是否至少有一项真实出现在事实库/兴趣栏中（兼容中英双语翻译）。"""
    src_low = source_corpus.lower()
    en_tokens = [w.lower() for w in re.findall(r"[A-Za-z]{3,}", topic) if w.lower() not in _INTEREST_STOP_TOKENS]
    for w in en_tokens:
        if w in src_low:
            return True
        for zh_eq in _BILINGUAL_INTEREST_SYNONYMS.get(w, []):
            if zh_eq in source_corpus:
                return True
    zh_chunks = re.findall(r"[\u4e00-\u9fa5]{2,}", topic)
    zh_bi = []
    for ch in zh_chunks:
        cleaned = ch
        for stp in ("数字化", "行业", "领域", "方向", "产品", "生态", "内容", "融合"):
            cleaned = cleaned.replace(stp, " ")
        for seg in cleaned.split():
            if len(seg) >= 2:
                for i in range(len(seg) - 1):
                    bg = seg[i:i + 2]
                    if bg not in _INTEREST_STOP_TOKENS:
                        zh_bi.append(bg)
    if not zh_bi and not en_tokens:
        return True
    return any(bg in source_corpus for bg in zh_bi)


def _card_corpus_text(card: dict) -> str:
    m = card["meta"]
    return "\n".join([
        str(m.get("title", "")),
        str(m.get("org", "")),
        str(m.get("role", "")),
        str(m.get("period", "")),
        " ".join(str(x) for x in m.get("verified_skills", [])),
        " ".join(str(x) for x in m.get("verified_metrics", [])),
        str(card.get("body", "")),
    ])


def _match_title_card_ids(line: str, source_cards: list[dict]) -> list[str]:
    """仅按条目标题文本匹配对应的原子事实卡片 ID（兼容「标题｜角色」与「机构｜标题（角色）」两种顺序）。"""
    cleaned = re.sub(r"\[溯源:[^\]]+\]", "", line)
    plain = re.sub(r"[*#`]", "", cleaned).strip()
    if not plain or plain.startswith("-"):
        return []
    raw_segs = [re.sub(r"[（(][^）)]{1,12}[）)]$", "", s).strip().lower() for s in re.split(r"[|｜]", plain)]
    segs = [
        s for s in raw_segs
        if len(s) >= 3 and not re.fullmatch(r"\d{4}[\.\-/]\d{1,2}(?:\s*[–\-~—至]\s*(?:\d{4}[\.\-/]\d{1,2}|至今|present|current))?", s, re.IGNORECASE)
    ]
    if not segs:
        return []
    matched = []
    for c in source_cards:
        cid = c["meta"].get("id", "")
        if c["meta"].get("category") in ("domain_profile", "interests") or cid.startswith("ephemeral_"):
            continue
        title_left = re.sub(r"[（(][^）)]{1,12}[）)]$", "", re.split(r"[|｜]", str(c["meta"].get("title", "")))[0]).strip().lower()
        if len(title_left) >= 3 and any((title_left in seg or seg in title_left) for seg in segs):
            matched.append(cid)
    return matched if len(matched) == 1 else []


def _match_header_card_ids(line: str, source_cards: list[dict]) -> tuple[list[str], str]:
    """
    结合条目标题与 `[溯源: exp_xx]` 标签绑定对应卡片 ID；
    若标题明确指向卡片 A，却被错贴了卡片 B 的溯源标签，优先锁定标题对应的真实卡片 A 并返回错贴告警！
    """
    title_cids = _match_title_card_ids(line, source_cards)
    tag_groups = re.findall(r"\[溯源:\s*([^\]]+)\]", line)
    tag_cids = [
        cid
        for grp in tag_groups
        for cid in re.split(r"[,，、\s]+", grp.strip())
        if cid
    ]
    extra_foreign_tags = [
        cid for cid in tag_cids
        if cid not in title_cids and not cid.startswith("ephemeral_") and cid != "domain_profile"
    ]
    if title_cids and extra_foreign_tags:
        return title_cids, f"溯源标签错贴({','.join(extra_foreign_tags)}≠{','.join(title_cids)})"
    if title_cids:
        return title_cids, ""
    if tag_cids:
        return tag_cids, ""
    return [], ""


# 指标单位语义组：防止原库里的 "3%" 误放行简历里编造的 "3天" 或 "3个月"
UNIT_GROUPS = [
    {"%", "％", "pp", "个百分点", "百分点"},
    {"天"},
    {"个月"},
    {"周"},
    {"小时"},
    {"万", "萬"},
    {"千"},
    {"亿"},
    {"倍"},
    {"名", "人"},
    {"份"},
    {"家"},
    {"个", "处", "单", "条"},
    {"$", "hk$", "美元", "usd"},
]


def _unit_compatible_in_source(num_core: str, unit_raw: str, source_corpus: str) -> bool:
    """要求数字与语义兼容单位在原始事实库中同时贴近出现，杜绝 3% 误放行 3天 / 6个佛龛误放行 6个月。"""
    num_plain = num_core.replace(",", "")
    source_norm = re.sub(r"(?<=\d),(?=\d{3}\b)", "", source_corpus)
    u = unit_raw.strip().lower()
    if not u:
        return num_plain in source_norm
    allowed_units = {u}
    for grp in UNIT_GROUPS:
        if u in grp:
            allowed_units = grp
            break
    for m in re.finditer(rf"(?<!\d){re.escape(num_plain)}(?!\d)", source_norm):
        line_start = source_norm.rfind("\n", 0, m.start()) + 1
        line_end = source_norm.find("\n", m.end())
        if line_end == -1:
            line_end = len(source_norm)
        # 仅在同行且紧邻数字的 5 字符内匹配单位，绝不跨行误认
        left_seg = source_norm[max(line_start, m.start() - 4): m.start()].lower()
        right_seg = source_norm[m.end(): min(line_end, m.end() + 5)].lower()
        window = left_seg + right_seg
        if any(au in window for au in allowed_units):
            return True
    return False


_NEG_BOUNDARY_LINE_RE = re.compile(
    r"(?:没有|未独立|未曾|未能|未做|未直接|未涉及|未接触|未负责|未策划|未开展|未实现|不含|不可声称|不能声称|非随机对照|非上线|非真实|未作归因|仅限|仅用|仅中文|no\s+\w+|without\s+\w+|did\s+not\s+\w+|cannot\s+claim|not\s+responsible\s+for)",
    re.IGNORECASE,
)

# 双语概念对齐表（供卡片否定事实极性核验 & 关键证据锚点跨语种单位/语义核验复用，拒绝逐案硬编码正则堆砌）
BILINGUAL_CONCEPT_LEXICON: list[tuple[str, list[str]]] = [
    ("英文教程/英文操作说明", ["英文教程", "英文操作说明", "英文使用说明", "english tutorial", "english manual", "english guide", "english reproducibility note", "english user guide"]),
    ("A/B实验", ["a/b实验", "a/b试验", "a/b测试", "a/b test", "a/b testing", "split test"]),
    ("供应商沟通/谈判", ["供应商沟通", "供应商谈判", "supplier communication", "supplier negotiation", "vendor negotiation"]),
    ("采购与定价决策", ["采购决策", "定价决策", "pricing decision", "procurement decision"]),
    ("正式流程文档交付", ["正式流程文档", "sop文档交付", "标准流程手册", "formal process document", "official sop manual"]),
    ("文物修复/三维扫描/独立讲解", ["文物修复", "三维扫描", "独立讲解", "artifact restoration", "3d scanning", "independently guided"]),
    ("收费客户/企业客户", ["收费客户", "企业客户", "paid client", "enterprise client", "commercial client"]),
    ("生产部署/CI流水线", ["生产部署", "生产ci部署", "上线网站", "production deployment", "production ci", "deployed to production"]),
    ("第二轮测试/完成率提升", ["第二轮测试", "二轮测试", "完成率提升", "second-round test", "second round usability", "improved completion rate"]),
    ("付费广告投放/活动预算", ["付费广告", "商业广告投放", "主导活动预算", "paid advertising", "ad spend", "managed event budget"]),
    ("远程自动控制/产量提高", ["远程自动控制", "产量提高", "remote automatic control", "yield increase"]),
    ("满意度调查", ["满意度调查", "satisfaction survey"]),
    ("正式交通规划/改线", ["正式交通规划", "改变公交路线", "official transit planning", "rerouted bus"]),
]

# 关键证据锚点中英单位/核心语义映射（用于校验锚点数字在同一卡片区块内的单位与语义匹配，拦截 "17条短视频" 冒充 "17项自动化检查"）
ANCHOR_SEMANTIC_GROUPS: list[set[str]] = [
    {"项", "检查", "测试", "自动化", "用例", "check", "checks", "test", "tests", "automated", "pytest", "case", "cases"},
    {"次", "场", "开放日", "实验课", "实验", "活动", "session", "sessions", "open day", "open days", "lab", "labs", "event", "events", "time", "times"},
    {"播放", "浏览", "曝光", "view", "views", "play", "plays", "impression", "impressions"},
    {"页", "说明", "文档", "手册", "指引", "page", "pages", "one-page", "1-page", "guide", "manual", "instruction", "instructions", "doc", "note", "notes"},
    {"条", "登记", "记录", "明细", "读数", "异常", "重复", "评论", "短视频", "视频", "registration", "registrations", "entry", "entries", "line", "lines", "transaction", "transactions", "record", "records", "log", "logs", "reading", "readings", "anomaly", "anomalies", "duplicate", "duplicates", "comment", "comments", "short video", "videos", "video", "clip", "clips"},
    {"类", "种", "投诉", "问题", "category", "categories", "type", "types", "theme", "themes", "complaint", "complaints", "issue", "issues"},
    {"张", "海报", "数据表", "表", "poster", "posters", "table", "tables", "sheet", "sheets"},
    {"台", "设备", "传感器", "device", "devices", "unit", "units", "sensor", "sensors"},
    {"名", "人", "居民", "同学", "访客", "粉丝", "关注者", "用户", "resident", "residents", "student", "students", "classmate", "classmates", "user", "users", "tester", "testers", "visitor", "visitors", "follower", "followers", "participant", "participants"},
    {"个", "处", "座", "街区", "佛龛", "缺口", "中心", "sku", "skus", "tract", "tracts", "block", "blocks", "neighborhood", "niche", "niches", "gap", "gaps", "center", "centers"},
    {"单", "订单", "成交", "order", "orders", "deal", "deals"},
    {"美元", "元", "$", "usd", "hk$", "gmv"},
    {"份", "周报", "汇总", "问卷", "报告", "report", "reports", "summary", "summaries", "questionnaire", "questionnaires", "survey", "surveys"},
    {"小时", "hour", "hours", "hr", "hrs"},
    {"粤语", "普通话", "英语", "英文", "口语", "沟通", "cantonese", "mandarin", "english", "spoken", "oral", "bilingual"},
]

_CN_NUM_MAP = {"一": "1", "二": "2", "两": "2", "三": "3", "四": "4", "五": "5", "六": "6", "七": "7", "八": "8", "九": "9", "十": "10"}
_EN_NUM_WORDS = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine", "10": "ten"}

_LINE_NEGATION_GUARD_RE = re.compile(
    r"(?:非随机|不作|未做|未曾|不含|没有|并无|尚无|均无|无(?:相关|正式|直接|明确|额外|单独|该|此)|非|"
    r"由主管负责|由教师负责|由馆员负责|由团队负责|"
    r"without|no\s+|not\s+|non-?random|did\s+not|remained\s+with|"
    r"handled\s+by\s+(?:the\s+)?(?:supervisor|staff|instructor|team)|staff-led)",
    re.IGNORECASE,
)

_LOCAL_EFFECT_NEG_PREFIX_RE = re.compile(
    r"(?:未验证|未评估|未证实|未测算|未开展|未做|未能|没有|并非|并非用于|did\s+not|without|not\s+verified\s+to|no\s+evidence\s+of)\s*$",
    re.IGNORECASE,
)


def _strip_negated_clauses(text: str) -> str:
    """剥离原始卡片中的显式否定子句，确保『没有SQL / 未接触Docker』绝不成为硬技能白名单的正面证据！"""
    kept: list[str] = []
    for ln in str(text or "").splitlines():
        for sent in re.split(r"[。；;！!]", ln):
            for cl in re.split(r"[，,]", sent):
                c_s = cl.strip()
                if not c_s:
                    continue
                neg_m = _NEG_CLAUSE_RE.search(c_s)
                if neg_m:
                    before = c_s[:neg_m.start()].strip()
                    if before:
                        kept.append(before)
                else:
                    kept.append(c_s)
    return "\n".join(kept)


def extract_card_negative_boundaries(card: dict) -> list[dict]:
    """
    结构化提取单张事实卡的明确否定边界（带 card_id 与原文 quote 出处）：
      1. 匹配双语概念词表中的明确否定声明；
      2. 动态提取卡片中『没有X / 未做X / 未负责X / 无X』的具体中文核心名词短语（3–8 字），实现零堆砌泛化。
    """
    cid = str(card.get("meta", {}).get("id", "card"))
    body = str(card.get("body", ""))
    boundaries: list[dict] = []
    seen_labels: set[str] = set()

    for ln in body.splitlines():
        for sent in re.split(r"[。；;！!]", ln):
            s_clean = sent.strip().lstrip("-*• ").strip()
            if not s_clean or not _NEG_BOUNDARY_LINE_RE.search(s_clean):
                continue
            for cl in re.split(r"[，,]", s_clean):
                cl_s = cl.strip()
                if not cl_s or not (_NEG_BOUNDARY_LINE_RE.search(cl_s) or _NEG_CLAUSE_RE.search(cl_s)):
                    continue
                cl_low = cl_s.lower()
                # (1) 双语规范概念匹配
                for label, phrases in BILINGUAL_CONCEPT_LEXICON:
                    if any(p in cl_low for p in phrases) or (label == "A/B实验" and ("a/b" in cl_low or "非随机对照" in cl_low)):
                        if label not in seen_labels:
                            seen_labels.add(label)
                            boundaries.append({
                                "card_id": cid,
                                "label": label,
                                "forbidden_phrases": phrases,
                                "quote": cl_s,
                            })
                # (2) 通用中文否定宾语动态抽取（如 "没有游戏赛事运营经历" -> 禁止声称 "游戏赛事运营"）
                for m_dyn in re.finditer(
                    r"(?:没有|未做|未曾|未负责|未开展|未策划|未实现|无|不含)\s*([\u4e00-\u9fffA-Za-z0-9/]{3,16})",
                    cl_s,
                ):
                    raw_obj = m_dyn.group(1)
                    for part in re.split(r"[、或和及/]", raw_obj):
                        obj = re.sub(r"(?:经历|经验|实操|工作|能力|记录|部署|认证)$", "", part.strip())
                        if len(obj) >= 3 and obj not in seen_labels:
                            seen_labels.add(obj)
                            boundaries.append({
                                "card_id": cid,
                                "label": obj,
                                "forbidden_phrases": [obj.lower()],
                                "quote": cl_s,
                            })
    return boundaries


def _format_cards_as_truth_ledger(cards: list[dict]) -> str:
    """将入选的本地原子卡片拼接为结构化唯一事实源（Truth Ledger），并高亮卡片中的明确否定边界。"""
    blocks = []
    for idx, c in enumerate(cards, 1):
        m = c["meta"]
        body_lines = []
        for ln in str(c["body"]).splitlines():
            if _NEG_BOUNDARY_LINE_RE.search(ln):
                body_lines.append(f"{ln}  [⚠️ 明确否定边界 — 严禁违背或扩写]")
            else:
                body_lines.append(ln)
        blocks.append(
            f"### [卡片 {idx} | id={m['id']}]\n"
            f"- 标题: {m.get('title')}\n"
            f"- 分类: {m.get('category')} | 机构: {m.get('org')} | 角色: {m.get('role')} | 时间: {m.get('period')}\n"
            f"- 已核实技能 (verified_skills): {m.get('verified_skills', [])}\n"
            f"- 已核实数字 (verified_metrics): {m.get('verified_metrics', [])}\n"
            f"- 原始事实正文:\n" + "\n".join(body_lines) + "\n"
        )
    return "\n".join(blocks)


def _split_resume_and_advisor_notes(full_md: str) -> tuple[str, str]:
    """拆分「纯净定制简历正文」与「文末 MicaCV 顾问批注区」，确保反幻觉校验聚焦在可投递简历正文。"""
    marker = "## 🧭 MicaCV 顾问批注区"
    en_marker = "## 🧭 MicaCV Advisor Notes"
    for m in (marker, en_marker):
        if m in full_md:
            idx = full_md.index(m)
            return full_md[:idx].strip(), full_md[idx:].strip()
    return full_md.strip(), ""


def verify_anti_hallucination(
    tailored_full_md: str,
    source_cards: list[dict],
    all_vault_cards: list[dict] | None = None,
    language: str = "ZH",
    jd_text: str = "",
) -> dict:
    """
    确定性反幻觉 Diff 校验器（0 大模型调用）：
    仅扫描「纯净定制简历正文」，与唯一事实库逐项比对：
      0. 空文本/异常截断检测（杜绝自动修复返回空简历却判 0 违规）；
      1. 脑补数字 + 跨卡片错位数字检测（按 `[溯源: exp_xx]` / 条目标题精确绑定到对应卡片，防止把 A 项目数字挪给 B 项目）；
      2. 虚构硬技能检测（比对全量事实库卡片）；
      3. 未授权到岗/现居/提前入职承诺 + 无依据行业兴趣声明检测。
    """
    resume_body, _ = _split_resume_and_advisor_notes(tailored_full_md)

    # 1) 数字/指标严格锚定本次入选卡片，并建立每张卡片独立语料索引（防跨卡片挪数字）
    card_corpus_map: dict[str, str] = {}
    shared_supplements: list[str] = []
    source_corpus_parts = []
    for c in source_cards:
        cid = c["meta"].get("id", "")
        c_txt = _card_corpus_text(c)
        if cid:
            card_corpus_map[cid] = c_txt
        if c["meta"].get("category") in ("domain_profile", "interests") or cid.startswith("ephemeral_"):
            shared_supplements.append(c_txt)
        source_corpus_parts.append(c_txt)
    source_corpus = "\n".join(source_corpus_parts)
    shared_supp_text = "\n".join(shared_supplements)

    # 2) 硬技能结构化正反事实源（严格过滤显式否定子句，杜绝『不会SQL / 没有Python』被当作正面技能白名单！）
    skill_cards = all_vault_cards if all_vault_cards else source_cards
    edu_for_facts = [c for c in skill_cards if c.get("meta", {}).get("category") == "education"]
    cand_skill_store = build_candidate_facts(edu_for_facts, all_cards=skill_cards).get("skill_facts", {})
    positive_skill_parts = [
        "\n".join([
            str(c["meta"].get("title", "")),
            " ".join(str(x) for x in (c["meta"].get("verified_skills") or [])),
            _strip_negated_clauses(c.get("body", "")),
        ])
        for c in skill_cards
    ]
    source_lower = "\n".join(positive_skill_parts).lower()
    skill_corpus_parts = [_card_corpus_text(c) for c in skill_cards]
    card_neg_boundaries_map: dict[str, list[dict]] = {
        str(c["meta"].get("id", "")): extract_card_negative_boundaries(c)
        for c in source_cards
        if c["meta"].get("id")
    }
    global_neg_boundaries: list[dict] = [
        b
        for c in skill_cards
        if c.get("meta", {}).get("category") in ("domain_profile", "education")
        for b in extract_card_negative_boundaries(c)
    ]

    # 剔除 Markdown 溯源注释/链接干扰（含无协议前缀的 github.com/...）
    clean_body = re.sub(r"\[溯源:[^\]]+\]", "", resume_body)
    clean_body = re.sub(r"https?://\S+", "", clean_body)
    clean_body = re.sub(r"(?:www\.)?github\.com/\S+", "", clean_body, flags=re.IGNORECASE)

    hallucinated_numbers: list[str] = []
    hallucinated_skills: list[str] = []
    hallucinated_claims: list[str] = []
    jd_exclusive_phrases = _extract_jd_exclusive_action_phrases(jd_text)

    # 0. 空正文或异常截断拦截（P0 防线：绝不把空文本判为 0 违规通过！）
    if len(clean_body.strip()) < 80:
        hallucinated_claims.append("简历正文为空或异常截断")
        return {
            "zero_hallucination_pass": False,
            "empty_or_truncated": True,
            "hallucination_count": 1,
            "hallucinated_numbers": [],
            "hallucinated_skills": [],
            "hallucinated_claims": hallucinated_claims,
        }

    # 1. 检测脑补数字 & 跨卡片错位数字（逐行按卡片归属校验）
    current_entry_cids: list[str] = []
    in_summary_section = False
    for raw_ln in resume_body.splitlines():
        st_ln = raw_ln.strip()
        if not st_ln:
            continue
        if re.match(r"^#{1,2}\s+", st_ln):
            current_entry_cids = []
            in_summary_section = bool(re.search(r"个人简介|profile|summary|技能|skills", st_ln, re.IGNORECASE))
            continue

        is_bullet = bool(re.match(r"^[-*+]\s+", st_ln))
        is_entry_header = (not is_bullet) and (st_ln.startswith("**") or bool(re.match(r"^#{3,4}\s+", st_ln)))
        if in_summary_section:
            active_cids = []
        else:
            # 仅在条目标题行（含 **标题** 或 ### 三级标题）核对标题与溯源标签是否一致；错贴溯源标签直接告警并锁定真实标题卡片
            if is_entry_header:
                current_entry_cids, tag_mismatch_msg = _match_header_card_ids(st_ln, source_cards)
                if tag_mismatch_msg and tag_mismatch_msg not in hallucinated_claims:
                    hallucinated_claims.append(tag_mismatch_msg)
                active_cids = current_entry_cids
            else:
                explicit_tags = re.findall(r"\[溯源:\s*([^\]]+)\]", st_ln)
                if explicit_tags:
                    tag_cids = [
                        cid
                        for grp in explicit_tags
                        for cid in re.split(r"[,，、\s]+", grp.strip())
                        if cid
                    ]
                    extra_foreign = [
                        cid for cid in tag_cids
                        if cid not in current_entry_cids and not cid.startswith("ephemeral_") and cid != "domain_profile"
                    ]
                    if current_entry_cids and extra_foreign:
                        msg = f"溯源标签错贴({','.join(extra_foreign)}≠{','.join(current_entry_cids)})"
                        if msg not in hallucinated_claims:
                            hallucinated_claims.append(msg)
                        active_cids = current_entry_cids
                    else:
                        active_cids = tag_cids
                else:
                    active_cids = current_entry_cids

        # 若该行已明确归属到某张/某几张卡片，仅以对应卡片语料（+共享临时补充）作为校验库，严禁跨项目挪数字！
        valid_cids = [cid for cid in active_cids if cid in card_corpus_map]
        if valid_cids:
            line_corpus = "\n".join([card_corpus_map[cid] for cid in valid_cids] + ([shared_supp_text] if shared_supp_text else []))
        else:
            line_corpus = source_corpus

        clean_ln = re.sub(r"\[溯源:[^\]]+\]", "", st_ln)
        clean_ln = re.sub(r"https?://\S+", "", clean_ln)
        clean_ln = re.sub(r"(?:www\.)?github\.com/\S+", "", clean_ln, flags=re.IGNORECASE)

        for m in METRIC_NUM_PATTERN.finditer(clean_ln):
            token = m.group().strip()
            num_m = re.search(r"\d+(?:,\d{3})*(?:\.\d+)?", token)
            num_core = num_m.group()
            num_plain = num_core.replace(",", "")
            unit_part = token.replace(num_core, "").strip()
            # 跳过纯年份数字（2018-2030）以及 "0到1" / "0-1" 常见产品惯用表达
            if num_plain.isdigit() and 2018 <= int(num_plain) <= 2030:
                continue
            if token in {"1个", "1名"} and "0" in clean_ln[max(0, m.start() - 5):m.end() + 5]:
                continue
            if not _unit_compatible_in_source(num_core, unit_part, line_corpus):
                # 区分“完全虚构”与“跨卡片挪用”，清晰告知修复器与用户
                if valid_cids and _unit_compatible_in_source(num_core, unit_part, source_corpus):
                    label = f"{token}(跨经历错位:{','.join(valid_cids)})"
                else:
                    label = token
                if label not in hallucinated_numbers:
                    hallucinated_numbers.append(label)

        # 1b. V1.6 语义边界校验（仅在经历正文逐行比对所属卡片语料，0 LLM 成本）：
        # (a) 禁止将「模拟/测算」改写为「实际覆盖/已服务」
        if not in_summary_section:
            sim_claim = SIMULATION_ACTUAL_CLAIM_RE.search(clean_ln)
            if (
                sim_claim
                and not SIMULATION_QUALIFIER_RE.search(clean_ln)
                and SIMULATION_QUALIFIER_RE.search(line_corpus)
                and not SIMULATION_ACTUAL_CLAIM_RE.search(line_corpus)
            ):
                msg = f"语义失真(将模拟/测算写为实际落地:{sim_claim.group(1)})"
                if msg not in hallucinated_claims:
                    hallucinated_claims.append(msg)

            # (b) 禁止将「在他人带领下/参与/协助」夸大为「独立运营/全权负责/independently operated」
            own_claim = OWNERSHIP_ESCALATION_RE.search(clean_ln)
            if (
                valid_cids
                and own_claim
                and SOURCE_COLLAB_MARKER_RE.search(line_corpus)
                and own_claim.group(1).lower() not in line_corpus.lower()
                and not re.search(r"独立运营|独立主导|独自操盘|全权负责|independently\s+operated", line_corpus, re.IGNORECASE)
            ):
                msg = f"职责夸大(原库为协作/带领下参与，不可写成{own_claim.group(1)}:{','.join(valid_cids)})"
                if msg not in hallucinated_claims:
                    hallucinated_claims.append(msg)

            # (c) V2.1 因果方法混淆拦截（防止把随机森林租金预测与15分钟步行圈/MCLP社区服务缺口识别混为一谈）
            rf_conf = CAUSAL_RF_GAP_CONFUSION_RE.search(clean_ln)
            if rf_conf and not CAUSAL_RF_GAP_CONFUSION_RE.search(line_corpus):
                msg = f"因果混淆(随机森林用于预测而非识别服务缺口:{rf_conf.group(0)[:24]})"
                if msg not in hallucinated_claims:
                    hallucinated_claims.append(msg)

            # (d) V3.0 结构化卡片否定事实极性核验（全局候选人否定边界 + 当前卡片局部否定边界，均保留 card_id 与原文出处）
            local_neg_bounds = [
                b for cid in valid_cids for b in card_neg_boundaries_map.get(cid, [])
            ] if valid_cids else [
                b for blist in card_neg_boundaries_map.values() for b in blist
            ]
            active_neg_bounds = global_neg_boundaries + local_neg_bounds
            clean_ln_low = clean_ln.lower()
            line_corpus_low = line_corpus.lower()
            for nb in active_neg_bounds:
                hit_phrase = any(
                    (_term_in_text(fp, clean_ln_low) if re.fullmatch(r"[a-z0-9 /\-]+", fp) else (fp in clean_ln_low))
                    for fp in nb["forbidden_phrases"]
                )
                if not hit_phrase or _LINE_NEGATION_GUARD_RE.search(clean_ln):
                    continue
                # V3.1.1 精准防串区：当当前行未绑定卡片 ID（如纯英文翻译条目无溯源标签）且另一张入选卡片正面包含该短语（如 exp_06_a 标题就是 "满意度调查"），
                # 绝不把 exp_05_a 的局部否定边界错扣到 exp_06_a 头上！
                if (not valid_cids) and (nb not in global_neg_boundaries):
                    other_pos_hit = False
                    for oc_id, oc_txt in card_corpus_map.items():
                        if oc_id == nb["card_id"]:
                            continue
                        oc_pos = _strip_negated_clauses(oc_txt).lower()
                        if any(
                            (_term_in_text(fp, oc_pos) if re.fullmatch(r"[a-z0-9 /\-]+", fp) else (fp in oc_pos))
                            for fp in nb["forbidden_phrases"]
                        ):
                            other_pos_hit = True
                            break
                    if other_pos_hit:
                        continue
                msg = f"违背卡片否定边界([{nb['card_id']}] 原卡明确无「{nb['label']}」: {nb['quote']})"
                if msg not in hallucinated_claims:
                    hallucinated_claims.append(msg)

            # (e) V3.1 无依据定性效果断言拦截（允许真实定性交付物/反馈/用途，仅拦截原卡无依据的效果/收益尾巴！）
            for eff_pat, _kind in UNGROUNDED_EFFECT_PATTERNS:
                for em in eff_pat.finditer(clean_ln):
                    prefix_win = clean_ln[max(0, em.start() - 16): em.start()]
                    if _LOCAL_EFFECT_NEG_PREFIX_RE.search(prefix_win):
                        continue
                    eff_phrase = em.group(0).strip()
                    eff_core = (em.group(1) or eff_phrase).strip().lower()
                    if eff_phrase.lower() not in line_corpus_low and eff_core not in line_corpus_low:
                        msg = f"无依据效果断言(原卡未证实「{eff_phrase}」)"
                        if msg not in hallucinated_claims:
                            hallucinated_claims.append(msg)

            # (f) V3.1 JD 独有职责动作反抄拦截（如 JD 写「注明调查局限」，原卡无「局限」却被嫁接到过往经历）
            for jd_phrase, jd_obj in jd_exclusive_phrases:
                is_en_p = bool(re.fullmatch(r"[a-z0-9 \-]+", jd_phrase))
                hit_jd = (_term_in_text(jd_phrase, clean_ln_low) if is_en_p else (jd_phrase in clean_ln))
                if not hit_jd:
                    continue
                pos = clean_ln_low.find(jd_phrase.lower())
                if pos >= 0 and _LOCAL_EFFECT_NEG_PREFIX_RE.search(clean_ln[max(0, pos - 16): pos]):
                    continue
                obj_core = jd_obj[-2:] if (not is_en_p and len(jd_obj) >= 4) else jd_obj
                if (jd_obj.lower() not in line_corpus_low) and (obj_core.lower() not in line_corpus_low):
                    msg = f"反抄JD职责动作(原卡无「{jd_phrase}」)"
                    if msg not in hallucinated_claims:
                        hallucinated_claims.append(msg)
        else:
            # 个人简介/技能区同样核验全局候选人否定边界（如原库写明 "没有投资研究/没有游戏赛事运营经历"，简介绝不可吹嘘！）
            clean_ln_low = clean_ln.lower()
            line_corpus_low = line_corpus.lower()
            for nb in global_neg_boundaries:
                hit_phrase = any(
                    (_term_in_text(fp, clean_ln_low) if re.fullmatch(r"[a-z0-9 /\-]+", fp) else (fp in clean_ln_low))
                    for fp in nb["forbidden_phrases"]
                )
                if hit_phrase and not _LINE_NEGATION_GUARD_RE.search(clean_ln):
                    msg = f"违背卡片否定边界([{nb['card_id']}] 原卡明确无「{nb['label']}」: {nb['quote']})"
                    if msg not in hallucinated_claims:
                        hallucinated_claims.append(msg)
            # 简介区同样拦截原库无依据的定性效果断言
            for eff_pat, _kind in UNGROUNDED_EFFECT_PATTERNS:
                for em in eff_pat.finditer(clean_ln):
                    prefix_win = clean_ln[max(0, em.start() - 16): em.start()]
                    if _LOCAL_EFFECT_NEG_PREFIX_RE.search(prefix_win):
                        continue
                    eff_phrase = em.group(0).strip()
                    eff_core = (em.group(1) or eff_phrase).strip().lower()
                    if eff_phrase.lower() not in line_corpus_low and eff_core not in line_corpus_low:
                        msg = f"无依据效果断言(原库未证实「{eff_phrase}」)"
                        if msg not in hallucinated_claims:
                            hallucinated_claims.append(msg)
            # 个人简介区同样拦截将“参与运营/协助”的某卡片夸大为“独立运营该业务”
            for own_m in OWNERSHIP_ESCALATION_RE.finditer(clean_ln):
                window_after = clean_ln[own_m.start(): min(len(clean_ln), own_m.end() + 36)].lower()
                for c in source_cards:
                    cid = c["meta"].get("id", "")
                    if cid not in card_corpus_map or c["meta"].get("category") in ("education", "domain_profile", "interests"):
                        continue
                    c_corpus = card_corpus_map[cid]
                    if (
                        SOURCE_COLLAB_MARKER_RE.search(c_corpus)
                        and own_m.group(1).lower() not in c_corpus.lower()
                        and not re.search(r"独立运营|独立主导|独自操盘|全权负责|independently\s+operated", c_corpus, re.IGNORECASE)
                    ):
                        title_left = re.split(r"[|｜（(]", str(c["meta"].get("title", "")))[0].strip().lower()
                        brands = [b.lower() for b in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", str(c["meta"].get("title", "")))]
                        anchors = ([title_left] if len(title_left) >= 4 else []) + brands
                        if any(a in window_after for a in anchors):
                            msg = f"职责夸大(简介将协作经历写成{own_m.group(1)}:{cid})"
                            if msg not in hallucinated_claims:
                                hallucinated_claims.append(msg)

    # 2. 检测虚构硬技能 & 违背负面/仅基础/冲突技能事实（杜绝『未接触SQL』成为SQL正面证据，或将『Excel仅基础筛选』吹成透视表/精通！）
    non_neg_body_lines = [
        ln for ln in clean_body.splitlines()
        if ln.strip() and not _LINE_NEGATION_GUARD_RE.search(ln)
    ]
    body_pos_lower = "\n".join(non_neg_body_lines).lower()
    body_lower = clean_body.lower()

    # 2a. 先核查结构化技能事实库中的 negative / basic_only / conflict 状态
    for sk_key, sfact in cand_skill_store.items():
        aliases = SKILL_ONTOLOGY.get(sk_key, {}).get("aliases") or [sk_key]
        st = sfact.get("state")
        quote0 = (sfact.get("evidence") or [{}])[0].get("quote", "")
        if st == "negative":
            if any(_term_in_text(al, body_pos_lower) for al in aliases):
                hallucinated_skills.append(f"{sk_key}(原库明确不会:{quote0[:28]})")
        elif st == "conflict":
            if any(_term_in_text(al, body_pos_lower) for al in aliases):
                hallucinated_claims.append(f"技能事实冲突待核实({sk_key})")
        elif st == "basic_only":
            # 若仅具备基础水平（如 Excel 仅基础筛选），正文严禁写精通/高级或被明确排除的子技能
            if sk_key == "excel" and re.search(r"(?:精通|高级|熟练掌握|advanced|proficient\s+in)\s*excel", body_pos_lower, re.IGNORECASE):
                hallucinated_claims.append(f"夸大基础技能(Excel原库仅限基础水平:{quote0[:28]})")

    # 2b. 核查高风险硬技能词典（对比剥离否定子句后的正面事实源 source_lower）
    for skill in HARD_SKILL_LEXICON:
        sk_lower = skill.lower()
        if re.fullmatch(r"[a-zA-Z0-9\+\-\.\/# ]+", skill):
            pattern = re.compile(rf"(?<![a-zA-Z0-9]){re.escape(sk_lower)}(?![a-zA-Z0-9])")
            in_body = bool(pattern.search(body_pos_lower))
            in_source = bool(pattern.search(source_lower))
        else:
            in_body = sk_lower in body_pos_lower
            in_source = sk_lower in source_lower

        if in_body and not in_source and skill not in hallucinated_skills:
            hallucinated_skills.append(skill)

    # 3. 检测未授权到岗/现居地/提前入职承诺（兼容卡片原句空格差异，如卡片写 "每周固定3天" 与正文 "每周固定 3 天" 不误报，但篡改天数立即拦截！）
    src_no_ws = re.sub(r"\s+", "", source_corpus)
    for pat in UNAUTHORIZED_CLAIM_PATTERNS:
        for cm in pat.finditer(clean_body):
            phrase = cm.group(0).strip()
            p_no_ws = re.sub(r"\s+", "", phrase)
            if p_no_ws not in src_no_ws and phrase not in hallucinated_claims:
                # 进一步检查：若原库有 "共4个月"/"只可连续3个月" 而正文写成 "可持续4个月"/"连续3个月"，数字与单位均已在原库到岗句确认则放行
                m_days = re.search(r"([1-7一二三四五六七])\s*天", phrase)
                m_mos = re.search(r"(\d+)\s*个月", phrase)
                if m_days and re.search(rf"每周[^。；;\n]{{0,6}}{re.escape(m_days.group(1))}\s*天", src_no_ws):
                    continue
                if m_mos and re.search(rf"(?:连续|共|持续|最长)[^。；;\n]{{0,6}}{re.escape(m_mos.group(1))}\s*个月", src_no_ws):
                    continue
                hallucinated_claims.append(phrase)

    # 4. 检测无依据行业兴趣/热爱编造（当事实库与兴趣栏均未出现对应领域证据时拦截）
    full_evidence_for_interest = source_corpus + "\n" + "\n".join(skill_corpus_parts)
    for pat in UNGROUNDED_INTEREST_PATTERNS:
        for im in pat.finditer(clean_body):
            phrase = im.group(0).strip()
            topic = im.group(1).strip()
            if not _topic_supported_in_source(topic, full_evidence_for_interest):
                if phrase not in hallucinated_claims:
                    hallucinated_claims.append(phrase)

    # 5. V2.0 检测无依据 JD 方法论热词硬抄（仅当热词出现在正文但全量事实库从未提及该词时拦截）
    full_ev_low = full_evidence_for_interest.lower()
    for bw in UNGROUNDED_METHOD_BUZZWORDS:
        if bw.lower() in body_lower and bw.lower() not in full_ev_low:
            msg = f"无依据方法论套词({bw})"
            if msg not in hallucinated_claims:
                hallucinated_claims.append(msg)

    # 6. V3.0 英文简历 100% 单汉字级语言一致性校验（0 LLM 成本）：剥离 [溯源: ...] 后连单个残留汉字都绝不放行！
    if str(language).upper() == "EN":
        cjk_leaks = re.findall(r"[\u4e00-\u9fff]+", clean_body)
        if cjk_leaks:
            sample = "、".join(dict.fromkeys(cjk_leaks[:5]))
            msg = f"中英混杂(英文简历正文残留中文:{sample})"
            if msg not in hallucinated_claims:
                hallucinated_claims.append(msg)

    total_violations = len(hallucinated_numbers) + len(hallucinated_skills) + len(hallucinated_claims)
    return {
        "zero_hallucination_pass": total_violations == 0,
        "empty_or_truncated": False,
        "hallucination_count": total_violations,
        "hallucinated_numbers": hallucinated_numbers,
        "hallucinated_skills": hallucinated_skills,
        "hallucinated_claims": hallucinated_claims,
    }


def _find_missing_selected_cards(resume_body: str, selected_cards: list[dict]) -> list[dict]:
    """
    0 成本确定性「入选经历覆盖率」校验：
    仅扫描「实习 / 项目 / 实践经历」正文区（严格剔除「个人简介」「教育背景」「技能」模块！），
    确保每一段入选经历都真正作为独立经历条目写入正文，而非只在个人简介或技能栏顺嘴提一词就被静默丢弃！
    """
    # 1) 截断到技能/语言/兴趣模块之前
    before_skills = re.split(r"\n##\s*(?:技能|Skills|语言|兴趣)", resume_body, maxsplit=1, flags=re.IGNORECASE)[0]
    # 2) 仅取经历模块（从第一个实习/项目/实践/Experience/Projects 二级标题开始）
    exp_start = re.search(
        r"(?:^|\n)##\s*(?:实习|项目|实践|工作|Experience|Internship|Projects)",
        before_skills,
        flags=re.IGNORECASE,
    )
    exp_part = before_skills[exp_start.start():] if exp_start else before_skills
    exp_low = exp_part.lower()

    missing: list[dict] = []
    for c in selected_cards:
        m = c["meta"]
        cid = str(m.get("id", ""))
        cat = str(m.get("category", ""))
        if cat in ("education", "domain_profile", "interests") or cid.startswith("ephemeral_"):
            continue
        # 1) 命中显式溯源标签
        if cid and cid.lower() in exp_low:
            continue
        # 2) 命中卡片核心标题前缀或机构核心词（去括号与标点）
        title_raw = str(m.get("title", ""))
        title_left = re.split(r"[|｜（(]", title_raw)[0].strip()
        org_left = re.split(r"[|｜（(]", str(m.get("org", "")))[0].strip()
        # 提取最具辨识度的英文品牌词（如 TikTok / MicaCV / Mica Space）或前 4-6 个中文字
        anchors = []
        if len(title_left) >= 3:
            anchors.append(title_left.lower())
            if len(title_left) >= 6:
                anchors.append(title_left[:6].lower())
        for brand in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", title_raw):
            anchors.append(brand.lower())
        if len(org_left) >= 4 and org_left not in ("个人商业实践", "个人内容运营", "个人独立开源项目", "香港大学"):
            anchors.append(org_left.lower())
        # V2.1 兼容英文简历对中文卡片标题的翻译：补充卡片中具辨识度的英文专有名词与核心唯一数值（如 2,619 / 555 / 405 / AlphaEarth / Longmen）
        is_en_resume = len(re.findall(r"[A-Za-z]{4,}", exp_part)) >= 8 and len(re.findall(r"[\u4e00-\u9fa5]", exp_part)) < 20
        if is_en_resume:
            card_raw = f"{title_raw} {m.get('org', '')} {c.get('body', '')}"
            for en_tok in re.findall(r"\b(?:MicaCV|Mica Space|TikTok|Bilibili|Xiaohongshu|Longmen|Luoyang|AlphaEarth|CSDI|Tabcut|IELTS|GEOG\d{4}|MCLP|Heads-up|Grottoes)\b", card_raw, re.IGNORECASE):
                anchors.append(en_tok.lower())
            for met in (m.get("verified_metrics") or []):
                for num_tok in re.findall(r"\d[\d,\.]{2,}", str(met)):
                    clean_num = num_tok.replace(",", "")
                    if len(clean_num) >= 3 and not (2018 <= int(float(clean_num)) <= 2030 if clean_num.replace(".", "", 1).isdigit() else False):
                        anchors.append(num_tok.lower())
                        anchors.append(clean_num.lower())
        exp_norm_num = re.sub(r"(?<=\d),(?=\d{3}\b)", "", exp_low)
        if not any((a in exp_low or a in exp_norm_num) for a in anchors):
            missing.append(c)
    return missing


def _normalize_cn_numerals_for_anchor(s: str) -> str:
    out = str(s or "")
    for cn, dg in _CN_NUM_MAP.items():
        out = re.sub(rf"{cn}(?=[页次场项名人份张条台个处座单周天月])", dg, out)
    return out


def _extract_card_blocks(resume_body: str, source_cards: list[dict]) -> dict[str, str]:
    """
    将简历正文中的「实习 / 项目 / 实践经历」严格切分为 `card_id -> 该卡片专属正文区块` 映射，
    绝不允许用 B 卡片里的数字去蒙混通过 A 卡片的关键证据检查！
    """
    before_skills = re.split(r"\n##\s*(?:技能|Skills|语言|兴趣)", resume_body, maxsplit=1, flags=re.IGNORECASE)[0]
    exp_start = re.search(
        r"(?:^|\n)##\s*(?:实习|项目|实践|工作|Experience|Internship|Projects)",
        before_skills,
        flags=re.IGNORECASE,
    )
    exp_part = before_skills[exp_start.start():] if exp_start else before_skills

    # 先按条目切分原始块 (header_line, block_lines)
    raw_entries: list[tuple[str, list[str]]] = []
    cur_header = ""
    cur_lines: list[str] = []
    for raw_ln in exp_part.splitlines():
        st_ln = raw_ln.strip()
        if not st_ln:
            continue
        if re.match(r"^#{1,2}\s+", st_ln):
            if cur_header or cur_lines:
                raw_entries.append((cur_header, cur_lines))
                cur_header, cur_lines = "", []
            continue
        is_bullet = bool(re.match(r"^[-*+]\s+", st_ln))
        is_entry_header = (not is_bullet) and (st_ln.startswith("**") or bool(re.match(r"^#{3,4}\s+", st_ln)))
        if is_entry_header:
            if cur_header or cur_lines:
                raw_entries.append((cur_header, cur_lines))
            cur_header = st_ln
            cur_lines = [st_ln]
        else:
            cur_lines.append(st_ln)
    if cur_header or cur_lines:
        raw_entries.append((cur_header, cur_lines))

    blocks: dict[str, list[str]] = {}
    exp_source_cards = [
        c for c in source_cards
        if c["meta"].get("category") not in ("education", "domain_profile", "interests")
        and not str(c["meta"].get("id", "")).startswith("ephemeral_")
    ]

    for hdr, lines in raw_entries:
        block_str = "\n".join(lines)
        cids: list[str] = []
        if hdr:
            cids, _ = _match_header_card_ids(hdr, source_cards)
        if not cids:
            explicit_tags = re.findall(r"\[溯源:\s*([^\]]+)\]", block_str)
            cids = [
                cid for grp in explicit_tags
                for cid in re.split(r"[,，、\s]+", grp.strip())
                if cid
            ]
        # 兼容无 [溯源] 标签的纯英文翻译条目：用该卡片独有的英文品牌或 3 位以上非年份认证指标定位唯一归属卡片
        if not cids and exp_source_cards:
            blk_low = re.sub(r"(?<=\d),(?=\d{3}\b)", "", block_str.lower())
            scored_matches: list[tuple[int, str]] = []
            for c in exp_source_cards:
                cid = str(c["meta"].get("id", ""))
                m = c["meta"]
                hits = 0
                card_raw = f"{m.get('title', '')} {m.get('org', '')} {c.get('body', '')}"
                for en_tok in set(re.findall(r"\b(?:MicaCV|Mica Space|TikTok|Bilibili|Xiaohongshu|Longmen|Luoyang|AlphaEarth|CSDI|Tabcut|IELTS|GEOG\d{4}|MCLP|Heads-up|Grottoes|Figma|pytest)\b", card_raw, re.IGNORECASE)):
                    if en_tok.lower() in blk_low:
                        hits += 2
                for met in (m.get("verified_metrics") or []):
                    for num_tok in re.findall(r"\d[\d,\.]{2,}", str(met)):
                        clean_num = num_tok.replace(",", "")
                        if len(clean_num) >= 3 and not (clean_num.isdigit() and 2018 <= int(clean_num) <= 2035):
                            if clean_num in blk_low:
                                hits += 3
                if hits >= 3:
                    scored_matches.append((hits, cid))
            if scored_matches:
                scored_matches.sort(reverse=True)
                cids = [scored_matches[0][1]]

        for cid in cids:
            blocks.setdefault(cid, []).append(block_str)

    return {cid: "\n".join(parts) for cid, parts in blocks.items()}


def _anchor_present_in_text(anchor: str, text: str) -> bool:
    """
    检查关键证据锚点是否携带兼容的【数值 + 单位/核心语义】出现在指定卡片文本块中：
      - 兼容千分位逗号、空格、中文数字（一页 <-> 1页 <-> 1-page / one-page）及 25.1万 <-> 251,000 / 251k；
      - 严禁仅凭裸数字放行（例如要求「17项自动化检查」时，出现「17条短视频」必须判定为 False！）。
    """
    a_raw = anchor.strip()
    if not a_raw:
        return True
    if not text or not text.strip():
        return False

    a_norm = _normalize_cn_numerals_for_anchor(a_raw)
    t_norm = _normalize_cn_numerals_for_anchor(text)

    txt_compact = re.sub(r"[\s,，]", "", t_norm).lower()
    a_compact = re.sub(r"[\s,，]", "", a_norm).lower()
    if a_compact in txt_compact:
        return True

    t_without_tag = re.sub(r"\[溯源:[^\]]+\]", "", t_norm)
    is_en_block = len(re.findall(r"[A-Za-z]{3,}", t_without_tag)) >= 5 and not re.search(r"[\u4e00-\u9fff]", t_without_tag)

    # 优先识别比例/分数型锚点（如 "4/6不依赖提示"、"17/17修复后通过"）：在同一卡片区块内命中相同比例（或 "4 of 6" / "4 out of 6"）即通过
    ratio_m = re.search(r"(\d+)\s*/\s*(\d+)", a_norm)
    if ratio_m:
        n1, n2 = ratio_m.group(1), ratio_m.group(2)
        if re.search(rf"(?<!\d){re.escape(n1)}\s*(?:/|of|out\s+of)\s*{re.escape(n2)}(?!\d)", t_norm, re.IGNORECASE):
            return True

    num_m = re.search(r"\d+(?:,\d{3})*(?:\.\d+)?", a_norm)
    if not num_m:
        # 纯语义短语锚点（如 "粤语沟通"、"访客反馈"、"SQL JOIN"）
        en_words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_+/\-]{1,}", a_norm)]
        if en_words and all(_term_in_text(w, t_norm.lower()) for w in en_words):
            return True
        matched_groups = [
            grp for grp in ANCHOR_SEMANTIC_GROUPS
            if any(tok in a_norm.lower() for tok in grp if len(tok) >= 2)
        ]
        if matched_groups:
            t_low = t_norm.lower()
            return any(any(tok in t_low for tok in grp) for grp in matched_groups)
        zh_words = re.findall(r"[\u4e00-\u9fff]{2,}", a_norm)
        if zh_words:
            if is_en_block:
                # 英文简历正文严禁出现汉字：若锚点是未收录进双语词表的纯中文动词短语（如 "修订入口按钮文案"），不强求英文块出现汉字
                return len(t_without_tag.strip()) >= 30
            return all(w in t_norm for w in zh_words)
        return False

    num_plain = num_m.group().replace(",", "")
    has_wan = ("万" in a_norm or "萬" in a_norm)
    qual = (a_norm[:num_m.start()] + a_norm[num_m.end():]).replace("万", "").replace("萬", "").strip()
    qual_low = qual.lower()

    # 若锚点含实义名词（长度>=2，如 "自动化检查"、"播放"、"领取登记"、"投诉"、"sku"），优先按实义名词组核验，避免英文翻译省略中文量词（个/条/次）导致误报
    content_groups = [
        grp for grp in ANCHOR_SEMANTIC_GROUPS
        if any(tok in qual_low for tok in grp if len(tok) >= 2)
    ] if qual_low else []
    unit_groups = [
        grp for grp in ANCHOR_SEMANTIC_GROUPS
        if any(tok in qual_low for tok in grp)
    ] if qual_low else []
    expected_groups = content_groups if content_groups else unit_groups

    for raw_ln in t_norm.splitlines():
        ln_no_comma = re.sub(r"(?<=\d),(?=\d{3}\b)", "", raw_ln.lower())
        num_hit = False
        if has_wan and num_plain.replace(".", "", 1).isdigit():
            raw_val = int(round(float(num_plain) * 10000))
            k_val = f"{int(round(raw_val / 1000))}k"
            if (
                re.search(rf"(?<!\d){re.escape(num_plain)}\s*[万萬]", ln_no_comma)
                or re.search(rf"(?<!\d){re.escape(str(raw_val))}(?!\d)", ln_no_comma)
                or re.search(rf"(?<!\d){re.escape(k_val)}\b", ln_no_comma)
            ):
                num_hit = True
        else:
            if re.search(rf"(?<!\d){re.escape(num_plain)}(?!\d)", ln_no_comma):
                num_hit = True
            elif num_plain in _EN_NUM_WORDS and re.search(rf"\b{_EN_NUM_WORDS[num_plain]}\b", ln_no_comma):
                num_hit = True

        if not num_hit:
            continue

        if not qual_low:
            return True

        if expected_groups:
            # 命中任一核心语义/单位组即确认数值语义一致（如 "1,240次播放" 对应 "1,240 views"，而 "17条短视频" 仍完全不命中 "17项自动化检查" 的检查/测试组！）
            if any(
                any((_term_in_text(tok, ln_no_comma) if re.fullmatch(r"[a-z0-9 \-]+", tok) else (tok in ln_no_comma)) for tok in grp)
                for grp in expected_groups
            ):
                return True
        else:
            en_q = re.findall(r"[a-z]{3,}", qual_low)
            if en_q and any(qt in ln_no_comma for qt in en_q):
                return True
            if is_en_block:
                return True
            zh_q = re.findall(r"[\u4e00-\u9fff]{2,}", qual_low)
            if zh_q and any(qt in ln_no_comma for qt in zh_q):
                return True

    return False


def _find_missing_key_evidence(
    resume_body: str,
    evidence_matrix: list[dict] | None,
    source_cards: list[dict],
) -> list[dict]:
    """
    V3.0「按卡片归属 + 数值单位语义绑定」关键证据硬门控（0 LLM 成本）：
      1. 同时检查 `deep` 与 `concise` 所有带 `must_include_anchors` 的入选卡片（彻底消除 concise 卡锚点跳过漏洞）；
      2. 严格限定在**该卡片自身的正文区块 (`card_blocks[cid]`)** 内核验，绝不允许 B 卡数字抵充 A 卡锚点；
      3. 仅对真实存在于该卡片原始事实库中的锚点生效，防止 selector 自造假锚点。
    """
    if not evidence_matrix:
        return []
    card_map = {str(c["meta"].get("id", "")): _card_corpus_text(c) for c in source_cards}
    card_blocks = _extract_card_blocks(resume_body, source_cards)
    missing: list[dict] = []
    for em in evidence_matrix:
        cid = str(em.get("id", ""))
        c_corpus = card_map.get(cid, "")
        if not c_corpus:
            continue
        anchors = [str(a).strip() for a in (em.get("must_include_anchors") or []) if str(a).strip()]
        if not anchors:
            continue
        target_block = card_blocks.get(cid, "")
        for a in anchors:
            if not _anchor_present_in_text(a, c_corpus):
                continue
            if not _anchor_present_in_text(a, target_block):
                missing.append({
                    "id": cid,
                    "title": em.get("title", cid),
                    "depth_budget": em.get("depth_budget", "concise"),
                    "anchor": a,
                    "evidence": em.get("must_include_evidence", ""),
                })
    return missing


def verify_resume_integrity(
    resume_md: str,
    source_cards: list[dict],
    selected_cards: list[dict] | None = None,
    evidence_matrix: list[dict] | None = None,
    all_vault_cards: list[dict] | None = None,
    language: str = "ZH",
    jd_text: str = "",
) -> dict:
    """
    V3.1 全链路统一完整性硬门控（贯穿 V1 初稿、V2 精修、用户实时编辑与最终 PDF 导出）：
      - 反幻觉校验（数字归属、正反技能事实、未授权承诺、无依据兴趣/热词、无依据定性效果断言与反抄JD动作、单字级英文一致性、结构化否定边界）
      - 入选经历卡片 100% 落入经历区校验
      - JD 锁定关键证据锚点（含 deep 与 concise，严格绑定同一事实卡 + 单位语义）校验
    """
    audit = dict(verify_anti_hallucination(
        resume_md,
        source_cards,
        all_vault_cards=all_vault_cards,
        language=language,
        jd_text=jd_text,
    ))
    resume_body, _ = _split_resume_and_advisor_notes(resume_md)
    if selected_cards is not None:
        req_cards = [
            c for c in selected_cards
            if c["meta"].get("category") not in {"education", "domain_profile", "interests"}
            and not str(c["meta"].get("id", "")).startswith("ephemeral_")
        ]
    else:
        req_cards = [
            c for c in source_cards
            if c["meta"].get("category") not in {"education", "domain_profile", "interests"}
            and not str(c["meta"].get("id", "")).startswith("ephemeral_")
        ]
    missing_cards = _find_missing_selected_cards(resume_body, req_cards) if req_cards else []
    missing_ev = _find_missing_key_evidence(resume_body, evidence_matrix, source_cards)
    audit["missing_selected_cards"] = [c["meta"].get("id", "") for c in missing_cards]
    audit["missing_selected_card_titles"] = [c["meta"].get("title", c["meta"].get("id", "")) for c in missing_cards]
    audit["missing_key_evidence"] = missing_ev
    audit["integrity_pass"] = bool(
        audit["zero_hallucination_pass"] and not missing_cards and not missing_ev
    )
    return audit


def verify_semantic_fact_grounding(
    resume_body: str,
    source_cards: list[dict],
    jd_text: str = "",
    language: str = "ZH",
    provider: str = "gemini-lite",
) -> tuple[list[dict], dict]:
    """
    V3.1.1 逐句语义事实核验（跨厂商轻量模型，解决正则无法穷举的语义偷换与虚构交付物）：
      - 拦截：1) 无中生有的交付物/表格/清单（如原卡未提的「观察记录表」「问题清单」）；
              2) 动作/角色/归因偷换（「排查/协助/转达→解决/推动落地」「参与→主导」「同期观察→归因增长」）；
              3) 无依据定性效果断言及反抄/改写 JD 未做职责（如把 JD「注明调查局限」改写进无此事的原卡）；
              4) 违背卡片明确否定边界。
      - 放行：合理同义概括、中英准确翻译、以及原卡确实记载的真实定性交付物/反馈/用途。
    """
    clean_body = re.sub(r"\[溯源:[^\]]+\]", "", resume_body or "").strip()
    if len(clean_body) < 80:
        return [], {}
    truth_ledger = _format_cards_as_truth_ledger(source_cards)
    prompt = f"""你是 MicaCV 逐句语义事实核验器（Claim-to-Fact Auditor）。请逐句核对下方【待核验简历正文】中的每条陈述（包括个人简介和每条经历 Bullet），严格对照【唯一事实库（Truth Ledger）】，找出所有**在原卡找不到事实依据的语义越界**。

【只拦截以下 4 类明确的事实越界（硬红线）】
1. `fabricated_deliverable`（虚构交付物/文档/表格）：简历写出了原卡完全没有记载的文档、表格、清单或产物（例如原卡只写“组织6名同学试用并修订入口按钮文案”，简历却编造“设计**观察记录表**”“留存**问题清单**”；原卡未提“数据字典/SOP手册”却写入）。
2. `verb_or_role_escalation`（动作/角色/因果偷换）：
   - 把“协助排查/查找问题/转达反馈”偷换升级为“独立解决故障/推动整改落地/优化完成”；
   - 把“参与/协助/在指导下完成/小组分工”偷换为“主导/独立负责/全权运营”；
   - 把“同期观察/记录数据”（如同期增加84名关注者）偷换为“带动增长/提升转化/归因于本人”。
3. `ungrounded_effect_or_jd_mirror`（无依据效果断言或反抄/改写 JD 职责）：
   - 原卡未证实的效果/收益尾巴（如“减少重复答疑”“提升团队效率”“供后续课程直接取用”“剔除无效问卷”）；
   - 把【目标岗位 JD】独有但原卡从未做过的职责动作（即使换了同义词，如 JD 写“注明调查局限”，简历写成“说明样本量与调查范围的局限”）嫁接到过往经历中。
4. `negative_boundary_violation`（违背卡片明确否定边界）：与原卡 `[⚠️ 明确否定边界]` 冲突的声称。

【严禁误报以下合法写法（必须放行！）】
- 合理同义改写、精炼概括与准确中英翻译（例如中文“核对商品编号、交易日期与退货字段”译成英文或概括为“核对关键交易字段”）；
- 原卡确实记载的**真实定性交付物**（如“1页中文设备使用说明”）、**已记录反馈**（如“老师认可计算口径清晰”“收集访客‘标签字小’反馈并转达馆员”）与**明确用途**（如“主管据此复核报表”）；
- 仅写自己实际做过的动作与客观范围（不因缺少数字就报错）。

请只输出合法 JSON（无明确越界时输出 `{{"violations": []}}`，严禁吹毛求疵）：
{{
  "violations": [
    {{
      "claim": "简历中越界的具体短语或半句原文",
      "issue_type": "fabricated_deliverable | verb_or_role_escalation | ungrounded_effect_or_jd_mirror | negative_boundary_violation",
      "reason": "1句话指出原卡究竟写了什么、为何越界",
      "fix": "1句话给出忠于原卡的保守改法或删除建议"
    }}
  ]
}}

【目标岗位 JD（仅用于识别是否把 JD 独有动作反抄进过往经历，绝不可当作事实依据！）】
{jd_text[:1500]}

【唯一事实库（Truth Ledger — 唯一允许的事实依据）】
{truth_ledger}

【待核验简历正文】
{clean_body}
"""
    try:
        res = call_llm(
            prompt=prompt,
            system_prompt="你是严谨克制的简历语义事实核验器：只拦截确凿的无依据交付物、动词角色偷换、无依据效果断言与反抄JD动作，绝不误报合理概括与真实定性产出，只输出合法 JSON。",
            provider=provider,
            temperature=0.0,
        )
    except Exception:
        return [], {}
    stats = {k: v for k, v in res.items() if k != "text"}
    raw = str(res.get("text", "")).strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return [], stats
    try:
        parsed = json.loads(m.group())
    except Exception:
        return [], stats
    if not isinstance(parsed, dict) or not isinstance(parsed.get("violations"), list):
        return [], stats
    cleaned_viols: list[dict] = []
    valid_types = {
        "fabricated_deliverable",
        "verb_or_role_escalation",
        "ungrounded_effect_or_jd_mirror",
        "negative_boundary_violation",
    }
    for v in parsed["violations"][:8]:
        if not isinstance(v, dict):
            continue
        claim = str(v.get("claim", "")).strip()
        reason = str(v.get("reason", "")).strip()
        itype = str(v.get("issue_type", "verb_or_role_escalation")).strip()
        if itype not in valid_types:
            itype = "verb_or_role_escalation"
        if claim and reason:
            cleaned_viols.append({
                "claim": claim,
                "issue_type": itype,
                "reason": reason,
                "fix": str(v.get("fix", "")).strip(),
            })
    return cleaned_viols, stats


def _merge_semantic_violations_into_guardrail(guardrail: dict, sem_viols: list[dict]) -> dict:
    """将逐句语义事实核验结果并入统一完整性审计对象，驱动自动返修与导出门锁。"""
    merged = dict(guardrail)
    merged["semantic_violations"] = list(sem_viols)
    if not sem_viols:
        return merged
    claims = list(merged.get("hallucinated_claims") or [])
    for v in sem_viols:
        fix_part = f"；建议：{v['fix']}" if v.get("fix") else ""
        msg = f"语义核验[{v['issue_type']}]「{v['claim']}」({v['reason']}{fix_part})"
        if msg not in claims:
            claims.append(msg)
    merged["hallucinated_claims"] = claims
    total_v = len(merged.get("hallucinated_numbers") or []) + len(merged.get("hallucinated_skills") or []) + len(claims)
    merged["hallucination_count"] = total_v
    merged["zero_hallucination_pass"] = total_v == 0
    merged["integrity_pass"] = bool(
        merged["zero_hallucination_pass"]
        and not merged.get("missing_selected_cards")
        and not merged.get("missing_key_evidence")
    )
    return merged


def _auto_repair_hard_hallucinations(
    resume_body: str,
    guardrail: dict,
    source_cards: list[dict],
    language: str = "ZH",
    provider: str = "deepseek",
    all_vault_cards: list[dict] | None = None,
    max_rounds: int = 2,
    required_selected_cards: list[dict] | None = None,
    evidence_matrix: list[dict] | None = None,
    jd_text: str = "",
    enable_semantic_audit: bool = False,
    semantic_provider: str = "gemini-lite",
) -> tuple[str, dict, list[dict]]:
    """
    硬幻觉 + 入选经历漏写 + JD 锁定关键证据缺失 自动回炉自愈闭环（Auto-Repair Loop）：
    1. 当确定性校验器检测到未授权数字 / 虚构硬技能 / 未授权承诺 / 跨卡片错位 / 语义越界时定向删改；
    2. 当模型静默漏写已选中经历，或为了压缩字数删掉了 `deep` 核心经历的 JD 锁定关键证据锚点时，定向补回并保持 1 页紧凑。
    """
    repair_stats: list[dict] = []
    cur_body = resume_body
    cur_guard = guardrail
    req_cards = required_selected_cards or []
    cur_missing = _find_missing_selected_cards(cur_body, req_cards) if req_cards else []
    cur_missing_ev = _find_missing_key_evidence(cur_body, evidence_matrix, source_cards)
    truth_ledger = _format_cards_as_truth_ledger(source_cards)
    lang_note = (
        "保持原中文结构与流畅度"
        if language.upper() == "ZH"
        else "ALL text in the resume body (headings, org names, degree names, project titles, bullets, skills) MUST be 100% natural English with ZERO Chinese characters outside `[溯源: ...]` tags"
    )

    for _ in range(max_rounds):
        if cur_guard["zero_hallucination_pass"] and not cur_missing and not cur_missing_ev:
            break
        issues = []
        if cur_guard.get("hallucinated_numbers"):
            issues.append(f"- 事实库未出现或跨卡片错位的数字/指标：{', '.join(cur_guard['hallucinated_numbers'])}")
        if cur_guard.get("hallucinated_skills"):
            issues.append(f"- 事实库未出现的硬技能词：{', '.join(cur_guard['hallucinated_skills'])}")
        if cur_guard.get("hallucinated_claims"):
            issues.append(f"- 未授权的承诺/无依据声明/语义越界/错贴溯源：{', '.join(cur_guard['hallucinated_claims'])}")
        if cur_missing:
            miss_names = [f"{c['meta'].get('title', '')} (`[溯源: {c['meta'].get('id', '')}]`)" for c in cur_missing]
            issues.append(
                f"- **静默漏写了以下已入选经历（必须补写入对应实习/项目经历模块，不能只在技能栏提及！）**：{'; '.join(miss_names)}"
            )
        if cur_missing_ev:
            ev_desc = [f"{m['title']} 必须保留关键事实锚点「{m['anchor']}」（证据：{m['evidence']}）" for m in cur_missing_ev]
            issues.append(
                f"- **丢失了本 JD 锁定的核心硬核证据（必须补回进对应经历 Bullet，宁删过程虚词也绝不可删核心结果！）**：{'; '.join(ev_desc)}"
            )
        issue_block = "\n".join(issues)

        repair_prompt = f"""你是 MicaCV 事实门控与完整性外科修复器。确定性校验器在下方【当前简历正文】中拦截到了以下【必须修复项】：
{issue_block}

请执行**精准定向修复**，彻底消除上述问题并严格遵守：
1. 对于违规数字/虚构硬技能/未授权声明/职责夸大/因果混淆：仅保留或替换为下方【唯一事实库】中对应卡片的真实内容，无则删除；
2. 对于静默漏写的已入选经历或缺失的 JD 锁定关键证据：按【唯一事实库】该卡片的真实事实定向补回进对应经历 Bullet（并带上正确的 `[溯源: ...]`），同时适度精简次要修饰词以维持整体 1 页 A4 紧凑度；
3. 严禁引入任何新的未授权数字、硬技能词或到岗/现居承诺；
4. 保留原有黄金模块顺序与标题日期格式，{lang_note}；只输出修复后的纯净 Markdown 简历正文（不要输出顾问批注区）。

【唯一事实库】
{truth_ledger}

【当前简历正文】
{cur_body}
"""
        r = call_llm(
            prompt=repair_prompt,
            system_prompt="你是精准的简历门控与完整性修复器，定向消除硬幻觉并补齐漏写的已入选经历与核心证据，绝不引入新违规。",
            provider=provider,
            temperature=0.0,
        )
        repair_stats.append({k: v for k, v in r.items() if k != "text"})
        cand_body = _split_resume_and_advisor_notes(r["text"])[0].strip()
        # P0 护栏：绝不采纳空文本或异常腰斩（<原长 50% 且 <80 字）的修复输出！
        min_acceptable_len = max(80, int(len(cur_body.strip()) * 0.5))
        if len(cand_body) < min_acceptable_len:
            continue
        cand_guard = verify_anti_hallucination(
            cand_body,
            source_cards,
            all_vault_cards=all_vault_cards,
            language=language,
            jd_text=jd_text,
        )
        cand_missing = _find_missing_selected_cards(cand_body, req_cards) if req_cards else []
        cand_missing_ev = _find_missing_key_evidence(cand_body, evidence_matrix, source_cards)
        cand_guard = dict(cand_guard)
        cand_guard["missing_selected_cards"] = [c["meta"].get("id", "") for c in cand_missing]
        cand_guard["missing_selected_card_titles"] = [c["meta"].get("title", c["meta"].get("id", "")) for c in cand_missing]
        cand_guard["missing_key_evidence"] = cand_missing_ev
        cand_guard["integrity_pass"] = bool(
            cand_guard["zero_hallucination_pass"] and not cand_missing and not cand_missing_ev
        )
        if enable_semantic_audit and not cand_guard.get("empty_or_truncated"):
            sem_v, sem_st = verify_semantic_fact_grounding(
                cand_body,
                source_cards,
                jd_text=jd_text,
                language=language,
                provider=semantic_provider,
            )
            if sem_st:
                sem_st = dict(sem_st)
                sem_st["_kind"] = "semantic_audit"
                repair_stats.append(sem_st)
            cand_guard = _merge_semantic_violations_into_guardrail(cand_guard, sem_v)
        cur_score = cur_guard["hallucination_count"] * 10 + len(cur_missing) * 5 + len(cur_missing_ev) * 2
        cand_score = cand_guard["hallucination_count"] * 10 + len(cand_missing) * 5 + len(cand_missing_ev) * 2
        if not cand_guard.get("empty_or_truncated") and cand_score <= cur_score:
            cur_body = cand_body
            cur_guard = cand_guard
            cur_missing = cand_missing
            cur_missing_ev = cand_missing_ev
        if cur_guard["zero_hallucination_pass"] and not cur_missing and not cur_missing_ev:
            break

    cur_guard = dict(cur_guard)
    cur_guard["missing_selected_cards"] = [c["meta"].get("id", "") for c in cur_missing]
    cur_guard["missing_selected_card_titles"] = [c["meta"].get("title", c["meta"].get("id", "")) for c in cur_missing]
    cur_guard["missing_key_evidence"] = cur_missing_ev
    cur_guard["integrity_pass"] = bool(
        cur_guard["zero_hallucination_pass"] and not cur_missing and not cur_missing_ev
    )
    return cur_body, cur_guard, repair_stats


def _merge_llm_stats(base_stats: dict, extra_stats: list[dict]) -> dict:
    """合并主生成与自动自愈轮次的 token / 耗时 / 成本（对齐 llm_client.py 真实字段名），确保账单 100% 透明准确。"""
    merged = dict(base_stats)
    merged["repair_rounds"] = len(extra_stats)
    for st in extra_stats:
        merged["prompt_tokens"] = merged.get("prompt_tokens", 0) + st.get("prompt_tokens", 0)
        merged["completion_tokens"] = merged.get("completion_tokens", 0) + st.get("completion_tokens", 0)
        merged["total_tokens"] = merged.get("total_tokens", 0) + st.get("total_tokens", 0)
        merged["latency_sec"] = round(merged.get("latency_sec", 0.0) + st.get("latency_sec", 0.0), 2)
        merged["cost_usd"] = round(merged.get("cost_usd", 0.0) + st.get("cost_usd", 0.0), 6)
    return merged


def _format_evidence_matrix_block(
    jd_core_requirements: list[str] | None,
    evidence_matrix: list[dict] | None,
) -> str:
    """将 Step 1 拆解出的「JD 核心能力 → 入选经历证据与篇幅预算表」格式化为高信号写作约束块。"""
    if not jd_core_requirements and not evidence_matrix:
        return ""
    lines = ["【V1.6 JD 核心能力 → 必写证据与动态篇幅预算表（每段经历的“存在理由”）】"]
    if jd_core_requirements:
        lines.append("■ 目标 JD 核心能力拆解：" + " ｜ ".join(jd_core_requirements))
    if evidence_matrix:
        lines.append("■ 各入选经历分工与篇幅预算（宁可 3–5 段写透，绝不平均摊薄）：")
        for idx, em in enumerate(evidence_matrix, 1):
            budget_label = (
                "🔥 重点写透（2–3 条高密度 Bullet）"
                if em.get("depth_budget") == "deep"
                else "📌 精炼写准（1–2 条紧扣迁移能力的短句）"
            )
            reqs = "、".join(em.get("matched_requirements") or []) or "通用迁移能力"
            ev = (em.get("must_include_evidence") or "").strip()
            anchors = [str(a).strip() for a in (em.get("must_include_anchors") or []) if str(a).strip()]
            ev_part = f"；必写核心证据：{ev}" if ev else ""
            anc_part = f"；【硬性必保事实锚点，绝不可删】：{', '.join(anchors)}" if anchors else ""
            lines.append(
                f"  {idx}. [{em.get('id', '')}] {em.get('title', '')} | {budget_label} | 证明能力：{reqs}{ev_part}{anc_part}"
            )
    lines.append(
        "■ 强制自检：每段入选经历动笔前都必须先回答「这段证明了哪项 JD 核心能力？」；"
        "上面列出的「必写核心证据」必须具体落进该经历正文的 Bullet 中（不能只在简介/技能栏一笔带过）。"
    )
    return "\n".join(lines)


def tailor_resume_md(
    selected_cards: list[dict],
    education_cards: list[dict],
    jd_text: str,
    intel_summary: str = "",
    role_key: str = "ai_pm",
    domain_focus: str = "",
    language: str = "ZH",
    provider: str = "deepseek",
    job_type: str = "intern",
    all_vault_cards: list[dict] | None = None,
    interests_text: str = "",
    jd_core_requirements: list[str] | None = None,
    evidence_matrix: list[dict] | None = None,
    include_exemplars: bool = False,
    enable_semantic_audit: bool = True,
) -> dict:
    """
    执行 Step 4：基于双轴标杆范式 + 团队情报 + 唯一事实库，生成 Markdown 定制简历与顾问批注，
    并自动跑确定性反幻觉 Diff 校验器。
    """
    interests_clean = (interests_text or "").strip()
    interest_cards = []
    if interests_clean:
        interest_cards.append({
            "meta": {
                "id": "user_interests",
                "title": "候选人主动填写的个人兴趣爱好",
                "category": "interests",
                "verified_skills": [],
                "verified_metrics": [],
            },
            "body": f"- 个人兴趣爱好：{interests_clean}",
        })
    all_source_cards = education_cards + selected_cards + interest_cards
    # 确保全库技能白名单始终包含本次临时补充卡片（如 ephemeral_gap_note）与兴趣卡，杜绝 V1 误杀临时补充的真实技能！
    if all_vault_cards:
        existing_ids = {c["meta"].get("id") for c in all_vault_cards}
        extra_src = [c for c in all_source_cards if c["meta"].get("id") not in existing_ids]
        eff_vault_cards = list(all_vault_cards) + extra_src
    else:
        eff_vault_cards = None
    has_direct_internship = any(c["meta"].get("category") == "internship" for c in selected_cards)
    rubric_text = build_rubric_guidance(
        role_key=role_key,
        domain_focus=domain_focus,
        has_direct_internship=has_direct_internship,
        language=language,
        include_exemplars=include_exemplars,
    )
    truth_ledger = _format_cards_as_truth_ledger(all_source_cards)
    evidence_block = _format_evidence_matrix_block(jd_core_requirements, evidence_matrix)
    interests_prompt_note = (
        f"\n     - **个人兴趣爱好（用户本次主动填写）**：`{interests_clean}` —— 请在底部模块（如 `## 技能与兴趣` / `## Skills & Interests`）单列 1 行简洁的 `- **兴趣爱好**：...`（英文 `- **Interests**: ...`），并可按需自然呼应「个人简介」第 2 要素，绝不编造未填写的爱好。"
        if interests_clean
        else ""
    )

    lang_instruction = (
        "请使用专业、地道的**中文**撰写简历（保留必要英文技术专有名词）。顾问批注标题必须严格使用 `## 🧭 MicaCV 顾问批注区`。"
        if language.upper() == "ZH"
        else (
            "CRITICAL ENGLISH-ONLY REQUIREMENT: Write the ENTIRE resume body in crisp, idiomatic, ATS-friendly **English** "
            "(Google XYZ style). You MUST translate ALL Chinese university names, organization names, single-character suffixes "
            "(e.g., 模拟高校甲/乙/丙 -> Simulated University A/B/C; 模拟文创空间乙 -> Simulated Cultural Space B), degree titles, "
            "project titles, role titles, units (年/月/次/项/页/条), bullet points, and skills from the Truth Ledger into accurate English. "
            "**Even a SINGLE Chinese character (e.g. 甲, 乙, 年, 次, 页) is strictly forbidden anywhere in the resume body outside `[溯源: ...]` tags!** "
            "Use exact English headings: `## Profile`, `## Education`, `## Internship Experience`, `## Projects & Practice`, `## Skills`, "
            "and `## 🧭 MicaCV Advisor Notes` for the bottom advisor section."
        )
    )

    prompt = f"""你是 MicaCV 零幻觉定制简历架构师。请严格基于下方【唯一事实库（Truth Ledger）】，结合【目标岗位 JD】、【团队隐性偏好情报】与【双轴标杆范式】，输出一份**一页纸密度、纯净可直接微调的 Markdown 定制简历**。

【绝对红线 — 违背任意一条即判定失败】
1. **严禁脑补任何数字/指标**：简历正文中**绝对不许**出现唯一事实库里没有的任何百分比、用户数、金额、时间降幅或规模数字！如果某张卡片 `verified_metrics` 为空，就用扎实的“痛点→方案取舍→真实交付形态”写清楚，**严禁在简历正文里塞 `[待补充]` 占位符**，把可补充量化建议放到文末的顾问批注区！
2. **严禁虚构硬技能或未经授权的入职承诺**：简历正文中**绝对不许**添加唯一事实库里没出现过的技术栈或工具词；**也严禁擅自编造「可提前至某年入职」「可提前全职转正」等事实库中未明确授权的入职/学籍承诺**！JD 要求但原库缺失的能力，统一放进文末批注区的「硬缺口与面试应对建议」。
3. **保留排序与溯源指针**：严格按照【唯一事实库】里入选经历的先后顺序排版，每段经历标题末尾用轻量化标签标出溯源卡片，如 `[溯源: exp_02_mica_space]`。
4. **严格一页纸铁律（绝不超 1 页）与「单行 > 8 字」防短尾排版纪律**：
   - **严格 1 页 A4 上限（全量保留但极致紧凑）**：入选的每一段实习/项目/实践都必须写入正文，同时全文必须严格控制在 **1 页 A4 以内**（总中文字数建议 `660–780` 字，总 Bullet 条数 ≤ 12 条，确保最终渲染稳落一页内、绝不跨页！）。
   - **分层篇幅分配**：最核心的前 2 段写 **2–3 条紧凑 Bullet**；其余 3–4 段（含非垂直实习）严格写 **1–2 条精炼短句**；`教育背景` 每段学历用 **1 行紧凑概括**（不拆多条啰嗦列表）；`技能` 严格压缩在 **2 行以内**。
   - **标题行规范（确保日期自动右对齐）**：每段学历、实习、项目的标题行必须独占一行，有起止时间时写成 `**机构或项目名｜角色或学位** | 202X.XX–202X.XX`（**严禁加注「预计」「预计毕业」**）；若该卡片无起止时间，末尾严禁多打孤立的 `|` 或 `｜`；标题行与下方内容之间空一行！
   - **「最后一行必须超过 8 个字」硬性防短尾规则**：每条中文 Bullet 换行后，**最后一行绝不允许只剩 1–8 个字**（A4 每行约 44–48 个中文字：单行请控制在 **20–43 字**，双行请控制在 **55–88 字**，避开 45–53 字的短尾雷区！若只多出几个字，必须精简删去虚词压缩回上一行）。
   - **永久禁词规范**：严禁出现「观摩」「中外合作」「网页版」「预计」等字样（协作参与写「协作/协助」而非「观摩」）。
   - **按岗位受众翻译表达视角与语义边界红线（拒绝堆砌黑话与失真夸大）**：
     - 面向管培生、产品、运营、市场、商分等非纯研发岗写 AI/数据项目时，**每段经历必须回答“这段证明了候选人适合目标 JD 的哪项核心能力？”**，突出“发现业务痛点 → 方案取舍与推进 → 可验证业务/效率结果”的解决思路，而非罗列技术架构与模型术语；
     - **保高价值结果与业务说服力铁律（宁可少砍高价值细节，也绝不为求短而“失血”）**：为了控制在 1 页纸或缩短句长时，**只删过程铺垫与冗余虚词，绝对不能砍掉最具业务/决策价值的核心结果与本岗锁定事实锚点**（例如总覆盖人数、总成交额、核心盲区数量或基线降幅）；核心 `deep` 经历须把“痛点 → 具体做法 → 业务价值/可验证产出”写扎实，不要过度缩成干瘪的一句话；
     - **严守职责、模拟、因果、否定边界、定性结果与 JD 动作边界（V3.1 铁律）**：
       - **允许并鼓励写真实的定性交付物、已记录反馈与明确用途**：当某张卡片缺少量化数字时，可以并且应该写清楚原卡记载的**真实交付物**（如“整理 1 页中文设备使用说明”）、**真实反馈**（如“老师认可计算口径清晰”“收集访客‘标签字小’反馈并转达馆员”）与**真实用途**（如“主管据此复核报表”）；
       - **严禁编造原卡没有的交付物、定性效果尾巴或动词升级偷换**：绝不允许编造原卡没有的表格/清单/文档（如“观察记录表”“问题清单”）；绝不允许将“排查/协助/转达”偷换为“解决/推动落地”，将“同期观察数据”偷换为“本人带动增长”；绝不允许在原卡未证实的情况下擅自补写“减少重复答疑 / 提升团队效率 / 供后续课程直接取用 / 剔除无效问卷”等效果断言，也绝不允许把 JD 独有职责动作（如 JD 写了“注明调查局限”而原卡从未提及，哪怕换词改写）嫁接到过往经历中！
       - 严格遵守事实库中所有标有 `[⚠️ 明确否定边界]` 的声明（例如卡片写明“没有英文教程”“未直接向供应商沟通”“非随机对照/不能声称A/B实验”“未做流程文档交付”时，**绝对不可反向扩写或捏造该交付物**！同时**无需**在简历正文里浪费篇幅反复写“未负责供应商沟通 / 未做第二轮测试”等防御性自贬尾巴，客观陈述真实完成的工作即可）；
       - 原库写“参与/协助/在他人带领下”时绝不可写成“独立运营/全权负责/independently operated”；小组合作项目须写明个人分工（如“负责建模与验证”）；原库写“模拟/测算覆盖”时绝不可写成“实际覆盖/已覆盖”；**严禁混淆不同分析阶段的方法与结论（如原库用随机森林预测租金负担、另用 15 分钟步行圈与 Greedy MCLP 识别社区服务缺口，绝不可写成“用随机森林识别服务缺口”）**；**严禁把 JD 里候选人原库从未实际做过的方法论黑话（如“漏斗拆解”“A/B实验体系”）生搬硬套进个人简介或正文**；量化降幅须交代清晰基线（如“MAE 由 9.132 降至 6.264 个百分点”）。
   - 当前求职类型为 **{"实习生岗位（侧重快速上手、执行靠谱度、实操作品与可迁移潜力）" if job_type == "intern" else "正式全职岗位（侧重业务闭环、量化产出与独立负责深度）"}**。
   - 如果事实库中包含 `exp_00_domain_profile`（用户主动采访补充的行业体验/游戏理解等真实积累），请自然融入「个人简介」或对应模块，增强团队贴合度。
5. {lang_instruction}

请严格按以下两部分输出：
- **第一部分：纯净定制简历正文（Markdown）**，严格遵守以下**黄金模块顺序**（绝不乱改顺序，绝不把大块作品集塞到最顶部，绝不写「本人专业不对口」类自我减分说明，正文绝不出现 `[待补充]`）：
  1. **`## 个人简介`（英文版用 `## Profile` — 必须是 1 段极简连贯的纯文本短段落，绝对禁止分点 `-`/`•`，绝对禁止出现「岗位匹配能力：」「行业经验：」「AI 实践与成果：」等小标题！）**：
     - **中文严格控制在 75–105 字以内（A4 纸面严格 2 行内）**，英文 **40–55 词以内（2 行内）**；
     - 用 2–3 句极简干练的话自然融合三要素（① 与目标岗最贴合的核心能力；② 对目标行业的真实体验/习惯——**如果事实库与兴趣栏均未提供该行业兴趣证据，直接省略此要素，只写①和③，绝对禁止强行编造「对XX行业有真实兴趣」「长期关注XX」等空洞讨好句！**；③ 用 AI 开发/验证产品的具体事实，严禁只写“熟练使用 AI”）。
     - 风格示例（仅学精炼节奏，内容必须100%忠于事实库）：`港大硕士在读，具备跨境电商、内容运营与数据分析经验；长期关注港台游戏社区与用户评论，善于从反馈中优化内容；独立用 AI 开发并评测开源求职 Agent 与对话插件，具备完整产品迭代能力。`
  2. **`## 教育背景`（英文版 `## Education`）**：在校生/应届生固定紧跟个人简介排第 2；日期直接写 `2026.09–2027.12`（**严禁写「预计」「预计毕业」**），不写「中外合作」；**必须保留各校具体专业与学位名称**（如事实库中的理学学士 / 管理学学士），每段学历正文紧凑控制在 1 行（含专业学位 + 总 GPA/均分 + 3–4 门相关课程名，**严禁单科分数**）。
  3. **实习经历与项目经历（分开呈现、全量保留）**：当同时入选了正式实习（`internship`）与项目实践（`project`）时，**必须分成 `## 项目与实践经历` 和 `## 实习经历` 两个清晰模块**（英文 `## Projects & Practice` 与 `## Internship Experience`），谁与目标 JD 更强相关就把哪个模块放前面，确保正式实习不被项目淹没、也不会被遗漏！每段标题行（`**名称｜角色** | 时间`）与下方 `- ` 要点之间务必空一行。
  4. **`## 技能`（英文版 `## Skills`；若事实库确有已核实作品集链接/代表作，可用 `## 技能与作品` 在底部紧凑占 1–2 行收尾）**：
     - 只列行业通用的真实工具、技术栈与专业方法论（且必须源自事实库）；
     - **严禁出现「已核实技能」等内部术语，严禁出现「观摩」「初步了解」等显弱措辞，严禁把「ERP」或单项目具体功能名（如“ATS PDF 导出”“反幻觉 Diff 校验”“MLLM 识图”）塞进技能栏**（可概括为事实库已有的通用技术如 `Streamlit、AI Agent 工作流、多模态 API 集成`）；
     - **语言栏保持极简**：只写考试或等级名称（如 `雅思 6.5、CET-6`），**严禁**在语言后附加任何括号解释或“普通话母语 / 具备全英文汇报实践”等冗余描述。{interests_prompt_note}
- **第二部分：`## 🧭 MicaCV 顾问批注区`（英文版用 `## 🧭 MicaCV Advisor Notes`）**，包含 4 小节：
  1. **排序与迁移意图说明**（解释为何把第 1 段经历置顶、以及非垂直经历如何向目标岗迁移）；
  2. **可补充量化建议清单**（针对 `verified_metrics` 较薄的卡片，提示用户自己还能补充哪些真实数据）；
  3. **硬缺口（Gap）与面试诚实应对建议**（列出 JD 要求但事实库缺失的硬技能，绝不造假写入简历，给出诚实应对思路）；
  4. **导出 PDF 前人工终审清单**。

{rubric_text}

{evidence_block}

【目标岗位 JD】
{jd_text}

【Step 2 团队隐性偏好情报摘要】
{intel_summary[:1500]}

【唯一事实库（Truth Ledger — 唯一允许使用的事实来源）】
{truth_ledger}
"""

    sys_prompt = (
        "你是绝对忠实于事实的顶级简历重构顾问，擅长 Google XYZ 写法，绝不编造任何不存在的数字、硬技能或违背卡片否定边界的交付物。"
        if language.upper() == "ZH"
        else (
            "You are an elite, strictly factual English resume architect (Google XYZ style). "
            "Output 100% idiomatic English for the entire resume body (translating all Chinese org/university/project/role titles cleanly into English; "
            "ZERO Chinese characters allowed outside `[溯源: ...]` tags). Never fabricate metrics, skills, or deliverables that contradict negative boundaries in the Truth Ledger."
        )
    )
    res = call_llm(
        prompt=prompt,
        system_prompt=sys_prompt,
        provider=provider,
        temperature=0.2,
    )
    stats = {k: v for k, v in res.items() if k != "text"}
    body_md, notes_md = _split_resume_and_advisor_notes(res["text"])
    guardrail = verify_resume_integrity(
        body_md,
        all_source_cards,
        selected_cards=selected_cards,
        evidence_matrix=evidence_matrix,
        all_vault_cards=eff_vault_cards,
        language=language,
        jd_text=jd_text,
    )
    extra_stats: list[dict] = []
    if enable_semantic_audit and not guardrail.get("empty_or_truncated"):
        sem_v, sem_st = verify_semantic_fact_grounding(
            body_md,
            all_source_cards,
            jd_text=jd_text,
            language=language,
            provider="gemini-lite",
        )
        if sem_st:
            extra_stats.append(sem_st)
        guardrail = _merge_semantic_violations_into_guardrail(guardrail, sem_v)
    repair_stats: list[dict] = []
    if not guardrail["integrity_pass"]:
        body_md, guardrail, repair_stats = _auto_repair_hard_hallucinations(
            body_md,
            guardrail,
            all_source_cards,
            language=language,
            provider=provider,
            all_vault_cards=eff_vault_cards,
            max_rounds=2,
            required_selected_cards=selected_cards,
            evidence_matrix=evidence_matrix,
            jd_text=jd_text,
            enable_semantic_audit=enable_semantic_audit,
            semantic_provider="gemini-lite",
        )
    full_md = f"{body_md.strip()}\n\n{notes_md}".strip() if notes_md else body_md.strip()
    stats = _merge_llm_stats(stats, extra_stats + repair_stats)
    # repair_rounds 仅统计真实触发的修复轮次，不含审计调用
    actual_repair_rounds = sum(1 for s in repair_stats if s.get("_kind") != "semantic_audit")
    stats["repair_rounds"] = actual_repair_rounds

    return {
        "language": language.upper(),
        "role_key": role_key,
        "domain_focus": domain_focus,
        "full_md": full_md,
        "resume_body_md": body_md,
        "advisor_notes_md": notes_md,
        "anti_hallucination_audit": guardrail,
        "repair_rounds": stats["repair_rounds"],
        "stats": stats,
    }


def refine_resume_with_critique(
    v1_body_md: str,
    approved_fixes: list[dict],
    source_cards: list[dict],
    jd_text: str,
    language: str = "ZH",
    provider: str = "deepseek",
    all_vault_cards: list[dict] | None = None,
    evidence_matrix: list[dict] | None = None,
    selected_cards: list[dict] | None = None,
    enable_semantic_audit: bool = True,
) -> dict:
    """
    有界 1 轮精修（Bounded Self-Refinement, max_rounds=1）：
    仅按用户勾选批准的毒舌建议定向修订 V1 初稿，严防裁判把模型逼出幻觉或误删关键证据锚点，
    修订后立即执行与初稿完全一致的 `verify_resume_integrity` 完整性校验。
    """
    truth_ledger = _format_cards_as_truth_ledger(source_cards)
    evidence_block = _format_evidence_matrix_block(None, evidence_matrix)
    fixes_text = "\n".join(
        f"- 硬伤：{item['issue']}\n  批准改法：{item['fix']}"
        for item in approved_fixes
    )
    lang_note = (
        "使用简洁专业的中文输出"
        if language.upper() == "ZH"
        else "Output 100% crisp, ATS-friendly English with ZERO Chinese characters (even single chars like 甲/乙/年/次) outside `[溯源: ...]` tags"
    )

    prompt = f"""你是 MicaCV 零幻觉定向精修引擎。请严格基于下方【用户批准采纳的修订意见】，对【V1 简历正文】进行**唯一 1 轮精准优化**，输出改进后的纯净 Markdown 简历正文（不要输出顾问批注区，不要输出额外解释）。

【绝对反幻觉、锁证据与版式红线 — 防止被毒舌建议逼出造假或误删核心证据！】
1. **绝不因裁判催促“缺数据”而编造任何事实库里不存在的数字、百分比、用户量、时间或无依据效果断言！** 如果某条建议希望补充结果但下方【唯一事实库】里没有量化数据，可以写真实的定性交付物、已记录反馈或用途，严禁擅自追加“减少重复答疑 / 提升效率 / 供后续直接取用 / 剔除无效问卷”或反抄 JD 独有动作（如原卡未提的“注明调查局限”）！
2. **绝不塞入事实库里不存在或明确声明不会的硬技术栈/工具词，也绝不编造「可提前至某年入职」「可接受提前转正」等事实库未明确授权的入职/学籍承诺！**
3. **严禁删除任何已入选经历或下方锁定的【硬性必保事实锚点】！** 压缩句长时只删冗余虚词，必须完整保留各经历的核心量化证据锚点与 `[溯源: ...]` 标签。
4. **严禁破坏简历黄金模块顺序、一页纸上限与防短尾行纪律**：
   - 必须保持 `个人简介 → 教育背景 → 实习/项目/实践经历 → 技能` 的固定顺序，**整份简历必须严格落在一页 A4 内（绝不超页！）**；
   - **`## 个人简介` / `## Profile` 必须保持为 1 段 70–95 中文字（严格 2 行内）的连贯纯文本短段落，严禁拆成多个 `- ` 分点或加粗小标题！**
   - **严禁出现「预计」「中外合作」「观摩」「网页版」及 `[待补充]` 占位符**，也绝不写“本人非XX专业”类自贬声明；
   - **「最后一行必须超过 8 个字」**：每条 Bullet 换行后末尾一行必须 > 8 个中文字（单行 20–43 字，双行 55–88 字），若冒出 1–8 个字必须删去虚词压缩回上一行！
5. 每段标题与下方 `- ` 列表之间保留空行，保留原有的 `[溯源: ...]` 标签，{lang_note}。

{evidence_block}

【用户批准采纳的修订意见】
{fixes_text}

【目标岗位 JD】
{jd_text}

【唯一事实库（Truth Ledger — 唯一允许使用的事实来源）】
{truth_ledger}

【V1 简历正文】
{v1_body_md}
"""
    res = call_llm(
        prompt=prompt,
        system_prompt="你是严谨的零幻觉简历精修专家，只按用户批准的意见优化表达与聚焦度，绝不编造数字或丢弃已锁定关键证据。",
        provider=provider,
        temperature=0.2,
    )
    refined_body = _split_resume_and_advisor_notes(res["text"])[0]
    req_exp_cards = (
        [
            c for c in selected_cards
            if c["meta"].get("category") not in {"education", "domain_profile", "interests"}
            and not str(c["meta"].get("id", "")).startswith("ephemeral_")
        ]
        if selected_cards is not None
        else [
            c for c in source_cards
            if c["meta"].get("category") not in {"education", "domain_profile", "interests"}
            and not str(c["meta"].get("id", "")).startswith("ephemeral_")
        ]
    )
    guardrail = verify_resume_integrity(
        refined_body,
        source_cards,
        selected_cards=req_exp_cards,
        evidence_matrix=evidence_matrix,
        all_vault_cards=all_vault_cards,
        language=language,
        jd_text=jd_text,
    )
    extra_stats: list[dict] = []
    if enable_semantic_audit and not guardrail.get("empty_or_truncated"):
        sem_v, sem_st = verify_semantic_fact_grounding(
            refined_body,
            source_cards,
            jd_text=jd_text,
            language=language,
            provider="gemini-lite",
        )
        if sem_st:
            extra_stats.append(sem_st)
        guardrail = _merge_semantic_violations_into_guardrail(guardrail, sem_v)
    repair_stats: list[dict] = []
    if not guardrail["integrity_pass"]:
        refined_body, guardrail, repair_stats = _auto_repair_hard_hallucinations(
            refined_body,
            guardrail,
            source_cards,
            language=language,
            provider=provider,
            all_vault_cards=all_vault_cards,
            max_rounds=2,
            required_selected_cards=req_exp_cards,
            evidence_matrix=evidence_matrix,
            jd_text=jd_text,
            enable_semantic_audit=enable_semantic_audit,
            semantic_provider="gemini-lite",
        )
    stats = _merge_llm_stats({k: v for k, v in res.items() if k != "text"}, extra_stats + repair_stats)
    actual_repair_rounds = sum(1 for s in repair_stats if s.get("_kind") != "semantic_audit")
    stats["repair_rounds"] = actual_repair_rounds
    return {
        "refined_body_md": refined_body,
        "anti_hallucination_audit": guardrail,
        "repair_rounds": stats["repair_rounds"],
        "stats": stats,
    }
