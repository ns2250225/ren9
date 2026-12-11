"""博冷：博大热门翻车的冷门期奖金——热门照买，同时包住热门翻车的冷门结果。

任九奖金按奖池浮动：一期里大热门都打出时全中的人多，单注奖金只有几十到几百元；
有大热门翻车时，绝大多数彩票（它们都把这场当胆、单选热门）一起出局，单注奖金成倍放大。
普通策略把覆盖花在"三项接近"的比赛上（这些比赛打出哪个结果，奖金都不会有大变化），
大热门往往单选当胆——热门一翻车就出局，恰好错过高奖金期。

博冷策略在选出的 9 场里挑 K 场大热门作为"博冷场"，**热门照买，再加上热门翻车的那个冷门结果**
（双选：热门 + 冷门），其余场次照常按命中概率覆盖：
    热门打出 → 和普通方案一样可能全中（奖金普通）；
    热门翻车且打出所包的冷门 → 别人出局、本方案仍可能全中（奖金放大）。

博冷场怎么挑：
    热门 = 市场去水概率最高的结果（没有赔率时取模型概率最高的结果）；
    结果价值 v(o) = p(o) · q(o)^(−β)，p 为模型概率，q 为市场概率，β 为奖金对冷门程度的弹性
        （prize_elasticity：β = 1 表示奖金与市场概率成反比；取值依据官方真实奖金标定，见 settings.yaml）；
    所包冷门 = 模型概率达到 min_prob 的非热门结果里价值 v 最高的一个；
    博冷价值 = v(冷门) / v(热门) —— 在单选热门之外加包这个冷门，期望奖金按奖金弹性估计能提高多少倍。
候选条件：热门的市场概率 ≥ hot_min（确实是大众都选的大热门，翻车才有奖金放大），
且所包冷门的模型概率 ≥ min_prob（冷门本身不能毫无机会）。满足条件的不足 K 场时，
用不满足条件里博冷价值最高的补足，并在方案里标明（relaxed）。

博冷价值是按"模型概率 × 奖金弹性"估出来的排序依据，不是收益保证：回测没有证实模型
比市场更会判断冷门（见 README 的 EV 检验），博冷命中靠的是冷门本身发生。

与 EV 防冷规则的衔接：ev.py 判定首选为负 EV 并给出防冷候选时，若该候选的模型概率只略低于
min_prob（不低于 min_prob × cold_min_prob_relax），把它也放进候选池按价值同台竞争——否则会出现
第 26181 期那样的分歧：EV 已明确提示防冷方向，博冷却因 0.15 的门槛把它挡掉、包了另一个冷门，
实际恰好在被挡掉的那个结果上出局。
"""
from __future__ import annotations

import math

from ren9.common import OUTCOME_ZH, OUTCOMES, picks_zh


def config(ps: dict) -> dict | None:
    """策略预设里的博冷参数；cold_matches 缺省或为 0 表示不是博冷策略。"""
    k = int(ps.get("cold_matches", 0) or 0)
    if k <= 0:
        return None
    return {"matches": k,
            "elasticity": float(ps.get("cold_prize_elasticity", 1.0)),
            "hot_min": float(ps.get("cold_hot_min", 0.5)),
            "min_prob": float(ps.get("cold_min_prob", 0.15)),
            "min_prob_relax": float(ps.get("cold_min_prob_relax", 0.0))}


def profile(p: dict, q: dict | None, cfg: dict, ev: dict | None = None) -> dict:
    """某一场的博冷画像：热门、所包冷门、博冷价值、是否满足候选条件。"""
    has_market = bool(q)
    q = q or p
    beta = cfg["elasticity"]
    hot = max(OUTCOMES, key=lambda o: (q[o], p[o], -OUTCOMES.index(o)))
    value = {o: p[o] * max(q[o], 1e-6) ** (-beta) for o in OUTCOMES}
    # 所包冷门：达到 min_prob 的非热门结果里价值最高的（都达不到时在两个非热门里取，候选条件不满足）
    others = [o for o in OUTCOMES if o != hot]
    pool = [o for o in others if p[o] >= cfg["min_prob"]] or others
    # EV 防冷候选兜底：负 EV 时 ev.py 给出的防冷候选若只略低于 min_prob，也放进候选池参与竞争
    ev_relaxed = None
    cold = (ev or {}).get("cold_pick") if isinstance(ev, dict) else None
    relax = cfg.get("min_prob_relax", 0.0)
    if cold and relax > 0 and cold["outcome"] in others and cold["outcome"] not in pool \
            and cfg["min_prob"] * relax <= p[cold["outcome"]] < cfg["min_prob"]:
        pool = pool + [cold["outcome"]]
        ev_relaxed = cold["outcome"]
    upset = max(pool, key=lambda o: (value[o], -OUTCOMES.index(o)))
    why = []
    if q[hot] < cfg["hot_min"]:
        why.append(f"热门市场概率 {q[hot]:.0%} 低于 {cfg['hot_min']:.0%}，算不上大热门")
    if p[upset] < cfg["min_prob"] and upset != ev_relaxed:
        why.append(f"冷门{OUTCOME_ZH[upset]}的模型概率 {p[upset]:.0%} 低于 {cfg['min_prob']:.0%}")
    picks = [o for o in OUTCOMES if o in (hot, upset)]
    return {
        "hot": hot, "hot_zh": OUTCOME_ZH[hot],
        "hot_market": round(q[hot], 4) if has_market else None,     # 没有赔率时不虚构市场概率
        "hot_model": round(p[hot], 4),
        "upset": upset, "upset_zh": OUTCOME_ZH[upset],
        "upset_market": round(q[upset], 4) if has_market else None,
        "upset_model": round(p[upset], 4),
        "picks": picks, "picks_zh": picks_zh(picks),
        "score": round(value[upset] / max(value[hot], 1e-12), 4),
        "eligible": not why, "ineligible_reason": "；".join(why) or None,
        "upset_ev_relaxed": upset == ev_relaxed,
    }


def assign(matches: list[dict], cfg: dict, max_bets: int) -> dict[int, dict]:
    """从选中的比赛里挑出博冷场，返回 {比赛下标: 博冷画像}。

    先取满足候选条件里博冷价值最高的；不足 cold_matches 场时用其余比赛补足（relaxed=True）。
    每个博冷场是双选，注数翻倍：博冷场数不超过 log2(注数上限)，并至少保留一场普通比赛。
    """
    k = min(cfg["matches"], max(len(matches) - 1, 0), int(math.log2(max(max_bets, 1)) + 1e-9))
    profs = [profile(m["probabilities"], m.get("market"), cfg, m.get("ev")) for m in matches]
    order = sorted(range(len(matches)), key=lambda i: (not profs[i]["eligible"], -profs[i]["score"], i))
    return {i: {**profs[i], "relaxed": not profs[i]["eligible"]} for i in order[:k]}
