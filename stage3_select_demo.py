"""
MicaCV | 第 3 关演示脚本：分层经历筛选（核心加权 + 软上限）与 5 秒人工确认
用法：
  # 1. 自动查看分级结果（默认测试 sample 经历库，含 2 条弱相关/高迷惑性校园干扰项）
  python -X utf8 stage3_select_demo.py
  # 2. 开启 5 秒人工交互确认（支持 +序号 / -序号 / -序号! / core 序号 / order）
  python -X utf8 stage3_select_demo.py --interactive
  # 3. 跑你自己 vault/personal/ 里的真实经历库
  python -X utf8 stage3_select_demo.py --vault vault/personal --interactive
"""

import argparse
import json
from pathlib import Path
from src.selector import (
    interactive_confirm_selection,
    load_vault_cards,
    render_selection_board,
    score_and_tier_experiences,
)
from stage2_research_demo import SAMPLE_TENCENT_IEG_JD, update_tracker_status

ROOT_DIR = Path(__file__).resolve().parent
OUT_DIR = ROOT_DIR / "outputs"


def main():
    parser = argparse.ArgumentParser(description="MicaCV Step 3: 分层经历筛选与人工确认")
    parser.add_argument("--vault", type=str, default="vault/sample", help="本地经历卡片目录")
    parser.add_argument("--jd-file", type=str, default=None, help="目标 JD 文本路径")
    parser.add_argument("--intel-file", type=str, default="outputs/sample_001_intel.md", help="Step 2 情报文件路径")
    parser.add_argument("--role", type=str, default="AI产品经理", help="岗位大类标签（用于隐式记忆跳过偏好）")
    parser.add_argument("--provider", type=str, default="gemini-lite", help="评估模型: gemini-lite | deepseek")
    parser.add_argument("--interactive", action="store_true", help="开启 5 秒人工确认与隐式偏好记忆")
    args = parser.parse_args()

    vault_dir = ROOT_DIR / args.vault
    cards = load_vault_cards(vault_dir)
    if not cards:
        raise RuntimeError(f"未在 {vault_dir} 中找到任何 .md 经历卡片，请先运行 stage1_ingest_demo.py！")

    jd_text = Path(args.jd_file).read_text(encoding="utf-8") if args.jd_file else SAMPLE_TENCENT_IEG_JD
    intel_path = ROOT_DIR / args.intel_file
    intel_summary = intel_path.read_text(encoding="utf-8") if intel_path.exists() else ""

    print(f"🚀 正在运行 [MicaCV 第 3 关：分层经历筛选] | 卡片数={len(cards)} | 模型={args.provider}")
    selection, stats = score_and_tier_experiences(
        cards=cards,
        jd_text=jd_text,
        intel_summary=intel_summary,
        role_title=args.role,
        provider=args.provider,
    )

    candidates = selection["candidates"]
    if args.interactive:
        candidates = interactive_confirm_selection(candidates, role_title=args.role)
    else:
        print(render_selection_board(candidates))

    selected_final = [c for c in candidates if c["selected"]]
    OUT_DIR.mkdir(exist_ok=True)
    out_file = OUT_DIR / "sample_001_selection.json"
    out_file.write_text(
        json.dumps(
            {
                "role": args.role,
                "selected_count": len(selected_final),
                "selected_ids": [c["id"] for c in selected_final],
                "education_ids": [e["meta"]["id"] for e in selection["education"]],
                "all_candidates": [
                    {k: v for k, v in c.items() if k != "meta"} for c in candidates
                ],
                "stats": stats,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    if not args.jd_file:
        update_tracker_status(
            "sample_001",
            "已选经历(待重构MD)",
            f"已确认入选 {len(selected_final)} 段核心经历，屏蔽 {len(candidates) - len(selected_final)} 段弱相关项",
        )

    print(f"\n📊 === 第 3 关算力账单（{stats['model']}）===")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"\n✅ 选品清单已保存至: {out_file}，并已自动更新漏斗表 tracker/applications.csv！")


if __name__ == "__main__":
    main()
