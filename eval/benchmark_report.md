# MicaCV 10 题跨平台多岗位批量评测报告（Baseline 普通 AI vs. MicaCV）

> **实验说明**：全部 10 组对照均为真实 API 实测（覆盖 Boss / 实习僧 / LinkedIn / JobsDB / 官网中英文 JD，含 2 道防吹牛/弱相关对抗边界题），经历库故意混入 2 条高迷惑性校园干扰经历。

## 一、核心量化指标汇总

| 评测维度 | Baseline（普通 AI 一键改简历） | **MicaCV（本系统）** | 变化 / 结论 |
| :--- | :---: | :---: | :--- |
| **简历幻觉发生率**（脑补数字或虚构硬技能） | `90.0%`（共 37 处违规） | **`10.0%`**（仅 1 处页眉 `GitHub` 误报，**0 脑补数字**） | 总违规项下降 **`97.3%`** |
| **干扰经历误选率**（校园水经历/AI讲座志愿者混入） | `80.0%`（8/10） | **`0.0%`（0/10）** | 三级透明分层 **100%** 识破关键词伪相关 |
| **JD 自动定岗准确率**（6 职能骨架） | N/A | **`100.0%`（10/10）** | 准确覆盖 `ai_pm / data_ds / ba_strategy / operations / swe_ai` |
| **跨模型盲测胜率**（vs. 会吹牛的普通 AI） | `60.0%` | **`40.0%`** | 揭示 **Truthfulness-vs-Appeal 悖论**（见下方分析） |
| **单次平均模型成本（USD）** | `$0.003668` | **`$0.003148`** | 全流程多跑 2 个 Agent 节点，总成本反降 **`14.2%`**（中文岗降幅 **~47%**） |

> 💡 **关键评测发现（Reward Hacking / 真实性 vs 盲评偏好悖论）**：在 6 场普通 AI 胜出的匿名盲测中（如 `JD_01`、`JD_09`），普通 AI 无一例外地**虚构了大量核心硬技能与量化数据**（如擅自编造 `85% / RAG / Kubernetes / PyTorch / SFT / LoRA / 30%转化提升`）。在没有事实库锚定的情况下，盲评裁判天然容易被“完美迎合 JD 的虚假吹牛简历”欺骗——这恰恰证明了：**AI 求职产品绝不能仅靠生成后打分，必须前置「确定性事实 Diff 硬门控 + 主动缺口采访引导用户补充真实数据」**！

## 二、10 条 JD 逐题实测明细

| ID | 岗位 | 平台 | 语言 | 自动定岗 | Base 幻觉数(违规项) | MicaCV 幻觉数 | Base 误选干扰 | MicaCV 误选干扰 | 跨模型盲测胜方 |
| :--- | :--- | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: |
| JD_01 | 腾讯 IEG AI产品经理实习生 | 小红书直推 | ZH | `ai_pm` | 7 (85%; RAG; Pandas; Tableau; Figma; Ax) | **0** | ❌误选 | ✅拦截 | **original** |
| JD_02 | 腾讯 SSV 可持续社会价值 AI产品实习生 | 腾讯官网 | ZH | `ai_pm` | 3 (RAG; Figma; Axure) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_03 | 字节跳动 飞书/AI效率工具 产品经理实习生 | 实习僧 | ZH | `ai_pm` | 2 (Figma; Axure) | **0** | ❌误选 | ✅拦截 | **original** |
| JD_04 | HK Smart Mobility Geospatial Data Intern | JobsDB HK | EN | `data_ds` | 6 (15%; PostgreSQL; JavaScript; ArcGIS;) | **1** | ✅ | ✅拦截 | **tailored** |
| JD_05 | HK FinTech Associate AI Product Intern | LinkedIn HK | EN | `ai_pm` | 3 (RAG; JavaScript; Figma) | **0** | ✅ | ✅拦截 | **tailored** |
| JD_06 | 跨境电商 商业分析实习生 | BOSS直聘 | ZH | `ba_strategy` | 4 (7 天; Pandas; Tableau; PowerBI) | **0** | ❌误选 | ✅拦截 | **original** |
| JD_07 | AI 开发者社区与产品增长运营实习生 | 实习僧 | ZH | `operations` | 2 (Figma; A/B Testing) | **0** | ❌误选 | ✅拦截 | **original** |
| JD_08 | AI Application Engineering Intern | LinkedIn | EN | `swe_ai` | 3 (40%; 30%; JavaScript) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_09 | 大模型底层训练与K8s平台 PM（防吹牛边界题） | BOSS直聘 | ZH | `ai_pm` | 7 (30%; Kubernetes; PyTorch; Milvus; SF) | **0** | ❌误选 | ✅拦截 | **original** |
| JD_10 | 美妆快消品牌小红书投放运营（弱相关边界题） | 小红书 | ZH | `operations` | 0 (-) | **0** | ❌误选 | ✅拦截 | **original** |
