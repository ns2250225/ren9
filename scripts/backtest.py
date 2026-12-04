#!/usr/bin/env python
"""时间切分回测：评估各模型与集成的 Brier / Log Loss / RPS / 准确率 / 校准，并学习集成参数；
任九组合的命中与 ROI 用最近 100 期官方赛单模拟（ren9_period_simulation）。

训练数据始终早于被预测比赛；市场概率只用赛前赔率。学习到的权重只有在留出集上
不差于初始权重时才写入 config/model_weights.learned.yaml。

示例：
    python scripts/backtest.py
    python scripts/backtest.py --leagues E0,D1,SP1 --no-apply
    python scripts/backtest.py --periods 100          # 任九期次回测取最近 100 期（0 = 跳过）
"""
import argparse
from datetime import date

from _cli import main

from ren9.common import resolve_date


def body():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--leagues", default=None,
                   help="football-data.co.uk 联赛代码，逗号分隔（缺省为 16 个欧洲联赛，"
                        "任九期次涉及的日职/美职/北欧等联赛会自动并入）")
    p.add_argument("--date", default="today", help="只使用该日期之前的比赛")
    p.add_argument("--seasons", type=int, default=6, help="每个联赛加载的赛季数（最早一季只做预热）")
    p.add_argument("--step-days", type=int, default=7, help="滚动重拟合的步长（天）")
    p.add_argument("--periods", type=int, default=100,
                   help="任九期次回测取最近多少期官方赛单（0 = 跳过期次回测）")
    p.add_argument("--no-apply", action="store_true", help="只评估，不写入学习到的权重")
    p.add_argument("--full", action="store_true")
    args = p.parse_args()
    from ren9 import backtest

    s = backtest.run([x.strip() for x in args.leagues.split(",") if x.strip()] if args.leagues else None,
                     date.fromisoformat(resolve_date(args.date)), args.seasons, args.step_days,
                     not args.no_apply, args.periods)
    if args.full or s.get("status") != "ok":
        return s
    keys = ("status", "leagues", "samples", "fit_samples", "holdout_samples", "test_range",
            "holdout_range", "learned", "elo_draw_nu", "selector_learned", "form_adjust_learned", "holdout",
            "ensemble_default_weights", "ev_check", "ece", "top_pick_buckets", "ren9_period_simulation",
            "ren9_period_simulation_without_ev", "ren9_period_simulation_learned",
            "ren9_period_simulation_error", "applied", "leakage_controls")
    return {k: s[k] for k in keys if k in s}


if __name__ == "__main__":
    main(body)
