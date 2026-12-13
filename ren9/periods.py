"""真实任九期次回测：最近 N 期的官方 14 场赛单 + 官方赛果 + 官方奖金。

期次数据优先读 lottery_lab 本地库（providers/lottery_lab.py；vendored 于
data/vendor/lottery_lab，由其 collect-draws 从体彩官方接口回填），库缺失或期数
不足时回退体彩官方接口，每期的 source 字段记录实际来源。
官方历史期不再提供赔率，市场概率取 football-data.co.uk 历史文件的赛前平均赔率（与联赛回测
同源）；每场概率由对应联赛 walk-forward 的赛前概率给出（拟合数据严格早于比赛日期）。
欧冠 / 欧国联 / 世界杯等 football-data 覆盖不到的比赛无法回放：跳过并在覆盖统计中说明，
可回放场次不足 9 场的期次不组票。
模拟组票与实盘同一套筛选 / 组合优化 / EV 防冷逻辑；ROI 用官方公布的任九单注奖金（含税后换算）。
"""
from __future__ import annotations

from datetime import date, timedelta

from models import ensemble
from ren9 import cold as cold_mod, ev as ev_mod, optimizer
from ren9.common import CODE_OUTCOME, OUTCOME_ZH, data_sources, now_iso, settings
from ren9.risk import closeness
from ren9.review import TAX_RATE, TAX_THRESHOLD
from ren9.selector import probability_score
from ren9.teams import TeamResolver, best_match
from providers import lottery_lab, sporttery
from providers.base import ProviderError

# 官方赛事名与 config/data_sources.yaml 的赛事名不一致时在这里对齐
COMPETITION_ALIAS = {"瑞超": "瑞典超", "英联赛杯": "英联杯", "国际赛": "友谊赛"}
HIST_MODELS = ("elo", "poisson", "dixon_coles")
STRATEGIES = ("conservative", "balanced", "aggressive", "cold")
_UPSET_CODE = {v: k for k, v in OUTCOME_ZH.items()}


def fetch(count: int = 100, refresh: bool = False) -> list[dict]:
    """取最近 count 期已完整开奖的任九期次，按期号从旧到新返回。

    优先读 lottery_lab 本地库；库缺失/打不开/期数不足时回退体彩官方接口
    （分页上限 10 页 × 50 期）；官方接口也不可用时用库里已有的期次兜底。
    每期的 source 字段记录实际来源。
    """
    try:
        local = lottery_lab.fetch_ren9_history(count, refresh=refresh)
        if len(local) >= count:
            return local
    except ProviderError:
        local = []
    try:
        rows: list[dict] = []
        page = 1
        while len(rows) < count and page <= 10:
            batch = sporttery.fetch_ren9_history(page=page, page_size=50, refresh=refresh)
            if not batch:
                break
            rows.extend(batch)
            page += 1
        complete = [d for d in rows if d.get("complete") and d.get("period")]
        return sorted(complete, key=lambda d: d["period"])[-count:]
    except ProviderError:
        if local:
            return local
        raise


def fd_competition(name: str) -> dict | None:
    """官方赛事名 → 带 football-data 历史数据的赛事配置；覆盖不到的赛事返回 None。"""
    comps = data_sources().get("competitions", {})
    comp = comps.get(COMPETITION_ALIAS.get(name, name)) or {}
    return comp if comp.get("fd") or comp.get("fd_extra") else None


def league_comps(draws: list[dict]) -> list[dict]:
    """这批期次涉及的、可回放的赛事配置（按联赛代码去重）。"""
    out: dict[str, dict] = {}
    for d in draws:
        for m in d["results"]:
            c = fd_competition(m.get("competition") or "")
            if c:
                out[c.get("fd") or c.get("fd_extra")] = c
    return list(out.values())


def _locate(rows: list[dict], home: str, away: str, day: str) -> dict | None:
    """在联赛历史行中找这对 fd 队名的比赛（日期允许 ±1 天，即北京时间与当地日期差）。"""
    try:
        lo = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    except ValueError:
        return None
    cands = [r for r in rows if r["home"] == home and r["away"] == away and r["date"] in (day, lo)]
    if not cands:
        return None
    return next((r for r in cands if r["date"] == day), cands[0])


def prepare(draws: list[dict], rows_by_league: dict[str, list[dict]]) -> dict:
    """把每期 14 场的官方中文对阵映射到对应联赛的历史行。

    两遍处理：先用别名表（内置 + 运行时学习）解析中文名；没解析出的球队再用
    "同一联赛、±1 天内、对手已解析" 的对阵配对推断它的 fd 写法——与实时预测的
    自动学习机制同一思路，学到的映射写入运行时学习表（learned_aliases.json），
    实时预测也能复用。同一中文名在不同比赛推断出多个写法时视为歧义，不学习。
    返回 {(period, seq): {"code", "row"}}，映射不到的场次不含。
    """
    resolver = TeamResolver()
    teams_by_league = {code: sorted({r["home"] for r in rows} | {r["away"] for r in rows})
                       for code, rows in rows_by_league.items()}

    def resolve_pair(code: str, zh_h: str, zh_a: str) -> tuple[str | None, str | None]:
        teams = teams_by_league.get(code) or []
        h = best_match(resolver.names_for(zh_h, "fd"), teams) if zh_h else None
        a = best_match(resolver.names_for(zh_a, "fd"), teams) if zh_a else None
        return (None, None) if (h and a and h == a) else (h, a)

    mapped: dict[tuple[str, int], dict] = {}
    pending: list[tuple[str, str, str, str]] = []       # (league, zh_home, zh_away, day)

    def try_map(period: str, seq: int, code: str, zh_h: str, zh_a: str, day: str) -> bool:
        rows = rows_by_league.get(code)
        if not rows:
            return False
        h, a = resolve_pair(code, zh_h, zh_a)
        if not h or not a:
            return False
        row = _locate(rows, h, a, day)
        if not row:
            return False
        mapped[(period, seq)] = {"code": code, "row": row}
        return True

    for d in draws:
        for m in d["results"]:
            comp = fd_competition(m.get("competition") or "")
            if not comp:
                continue
            code = comp.get("fd") or comp.get("fd_extra")
            if not try_map(d["period"], m["seq"], code, m.get("home_team") or "", m.get("away_team") or "",
                           m.get("date") or ""):
                pending.append((code, m.get("home_team") or "", m.get("away_team") or "", m.get("date") or ""))

    # 对阵配对推断：只有一方没解析出来时，从对手已解析的历史行读出它的 fd 写法。
    # 多轮迭代：上一轮学到的名字会成为下一轮的锚点（两队都不知名的对子逐场解开）。
    remaining = pending
    for _ in range(3):
        inferred: dict[str, set] = {}
        unresolved: list[tuple[str, str, str, str]] = []
        for code, zh_h, zh_a, day in remaining:
            rows = rows_by_league.get(code)
            if not rows or not day:
                continue
            h, a = resolve_pair(code, zh_h, zh_a)
            if h and a:
                unresolved.append((code, zh_h, zh_a, day))     # 两边都解析了但日期没对上：换场次再看
                continue
            if (h is None) == (a is None):
                unresolved.append((code, zh_h, zh_a, day))
                continue
            lo = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
            if h:
                cands = {r["away"] for r in rows if r["date"] in (day, lo) and r["home"] == h}
                zh = zh_a
            else:
                cands = {r["home"] for r in rows if r["date"] in (day, lo) and r["away"] == a}
                zh = zh_h
            if len(cands) == 1 and resolver.lookup(zh) is None:
                inferred.setdefault(zh, set()).add(next(iter(cands)))
        learned = {zh: next(iter(names)) for zh, names in inferred.items() if len(names) == 1}
        if not learned:
            break
        resolver.learn_many(learned, "ren9_period_pairing")
        remaining = unresolved

    for d in draws:                                    # 第二遍：补配对推断后新映射上的场次
        for m in d["results"]:
            comp = fd_competition(m.get("competition") or "")
            if not comp or (d["period"], m["seq"]) in mapped:
                continue
            try_map(d["period"], m["seq"], comp.get("fd") or comp.get("fd_extra"),
                    m.get("home_team") or "", m.get("away_team") or "", m.get("date") or "")
    return mapped


def _fair(market: dict) -> dict:
    """{win, draw, loss} → ren9.ev.compute 需要的 {fair_probability: {home, draw, away}}。"""
    return {"fair_probability": {"home": market["win"], "draw": market["draw"], "away": market["loss"]}}


def _selection_score(p: dict, rec_probs: dict, sel_w: dict, strategy: str | None = None, alert: dict | None = None) -> float:
    """与实盘筛选同一套打分：概率优势 + 模型一致性 − 风险。"""
    agr = ensemble.agreement(rec_probs)
    score = (sel_w["probability"] * probability_score(p)
             + sel_w["agreement"] * (0.5 if agr is None else agr)
             - sel_w["risk"] * closeness(p))
    # 组合回测按策略预算分别选场。暴冷策略对预警场做轻量加权，避免把所有策略锁在同一组 9 场。
    if strategy == "cold" and alert:
        score += {"HIGH": 0.12, "MEDIUM": 0.06, "WATCH": 0.02}.get(alert.get("level"), 0.0)
    return score


def _ticket_wins(ticket: dict, outcomes: dict, void: set) -> bool:
    """一张票 9 场全中；无效场次任意选项都算中。"""
    return all(s["seq"] in void or outcomes.get(s["seq"]) in s["picks"] for s in ticket["selections"])


def _ticket_winning_bets(ticket: dict, void: set) -> int:
    """全中票的中奖注数：复式票拆成的单注里只有与赛果完全一致的单注中奖——
    无无效场次时为 1 注；有无效场次时该场所有选项都算中，
    中奖注数 = 无效场次所选选项数的乘积。"""
    n = 1
    for s in ticket["selections"]:
        if s["seq"] in void:
            n *= len(s["picks"])
    return n


def _after_tax(amount: float) -> float:
    return amount * (1 - TAX_RATE) if amount > TAX_THRESHOLD else amount


def simulate(draws: list[dict], mapped: dict, index: dict, pool_cfg: dict, sel_w: dict,
             with_ev: bool = True) -> dict:
    """按期模拟：每期可回放场次 ≥9 时按实盘逻辑选 9 场、优化组合，并用官方赛果与奖金结算。

    mapped: prepare() 的输出；index: {(联赛, date, home, away): walk-forward 记录}；
    pool_cfg: 集成配置（ensemble.pool 直接可用）；sel_w: 筛选打分权重。
    with_ev=False 时比赛不带 EV，用于对照 EV 防冷规则的影响。
    """
    res = {s: {"hits": 0, "bets": 0, "tickets": 0, "est": 0.0, "compound_hits": 0, "compound_bets": 0,
               "cost": 0.0, "cost_prize": 0.0, "payout": 0.0, "prize_periods": 0, "upset_hits": 0}
           for s in STRATEGIES}
    periods_out: list[dict] = []
    skipped: list[dict] = []
    coverage: dict[str, dict] = {}
    mismatches: list[str] = []
    cold_cfg = cold_mod.config(optimizer.preset("cold"))
    for draw in draws:
        entries, unplayable = [], []
        for m in draw["results"]:
            comp_name = m.get("competition") or "未知赛事"
            cov = coverage.setdefault(comp_name, {"total": 0, "replayed": 0})
            cov["total"] += 1
            slot = mapped.get((draw["period"], m["seq"]))
            rec = None
            if slot:
                row = slot["row"]
                rec = index.get((slot["code"], row["date"], row["home"], row["away"]))
            if not slot:
                reason = "赛事无 football-data 历史数据或对阵未映射"
            elif not rec:
                reason = "联赛历史数据不足，该场没有赛前预测记录"
            elif not all(k in rec["probs"] for k in HIST_MODELS):
                reason = "球队历史样本不足（Elo/Poisson/Dixon-Coles 缺失）"
            else:
                reason = None
            if reason:
                unplayable.append({"seq": m["seq"], "competition": comp_name, "reason": reason})
                continue
            cov["replayed"] += 1
            pooled = ensemble.pool(rec["probs"], pool_cfg)
            if not pooled:
                unplayable.append({"seq": m["seq"], "competition": comp_name, "reason": "概率池化失败"})
                continue
            outcome = CODE_OUTCOME.get((m.get("result") or "").strip())
            if outcome and outcome != rec["outcome"]:
                mismatches.append(f"第{draw['period']}期第{m['seq']}场 {m.get('home_team')} vs {m.get('away_team')}："
                                  f"官方赛果 {outcome}，历史数据 {rec['outcome']}（结算以官方为准）")
            market = rec["probs"].get("market")
            ev = (ev_mod.compute(pooled["probabilities"], _fair(market) if market else None, [])
                   if with_ev else None)
            alert = cold_mod.alert_profile(pooled["probabilities"], market, cold_cfg, ev) if cold_cfg else None
            entries.append({
                "seq": m["seq"], "home_team": m.get("home_team"), "away_team": m.get("away_team"),
                "probabilities": pooled["probabilities"], "rec_probs": rec["probs"], "market": market,
                "ev": ev, "cold_alert": alert,
                "outcome": outcome,
            })
        if len(entries) < 9:
            skipped.append({"period": draw["period"], "draw_date": draw.get("draw_date"),
                            "playable": len(entries), "total": len(draw["results"]),
                            "unplayable": unplayable})
            continue

        # 默认以均衡策略选场用于期次摘要。每套策略随后按自身权重和预算重新选 9 场，
        # 使成本与覆盖目标真正联动。
        amount = (draw.get("ren9_prize") or {}).get("amount")
        row = {"period": draw["period"], "draw_date": draw.get("draw_date"), "total": len(draw["results"]),
               "playable": len(entries), "prize_amount": amount, "void_seqs": [],
               "selected": [], "unplayable": unplayable, "strategies": {}}
        for s in STRATEGIES:
            sw = dict(settings().get("strategy", {}).get("presets", {}).get(s, {}).get("score_weights") or sel_w)
            scored = [(_selection_score(e["probabilities"], e["rec_probs"], sw, s, e.get("cold_alert")), i)
                      for i, e in enumerate(entries)]
            chosen = sorted(i for _, i in sorted(scored, reverse=True)[:9])
            matches = [{"seq": k + 1, "home_team": entries[i]["home_team"], "away_team": entries[i]["away_team"],
                        "probabilities": entries[i]["probabilities"], "market": entries[i]["market"],
                        "ev": entries[i]["ev"], "cold_alert": entries[i].get("cold_alert")}
                       for k, i in enumerate(chosen)]
            outcomes = {k + 1: entries[i]["outcome"] for k, i in enumerate(chosen)}
            void = {k + 1 for k, i in enumerate(chosen) if entries[i]["outcome"] is None}
            if s == "balanced":
                row["void_seqs"] = sorted(void)
                row["selected"] = [{"seq": k + 1,
                                     "match": f"{entries[i]['home_team']} vs {entries[i]['away_team']}",
                                     "actual": entries[i]["outcome"] or "void"} for k, i in enumerate(chosen)]
            plan = optimizer.optimize(matches, s)
            wins = [t for t in plan["tickets"] if _ticket_wins(t, outcomes, void)]
            winning_bets = sum(_ticket_winning_bets(t, void) for t in wins)
            payout = winning_bets * _after_tax(amount) if amount else None
            # 博冷：命中且至少一场博冷场打出所包冷门（热门翻车）——高奖金期的命中来源
            upset_hit = bool(wins) and any(outcomes.get(h["seq"]) == _UPSET_CODE.get(h.get("upset_zh"))
                                           for h in (plan.get("cold_hunt") or {}).get("matches", []))
            single = plan if plan["mode"] == "compound" else optimizer.optimize(matches, s, max_tickets=1)
            v = res[s]
            v["hits"] += 1 if wins else 0
            v["upset_hits"] += 1 if upset_hit else 0
            v["bets"] += plan["bet_count"]
            v["tickets"] += len(plan["tickets"])
            v["est"] += plan["hit_probability"]
            v["cost"] += plan["total_cost"]
            if payout is not None:
                v["payout"] += payout
                v["cost_prize"] += plan["total_cost"]
                v["prize_periods"] += 1
            v["compound_hits"] += 1 if _ticket_wins(single["tickets"][0], outcomes, void) else 0
            v["compound_bets"] += single["bet_count"]
            row["strategies"][s] = {
                "bet_count": plan["bet_count"], "cost": plan["total_cost"], "hit": bool(wins),
                "winning_bets": winning_bets, "payout_after_tax": payout,
                "upset_hit": upset_hit,
                "roi": round((payout - plan["total_cost"]) / plan["total_cost"], 4)
                if payout is not None and plan["total_cost"] else None,
            }
        periods_out.append(row)

    n = len(periods_out)
    strategies = {}
    for s, v in res.items():
        strategies[s] = {"periods": n, "hits": v["hits"], "hit_rate": round(v["hits"] / n, 4) if n else None,
                         "upset_hits": v["upset_hits"],
                         "estimated_hit_rate": round(v["est"] / n, 4) if n else None,
                         "avg_bets": round(v["bets"] / n, 2) if n else 0,
                         "avg_tickets": round(v["tickets"] / n, 2) if n else 0,
                         "compound_hits": v["compound_hits"],
                         "compound_hit_rate": round(v["compound_hits"] / n, 4) if n else None,
                         "compound_avg_bets": round(v["compound_bets"] / n, 2) if n else 0,
                         "cost": round(v["cost"], 2), "payout_after_tax": round(v["payout"], 2),
                         # ROI 只统计有官方奖金的期次，成本与奖金口径一致
                         "roi": round((v["payout"] - v["cost_prize"]) / v["cost_prize"], 4)
                         if v["cost_prize"] else None,
                         "roi_periods": v["prize_periods"]}
    return {
        "periods_fetched": len(draws),
        "period_range": [draws[0]["period"], draws[-1]["period"]] if draws else None,
        "periods_simulated": n, "periods_skipped": len(skipped),
        "strategies": strategies,
        "periods": periods_out, "skipped": skipped,
        "coverage": {"matches_total": sum(c["total"] for c in coverage.values()),
                     "matches_replayed": sum(c["replayed"] for c in coverage.values()),
                     "by_competition": dict(sorted(coverage.items(), key=lambda kv: -kv[1]["total"]))},
        "warnings": mismatches[:30],
        "note": "概率为 walk-forward 回测值（拟合数据早于比赛日期）；集成参数与筛选权重为当前学习配置。"
                "杯赛/国际赛等无法回放的比赛跳过；奖金为官方公布的任九单注奖金（税后），ROI 仅统计有奖金的期次。"
                "中奖注数按任九规则计算：复式票全中时只有与赛果完全一致的单注中奖（无无效场次为 1 注）。",
        "generated_at": now_iso(),
    }
