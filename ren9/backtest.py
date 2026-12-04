"""时间切分回测（walk-forward）。

对每个联赛按周滚动：只用该周之前的比赛拟合模型，预测该周比赛；市场概率只用赛前赔率
（非收盘赔率）。全部预测按时间排序后，前 60% 用于拟合集成参数（对数线性池化的指数与偏置，
有赔率 / 无赔率各一套），后 40% 作为留出集评估。任何时候训练数据都严格早于被预测的比赛，避免数据泄漏。

任九组合的命中模拟不按"每 14 场拼一组"虚构赛单，而是用真实期次：取官方最近 100 期
14 场赛单与赛果，可回放的场次用同一套 walk-forward 概率组票、按官方奖金结算 ROI
（见 ren9/periods.py；集成参数的拟合区间完全早于期次回测范围，同样无泄漏）。
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
from scipy.optimize import minimize

from models import elo as elo_model
from models import ensemble, metrics
from models.dixon_coles import DixonColesModel
from models.poisson import PoissonModel
from ren9 import ev as ev_mod
from ren9 import form, periods as period_sim, predict
from ren9.common import data_dir, load_yaml, model_weights, now_iso, save_learned, settings, write_json
from ren9.odds import analyze
from ren9.risk import closeness
from ren9.selector import probability_score
from providers import football_data
from providers.base import ProviderError

MODELS = ("elo", "poisson", "dixon_coles", "market")


def _season_start(ref: date) -> int:
    return ref.year if ref.month >= 7 else ref.year - 1


def load_league(comp: dict, ref: date, seasons: int) -> list[dict]:
    """comp 为 competitions 配置项：fd 主联赛逐赛季下载；fd_extra（日职/美职/北欧等）为 /new/ 单文件。"""
    rows = []
    if comp.get("fd"):
        start = _season_start(ref)
        for i in range(seasons):
            y = start - i
            try:
                r, _ = football_data.league_season(comp["fd"], f"{y % 100:02d}{(y + 1) % 100:02d}", current=(i == 0))
            except ProviderError:
                continue
            rows.extend(r)
    elif comp.get("fd_extra"):
        try:
            r, _ = football_data.league_extra(comp["fd_extra"])
            cutoff = date(ref.year - seasons, ref.month, 1).isoformat()
            rows.extend(x for x in r if x["date"] >= cutoff)
        except ProviderError:
            pass
    return sorted((r for r in rows if r["date"] < ref.isoformat()), key=lambda r: r["date"])


def walk_forward(rows: list[dict], test_from: str, step_days: int = 7, window_days: int = 730) -> list[dict]:
    """返回 [{date, home, away, outcome, probs: {模型: 概率}}]。"""
    mw = model_weights()
    pc, dc, ec = mw.get("poisson", {}), mw.get("dixon_coles", {}), mw.get("elo", {})
    hfa, nu = ec.get("home_advantage", 65), ec.get("draw_nu", 0.78)
    elo = elo_model.EloRatings(ec.get("k_factor", 20), hfa, ec.get("initial_rating", 1500))
    out: list[dict] = []
    i = 0
    while i < len(rows) and rows[i]["date"] < test_from:      # 预热期只更新 Elo
        elo.update(rows[i]["home"], rows[i]["away"], rows[i]["hg"], rows[i]["ag"])
        i += 1
    while i < len(rows):
        block_start = date.fromisoformat(rows[i]["date"])
        block_end = (block_start + timedelta(days=step_days)).isoformat()
        lo = (block_start - timedelta(days=window_days)).isoformat()
        train = [r for r in rows[:i] if r["date"] >= lo]
        pm = PoissonModel(pc.get("half_life_days", 240), pc.get("shrink_matches", 4), pc.get("xg_blend", 0.4)).fit(train, block_start)
        dm = DixonColesModel(dc.get("half_life_days", 240), dc.get("ridge", 0.6)).fit(train, block_start)
        j = i
        while j < len(rows) and rows[j]["date"] < block_end:
            r = rows[j]
            probs: dict[str, dict] = {}
            if min(elo.games.get(r["home"], 0), elo.games.get(r["away"], 0)) >= 4:
                probs["elo"] = elo_model.davidson_probs(elo.get(r["home"]), elo.get(r["away"]), hfa, nu)
            for name, model in (("poisson", pm), ("dixon_coles", dm)):
                if model.fitted and min(model.matches_of(r["home"]), model.matches_of(r["away"])) >= 4:
                    p = model.predict(r["home"], r["away"])
                    if p:
                        probs[name] = p["probabilities"]
            if r.get("odds_pre"):
                f = analyze(r["odds_pre"])["fair_probability"]
                probs["market"] = {"win": f["home"], "draw": f["draw"], "loss": f["away"]}
            outcome = "win" if r["hg"] > r["ag"] else "draw" if r["hg"] == r["ag"] else "loss"
            out.append({"date": r["date"], "home": r["home"], "away": r["away"], "outcome": outcome, "probs": probs,
                        "elo": (elo.get(r["home"]), elo.get(r["away"]))})
            j += 1
        for r in rows[i:j]:                                    # 本周比赛结束后才更新 Elo
            elo.update(r["home"], r["away"], r["hg"], r["ag"])
        i = j
    return out


def form_features(rows: list[dict]) -> dict[tuple, dict]:
    """为单个联赛的每场历史比赛计算赛前的状态差 / 战意差（主 − 客）。

    只使用该比赛日之前的比赛（同一天的比赛互不可见）；状态用 form.form_score、战意用
    form.league_motivation，与实时分析同一套公式。返回 {(date, home, away): {form_diff, motivation_gap}}。
    """
    season_of = lambda d: _season_start(date.fromisoformat(d))          # noqa: E731
    season_teams: dict[int, set] = {}
    for r in rows:
        season_teams.setdefault(season_of(r["date"]), set()).update((r["home"], r["away"]))
    recent: dict[str, list] = {}                 # 球队 -> [(赛果, 进球, 失球)]，新→旧，跨赛季延续
    tables: dict[int, dict[str, list]] = {}      # 赛季 -> 球队 -> [积分, 净胜球, 已赛]
    out: dict[tuple, dict] = {}
    i = 0
    while i < len(rows):
        j = i
        while j < len(rows) and rows[j]["date"] == rows[i]["date"]:
            j += 1
        season = season_of(rows[i]["date"])
        tab = tables.setdefault(season, {})
        ranked = sorted(tab, key=lambda t: (-tab[t][0], -tab[t][1]))
        total = len(season_teams[season])

        def side(team):
            games = recent.get(team, [])[:5]
            q = form.form_score([g[0] for g in games], [(g[1], g[2]) for g in games])["overall_form"]
            mot = form.league_motivation(ranked.index(team) + 1, total, tab[team][2])[0] if team in tab else None
            return q, mot

        for r in rows[i:j]:
            (hq, hm), (aq, am) = side(r["home"]), side(r["away"])
            out[(r["date"], r["home"], r["away"])] = {
                "form_diff": hq - aq if hq is not None and aq is not None else None,
                "motivation_gap": hm - am if hm is not None and am is not None else None}
        for r in rows[i:j]:
            for team, gf, ga in ((r["home"], r["hg"], r["ag"]), (r["away"], r["ag"], r["hg"])):
                res = "W" if gf > ga else "D" if gf == ga else "L"
                recent.setdefault(team, []).insert(0, (res, gf, ga))
                row = tab.setdefault(team, [0, 0, 0])
                row[0] += 3 if res == "W" else 1 if res == "D" else 0
                row[1] += gf - ga
                row[2] += 1
        i = j
    return out


def fit_form_adjust(samples: list[tuple[dict, float | None, float | None, str]]) -> dict | None:
    """在拟合集上最小化 Log Loss，求状态差 / 战意差的修正系数（约束为非负）。

    samples: [(集成概率, 状态差, 战意差, 实际结果)]；缺失的差值按 0 处理。
    """
    if len(samples) < 200:
        return None
    P = np.array([[p[k] for k in ensemble.ORDER] for p, *_ in samples])
    F = np.array([s[1] or 0.0 for s in samples])
    M = np.array([s[2] or 0.0 for s in samples])
    Y = np.array([ensemble.ORDER.index(s[3]) for s in samples])

    def loss(x):
        sig = x[0] * F + x[1] * M
        adj = P * np.stack([np.exp(sig), np.ones_like(sig), np.exp(-sig)], axis=1)
        adj = adj / adj.sum(axis=1, keepdims=True)
        return float(-np.mean(np.log(np.clip(adj[np.arange(len(Y)), Y], 1e-12, 1))))

    res = minimize(loss, np.array([0.1, 0.1]), method="L-BFGS-B", bounds=[(0.0, 1.0), (0.0, 1.0)])
    return {"form_coef": round(float(res.x[0]), 4), "motivation_coef": round(float(res.x[1]), 4),
            "fit_log_loss_before": round(loss(np.zeros(2)), 5), "fit_log_loss_after": round(float(res.fun), 5),
            "samples": len(samples)}


def fit_selector_weights(samples: list[tuple[float, float, float, int]]) -> dict | None:
    """逻辑回归：首选是否命中 ~ 概率优势 + 模型一致性 − 风险（系数约束为非负）。"""
    if len(samples) < 200:
        return None
    X = np.array([[s[0], s[1], -s[2]] for s in samples])
    y = np.array([s[3] for s in samples], dtype=float)

    def nll(b):
        z = b[0] + X @ b[1:]
        return float(np.mean(np.log1p(np.exp(-np.where(y == 1, z, -z)))) + 1e-3 * np.sum(b[1:] ** 2))

    res = minimize(nll, np.array([0.0, 1.0, 0.5, 0.5]), method="L-BFGS-B",
                   bounds=[(None, None), (0, None), (0, None), (0, None)])
    b = np.maximum(res.x[1:], 0)
    if b.sum() <= 0:
        return None
    q = 0.15                                   # 回测数据的数据质量恒定，无法学习，保留默认权重
    b = b / b.sum() * (1 - q)
    return {"weights": {"probability": round(float(b[0]), 4), "agreement": round(float(b[1]), 4),
                        "data_quality": q, "risk": round(float(b[2]), 4)}, "samples": len(samples)}


def _fair(market: dict) -> dict:
    """记录里的市场概率 {win, draw, loss} → ren9.ev.compute 需要的 {fair_probability: {home, draw, away}}。"""
    return {"fair_probability": {"home": market["win"], "draw": market["draw"], "away": market["loss"]}}


def check_ev(records: list[dict], final_probs: list[dict]) -> dict:
    """留出集上检验 EV 判断：同一判断档的首选结果，模型概率、市场概率、实际命中率各是多少。

    EV 判断有信息时，实际命中率应接近模型概率；如果只是接近甚至低于市场概率，说明模型与赔率的分歧
    并不代表市场漏看了什么。防冷候选（非首选且公平EV ≥ cold_min 的结果）按同样口径统计。
    """
    groups: dict[str, list] = {}
    cold: list = []
    for r, p in zip(records, final_probs):
        market = r["probs"].get("market")
        e = ev_mod.compute(p, _fair(market) if market else None, [])
        top = e["top_pick"]
        groups.setdefault(e["verdict"], []).append((p[top], market[top] if market else None, r["outcome"] == top))
        if e["cold_pick"]:
            o = e["cold_pick"]["outcome"]
            cold.append((p[o], market[o], r["outcome"] == o))

    def summarize(rows: list) -> dict | None:
        if not rows:
            return None
        with_market = [q for _, q, _ in rows if q is not None]
        return {"n": len(rows), "model": round(sum(p for p, _, _ in rows) / len(rows), 4),
                "market": round(sum(with_market) / len(with_market), 4) if with_market else None,
                "actual": round(sum(hit for *_, hit in rows) / len(rows), 4)}

    return {"matches": len(records),
            "top_pick": {v: summarize(groups[v]) for v in ("strong_positive", "positive", "neutral", "negative", "unknown")
                         if groups.get(v)},
            "cold_pick": summarize(cold)}


DEFAULT_LEAGUES = ("E0", "E1", "E2", "D1", "D2", "I1", "I2", "SP1", "SP2", "F1", "F2", "N1", "P1", "B1", "T1", "SC0")


def run(leagues: list[str] | None = None, ref: date | None = None, seasons: int = 6, step_days: int = 7,
        apply: bool = True, periods: int = 100, refresh: bool = False) -> dict:
    ref = ref or date.today()
    records: list[dict] = []
    used = []
    index: dict[tuple, dict] = {}          # (联赛, date, home, away) → walk-forward 记录（供期次回测查询）
    rows_by_league: dict[str, list[dict]] = {}

    # 真实任九期次：官方历史开奖（14 场赛单 + 赛果 + 奖金）；涉及的联赛并入回测范围
    draws, period_error = [], None
    if periods > 0:
        try:
            draws = period_sim.fetch(periods, refresh=refresh)
        except ProviderError as exc:
            period_error = f"官方历史期次获取失败，跳过任九期次回测：{exc}"
    comps = [{"fd": c} for c in (leagues or list(DEFAULT_LEAGUES))]
    if draws:
        known = {c.get("fd") for c in comps}
        for c in period_sim.league_comps(draws):
            if (c.get("fd") or c.get("fd_extra")) not in known:
                comps.append(c)
                known.add(c.get("fd") or c.get("fd_extra"))
    for comp in comps:
        code = comp.get("fd") or comp.get("fd_extra")
        rows = load_league(comp, ref, seasons)
        if len(rows) < 300:
            continue
        # 最早的一个赛季只做预热，之后的比赛才作为被预测对象
        test_from = date(_season_start(ref) - (seasons - 2), 7, 1).isoformat()
        recs = walk_forward(rows, test_from, step_days)
        feats = form_features(rows)
        for r in recs:
            r["league"] = code
            r.update(feats.get((r["date"], r["home"], r["away"]), {}))
            if all(m in r["probs"] for m in ("elo", "poisson", "dixon_coles")):
                index[(code, r["date"], r["home"], r["away"])] = r
        records.extend(r for r in recs if all(m in r["probs"] for m in MODELS))
        rows_by_league[code] = rows
        used.append(code)
    records.sort(key=lambda r: r["date"])
    if len(records) < 200:
        return {"status": "insufficient", "samples": len(records),
                "message": "可用于回测的历史比赛不足（数据源不可用或联赛过少）"}
    cut = int(len(records) * 0.6)
    fit_part, hold = records[:cut], records[cut:]
    mw = load_yaml("model_weights.yaml")
    initial = mw["ensemble"]["initial"]
    nu = elo_model.fit_draw_nu([(r["elo"][0], r["elo"][1], r["outcome"]) for r in fit_part],
                               mw["elo"].get("home_advantage", 65))
    # 对数线性池化：有市场概率的比赛用全部模型拟合；没有赔率的比赛只能靠历史类模型，单独拟合一套
    samples = [(r["probs"], r["outcome"]) for r in fit_part]
    others = [m for m in MODELS if m != "market"]
    fit = ensemble.fit_log_pool(samples, list(MODELS))
    fit_no_mkt = ensemble.fit_log_pool(samples, others)
    if fit and fit_no_mkt:
        fit["no_market"] = {k: fit_no_mkt[k] for k in ("weights", "bias", "log_loss")}

    def pool_probs(r, cfg):
        return ensemble.pool(r["probs"], cfg)["probabilities"] if cfg else None

    hold_final = [pool_probs(r, fit) for r in hold] if fit else None
    holdout = {m: metrics.summarize([(r["probs"][m], r["outcome"]) for r in hold]) for m in MODELS}
    init_cfg = {"method": "linear", "weights": initial, "temperature": 1.0}
    holdout["ensemble_initial"] = metrics.summarize([(pool_probs(r, init_cfg), r["outcome"]) for r in hold])
    if fit and fit.get("no_market"):
        nm_cfg = {"method": "log_linear", **fit["no_market"]}
        holdout["ensemble_no_market"] = metrics.summarize(
            [(ensemble.pool({m: r["probs"][m] for m in others}, nm_cfg)["probabilities"], r["outcome"]) for r in hold])
    if fit and hold_final:
        pairs = [(p, r["outcome"]) for p, r in zip(hold_final, hold) if p]
        holdout["ensemble"] = metrics.summarize(pairs)
    else:
        pairs = [(pool_probs(r, init_cfg), r["outcome"]) for r in hold]
        holdout["ensemble"] = holdout["ensemble_initial"]

    # 运行时的默认配置 = 回测学习的结果 + 自建模型份额下限（ensemble.min_model_share，见 predict.ensemble_config）。
    # 两者不同时，留出集的校准、首选概率区间、EV 检验与任九模拟都改按默认配置计算，与实际推荐口径一致。
    default_cfg = predict.ensemble_config({**fit, "source": "backtest"}) if fit and hold_final else init_cfg
    default_weights = None
    if default_cfg.get("weights") != (fit or {}).get("weights"):
        default_weights = dict(default_cfg["weights"])
        default_final = [pool_probs(r, default_cfg) for r in hold]
        pairs = [(p, r["outcome"]) for p, r in zip(default_final, hold) if p]
        holdout["ensemble_default"] = metrics.summarize(pairs)

    # 状态 / 战意修正系数：在拟合集上学习，在留出集上对比修正前后的 Log Loss
    def base(r):
        return pool_probs(r, default_cfg)

    form_fit = fit_form_adjust([(base(r), r.get("form_diff"), r.get("motivation_gap"), r["outcome"])
                                for r in fit_part if base(r)])
    if form_fit:
        cfg = {"enabled": True, "form_coef": form_fit["form_coef"], "motivation_coef": form_fit["motivation_coef"],
               "max_shift": (mw.get("form_adjust") or {}).get("max_shift", 0.04), "source": "backtest"}
        adjusted = [(form.adjust_probabilities(base(r), r, cfg)[0], r["outcome"]) for r in hold]
        before = metrics.summarize([(base(r), r["outcome"]) for r in hold])
        after = metrics.summarize(adjusted)
        form_fit.update(holdout_before=before, holdout_after=after,
                        improves_holdout=after["log_loss"] < before["log_loss"])
        if not form_fit["improves_holdout"]:
            # 留出集上没有改善：不让未经验证的修正影响概率
            form_fit.update(form_coef=0.0, motivation_coef=0.0,
                            note="留出集 Log Loss 未改善，系数置 0（状态/战意只进入风险因子，不修正概率）")

    sel_samples = []
    for r in fit_part:
        p = base(r)
        if p:
            agr = ensemble.agreement(r["probs"])
            sel_samples.append((probability_score(p), 0.5 if agr is None else agr, closeness(p),
                                1 if metrics.top_pick(p) == r["outcome"] else 0))
    sel_fit = fit_selector_weights(sel_samples)
    sel_w = (sel_fit or {}).get("weights") or mw["selector"]["initial"]
    summary = {
        "status": "ok", "generated_at": now_iso(), "leagues": used, "samples": len(records),
        "fit_samples": len(fit_part), "holdout_samples": len(hold),
        "test_range": [records[0]["date"], records[-1]["date"]],
        "holdout_range": [hold[0]["date"], hold[-1]["date"]],
        "split": "按时间排序，前 60% 拟合集成参数（对数线性池化），后 40% 留出评估",
        "learned": fit, "elo_draw_nu": nu, "selector_learned": sel_fit, "form_adjust_learned": form_fit,
        "holdout": holdout, "ensemble_default_weights": default_weights,
        "calibration": metrics.calibration_bins(pairs),
        "ece": metrics.expected_calibration_error(pairs),
        "top_pick_buckets": metrics.top_pick_buckets(pairs),
        "ev_check": check_ev(hold, [p for p, _ in pairs]),
        "leakage_controls": [
            "模型只用被预测比赛所在周之前的比赛拟合",
            "市场概率使用赛前赔率（非收盘赔率）",
            "Elo 在每周比赛全部预测完之后才更新",
            "集成参数在时间更早的 60% 上拟合，在更晚的 40% 上评估",
            "任九期次回测：期次范围完全晚于集成参数的拟合区间，每场概率都是赛前拟合",
        ],
    }
    ecfg = settings().get("ev", {})
    ev_active = float(ecfg.get("lambda_per_ev", 4.0)) > 0 or float(ecfg.get("double_ev_weight", 0.5)) > 0
    # 任九组合的命中模拟用真实期次（官方赛单 + 赛果 + 奖金）；期次回测的联赛也并入上面的 walk-forward
    if period_error:
        summary["ren9_period_simulation_error"] = period_error
    if draws and index:
        mapped = period_sim.prepare(draws, rows_by_league)
        summary["ren9_period_simulation"] = period_sim.simulate(draws, mapped, index, default_cfg, sel_w)
        if ev_active:
            # 同一批期次上不带 EV 的模拟，用于对照 EV 防冷规则的影响
            summary["ren9_period_simulation_without_ev"] = period_sim.simulate(
                draws, mapped, index, default_cfg, sel_w, with_ev=False)
        if default_weights is not None:
            # 同一批期次上纯回测结果（不抬自建模型份额）的模拟，用于对照份额下限的影响
            summary["ren9_period_simulation_learned"] = period_sim.simulate(draws, mapped, index, fit, sel_w)
    # 只有学习到的集成在留出集上不差于初始权重时才写回配置
    better = bool(fit) and holdout["ensemble"]["log_loss"] <= holdout["ensemble_initial"]["log_loss"]
    summary["applied"] = bool(apply and better)
    if apply and better:
        learned = {"ensemble": {**fit, "fitted_at": now_iso(), "source": "backtest:" + ",".join(used)},
                   "elo_draw_nu": nu}
        if sel_fit:
            learned["selector"] = sel_fit
        save_learned(learned)
    if apply and form_fit:
        save_learned({"form_adjust": {**form_fit, "fitted_at": now_iso(), "source": "backtest:" + ",".join(used)}})
    write_json(data_dir() / "history" / "backtest_summary.json", summary)
    return summary
