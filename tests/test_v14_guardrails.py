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
    print("\nALL 36 V2.3 REGRESSION TESTS PASSED!")
