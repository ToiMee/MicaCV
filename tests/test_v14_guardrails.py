"""
MicaCV V1.4 确定性回归测试套件（0 LLM 成本，覆盖全部 P0/P1/P2 Bug 与架构修复）：
  1. P0 #1: 自动修复返回空/截断正文绝不判通过，也绝不覆盖原正文
  2. P0 #2: 跨卡片挪用真实数字（把 A 项目数字写进 B 项目）必须被拦截
  3. P1 #3: 本次临时补充（未入库）在导出复检中不误报幻觉
  4. P1 #4: 正式实习被判为 skip 时绝不自动勾选
  5. P1 #5: 格式正确且含年份但未命中真实检索结果的虚构 URL 必须被拦截
  6. P2 #6: 自动修复轮次的 prompt_tokens / completion_tokens / total_tokens / latency_sec 准确累计
  7. Arch #1: 事实库与兴趣栏均无依据时，拦截 AI 擅自编造“对 XX 行业有真实兴趣”
  8. Arch #2: 生成前 0 成本硬门槛预检（届别 / 学历 / 最短实习时长）
  9. Arch #3: 裁判发生容灾回退至同源厂商时，显式标记 is_true_cross_vendor=False
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import evaluator, selector, tailor
from src.interviewer import check_jd_eligibility
from src.research import verify_intel_citations


SAMPLE_CARD_A = {
    "meta": {
        "id": "exp_a_bilibili",
        "title": "B 站个人内容运营",
        "category": "practice",
        "verified_skills": ["剪映"],
        "verified_metrics": ["62 万播放", "4.8 万点赞"],
    },
    "body": "- 独立运营 B 站视频账号，单条原创视频获 62 万播放、4.8 万点赞。",
}

SAMPLE_CARD_B = {
    "meta": {
        "id": "exp_b_tiktok",
        "title": "TikTok Shop 跨境电商运营",
        "category": "practice",
        "verified_skills": ["Tabcut"],
        "verified_metrics": ["58 单", "2,100 美元"],
    },
    "body": "- 2 个月成交 58 单、GMV 达 2,100 美元，跟进 2 名合作达人。",
}


def test_p0_empty_and_truncated_resume_rejected():
    res_empty = tailor.verify_anti_hallucination("", [SAMPLE_CARD_A])
    assert not res_empty["zero_hallucination_pass"]
    assert res_empty["empty_or_truncated"] is True

    valid_body = (
        "## 个人简介\n\n具备内容运营与跨境电商实践经验。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元，并虚构了 99% 转化率与 Kubernetes 运维经验。"
    )
    bad_guard = tailor.verify_anti_hallucination(valid_body, [SAMPLE_CARD_B])
    assert not bad_guard["zero_hallucination_pass"]

    with patch("src.tailor.call_llm", return_value={
        "text": "", "prompt_tokens": 100, "completion_tokens": 0, "total_tokens": 100,
        "latency_sec": 0.5, "cost_usd": 0.0001, "provider": "deepseek", "model": "deepseek-chat", "fallback_used": False,
    }):
        repaired, guard, rstats = tailor._auto_repair_hard_hallucinations(
            valid_body, bad_guard, [SAMPLE_CARD_B], max_rounds=1
        )
    assert repaired == valid_body, "Empty repair output must NOT overwrite original resume!"
    assert not guard["zero_hallucination_pass"]
    assert len(rstats) == 1
    print("PASS: P0 #1 empty/truncated repair guard")


def test_p0_cross_card_number_swap_caught():
    swapped_md = (
        "## 个人简介\n\n具备内容与电商实践经验，熟悉数据分析与内容运营流程，能够推动项目从零落地执行。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 独立剪辑视频获 62 万播放，2 个月成交 58 单、GMV 达 2,100 美元。\n\n"
        "**B 站个人内容运营** [溯源: exp_a_bilibili]\n\n"
        "- 独立运营视频账号并持续迭代标题，单条原创视频获 4.8 万点赞。"
    )
    audit = tailor.verify_anti_hallucination(swapped_md, [SAMPLE_CARD_A, SAMPLE_CARD_B])
    assert not audit["zero_hallucination_pass"], f"Expected cross-card swap caught, got {audit}"
    assert any("62 万" in x and "跨经历错位" in x for x in audit["hallucinated_numbers"]), audit

    honest_md = (
        "## 个人简介\n\n具备内容与电商实践经验，单条视频 62 万播放且跨境成交 58 单，能够推动项目从零落地执行。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元，跟进 2 名合作达人。\n\n"
        "**B 站个人内容运营** [溯源: exp_a_bilibili]\n\n"
        "- 独立运营视频账号并持续迭代标题，单条原创视频获 62 万播放、4.8 万点赞。"
    )
    audit_ok = tailor.verify_anti_hallucination(honest_md, [SAMPLE_CARD_A, SAMPLE_CARD_B])
    assert audit_ok["zero_hallucination_pass"], f"Honest resume falsely flagged: {audit_ok}"
    print("PASS: P0 #2 cross-card metric attribution guard")


def test_p1_ephemeral_gap_notes_not_false_positive():
    ephemeral_card = {
        "meta": {
            "id": "ephemeral_gap_note",
            "title": "本次投递临时补充事实",
            "category": "domain_profile",
            "verified_skills": [],
            "verified_metrics": ["5 人", "3 次"],
        },
        "body": "- 独立组织 5 人小组落地 3 次线下活动。",
    }
    md = (
        "## 个人简介\n\n具备跨境电商实践与线下组织经验，善于在业务场景中快速落地执行并持续复盘优化。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元；并曾独立组织 5 人小组落地 3 次线下活动。"
    )
    audit = tailor.verify_anti_hallucination(md, [SAMPLE_CARD_B, ephemeral_card])
    assert audit["zero_hallucination_pass"], f"Ephemeral fact falsely flagged: {audit}"
    print("PASS: P1 #3 ephemeral gap notes preserved")


def test_p1_skip_internship_not_auto_selected():
    fake_cards = [
        {"file_path": "a.md", "body": "a", "meta": {"id": "int_good", "title": "相关实习", "category": "internship", "org": "X", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "b.md", "body": "b", "meta": {"id": "int_skip", "title": "完全无关实习", "category": "internship", "org": "Y", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
    ]
    mock_json = '[{"id":"int_good","tier":"borderline","relevance_score":6,"action_match_score":6,"suggested_order_reason":"可迁移"},{"id":"int_skip","tier":"skip","relevance_score":1,"action_match_score":1,"suggested_order_reason":"完全无关"}]'
    with patch("src.selector.call_llm", return_value={"text": mock_json, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "AI 产品经理 JD", provider="gemini-lite")
    by_id = {c["id"]: c for c in out["candidates"]}
    assert by_id["int_good"]["selected"] is True
    assert by_id["int_skip"]["selected"] is False, "Skip-tier internship must NOT be auto-selected!"
    print("PASS: P1 #4 skip-tier internship not auto-selected")


def test_p1_fabricated_url_blocked_in_research():
    allowed = {"https://www.artron.com.cn/news/2026/real"}
    report = (
        "### 一、L1 公司使命\n"
        "- 雅昌 2026 年营收增长 30%（来源: https://www.fake-news-example.com/2026/artron, 2026）。\n"
        "- 雅昌 2026 年发布 5 款数字艺术新服务（来源: https://www.artron.com.cn/news/2026/real, 2026）。\n"
    )
    res = verify_intel_citations(report, allowed_urls=allowed)
    assert res["total_factual_claims"] == 2
    assert res["verified_claims"] == 1
    assert "https://www.fake-news-example.com/2026/artron" in res["fabricated_urls"]
    assert "链接未命中真实检索结果" in res["checked_report"]
    print("PASS: P1 #5 fabricated URL rejected against search allowlist")


def test_p2_merge_llm_stats_accurate():
    base = {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500, "latency_sec": 3.2, "cost_usd": 0.001}
    extra = [
        {"prompt_tokens": 400, "completion_tokens": 200, "total_tokens": 600, "latency_sec": 1.3, "cost_usd": 0.0004},
        {"prompt_tokens": 300, "completion_tokens": 150, "total_tokens": 450, "latency_sec": 1.1, "cost_usd": 0.0003},
    ]
    merged = tailor._merge_llm_stats(base, extra)
    assert merged["prompt_tokens"] == 1700
    assert merged["completion_tokens"] == 850
    assert merged["total_tokens"] == 2550
    assert merged["latency_sec"] == 5.6
    assert merged["cost_usd"] == 0.0017
    assert merged["repair_rounds"] == 2
    print("PASS: P2 #6 repair token and latency stats accumulated")


def test_arch1_ungrounded_interest_fabrication_caught():
    fake_interest_md = (
        "## 个人简介\n\n"
        "具备跨境电商实操经验（58 单 / 2,100 美元 GMV），对文化艺术数字化有真实兴趣，善于数据分析与业务落地执行。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元，跟进 2 名合作达人。"
    )
    audit = tailor.verify_anti_hallucination(fake_interest_md, [SAMPLE_CARD_B])
    assert not audit["zero_hallucination_pass"], f"Ungrounded interest should be caught: {audit}"
    assert any("对文化艺术数字化有真实兴趣" in c for c in audit["hallucinated_claims"]), audit
    print("PASS: Arch #1 ungrounded industry interest caught")


def test_arch2_preflight_eligibility_check():
    edu_cards = [{"meta": {"title": "香港大学 硕士", "period": "2025.09–2026.11"}, "body": "MSc 2025.09-2026.11"}]
    jd = "雅昌文化科技实习生：面向2027届在读硕士及以上，需连续实习6个月以上。"
    warns = check_jd_eligibility(jd, edu_cards, user_profile={"duration": "3个月"})
    w_types = {w["type"] for w in warns}
    assert "graduation_cohort" in w_types, warns
    assert "duration" in w_types, warns
    print("PASS: Arch #2 pre-flight eligibility warnings")


def test_arch3_cross_vendor_fallback_honestly_flagged():
    mock_ab_resp = {
        "text": '{"winner":"A","scores_A":{"relevance":8,"impact_clarity":8,"anti_fluff":8},"scores_B":{"relevance":6,"impact_clarity":6,"anti_fluff":6},"decisive_reason":"test"}',
        "provider": "deepseek",
        "model": "deepseek-chat",
        "fallback_used": True,
        "cost_usd": 0.0005,
        "latency_sec": 1.0,
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
    }
    with patch("src.evaluator.call_llm", return_value=mock_ab_resp):
        res = evaluator.pairwise_ab_eval("orig", "tail", "jd", judge_provider="gemini", generator_provider="deepseek")
    assert res["judge_fallback_used"] is True
    assert res["actual_judge_provider"] == "deepseek"
    assert res["is_true_cross_vendor"] is False, "Fallback to same vendor must set is_true_cross_vendor=False!"
    print("PASS: Arch #3 same-vendor judge fallback honestly flagged")


def test_v141_h3_heading_and_mismatched_source_tag_caught():
    h3_swapped_md = (
        "## 个人简介\n\n具备产品与空间数据分析经验，能够独立发现业务问题并落地可验证工具。\n\n"
        "## 项目与实践经历\n\n"
        "### TikTok Shop 跨境电商运营 | 2025.03–2025.06 [溯源: exp_a_bilibili]\n\n"
        "- 独立剪辑视频获 62 万播放，2 个月成交 58 单、GMV 达 2,100 美元。"
    )
    audit = tailor.verify_anti_hallucination(h3_swapped_md, [SAMPLE_CARD_A, SAMPLE_CARD_B])
    assert not audit["zero_hallucination_pass"], f"H3 + wrong tag bypass failed: {audit}"
    assert any("62 万" in x for x in audit["hallucinated_numbers"]), audit
    assert any("溯源标签错贴" in c for c in audit["hallucinated_claims"]), audit
    print("PASS: V1.4.1 #1 H3 heading & mismatched [溯源] tag caught")


def test_v141_ephemeral_skill_in_v1_tailor_not_false_positive():
    ephemeral_card = {
        "meta": {
            "id": "ephemeral_gap_note",
            "title": "本次投递临时补充事实",
            "category": "domain_profile",
            "verified_skills": [],
            "verified_metrics": ["7 天"],
        },
        "body": "- 完成 7 天的 Figma 原型测试并产出交互稿。",
    }
    mock_resume = (
        "## 个人简介\n\n具备跨境电商实践与原型测试经验，善于从用户反馈中迭代方案并推动项目落地。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元，并完成 7 天的 Figma 原型测试。\n\n"
        "## 技能\n\n- Tabcut、Figma"
    )
    with patch("src.tailor.call_llm", return_value={
        "text": mock_resume, "prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 200,
        "latency_sec": 1.0, "cost_usd": 0.0002, "provider": "deepseek", "model": "deepseek-chat", "fallback_used": False,
    }):
        out = tailor.tailor_resume_md(
            selected_cards=[SAMPLE_CARD_B, ephemeral_card],
            education_cards=[],
            jd_text="产品实习生",
            all_vault_cards=[SAMPLE_CARD_A, SAMPLE_CARD_B],
        )
    assert out["anti_hallucination_audit"]["zero_hallucination_pass"], out["anti_hallucination_audit"]
    assert "Figma" not in out["anti_hallucination_audit"]["hallucinated_skills"]
    print("PASS: V1.4.1 #2 ephemeral skill (Figma) preserved in V1 whitelist")


def test_v141_mixed_valid_and_fake_url_same_line_blocked():
    allowed = {"https://www.artron.com.cn/news/2026/real"}
    report = (
        "### 一、L1 公司使命\n"
        "- 雅昌 2026 年发布 5 款新服务（来源: https://www.artron.com.cn/news/2026/real ；"
        "https://www.fake-artron-2026.com/fake , 2026）。\n"
    )
    res = verify_intel_citations(report, allowed_urls=allowed)
    assert res["verified_claims"] == 0, res
    assert res["verifiability_rate_pct"] == 0.0, res
    assert "https://www.fake-artron-2026.com/fake" in res["fabricated_urls"]
    print("PASS: V1.4.1 #3 mixed valid+fake URLs on same line blocked")


def test_v141_soft_preferences_not_flagged_as_hard_eligibility_blocks():
    edu_cards = [{"meta": {"title": "香港大学 硕士", "period": "2025.09–2026.11"}, "body": "MSc 2025.09-2026.11"}]
    jd_soft = "文化科技实习生：2027届优先，毕业年份不限；本科或博士在读均可。"
    warns = check_jd_eligibility(jd_soft, edu_cards)
    assert warns == [], f"Soft preference/optional degree falsely triggered warning: {warns}"
    print("PASS: V1.4.1 #4 soft preferences and optional degrees not falsely flagged")


def test_v142_mixed_right_and_wrong_source_tags_caught():
    md = (
        "## 个人简介\n\n具备跨境电商实践经验，能够围绕真实业务指标完成选品优化与落地推进。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok, exp_a_bilibili]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元，单条视频获 62 万播放。"
    )
    audit = tailor.verify_anti_hallucination(md, [SAMPLE_CARD_A, SAMPLE_CARD_B])
    assert not audit["zero_hallucination_pass"], f"Mixed right+wrong tag must be caught: {audit}"
    assert any("62 万" in x for x in audit["hallucinated_numbers"]), audit
    assert any("溯源标签错贴" in c for c in audit["hallucinated_claims"]), audit
    print("PASS: V1.4.2 #1 mixed right+wrong [溯源] tags caught")


def test_v142_cohort_range_2025_to_2027_accepts_2026():
    edu_cards = [{"meta": {"title": "香港大学 硕士", "period": "2025.09–2026.11"}, "body": "MSc 2025.09-2026.11"}]
    jd_range = "文化科技实习生：2025届–2027届均可申请。"
    warns = check_jd_eligibility(jd_range, edu_cards)
    assert warns == [], f"2025-2027 range should accept 2026 cohort: {warns}"
    print("PASS: V1.4.2 #2 cohort range 2025-2027 accepts 2026")


def test_v142_relative_redirect_urls_filtered_and_unwrapped():
    from src.research import _resolve_clean_search_url
    assert _resolve_clean_search_url("/go/v1/abc?x=1") == ""
    assert _resolve_clean_search_url("https://duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.artron.com.cn%2Fnews") == "https://www.artron.com.cn/news"
    assert _resolve_clean_search_url("https://www.artron.com.cn/job") == "https://www.artron.com.cn/job"
    print("PASS: V1.4.2 #3 relative redirect URLs filtered & wrapped URLs unwrapped")


def test_v15_missing_selected_card_caught_and_repaired():
    # 模拟模型选中了 TikTok Shop，却只在技能栏提了 Tabcut，正文静默漏写了整段 TikTok 经历
    dropped_md = (
        "## 个人简介\n\n具备内容运营与数据分析经验，能够从用户反馈中优化内容与产品体验。\n\n"
        "## 项目与实践经历\n\n"
        "**B 站个人内容运营** [溯源: exp_a_bilibili]\n\n"
        "- 独立运营 B 站视频账号，单条原创视频获 62 万播放、4.8 万点赞。\n\n"
        "## 技能\n\n- 剪映、Tabcut"
    )
    missing = tailor._find_missing_selected_cards(dropped_md, [SAMPLE_CARD_A, SAMPLE_CARD_B])
    assert [c["meta"]["id"] for c in missing] == ["exp_b_tiktok"], missing

    # 模拟模型只在「个人简介」顺嘴提了一句 TikTok Shop，却在「项目与实践经历」里漏写了整段 TikTok 经历
    profile_only_md = (
        "## 个人简介\n\n具备内容运营与 TikTok Shop 跨境电商实操经验，熟悉数据分析与运营迭代。\n\n"
        "## 项目与实践经历\n\n"
        "**B 站个人内容运营** [溯源: exp_a_bilibili]\n\n"
        "- 独立运营 B 站视频账号，单条原创视频获 62 万播放、4.8 万点赞。\n\n"
        "## 技能\n\n- 剪映、Tabcut"
    )
    missing_from_exp = tailor._find_missing_selected_cards(profile_only_md, [SAMPLE_CARD_A, SAMPLE_CARD_B])
    assert [c["meta"]["id"] for c in missing_from_exp] == ["exp_b_tiktok"], (
        f"Mentioning TikTok only in Profile must still flag missing experience entry: {missing_from_exp}"
    )

    repaired_md = (
        "## 个人简介\n\n具备内容运营与跨境电商实操经验，能够从用户与交易数据中优化方案。\n\n"
        "## 项目与实践经历\n\n"
        "**B 站个人内容运营** [溯源: exp_a_bilibili]\n\n"
        "- 独立运营 B 站视频账号，单条原创视频获 62 万播放、4.8 万点赞。\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元，跟进 2 名合作达人。\n\n"
        "## 技能\n\n- 剪映、Tabcut"
    )
    with patch("src.tailor.call_llm", return_value={
        "text": repaired_md, "prompt_tokens": 120, "completion_tokens": 120, "total_tokens": 240,
        "latency_sec": 1.1, "cost_usd": 0.0002, "provider": "deepseek", "model": "deepseek-chat", "fallback_used": False,
    }):
        out_body, out_guard, rstats = tailor._auto_repair_hard_hallucinations(
            dropped_md,
            tailor.verify_anti_hallucination(dropped_md, [SAMPLE_CARD_A, SAMPLE_CARD_B]),
            [SAMPLE_CARD_A, SAMPLE_CARD_B],
            required_selected_cards=[SAMPLE_CARD_A, SAMPLE_CARD_B],
        )
    assert len(rstats) == 1
    assert out_guard["missing_selected_cards"] == []
    assert out_guard["zero_hallucination_pass"] is True
    assert "TikTok Shop" in out_body
    print("PASS: V1.5 #1 silently dropped selected card caught & auto-repaired")


def test_v16_dynamic_selection_and_evidence_matrix():
    fake_cards = [
        {"file_path": "b.md", "body": "B站62万播放", "meta": {"id": "exp_bili", "title": "B站内容运营", "category": "practice", "org": "个人", "role": "运营", "is_core": True, "not_for": [], "verified_skills": [], "verified_metrics": ["62万播放"]}},
        {"file_path": "x.md", "body": "小红书涨粉1200", "meta": {"id": "exp_xhs", "title": "小红书内容运营", "category": "practice", "org": "个人", "role": "运营", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": ["1200粉丝"]}},
        {"file_path": "t.md", "body": "TikTok 58单", "meta": {"id": "exp_tk", "title": "TikTok Shop运营", "category": "practice", "org": "个人", "role": "运营", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": ["58单"]}},
        {"file_path": "i1.md", "body": "龙门实习", "meta": {"id": "exp_int1", "title": "龙门石窟实习", "category": "internship", "org": "龙门", "role": "助理", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "i2.md", "body": "洛阳考古实习", "meta": {"id": "exp_int2", "title": "洛阳考古实习", "category": "internship", "org": "洛阳", "role": "GIS", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "p1.md", "body": "MicaCV", "meta": {"id": "exp_p1", "title": "MicaCV Agent", "category": "project", "org": "个人", "role": "开发者", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "p2.md", "body": "香港住房", "meta": {"id": "exp_p2", "title": "香港住房预测", "category": "project", "org": "HKU", "role": "成员", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
    ]
    mock_obj = (
        '{"jd_core_requirements":["爆款内容选题与涨粉","短视频剪辑与平台算法复盘","跨团队执行与活动落地"],'
        '"evaluations":['
        '{"id":"exp_bili","tier":"strong","relevance_score":10,"action_match_score":10,"matched_requirements":["爆款内容选题与涨粉"],"must_include_evidence":"单条视频62万播放","suggested_order_reason":"核心内容爆款证据"},'
        '{"id":"exp_xhs","tier":"strong","relevance_score":9,"action_match_score":9,"matched_requirements":["爆款内容选题与涨粉"],"must_include_evidence":"3个月涨粉1200","suggested_order_reason":"图文运营增长证据"},'
        '{"id":"exp_tk","tier":"strong","relevance_score":8,"action_match_score":8,"matched_requirements":["短视频剪辑与平台算法复盘"],"must_include_evidence":"短视频带货成交58单","suggested_order_reason":"商业转化闭环"},'
        '{"id":"exp_int1","tier":"borderline","relevance_score":5,"action_match_score":6,"matched_requirements":["跨团队执行与活动落地"],"must_include_evidence":"跨部门协作执行巡查","suggested_order_reason":"职场执行靠谱度迁移"},'
        '{"id":"exp_int2","tier":"borderline","relevance_score":3,"action_match_score":4,"matched_requirements":[],"must_include_evidence":"","suggested_order_reason":"GIS建库相关度较低"},'
        '{"id":"exp_p1","tier":"borderline","relevance_score":5,"action_match_score":5,"matched_requirements":[],"must_include_evidence":"","suggested_order_reason":"偏AI工程"},'
        '{"id":"exp_p2","tier":"borderline","relevance_score":4,"action_match_score":4,"matched_requirements":[],"must_include_evidence":"","suggested_order_reason":"偏学术建模"}'
        ']}'
    )
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "自媒体内容运营实习生 JD", provider="gemini-lite")

    selected = [c for c in out["candidates"] if c["selected"]]
    sel_ids = {c["id"] for c in selected}
    assert len(selected) == 4, f"Expected dynamic 4 cards (not forced 6!), got {len(selected)}: {sel_ids}"
    assert sel_ids == {"exp_bili", "exp_xhs", "exp_tk", "exp_int1"}, sel_ids
    assert len(out["jd_core_requirements"]) == 3
    by_id = {c["id"]: c for c in selected}
    assert by_id["exp_bili"]["depth_budget"] == "deep"
    assert by_id["exp_xhs"]["depth_budget"] == "deep"
    assert by_id["exp_tk"]["depth_budget"] == "deep"
    assert by_id["exp_int1"]["depth_budget"] == "concise"

    ev_block = tailor._format_evidence_matrix_block(out["jd_core_requirements"], out["evidence_matrix"])
    assert "爆款内容选题与涨粉" in ev_block
    assert "单条视频62万播放" in ev_block
    assert "重点写透" in ev_block
    print("PASS: V1.6 #1 & #2 dynamic 3-5 selection, depth budget & JD evidence matrix")


def test_v16_simulation_to_actual_distortion_caught():
    sim_card = {
        "meta": {
            "id": "exp_sim_housing",
            "title": "香港住房压力与社区服务缺口研究",
            "category": "project",
            "verified_skills": ["Python"],
            "verified_metrics": ["40 个街区", "25.1 万居民", "3 处"],
        },
        "body": "- 模拟新增 3 处社区服务中心可覆盖 40 个街区、约 25.1 万居民。",
    }
    distorted_md = (
        "## 个人简介\n\n具备空间数据分析与方案设计能力，能够从数据中识别服务缺口并输出决策工具。\n\n"
        "## 项目与实践经历\n\n"
        "**香港住房压力与社区服务缺口研究** | 2026.10–2026.12 [溯源: exp_sim_housing]\n\n"
        "- 新增 3 处社区服务中心，实际覆盖 40 个街区、约 25.1 万居民。"
    )
    audit_bad = tailor.verify_anti_hallucination(distorted_md, [sim_card])
    assert not audit_bad["zero_hallucination_pass"], f"Simulation-as-actual should be caught: {audit_bad}"
    assert any("语义失真" in c for c in audit_bad["hallucinated_claims"]), audit_bad

    honest_md = (
        "## 个人简介\n\n具备空间数据分析与方案设计能力，能够从数据中识别服务缺口并输出决策工具。\n\n"
        "## 项目与实践经历\n\n"
        "**香港住房压力与社区服务缺口研究** | 2026.10–2026.12 [溯源: exp_sim_housing]\n\n"
        "- 模拟新增 3 处社区服务中心可覆盖 40 个街区、约 25.1 万居民。"
    )
    audit_ok = tailor.verify_anti_hallucination(honest_md, [sim_card])
    assert audit_ok["zero_hallucination_pass"], f"Honest simulation phrasing falsely flagged: {audit_ok}"
    print("PASS: V1.6 #3a simulation-to-actual distortion caught")


def test_v16_ownership_escalation_caught():
    collab_card = {
        "meta": {
            "id": "exp_collab_shop",
            "title": "TikTok Shop 跨境电商运营",
            "category": "practice",
            "verified_skills": ["Tabcut"],
            "verified_metrics": ["58 单", "2,100 美元"],
        },
        "body": "- 在他人带领下参与跨境店铺日常运营，2 个月成交 58 单、GMV 达 2,100 美元；独立剪辑商品展示短视频。",
    }
    escalated_md = (
        "## 个人简介\n\n具备跨境电商实践经验与数据分析能力，善于发现业务问题并快速验证优化。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_collab_shop]\n\n"
        "- 独立运营跨境店铺，2 个月成交 58 单、GMV 达 2,100 美元。"
    )
    audit_bad = tailor.verify_anti_hallucination(escalated_md, [collab_card])
    assert not audit_bad["zero_hallucination_pass"], f"Ownership escalation should be caught: {audit_bad}"
    assert any("职责夸大" in c for c in audit_bad["hallucinated_claims"]), audit_bad

    accurate_md = (
        "## 个人简介\n\n具备跨境电商实践经验与数据分析能力，善于发现业务问题并快速验证优化。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_collab_shop]\n\n"
        "- 参与跨境店铺日常运营，2 个月成交 58 单、GMV 达 2,100 美元，并独立剪辑商品展示短视频。\n\n"
        "**B 站个人内容运营** [溯源: exp_a_bilibili]\n\n"
        "- 独立运营 B 站视频账号，单条原创视频获 62 万播放、4.8 万点赞。"
    )
    audit_ok = tailor.verify_anti_hallucination(accurate_md, [collab_card, SAMPLE_CARD_A])
    assert audit_ok["zero_hallucination_pass"], f"Accurate ownership falsely flagged: {audit_ok}"
    print("PASS: V1.6 #3b ownership escalation caught without false positives on solo cards")


def test_v20_exemplar_library_covers_all_roles_bilingually():
    from src.exemplars import ROLE_EXEMPLARS, get_role_exemplars
    from src.rubrics import ROLE_RUBRICS

    for rk in ROLE_RUBRICS:
        assert rk in ROLE_EXEMPLARS, f"Missing role exemplar bucket: {rk}"
        zh_ex = get_role_exemplars(rk, "ZH")
        en_ex = get_role_exemplars(rk, "EN")
        assert len(zh_ex) >= 1 and len(en_ex) >= 1, (rk, len(zh_ex), len(en_ex))
        for item in zh_ex + en_ex:
            for field in ("tag", "source", "before", "after", "why_better"):
                assert str(item.get(field, "")).strip(), f"Empty {field} in {rk}"
    print("PASS: V2.0 #1 exemplar library covers all 7 roles bilingually")


def test_v20_exemplars_zero_contamination_no_foreign_numbers_or_skills():
    import re
    from src.exemplars import ROLE_EXEMPLARS

    for rk, lang_map in ROLE_EXEMPLARS.items():
        for lang, items in lang_map.items():
            for item in items:
                sample_text = f"{item['before']}\n{item['after']}"
                nums = tailor.METRIC_NUM_PATTERN.findall(sample_text)
                assert nums == [], f"Exemplar {rk}/{lang}/{item['tag']} contains concrete metric {nums} (contamination risk!)"
                low = sample_text.lower()
                for sk in tailor.HARD_SKILL_LEXICON:
                    sk_low = sk.lower()
                    if re.fullmatch(r"[a-zA-Z0-9\+\-\.\/# ]+", sk):
                        hit = bool(re.search(rf"(?<![a-zA-Z0-9]){re.escape(sk_low)}(?![a-zA-Z0-9])", low))
                    else:
                        hit = sk_low in low
                    assert not hit, f"Exemplar {rk}/{lang}/{item['tag']} leaks hard skill '{sk}'"
    print("PASS: V2.0 #2 zero-contamination audit (0 concrete metrics & 0 hard skills in all exemplars)")


def test_v20_rubric_guidance_injects_role_exemplars():
    from src.rubrics import build_rubric_guidance

    # V2.1 尊重消融实验结论：默认关闭微案例库，显式开启 include_exemplars=True 才注入
    zh_default = build_rubric_guidance(role_key="ba_strategy", language="ZH")
    assert "V2.0 权威简历微案例库" not in zh_default

    zh_guide = build_rubric_guidance(role_key="ba_strategy", language="ZH", include_exemplars=True)
    assert "V2.0 权威简历微案例库" in zh_guide
    assert "HKU SAAS" in zh_guide
    assert "普通写法（避免）" in zh_guide and "高分骨架（学习）" in zh_guide

    en_guide = build_rubric_guidance(role_key="ai_pm", language="EN", include_exemplars=True)
    assert "IGotAnOffer AI PM" in en_guide
    assert "Google XYZ" in en_guide
    print("PASS: V2.0/V2.1 rubric guidance defaults exemplars OFF and injects ZH/EN exemplars on opt-in")


def test_v20_ungrounded_method_buzzword_caught():
    buzz_md = (
        "## 个人简介\n\n"
        "具备跨境电商运营与漏斗拆解经验，2 个月成交 58 单，善于从数据中定位业务优化点。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营** | 2025.03–2025.06 [溯源: exp_b_tiktok]\n\n"
        "- 2 个月成交 58 单、GMV 达 2,100 美元，跟进 2 名合作达人。"
    )
    audit_bad = tailor.verify_anti_hallucination(buzz_md, [SAMPLE_CARD_B])
    assert not audit_bad["zero_hallucination_pass"], audit_bad
    assert any("漏斗拆解" in c for c in audit_bad["hallucinated_claims"]), audit_bad

    grounded_card = {
        "meta": dict(SAMPLE_CARD_B["meta"]),
        "body": SAMPLE_CARD_B["body"] + " 完成商品详情页到下单的漏斗拆解。",
    }
    audit_ok = tailor.verify_anti_hallucination(buzz_md, [grounded_card])
    assert audit_ok["zero_hallucination_pass"], audit_ok
    print("PASS: V2.0 #4 ungrounded JD methodology buzzword caught (and grounded passes)")


def test_v201_third_strong_internship_selected():
    fake_cards = [
        {"file_path": "i1.md", "body": "龙门", "meta": {"id": "int1", "title": "龙门实习", "category": "internship", "org": "A", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "i2.md", "body": "考古院", "meta": {"id": "int2", "title": "考古院实习", "category": "internship", "org": "B", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "i3.md", "body": "博物馆3场研学", "meta": {"id": "int3", "title": "考古博物馆实习", "category": "internship", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "p1.md", "body": "小红书", "meta": {"id": "p1", "title": "小红书内容", "category": "practice", "org": "个人", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
    ]
    mock_obj = (
        '{"jd_core_requirements":["文博实践","公众研学","科普内容"],'
        '"evaluations":['
        '{"id":"int1","tier":"strong","relevance_score":10,"action_match_score":9,"matched_requirements":["文博实践"],"must_include_evidence":"龙门监测","suggested_order_reason":"强相关"},'
        '{"id":"int2","tier":"strong","relevance_score":9,"action_match_score":9,"matched_requirements":["文博实践"],"must_include_evidence":"考古GIS","suggested_order_reason":"强相关"},'
        '{"id":"int3","tier":"strong","relevance_score":8,"action_match_score":8,"matched_requirements":["公众研学"],"must_include_evidence":"3场研学","suggested_order_reason":"直接对应公众研学"},'
        '{"id":"p1","tier":"strong","relevance_score":8,"action_match_score":8,"matched_requirements":["科普内容"],"must_include_evidence":"历史科普","suggested_order_reason":"强相关"}'
        ']}'
    )
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "文博数字化与公众研学策划", provider="gemini-lite")
    sel_ids = {c["id"] for c in out["candidates"] if c["selected"]}
    assert "int3" in sel_ids, f"3rd strong internship must NOT be dropped! Got {sel_ids}"
    print("PASS: V2.0.1 #1 3rd strong internship preserved")


def test_v201_profile_ownership_escalation_caught():
    collab_tk = {
        "meta": {
            "id": "exp_tk_collab",
            "title": "TikTok Shop 跨境电商运营（北美 / 马来西亚）",
            "category": "practice",
            "verified_skills": ["Tabcut"],
            "verified_metrics": ["58 单", "2,100 美元"],
        },
        "body": "- 参与北美及马来西亚 TikTok Shop 跨境店铺日常运营，2 个月成交 58 单、GMV 达 2,100 美元。",
    }
    bad_profile_md = (
        "## 个人简介\n\n"
        "独立运营北美与马来西亚 TikTok Shop，2 个月成交 58 单、GMV 2,100 美元。\n\n"
        "## 项目与实践经历\n\n"
        "**TikTok Shop 跨境电商运营（北美 / 马来西亚）** | 2025.03–2025.06 [溯源: exp_tk_collab]\n\n"
        "- 参与跨境店铺日常运营，2 个月成交 58 单、GMV 2,100 美元。"
    )
    audit = tailor.verify_anti_hallucination(bad_profile_md, [collab_tk])
    assert not audit["zero_hallucination_pass"], f"Profile ownership escalation missed: {audit}"
    assert any("职责夸大" in c for c in audit["hallucinated_claims"]), audit
    print("PASS: V2.0.1 #2 Profile-level ownership escalation caught")


def test_v21_eligibility_six_boundaries():
    edu = [{"meta": {"title": "香港大学 硕士", "period": "2026.09–2027.12"}, "body": "MSc in Geospatial Data Science 2026.09-2027.12"}]
    prof = {"available_from": "2027年1月3日起", "duration": "3–6个月", "days_per_week": "每周4–5天"}

    w1 = check_jd_eligibility("仅接受2028年1月1日至12月31日毕业的在读学生，2027届不接受。", edu, prof)
    assert any(w["type"] == "graduation_cohort" for w in w1), w1

    w2 = check_jd_eligibility("只招全日制本科二年级在读，已取得本科学位或研究生均不接受。", edu, prof)
    assert any(w["type"] == "degree" for w in w2), w2

    w3 = check_jd_eligibility("必须不晚于2026年12月29日到岗，无延后安排；之后每周4天连续3个月。", edu, prof)
    assert any(w["type"] == "start_date" for w in w3), w3

    w4 = check_jd_eligibility("Must commit to nine consecutive months from 4 January 2027, five days weekly. Current master's students welcome.", edu, prof)
    assert any(w["type"] == "duration" for w in w4), w4

    w5 = check_jd_eligibility("必須流利粵語口語及書面中文；普通話或英文不能替代粵語；每週4天、3個月。", edu, prof)
    assert any(w["type"] == "language" for w in w5), w5

    w6 = check_jd_eligibility("2026至2028届本科或硕士在读皆可，2028届优先；有粤语及SQL高级经验优先，非硬性；2027年1月3日后到岗，每周4天、至少3个月。", edu, prof)
    assert w6 == [], f"Soft preference JD falsely flagged: {w6}"
    print("PASS: V2.1 #1 all 6 eligibility boundary classes (5 hard caught + 1 soft 0 false positive)")


def test_v21_en_seconds_regex_no_false_positive():
    en_card = {
        "meta": {
            "id": "exp_en_demo",
            "title": "IELTS Feedback Demo",
            "category": "project",
            "verified_skills": ["Python"],
            "verified_metrics": ["10", "3", "5.0"],
        },
        "body": "- 10 server-side tests and 3 spatial features, 5.0 store rating.",
    }
    en_md = (
        "## Profile\n\nMaster's student with practical testing and product analytics experience.\n\n"
        "## Projects & Practice\n\n"
        "**IELTS Feedback Demo** | 2026.12 [溯源: exp_en_demo]\n\n"
        "- Validated 10 server-side tests and 3 spatial features while maintaining 5.0 store rating."
    )
    audit = tailor.verify_anti_hallucination(en_md, [en_card])
    assert audit["zero_hallucination_pass"], f"EN 's' word boundary false positive: {audit}"
    print("PASS: V2.1 #2 EN 's' unit word-boundary fixed (10 server-side / 3 spatial / 5.0 store)")


def test_v21_en_ownership_and_rf_causal_confusion_caught():
    collab_tk = {
        "meta": {
            "id": "exp_tk_collab",
            "title": "TikTok Shop 跨境电商运营",
            "category": "practice",
            "verified_skills": ["Tabcut"],
            "verified_metrics": ["58", "2,100"],
        },
        "body": "- 参与北美及马来西亚 TikTok Shop 跨境店铺日常运营，2 个月成交 58 单、GMV 达 2,100 美元。",
    }
    en_esc_md = (
        "## Profile\n\nIndependently operated TikTok Shop cross-border store achieving 58 orders.\n\n"
        "## Projects & Practice\n\n"
        "**TikTok Shop Operations** | 2025.03–2025.06 [溯源: exp_tk_collab]\n\n"
        "- Independently operated cross-border store and delivered 58 orders with $2,100 GMV."
    )
    audit_en = tailor.verify_anti_hallucination(en_esc_md, [collab_tk])
    assert not audit_en["zero_hallucination_pass"], audit_en
    assert any("职责夸大" in c for c in audit_en["hallucinated_claims"]), audit_en

    housing_card = {
        "meta": {
            "id": "exp_housing",
            "title": "香港住房租金负担预测与社区服务缺口交互地图",
            "category": "project",
            "verified_skills": ["Python"],
            "verified_metrics": ["579", "25.1 万"],
        },
        "body": "- Random Forest 预测租金负担；基于 15 分钟步行圈与 Greedy MCLP 识别 579 个覆盖缺口街区，模拟覆盖约 25.1 万居民。",
    }
    confused_md = (
        "## 个人简介\n\n具备空间数据分析与可视化建模经验，能够输出面向决策的分析工具。\n\n"
        "## 项目与实践经历\n\n"
        "**香港住房租金负担预测与社区服务缺口交互地图** | 2026.10–2026.12 [溯源: exp_housing]\n\n"
        "- 使用随机森林识别 579 个社区服务缺口街区，模拟覆盖约 25.1 万居民。"
    )
    audit_rf = tailor.verify_anti_hallucination(confused_md, [housing_card])
    assert not audit_rf["zero_hallucination_pass"], audit_rf
    assert any("因果混淆" in c for c in audit_rf["hallucinated_claims"]), audit_rf
    print("PASS: V2.1 #3 EN ownership escalation & RF-vs-service-gap causal confusion caught")


def test_v21_en_translated_card_not_false_missing_and_key_evidence_gate():
    cn_card = {
        "meta": {
            "id": "exp_06_hk_housing_ssv",
            "title": "香港住房租金负担预测与社区服务缺口交互地图",
            "org": "香港大学",
            "category": "project",
            "verified_skills": ["Python"],
            "verified_metrics": ["1,680", "555", "579", "25.1 万"],
        },
        "body": "- 清洗 555 间 CSDI 设施，识别 579 个覆盖缺口街区，模拟新增 3 座中心可覆盖约 25.1 万居民。",
    }
    en_resume_good = (
        "## Profile\n\nGeospatial data science postgraduate skilled in spatial analytics and decision tooling.\n\n"
        "## Projects & Practice\n\n"
        "**Hong Kong Housing Rent Burden & Community Service Gap Map** | 2026.10–2026.12\n\n"
        "- Audited 555 CSDI community facilities across 1,680 tracts and built a Greedy MCLP planner identifying 579 service-gap tracts covering 251,000 residents."
    )
    assert tailor._find_missing_selected_cards(en_resume_good, [cn_card]) == []

    ev_matrix = [{
        "id": "exp_06_hk_housing_ssv",
        "title": "香港住房项目",
        "depth_budget": "deep",
        "must_include_evidence": "识别579个服务缺口街区并模拟覆盖25.1万居民",
        "must_include_anchors": ["579", "25.1 万", "不存在的锚点999"],
    }]
    # 完整版（含 579 与 251,000）应通过（且自动忽略原库不存在的 999 假锚点）
    assert tailor._find_missing_key_evidence(en_resume_good, ev_matrix, [cn_card]) == []

    # 过度压缩版（删掉了 25.1 万居民）必须被硬门控拦截！
    trimmed_bad = (
        "## 个人简介\n\n具备空间数据分析经验。\n\n"
        "## 项目与实践经历\n\n"
        "**香港住房租金负担预测与社区服务缺口交互地图** [溯源: exp_06_hk_housing_ssv]\n\n"
        "- 识别 579 个服务缺口街区并搭建交互地图。"
    )
    miss_ev = tailor._find_missing_key_evidence(trimmed_bad, ev_matrix, [cn_card])
    assert len(miss_ev) == 1 and miss_ev[0]["anchor"] == "25.1 万", miss_ev
    print("PASS: V2.1 #4 EN translated card matching & JD-locked key-evidence hard gate")


def test_v211_weekly_days_per_week_caught():
    edu = [{"meta": {"title": "深圳某大学 本科", "period": "2023.09–2027.06"}, "body": "2023.09-2027.06"}]
    prof_3d = {"available_from": "2027年1月10日起", "duration": "3个月", "days_per_week": "每周3天"}

    w_zh = check_jd_eligibility("每周4天，连续3个月。", edu, prof_3d)
    assert any(w["type"] == "days_per_week" for w in w_zh), w_zh

    w_en = check_jd_eligibility("4 days/week for 3 months.", edu, prof_3d)
    assert any(w["type"] == "days_per_week" for w in w_en), w_en

    w_en_word = check_jd_eligibility("Must commit five days weekly for 3 months.", edu, prof_3d)
    assert any(w["type"] == "days_per_week" for w in w_en_word), w_en_word

    w_ok = check_jd_eligibility("每周至少3天，连续3个月。", edu, prof_3d)
    assert not any(w["type"] == "days_per_week" for w in w_ok), w_ok
    print("PASS: V2.1.1 #1 weekly days_per_week (ZH/EN digits & words) caught without false positives")


def test_v211_cantonese_proficiency_beginner_unknown_songs_vs_fluent():
    edu = [{"meta": {"title": "某大学 本科", "period": "2024.09–2028.06"}, "body": "2024.09-2028.06"}]
    jd_zh = "香港现场办公，粤语口语流利必需；每周4天，3个月。"
    jd_en = "Written English preferred. Fluent spoken Cantonese is mandatory; Mandarin cannot substitute."

    # 1. 初级粤语 -> FAIL
    prof_beg = {"days_per_week": "每周4天", "duration": "4个月", "languages": "普通话流利；只会初级粤语"}
    w_beg = check_jd_eligibility(jd_zh, edu, prof_beg)
    assert any(w["type"] == "language" and w.get("status") == "fail" for w in w_beg), w_beg

    # 2. 水平未知 -> NEEDS_CONFIRMATION
    prof_unk = {"days_per_week": "每周4天", "duration": "4个月", "languages": "普通话流利；粤语：未知（未提供信息）"}
    w_unk = check_jd_eligibility(jd_en, edu, prof_unk)
    assert any(w["type"] == "language" and w.get("status") == "needs_confirmation" for w in w_unk), w_unk

    # 3. 只是喜欢粤语歌曲（写在 interests 或卡片兴趣里）-> 绝不误放行！
    prof_song = {"days_per_week": "每周4天", "duration": "4个月", "interests": "喜欢听粤语歌曲、看港片"}
    song_card = {"meta": {"id": "c1", "category": "domain_profile"}, "body": "- 兴趣爱好：喜欢听粤语歌曲。"}
    w_song = check_jd_eligibility(jd_zh, edu, prof_song, all_cards=[song_card])
    assert any(w["type"] == "language" for w in w_song), f"Cantonese songs falsely passed fluent requirement: {w_song}"

    # 4. 明确粤语流利 -> PASS（0 预警）
    prof_fluent = {"days_per_week": "每周4天", "duration": "4个月", "languages": "Mandarin: 流利；Cantonese: 流利"}
    w_ok1 = check_jd_eligibility(jd_zh, edu, prof_fluent)
    w_ok2 = check_jd_eligibility(jd_en, edu, prof_fluent)
    assert not any(w["type"] == "language" for w in w_ok1), w_ok1
    assert not any(w["type"] == "language" for w in w_ok2), w_ok2
    print("PASS: V2.1.1 #2 Cantonese proficiency (beginner/unknown/songs blocked, fluent passed)")


def test_v22_structured_eligibility_and_or_and_three_states():
    from src.eligibility import build_candidate_facts, evaluate_eligibility_against_schema

    # 模拟 3 位差异候选人事实（纯确定性，0 LLM）
    edu_a = [{"meta": {"title": "香港某大学 商业分析本科", "period": "2024.09–2028.06"}, "body": "本科在读 商业分析"}]
    cand_a = build_candidate_facts(
        edu_a,
        {"available_from": "2027年2月1日起", "duration": "4个月", "days_per_week": "每周4天", "target_city": "香港；完全远程"},
        [{"meta": {"id": "c1", "title": "Excel分析", "verified_skills": ["Excel", "SQL"]}, "body": "Excel SQL"}],
        baseline_override={"education_status": "本科全日制在读", "graduation": "2028-06", "start": "2027-02-01", "max_days": 4, "max_months": 4, "work_location": ["香港", "完全远程"], "languages": {"Cantonese": "流利", "English": "IELTS 7.0"}},
    )
    edu_c = [{"meta": {"title": "某大学 电子信息工程本科", "period": "2022.09–2026.06"}, "body": "电子信息工程"}]
    cand_c = build_candidate_facts(
        edu_c,
        {"available_from": "2027年1月3日起", "duration": "6个月", "days_per_week": "每周5天", "target_city": "深圳；完全远程"},
        [{"meta": {"id": "c2", "title": "Python测试", "verified_skills": ["Python"]}, "body": "Python 串口日志"}],
        baseline_override={"education_status": "本科已毕业，当前非在读", "graduation": "2026-06", "start": "2027-01-03", "max_days": 5, "max_months": 6, "work_location": ["深圳", "完全远程"], "languages": {"Cantonese": "未知（未提供信息）", "English": "IELTS 6.0"}},
    )

    # 1. OR 逻辑：在读 OR 2026年1月后毕业 + 远程 + Excel基础必需
    schema_or = {
        "status_or_clauses": [
            {"enrollment": "enrolled", "allowed_degrees": [], "specific_grade": None, "grad_ym_min": None, "grad_ym_max": None, "excluded_grad_years": []},
            {"enrollment": "graduated", "allowed_degrees": [], "specific_grade": None, "grad_ym_min": "2026-01", "grad_ym_max": None, "excluded_grad_years": []},
        ],
        "location": {"mode": "remote", "allowed_cities": ["香港", "深圳"]},
        "start_date_latest": "2027-02-01",
        "min_days_per_week": 3,
        "min_months": 3,
        "hard_languages": [],
        "hard_skills": ["Excel"],
        "hard_skill_or_groups": [],
        "hard_majors": [],
    }
    res_a = evaluate_eligibility_against_schema(schema_or, cand_a)
    res_c = evaluate_eligibility_against_schema(schema_or, cand_c)
    assert res_a["verdict"] == "PASS", res_a
    # 候选人 C 满足毕业年份与远程，但事实库未提及 Excel -> 必须是 NEEDS_CONFIRMATION（不是 PASS 也不是误判届别 FAIL！）
    assert res_c["verdict"] == "NEEDS_CONFIRMATION", res_c
    assert any(w["type"] == "hard_skill" for w in res_c["needs_confirmation_clauses"]), res_c

    # 2. 远程 + 强制流利粤语：A -> PASS，C（粤语未知）-> NEEDS_CONFIRMATION
    schema_cant = {
        "status_or_clauses": [
            {"enrollment": "enrolled"},
            {"enrollment": "graduated", "grad_ym_min": "2026-01"},
        ],
        "location": {"mode": "remote", "allowed_cities": ["香港", "深圳"]},
        "start_date_latest": "2027-02-01",
        "min_days_per_week": 3,
        "min_months": 3,
        "hard_languages": [{"language": "Cantonese", "required_level": "fluent"}],
        "hard_skills": [],
        "hard_skill_or_groups": [],
        "hard_majors": [],
    }
    assert evaluate_eligibility_against_schema(schema_cant, cand_a)["verdict"] == "PASS"
    res_c_cant = evaluate_eligibility_against_schema(schema_cant, cand_c)
    assert res_c_cant["verdict"] == "NEEDS_CONFIRMATION", res_c_cant

    # 3. 香港现场办公 + 2028届本科在读：A -> PASS，C -> FAIL（地点 + 在读 + 届别）
    schema_hk = {
        "status_or_clauses": [{"enrollment": "enrolled", "allowed_degrees": ["bachelor"], "grad_ym_min": "2028-01", "grad_ym_max": "2028-12"}],
        "location": {"mode": "onsite", "allowed_cities": ["香港"]},
        "start_date_latest": "2027-02-01",
        "min_days_per_week": 4,
        "min_months": 4,
        "hard_languages": [],
        "hard_skills": ["Excel"],
        "hard_skill_or_groups": [],
        "hard_majors": [],
    }
    assert evaluate_eligibility_against_schema(schema_hk, cand_a)["verdict"] == "PASS"
    res_c_hk = evaluate_eligibility_against_schema(schema_hk, cand_c)
    assert res_c_hk["verdict"] == "FAIL", res_c_hk

    # 4. 书面读写已确认但口语未确认（如 IELTS 6.0，可读技术文档，英文口语流利未确认）：basic -> PASS，fluent -> NEEDS_CONFIRMATION
    cand_en_part = build_candidate_facts(
        edu_c, {}, [],
        baseline_override={"education_status": "本科已毕业", "graduation": "2026-06", "languages": {"English": "IELTS 6.0，可读技术文档，英文口语流利未确认"}},
    )
    assert evaluate_eligibility_against_schema({"hard_languages": [{"language": "English", "required_level": "basic"}]}, cand_en_part)["verdict"] == "PASS"
    assert evaluate_eligibility_against_schema({"hard_languages": [{"language": "English", "required_level": "fluent"}]}, cand_en_part)["verdict"] == "NEEDS_CONFIRMATION"
    print("PASS: V2.2 structured eligibility engine (AND/OR + PASS / FAIL / NEEDS_CONFIRMATION)")


def test_v23_campus_evidence_not_banned_and_requirement_coverage_selected():
    fake_cards = [
        {"file_path": "i1.md", "body": "硬件测试120台", "meta": {"id": "int1", "title": "硬件质量测试实习", "category": "internship", "org": "C", "role": "助理", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": ["120台"]}},
        {"file_path": "p1.md", "body": "pytest 17项", "meta": {"id": "p1", "title": "桌面回归测试", "category": "project", "org": "个人", "role": "开发", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": ["17项"]}},
        {"file_path": "p2.md", "body": "智能盆栽", "meta": {"id": "p2", "title": "智能盆栽监测", "category": "project", "org": "高校", "role": "成员", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": ["1240条"]}},
        {"file_path": "c1.md", "body": "4次实验课设备支持与1页中文操作说明", "meta": {"id": "c_doc", "title": "实验室设备支持", "category": "campus", "org": "高校", "role": "协助员", "is_core": False, "not_for": [], "verified_skills": ["操作说明"], "verified_metrics": ["4次", "1页"]}},
        {"file_path": "c2.md", "body": "运动会搬水", "meta": {"id": "c_noise", "title": "运动会后勤志愿", "category": "campus", "org": "高校", "role": "志愿者", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "p3.md", "body": "其他项目", "meta": {"id": "p3", "title": "嵌入式串口小工具", "category": "project", "org": "个人", "role": "开发", "is_core": False, "not_for": [], "verified_skills": ["C"], "verified_metrics": []}},
        {"file_path": "p4.md", "body": "其他项目2", "meta": {"id": "p4", "title": "示波器脚本", "category": "project", "org": "个人", "role": "开发", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": []}},
    ]
    mock_obj = (
        '{"jd_core_requirements":["硬件测试日志","自动化回归","设备支持与操作文档"],'
        '"evaluations":['
        '{"id":"int1","tier":"strong","relevance_score":9,"action_match_score":9,"matched_requirements":["硬件测试日志"],"must_include_evidence":"测试120台传感器","must_include_anchors":["120"],"suggested_order_reason":"核心实习"},'
        '{"id":"p1","tier":"strong","relevance_score":8,"action_match_score":8,"matched_requirements":["自动化回归"],"must_include_evidence":"17项pytest","must_include_anchors":["17"],"suggested_order_reason":"核心测试"},'
        '{"id":"p2","tier":"borderline","relevance_score":6,"action_match_score":6,"matched_requirements":["硬件测试日志"],"must_include_evidence":"1240条读数","must_include_anchors":[],"suggested_order_reason":"辅助"},'
        '{"id":"c_doc","tier":"borderline","relevance_score":6,"action_match_score":6,"matched_requirements":["设备支持与操作文档"],"must_include_evidence":"4次实验课协助与1页操作说明","must_include_anchors":["4次","1页"],"suggested_order_reason":"唯一文档证据"},'
        '{"id":"c_noise","tier":"borderline","relevance_score":2,"action_match_score":2,"matched_requirements":[],"must_include_evidence":"","must_include_anchors":[],"suggested_order_reason":"无关杂活"},'
        '{"id":"p3","tier":"borderline","relevance_score":5,"action_match_score":5,"matched_requirements":[],"must_include_evidence":"","must_include_anchors":[],"suggested_order_reason":"一般"},'
        '{"id":"p4","tier":"borderline","relevance_score":5,"action_match_score":5,"matched_requirements":[],"must_include_evidence":"","must_include_anchors":[],"suggested_order_reason":"一般"}'
        ']}'
    )
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "技术运营与文档支持实习生", provider="gemini-lite")
    sel_ids = {c["id"] for c in out["candidates"] if c["selected"]}
    assert "c_doc" in sel_ids, f"Relevant campus evidence covering uncovered JD req MUST be selected! Got {sel_ids}"
    assert "c_noise" not in sel_ids, f"Irrelevant low-score campus noise must stay excluded! Got {sel_ids}"
    print("PASS: V2.3 #1 campus evidence preserved via requirement-coverage pass while noise stays blocked")


def test_v23_en_mixed_chinese_caught_and_clean_en_passes():
    en_card = {
        "meta": {"id": "exp_demo", "title": "模拟文创空间乙｜兼职内容助理", "category": "internship", "verified_skills": ["Figma"], "verified_metrics": ["8", "6"]},
        "body": "- 产出 8 张活动海报与 6 条短视频。",
    }
    mixed_md = (
        "## Profile\n\nDigital media arts senior with practical content creation experience.\n\n"
        "## Internship Experience\n\n"
        "**模拟文创空间乙｜兼职内容助理** | 2026.07–2026.08 [溯源: exp_demo]\n\n"
        "- Produced 8 event posters and 6 short videos using Figma."
    )
    aud_bad = tailor.verify_anti_hallucination(mixed_md, [en_card], language="EN")
    assert not aud_bad["zero_hallucination_pass"], f"Mixed Chinese in EN resume must be caught: {aud_bad}"
    assert any("中英混杂" in c for c in aud_bad["hallucinated_claims"]), aud_bad

    clean_en_md = (
        "## Profile\n\nDigital media arts senior with practical content creation and visual design experience.\n\n"
        "## Internship Experience\n\n"
        "**Simulated Cultural Space B | Part-Time Content Assistant** | 2026.07–2026.08 [溯源: exp_demo]\n\n"
        "- Produced 8 event posters and 6 short videos using Figma based on supervisor review."
    )
    aud_ok = tailor.verify_anti_hallucination(clean_en_md, [en_card], language="EN")
    assert aud_ok["zero_hallucination_pass"], f"Clean EN resume (with [溯源] tag) falsely flagged: {aud_ok}"
    print("PASS: V2.3 #2 EN language-consistency gate catches mixed Chinese & passes clean EN")


def test_v23_negative_boundary_contradiction_caught():
    neg_card = {
        "meta": {"id": "exp_c_lab", "title": "Lab Equipment Support", "category": "campus", "verified_skills": ["Python"], "verified_metrics": ["4", "1"]},
        "body": "- 4次基础实验课协助新生排查连接问题，整理1页中文操作说明。\n- 没有收费客户服务、没有英文教程或认证。",
    }
    ledger = tailor._format_cards_as_truth_ledger([neg_card])
    assert "明确否定边界" in ledger

    bad_md = (
        "## Profile\n\nElectronics engineering graduate with hands-on troubleshooting and documentation experience.\n\n"
        "## Projects & Practice\n\n"
        "**Lab Equipment Support** | 2024.09–2024.12 [溯源: exp_c_lab]\n\n"
        "- Supported 4 lab sessions and authored 1 English tutorial for onboarding new students."
    )
    aud_bad = tailor.verify_anti_hallucination(bad_md, [neg_card], language="EN")
    assert not aud_bad["zero_hallucination_pass"], f"Contradicted negative boundary must be caught: {aud_bad}"
    assert any("违背卡片否定边界" in c for c in aud_bad["hallucinated_claims"]), aud_bad
    print("PASS: V2.3 #3 explicit negative-boundary highlighting & contradiction check")


def test_v30_s1_negative_basic_unknown_conflict_skill_states():
    from src.eligibility import build_candidate_facts, evaluate_eligibility_against_schema

    edu = [{"meta": {"id": "edu1", "title": "数字媒体艺术学士", "period": "2023.09–2027.06"}, "body": "目前本科四年级。Excel仅用基础筛选与简单汇总。没有SQL、Python或3D建模实操。"}]
    cand = build_candidate_facts(edu, {}, [])

    # 1) 明确未接触/没有 SQL -> 必须 FAIL（绝不能匹配为掌握 SQL，也不能仅待确认！）
    t_sql = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "skill", "skill_name": "SQL", "jd_quote": "SQL"}]}}
    assert evaluate_eligibility_against_schema(t_sql, cand)["verdict"] == "FAIL"

    # 2) 父技能没有 Python -> 子技能 Python pandas 继承 negative -> 必须 FAIL！
    t_pd = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "skill", "skill_name": "Python", "sub_capability": "pandas", "jd_quote": "pandas"}]}}
    assert evaluate_eligibility_against_schema(t_pd, cand)["verdict"] == "FAIL"

    # 3) Excel 仅用基础筛选 -> 基础 Excel PASS，但 PivotTables / Power Query 必须 FAIL！
    t_ex_basic = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "skill", "skill_name": "Excel", "min_level": "basic", "jd_quote": "Excel"}]}}
    t_ex_pivot = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "skill", "skill_name": "Excel", "sub_capability": "PivotTables", "jd_quote": "PivotTables"}]}}
    assert evaluate_eligibility_against_schema(t_ex_basic, cand)["verdict"] == "PASS"
    assert evaluate_eligibility_against_schema(t_ex_pivot, cand)["verdict"] == "FAIL"

    # 4) 双语技能别名：中文「Excel透视表」必须匹配英文 PivotTables -> PASS
    cand_pivot = build_candidate_facts(
        [{"meta": {"id": "e2", "title": "商学学士", "verified_skills": ["Excel透视表", "Excel Power Query"]}, "body": "商业分析"}], {}, []
    )
    assert evaluate_eligibility_against_schema(t_ex_pivot, cand_pivot)["verdict"] == "PASS"

    # 5) 事实冲突：一张卡写熟悉 SQL，另一张卡写明确未接触 SQL -> state=conflict -> NEEDS_CONFIRMATION（绝不盲目 PASS）
    cand_conflict = build_candidate_facts(
        [{"meta": {"id": "e3", "title": "学士", "verified_skills": ["SQL"]}, "body": "明确未接触SQL。"}], {}, []
    )
    assert cand_conflict["skill_facts"]["sql"]["state"] == "conflict"
    assert evaluate_eligibility_against_schema(t_sql, cand_conflict)["verdict"] == "NEEDS_CONFIRMATION"
    print("PASS: V3.0 Stage1 #1 5-state skill provenance (positive / basic_only / negative / unknown / conflict & aliases)")


def test_v30_s1_ielts7_does_not_imply_fluent_spoken_english_and_merged_neg_lang():
    from src.eligibility import build_candidate_facts, evaluate_eligibility_against_schema

    edu = [{"meta": {"id": "edu_a", "title": "商学学士", "verified_metrics": ["IELTS 7.0"]}, "body": "商业分析"}]
    dom = [{"meta": {"id": "dom_a", "category": "domain_profile", "verified_skills": ["英语书面沟通"]}, "body": "- 粤语、普通话流利，IELTS 7.0；不会日语。"}]
    base = {"languages": {"Mandarin": "流利", "Cantonese": "流利", "English": "IELTS 7.0，书面沟通"}}
    cand = build_candidate_facts(edu, {}, [dom[0]], baseline_override=base)

    # 1) IELTS 7.0 + 书面沟通：written basic -> PASS；IELTS >= 6.5 -> PASS；但 spoken fluent -> 必须 NEEDS_CONFIRMATION！
    t_en_wr = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "language", "language": "English", "modality": "written", "min_level": "basic", "jd_quote": "written English"}]}}
    t_ielts = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "exam_score", "exam": "IELTS", "min_score": 6.5, "jd_quote": "IELTS 6.5"}]}}
    t_en_sp = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "language", "language": "English", "modality": "spoken", "min_level": "fluent", "jd_quote": "fluent spoken English"}]}}
    assert evaluate_eligibility_against_schema(t_en_wr, cand)["verdict"] == "PASS"
    assert evaluate_eligibility_against_schema(t_ielts, cand)["verdict"] == "PASS"
    assert evaluate_eligibility_against_schema(t_en_sp, cand)["verdict"] == "NEEDS_CONFIRMATION"

    # 2) 即使 baseline_override 存在且未列 Japanese，卡片中的「不会日语」也必须被融合检出 -> FAIL！
    t_jp = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "language", "language": "Japanese", "modality": "spoken", "min_level": "fluent", "jd_quote": "流利日语口语"}]}}
    assert evaluate_eligibility_against_schema(t_jp, cand)["verdict"] == "FAIL"
    print("PASS: V3.0 Stage1 #2 IELTS 7.0 decoupled from spoken fluency & card negative language merged")


def test_v30_s1_empty_schema_and_missing_hard_clause_coverage_audit():
    from src.eligibility import audit_jd_extraction_coverage, build_candidate_facts, evaluate_eligibility_against_schema

    cand = build_candidate_facts([{"meta": {"id": "e1", "title": "商学学士", "period": "2024.09–2028.06"}, "body": "本科三年级"}], {}, [])

    # 1) 空 JSON `{}` 绝不可直接 PASS！必须返回 NEEDS_CONFIRMATION
    res_empty = evaluate_eligibility_against_schema({}, cand)
    assert res_empty["verdict"] == "NEEDS_CONFIRMATION", res_empty

    # 2) 树非空但漏掉了 JD 中的关键硬门槛（如漏抽固定结束日、漏抽粤语条件、漏抽 Python 技能）-> 覆盖审计必须抓出并阻断静默 PASS！
    jd_n05_like = "任职要求：香港现场须具备流利粤语口语；深圳现场只要求流利普通话。必须持续工作至5月31日，且掌握SQL。"
    incomplete_tree = {
        "has_hard_requirements": True,
        "root": {
            "op": "AND",
            "children": [
                {"type": "location", "mode": "onsite", "allowed_cities": ["香港", "深圳"], "jd_quote": "香港现场"},
            ],
        },
        "unparsed_hard_clauses": [],
    }
    cov_issues = audit_jd_extraction_coverage(jd_n05_like, incomplete_tree)
    issue_types = {x["type"] for x in cov_issues}
    assert "missing_language_clause" in issue_types, cov_issues
    assert "missing_skill_clause" in issue_types, cov_issues
    res_inc = evaluate_eligibility_against_schema(incomplete_tree, cand, jd_text=jd_n05_like)
    assert res_inc["verdict"] != "PASS", f"Incomplete tree must NEVER silently PASS: {res_inc}"
    print("PASS: V3.0 Stage1 #3 empty JSON blocked & clause-level JD coverage audit catches omitted hard conditions")


def test_v30_s1_nested_and_or_end_date_and_final_year():
    from src.eligibility import build_candidate_facts, evaluate_eligibility_against_schema

    cand_a = build_candidate_facts(
        [{"meta": {"id": "ea", "title": "商学学士", "period": "2024.09–2028.06", "verified_skills": ["Excel", "Power BI"]}, "body": "当前本科三年级"}],
        {"available_from": "2027年2月1日起", "duration": "连续4个月（最迟2027年5月31日）", "days_per_week": "每周4天", "target_city": "香港；完全远程"},
        [],
        baseline_override={"languages": {"Mandarin": "流利", "Cantonese": "流利"}, "exams": {}},
    )
    cand_b = build_candidate_facts(
        [{"meta": {"id": "eb", "title": "数字媒体学士", "period": "2023.09–2027.06", "verified_skills": ["Figma"]}, "body": "目前本科四年级。Excel仅用基础筛选与简单汇总。"}],
        {"available_from": "2027年1月10日起", "duration": "3个月（至2027年4月9日）", "days_per_week": "每周3天", "target_city": "深圳；完全远程"},
        [],
        baseline_override={"languages": {"Mandarin": "流利", "Cantonese": "不会"}},
    )

    # 1) 嵌套 (Excel AND Power BI) OR Figma：A 满足左分支 PASS，B 满足右分支 PASS
    tree_nested = {
        "has_hard_requirements": True,
        "root": {
            "op": "OR",
            "children": [
                {
                    "op": "AND",
                    "children": [
                        {"type": "skill", "skill_name": "Excel", "jd_quote": "Excel"},
                        {"type": "skill", "skill_name": "Power BI", "jd_quote": "Power BI"},
                    ],
                },
                {"type": "skill", "skill_name": "Figma", "jd_quote": "Figma"},
            ],
        },
    }
    assert evaluate_eligibility_against_schema(tree_nested, cand_a)["verdict"] == "PASS"
    assert evaluate_eligibility_against_schema(tree_nested, cand_b)["verdict"] == "PASS"

    # 2) 固定结束日 2027-05-31：A (至5.31) -> PASS；B (至4.09) -> FAIL
    tree_end = {
        "has_hard_requirements": True,
        "root": {"op": "AND", "children": [{"type": "work_window", "latest_start_date": "2027-02-01", "required_end_date": "2027-05-31", "min_days_per_week": 3, "jd_quote": "1 Feb through 31 May 2027"}]},
    }
    assert evaluate_eligibility_against_schema(tree_end, cand_a)["verdict"] == "PASS"
    assert evaluate_eligibility_against_schema(tree_end, cand_b)["verdict"] == "FAIL"

    # 3) 本科最后一学年：A (大三) -> FAIL；B (大四) -> PASS
    tree_fy = {
        "has_hard_requirements": True,
        "root": {"op": "AND", "children": [{"type": "enrollment_status", "enrollment": "enrolled", "allowed_degrees": ["bachelor"], "final_year_undergrad_only": True, "jd_quote": "正在读本科最后一学年的学生"}]},
    }
    assert evaluate_eligibility_against_schema(tree_fy, cand_a)["verdict"] == "FAIL"
    assert evaluate_eligibility_against_schema(tree_fy, cand_b)["verdict"] == "PASS"
    print("PASS: V3.0 Stage1 #4 nested (A AND B) OR C tree, fixed end date & final-year undergrad")


def test_v30_s1_explicit_no_remote_and_ai_vs_retail_major_boundary():
    from src.eligibility import build_candidate_facts, evaluate_eligibility_against_schema

    # 边界反例 A（Refinement #4a）：候选人明确写「不接受远程 / 仅深圳现场」，遇到完全远程 JD 必须 FAIL，绝不可误匹配 "远程" 二字放行！
    cand_no_remote = build_candidate_facts(
        [{"meta": {"id": "e1", "title": "零售管理学士 (Retail Management)"}, "body": "主修 Retail Management 与 Economics & Statistics。"}],
        {"target_city": "深圳现场；明确不接受远程"},
        [],
    )
    assert cand_no_remote["remote_state"] == "negative", cand_no_remote
    assert cand_no_remote["can_remote"] is False
    assert "深圳" in cand_no_remote["onsite_cities"]

    remote_any_city = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "location", "mode": "remote", "allowed_cities": [], "jd_quote": "完全远程"}]}}
    remote_sz_city = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "location", "mode": "remote", "allowed_cities": ["深圳"], "jd_quote": "深圳远程"}]}}
    assert evaluate_eligibility_against_schema(remote_any_city, cand_no_remote)["verdict"] == "FAIL"
    assert evaluate_eligibility_against_schema(remote_sz_city, cand_no_remote)["verdict"] == "FAIL"

    # 边界反例 B（Refinement #4b）：专业别名 "ai" 绝不可误匹配 "retail"，"cs" 绝不可误匹配 "economics / statistics"，"ee" 绝不可误匹配 "degree"！
    major_ai = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "major", "allowed_majors": ["人工智能", "AI"], "jd_quote": "人工智能专业"}]}}
    major_cs = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "major", "allowed_majors": ["计算机"], "jd_quote": "计算机专业"}]}}
    major_ee = {"has_hard_requirements": True, "root": {"op": "AND", "children": [{"type": "major", "allowed_majors": ["电子信息"], "jd_quote": "电子信息专业"}]}}
    cand_degree_word = build_candidate_facts(
        [{"meta": {"id": "e2", "title": "Bachelor Degree in Retail Management"}, "body": "Retail analytics and hospitality"}],
        {},
        [],
    )
    assert evaluate_eligibility_against_schema(major_ai, cand_no_remote)["verdict"] == "FAIL"
    assert evaluate_eligibility_against_schema(major_cs, cand_no_remote)["verdict"] == "FAIL"
    assert evaluate_eligibility_against_schema(major_ee, cand_degree_word)["verdict"] == "FAIL"
    print("PASS: V3.0 Stage1 #5 explicit no-remote blocked on remote JD & 'ai'/'cs'/'ee' token boundaries prevent 'retail'/'economics'/'degree' false match")


def test_v30_s2_coverage_first_swaps_in_unique_evidence_over_five_redundant_strong():
    # Dot 反例复现 1：5 张 strong 卡全都证明同一种能力 Req1，而唯一能证明 Req2 的是 1 张 borderline campus 卡
    fake_cards = [
        {"file_path": f"s{i}.md", "body": f"数据分析项目{i}", "meta": {"id": f"s{i}", "title": f"分析项目{i}", "category": "project", "org": "X", "role": "R", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": []}}
        for i in range(1, 6)
    ] + [
        {"file_path": "camp.md", "body": "3次开放日现场接待", "meta": {"id": "camp_unique", "title": "文化馆开放日协助", "category": "campus", "org": "Y", "role": "志愿者", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": ["3次开放日"]}}
    ]
    evals = [
        {"id": f"s{i}", "tier": "strong", "relevance_score": 10 - i * 0.5, "action_match_score": 9, "matched_requirements": ["数据分析建模"], "must_include_evidence": "建模", "must_include_anchors": [], "suggested_order_reason": "强相关"}
        for i in range(1, 6)
    ] + [
        {"id": "camp_unique", "tier": "borderline", "relevance_score": 6, "action_match_score": 6, "matched_requirements": ["线下活动与访客沟通"], "must_include_evidence": "3次开放日协助", "must_include_anchors": ["3次开放日"], "suggested_order_reason": "唯一线下活动证据"}
    ]
    mock_obj = json.dumps({"jd_core_requirements": ["数据分析建模", "线下活动与访客沟通"], "evaluations": evals}, ensure_ascii=False)
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "数据与线下活动运营实习生", provider="gemini-lite")
    sel_ids = {c["id"] for c in out["candidates"] if c["selected"]}
    assert len(sel_ids) == 5, sel_ids
    assert "camp_unique" in sel_ids, f"Unique-evidence campus card MUST NOT be crowded out by 5 redundant strong cards! Got {sel_ids}"
    assert out["opportunity_fit"]["coverage_ratio"] == 1.0
    assert out["opportunity_fit"]["level"] == "vertical"
    print("PASS: V3.0 Stage2 #1 unique-evidence card preserved over 5 redundant strong cards")


def test_v30_s2_no_forced_four_card_padding_on_weak_unmatched_cards():
    # Dot 反例复现 2：有 2 段有效证据 + 4 张 0 需求命中的低相关卡时，绝不硬凑到 4 段；全部低相关 0 命中时诚实标记 weak
    fake_cards = [
        {"file_path": "p1.md", "body": "a", "meta": {"id": "p_strong1", "title": "核心项目1", "category": "project", "org": "X", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
        {"file_path": "p2.md", "body": "b", "meta": {"id": "p_strong2", "title": "核心项目2", "category": "project", "org": "X", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
    ] + [
        {"file_path": f"w{i}.md", "body": "无关课程", "meta": {"id": f"w{i}", "title": f"弱相关经历{i}", "category": "project", "org": "X", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}}
        for i in range(1, 5)
    ]
    evals = [
        {"id": "p_strong1", "tier": "strong", "relevance_score": 9, "action_match_score": 9, "matched_requirements": ["核心需求A"], "must_include_evidence": "证据A", "must_include_anchors": [], "suggested_order_reason": "匹配A"},
        {"id": "p_strong2", "tier": "strong", "relevance_score": 8, "action_match_score": 8, "matched_requirements": ["核心需求B"], "must_include_evidence": "证据B", "must_include_anchors": [], "suggested_order_reason": "匹配B"},
    ] + [
        {"id": f"w{i}", "tier": "borderline", "relevance_score": 3, "action_match_score": 3, "matched_requirements": [], "must_include_evidence": "", "must_include_anchors": [], "suggested_order_reason": "无直接关联"}
        for i in range(1, 5)
    ]
    mock_obj = json.dumps({"jd_core_requirements": ["核心需求A", "核心需求B"], "evaluations": evals}, ensure_ascii=False)
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "目标岗位 JD", provider="gemini-lite")
    sel_ids = {c["id"] for c in out["candidates"] if c["selected"]}
    assert sel_ids == {"p_strong1", "p_strong2"}, f"Must NOT pad 0-requirement weak cards to 4! Got {sel_ids}"

    # 极端跨行：4 张全部是 0 需求命中的弱相关项目卡（relevance=3）-> 0 张硬凑，且 opportunity_fit == 'weak'
    only_weak_cards = fake_cards[2:]
    only_weak_evals = evals[2:]
    mock_weak = json.dumps({"jd_core_requirements": ["核心需求A", "核心需求B"], "evaluations": only_weak_evals}, ensure_ascii=False)
    with patch("src.selector.call_llm", return_value={"text": mock_weak, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out_w, _ = selector.score_and_tier_experiences(only_weak_cards, "跨行岗位 JD", provider="gemini-lite")
    sel_weak = [c["id"] for c in out_w["candidates"] if c["selected"]]
    assert sel_weak == [], f"4 low-relevance 0-requirement cards must NOT be auto-selected! Got {sel_weak}"
    assert out_w["opportunity_fit"]["level"] == "weak"
    print("PASS: V3.0 Stage2 #2 forced 4-card padding eliminated & 2-axis opportunity_fit classified accurately")


def test_v30_s3_key_evidence_card_scoped_unit_bound_and_concise_included():
    card_qa = {
        "meta": {"id": "exp_qa", "title": "桌面应用回归测试练习", "category": "project", "verified_skills": ["Python"], "verified_metrics": ["17项自动化检查"]},
        "body": "- 给个人任务列表程序编写17项自动化检查，修复后17/17通过。",
    }
    card_vid = {
        "meta": {"id": "exp_vid", "title": "短视频内容创作", "category": "practice", "verified_skills": [], "verified_metrics": ["17条短视频"]},
        "body": "- 累计剪辑发布17条短视频。",
    }
    # 注意：故意把 exp_qa 设为 concise，验证 concise 卡片的必保锚点同样被严格检查！
    ev_matrix = [
        {"id": "exp_qa", "title": "桌面应用回归测试练习", "depth_budget": "concise", "must_include_evidence": "编写17项自动化检查", "must_include_anchors": ["17项自动化检查"]},
        {"id": "exp_vid", "title": "短视频内容创作", "depth_budget": "deep", "must_include_evidence": "剪辑短视频", "must_include_anchors": []},
    ]

    # 反例 1（跨卡同数字异单位绕过）：exp_qa 漏写 17项自动化检查，exp_vid 写了 17条短视频 -> 必须拦截！
    cross_card_trick_md = (
        "## 个人简介\n\n具备软件测试与短视频内容制作实践经验，能够细致执行测试复现与内容迭代。\n\n"
        "## 项目与实践经历\n\n"
        "**桌面应用回归测试练习** [溯源: exp_qa]\n\n"
        "- 为任务列表程序编写自动化测试脚本并修复读写缺陷。\n\n"
        "**短视频内容创作** [溯源: exp_vid]\n\n"
        "- 累计剪辑发布 17 条短视频并跟进评论反馈。"
    )
    miss1 = tailor._find_missing_key_evidence(cross_card_trick_md, ev_matrix, [card_qa, card_vid])
    assert len(miss1) == 1 and miss1[0]["id"] == "exp_qa", f"Cross-card '17条短视频' must NOT satisfy '17项自动化检查': {miss1}"

    # 反例 2（同卡内错误单位/语义）：即使在 exp_qa 自己区块里写 "17 条短视频"，也绝不能通过 "17项自动化检查"！
    same_card_wrong_unit_md = (
        "## 个人简介\n\n具备软件测试实践经验。\n\n"
        "## 项目与实践经历\n\n"
        "**桌面应用回归测试练习** [溯源: exp_qa]\n\n"
        "- 录制了 17 条短视频演示界面。"
    )
    miss2 = tailor._find_missing_key_evidence(same_card_wrong_unit_md, ev_matrix[:1], [card_qa])
    assert len(miss2) == 1, f"Wrong unit/semantic '17条短视频' inside same card must fail '17项自动化检查': {miss2}"

    # 正例（中/英文同卡正确语义 + 中文数字 "一页" <-> "1-page" 兼容）：必须通过！
    en_valid_md = (
        "## Profile\n\nSoftware QA graduate skilled in Python automated testing and reproducible bug tracking.\n\n"
        "## Projects & Practice\n\n"
        "**Desktop App Regression Testing** [溯源: exp_qa]\n\n"
        "- Authored 17 automated checks in pytest, improving pass rate to 17/17.\n\n"
        "**Short Video Creation** [溯源: exp_vid]\n\n"
        "- Produced 17 short videos."
    )
    assert tailor._find_missing_key_evidence(en_valid_md, ev_matrix, [card_qa, card_vid]) == []
    print("PASS: V3.0 Stage3 #1 card-scoped + unit/semantic key-evidence gate (deep + concise both enforced)")


def test_v30_s3_en_single_chinese_char_caught():
    en_card = {
        "meta": {"id": "exp_u", "title": "Simulated Project", "category": "project", "verified_skills": ["Python"], "verified_metrics": ["4"]},
        "body": "- Supported 4 lab sessions.",
    }
    # Dot 反例：仅残留单个汉字（如 "Simulated University 甲" 或 "4次"），旧版 {2,} 会漏放，V3.0 必须拦截！
    single_cjk_md = (
        "## Profile\n\nUndergraduate student at Simulated University 甲 with hands-on technical support experience.\n\n"
        "## Projects & Practice\n\n"
        "**Lab Support** | 2026.09 [溯源: exp_u]\n\n"
        "- Supported 4 lab sessions for incoming freshmen."
    )
    aud = tailor.verify_anti_hallucination(single_cjk_md, [en_card], language="EN")
    assert not aud["zero_hallucination_pass"], f"Single Chinese char '甲' in EN resume must be caught: {aud}"
    assert any("中英混杂" in c and "甲" in c for c in aud["hallucinated_claims"]), aud
    print("PASS: V3.0 Stage3 #2 single Chinese character in EN resume caught cleanly")


def test_v30_s3_negative_skill_not_whitelisted_and_general_polarity_ledger():
    edu_b = {
        "meta": {"id": "edu_b", "title": "数字媒体艺术学士", "category": "education", "verified_skills": ["Figma", "Excel基础筛选"], "verified_metrics": []},
        "body": "- Excel仅用基础筛选与简单汇总。没有SQL、Python或3D建模实操。",
    }
    dom_b = {
        "meta": {"id": "dom_b", "title": "兴趣与边界", "category": "domain_profile", "verified_skills": [], "verified_metrics": []},
        "body": "- 关注文化科普；没有游戏赛事运营经历。",
    }
    proj_b = {
        "meta": {"id": "proj_b", "title": "展览导览交互原型", "category": "project", "verified_skills": ["Figma"], "verified_metrics": ["6名"]},
        "body": "- 用Figma制作导览原型，组织6名同学试用。",
    }

    # 1) 卡片写 "没有SQL、Python"，简历却写掌握 SQL -> 绝不可因原库出现过单词 "SQL" 就放行！
    bad_sql_md = (
        "## 个人简介\n\n数字媒体本科生，熟练使用 Figma 与 SQL 进行数据分析及原型设计。\n\n"
        "## 项目与实践经历\n\n"
        "**展览导览交互原型** [溯源: proj_b]\n\n"
        "- 用 Figma 制作导览原型并组织 6 名同学试用。\n\n"
        "## 技能\n\n- Figma、SQL、精通Excel"
    )
    aud_sql = tailor.verify_anti_hallucination(bad_sql_md, [edu_b, dom_b, proj_b])
    assert not aud_sql["zero_hallucination_pass"], aud_sql
    assert any("sql" in s.lower() for s in aud_sql["hallucinated_skills"]), f"Negated SQL must be flagged in hallucinated_skills: {aud_sql}"
    assert any("夸大基础技能" in c for c in aud_sql["hallucinated_claims"]), f"Basic-only Excel claimed as 精通Excel must be caught: {aud_sql}"

    # 2) 动态否定边界提取：原卡写 "没有游戏赛事运营经历"，正文写 "负责游戏赛事运营" -> 无需预置正则自动拦截！
    bad_dyn_md = (
        "## 个人简介\n\n数字媒体本科生，具备交互原型设计经验。\n\n"
        "## 项目与实践经历\n\n"
        "**展览导览交互原型** [溯源: proj_b]\n\n"
        "- 用 Figma 制作导览原型并负责游戏赛事运营，组织 6 名同学试用。"
    )
    aud_dyn = tailor.verify_anti_hallucination(bad_dyn_md, [edu_b, dom_b, proj_b])
    assert not aud_dyn["zero_hallucination_pass"], aud_dyn
    assert any("游戏赛事运营" in c for c in aud_dyn["hallucinated_claims"]), aud_dyn
    print("PASS: V3.0 Stage3 #3 negated skills excluded from whitelist, basic_only escalation & general negative ledger enforced")


def test_v30_s3_unified_verify_resume_integrity_and_v2_refinement_preserves_anchors():
    card_c = {
        "meta": {"id": "exp_04_c", "title": "桌面应用回归测试练习", "category": "project", "verified_skills": ["Python"], "verified_metrics": ["17项自动化检查"]},
        "body": "- 给个人任务列表程序编写17项自动化检查，修复后17/17通过。",
    }
    ev_mat = [{
        "id": "exp_04_c",
        "title": "桌面应用回归测试练习",
        "depth_budget": "concise",
        "must_include_evidence": "编写17项自动化检查",
        "must_include_anchors": ["17项自动化检查"],
    }]
    v1_good = (
        "## 个人简介\n\n电子信息毕业生，具备软件自动化回归测试与问题复现经验。\n\n"
        "## 项目与实践经历\n\n"
        "**桌面应用回归测试练习** [溯源: exp_04_c]\n\n"
        "- 使用 Python 编写 17 项自动化检查，修复输入校验缺陷。"
    )
    v2_dropped_anchor = (
        "## 个人简介\n\n电子信息毕业生，具备软件自动化回归测试与问题复现经验。\n\n"
        "## 项目与实践经历\n\n"
        "**桌面应用回归测试练习** [溯源: exp_04_c]\n\n"
        "- 使用 Python 编写自动化测试并修复输入校验缺陷。"
    )
    # 模拟 V2 精修把 17项自动化检查 删掉，且修复器也没补回 -> anti_hallucination_audit["integrity_pass"] 必须为 False！
    with patch("src.tailor.call_llm", return_value={
        "text": v2_dropped_anchor, "prompt_tokens": 100, "completion_tokens": 80, "total_tokens": 180,
        "latency_sec": 0.8, "cost_usd": 0.0002, "provider": "deepseek", "model": "deepseek-chat", "fallback_used": False,
    }):
        ref_out = tailor.refine_resume_with_critique(
            v1_body_md=v1_good,
            approved_fixes=[{"issue": "句子略长", "fix": "精简措辞"}],
            source_cards=[card_c],
            jd_text="软件测试实习生",
            evidence_matrix=ev_mat,
            selected_cards=[card_c],
        )
    assert ref_out["anti_hallucination_audit"]["integrity_pass"] is False, ref_out["anti_hallucination_audit"]
    assert len(ref_out["anti_hallucination_audit"]["missing_key_evidence"]) == 1
    assert ref_out["repair_rounds"] == 2
    print("PASS: V3.0 Stage3 #4 unified verify_resume_integrity catches V2 refinement anchor loss")


def test_v30_s4_entry_eligibility_parse_failure_never_silently_passes():
    from src.eligibility import evaluate_jd_eligibility_structured

    edu = [{"meta": {"id": "e1", "title": "商学学士", "period": "2024.09–2028.06"}, "body": "本科三年级"}]
    with patch("src.eligibility.call_llm", side_effect=RuntimeError("API timeout")):
        ev, sc, st = evaluate_jd_eligibility_structured("任职要求：必须流利粤语口语，每周4天。", edu, {}, [])
    assert ev["verdict"] == "NEEDS_CONFIRMATION", f"Extraction exception must NEVER silently PASS: {ev}"
    assert any(w["type"] == "extraction_exception" for w in ev["needs_confirmation_clauses"]), ev

    with patch("src.eligibility.call_llm", return_value={"text": "NOT VALID JSON AT ALL", "cost_usd": 0.0}):
        ev2, _, _ = evaluate_jd_eligibility_structured("任职要求：必须掌握SQL。", edu, {}, [])
    assert ev2["verdict"] == "NEEDS_CONFIRMATION", ev2
    print("PASS: V3.0 Stage4 #1 entry eligibility extraction/parse failure turns into NEEDS_CONFIRMATION (0 silent PASS)")


def test_v30_s4_app_compile_and_live_export_integrity_gate():
    import ast

    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    ast.parse(app_src)
    assert "check_jd_eligibility(" not in app_src.split("def _worker_stage0")[1].split("def _worker_stage2")[0], (
        "_worker_stage0 must NOT silently fall back to legacy regex check_jd_eligibility!"
    )

    c1 = {
        "meta": {"id": "exp_1", "title": "文化馆开放日志愿", "category": "campus", "verified_skills": [], "verified_metrics": ["3次开放日"]},
        "body": "- 在3次开放日协助签到并将访客反馈转达馆员。",
    }
    c2 = {
        "meta": {"id": "exp_2", "title": "展览导览交互原型", "category": "project", "verified_skills": ["Figma"], "verified_metrics": ["6名"]},
        "body": "- 用Figma制作导览原型，组织6名同学试用。",
    }
    ev_mat = [
        {"id": "exp_1", "title": "文化馆开放日志愿", "depth_budget": "concise", "must_include_evidence": "3次开放日协助", "must_include_anchors": ["3次开放日"]},
        {"id": "exp_2", "title": "展览导览交互原型", "depth_budget": "deep", "must_include_evidence": "6名同学试用", "must_include_anchors": ["6名"]},
    ]
    full_ok = (
        "## 个人简介\n\n数字媒体本科生，具备交互原型设计与公共文化现场活动协助经验。\n\n"
        "## 项目与实践经历\n\n"
        "**展览导览交互原型** [溯源: exp_2]\n\n"
        "- 使用 Figma 制作校园展览导览原型并组织 6 名同学试用迭代文案。\n\n"
        "**文化馆开放日志愿** [溯源: exp_1]\n\n"
        "- 参与 3 次开放日现场接待签到，收集并转达访客导视反馈。"
    )
    res_ok = tailor.verify_resume_integrity(full_ok, [c1, c2], selected_cards=[c1, c2], evidence_matrix=ev_mat, language="ZH")
    assert res_ok["integrity_pass"] is True, res_ok

    # 用户编辑或精修误删了 concise 卡片中的「3次开放日」-> 导出门锁必须拦截！
    edited_drop_anchor = full_ok.replace("参与 3 次开放日现场接待签到", "参与文化馆日常现场接待签到")
    res_drop_a = tailor.verify_resume_integrity(edited_drop_anchor, [c1, c2], selected_cards=[c1, c2], evidence_matrix=ev_mat, language="ZH")
    assert res_drop_a["integrity_pass"] is False
    assert res_drop_a["missing_key_evidence"][0]["anchor"] == "3次开放日"

    # 用户编辑误删了整段 exp_1 -> 导出门锁必须拦截！
    edited_drop_card = full_ok.split("**文化馆开放日志愿**")[0]
    res_drop_c = tailor.verify_resume_integrity(edited_drop_card, [c1, c2], selected_cards=[c1, c2], evidence_matrix=ev_mat, language="ZH")
    assert res_drop_c["integrity_pass"] is False
    assert "exp_1" in res_drop_c["missing_selected_cards"]
    print("PASS: V3.0 Stage4 #2 app.py AST clean, legacy silent fallback removed & live export integrity gate unified")


def test_v301_cross_lingual_en_anchors_ratio_and_schedule_whitespace():
    # 验证中文锚点（"粤语沟通"、"86条领取登记"、"1,240次播放"、"17/17修复后通过"）在 100% 纯英文区块中精准通过，同时 "17 short videos" 依然不能冒充 "17项自动化检查"！
    en_blk_a = "Explained rules in Cantonese and verified 86 collection registrations across 2 events."
    assert tailor._anchor_present_in_text("粤语沟通", en_blk_a) is True
    assert tailor._anchor_present_in_text("86条领取登记", en_blk_a) is True

    en_blk_b = "Produced 9 original street videos reaching 1,240 views and 18 audience comments."
    assert tailor._anchor_present_in_text("1,240次播放", en_blk_b) is True
    assert tailor._anchor_present_in_text("18条实际观众评论", en_blk_b) is True

    en_blk_c = "Wrote 17 automated checks; 14/17 passed initially, reaching 17/17 after bug fixes."
    assert tailor._anchor_present_in_text("17/17修复后通过", en_blk_c) is True
    assert tailor._anchor_present_in_text("17项自动化检查", "Produced 17 short videos on social media.") is False

    # 验证原卡写 "每周固定3天" 时，正文带空格写 "每周固定 3 天" 不误报，但篡改为 "每周固定 5 天" 立即拦截！
    dom_b = {
        "meta": {"id": "dom_b", "title": "到岗与兴趣", "category": "domain_profile", "verified_skills": [], "verified_metrics": ["3个月", "3天"]},
        "body": "- 最早2027年1月10日，只可连续3个月至4月9日，每周固定3天；真实兴趣为城市街景摄影。",
    }
    proj_b = {
        "meta": {"id": "p_b", "title": "展览原型", "category": "project", "verified_skills": ["Figma"], "verified_metrics": ["6名"]},
        "body": "- 用Figma制作原型并组织6名同学试用。",
    }
    ok_md = (
        "## 个人简介\n\n数字媒体本科生，每周固定 3 天可出勤，连续 3 个月。\n\n"
        "## 项目与实践经历\n\n"
        "**展览原型** [溯源: p_b]\n\n"
        "- 用 Figma 制作原型并组织 6 名同学试用。"
    )
    assert tailor.verify_anti_hallucination(ok_md, [dom_b, proj_b])["zero_hallucination_pass"] is True

    bad_5d_md = ok_md.replace("每周固定 3 天", "每周固定 5 天")
    assert tailor.verify_anti_hallucination(bad_5d_md, [dom_b, proj_b])["zero_hallucination_pass"] is False

    # 跨语种真实兴趣（中文卡 "城市街景摄影" -> 英文 "Genuine interest in city-street photography"）不误报
    en_int_md = (
        "## Profile\n\nDigital media undergraduate with a genuine interest in city-street photography.\n\n"
        "## Projects & Practice\n\n"
        "**Exhibition Prototype** [溯源: p_b]\n\n"
        "- Built clickable Figma prototype tested with 6 students."
    )
    assert tailor.verify_anti_hallucination(en_int_md, [dom_b, proj_b], language="EN")["zero_hallucination_pass"] is True
    print("PASS: V3.0.1 #1 cross-lingual EN anchors, ratio anchors, schedule whitespace & bilingual interest verified")


def test_v301_selector_parenthetical_req_norm_and_evidence_backed_3rd_card():
    fake_cards = [
        {"file_path": "i1.md", "body": "120台传感器测试", "meta": {"id": "int1", "title": "传感器测试实习", "category": "internship", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": ["120台"]}},
        {"file_path": "p1.md", "body": "17项pytest", "meta": {"id": "p1", "title": "桌面回归测试", "category": "project", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": ["17项"]}},
        {"file_path": "c1.md", "body": "4次实验课协助与1页说明", "meta": {"id": "c_lab", "title": "实验室设备支持", "category": "campus", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": ["4次", "1页"]}},
        {"file_path": "w1.md", "body": "无关构想", "meta": {"id": "w_unmatched", "title": "配网概念稿", "category": "project", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
    ]
    evals = [
        {"id": "int1", "tier": "strong", "relevance_score": 9, "action_match_score": 9, "matched_requirements": ["测试日志维护", "跨团队交接"], "must_include_evidence": "120台", "must_include_anchors": ["120台"], "suggested_order_reason": "核心"},
        {"id": "p1", "tier": "strong", "relevance_score": 8, "action_match_score": 8, "matched_requirements": ["测试日志维护", "复现文档"], "must_include_evidence": "17项", "must_include_anchors": ["17项"], "suggested_order_reason": "核心"},
        {"id": "c_lab", "tier": "borderline", "relevance_score": 7, "action_match_score": 7, "matched_requirements": ["复现文档"], "must_include_evidence": "4次实验课与1页操作说明", "must_include_anchors": ["4次", "1页"], "suggested_order_reason": "真实文档证据"},
        {"id": "w_unmatched", "tier": "borderline", "relevance_score": 4, "action_match_score": 4, "matched_requirements": [], "must_include_evidence": "", "must_include_anchors": [], "suggested_order_reason": "无命中需求"},
    ]
    mock_obj = json.dumps({
        "jd_core_requirements": ["测试日志维护（记录异常）", "复现文档（撰写操作说明）", "跨团队交接（支持工程师）"],
        "evaluations": evals,
    }, ensure_ascii=False)
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "技术运营助理 JD", provider="gemini-lite")
    sel_ids = {c["id"] for c in out["candidates"] if c["selected"]}
    assert sel_ids == {"int1", "p1", "c_lab"}, f"Expected 3 evidence-backed cards (without 0-req w_unmatched), got {sel_ids}"
    assert out["opportunity_fit"]["coverage_ratio"] == 1.0, out["opportunity_fit"]
    print("PASS: V3.0.1 #2 parenthetical requirement normalization & 3rd evidence-backed card retained without 0-req padding")


def test_v31_action_transferability_retains_cross_industry_proof_without_keyword_padding():
    # V3.1 测试 1：跨行业动作可迁移（如 17项自动化检查/修复 证明售后异常排查复现；社区86条登记与现场问答证明知识库答疑）应被保留，
    # 而仅有表面关键词、action_match_score 低且无 transfer_proof 的弱卡绝不硬凑！
    fake_cards = [
        {"file_path": "i1.md", "body": "120台传感器测试", "meta": {"id": "int1", "title": "硬件测试实习", "category": "internship", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": ["120台"]}},
        {"file_path": "c1.md", "body": "4次实验课协助与1页说明", "meta": {"id": "c_lab", "title": "实验室设备支持", "category": "campus", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": ["4次", "1页"]}},
        {"file_path": "p_qa.md", "body": "17项自动化检查，14/17修复至17/17", "meta": {"id": "exp_04_c", "title": "桌面应用回归测试", "category": "project", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": ["Python"], "verified_metrics": ["17项", "17/17"]}},
        {"file_path": "w_kw.md", "body": "课堂概念稿，提及硬件产品", "meta": {"id": "w_keyword_only", "title": "配网概念稿", "category": "project", "org": "C", "role": "R", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": []}},
    ]
    evals = [
        {"id": "int1", "tier": "strong", "relevance_score": 8, "action_match_score": 8, "matched_requirements": ["异常问题记录与排查"], "transfer_proof": "直接硬件异常排查", "must_include_evidence": "120台", "must_include_anchors": ["120台"], "suggested_order_reason": "直接相关"},
        {"id": "c_lab", "tier": "borderline", "relevance_score": 6, "action_match_score": 7, "matched_requirements": ["用户问题解答与说明整理"], "transfer_proof": "现场答疑并整理1页说明", "must_include_evidence": "4次实验课与1页说明", "must_include_anchors": ["4次", "1页"], "suggested_order_reason": "可迁移答疑与文档"},
        {"id": "exp_04_c", "tier": "borderline", "relevance_score": 4, "action_match_score": 8, "matched_requirements": [], "transfer_proof": "17项自动化检查与14/17修复至17/17直接证明系统化复现与回归验证能力", "must_include_evidence": "17项自动化检查及14/17到17/17修复", "must_include_anchors": ["17项自动化检查", "17/17"], "suggested_order_reason": "跨场景动作强可迁移"},
        {"id": "w_keyword_only", "tier": "borderline", "relevance_score": 4, "action_match_score": 3, "matched_requirements": [], "transfer_proof": "", "must_include_evidence": "", "must_include_anchors": [], "suggested_order_reason": "仅表面词重叠，无实操证据"},
    ]
    mock_obj = json.dumps({
        "jd_core_requirements": ["异常问题记录与排查", "用户问题解答与说明整理"],
        "evaluations": evals,
    }, ensure_ascii=False)
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(fake_cards, "硬件产品售后异常运营实习生", provider="gemini-lite")
    sel_ids = {c["id"] for c in out["candidates"] if c["selected"]}
    assert sel_ids == {"int1", "c_lab", "exp_04_c"}, f"Expected transferable action proof exp_04_c retained and keyword-only w_keyword_only excluded, got {sel_ids}"
    print("PASS: V3.1 #1 action-transferability retains verifiable cross-industry proof without keyword-only padding")


def test_v31_ungrounded_effects_and_jd_mirroring_blocked_while_real_qualitative_outcomes_allowed():
    # V3.1 测试 2：拦截原卡无依据的效果断言（减少重复答疑/供后续直接取用/剔除无效问卷）与 JD 独有动作反抄（注明调查局限），
    # 同时绝不误杀真实的定性交付物、已记录反馈、用途，以及 org｜title 标题匹配与 "6 classmates"！
    card_survey = {
        "meta": {"id": "exp_06_a", "title": "校园餐饮满意度问卷分析", "category": "project", "org": "模拟高校甲", "verified_skills": ["Excel"], "verified_metrics": ["186份"]},
        "body": "- 回收186份问卷并整理4类高频意见；课程展示中老师认可计算口径清晰。\n- 仅限课程内部分析，未开展商业落地。",
    }
    card_lab = {
        "meta": {"id": "exp_06_c", "title": "电子实验室新生设备使用支持", "category": "campus", "org": "模拟高校丙", "verified_skills": [], "verified_metrics": ["4次", "1页"]},
        "body": "- 协助4次本科实验课设备接入，整理1页中文设备使用说明；未负责供应商沟通。",
    }
    card_proto = {
        "meta": {"id": "exp_04_b", "title": "展览导览交互原型", "category": "project", "org": "模拟高校乙", "verified_skills": ["Figma"], "verified_metrics": ["6名"]},
        "body": "- 用Figma制作原型并组织6名同学试用，收集界面反馈并修订按钮文案。",
    }
    jd_h04 = "任职要求：协助整理消费者问卷数据，撰写调研小结并注明调查局限，提炼高频意见。"

    # 1) 反例：无依据定性效果 + 反抄 JD「注明调查局限」-> 必须全部拦截！
    bad_effects_md = (
        "## 个人简介\n\n具备问卷数据分析与实验室设备协助经验，擅长整理结构化记录。\n\n"
        "## 项目与实践经历\n\n"
        "**模拟高校甲｜校园餐饮满意度问卷分析** [溯源: exp_06_a]\n\n"
        "- 回收 186 份问卷，剔除无效问卷并整理 4 类高频意见，报告注明调查局限。\n\n"
        "**模拟高校丙｜电子实验室新生设备使用支持（协助员）** [溯源: exp_06_c]\n\n"
        "- 协助 4 次实验课设备接入，整理 1 页中文设备使用说明以减少重复答疑，供后续课程直接取用。"
    )
    aud_bad = tailor.verify_anti_hallucination(bad_effects_md, [card_survey, card_lab], jd_text=jd_h04)
    assert not aud_bad["zero_hallucination_pass"], aud_bad
    claims_joined = " | ".join(aud_bad["hallucinated_claims"])
    assert "剔除无效问卷" in claims_joined, aud_bad
    assert "注明调查局限" in claims_joined, aud_bad
    assert "减少重复答疑" in claims_joined, aud_bad
    assert "直接取用" in claims_joined, aud_bad

    # 2) 正例：真实定性交付物 + 已记录反馈 + 诚实职责归属 + org｜title 标题格式 -> 必须 100% 干净通过！
    good_qual_md = (
        "## 个人简介\n\n具备问卷数据分析与实验室设备协助经验，擅长整理结构化记录。\n\n"
        "## 项目与实践经历\n\n"
        "**模拟高校甲｜校园餐饮满意度问卷分析** [溯源: exp_06_a]\n\n"
        "- 回收 186 份问卷并整理 4 类高频意见，课程汇报中老师认可计算口径清晰。\n\n"
        "**模拟高校丙｜电子实验室新生设备使用支持（协助员）** [溯源: exp_06_c]\n\n"
        "- 协助 4 次实验课设备接入并整理 1 页中文设备使用说明；供应商沟通由主管负责。"
    )
    aud_good = tailor.verify_anti_hallucination(good_qual_md, [card_survey, card_lab], jd_text=jd_h04)
    assert aud_good["zero_hallucination_pass"] is True, f"Legitimate qualitative deliverables/feedback/attribution must PASS cleanly: {aud_good}"

    # 3) 验证 org｜title 标题匹配 & "6 classmates" 锚点兼容
    assert tailor._match_title_card_ids("**模拟高校丙｜电子实验室新生设备使用支持（协助员）**", [card_lab]) == ["exp_06_c"]
    assert tailor._anchor_present_in_text("6名同学试用", "Tested the clickable Figma prototype with 6 classmates.") is True
    print("PASS: V3.1 #2 ungrounded qualitative effects & JD duty mirroring blocked while real deliverables/feedback/org|title/classmates pass")


def test_v311_transferable_internship_protected_against_cross_industry_skip():
    # V3.1.1 测试 1：H12_SYN_B 复现——候选人仅有 1 段文创空间实习（含现场问答与后台数据记录），
    # 即使 LLM 保守判为 skip 且给分 3–4，只要未命中 not_for 且具可迁移职场动作，绝不可误删整段实习！
    # 同时，真正 0 迁移价值的低分实习（tier=skip, rel=1, act=1）与命中 not_for 的实习依然严格跳过！
    cards = [
        {"file_path": "i_b.md", "body": "协助两次活动现场签到与问答；通过账号后台记录播放评论和关注数。", "meta": {"id": "exp_03_b_int", "title": "社区文创咖啡馆内容助理", "category": "internship", "org": "文创空间乙", "role": "助理", "is_core": False, "not_for": [], "verified_skills": ["Photoshop"], "verified_metrics": ["84名关注者"]}},
        {"file_path": "p_b.md", "body": "Figma原型6名同学试用", "meta": {"id": "exp_05_b_proj", "title": "展览导览交互原型", "category": "project", "org": "高校乙", "role": "成员", "is_core": False, "not_for": [], "verified_skills": ["Figma"], "verified_metrics": ["6名"]}},
        {"file_path": "c_b.md", "body": "3次开放日收集反馈转达馆员", "meta": {"id": "exp_06_b_camp", "title": "文化馆开放日志愿", "category": "campus", "org": "文化馆", "role": "志愿者", "is_core": False, "not_for": [], "verified_skills": [], "verified_metrics": ["3次"]}},
    ]
    evals = [
        {"id": "exp_03_b_int", "tier": "skip", "relevance_score": 2, "action_match_score": 4, "matched_requirements": [], "transfer_proof": "现场问答与后台数据记录可迁移至一线支持", "must_include_evidence": "两次活动现场问答与后台记录", "must_include_anchors": [], "suggested_order_reason": "跨行业实习"},
        {"id": "exp_05_b_proj", "tier": "strong", "relevance_score": 7, "action_match_score": 8, "matched_requirements": ["用户问题定位"], "transfer_proof": "试用观察定位文案问题", "must_include_evidence": "6名同学试用", "must_include_anchors": ["6名"], "suggested_order_reason": "核心项目"},
        {"id": "exp_06_b_camp", "tier": "strong", "relevance_score": 7, "action_match_score": 7, "matched_requirements": ["异常反馈传递"], "transfer_proof": "收集访客反馈转达馆员", "must_include_evidence": "3次开放日", "must_include_anchors": ["3次"], "suggested_order_reason": "现场反馈"},
    ]
    mock_obj = json.dumps({"jd_core_requirements": ["用户问题定位", "异常反馈传递"], "evaluations": evals}, ensure_ascii=False)
    with patch("src.selector.call_llm", return_value={"text": mock_obj, "model": "mock", "cost_usd": 0.0, "fallback_used": False}):
        out, _ = selector.score_and_tier_experiences(cards, "售后异常协助实习生", provider="gemini-lite")
    sel_ids = {c["id"] for c in out["candidates"] if c["selected"]}
    assert "exp_03_b_int" in sel_ids, f"Transferable workplace internship must NOT be silently dropped! Got {sel_ids}"
    assert len(sel_ids) == 3
    print("PASS: V3.1.1 #1 transferable workplace internship protected from cross-industry skip")


def test_v311_semantic_fact_grounding_triggers_repair_and_clears_fabricated_deliverables():
    # V3.1.1 测试 2：验证逐句语义事实核验捕获正则无法穷举的「虚构观察记录表/问题清单」与「排查→解决」偷换，
    # 自动触发返修并合并入 guardrail["semantic_violations"]，修完后归 0 通过；同时验证 EN 跨卡标题不误报！
    card_proto = {
        "meta": {"id": "exp_05_b", "title": "校园展览导览交互原型", "category": "project", "verified_skills": ["Figma"], "verified_metrics": ["6名"]},
        "body": "- 用Figma制作导览原型，组织6名同学试用，4/6无需提示完成任务，修订入口按钮文案。",
    }
    bad_v1 = (
        "## 个人简介\n\n数字媒体本科生，具备交互原型测试经验。\n\n"
        "## 项目与实践经历\n\n"
        "**校园展览导览交互原型** [溯源: exp_05_b]\n\n"
        "- 用 Figma 搭建原型并设计观察记录表，组织 6 名同学试用，完成文案修订并留存问题清单。"
    )
    fixed_v1 = (
        "## 个人简介\n\n数字媒体本科生，具备交互原型测试经验。\n\n"
        "## 项目与实践经历\n\n"
        "**校园展览导览交互原型** [溯源: exp_05_b]\n\n"
        "- 用 Figma 搭建导览原型并组织 6 名同学试用，4/6 无需提示完成任务，据此修订入口按钮文案。"
    )
    sem_fail_json = json.dumps({
        "violations": [
            {"claim": "设计观察记录表", "issue_type": "fabricated_deliverable", "reason": "原卡未提及观察记录表", "fix": "删除观察记录表"},
            {"claim": "留存问题清单", "issue_type": "fabricated_deliverable", "reason": "原卡未提及问题清单", "fix": "删除问题清单"},
        ]
    }, ensure_ascii=False)
    sem_ok_json = '{"violations": []}'

    seq = [
        {"text": bad_v1, "prompt_tokens": 100, "completion_tokens": 80, "total_tokens": 180, "latency_sec": 1.0, "cost_usd": 0.0005, "provider": "deepseek", "model": "deepseek-chat"},
        {"text": sem_fail_json, "prompt_tokens": 90, "completion_tokens": 40, "total_tokens": 130, "latency_sec": 0.8, "cost_usd": 0.0001, "provider": "gemini-lite", "model": "gemini-2.5-flash-lite"},
        {"text": fixed_v1, "prompt_tokens": 110, "completion_tokens": 80, "total_tokens": 190, "latency_sec": 1.0, "cost_usd": 0.0005, "provider": "deepseek", "model": "deepseek-chat"},
        {"text": sem_ok_json, "prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100, "latency_sec": 0.6, "cost_usd": 0.0001, "provider": "gemini-lite", "model": "gemini-2.5-flash-lite"},
    ]
    with patch("src.tailor.call_llm", side_effect=seq):
        res = tailor.tailor_resume_md(
            selected_cards=[card_proto],
            education_cards=[],
            jd_text="售后异常协助实习生",
            language="ZH",
            provider="deepseek",
            enable_semantic_audit=True,
        )
    assert res["repair_rounds"] == 1, res
    assert res["anti_hallucination_audit"]["integrity_pass"] is True, res["anti_hallucination_audit"]
    assert "观察记录表" not in res["resume_body_md"] and "问题清单" not in res["resume_body_md"]
    assert res["stats"]["total_tokens"] == 600

    # 验证 EN 跨卡标题不串区误报（exp_05_a 明确 "没有满意度调查"，exp_06_a 正是 "Bus Stop Service Satisfaction Survey"）
    c_comm = {"meta": {"id": "exp_05_a", "title": "社区食品领取活动支持", "category": "campus", "verified_skills": [], "verified_metrics": ["86条"]}, "body": "- 核对86条登记；未策划活动、没有满意度调查。"}
    c_bus = {"meta": {"id": "exp_06_a", "title": "公交站服务满意度调查", "category": "project", "verified_skills": [], "verified_metrics": ["52份"]}, "body": "- 开展公交站服务满意度调查，清洗52份有效问卷。"}
    en_no_tag = (
        "## Profile\n\nUndergraduate experienced in community registration support and survey analysis.\n\n"
        "## Projects & Practice\n\n"
        "**Simulated University A｜Bus Stop Service Satisfaction Survey**\n\n"
        "- Cleaned 52 valid questionnaires and categorized 3 complaint themes.\n\n"
        "**Simulated Community Center｜Volunteer Data Support**\n\n"
        "- Verified 86 registration entries across 2 events."
    )
    aud_en = tailor.verify_anti_hallucination(en_no_tag, [c_comm, c_bus], language="EN")
    assert aud_en["zero_hallucination_pass"] is True, f"EN other-card positive title must NOT false-trigger local negative boundary: {aud_en}"
    print("PASS: V3.1.1 #2 semantic fact verifier catches fabricated deliverables & triggers clean auto-repair + EN cross-card title false positive fixed")


if __name__ == "__main__":
    test_p0_empty_and_truncated_resume_rejected()
    test_p0_cross_card_number_swap_caught()
    test_p1_ephemeral_gap_notes_not_false_positive()
    test_p1_skip_internship_not_auto_selected()
    test_p1_fabricated_url_blocked_in_research()
    test_p2_merge_llm_stats_accurate()
    test_arch1_ungrounded_interest_fabrication_caught()
    test_arch2_preflight_eligibility_check()
    test_arch3_cross_vendor_fallback_honestly_flagged()
    test_v141_h3_heading_and_mismatched_source_tag_caught()
    test_v141_ephemeral_skill_in_v1_tailor_not_false_positive()
    test_v141_mixed_valid_and_fake_url_same_line_blocked()
    test_v141_soft_preferences_not_flagged_as_hard_eligibility_blocks()
    test_v142_mixed_right_and_wrong_source_tags_caught()
    test_v142_cohort_range_2025_to_2027_accepts_2026()
    test_v142_relative_redirect_urls_filtered_and_unwrapped()
    test_v15_missing_selected_card_caught_and_repaired()
    test_v16_dynamic_selection_and_evidence_matrix()
    test_v16_simulation_to_actual_distortion_caught()
    test_v16_ownership_escalation_caught()
    test_v20_exemplar_library_covers_all_roles_bilingually()
    test_v20_exemplars_zero_contamination_no_foreign_numbers_or_skills()
    test_v20_rubric_guidance_injects_role_exemplars()
    test_v20_ungrounded_method_buzzword_caught()
    test_v201_third_strong_internship_selected()
    test_v201_profile_ownership_escalation_caught()
    test_v21_eligibility_six_boundaries()
    test_v21_en_seconds_regex_no_false_positive()
    test_v21_en_ownership_and_rf_causal_confusion_caught()
    test_v21_en_translated_card_not_false_missing_and_key_evidence_gate()
    test_v211_weekly_days_per_week_caught()
    test_v211_cantonese_proficiency_beginner_unknown_songs_vs_fluent()
    test_v22_structured_eligibility_and_or_and_three_states()
    test_v23_campus_evidence_not_banned_and_requirement_coverage_selected()
    test_v23_en_mixed_chinese_caught_and_clean_en_passes()
    test_v23_negative_boundary_contradiction_caught()
    test_v30_s1_negative_basic_unknown_conflict_skill_states()
    test_v30_s1_ielts7_does_not_imply_fluent_spoken_english_and_merged_neg_lang()
    test_v30_s1_empty_schema_and_missing_hard_clause_coverage_audit()
    test_v30_s1_nested_and_or_end_date_and_final_year()
    test_v30_s1_explicit_no_remote_and_ai_vs_retail_major_boundary()
    test_v30_s2_coverage_first_swaps_in_unique_evidence_over_five_redundant_strong()
    test_v30_s2_no_forced_four_card_padding_on_weak_unmatched_cards()
    test_v30_s3_key_evidence_card_scoped_unit_bound_and_concise_included()
    test_v30_s3_en_single_chinese_char_caught()
    test_v30_s3_negative_skill_not_whitelisted_and_general_polarity_ledger()
    test_v30_s3_unified_verify_resume_integrity_and_v2_refinement_preserves_anchors()
    test_v30_s4_entry_eligibility_parse_failure_never_silently_passes()
    test_v30_s4_app_compile_and_live_export_integrity_gate()
    test_v301_cross_lingual_en_anchors_ratio_and_schedule_whitespace()
    test_v301_selector_parenthetical_req_norm_and_evidence_backed_3rd_card()
    test_v31_action_transferability_retains_cross_industry_proof_without_keyword_padding()
    test_v31_ungrounded_effects_and_jd_mirroring_blocked_while_real_qualitative_outcomes_allowed()
    test_v311_transferable_internship_protected_against_cross_industry_skip()
    test_v311_semantic_fact_grounding_triggers_repair_and_clears_fabricated_deliverables()
    print("\nALL 55 V3.1.1 REGRESSION TESTS PASSED!")
