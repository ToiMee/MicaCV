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
    print("\nALL 17 V1.5 REGRESSION TESTS PASSED!")
