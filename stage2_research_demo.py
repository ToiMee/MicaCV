"""
MicaCV | 第 2 关演示脚本：三层公司与项目组情报尽调（L1 / L2 / L3）
用法：
  python -X utf8 stage2_research_demo.py
  python -X utf8 stage2_research_demo.py --interactive
  python -X utf8 stage2_research_demo.py --jd-file "你的JD.txt"
"""

import argparse
import csv
import json
from pathlib import Path
from src.research import run_company_research

ROOT_DIR = Path(__file__).resolve().parent
OUT_DIR = ROOT_DIR / "outputs"
TRACKER_CSV = ROOT_DIR / "tracker" / "applications.csv"

# 1 号实测样本：腾讯 IEG 前海湾 AI PM 实习急招 JD
SAMPLE_TENCENT_IEG_JD = """
岗位：腾讯 IEG AI 产品经理实习生（深圳·前海湾，急招继任）
1、定义AI产品方向：洞察用户场景中“AI能创造增量价值”的关键节点，完成AI产品的需求定义、方案设计和效果验证，推动从概念到上线的完整闭环；
2、驾驭AI技术边界：深入理解大模型（LLM/MLLM）、Agent架构、RAG、多模态等核心AI技术的能力与局限，能准确判断“什么该用AI做、什么不该用”，与技术团队高效对话；
3、设计AI交互体验：探索AI驱动的新型交互范式——对话式界面、生成式UI、主动式智能推荐、Agent多步推理等，持续打磨AI产品的用户体验，建立独特的AI产品体验指标（如准确率、幻觉率、用户信任度等）；
4、驱动AI产品增长：通过数据实验（A/B测试、用户行为分析、AI使用漏斗等）持续优化产品策略，追踪AI产品的留存、付费转化和用户满意度，用数据验证直觉；
5、追踪AI前沿：保持对AI行业动态的敏锐关注，及时将前沿进展转化为产品机会。
"""


def update_tracker_status(job_id: str, new_status: str, note: str = ""):
    """自动更新全流程投递漏斗表 tracker/applications.csv 的状态。"""
    if not TRACKER_CSV.exists():
        return
    rows = []
    with TRACKER_CSV.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            if row["job_id"] == job_id:
                row["status"] = new_status
                if note:
                    row["funnel_notes"] = note
            rows.append(row)
    with TRACKER_CSV.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="MicaCV Step 2: 三层公司与项目组情报尽调")
    parser.add_argument("--jd-file", type=str, default=None, help="自定义 JD 文本文件路径")
    parser.add_argument("--focus", type=str, default="", help="额外关注点（如：转正机会、团队氛围）")
    parser.add_argument("--interactive", action="store_true", help="开启人工计划确认节点 (HITL)")
    args = parser.parse_args()

    jd_text = Path(args.jd_file).read_text(encoding="utf-8") if args.jd_file else SAMPLE_TENCENT_IEG_JD
    print("🚀 正在运行 [MicaCV 第 2 关：三层情报尽调]（路由：gemini-lite 规划 + deepseek 综合）...\n")

    result = run_company_research(
        jd_text=jd_text,
        user_focus=args.focus,
        planner_provider="gemini-lite",
        synthesizer_provider="deepseek",
        interactive=args.interactive,
    )

    OUT_DIR.mkdir(exist_ok=True)
    out_file = OUT_DIR / "sample_001_intel.md"
    out_file.write_text(
        f"# MicaCV 三层情报简报（sample_001）\n\n"
        f"- **Routing Stats**: `{json.dumps(result['routing_stats'], ensure_ascii=False)}`\n"
        f"- **Audit**: `{json.dumps(result['audit'], ensure_ascii=False)}`\n\n---\n\n"
        f"{result['report_md']}\n",
        encoding="utf-8",
    )

    if not args.jd_file:
        update_tracker_status("sample_001", "已调研(待选经历)", "已完成L1/L2/L3三层情报尽调")

    print("📄 === 三层情报简报 ===")
    print(result["report_md"])
    print("\n📊 === 确定性校验 & 大小模型路由账单 ===")
    print("Audit        :", json.dumps(result["audit"], ensure_ascii=False))
    print("Total Cost   :", f"${result['routing_stats']['total_cost_usd']}")
    print("Total Latency:", f"{result['routing_stats']['total_latency_sec']}s")
    print(f"\n✅ 简报已保存至: {out_file}，并已自动更新漏斗表 tracker/applications.csv！")


if __name__ == "__main__":
    main()
