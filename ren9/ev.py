"""期望值（EV）：模型概率与市场赔率的偏差，用于每场"单选打出 / 双选防冷"的判断。

两种口径（见 config/settings.yaml 的 ev 注释）：
    公平EV = 模型概率 / 市场去水概率 − 1 —— 剔除了各机构水位（5%~14%）的影响，
             衡量模型相对市场共识的高估 / 低估程度，跨来源可比，判断用它；
    含水位EV = 模型概率 × 可买赔率 − 1 —— 按实际能买到的赔率计算的价值，包含水位成本，
             传统足彩任九奖金开奖后按奖池浮动，该值只作参考。

判断规则（阈值可在配置中调整）：
    首选公平EV ≥ strong_positive → 强正EV：模型明显高于市场共识，倾向单选；
    首选公平EV > 0              → 正EV：模型高于市场共识，可以单选；
    首选公平EV < negative       → 负EV：市场比模型更不看好首选，建议双选防冷；
    非首选结果的公平EV ≥ cold_min → 该结果为防冷候选，双选时应优先包住它。
没有市场赔率的比赛无法计算 EV，如实标记为 unknown，不虚构。
"""
from __future__ import annotations

from ren9.common import OUTCOME_ZH, OUTCOMES, rnd, settings

# 赔率/市场概率用 home/draw/away，模型概率用 win/draw/loss
KEY = {"win": "home", "draw": "draw", "loss": "away"}

VERDICT_SHORT = {"strong_positive": "强正EV", "positive": "正EV", "neutral": "EV持平",
                 "negative": "负EV", "unknown": "无EV"}


def config() -> dict:
    c = settings().get("ev", {})
    return {
        "strong_positive": float(c.get("strong_positive", 0.03)),
        "positive": float(c.get("positive", 0.0)),
        "negative": float(c.get("negative", -0.01)),
        "cold_min": float(c.get("cold_min", 0.05)),
        "lambda_per_ev": float(c.get("lambda_per_ev", 4.0)),
        "lambda_positive_scale": float(c.get("lambda_positive_scale", 0.0)),
        "lambda_min": float(c.get("lambda_min", 0.05)),
        "lambda_max": float(c.get("lambda_max", 1.5)),
        "double_ev_weight": float(c.get("double_ev_weight", 0.5)),
    }


def _pick_odds_source(sources: list) -> dict | None:
    """可买赔率的来源：优先官方（竞彩官方是实际可买的赔率），否则取水位最低的商业机构。"""
    dict_sources = [s for s in sources if isinstance(s, dict)]
    pool = [s for s in dict_sources if s.get("odds") and s.get("kind") == "official"] or \
           [s for s in dict_sources if s.get("odds")]
    if not pool:
        return None
    return min(pool, key=lambda s: s.get("overround") if s.get("overround") is not None else 0.5)


def _verdict(ev_top: float, cfg: dict) -> tuple[str, str]:
    if ev_top >= cfg["strong_positive"]:
        return "strong_positive", f"强正EV（{ev_top:+.1%}），模型明显高于市场共识，倾向单选"
    if ev_top > cfg["positive"]:
        return "positive", f"正EV（{ev_top:+.1%}），模型高于市场共识，可以单选"
    if ev_top >= cfg["negative"]:
        return "neutral", f"EV与市场基本一致（{ev_top:+.1%}）"
    return "negative", f"负EV（{ev_top:+.1%}），市场比模型更不看好首选，建议双选防冷"


def compute(probabilities: dict, market: dict | None, sources: list[dict]) -> dict:
    """由最终集成概率 + 市场去水概率 + 各来源赔率计算每场三个结果的 EV 与判断。

    probabilities/win-draw-loss；market 为 odds 阶段的市场共识（fair_probability 为 home/draw/away）；
    sources 为该场的赔率来源列表。任何一部分缺失时对应字段为 None，不虚构。
    """
    cfg = config()
    fair = (market or {}).get("fair_probability")
    top = max(OUTCOMES, key=lambda o: (probabilities[o], -OUTCOMES.index(o)))
    ev_fair = ({o: rnd(probabilities[o] / max(fair[KEY[o]], 1e-9) - 1.0) for o in OUTCOMES}
               if fair else None)
    src = _pick_odds_source(sources or [])
    ev_odds = ({o: rnd(probabilities[o] * src["odds"][KEY[o]] - 1.0) for o in OUTCOMES}
               if src else None)

    if ev_fair is None:
        return {"top_pick": top, "top_ev": None, "ev_fair": None,
                "ev_odds": ev_odds, "odds_source": (src or {}).get("label"),
                "verdict": "unknown", "verdict_zh": "没有市场赔率，无法计算期望值EV", "cold_pick": None}

    verdict, verdict_zh = _verdict(ev_fair[top], cfg)
    # 防冷候选：非首选结果里公平EV最高、且达到 cold_min 的那个
    cold = None
    others = [o for o in OUTCOMES if o != top]
    best = max(others, key=lambda o: ev_fair[o])
    if ev_fair[best] >= cfg["cold_min"]:
        cold = {"outcome": best, "outcome_zh": OUTCOME_ZH[best], "ev": ev_fair[best]}
    return {"top_pick": top, "top_ev": ev_fair[top], "ev_fair": ev_fair,
            "ev_odds": ev_odds, "odds_source": (src or {}).get("label"),
            "verdict": verdict, "verdict_zh": verdict_zh, "cold_pick": cold}


def lambda_for(ev: dict | None, base_lambda: float, cfg: dict | None = None) -> float:
    """该场的成本厌恶 λ：首选 EV 越负越倾向双选/全选防冷。

    λ_i = base + lambda_per_ev × 首选公平EV，截断到 [lambda_min, lambda_max]；
    没有 EV（无赔率）的比赛用策略基础 λ。
    正 EV 原本按同一公式抬升 λ（更倾向单选），但复盘与回测都没有证实"模型比市场更看好"的
    首选更准（见 README 的 EV 检验，第 26177 期两场强正 EV 单选全部漏掉），抬升反而把双选
    保险挤掉，所以默认 lambda_positive_scale = 0：正 EV 不再抬升 λ；设 1.0 恢复原行为。
    """
    cfg = cfg or config()
    top_ev = (ev or {}).get("top_ev")
    if top_ev is None:
        return base_lambda
    effective = top_ev if top_ev < 0 else top_ev * cfg["lambda_positive_scale"]
    return round(min(max(base_lambda + cfg["lambda_per_ev"] * effective, cfg["lambda_min"]), cfg["lambda_max"]), 4)


def boosted_value(p: float, q: float, alpha: float, ev_o: float | None, evw: float) -> float:
    """多选排序用的选项价值：p·q^(−α)，再乘上非首选结果的 EV 加成（1 + w·max(EV, 0)）。

    EV 加成只提升市场低估的结果，让双选防冷时优先包住高 EV 的冷门；单选的排序不受影响
    （见 optimizer._options：α = 0 时第一项恒为概率最高项）。
    """
    v = p * max(q, 1e-6) ** (-alpha)
    if evw > 0 and ev_o is not None:
        v *= 1.0 + evw * max(ev_o, 0.0)
    return v
