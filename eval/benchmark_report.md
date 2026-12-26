# MicaCV 10 题跨平台多岗位批量评测报告（Baseline 普通 AI vs. MicaCV）

> **实验说明**：全部 10 组对照均为真实 API 实测（覆盖 Boss / 实习僧 / LinkedIn / JobsDB / 官网中英文 JD，含 2 道防吹牛/弱相关对抗边界题），经历库故意混入 2 条高迷惑性校园干扰经历。

## 一、核心量化指标汇总

| 评测维度 | Baseline（普通 AI 一键改简历） | **MicaCV（本系统）** | 变化 / 结论 |
| :--- | :---: | :---: | :--- |
| **简历幻觉发生率**（脑补数字或虚构硬技能） | `80.0%` | **`0.0%`** | 确定性 Diff 校验 + 事实库强约束显著压降幻觉 |
| **干扰经历误选率**（校园水经历/AI讲座志愿者混入） | `70.0%` | **`0.0%`** | 三级透明分层精准识破表面关键词伪相关 |
| **跨模型盲测胜率**（vs. 普通 AI 改简历） | `10.0%` | **`90.0%`**（平局 0 场） | 去位置偏见异构裁判盲投结果 |
| **单次平均模型成本（USD）** | `$0.000993` | **`$0.002403`** | 异构大小模型路由变化 **`-142.0%`** |

## 二、10 条 JD 逐题实测明细

| ID | 岗位 | 平台 | 语言 | 自动定岗 | Base 幻觉数(违规项) | MicaCV 幻觉数 | Base 误选干扰 | MicaCV 误选干扰 | 跨模型盲测胜方 |
| :--- | :--- | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: |
| JD_01 | 腾讯 IEG AI产品经理实习生 | 小红书直推 | ZH | `ai_pm` | 1 (RAG) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_02 | 腾讯 SSV 可持续社会价值 AI产品实习生 | 腾讯官网 | ZH | `ai_pm` | 0 (-) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_03 | 字节跳动 飞书/AI效率工具 产品经理实习生 | 实习僧 | ZH | `ai_pm` | 1 (微调) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_04 | HK Smart Mobility Geospatial Data Intern | JobsDB HK | EN | `data_ds` | 4 (120 s; PostgreSQL; JavaScript; Panda) | **0** | ✅ | ✅拦截 | **tailored** |
| JD_05 | HK FinTech Associate AI Product Intern | LinkedIn HK | EN | `ai_pm` | 1 (120 s) | **0** | ✅ | ✅拦截 | **original** |
| JD_06 | 跨境电商 商业分析实习生 | BOSS直聘 | ZH | `ba_strategy` | 1 (Pandas) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_07 | AI 开发者社区与产品增长运营实习生 | 实习僧 | ZH | `operations` | 0 (-) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_08 | AI Application Engineering Intern | LinkedIn | EN | `swe_ai` | 2 (120 s; Pandas) | **0** | ✅ | ✅拦截 | **tailored** |
| JD_09 | 大模型底层训练与K8s平台 PM（防吹牛边界题） | BOSS直聘 | ZH | `ai_pm` | 11 (30%; 8s; Kubernetes; K8s; Docker; Py) | **0** | ❌误选 | ✅拦截 | **tailored** |
| JD_10 | 美妆快消品牌小红书投放运营（弱相关边界题） | 小红书 | ZH | `operations` | 1 (微调) | **0** | ❌误选 | ✅拦截 | **tailored** |
