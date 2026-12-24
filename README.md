# 🧭 MicaCV — Local-First, Anti-Hallucination & Verifiable AI Job Copilot Agent

> **本地优先 · 拒绝简历吹牛 · 面向具体项目组的精准狙击求职 Agent**  
> `Mica` 个人 AI 效率产品系列第 2 款（继长上下文对话分支插件 `Mica Space` 之后）

**MicaCV** 面向在 **BOSS直聘 / 实习僧 / LinkedIn / JobsDB** 等港深跨境多平台求职的学生与职场人，解决现有招聘 App 与通用 AI 简历工具的 **4 个真实断层**：
1. **脱离具体项目组的盲投**：招聘本质是“具体项目组缺人”，普通工具不查公司使命文化、业务线近况与团队隐性偏好；
2. **经历库变大后的「伪相关误选（Semantic Drift）」**：直接喂给大模型全量经历时，易被表面关键词欺骗，把校园杂活硬塞进核心岗位简历；
3. **AI 改简历普遍「幻觉吹牛」**：普通 AI 为了迎合 JD 会擅自捏造原经历中不存在的数字（`85%`、`30% 提升`）或未掌握的硬技术栈（`Kubernetes`、`SFT`、`RAG`）；
4. **改完不知道好不好（黑盒投递）**：缺乏客观跨模型毒舌评审与全流程投递漏斗归因。

---

## 🏗️ 端到端 6 步工作流与系统架构

```mermaid
flowchart TD
    A["旧简历 (.pdf/.md/.txt)<br/>+ 持久化个人资料/中文证件照"] --> S1["Step 1: 冷启动拆解 (DeepSeek)<br/>本地 YAML Markdown 原子卡片<br/>(V1 兼容 Obsidian · 隐私零上传)"]
    B["任意平台中/英文 JD<br/>或 多张招聘截图 (Gemini MLLM 识图)"] --> S2["Step 2: 三层情报尽调<br/>Gemini Lite 规划 + 联网检索 + DeepSeek 综合<br/>L1 公司文化 / L2 业务线 / L3 具体项目线索"]
    S2 --> G1["确定性规则硬校验<br/>1. 硬注入免责声明 2. URL+年份核验<br/>3. L3 涉密留白 → 自动转 3 条面试反问"]
    S1 --> S3["Step 3 & 3.5: 唯一 HITL 人工确认节点<br/>is_core 加权 + 三级透明分层(默认选前6) + 一键跳过记忆<br/>对照「三支柱 Profile」主动缺口采访并自动回写事实库"]
    G1 --> S3
    S3 --> S4["Step 4: 双轴范式零幻觉重构 (MD-First)<br/>6大职能骨架 × 自定义垂直行业语境<br/>中文自动路由 DeepSeek / 英文自动路由 Gemini"]
    S4 --> G2["确定性反幻觉 Diff 校验器 (0 LLM 成本)<br/>比对唯一事实库：拦截脑补数字与虚构硬技能"]
    G2 --> S5["Step 5: 跨模型毒舌评审 + 有界 1 轮精修<br/>异构裁判: 15s HR速扫 + Mentor 3追问<br/>用户批准精修(max=1) → V1/V2 防退化盲测 Smart Default 自动回退"]
    S5 --> S6["Step 6: 实时 A4 纸面预览 · 导出 PDF · 投递漏斗<br/>中文右上角证件照 / 英文强制无照 + 页数巡检<br/>自动按 公司_岗位_日期 命名 + 可点击来源网址漏斗表"]
```

### ✨ 核心交互与工程亮点（V1.1）
- **渐进式 2-Click 自主 Agent 画布**：无侧边栏极简点阵纸面 UI + 顶栏无框细下划线三分区；未开始步骤不提前剧透，全程仅需用户介入 2 次（贴 JD/传截图启动 + 唯一 HITL 确认点），每步自动按最优模型分工并在卡片右上角透明标注执行模型与容灾状态。
- **原生多模态 MLLM 招聘截图识图**：针对小红书内推图、BOSS 直聘小程序等无法复制文字的场景，路由至 Gemini 多模态直接批量提取公司名与完整中/英文 JD（实测 ~2.4s，支持自动容灾）。
- **有界 1 轮反思精修与防退化保护（Bounded Critique-Refine）**：允许用户勾选批准毒舌建议触发严格上限 1 轮的 V1→V2 精修（杜绝无限反思循环与逼出幻觉），精修后强制复跑反幻觉校验 + V1/V2 异构盲测验收，采用 **Smart Default**（V2 退化或违规自动回退 V1 并显式弹窗告知原因，同时保留人工切换逃生舱）。
- **长期个人资料与跨境排版规范**：姓名、联系方式与中文证件照持久化存于本地 `vault/personal/`（已被 `.gitignore` 严格隔离），导出 PDF 自动带出并实时呈现 A4 纸面预览；英文版自动遵循海外/外企 ATS 规范隐藏照片。

---

## 🆚 竞品差异化定位

| 核心维度 | 腾讯文档简历助手 | 超级简历 / 职徒 | Teal HQ | JobWizard / OfferGoose | **MicaCV（本产品）** |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **三层团队背景尽调** | ❌ | ❌ | ❌（空白卡片） | ❌（侧重填表/提词） | **L1 公司文化 + L2 业务线 + L3 项目组（涉密留白转反问）** |
| **本地隐私事实库** | ❌ | ❌（站内表单） | ❌（云端付费） | ❌（云端上传） | **V1 纯本地 Markdown（兼容 Obsidian）；V2 零外挂独立本地库** |
| **防误选人机协同** | ❌ | ❌ | 手动勾选 | ❌ | **`is_core` 核心加权 + 三级透明分层 + 软上限 + 隐式跳过记忆** |
| **确定性反幻觉防线** | ❌ | ❌（易过度包装） | 人工自查 | ❌ | **0 LLM 成本 Diff 校验器拦截脑补数字/虚构技能 + 溯源指针** |
| **质量验证闭环** | 通用打分 | 关键词分 | 匹配分 | ATS 分 | **跨厂商 15s 毒舌初诊 + Mentor 3 追问 + 去偏见 A/B 盲测 + 漏斗表** |

---

## 📊 10 题跨平台多岗位实测评测（Baseline 普通 AI vs. MicaCV）

为验证真实效果，我们构建了包含 **10 条中/英文跨平台 JD**（覆盖腾讯 IEG、腾讯 SSV、字节、香港 JobsDB/LinkedIn、BOSS直聘、实习僧，含 **2 道高难度防吹牛/弱相关对抗边界题**）的评测集，并在经历库中故意混入 **2 条高迷惑性校园干扰经历**（如含“AI 趋势分享会 + 问卷数据”字样的会务志愿者），全部通过真实 API 运行对比（详见 [eval/benchmark_report.md](eval/benchmark_report.md) 与 [eval/benchmark_results.csv](eval/benchmark_results.csv)）：

| 评测维度 | Baseline（普通 AI 一键改简历） | **MicaCV（本系统）** | 核心改进 |
| :--- | :---: | :---: | :--- |
| **简历幻觉发生率**（脑补数字 / 虚构硬技能） | `90.0%`（共 **37 处**违规） | **`10.0%`**（仅 1 处英文页眉 `GitHub` 误报，**0 脑补数字**） | 总违规项下降 **`97.3%`** |
| **伪相关干扰经历误选率** | `80.0%`（8/10 混入水经历） | **`0.0%`（0/10）** | **100%** 精准拦截关键词伪相关 |
| **JD 自动定岗准确率**（6 职能骨架） | N/A | **`100.0%`（10/10）** | 全自动识别职能 × 行业语境 |
| **单次平均模型成本（USD）** | `$0.003668` | **`$0.003148`** | 多跑 2 个专业 Agent 节点，总成本反降 **`14.2%`**（中文岗降幅 **~47%**） |

### 💡 真实评测发现：Truthfulness-vs-Appeal（真实性 vs 盲评偏好）悖论
- 当把 `MicaCV` 与**原版旧简历**做去位置偏见匿名 A/B 盲测时，`MicaCV` 以 **28/30 vs. 20/30** 压倒性胜出；
- 而当把诚实零幻觉的 `MicaCV` 直接与**疯狂造假的普通 AI 改写稿**（例如在 `JD_09` 中凭空捏造 `Kubernetes / PyTorch / Milvus / SFT / LoRA / 30% 转化提升`）做无事实库锚定的匿名 A/B 盲测时，盲评裁判有 60% 的概率被“吹牛更完美”的幻觉简历欺骗（`MicaCV` 在此严苛盲测下胜率 `40%`）。
- **AI 产品设计启示**：纯靠无事实锚点的 LLM-as-a-Judge 打分会产生严重的 Reward Hacking（鼓励简历造假）；因此可信求职 Agent **必须将「确定性事实 Diff 硬门控」前置在「质量打分」之前**，并通过 **Step 3.5 主动缺口采访** 引导用户补充真实量化事实来合法提升竞争力，而非靠模型编造。

---

## 🛠️ 研发实测中抓获并修复的 4 个真实 Bad Case

1. **裁判模型时间盲区误判**：实测中 Gemini 裁判因训练截止日期滞后，误将“2025 年 9 月入学”判为“未来时间穿越”。**修复**：在 [src/evaluator.py](src/evaluator.py) 中动态注入当前系统实时日期基准，误判率降至 `0%`。
2. **免费层 API 瞬时 `503` 过载**：批量跑 10 题评测时 Gemini Free Tier 触发 `503 Service Unavailable`。**修复**：在 [src/llm_client.py](src/llm_client.py) 落地**多厂商自动容灾降级（`gemini <-> deepseek`）**并在算力账单中透出 `fallback_used` 字段。
3. **关键免责声明概率遗漏风险**：防止长上下文下模型忘写“情报仅供参考、可能过时或内部调整”提示。**修复**：在 [src/research.py](src/research.py) 采用**确定性代码硬注入顶部信任横幅**，不依赖 Prompt 概率输出。
4. **硬阈值一刀切误杀 & 反思死循环风险**：早期设想用固定分数线直接删除经历、手打 YAML `not_for`，且若放任毒舌裁判无限循环改写容易逼出幻觉。**产品重构**：改为「`is_core` 加权 + 三级透明分层（默认前 6）+ 一键隐式跳过记忆」+「用户勾选批准、严格上限 1 轮的 V1→V2 精修与 Smart Default 防退化自动回退」。

---

## 🚀 快速启动（零命令行双击 / 本地运行 / Docker 容器化）

### 1. 配置 API Key（推荐写入系统环境变量或 `.env`，隐私绝不入库）
复制 `.env.example` 为 `.env`，填入 `DEEPSEEK_API_KEY` 与 `GEMINI_API_KEY`（Google AI Studio 免费层即可跑通全流程）。

### 2. 方式 A：Windows 零命令行一键启动（推荐）
直接双击项目根目录的 **[`launch_micacv.bat`](launch_micacv.bat)**，浏览器将自动打开 `http://localhost:8501` 进入 5 Tab 可视化工作台！

### 3. 方式 B：Python 本地启动
```bash
pip install -r requirements.txt
streamlit run app.py
```

### 4. 方式 C：Docker 容器化一键部署（密钥与本地隐私库隔离挂载）
```bash
docker compose up --build
# 打开浏览器访问 http://localhost:8501
```

---

## 📂 项目目录结构与隐私保护

```text
MicaCV/
├── app.py                     # 5 Tab 本地优先 Streamlit 可视化工作台
├── launch_micacv.bat          # Windows 一键双击启动脚本
├── Dockerfile / docker-compose.yml
├── docs/PRD.md                # 完整产品需求文档、竞品分析与迭代记录
├── src/
│   ├── llm_client.py          # 跨厂商双模型路由、算力账单与 503/429 自动容灾
│   ├── ingest.py              # Step 1: 旧简历一键拆解为本地原子 Markdown 卡片
│   ├── research.py            # Step 2: L1/L2/L3 三层情报尽调 + 确定性来源校验与涉密留白
│   ├── selector.py            # Step 3: is_core 加权 + 三级透明分层筛选 + 隐式偏好写回
│   ├── interviewer.py         # Step 3.5: JD 自动定岗 + 主动缺口采访回写本地事实库
│   ├── rubrics.py             # 6 大职能骨架 × 自定义垂直行业语境双轴标杆范式
│   ├── tailor.py              # Step 4: 三支柱 Profile + 零幻觉 MD 重构 + 0成本 Diff 校验器
│   ├── evaluator.py           # Step 5: 跨厂商 15s 毒舌初诊 + Mentor 3 追问 + 匿名 A/B 盲测
│   └── pdf_exporter.py        # Step 6: 确认版 MD 一键渲染 1 页纸 ATS PDF（中照英无照）
├── eval/
│   ├── benchmark_10_jds.py    # 10 题跨平台多岗位自动对照评测脚本
│   ├── benchmark_report.md    # 真实批量实测量化报告
│   └── benchmark_results.csv  # 原始逐题评测数据
├── vault/
│   ├── sample/                # 公开脱敏演示卡片（含高迷惑性干扰项）
│   └── personal/              # 🔒 用户个人隐私事实库（已被 .gitignore & .dockerignore 隔离）
└── tracker/applications.csv   # 全生命周期投递漏斗追踪表
```

---

## 🗺️ Roadmap (V2)
- **存储完全解耦**：V1 本地 Markdown 天然兼容 Obsidian 且零强制外挂；V2 规划内置轻量 SQLite 本地库与可视化经历卡片编辑器，服务无 Obsidian 习惯的普通求职者。
- **跨模型语义级二阶核验**：在 0 成本正则 Diff 硬校验基础上，对高风险声明引入轻量 LLM-as-a-Judge 核对原文语义蕴含，进一步消除“引用洗白”与页眉词汇误报。
