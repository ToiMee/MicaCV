"""
MicaCV | Step 4 双轴标杆简历范式库（职能骨架 Role Rubric × 垂直行业语境 Domain Focus）
设计原则：
1. 不穷举上百个细分岗位，而是用「6 大通用职能骨架 × 任意自定义垂直行业语境」正交组合。
2. 专门覆盖两类求职高频难点：
   - 无实习经历：将课程/开源/科研项目按「Proxy Proof 端到端闭环」重构；
   - 非垂直实习：剥离原行业冷门术语，提炼目标岗位看重的可迁移底层动作（绝不虚构业务）。
"""

from src.exemplars import build_exemplar_guidance

ROLE_RUBRICS = {
    "ai_pm": {
        "name": "AI 产品经理 / 互联网产品",
        "formula": "痛点洞察 → 产品/技术边界取舍（AI vs 规则） → 可验证交付/评测闭环（Google XYZ）",
        "key_signals": [
            "能区分什么该用大模型、什么该用确定性规则或兜底策略",
            "关注用户体验指标（幻觉率、准确率、延迟、信任度、采纳率）与成本账",
            "有从 0 到 1 推进 MVP / 开源原型 / 评测闭环的实操证明",
        ],
        "red_flags": [
            "空泛写‘负责撰写PRD、跟进研发、提升用户体验’",
            "仅写‘熟练使用 ChatGPT/DeepSeek’（这是用户视角而非产品经理视角）",
        ],
        "transfer_tips": (
            "若无垂直 AI PM 实习，将个人开源项目/课程数据项目改写为‘问题定义→方案取舍→效果验证’的产品闭环；"
            "若有非垂直实习（如数据/运营/传统行业），淡化原行业琐碎执行，重点突出需求拆解、指标定义、跨团队推进与复盘迭代。"
        ),
    },
    "data_ds": {
        "name": "数据分析 / 数据科学 / 空间数据（GIS）",
        "formula": "业务/空间问题定义 → 数据清洗与特征/建模管线 → 量化指标或可视化决策交付",
        "key_signals": [
            "多源异构数据处理能力（Python / SQL / GeoPandas / 统计建模）",
            "清晰的评估口径与特征归因逻辑，而非单纯调包",
            "能把模型/图表结果翻译成可执行业务建议",
        ],
        "red_flags": [
            "只罗列跑了某某模型，不写数据规模、问题背景和业务结论",
            "把基础 Excel 统计吹成复杂数据挖掘",
        ],
        "transfer_tips": (
            "无实习时突出课程 Capstone 与公开数据集端到端分析闭环；"
            "非垂直实习则重点提炼你如何搭建指标、排查异常数据与支撑决策。"
        ),
    },
    "swe_ai": {
        "name": "软件开发 / AI 应用工程",
        "formula": "工程场景与瓶颈 → 架构/模块设计与关键技术实现 → 性能/稳定性/可复现交付",
        "key_signals": [
            "清晰的模块边界、API/异步/容错与可测试性设计",
            "有可访问的 GitHub 开源代码、文档或容器化交付意识",
        ],
        "red_flags": [
            "只写‘参与后端开发’，不交代自己独立负责的模块和解决的具体问题",
        ],
        "transfer_tips": (
            "突出独立实现的开源项目或工程模块，讲清你亲自踩过并修掉的真实技术坑。"
        ),
    },
    "ba_strategy": {
        "name": "商业分析 / 战略 / 咨询",
        "formula": "商业问题拆解 → 漏斗/竞品/归因分析框架 → 策略建议与业务杠杆",
        "key_signals": [
            "结构化拆解能力（MECE / 漏斗 / 供需拆解）",
            "定量数据与定性调研交叉印证，形成清晰结论",
        ],
        "red_flags": [
            "只有现象罗列，没有假设检验和可执行建议",
        ],
        "transfer_tips": (
            "将科研、数据分析或非垂直实习中的调研/对比工作，抽象为‘提出假设→收集证据→给出取舍结论’的商业分析逻辑。"
        ),
    },
    "operations": {
        "name": "产品运营 / 用户增长 / 活动运营",
        "formula": "目标人群与增长卡点 → 策划/机制/渠道落地动作 → 曝光/转化/留存复盘",
        "key_signals": [
            "漏斗思维（拉新→激活→留存→转化）与用户心理洞察",
            "从复盘中提炼可复用打法，而非纯体力执行",
        ],
        "red_flags": [
            "流水账式罗列‘写推文、做海报、建群’，缺少目标、对比和复盘沉淀",
        ],
        "transfer_tips": (
            "非垂直实习或校园项目应重点突出用户调研、内容/活动迭代逻辑、以及面向真实用户的推广反馈闭环。"
        ),
    },
    "aigc_design": {
        "name": "AIGC / 视觉与创意设计",
        "formula": "创作/业务场景需求 → AIGC 工具链与工作流设计 → 成片/视觉交付与效率提升",
        "key_signals": [
            "将 AI 生成工具（图像/视频/工作流）融入实际生产与审美把控的能力",
            "有可展示的作品集、内容账号或落地交付物证明审美与执行闭环",
        ],
        "red_flags": [
            "只罗列会用某某工具，不说明解决了什么视觉或生产效率问题",
        ],
        "transfer_tips": (
            "重点突出内容创作、视觉表达、AI 工具提效与跨媒介落地闭环，绝不虚构未用过的模型微调或专业影视软件。"
        ),
    },
    "general": {
        "name": "通用自适应岗位",
        "formula": "围绕目标 JD 核心动词，按 Google XYZ（成果 X + 证据 Y + 行动 Z）聚焦真实贡献",
        "key_signals": ["紧扣 JD 排名前 3 的核心能力要求", "用具体动作与可验证交付物替代形容词"],
        "red_flags": ["脱离岗位泛泛自夸、堆砌无证据关键词"],
        "transfer_tips": "优先提炼与目标岗位动作最接近的可迁移能力，绝不虚构未做过的业务。",
    },
}


def build_rubric_guidance(
    role_key: str = "ai_pm",
    domain_focus: str = "",
    has_direct_internship: bool = False,
    language: str = "ZH",
    include_exemplars: bool = False,
) -> str:
    """组合「轴 1：职能骨架」×「轴 2：自定义垂直行业语境」+ V2.0 分岗位脱敏微案例对照库。"""
    rubric = ROLE_RUBRICS.get(role_key, ROLE_RUBRICS["general"])
    domain_line = (
        f"- **垂直行业语境（用户自定义）**：`{domain_focus}`（叙事和能力映射优先贴合该行业的指标习惯与关注点，但严禁虚构该行业经历）"
        if domain_focus
        else "- **垂直行业语境**：自动从目标 JD 与 Step 2 团队情报中提取"
    )
    bg_note = (
        "- **背景包装策略**：已包含垂直实习，重点强化核心业务杠杆与深度。"
        if has_direct_internship
        else f"- **无垂直实习 / 跨岗迁移策略（重点）**：{rubric['transfer_tips']}"
    )
    signals = "；".join(rubric["key_signals"])
    red_flags = "；".join(rubric["red_flags"])
    base_block = (
        f"【目标岗位双轴标杆范式：{rubric['name']}】\n"
        f"- **核心 Bullet 公式**：{rubric['formula']}\n"
        f"- **HR/业务最看重信号**：{signals}\n"
        f"- **15 秒高淘汰雷区（严禁出现）**：{red_flags}\n"
        f"{domain_line}\n"
        f"{bg_note}"
    )
    if include_exemplars:
        ex_block = build_exemplar_guidance(role_key=role_key, language=language)
        if ex_block:
            return f"{base_block}\n\n{ex_block}"
    return base_block
