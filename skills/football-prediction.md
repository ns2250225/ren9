---
name: football-prediction
description: >
  Quantitative football match prediction engine: Elo, Poisson, Dixon-Coles and de-vigged market odds
  combined into calibrated win/draw/loss probabilities. Use to compute match probabilities,
  inspect individual models, or run a time-split backtest.
license: MIT
compatibility: Python 3.10+
metadata:
  version: "1.0.0"
  parent: ren9-analyst
---

# football-prediction：足球预测引擎

多模型融合，全部由 Python 计算，不依赖大模型判断。

## 执行

```bash
python ../scripts/calculate_probability.py --date today
python ../scripts/calculate_probability.py --date today --matches 3,8 --refresh

# 单模型工具
python ../scripts/calculate_elo.py --home-elo 1750 --away-elo 1620
python ../scripts/calculate_elo.py --league E0 --top 20
python ../scripts/dixon_coles.py --league E0 --home Arsenal --away Chelsea

# 时间切分回测 + 学习集成权重
python ../scripts/backtest.py
```

## 模型

| 模型 | 输入 | 说明 |
|---|---|---|
| A. Elo | ClubElo 评级；不可用时由历史赛果自算 | 评级差 + 主场优势，Davidson 模型给出平局概率 |
| B. Poisson | 历史赛果（可混合 xG） | 主客场攻防强度，时间衰减，向联赛均值收缩 |
| C. Dixon-Coles | 历史赛果 | 极大似然估计攻击 / 防守 / 主场优势，ρ 修正 0:0、1:0、0:1、1:1，时间衰减，L2 正则 |
| D. 市场 | football-odds 的去水概率 | 多来源加权平均（低水位来源权重更高） |
| E. 集成 | A–D | 回测学习后为对数线性池化 p(k) ∝ exp(b_k)·Π p_m(k)^{w_m}；缺失的模型自动剔除 |

初始权重 `elo 0.15 / poisson 0.20 / dixon_coles 0.35 / market 0.30`（线性池化，`config/model_weights.yaml`）。
运行 `backtest.py` 后改用回测学习到的参数（写入 `config/model_weights.learned.yaml`）：
**有赔率的比赛和没有赔率的比赛各拟合一套**。回测结果是赛前市场概率最准：纯按回测拟合时，有赔率的比赛里
自建模型的指数是 0，集成等于校准后的市场概率（指数约 1.09，略微锐化，平局略上调）；没有赔率时用
Elo / Poisson / Dixon-Coles。为了让 EV 判断有独立于赔率的信息，有赔率时按 `ensemble.min_model_share`
（默认 30%）给自建模型保留最低份额，内部按无赔率时学到的比例分配；设为 0 即完全按回测结果。
历史样本少的球队（如洲际赛事）对应模型自动降权。

## 输出（每场）

```json
{
  "match_id": "match_001",
  "probabilities": {"win": 0.56, "draw": 0.25, "loss": 0.19},
  "prediction": "WIN",
  "ev": {
    "ev_fair": {"win": 0.14, "draw": -0.09, "loss": -0.24},
    "ev_odds": {"win": 0.12, "draw": -0.18, "loss": -0.31},
    "odds_source": "竞彩官方胜平负",
    "top_pick": "win", "top_ev": 0.14,
    "verdict": "strong_positive", "verdict_zh": "强正EV（+14.0%），模型明显高于市场共识，倾向单选",
    "cold_pick": null
  },
  "model_confidence": 0.72,
  "data_quality": 0.88,
  "models_used": ["elo", "poisson", "dixon_coles", "market"],
  "models_unavailable": {},
  "model_probabilities": {"elo": {"win": 0.5, "draw": 0.27, "loss": 0.23}},
  "weights_used": {"market": 1.0},
  "expected_goals": {"home": 1.65, "away": 0.92},
  "handicap": {"line": -1, "model": {"win": 0.31, "draw": 0.25, "loss": 0.44}}
}
```

- `probabilities` 三项之和恒为 1（主队视角：win=主胜）。
- `ev` 是期望值：`ev_fair` = 模型概率 / 市场去水概率 − 1（剔除机构水位，判断用它）；
  `ev_odds` = 模型概率 × 可买赔率 − 1（优先官方赔率，含水位，只作参考）。
  首选 EV 为正 → 模型比市场更看好（仅作标记，不再因此强制单选）；首选 EV 为负 → 建议双选防冷，
  双选优先包住 `cold_pick`（EV ≥ cold_min 的非首选结果）。没有市场赔率时 `verdict: "unknown"`，
  不虚构 EV。阈值在 `config/settings.yaml` 的 `ev`。EV 是模型与赔率的分歧：回测检验里被标为正 EV 的首选，
  实际命中率并没有高于市场赔率的估计（见 `backtest.py` 输出的 `ev_check`），不要把它转述成"更可能打出"。
- `model_confidence`：模型一致性 + 模型覆盖度 + 结果明确度的组合指标，**不是命中概率**，要和概率分开展示。
- `data_quality`：0–1，赛单、球队对应、历史样本、赔率、Elo、积分榜、近况、开球时间、首发的加权完整度。
- `handicap`：让球胜平负（竞彩扩展），模型概率来自比分矩阵。

## 回测输出要点

`backtest.py` 对每个联赛按周滚动拟合，输出留出集上各模型与集成的
Accuracy / Brier / Log Loss / RPS、校准分箱、不同概率区间的实际命中率、EV 判断的检验（`ev_check`：
各判断档的模型概率、市场概率与实际命中率）。默认配置（回测学习 + 自建模型最低份额）与纯回测结果
不同时，两者分别评估，校准按默认配置计算。
防泄漏措施：模型只用被预测比赛之前的数据；市场概率只用赛前赔率（非收盘）；
集成参数在时间更早的 60% 上拟合、更晚的 40% 上评估。默认 16 个欧洲联赛 + 任九期次涉及的
北欧/巴西/美职等联赛 × 6 个赛季，约 5 分钟。结果存 `data/history/backtest_summary.json`。

任九组合的命中与 ROI 不再用"每 14 场拼一组"的虚构赛单，而是 `ren9/periods.py` 的真实期次回测
（`ren9_period_simulation`）：取官方最近 100 期 14 场赛单、赛果与真实奖金，映射到 football-data
联赛历史后用同一套 walk-forward 概率选 9 场、优化组合、按官方赛果结算。欧冠/欧国联/世界杯等
无历史数据的赛事不可回放（约四成场次），可回放不足 9 场的期次跳过并计入统计；日职/美职/北欧等
联赛（fd_extra，无赔率列）自动并入回测范围。各场带 EV，与优化器的实际用法一致；给出
"不带 EV 规则"（`ren9_period_simulation_without_ev`）和"纯回测结果"
（`ren9_period_simulation_learned`）两种对照。期次范围完全晚于集成参数的拟合区间，同样无泄漏。

## 规则与错误处理

- 某模型缺输入 → 记入 `models_unavailable` 并说明原因，不参与集成。
- 所有模型都缺输入 → `status: "no_prediction"`，`probabilities: null`。不要替它猜一个概率。
- 单队历史场次少于 `data.min_history_matches`（默认 4）不运行 Poisson / Dixon-Coles。
- 不要用一期的结果评价模型质量；用回测与累计复盘指标。
