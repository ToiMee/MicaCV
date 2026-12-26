"""
MicaCV V2.0 | 分岗位脱敏「改前 → 改后」高质量简历微案例库（Role-Indexed Anonymized Exemplar Library）

设计原则（防范例污染 Zero-Contamination Architecture）：
1. 权威来源背书：提炼自 MIT CAPD (PAR)、Harvard MCS (Action+Impact)、UC Berkeley Career Engagement
   (Technical/Business Formula)、HKU SAAS (Quantitative Decision CV)、IGotAnOffer (PM/AI PM XYZ)
   以及西南财经大学等高校校招简历指导规范。
2. 物理防串味：每条案例仅保留「表达骨架、取舍逻辑与批注」，所有数字、指标、工具、品牌均严格脱敏为
   `[占位符]`（绝不含任何具体第三方数字或未核实硬技能词），从根源上杜绝 Few-shot 污染导致幻觉。
3. 解决“知道不瞎编，但不知道怎样写才最打动业务”的上限问题，特别强化「保高价值业务结果压缩法」。
"""

EXEMPLAR_SOURCES = [
    "MIT CAPD (PAR: Project-Activity-Result & Quantification)",
    "Harvard MCS (Action Verb + Context + Method + Impact, 1-Page Rule)",
    "UC Berkeley Career Engagement (Technical vs Business Bullet Formulas)",
    "HKU SAAS (Quantitative Analytics & Decision-Oriented CV Guide)",
    "IGotAnOffer (PM / AI PM Google XYZ & Trade-off Framing)",
    "SWUFE & 高校就业指导规范 (JD Mapping + 中文 STAR 量化重构)",
]


ROLE_EXEMPLARS: dict[str, dict[str, list[dict]]] = {
    "ai_pm": {
        "ZH": [
            {
                "tag": "AI 边界取舍与评测闭环",
                "source": "IGotAnOffer AI PM + MIT CAPD PAR",
                "before": "用大模型开发了一个工具，加了很多功能，提升了效果。",
                "after": "针对[核心用户痛点]，明确划分「[确定性规则门控] vs [大模型生成]」边界，建立[对照评测集与回归测试]，将[核心错误指标]由[基线值]降至[优化后值]并把单次成本控制在[真实成本]。",
                "why_better": "不堆技术黑话，直击 AI PM 最看重的三件事：痛点定义、模型不确定性治理（规则兜底）、可验证评测闭环与成本意识。",
            },
            {
                "tag": "从发现缺陷到迭代验证",
                "source": "Harvard MCS + IGotAnOffer PM",
                "before": "负责项目测试和修 bug，优化了用户体验。",
                "after": "通过[第三方盲评/用户反馈]定位[具体高频 Bad Case]，推动[关键架构/策略改版]并沉淀[自动化回归测试集]，使[盲测胜率/核心体验指标]由[旧版结果]提升至[新版结果]。",
                "why_better": "把「修 bug」升级为「用评测发现问题 → 定位根因 → 方案改版 → 量化验证收益」的完整产品迭代闭环。",
            },
            {
                "tag": "非垂直实习/学术项目转产品证据",
                "source": "SWUFE JD Mapping + Harvard MCS",
                "before": "在实习中协助整理资料和录入系统，完成了导师交代的任务。",
                "after": "面向[业务检索/决策场景]，梳理[原始多源混乱数据]并核验[线上线下不一致异常]，交付[结构化成果/工具]，支撑团队提升[检索或决策效率]。",
                "why_better": "剥离原行业冷门杂务感，提炼出产品岗通用的「发现信息断点 → 结构化治理 → 交付可用成果」能力。",
            },
        ],
        "EN": [
            {
                "tag": "AI Guardrail & Eval Loop",
                "source": "IGotAnOffer AI PM + MIT CAPD",
                "before": "Built an LLM tool with multiple features to improve user experience.",
                "after": "Scoped [target workflow pain point] by pairing [deterministic rule guardrails] with [LLM workflow], driving [error metric] from [baseline] to [result] on [eval benchmark] at [unit cost] per run.",
                "why_better": "Follows Google XYZ and demonstrates AI PM trade-offs (probabilistic failure modes, evals, and unit economics) rather than listing buzzwords.",
            },
            {
                "tag": "User Feedback to Measurable Iteration",
                "source": "Harvard MCS + UC Berkeley",
                "before": "Tested the app and fixed bugs to make outputs better.",
                "after": "Diagnosed [top failure mode] via [blind evaluation / user feedback], redesigned [core selection or UX logic], and raised [evaluation score/win rate] from [v1 metric] to [v2 metric].",
                "why_better": "Turns passive maintenance into an end-to-end product iteration proof with clear baseline-to-outcome evidence.",
            },
        ],
    },
    "operations": {
        "ZH": [
            {
                "tag": "内容增长与评论反馈闭环",
                "source": "SWUFE JD Mapping + UC Berkeley Business",
                "before": "负责账号内容发布和剪辑，发了几条视频，播放量还不错。",
                "after": "聚焦[目标受众与垂直题材]，通过追踪[高赞评论与互动反馈]持续迭代标题与选题结构，单条原创内容获[真实播放/点赞/互动量]，跑通「[选题→反馈复盘→迭代]」增长方法。",
                "why_better": "运营面试官最怕「靠运气爆一次」，加上「从评论洞察反推标题/选题迭代」即可证明可复用的用户体感与复盘能力。",
            },
            {
                "tag": "商业运营与资源筛选闭环",
                "source": "UC Berkeley Business + MIT CAPD",
                "before": "参与电商运营、联系达人和回复客服消息。",
                "after": "围绕[品类选品与差异化定价]完成[竞品对比与折扣策略]，并按[历史成交记录]筛选[目标区域达人]主动建联过滤无效成本，在[周期]内实现[真实订单/GMV/体验分/退货率]。",
                "why_better": "把零散执行串联成「选品定价 → 渠道触达控损 → 真实成交与口碑结果」的完整商业运营链路。",
            },
            {
                "tag": "一页纸保高价值压缩法",
                "source": "Harvard MCS One-Page Discipline",
                "before": "为了压缩字数，把过程细节写得很长，却删掉了总覆盖人数、总成交额或关键地区实操。",
                "after": "压缩字数时**优先删去过程铺垫词与空洞形容词**，必须完整保留最具业务冲击力的[核心结果指标]与[差异化实操场景]。",
                "why_better": "一页纸的核心是提高「每十字业务含金量」，绝不能为了凑短行把最有说服力的结果砍掉。",
            },
        ],
        "EN": [
            {
                "tag": "Audience Feedback Content Loop",
                "source": "MIT CAPD PAR + UC Berkeley Business",
                "before": "Managed social media accounts and edited videos for followers.",
                "after": "Iterated content hooks and titles for [target audience] based on [comment/engagement signals], achieving [verified views/likes/follower growth] across [timeframe].",
                "why_better": "Proves repeatable audience insight and iteration rather than one-off luck.",
            },
            {
                "tag": "End-to-End Commercial Execution",
                "source": "Harvard MCS + UC Berkeley Business",
                "before": "Helped with online store listings, influencer outreach, and customer replies.",
                "after": "Executed [product selection & competitive pricing] and vetted [regional creators] by historical conversion to cut wasted samples, delivering [verified orders/GMV/rating] over [period].",
                "why_better": "Connects operational actions directly to commercial unit results and risk control.",
            },
        ],
    },
    "ba_strategy": {
        "ZH": [
            {
                "tag": "均值陷阱洞察与决策落地（保最高业务结果）",
                "source": "HKU SAAS + UC Berkeley Business",
                "before": "用机器学习预测某指标，整体误差下降了一定比例，并做了一个可视化网页。",
                "after": "基于[样本规模]开展[业务问题]分析，在整体误差改善（[基线→新值]）后进一步识别出[全部核心高风险子群被低估]的盲区；整合[外部资源规模]构建[交互式决策工具]，支持按约束比较方案，模拟[关键投入]可覆盖[核心区域数与总受益人群规模]。",
                "why_better": "商分最看重「发现常规指标掩盖的结构性问题 → 给出可执行资源配置方案 → 量化决策杠杆（覆盖人群/收益）」，压缩字数时切忌丢掉总覆盖人群等最高决策结果。",
            },
            {
                "tag": "竞品研究、定价取舍与止损判断",
                "source": "SWUFE JD Mapping + MIT CAPD",
                "before": "看竞品榜单选品定价，后来因为外部原因停做了。",
                "after": "通过[榜单/流量与供给结构分析]筛选稳定单品，制定[差异化定价与动态佣金策略]在[周期]内达成[真实成交/GMV/低退货率]；跟踪[外部成本与时效变化]后及时做出止损决策。",
                "why_better": "把商业实践写出了「市场结构判断 → 定价杠杆 → 经营复盘与止损意识」的商业分析味，且不编造未做过的复杂方法论黑话。",
            },
        ],
        "EN": [
            {
                "tag": "Subgroup Blindspot to Decision Lever",
                "source": "HKU SAAS + UC Berkeley Business",
                "before": "Trained a model to predict outcomes and reduced overall error on a dataset.",
                "after": "Analyzed [dataset scope] and uncovered [subgroup underestimation blindspot] masked by aggregate error reduction ([baseline] to [new metric]); integrated [resource dataset] into an interactive decision tool modeling [action] to cover [regions & total population impacted].",
                "why_better": "Shifts focus from academic model accuracy to business problem framing and resource-allocation impact.",
            },
            {
                "tag": "Competitive Pricing & Margin Discipline",
                "source": "Harvard MCS + MIT CAPD",
                "before": "Researched competitors and priced products for an online shop.",
                "after": "Segmented [market supply structure] to select resilient SKUs and executed [competitive pricing & dynamic incentive strategy], generating [verified GMV/orders/refund rate] before exiting upon [cost shift].",
                "why_better": "Demonstrates commercial judgment, unit-level evidence, and rational exit analysis.",
            },
        ],
    },
    "data_ds": {
        "ZH": [
            {
                "tag": "多源清洗 + 清晰基线对照",
                "source": "HKU SAAS + UC Berkeley Technical",
                "before": "清洗了数据并跑了模型，准确率提升了。",
                "after": "清洗并校验[多源数据规模与异常项]，在[严谨验证划分]下建立对照实验，引入[关键特征]将[具体评估指标]由基线[旧值]改善至[新值]（改善[真实幅度]）。",
                "why_better": "数据岗最看重数据治理严谨度与「基线 vs 改进」的严格对照口径，杜绝无基线的孤立百分比。",
            },
            {
                "tag": "从统计模型到可交互决策交付",
                "source": "HKU SAAS + MIT CAPD",
                "before": "完成了课程预测模型并写了报告。",
                "after": "针对模型暴露的[子群偏差/覆盖缺口]，补齐[多源设施/业务数据]并通过[自动化校验]保障口径一致，交付[交互式分析/选址工具]支持模拟[决策方案与覆盖规模]。",
                "why_better": "体现从「跑通模型」向前多走一步的工程交付与业务落地意识。",
            },
        ],
        "EN": [
            {
                "tag": "Rigorous Cleaning & Baseline Delta",
                "source": "HKU SAAS + UC Berkeley Technical",
                "before": "Cleaned data and trained a model with improved accuracy.",
                "after": "Audited and cleaned [record volume] across [data sources] under [validation split]; engineered [key feature set] to improve [metric] from [baseline] to [result] ([delta]).",
                "why_better": "Anchors quantitative rigor with explicit dataset scale, validation hygiene, and baseline-to-result delta.",
            },
        ],
    },
    "swe_ai": {
        "ZH": [
            {
                "tag": "瓶颈定位 → 架构设计 → 自动化测试验证",
                "source": "MIT CAPD + UC Berkeley Technical",
                "before": "使用相关框架开发了应用并修复了若干问题。",
                "after": "针对[核心系统瓶颈/边界风险]，设计[解耦架构/确定性校验与自愈机制]并补充[自动化回归/端到端测试集]，实现[关键稳定性/准确率指标]可复现通过（[通过率]）。",
                "why_better": "研发岗看重可测试性、边界容错与架构取舍，而非功能清单罗列。",
            },
        ],
        "EN": [
            {
                "tag": "Architecture, Reliability & Automated Tests",
                "source": "MIT CAPD + UC Berkeley Technical",
                "before": "Developed an application and fixed bugs.",
                "after": "Architected [modular pipeline / deterministic guardrail] to resolve [failure mode], backed by [automated regression/E2E test suite] achieving [verified pass/reliability metric].",
                "why_better": "Highlights engineering rigor, failure-mode handling, and verifiable test coverage.",
            },
        ],
    },
    "aigc_design": {
        "ZH": [
            {
                "tag": "创意工作流与真实受众验证",
                "source": "MIT CAPD + SWUFE",
                "before": "会用多种设计软件和 AI 工具制作图文和视频。",
                "after": "围绕[垂直文化/视觉主题]建立[视觉拼贴/AIGC 创作工作流]，结合[受众评论与点赞反馈]持续打磨视觉构图与叙事节奏，产出[代表交付形态]并实现[真实互动/涨粉表现]。",
                "why_better": "把「会用工具」升级为「有审美判断、有工作流、有真实受众反馈」的创意交付证明。",
            },
        ],
        "EN": [
            {
                "tag": "Creative Workflow with Audience Proof",
                "source": "MIT CAPD + Harvard MCS",
                "before": "Used design and AI tools to create visual content.",
                "after": "Built a repeatable [visual/AIGC production workflow] for [theme], iterating pacing and composition from [audience feedback] to achieve [verified reach/engagement].",
                "why_better": "Proves aesthetic iteration tied to real audience reception rather than listing tool names.",
            },
        ],
    },
    "general": {
        "ZH": [
            {
                "tag": "去流水账：动作 + 方法 + 可验证成果",
                "source": "Harvard MCS + MIT CAPD PAR",
                "before": "负责日常数据整理、活动协助和文档撰写。",
                "after": "面向[具体任务目标]，运用[真实工具/方法]完成[核心交付动作与规模]，解决[实际卡点]并产出[可验证成果或反馈]。",
                "why_better": "严格遵守 Harvard MCS / MIT CAPD 的动作动词开头与结果导向原则，杜绝被动「负责/协助」流水账。",
            },
        ],
        "EN": [
            {
                "tag": "Duty-List to PAR Accomplishment",
                "source": "Harvard MCS + MIT CAPD",
                "before": "Responsible for helping with daily tasks, data entry, and documentation.",
                "after": "Executed [specific deliverable] using [verified method/tool] to resolve [operational gap], delivering [verifiable outcome/scale].",
                "why_better": "Replaces passive duties with crisp action-verb PAR framing.",
            },
        ],
    },
}


def get_role_exemplars(role_key: str = "general", language: str = "ZH") -> list[dict]:
    """按职能骨架与语言获取脱敏高质量微案例对照列表。"""
    lang = "EN" if str(language).upper() == "EN" else "ZH"
    role_bucket = ROLE_EXEMPLARS.get(role_key) or ROLE_EXEMPLARS["general"]
    return role_bucket.get(lang) or role_bucket.get("ZH") or []


def build_exemplar_guidance(role_key: str = "general", language: str = "ZH") -> str:
    """
    构建 V2.0 脱敏「改前 → 改后」高质量写作范例引导块：
    仅学习「为什么相关、STAR/XYZ 如何展开、如何保留最高业务价值结果」，
    绝不借用范例里的任何占位符或虚拟数据。
    """
    items = get_role_exemplars(role_key=role_key, language=language)
    if not items:
        return ""
    lines = [
        "【V2.0 权威简历微案例库（仅学习“表达取舍与业务价值提炼逻辑”，严禁照抄占位符或编造未做过的方法论词）】"
    ]
    for idx, ex in enumerate(items, 1):
        lines.append(f"  范例 {idx}（{ex['tag']}｜参考：{ex['source']}）")
        lines.append(f"    - 普通写法（避免）：{ex['before']}")
        lines.append(f"    - 高分骨架（学习）：{ex['after']}")
        lines.append(f"    - 为何打动业务：{ex['why_better']}")
    lines.append(
        "  ■ 严格边界提醒：① 所有 `[占位符]` 必须 100% 替换为下方【唯一事实库】中的真实内容，库里没有就省略，绝不脑补；"
        "② 压缩篇幅至 1 页时，优先删过程虚词，绝不砍掉最具业务/决策价值的核心结果（如总覆盖人群、总成交额、核心基线降幅）；"
        "③ 严禁在个人简介或正文中直接套用事实库无证据支撑的 JD 方法论热词（如原库未做过「漏斗拆解」「A/B实验体系」则严禁生搬硬套）。"
    )
    return "\n".join(lines)
