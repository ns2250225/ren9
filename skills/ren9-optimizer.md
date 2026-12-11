---
name: ren9-optimizer
description: >
  Allocate single / double / triple selections across the nine chosen Ren9 matches under a budget,
  and compute ticket count, cost and model-estimated coverage probability. Supports conservative,
  balanced, aggressive and cold-hunting (博冷) strategies, and plain ticket-count calculation.
license: MIT
compatibility: Python 3.10+
metadata:
  version: "1.0.0"
  parent: ren9-analyst
---

# ren9-optimizer：投注组合优化

为选出的 9 场比赛分配单选、双选、全选。

## 执行

```bash
python ../scripts/optimize_bet.py --strategy balanced
python ../scripts/optimize_bet.py --all-strategies              # 四套方案
python ../scripts/optimize_bet.py --strategy cold                # 博冷
python ../scripts/optimize_bet.py --strategy aggressive --budget 200
python ../scripts/optimize_bet.py --count "3;31;10;3;310;0;3;31;0"   # 只算注数，不联网
```

输入：通用参数 + `--strategy`、`--all-strategies`、`--budget`（元，覆盖策略默认上限）。
`--count` 用开奖代码描述每场选择（3=胜、1=平、0=负），分号分隔。

## 注数与金额

```text
N = 各场选择数的乘积
例：胜 | 胜平 | 平负 | 胜 | 胜平负 | 负 | 胜 | 胜平 | 负
N = 1×2×2×1×3×1×1×2×1 = 24 注；每注 2 元 → 48 元
```

## 优化方法

在注数上限（预算）和双选 / 全选场次上限内，对 3^9 = 19683 种配置穷举，最大化

```text
Π f_i(S_i) / N^λ        f_i(S) = Σ_{o∈S} p_i(o) · q_i(o)^(−α)
```

`p` 为模型概率，`q` 为市场概率。α = 0 时 f 就是该场的覆盖概率，目标即 9 场全中的概率；
λ 是成本厌恶——只有覆盖率提升超过 2^λ 倍才把单选升为双选；α > 0 时偏向市场低估的结果（冷门）。

| 策略 | 默认注数上限 | 双选 / 全选上限 | λ | α | 特点 |
|---|---:|---|---:|---:|---|
| conservative 保守 | 8 注（16 元） | 3 / 0 | 0.30 | 0 | 明确场次为主，控制成本 |
| balanced 均衡 | 32 注（64 元） | 4 / 1 | 0.25 | 0 | 兼顾概率与成本（2026-12 按真实期次回测从 24 注上调） |
| aggressive 激进 | 256 注（512 元） | 8 / 3 | 0.05 | 0.35 | 保留部分冷门，扩大覆盖（从 128 注上调） |
| cold 博冷 | 128 注（256 元） | 8 / 3 | 0.05 | 0 | 3 场大热门热门照买 + 加包冷门，博热门翻车（见下节） |

预设在 `config/settings.yaml` 的 `strategy.presets`，可修改。

### EV 防冷（期望值判断）

每场的期望值 EV（见 football-prediction）参与单选/双选的分配，规则由 `config/settings.yaml` 的 `ev` 控制：

- **首选 EV 为负**（市场比模型更不看好首选）→ λ 变小（λ_i = λ + lambda_per_ev·EV，
  截断到 [lambda_min, lambda_max]），更倾向双选/全选防冷；**首选 EV 为正不再抬升 λ**
  （`ev.lambda_positive_scale` 默认 0；复盘里两场强正 EV 单选漏掉后取消，设 1.0 恢复）；
  双选的第二个结果带 EV 加成（`double_ev_weight`），优先包住 EV 最高的防冷候选（冷门），
  而不是次概率项；单选永远取概率最高项，与模型 prediction 一致；
- 没有 EV（无赔率）的比赛用基础 λ 与纯概率排序，行为不变。
- EV 是模型与赔率的分歧。回测没有证实它带来赔率以外的信息：关闭 EV 规则后，只买一张复式的
  全中次数反而更多（见 README 回测结果）。
- `selections[]` 每项带 `top_ev`（首选公平EV）、`ev_verdict` / `ev_verdict_zh`（判断）、
  `cold_pick_zh` / `cold_covered`（防冷候选是否已被包住）、`ev_lambda`（该场调整后的成本厌恶）。

### 博冷策略（cold）

预设里 `cold_matches > 0` 即为博冷策略（`ren9/cold.py`），博的是**热门的冷**：在 9 场里挑
`cold_matches`（默认 3）场大热门作为"博冷场"，**热门照买，再加上热门翻车的冷门结果**（双选，每张票都包含），
其余场次在剩下的预算（注数上限 ÷ 2^K）内照常优化。普通方案常把大热门单选当胆，热门一翻车就出局；
博冷场就是为了在这种多数彩票出局、奖金放大的期次里不出局。

- 博冷场按博冷价值挑：结果价值 v = p·q^(−β)（β = `cold_prize_elasticity`，用真实奖金标定为 1.1）；
  所包冷门 = 模型概率 ≥ `cold_min_prob`（0.15）的非热门结果里 v 最高的；博冷价值 = v(冷门) ÷ v(热门)。
  候选条件：热门市场概率 ≥ `cold_hot_min`（0.5）；不足时用其余比赛补足（`relaxed: true`）。
- 输出多了 `cold_hunt`：`matches[]`（`seq`、`hot_zh` 热门、`upset_zh` 博的冷门、`hot_market` /
  `upset_market` / `upset_model`、`picks_zh`、`score` 博冷价值、`relaxed`）与 `upset_hit_probability`
  （全中且至少一场热门翻车的模型概率）；`selections[]` 每项多 `cold_hunt` / `hot_pick_zh` / `upset_zh`。
  其他策略 `cold_hunt` 为 null。
- 真实期次回测（52 期，128 注）：全中 8 次，其中 4 次靠博冷场热门翻车命中（含 10,334 元一期）；
  同样花费的激进 10 次、0 次靠热门翻车。回测没有证明博冷比激进更赚钱。
- 只在用户明确想博冷门 / 博大奖时推荐；转述时用"第 X 场热门胜照买、加包冷门平"的口径，
  不要说成"X 会爆冷"；说明它把覆盖从三项接近的比赛挪到了大热门的冷门上，全中次数比同样花费的激进少。

### 多票组合（默认开启）

一张复式票覆盖的是各场选项相乘的"矩形"，里面包含不少概率极低的组合（例如所有双选场同时打出次选）。
同样的注数拆成几张**互不重叠**的复式票——主票覆盖各场首选附近的组合，副票只在最不确定的一两场
换成次选——全中概率更高。每个策略的 `max_tickets`（保守 3 / 均衡 5 / 激进 6）是最多拆成几张票，
设为 1 即只出一张复式。多票方案不受"双选 / 全选场次上限"约束，注数仍不超过预算。

**平局保险票**（均衡 / 激进策略，`insurance_matches`）：把主票里概率最低的"边际票"换成
9 场全按首选打底、漏场风险最高的一场共同单选升双选的救场票（强热门通常是平）——热门翻车时
所有主票同时出局，复盘显示漏掉的结果一半以上是大热门的平局。其余主票原样保留、总注数不超预算；
保险票概率不高于被换掉的边际票时不换（`tickets[].insurance = true` 标记）。回测显示它不改变
全中次数、ROI 略升；它救不了两场强热门同时翻车的期，是尾部对冲而非保证。

- `tickets[]` 是**购买清单**：每张票的 9 场选择（`picks`）、注数、金额、全中概率。每张票单独购买，
  任意一张 9 场全中即中奖；各票互不重叠，所以总全中概率是各票之和。
- `selections[]` 是单张复式方案的逐场选择（报告里的"方案 A"，与 `compound_alternative` 一致，
  可以照它买成一张复式）；每项的 `tickets_picks` 是多票方案在该场覆盖到的全部结果，**不能**当成一张复式票去买。
- 两种买法二选一：方案 A（单张复式）或方案 B（`tickets[]`）。`bet_count` / `hit_probability` 与复盘按方案 B 计算。
- `compound_alternative` 是同样预算只买一张复式的结果，用于对照。
- 真实期次回测（最近 100 期官方赛单中可回放的 56 期，默认配置）里 9 场全中期数：保守 3 对 2、
  均衡 8 对 4、激进 14 对 11（多票 对 单张复式）。向用户展示方案时必须逐票列出购买清单。
- 策略选择建议（2026-12 真实期次回测）：默认用均衡；用户明确要更高命中率且接受更高成本时
  推荐激进（全中率 25.0%，每期约 504 元）；追求最低成本用保守（全中率 5.4%，每期 16 元）。
  不要向用户承诺 ROI——奖金集中在个别冷门期，回测 ROI 由一两期主导，没有统计意义。

## 输出

```json
{
  "date": "2026-11-24",
  "strategy": "balanced",
  "selected_matches": [1, 3, 4, 6, 7, 8, 10, 13, 14],
  "excluded_matches": [2, 5, 9, 11, 12],
  "selections": [
    {"seq": 1, "match": "博德闪耀 vs LASK林茨", "picks": ["win", "loss"], "picks_zh": "胜负",
     "type": "双选", "coverage": 0.811, "risk_level": "LOW",
     "top_ev": -0.031, "ev_verdict": "negative", "ev_verdict_zh": "负EV（-3.1%），市场比模型更不看好首选，建议双选防冷",
     "cold_pick_zh": "负", "cold_covered": true, "ev_lambda": 0.13}
  ],
  "mode": "tickets",
  "tickets": [
    {"no": 1, "bet_count": 12, "cost": 24, "hit_probability": 0.0296,
     "picks": "1:胜负 / 3:胜 / 4:胜 / 6:胜负 / 7:胜平负 / 8:负 / 10:胜 / 13:负 / 14:胜"}
  ],
  "ticket_count": 4,
  "compound_alternative": {"bet_count": 24, "total_cost": 48, "hit_probability": 0.0501},
  "singles": 5, "doubles": 3, "triples": 1,
  "bet_count": 24,
  "unit_price": 2,
  "total_cost": 48,
  "budget": 48,
  "hit_probability": 0.0568,
  "all_singles_hit_probability": 0.0212,
  "note": "多选会提高组合覆盖率，但成本同比例增加，并不代表一定提高最终收益。"
}
```

## 规则与错误处理

- `hit_probability` 是假设各场独立时模型估计的 9 场全中概率，是估计值，不是保证。
- 必须向用户说明：多选增加覆盖的同时增加成本，并不代表一定提高最终收益。
- EV 防冷是模型估计的判断：正 EV 不保证打出，负 EV 的双选也不保证防住；向用户转述判断时
  保持报告口径（首选EV 数值 + 强正/正/负EV 标签），不要自行改成"必出"、"必冷"或"更可能打出"。
- 筛选未成功（`insufficient` / `invalid_schedule`）时返回 `bet_count: 0` 和原因，不生成方案。
- 预算不足一注（< 2 元）报错。
- 本 Skill 只做计算，不购买彩票。
