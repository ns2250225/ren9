"""期望值 EV：计算、判断、防冷建议，及其对预测输出与组合优化的影响。"""
import pytest

from conftest import make_schedule
from ren9 import ev, optimizer, predict
from ren9.common import OUTCOME_ZH

TD_ELO = {"ref_date": "2026-11-25",
          "teams": {"home": {"elo": {"value": 1750}}, "away": {"elo": {"value": 1600}}}}


def _set_settings(monkeypatch, **ev_overrides):
    """在测试里临时改 settings.yaml 的 ev 段（不动磁盘文件）。"""
    from ren9 import common

    cfg = common.load_yaml("settings.yaml")
    cfg.setdefault("ev", {}).update(ev_overrides)
    monkeypatch.setitem(common._CONFIG_CACHE, str(common.CONFIG_DIR / "settings.yaml"), cfg)


def _set_model_weights(monkeypatch, learned: dict | None = None, **ensemble_overrides):
    """在测试里临时改 model_weights.yaml 的 ensemble 段，并可注入一份回测学习结果（不动磁盘文件）。"""
    from ren9 import common

    cfg = common.load_yaml("model_weights.yaml")
    cfg["ensemble"].update(ensemble_overrides)
    cfg["ensemble"]["learned"] = learned
    monkeypatch.setitem(common._CONFIG_CACHE, str(common.CONFIG_DIR / "model_weights.yaml"), cfg)


# 回测学到的结果：有赔率时自建模型指数为 0（最终概率只由市场决定），无赔率时只用自建模型
LEARNED = {"method": "log_linear", "weights": {"elo": 0.0, "poisson": 0.0, "dixon_coles": 0.0, "market": 1.093},
           "bias": {"win": 0.0, "draw": 0.08, "loss": 0.0}, "samples": 14680, "source": "test",
           "no_market": {"weights": {"elo": 0.8, "poisson": 0.12, "dixon_coles": 0.08}, "bias": None}}


# ---------- 计算与判断 ----------

def test_ev_math_fair_and_with_margin():
    p = {"win": 0.50, "draw": 0.30, "loss": 0.20}
    market = {"fair_probability": {"home": 0.45, "draw": 0.30, "away": 0.25}}
    sources = [{"source": "sporttery_jc_had", "kind": "official", "label": "竞彩官方胜平负",
                "odds": {"home": 2.10, "draw": 3.30, "away": 3.80}, "overround": 0.12}]
    r = ev.compute(p, market, sources)
    assert r["ev_fair"]["win"] == pytest.approx(0.50 / 0.45 - 1, abs=1e-3)
    assert r["ev_odds"]["win"] == pytest.approx(0.50 * 2.10 - 1, abs=1e-3)
    assert r["top_pick"] == "win" and r["top_ev"] == r["ev_fair"]["win"]
    assert r["verdict"] == "strong_positive" and "倾向单选" in r["verdict_zh"]
    assert r["odds_source"] == "竞彩官方胜平负"


def test_negative_ev_verdict_and_cold_pick():
    p = {"win": 0.40, "draw": 0.30, "loss": 0.30}
    market = {"fair_probability": {"home": 0.50, "draw": 0.28, "away": 0.22}}
    r = ev.compute(p, market, [])
    assert r["verdict"] == "negative" and "双选防冷" in r["verdict_zh"]
    assert r["cold_pick"]["outcome"] == "loss" and r["cold_pick"]["outcome_zh"] == "负"
    assert r["cold_pick"]["ev"] == pytest.approx(0.30 / 0.22 - 1, abs=1e-3)
    assert r["ev_odds"] is None and r["odds_source"] is None      # 没有来源就不给含水位EV


def test_no_market_means_no_ev_not_a_guess():
    r = ev.compute({"win": 0.5, "draw": 0.3, "loss": 0.2}, None, [])
    assert r["ev_fair"] is None and r["ev_odds"] is None and r["verdict"] == "unknown"
    assert "无法计算" in r["verdict_zh"]


def test_official_odds_preferred_over_sharper_commercial():
    sources = [{"source": "c500_avg", "kind": "commercial", "label": "500平均欧赔",
                "odds": {"home": 1.9, "draw": 3.4, "away": 4.0}, "overround": 0.05},
               {"source": "sporttery_jc_had", "kind": "official", "label": "竞彩官方",
                "odds": {"home": 2.4, "draw": 3.3, "away": 3.9}, "overround": 0.13}]
    r = ev.compute({"win": 0.5, "draw": 0.3, "loss": 0.2}, None, sources)
    assert r["ev_odds"]["win"] == pytest.approx(0.5 * 2.4 - 1, abs=1e-6)   # 用官方 2.40 而不是更低的 1.90
    assert r["odds_source"] == "竞彩官方"


def test_lambda_for_shifts_with_ev_and_clamps():
    cfg = ev.config()
    assert ev.lambda_for(None, 0.25, cfg) == 0.25                 # 无 EV 用基础 λ
    low = ev.lambda_for({"top_ev": -0.10}, 0.25, cfg)
    assert low < 0.25                                             # 负EV更愿意双选
    assert ev.lambda_for({"top_ev": 0.10}, 0.25, cfg) == 0.25     # 正EV默认不抬升 λ（lambda_positive_scale=0）
    old_cfg = {**cfg, "lambda_positive_scale": 1.0}               # 设 1.0 恢复对称的原行为
    assert ev.lambda_for({"top_ev": 0.10}, 0.25, old_cfg) > 0.25
    assert ev.lambda_for({"top_ev": -1.0}, 0.25, cfg) == cfg["lambda_min"]
    assert ev.lambda_for({"top_ev": 9.0}, 0.25, old_cfg) == cfg["lambda_max"]


def test_boosted_value_only_lifts_positive_ev():
    base = ev.boosted_value(0.40, 0.40, 0.0, None, 0.5)
    assert ev.boosted_value(0.40, 0.40, 0.0, -0.10, 0.5) == pytest.approx(base)   # 负EV不加成
    assert ev.boosted_value(0.40, 0.40, 0.0, 0.20, 0.5) == pytest.approx(base * 1.1)
    assert ev.boosted_value(0.40, 0.40, 0.0, 0.20, 0.0) == pytest.approx(base)    # 权重 0 = 关闭


# ---------- 预测阶段集成 ----------

def test_predict_ev_positive_when_model_more_confident_than_market():
    """Elo 明显看好主队 + 市场只有五成：集成概率高于市场 → 首选强正EV。"""
    od = {"market": {"fair_probability": {"home": 0.5038, "draw": 0.2741, "away": 0.2221},
                     "sources_used": ["sporttery_jc_had"]},
          "sources": [{"source": "sporttery_jc_had", "kind": "official", "label": "竞彩官方",
                       "odds": {"home": 2.0, "draw": 3.3, "away": 3.9}, "overround": 0.13}]}
    r = predict.predict_match(make_schedule()["matches"][0], TD_ELO, od, True)
    assert r["status"] == "ok" and r["prediction"] == "WIN"
    ev_out = r["ev"]
    assert ev_out["top_pick"] == "win" and ev_out["verdict"] == "strong_positive"
    assert ev_out["top_ev"] == ev_out["ev_fair"]["win"] > 0
    assert ev_out["ev_odds"]["win"] == pytest.approx(r["probabilities"]["win"] * 2.0 - 1, abs=1e-3)


def test_predict_ev_near_zero_when_model_equals_market():
    """只有市场模型时集成概率 = 市场去水概率，EV 应接近 0（不虚构价值）。"""
    od = {"market": {"fair_probability": {"home": 0.5038, "draw": 0.2741, "away": 0.2221},
                     "sources_used": ["sporttery_jc_had"]}, "sources": [{}]}
    r = predict.predict_match(make_schedule()["matches"][0], None, od, True)
    assert r["status"] == "ok" and r["models_used"] == ["market"]
    ev_out = r["ev"]
    assert ev_out["top_pick"] == "win"
    assert all(abs(v) < 1e-3 for v in ev_out["ev_fair"].values())


def test_predict_without_market_marks_ev_unknown():
    """有模型（Elo）但没有赔率：照常出概率，EV 如实标记为无法计算。"""
    r = predict.predict_match(make_schedule()["matches"][0], TD_ELO, {"sources": []}, True)
    assert r["status"] == "ok" and "elo" in r["models_used"]
    assert r["ev"]["verdict"] == "unknown" and r["ev"]["ev_fair"] is None
    assert "无法计算" in r["ev"]["verdict_zh"]


def test_predict_without_any_model_has_no_ev():
    r = predict.predict_match(make_schedule()["matches"][0], None, None, True)
    assert r["status"] == "no_prediction" and "ev" not in r


def test_min_model_share_puts_self_built_models_back_into_matches_with_odds(monkeypatch):
    """回测学习结果里自建模型指数为 0 时 EV 几乎为 0；min_model_share 抬高份额后，EV 反映自建模型与赔率的分歧。"""
    od = {"market": {"fair_probability": {"home": 0.5038, "draw": 0.2741, "away": 0.2221},
                     "sources_used": ["sporttery_jc_had"]}, "sources": []}
    _set_model_weights(monkeypatch, LEARNED, min_model_share=0.0)
    pure = predict.predict_match(make_schedule()["matches"][0], TD_ELO, od, True)
    assert pure["weights_used"] == {"market": 1.0} and abs(pure["ev"]["top_ev"]) < 0.01
    assert "min_model_share" not in pure["ensemble_weights_source"]

    _set_model_weights(monkeypatch, LEARNED, min_model_share=0.5)
    cfg = predict.ensemble_config()
    assert sum(cfg["weights"].values()) == pytest.approx(1.093)            # 总指数不变
    assert cfg["weights"]["market"] == pytest.approx(0.5465)
    assert cfg["weights"]["elo"] == pytest.approx(0.5465 * 0.8)            # 内部按无赔率时学到的比例分配
    assert cfg["no_market"] == LEARNED["no_market"]                        # 无赔率的参数不受影响
    mixed = predict.predict_match(make_schedule()["matches"][0], TD_ELO, od, True)
    assert mixed["weights_used"]["elo"] > 0.4 and mixed["ev"]["top_ev"] > 0.05
    assert "min_model_share" in mixed["ensemble_weights_source"]


def test_min_model_share_does_not_change_matches_without_odds(monkeypatch):
    outs = []
    for share in (0.0, 0.5):
        _set_model_weights(monkeypatch, LEARNED, min_model_share=share)
        outs.append(predict.predict_match(make_schedule()["matches"][0], TD_ELO, {"sources": []}, True))
    assert outs[0]["probabilities"] == outs[1]["probabilities"]
    assert outs[1]["weights_used"] == {"elo": 1.0}            # 仍用无赔率时回测学习的那套参数


def test_history_eval_shows_ev_check_and_simulation_comparisons():
    """报告的历史评估摘要有默认配置一行、EV 检验表和真实期次回测；解读只给判断标准，不写死结论。"""
    from ren9 import report
    from ren9.common import data_dir, write_json

    m = {"n": 10, "accuracy": 0.5, "brier": 0.6, "log_loss": 1.0, "rps": 0.2}
    sim = {"period_range": ["26077", "26176"], "periods_simulated": 2, "periods_skipped": 0,
           "strategies": {"balanced": {"periods": 2, "hits": 1, "hit_rate": 0.5, "avg_bets": 24.0,
                                       "cost": 96.0, "payout_after_tax": 300.0, "roi": 2.125}},
           "coverage": {"matches_total": 28, "matches_replayed": 24}}
    write_json(data_dir() / "history" / "backtest_summary.json", {
        "leagues": ["E0"], "test_range": ["2025-01-01", "2026-01-01"], "holdout": {"ensemble": m, "ensemble_default": m},
        "ev_check": {"matches": 10, "top_pick": {"negative": {"n": 10, "model": 0.49, "market": 0.51, "actual": 0.52}},
                     "cold_pick": {"n": 4, "model": 0.24, "market": 0.22, "actual": 0.22}},
        "ren9_period_simulation": sim, "ren9_period_simulation_without_ev": sim})
    md = report.history_eval_md()
    assert "集成（默认配置）" in md and "EV 判断的回测检验" in md
    assert "| 负EV | 10 | 49.0% | 51.0% | 52.0% |" in md and "| 防冷候选 | 4 | 24.0% | 22.0% | 22.0% |" in md
    assert "任九真实期次回测（官方赛单第 26077 ~ 26176 期，可回放 2 期" in md
    assert "| 均衡 | 2 | 1（50.0%） | 24.0 | 96 | 300 | 212.5% |" in md
    assert "不带 EV 规则：均衡 1" in md and "自建模型份额 0" not in md          # 没有跑过的对照不出现


# ---------- 优化器防冷 ----------

def _clear_matches(n=8):
    return [{"seq": i + 1, "home_team": f"H{i}", "away_team": f"A{i}",
             "probabilities": {"win": 0.85, "draw": 0.10, "loss": 0.05}} for i in range(n)]


def _match(seq, probs, ev_fair):
    """构造带/不带 EV 的比赛；ev_fair 为 None 表示该场无赔率、无 EV。字段与 ev.compute 输出一致。"""
    m = {"seq": seq, "home_team": f"H{seq}", "away_team": f"A{seq}", "probabilities": dict(probs)}
    if ev_fair is not None:
        top = max(probs, key=probs.get)
        cold = max((o for o in probs if o != top), key=lambda o: ev_fair[o])
        m["ev"] = {"ev_fair": dict(ev_fair), "top_ev": ev_fair[top],
                   "verdict": "negative" if ev_fair[top] < 0 else "positive",
                   "verdict_zh": "负EV，市场比模型更不看好首选，建议双选防冷" if ev_fair[top] < 0 else "正EV",
                   "cold_pick": ({"outcome": cold, "outcome_zh": OUTCOME_ZH[cold], "ev": ev_fair[cold]}
                                 if ev_fair[cold] >= 0.05 else None)}
    return m


def test_negative_ev_match_gets_double_positive_ev_no_longer_forces_single():
    """同样的概率，首选负EV的场被双选防冷；正EV不再抬升 λ（lambda_positive_scale=0，
    与无 EV 的场一致，不再强制单选——26177 期两场强正EV单选漏掉后取消的规则）。"""
    probs = {"win": 0.55, "draw": 0.25, "loss": 0.20}
    neg = _match(9, probs, {"win": -0.10, "draw": 0.0, "loss": 0.05})
    pos = _match(9, probs, {"win": 0.10, "draw": 0.0, "loss": -0.05})
    plan_neg = optimizer.optimize(_clear_matches() + [neg], "conservative")
    plan_pos = optimizer.optimize(_clear_matches() + [pos], "conservative")
    assert plan_neg["doubles"] == 1
    by = {s["seq"]: s for s in plan_neg["selections"]}
    assert by[9]["type"] == "双选" and by[9]["top_ev"] == pytest.approx(-0.10)
    # 负EV 低于基础 λ；正EV 的 λ 等于基础 λ（不再高于）
    base_lam = plan_neg["params"]["cost_aversion"]
    assert plan_neg["selections"][8]["ev_lambda"] < base_lam
    assert plan_pos["selections"][8]["ev_lambda"] == base_lam


def test_cold_high_ev_outcome_preferred_in_double():
    """双选防冷包住高EV的冷门（客胜），而不是次概率的平局；单选仍取概率最高项。"""
    probs = {"win": 0.45, "draw": 0.28, "loss": 0.27}
    m = _match(1, probs, {"win": -0.20, "draw": 0.0, "loss": 0.40})
    plan = optimizer.optimize([m], "balanced", budget=4, max_tickets=1)
    s = plan["selections"][0]
    assert s["picks"] == ["win", "loss"] and s["type"] == "双选"
    assert s["cold_pick_zh"] == "负" and s["cold_covered"]
    assert s["ev_verdict"] == "negative" and "双选防冷" in s["ev_verdict_zh"]


def test_double_ev_weight_zero_restores_probability_ordering(monkeypatch):
    """double_ev_weight = 0 时关闭 EV 加成：双选回到按概率排序（胜平）。"""
    probs = {"win": 0.45, "draw": 0.28, "loss": 0.27}
    m = _match(1, probs, {"win": -0.20, "draw": 0.0, "loss": 0.40})
    _set_settings(monkeypatch, double_ev_weight=0.0)
    plan = optimizer.optimize([m], "balanced", budget=4, max_tickets=1)
    assert plan["doubles"] == 1 and plan["selections"][0]["picks"] == ["win", "draw"]


def test_matches_without_ev_keep_base_lambda():
    """无 EV（无赔率）的比赛用基础 λ，行为与引入 EV 之前一致。"""
    plan = optimizer.optimize(_clear_matches() + [_match(9, {"win": 0.55, "draw": 0.25, "loss": 0.20}, None)],
                              "conservative")
    assert plan["doubles"] == 1                    # 0.55→0.80 的提升 1.45 > 2^0.30，基础 λ 下仍会双选
    assert plan["selections"][8]["ev_lambda"] == plan["params"]["cost_aversion"]
    assert plan["selections"][8]["top_ev"] is None and plan["selections"][8]["ev_verdict"] is None
