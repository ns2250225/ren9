"""博冷策略：博冷场热门照买、同时包住热门翻车的冷门（每张票都包含）；其余场次照常覆盖；
预算与多票不重叠的约束不变。"""
import itertools
import math

import pytest

from conftest import PROBS_14
from ren9 import cold, optimizer, report


def _nine(market_shift: float = 0.0):
    """9 场，市场概率 = 模型概率（可让首选在市场上更热一点，模拟"大热门"）。"""
    out = []
    for i, p in enumerate(PROBS_14[:9]):
        pr = dict(zip(("win", "draw", "loss"), p))
        top = max(pr, key=pr.get)
        mk = {o: pr[o] + (market_shift if o == top else -market_shift / 2) for o in pr}
        out.append({"seq": i + 1, "home_team": f"H{i}", "away_team": f"A{i}", "probabilities": pr, "market": mk})
    return out


def _cfg(**kw):
    ps = optimizer.preset("cold")
    ps.update(kw)
    return cold.config(ps)


def test_preset_is_cold_hunting_and_other_presets_are_not():
    assert _cfg()["matches"] == 3
    for s in ("conservative", "balanced", "aggressive"):
        assert cold.config(optimizer.preset(s)) is None
        assert optimizer.optimize(_nine(), s)["cold_hunt"] is None


def test_profile_keeps_the_favourite_and_adds_the_upset():
    p = {"win": 0.55, "draw": 0.25, "loss": 0.20}
    q = {"win": 0.62, "draw": 0.24, "loss": 0.14}
    pr = cold.profile(p, q, _cfg())
    assert pr["hot"] == "win" and pr["hot_market"] == 0.62 and pr["eligible"]
    # 所包冷门 = 两个非热门结果里 p·q^-β 最高的：负 0.20/0.14^β 高于 平 0.25/0.24^β
    assert pr["upset"] == "loss" and pr["picks"] == ["win", "loss"] and pr["picks_zh"] == "胜负"
    b = _cfg()["elasticity"]
    assert pr["score"] == pytest.approx((0.20 * 0.14 ** -b) / (0.55 * 0.62 ** -b), abs=1e-4)
    # 没有赔率：热门取模型概率最高项，不虚构市场概率
    nm = cold.profile(p, None, _cfg())
    assert nm["hot"] == "win" and nm["hot_market"] is None and nm["upset_market"] is None
    # 热门不够热 / 冷门毫无机会 → 不满足候选条件
    flat = cold.profile({"win": 0.4, "draw": 0.3, "loss": 0.3}, {"win": 0.4, "draw": 0.3, "loss": 0.3}, _cfg())
    assert not flat["eligible"] and "大热门" in flat["ineligible_reason"]
    lock = cold.profile({"win": 0.88, "draw": 0.08, "loss": 0.04}, None, _cfg())
    assert not lock["eligible"] and "冷门" in lock["ineligible_reason"]


def test_alert_marks_model_market_conflict_as_high_and_exposes_reason():
    p = {"win": 0.30, "draw": 0.30, "loss": 0.40}
    q = {"win": 0.65, "draw": 0.25, "loss": 0.10}
    alert = cold.alert_profile(p, q, _cfg())
    assert alert["level"] == "HIGH"
    assert alert["market_favorite"] == "win"
    assert alert["model_top"] == "loss"
    assert alert["alert_outcome"] == "loss"
    assert "冲突" in "；".join(alert["reasons"])


def test_alert_priority_is_used_before_cold_value():
    plain = {"seq": 1, "home_team": "H1", "away_team": "A1",
             "probabilities": {"win": 0.55, "draw": 0.25, "loss": 0.20},
             "market": {"win": 0.60, "draw": 0.25, "loss": 0.15}}
    flagged = {"seq": 2, "home_team": "H2", "away_team": "A2",
               "probabilities": {"win": 0.30, "draw": 0.30, "loss": 0.40},
               "market": {"win": 0.65, "draw": 0.25, "loss": 0.10}}
    third = {"seq": 3, "home_team": "H3", "away_team": "A3",
             "probabilities": {"win": 0.50, "draw": 0.30, "loss": 0.20},
             "market": {"win": 0.55, "draw": 0.30, "loss": 0.15}}
    hunts = cold.assign([plain, flagged, third], _cfg(), 4)
    assert 1 in hunts and hunts[1]["alert_level"] == "HIGH"


def test_hunted_matches_are_favourite_plus_upset_on_every_ticket():
    matches = _nine(0.05)
    plan = optimizer.optimize(matches, "cold")
    ch = plan["cold_hunt"]
    assert ch["count"] == 3 and len(ch["matches"]) == 3
    by_seq = {m["seq"]: m for m in matches}
    for r in ch["matches"]:
        mk = by_seq[r["seq"]]["market"]
        hot = max(mk, key=mk.get)
        sel = next(s for s in plan["selections"] if s["seq"] == r["seq"])
        assert sel["cold_hunt"] and sel["type"] == "双选" and hot in sel["picks"]      # 热门照买
        assert r["upset_zh"] in sel["picks_zh"] and r["hot_zh"] != r["upset_zh"]        # 加包冷门
        for t in plan["tickets"]:                                                       # 每张票都一样
            assert next(x for x in t["selections"] if x["seq"] == r["seq"])["picks"] == sel["picks"]
    assert sum(1 for s in plan["selections"] if s["cold_hunt"]) == 3
    assert "博冷" in plan["note"]
    # 全中且至少一场热门翻车的概率 = 全中概率 × (1 − Π 热门/(热门+冷门))
    share = math.prod(by_seq[r["seq"]]["probabilities"][max(by_seq[r["seq"]]["market"], key=by_seq[r["seq"]]["market"].get)]
                      / next(s for s in plan["selections"] if s["seq"] == r["seq"])["coverage"]
                      for r in ch["matches"])
    assert ch["upset_hit_probability"] == pytest.approx(plan["hit_probability"] * (1 - share), abs=1e-5)


def test_cold_plan_respects_budget_and_tickets_are_disjoint():
    matches = _nine(0.05)
    for budget in (None, 32, 4, 2):
        plan = optimizer.optimize(matches, "cold", budget=budget)
        assert plan["bet_count"] <= plan["max_bets"]
        assert 2 ** plan["cold_hunt"]["count"] <= plan["max_bets"]          # 博冷场数受预算限制
        combos = []
        for t in plan["tickets"]:
            combos += list(itertools.product(*[s["picks"] for s in t["selections"]]))
        assert len(combos) == len(set(combos)) == plan["bet_count"]
        prob = sum(math.prod(m["probabilities"][o] for m, o in zip(matches, c)) for c in combos)
        assert plan["hit_probability"] == pytest.approx(prob, abs=1e-5)
    assert optimizer.optimize(matches, "cold", budget=2)["cold_hunt"]["count"] == 0       # 1 注：没法双选


def test_relaxed_fill_when_not_enough_big_favourites():
    flat = [{"seq": i + 1, "home_team": "H", "away_team": "A",
             "probabilities": {"win": 0.40, "draw": 0.30, "loss": 0.30},
             "market": {"win": 0.40, "draw": 0.30, "loss": 0.30}} for i in range(8)]
    flat.append({"seq": 9, "home_team": "H", "away_team": "A",
                 "probabilities": {"win": 0.70, "draw": 0.18, "loss": 0.12},
                 "market": {"win": 0.70, "draw": 0.18, "loss": 0.12}})
    hunts = cold.assign(flat, _cfg(), 128)
    assert len(hunts) == 3 and 8 in hunts and not hunts[8]["relaxed"]          # 唯一的大热门先入选
    assert sum(1 for h in hunts.values() if h["relaxed"]) == 2
    plan = optimizer.optimize(flat, "cold")
    assert plan["cold_hunt"]["relaxed"]
    md = report._cold_md(plan)
    assert "博冷场" in md and "补足" in md and "否：" in md


def test_cold_report_section_lists_hunted_matches():
    plan = optimizer.optimize(_nine(0.05), "cold")
    md = report._cold_md(plan)
    for r in plan["cold_hunt"]["matches"]:
        assert f"H{r['seq'] - 1} vs A{r['seq'] - 1}" in md
    assert "热门照买" in md
    stats = report._plan_stats({**plan, "status": "ok", "budget_source": "策略默认"})
    assert "博冷场：3 场热门照买并包冷门" in stats
    assert report._cold_md(optimizer.optimize(_nine(), "balanced")) == ""
