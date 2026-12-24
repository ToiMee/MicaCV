"""
MicaCV | 第 1 关演示脚本：旧简历一键拆解为本地原子经历卡片
用法：
  1. 跑脱敏示例简历（存入 vault/sample/）：
     python -X utf8 stage1_ingest_demo.py
  2. 跑你自己的真实简历（存入 vault/personal/，已被 .gitignore 隐私隔离，绝不会上传 GitHub）：
     python -X utf8 stage1_ingest_demo.py --file "你的简历路径.txt"
"""

import argparse
import json
from pathlib import Path
from src.ingest import load_resume_text, parse_resume_to_cards, save_cards_to_vault

ROOT_DIR = Path(__file__).resolve().parent

# 脱敏示例简历（含正常项目 + 1 条弱相关校园活动，用于后续演示防误选筛选）
SAMPLE_RESUME = """
【教育背景】
香港大学（HKU）｜地理空间数据科学硕士（MSc Geospatial Data Science）｜2025.09 - 2026.11
核心课程：空间数据分析、机器学习、数据库与 SQL、Python 地理建模。

【项目经历】
1. Mica Space｜长上下文 AI 对话分支浏览器插件（独立产品与开发）｜2025.10 - 2026.02
- 洞察用户在长对话追问时上下文污染与来回翻找痛点，设计并实现对话树状分支交互范式。
- 借助 AI 辅助编码完成 Chrome Extension 原型并开源至 GitHub，支持节点跳转与局部语境隔离。

2. 香港公共交通站点可达性与空间聚类分析（课程核心项目）｜2025.09 - 2025.12
- 使用 Python（GeoPandas、Scikit-learn）与 SQL 处理香港公开交通及 POI 数据集，完成 18 区站点覆盖盲区识别与可视化报告。

【校园经历】
学院迎新晚会宣传组成员｜2024.09 - 2024.10
- 协助制作海报和推送排版，收集 120 份活动满意度问卷并用 Excel 制作基础柱状图汇总。
"""


def main():
    parser = argparse.ArgumentParser(description="MicaCV Step 1: 旧简历拆解为本地原子经历卡片")
    parser.add_argument("--file", type=str, default=None, help="你的本地简历路径 (.txt / .md / .pdf)")
    parser.add_argument("--provider", type=str, default="deepseek", help="解析模型: deepseek | gemini-lite | gemini")
    args = parser.parse_args()

    if args.file:
        src_path = Path(args.file)
        resume_text = load_resume_text(src_path)
        target_vault = ROOT_DIR / "vault" / "personal"
        print(f"📄 正在解析你的私人简历: {src_path} -> 输出至隐私隔离目录 {target_vault}")
    else:
        resume_text = SAMPLE_RESUME
        target_vault = ROOT_DIR / "vault" / "sample"
        print(f"📄 正在解析脱敏示例简历 -> 输出至 {target_vault}")

    cards, stats = parse_resume_to_cards(resume_text, provider=args.provider)
    saved = save_cards_to_vault(cards, target_vault)

    print(f"\n✅ 成功拆解为 {len(saved)} 张本地原子经历卡片（Obsidian 兼容 Markdown）：")
    for path, card in zip(saved, cards):
        print(
            f"  - [{card.get('category')}] {card.get('title')} "
            f"| 技能: {card.get('verified_skills')} "
            f"| 原始指标: {card.get('verified_metrics')} -> {path.name}"
        )

    print("\n📊 === 第 1 关算力账单 ===")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print("\n💡 下一步提示：打开生成的 .md 卡片，试着给不想放进核心岗位的弱相关经历填上 `not_for: [\"AI产品经理\"]`！")


if __name__ == "__main__":
    main()
