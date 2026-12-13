"""投注组合优化：为选出的 9 场分配单选 / 双选 / 全选。

目标：在注数上限（预算）与双选/全选场次上限内，最大化
    Π_i f_i(S_i) / N^λ ，N = Π_i |S_i|
其中 f_i(S) = Σ_{o∈S} p_i(o)·q_i(o)^(-α)，p 为模型概率，q 为市场概率（无赔率时取 p）。
α = 0 时 f 就是该场的覆盖概率，目标即 9 场全中的概率；α > 0 时偏向市场低估的结果（冷门价值）。
λ 为成本厌恶：只有覆盖率提升超过 2^λ 倍才值得把单选升为双选。
9 场 × 3 种选择数共 3^9 = 19683 种配置，直接穷举求精确最优。

期望值 EV 防冷（见 ren9/ev.py 与 settings.yaml 的 ev）：
- 每场的成本厌恶 λ_i 按首选公平EV 调整：λ_i = λ + lambda_per_ev·EV首选。
  正 EV（模型比市场更看好首选）→ λ_i 变大，更倾向单选；
  负 EV（市场比模型更不看好首选）→ λ_i 变小，更倾向双选/全选防冷。
- 多选的选项排序带 EV 加成（value × (1 + w·max(EV,0))）：双选防冷时优先包住高 EV 的冷门，
  而不是次概率项；单选永远取概率最高项（与模型 prediction 一致）。
- 没有 EV（无赔率）的比赛用基础 λ 与纯概率排序，行为不变。

博冷（策略预设 cold_matches > 0 时启用，见 ren9/cold.py）：选出的 9 场里挑 K 场大热门作为"博冷场"，
固定双选"热门 + 热门翻车的冷门结果"（每张票都包含），注数 × 2^K；其余场次在剩下的预算
（注数上限 // 2^K）内照常优化单张复式与多票组合。

多票组合（策略预设 max_tickets > 1 时启用）：同样的预算拆成几张互不重叠的复式票（见 portfolio.py），
去掉单张复式里概率极低的组合，换成概率更高的组合。多票方案的全中概率更高时采用多票方案，
并保留单张复式的结果（compound_alternative）供对照。

平局保险票（策略预设 insurance_matches > 0 且采用多票方案时启用）：多票的分叉树只覆盖模型
最不确定的场；大热门在所有票里都是单选——复盘显示漏掉的结果一半以上是大热门的平局，一旦打出，
所有票同时出局（第 26169 期曼城、26181 期比尔森都差这一场）。保险票 = 把主票里概率最低的
"边际票"（覆盖的组合概率最小）换掉：全部 9 场按模型首选打底，把漏场风险最高的 1~2 张共同单选
升双选（补概率次高的结果，强热门通常是平），专门覆盖"大热门翻车、其他场次照常打出"的救场场景。
其余主票原样保留、总注数不超预算；保险票概率不高于被换掉的边际票时不换。它是定向保险而非覆盖
效率最优，与主票在全首选组合上必然重叠。
"""
from __future__ import annotations

import itertools
import math

from ren9 import cold as cold_mod
from ren9 import ev as ev_mod
from ren9 import portfolio
from ren9.common import OUTCOMES, OUTCOME_ZH, now_iso, picks_zh, settings


VERSION = 6          # 方案结构或优化逻辑变化时加 1，已保存的方案会自动重算


def fingerprint() -> str:
    """方案指纹：优化逻辑版本 + 策略预设 + EV 判断参数。任一变化后，缓存里已保存的方案需要重算。"""
    import hashlib
    import json

    cfg = settings()
    blob = json.dumps([VERSION, cfg.get("strategy", {}).get("presets"), cfg["lottery"], cfg.get("ev")],
                      sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def bet_count(selections: list[list[str]]) -> int:
    """复式注数 = 各场选择数的乘积。"""
    n = 1
    for s in selections:
        if not 1 <= len(s) <= 3 or len(set(s)) != len(s):
            raise ValueError(f"每场必须选择 1~3 个不重复的结果: {s}")
        n *= len(s)
    return n


def preset(strategy: str, budget: float | None = None) -> dict:
    cfg = settings()
    presets = cfg.get("strategy", {}).get("presets", {})
    if strategy not in presets:
        raise ValueError(f"未知策略 {strategy}，可选: {sorted(presets)}")
    p = dict(presets[strategy])
    unit = cfg["lottery"]["unit_price"]
    if budget is not None:
        if budget < unit:
            raise ValueError(f"预算 {budget} 元不足一注（{unit} 元）")
        p["max_bets"] = int(budget // unit)
        p["budget_source"] = "用户指定"
    else:
        p["budget_source"] = "策略默认"
    p["unit_price"] = unit
    return p


def _values(m: dict, alpha: float, evw: float) -> dict:
    """某一场各结果的选项价值：p·q^(−α)，EV 加成见 ev.boosted_value（双选防冷时优先包住高 EV 的冷门）。"""
    p = m["probabilities"]
    q = m.get("market") or p
    ef = (m.get("ev") or {}).get("ev_fair") or {}
    return {o: ev_mod.boosted_value(p[o], q[o], alpha, ef.get(o), evw) for o in OUTCOMES}


def _options(p: dict, value: dict, keep_top: bool = True) -> list[tuple[list[str], float, float]]:
    """某一场 k=1,2,3 时的最优选项集合：[(选项, 目标值 f, 覆盖概率)]，按选项价值从高到低取前 k 个。

    keep_top（α = 0，不带冷门偏好）时第一项恒为概率最高项，保证单选与模型 prediction 一致。
    """
    order = sorted(OUTCOMES, key=lambda o: (-value[o], OUTCOMES.index(o)))
    if keep_top:
        top_p = min(OUTCOMES, key=lambda o: (-p[o], OUTCOMES.index(o)))
        if order[0] != top_p:
            order.remove(top_p)
            order.insert(0, top_p)
    out = []
    for k in (1, 2, 3):
        pick = [o for o in OUTCOMES if o in order[:k]]
        out.append((pick, sum(value[o] for o in pick), sum(p[o] for o in pick)))
    return out


def _selection(m: dict, picks: list[str], ev_lambda: float | None = None,
               hunt: dict | None = None) -> dict:
    top = max(OUTCOMES, key=lambda x: m["probabilities"][x])
    ev = m.get("ev") or {}
    cold = ev.get("cold_pick")
    return {
        "seq": m["seq"], "match_id": m.get("match_id"),
        "match": f"{m['home_team']} vs {m['away_team']}",
        "picks": picks, "picks_zh": picks_zh(picks),
        "type": ("单选", "双选", "全选")[len(picks) - 1],
        "coverage": round(sum(m["probabilities"][o] for o in picks), 4),
        "includes_cold": any(p != top and m["probabilities"][p] < 0.30 for p in picks) and len(picks) < 3,
        "risk_level": m.get("risk_level"),
        # 期望值 EV 与防冷判断（无赔率的比赛为 None / unknown）
        "top_ev": ev.get("top_ev"),
        "ev_verdict": ev.get("verdict"),
        "ev_verdict_zh": ev.get("verdict_zh"),
        "cold_pick_zh": cold.get("outcome_zh") if cold else None,
        "cold_covered": bool(cold and cold["outcome"] in picks),
        "ev_lambda": ev_lambda,
        # 博冷场（仅博冷策略）：热门 hot_pick_zh 照买，同时包住热门翻车的冷门 upset_zh
        "cold_hunt": bool(hunt),
        "hot_pick_zh": hunt["hot_zh"] if hunt else None,
        "hot_market": hunt["hot_market"] if hunt else None,
        "upset_zh": hunt["upset_zh"] if hunt else None,
        "cold_score": hunt["score"] if hunt else None,
        "cold_alert_level": hunt.get("alert_level") if hunt else None,
        "cold_alert_score": hunt.get("alert_score") if hunt else None,
        "cold_alert_type": (hunt.get("alert") or {}).get("type") if hunt else None,
        "cold_alert_reasons": (hunt.get("alert") or {}).get("reasons", []) if hunt else [],
    }


def _ticket(no: int, matches: list[dict], picks: list[list[str]], unit: float, prob: float) -> dict:
    bets = bet_count(picks)
    return {"no": no, "bet_count": bets, "cost": bets * unit, "hit_probability": round(prob, 6),
            "picks": " / ".join(f"{m['seq']}:{picks_zh(pk)}" for m, pk in zip(matches, picks)),
            "selections": [{"seq": m["seq"], "picks": pk, "picks_zh": picks_zh(pk),
                            "type": ("单选", "双选", "全选")[len(pk) - 1]} for m, pk in zip(matches, picks)]}


def _insurance_ticket(matches: list[dict], tickets: list[dict], k: int, unit: float) -> dict | None:
    """平局保险票：全部 9 场按模型首选打底，把最可能漏的共同单选升双选（补概率次高的结果）。

    "共同单选" = 在所有主票里都只有首选一个结果的场次（多票分叉没覆盖到的、通常是大热门）；
    按漏场概率（1 − 首选概率）从高到低挑 k 场。共同单选不足 k 场时，用主票里分叉过的场次按
    次选概率补足（与主票重叠更多，救场价值也打折扣）。补的结果是概率次高项，不是 EV 防冷候选
    ——保险票保的是"打出次概率"这一类滑落，强热门的滑落大头是平局。
    生成的票与某张主票完全相同时返回 None（纯重复，没有保险价值）。
    """
    n = len(matches)
    probs = [m["probabilities"] for m in matches]
    core = [max(OUTCOMES, key=lambda o: (p[o], -OUTCOMES.index(o))) for p in probs]
    second = [max((o for o in OUTCOMES if o != c), key=lambda o: (p[o], -OUTCOMES.index(o)))
              for p, c in zip(probs, core)]
    branched = {j for t in tickets for j, s in enumerate(t["selections"]) if len(s["picks"]) > 1}
    # 主票共同单选优先（它们滑落时所有主票同时出局，保险价值最高），其余按次选概率补位
    order = sorted(range(n), key=lambda i: (i in branched, -probs[i][second[i]]))
    insured = order[:min(k, n)]
    picks = [[core[i]] if i not in insured else [core[i], second[i]] for i in range(n)]
    if any(picks == [s["picks"] for s in t["selections"]] for t in tickets):
        return None
    prob = 1.0
    for p, pk in zip(probs, picks):
        prob *= sum(p[o] for o in pk)
    ticket = _ticket(len(tickets) + 1, matches, picks, unit, prob)
    ticket["insurance"] = True
    return ticket


def optimize(matches: list[dict], strategy: str = "balanced", budget: float | None = None,
             max_tickets: int | None = None) -> dict:
    """matches: 选中的 9 场，每项含 seq / home_team / away_team / probabilities / market(可无) / risk_level，
    以及可选的 ev（ren9/ev.compute 的输出，含 top_ev 与 ev_fair）。

    max_tickets: 最多拆成几张复式票（缺省用策略预设；1 = 只出一张复式）。
    """
    ps = preset(strategy, budget)
    max_bets, max_d, max_t = ps["max_bets"], ps.get("max_doubles", 9), ps.get("max_triples", 9)
    lam, alpha = ps.get("cost_aversion", 0.0), ps.get("cold_alpha", 0.0)
    ecfg = ev_mod.config()
    evw = ecfg["double_ev_weight"]
    # 每场的成本厌恶：正 EV 更倾向单选，负 EV 更倾向双选/全选防冷（见模块 docstring）
    lams = [ev_mod.lambda_for(m.get("ev"), lam, ecfg) for m in matches]
    values = [_values(m, alpha, evw) for m in matches]
    # 博冷场：固定双选"热门 + 冷门"（每张票都包含），其余场次在剩下的预算里照常优化
    ccfg = cold_mod.config(ps)
    hunts = cold_mod.assign(matches, ccfg, max_bets) if ccfg else {}
    fixed_bets = 2 ** len(hunts)
    fixed_cover = math.prod(sum(matches[i]["probabilities"][o] for o in h["picks"]) for i, h in hunts.items())
    free = [i for i in range(len(matches)) if i not in hunts]
    free_bets = max_bets // fixed_bets
    opts = [_options(m["probabilities"], values[i], alpha == 0) for i, m in enumerate(matches)]
    best, best_key = None, None
    for ks in itertools.product((0, 1, 2), repeat=len(free)):
        doubles, triples = ks.count(1), ks.count(2)
        if doubles > max_d or triples > max_t:
            continue
        bets = (2 ** doubles) * (3 ** triples)
        if bets > free_bets:
            continue
        # λ 按场取：N = Π|S_i| ⇒ λ·log N = Σ λ_i·log|S_i|，各场 λ_i 可以不同
        obj = sum(math.log(max(opts[i][k][1], 1e-12)) for i, k in zip(free, ks)) \
            - sum(lams[i] * math.log(k + 1) for i, k in zip(free, ks))
        key = (round(obj, 10), -bets)
        if best_key is None or key > best_key:
            best, best_key = ks, key
    if best is None:
        raise ValueError("预算不足以生成任何方案")

    choice = dict(zip(free, best))
    compound_picks, hit = [], fixed_cover
    for i, o in enumerate(opts):
        if i in hunts:
            compound_picks.append(hunts[i]["picks"])
            continue
        picks, _, cover = o[choice[i]]
        compound_picks.append(picks)
        hit *= cover
    unit = ps["unit_price"]
    tickets = [_ticket(1, matches, compound_picks, unit, hit)]
    compound = {"bet_count": tickets[0]["bet_count"], "total_cost": tickets[0]["cost"],
                "hit_probability": round(hit, 6), "picks": tickets[0]["picks"]}
    mode = "compound"

    # 多票组合：同样的预算拆成几张互不重叠的复式票
    ins_k = int(ps.get("insurance_matches", 0) or 0) if not ccfg else 0
    max_tk = int(ps.get("max_tickets", 1) if max_tickets is None else max_tickets)
    if max_tk > 1 and free_bets > 1:
        pf = portfolio.optimize([matches[i]["probabilities"] for i in free], free_bets, max_tk,
                                [values[i] for i in free] if alpha > 0 or evw > 0 else None, lam)
        if len(pf["tickets"]) > 1 and pf["hit_probability"] * fixed_cover > hit + 1e-9:
            tickets = []
            for no, t in enumerate(pf["tickets"], 1):
                full = dict(zip(free, t["picks"]))
                picks = [hunts[i]["picks"] if i in hunts else full[i] for i in range(len(matches))]
                tickets.append(_ticket(no, matches, picks, unit, t["probability"] * fixed_cover))
            hit = pf["hit_probability"] * fixed_cover
            mode = "tickets"
            # 平局保险票：多票分叉只覆盖模型最不确定的场，大热门在所有票里都是单选，热门一翻车
            # 全部主票同时出局。把主票里概率最低的"边际票"（覆盖的组合概率最小）换成保险票——
            # 其余主票原样保留、总注数不超预算。保险票以首选打底、把漏场风险最高的共同单选升
            # 双选；只有当它的概率高于被换掉的边际票时才换（否则主票原样保留）。
            if ins_k > 0 and len(tickets) >= 2:
                worst = min(tickets, key=lambda t: t["hit_probability"])
                k_eff = min(ins_k, worst["bet_count"].bit_length() - 1)     # 保险票注数 ≤ 边际票注数
                if k_eff >= 1:
                    kept = [t for t in tickets if t is not worst]
                    ins = _insurance_ticket(matches, kept, k_eff, unit)
                    if ins and ins["hit_probability"] > worst["hit_probability"]:
                        for no, t in enumerate(kept, 1):
                            t["no"] = no
                        tickets = kept + [ins]
                        hit += ins["hit_probability"] - worst["hit_probability"]

    # 逐场推荐 = 单张复式方案的选择（类型、覆盖概率、单选/双选/全选场数都按它计算，
    # 与 compound_alternative 一致）。多票方案在该场覆盖到的全部结果另存在 tickets_picks，
    # 它可能比单张复式多出个别结果（副票换成的次选），不能当成一张复式票去买。
    selections = []
    for idx, (m, picks) in enumerate(zip(matches, compound_picks)):
        s = _selection(m, picks, lams[idx], hunts.get(idx))
        union = {o for t in tickets for o in t["selections"][idx]["picks"]}
        s["tickets_picks"] = [o for o in OUTCOMES if o in union]
        s["tickets_picks_zh"] = picks_zh(s["tickets_picks"])
        selections.append(s)
    bets = sum(t["bet_count"] for t in tickets)
    singles_hit = 1.0
    for m in matches:
        singles_hit *= max(m["probabilities"].values())
    return {
        "strategy": strategy,
        "generated_at": now_iso(),
        "mode": mode,                      # compound = 一张复式票；tickets = 多张互不重叠的复式票
        "tickets": tickets,
        "ticket_count": len(tickets),
        "compound_alternative": compound if mode == "tickets" else None,
        "selections": selections,
        "singles": sum(1 for s in selections if s["type"] == "单选"),
        "doubles": sum(1 for s in selections if s["type"] == "双选"),
        "triples": sum(1 for s in selections if s["type"] == "全选"),
        "bet_count": bets,
        "unit_price": unit,
        "total_cost": bets * unit,
        "max_bets": max_bets,
        "budget": max_bets * unit,
        "budget_source": ps["budget_source"],
        # 模型估计的 9 场全中概率（假设各场独立）；是估计值，不是保证
        "hit_probability": round(hit, 6),
        "all_singles_hit_probability": round(singles_hit, 6),
        "params": {"cost_aversion": lam, "cold_alpha": alpha, "max_doubles": max_d, "max_triples": max_t,
                   "max_tickets": max_tk, "insurance_matches": int(ps.get("insurance_matches", 0) or 0),
                   "ev_lambda_per_ev": ecfg["lambda_per_ev"],
                   "double_ev_weight": evw, **({"cold": ccfg} if ccfg else {})},
        # 博冷策略：本期的博冷场（热门照买、加包冷门的场次）；其他策略为 None
        "cold_hunt": _cold_summary(matches, selections, hunts, hit) if ccfg else None,
        "note": (COLD_NOTE if ccfg else "") +
                "多选会提高组合覆盖率，但成本同比例增加，并不代表一定提高最终收益。"
                "负EV场次按 EV 防冷规则优先双选（见报告 EV 列），EV 为模型估计，不是价值保证。"
                + ("含一张平局保险票（由主票中概率最低的边际票换出）：全部场次按首选打底、把漏场风险"
                   "最高的共同单选升双选，专门覆盖大热门翻车、其余照常打出的场景；保险票与主票部分重叠。"
                   if ins_k > 0 else ""),
    }


COLD_NOTE = ("博冷策略在几场大热门上热门照买、同时包住热门翻车的冷门（双选），注数随之翻倍，"
             "其余场次能分到的覆盖变少；它博的是热门翻车、多数彩票出局时的高奖金，不保证命中或盈利。")


def _cold_summary(matches: list[dict], selections: list[dict], hunts: dict, hit: float) -> dict:
    """博冷场清单，以及"全中且至少一场博冷场热门翻车（打出所包冷门）"的模型概率（各场独立假设）。"""
    rows, hot_share = [], 1.0
    for i in sorted(hunts):
        h, s = hunts[i], selections[i]
        p = matches[i]["probabilities"]
        hot_share *= p[h["hot"]] / max(p[h["hot"]] + p[h["upset"]], 1e-12)
        rows.append({"seq": s["seq"], "match": s["match"], "hot_zh": h["hot_zh"],
                     "hot_market": h["hot_market"], "hot_model": h["hot_model"],
                     "upset_zh": h["upset_zh"], "upset_market": h["upset_market"], "upset_model": h["upset_model"],
                     "picks_zh": s["picks_zh"], "coverage": s["coverage"], "score": h["score"],
                     "alert_level": h.get("alert_level"), "alert_score": h.get("alert_score"),
                     "alert_type": (h.get("alert") or {}).get("type"),
                     "alert_reasons": (h.get("alert") or {}).get("reasons", []),
                     "relaxed": h["relaxed"], "relaxed_reason": h["ineligible_reason"] if h["relaxed"] else None,
                     "upset_ev_relaxed": bool(h.get("upset_ev_relaxed"))})
    levels = {level: sum(1 for r in rows if r.get("alert_level") == level)
              for level in ("HIGH", "MEDIUM", "WATCH", "NONE")}
    return {"matches": rows, "count": len(rows), "alert_counts": levels,
            # 全中概率里"至少一场博冷场打出冷门"的部分——高奖金期的命中概率
            "upset_hit_probability": round(hit * (1 - hot_share), 6) if rows else 0.0,
            "relaxed": any(r["relaxed"] for r in rows)}


def build_plan(selection: dict, predictions: dict, risk: dict, odds: dict | None, strategy: str,
               budget: float | None = None) -> dict:
    """由筛选结果生成一套完整任九方案（PRD 8.3 结构）。"""
    base = {"date": selection.get("date"), "period": selection.get("period"), "strategy": strategy,
            "generated_at": now_iso()}
    if selection.get("status") != "ok":
        return {**base, "status": selection.get("status"), "selected_matches": [], "excluded_matches": [],
                "selections": [], "bet_count": 0, "unit_price": settings()["lottery"]["unit_price"],
                "total_cost": 0, "message": selection.get("message")}
    preds = {x["match_id"]: x for x in predictions.get("matches", [])}
    risks = {x["match_id"]: x for x in risk.get("matches", [])}
    od = {x["match_id"]: x for x in (odds or {}).get("matches", [])}
    chosen = []
    for row in selection["matches"]:
        if not row["selected"]:
            continue
        mk = (od.get(row["match_id"]) or {}).get("market")
        chosen.append(
            {
                "seq": row["seq"], "match_id": row["match_id"], "home_team": row["home_team"],
                "away_team": row["away_team"], "probabilities": preds[row["match_id"]]["probabilities"],
                "market": ({"win": mk["fair_probability"]["home"], "draw": mk["fair_probability"]["draw"],
                            "loss": mk["fair_probability"]["away"]} if mk else None),
                "ev": preds[row["match_id"]].get("ev"),
                "risk_level": risks.get(row["match_id"], {}).get("risk_level"),
                "cold_alert": preds[row["match_id"]].get("cold_alert"),
            }
        )
    plan = optimize(chosen, strategy, budget)
    return {**base, "status": "ok", "selected_matches": selection["selected"],
            "excluded_matches": [e["seq"] for e in selection["excluded"]], **plan}


def describe(plan: dict) -> str:
    """方案的文字描述；多票方案逐票列出（票与票之间用 ｜ 分隔）。"""
    tickets = plan.get("tickets") or []
    if len(tickets) > 1:
        return " ｜ ".join(f"票{t['no']}（{t['bet_count']}注）{t['picks']}" for t in tickets)
    return " / ".join(f"{s['seq']}:{s['picks_zh']}" for s in plan.get("selections", []))


__all__ = ["bet_count", "optimize", "build_plan", "preset", "describe", "OUTCOME_ZH"]
