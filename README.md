# Ren9 Analyst — 足彩任九智能推荐分析 Skill

面向中国体育彩票**传统足彩任选 9 场**的通用 Agent Skill：自动获取官方 14 场赛单，采集公开数据，
用 Elo / Poisson / Dixon-Coles / 市场去水概率融合计算胜平负概率与期望值 EV，评估风险，14 选 9，
按"正 EV 倾向单选、负 EV 双选防冷"优化单选 / 双选组合并拆成多张互不重叠的复式票
（同样注数下全中概率更高），生成报告并在开奖后复盘。
提供保守 / 均衡 / 激进 / 博冷四套策略；博冷策略挑 3 场大热门，热门照买、同时包住热门翻车的冷门，
博多数彩票出局时的高奖金（见"博冷策略"）。
扩展支持竞彩足球胜平负、让球胜平负。

- 本地运行，无需后端、无需 GPU、无需付费 API 或 API Key
- 标准 `SKILL.md` + Python CLI，不依赖任何 Agent 平台的专属接口
- 所有数字都由 Python 计算，每项数据带来源与抓取时间；缺失的数据不会被编造或当作 0

> **声明**：本项目只做数据分析。概率是模型估计，不保证命中或盈利，不构成投注建议；
> 不代购彩票、不登录体彩网站、不涉及支付。

## 快速开始

```bash
python -m venv .venv
# Windows:  .venv\Scripts\Activate.ps1      Linux / macOS:  source .venv/bin/activate
pip install -r requirements.txt

python -m pytest tests/                 # 离线测试（不联网）
python scripts/check_sources.py         # 实测各数据源是否可用
python scripts/generate_report.py --date today --all-strategies --print
python scripts/backtest.py --periods 100   # 回测（期次数据优先读 lottery_lab 本地库，见下文）
```

需要 Python 3.10+。

回测的期次数据优先读 [lottery_lab](https://github.com/ahui-ABC/lottery_lab) 本地库
（可选， vendored 于 `data/vendor/lottery_lab`；缺库时自动回退体彩官方接口）。回填方法：

```bash
git clone --depth 1 https://github.com/ahui-ABC/lottery_lab data/vendor/lottery_lab
python3.13 -m venv data/vendor/lottery_lab/.venv && data/vendor/lottery_lab/.venv/bin/pip install httpx pyyaml
cd data/vendor/lottery_lab && PYTHONPATH=src .venv/bin/python -m lottery_lab.cli collect-draws && cd ../..
```

## 安装为 Agent Skill

把项目根目录作为一个 Skill 安装到 Agent 的 Skills 目录即可，子 Skill 随主 Skill 一起安装。

```bash
python install.py --agent claude                 # ~/.claude/skills/ren9-analyst
python install.py --agent claude --project .     # <项目>/.claude/skills/ren9-analyst
python install.py --agent codex                  # ~/.agents/skills/ren9-analyst
python install.py --target /path/to/skills       # 其他 Agent：直接指定 Skills 目录
python install.py --list                         # 查看各 Agent 的默认目录
```

可加 `--deps`（同时安装依赖）、`--mode link`（符号链接）、`--force`（覆盖，保留 `data/`）。
OpenClaw、Hermes 的 Skills 目录随版本变化，默认路径不对时用 `--target` 指定。

安装后对 Agent 说：

```text
帮我分析今天的任九，自动推荐一套方案。
推荐今天的任九，保守策略。
分析本期14场比赛，生成四套方案。
这期想博个冷门，用博冷策略。
重新分析第3场和第8场。
复盘昨天的任九预测。
```

## CLI

所有脚本输出 UTF-8 JSON 到 stdout，可在任意目录执行。

```bash
python scripts/fetch_schedule.py --date today           # 官方 14 场赛单 + 校验
python scripts/fetch_team_data.py --date today          # 球队 / 比赛数据
python scripts/fetch_odds.py --date today               # 赔率、隐含概率、去水概率
python scripts/calculate_probability.py --date today    # 胜平负概率
python scripts/calculate_risk.py --date today           # 风险分级
python scripts/select_matches.py --date today           # 14 选 9
python scripts/optimize_bet.py --strategy balanced      # 单选 / 双选组合
python scripts/generate_report.py --date today          # 完整报告（自动补跑上游阶段）
python scripts/review_results.py --date yesterday       # 赛后复盘

python scripts/backtest.py                              # 时间切分回测 + 学习集成参数 + 最近100期任九回测（约 10 分钟）
python scripts/backtest.py --periods 200 --no-apply     # 任九期次回测取最近 200 期，只评估不写回权重
python scripts/check_sources.py                         # 数据源实测
python scripts/calculate_elo.py --home-elo 1750 --away-elo 1620
python scripts/dixon_coles.py --league E0 --home Arsenal --away Chelsea
python scripts/fetch_odds.py --odds 1.85,3.40,4.20      # 只算去水概率
python scripts/optimize_bet.py --count "3;31;10;3;310;0;3;31;0"   # 只算注数
```

通用参数：

| 参数 | 说明 |
|---|---|
| `--date` | today / yesterday / tomorrow / YYYY-MM-DD（北京时间） |
| `--period` | 传统足彩期号；缺省时选"销售窗口包含该日期且最先截止"的一期 |
| `--game-type` | `ren9`（默认）或 `jczq`（竞彩足球） |
| `--strategy` | conservative / balanced / aggressive / cold（博冷）；`--all-strategies` 同时生成四套 |
| `--budget` | 预算上限（元） |
| `--matches 3,8` | 只重新分析指定场次（配合 `--refresh`） |
| `--refresh` | 忽略缓存，重新抓取并重算 |
| `--manual 文件` | 手动赛单（官方接口不可用时） |
| `--full` | 输出完整 JSON；`--print` 直接输出 Markdown 报告 |

各阶段结果保存在 `data/cache/runs/<玩法>_<期号>/`，后续阶段自动复用；上游变化
（赛程变更、`--refresh`、模型权重变化、EV 阈值变化）会触发下游重算。

## 工作流程

```text
官方 14 场赛单 → 校验（数量 / 重复 / 缺失 / 变更）
   → 球队与比赛数据（每项带来源与时间）
   → 赔率（官方与商业来源分开）→ 隐含概率 → 去水概率 → 按水位加权的市场共识
   → Elo / Poisson / Dixon-Coles / 市场 → 集成概率（回测学习的对数线性池化）
   → 期望值 EV（公平EV = 模型概率 / 市场去水概率 − 1；正EV倾向单选，负EV双选防冷）
   → 风险分级 LOW / MEDIUM / HIGH / UNKNOWN
   → 数据过滤 → MatchScore → 选 9 排 5
   → 单选 / 双选 / 全选优化（预算约束 + EV 防冷）→ 拆成多张互不重叠的复式票（购买清单）
   → Markdown + JSON 报告 → 保存预测与数据快照
   → 开奖后复盘（Accuracy / Brier / Log Loss / RPS / 校准 / 真实 ROI）
```

停止条件：没有官方赛单、赛单不是完整的 14 场、有效比赛不足 9 场时，不生成正式推荐，
并说明原因；任何情况下都不会用竞彩比赛或其他联赛比赛补齐 14 场。

## 数据源

`scripts/check_sources.py` 会实测每个接口并把结果写入 `data/cache/source_status.json`。
下表是 2026-11-27 的实测结果：

| 数据源 | 内容 | 实测 | 不可用时 |
|---|---|---|---|
| 中国体彩网（传统足彩） | 期号、14 场赛单、截止时间、开奖结果、任九奖金 | 可用 | 备用官方接口 → 同期缓存 → 手动赛单 |
| lottery_lab 本地库（vendored 于 `data/vendor/lottery_lab`） | 任九回测的最近数百期赛单/赛果/奖金（其 `collect-draws` 从体彩官方接口回填到 SQLite，ren9 只读） | 可用（2026-12-05 回填 760 期，与官方接口逐期一致） | 回测自动回退体彩官方接口 |
| 中国体育彩票（竞彩） | 竞彩比赛、胜平负 / 让球胜平负官方赔率 | 可用（官方赛果接口返回 403，未使用） | 只用其余模型预测 |
| 500 彩票网（任九选号页） | 当期 14 场的多家机构平均欧赔，补齐竞彩 / ESPN 没有赔率的比赛（次级联赛常见） | 可用（只支持当前在售期） | 只用竞彩官方与 ESPN 的赔率 |
| ESPN 公开接口 | 赛程对应、开球时间、积分榜、近 5 场、首发、商业赔率、洲际赛事历史 | 可用 | 该场球队数据缺失并提示 |
| football-data.co.uk | 国内联赛历史赛果、射门、xG、赛前赔率 | 可用 | 改用 ESPN 历史赛果 |
| ClubElo | 跨联赛 Elo | 本机网络下连接失败 | 由历史赛果自算 Elo（仅同赛事内可比） |
| Understat | xG / xGA | 返回维护页 | 使用 football-data.co.uk 的 xG 列 |

主力缺阵在官方首发公布后（开球前约 1 小时）由"本场首发 vs 近期首发"推断，并小幅修正概率和风险；
在此之前为"未知"，重新运行并加 `--refresh` 即可更新。
没有已验证的免费来源的字段——伤停 / 停赛名单、预计首发、主教练、战术——固定为"未知"，
并在报告的"数据缺失提醒"中列出。只有 ESPN 已发布完整 11 人首发才记为官方首发。

赛事与数据源的映射在 `config/data_sources.yaml`，球队中英文名在 `config/team_aliases.yaml`。
表里没有的球队会通过"同一赛事同一比赛日的对阵配对"自动学习并记入
`data/cache/learned_aliases.json`；新增赛事需要在 `competitions` 里加一行映射。

## 模型

| 模型 | 说明 |
|---|---|
| Elo | 评级差 + 主场优势，Davidson 模型给出平局概率 |
| Poisson | 主客场攻防强度，时间衰减，向联赛均值收缩，可混合 xG |
| Dixon-Coles | 极大似然估计攻击 / 防守 / 主场优势，ρ 修正 0:0、1:0、0:1、1:1，时间衰减，L2 正则 |
| 市场 | 各赔率来源去水概率的加权平均：商业机构用幂次法去水、竞彩官方用比例法；水位越低的来源权重越高 |
| 集成 | 回测学习的对数线性池化（有赔率 / 无赔率的比赛各一套参数）；有赔率时自建模型保留最低份额 `min_model_share`（默认 30%）；缺失模型自动剔除；历史样本少的模型按样本量降权 |

`model_confidence` 是模型一致性 / 覆盖度 / 结果明确度的组合指标，不是命中概率。

### 期望值 EV 与防冷判断

每场比赛计算三个结果的期望值（`ren9/ev.py`，输出在预测的 `ev` 字段）：

| 口径 | 公式 | 用途 |
|---|---|---|
| 公平EV | 模型概率 / 市场去水概率 − 1 | 剔除各机构水位（5%~14%），跨来源可比，**判断用它** |
| 含水位EV | 模型概率 × 可买赔率 − 1 | 按实际能买的赔率算价值；水位成本所致普遍为负，任九奖金浮动，只作参考 |

判断规则（阈值在 `config/settings.yaml` 的 `ev`）：

- 首选公平EV ≥ 3%（`strong_positive`）→ 强正EV：模型明显高于市场共识，倾向单选；
- 首选公平EV > 0 → 正EV，可以单选；
- 首选公平EV < −1%（`negative`）→ 负EV：市场比模型更不看好首选，**建议双选防冷**；
- 非首选结果公平EV ≥ 5%（`cold_min`）→ 提示为防冷候选，双选优先包住它。

优化器按 EV 调整每场的成本厌恶（正 EV 场更倾向单选，负 EV 场更倾向双选/全选），
双选排序带 EV 加成让防冷双选包住高 EV 的冷门；单选始终取概率最高项，与模型 prediction 一致。
没有赔率的比赛无法计算 EV（显示 —），不会编造。

EV 反映的是模型与市场赔率的分歧。有赔率的比赛里，市场去水概率本身是集成的一项输入，如果集成完全
按回测结果（自建模型份额为 0），模型与赔率几乎一致，公平EV 只在 ±3% 以内，防冷规则基本不触发。
所以默认配置给自建模型保留了 30% 的最低份额（`config/model_weights.yaml` 的 `ensemble.min_model_share`），
让 EV 有独立于赔率的信息。代价和回测检验见下面的"回测结果"。

### 回测结果

`python scripts/backtest.py` 对每个联赛按周滚动拟合（只用被预测比赛之前的数据，市场概率只用
赛前赔率而非收盘赔率），在时间更早的 60% 预测上拟合集成参数，在更晚的 40% 上评估。
2026-12-05 运行的结果（16 个欧洲联赛 + 瑞典/挪威/芬兰/巴西/美职 × 6 个赛季；留出集 9197 场）：

| 模型 | 准确率 | Brier | Log Loss | RPS |
|---|---:|---:|---:|---:|
| Elo | 50.4% | 0.601 | 1.0056 | 0.207 |
| Poisson | 49.5% | 0.611 | 1.0201 | 0.211 |
| Dixon-Coles | 50.3% | 0.604 | 1.0113 | 0.208 |
| 市场去水 | 52.1% | 0.588 | 0.9867 | 0.201 |
| 集成（初始权重） | 51.4% | 0.596 | 0.9986 | 0.204 |
| 集成（无赔率时：只用 Elo / Poisson / Dixon-Coles） | 50.3% | 0.601 | 1.0050 | 0.206 |
| 集成（回测学习，自建模型份额 0） | 52.1% | 0.588 | 0.9860 | 0.200 |
| 集成（默认配置，自建模型份额 30%） | 51.8% | 0.589 | 0.9883 | 0.201 |

如实说明：

- **市场赔率是最强的单一信号。** 纯按回测拟合时，Elo / Poisson / Dixon-Coles 的指数都是 0
  （自建模型份额 0），有赔率的比赛最终概率就是校准后的市场概率（指数 1.10，平局略上调）。
  自建模型的份额越高，准确率越低：份额 0 为 52.1%，默认 30% 为 51.8%（2026-12-04 的份额扫描：
  20% 为 51.4%，30% 为 51.3%，50% 为 51.3%，70% 为 50.7%；初始线性权重为 50.9%）。
  没有赔率时只能靠自建模型，准确率约低 1.8 个百分点。
- **默认配置给自建模型保留 30% 的份额，是为了让 EV 判断有独立于赔率的信息，而不是为了准确率。**
  份额为 0 时 EV 只在 ±3% 以内，防冷规则基本不触发。真实期次回测里，份额 0 的 9 场全中次数
  也更少（2026-12-04 实验：激进 10 对 14、均衡 7 对 8）；份额到 50% 以后单场准确率明显下降
  （见"策略与多票组合"）。
- **EV 判断还没有被回测证实。** 默认配置下，各判断档的首选结果在留出集上的表现：

  | EV 判断 | 场数 | 模型概率 | 市场概率 | 实际命中 |
  |---|---:|---:|---:|---:|
  | 强正EV | 1589 | 48.4% | 45.8% | 44.2% |
  | 正EV | 2574 | 54.4% | 53.7% | 53.9% |
  | EV持平 | 1099 | 54.9% | 55.2% | 56.4% |
  | 负EV | 3935 | 48.8% | 50.8% | 52.2% |
  | 防冷候选（该结果本身） | 3211 | 24.0% | 22.4% | 21.5% |

  如果 EV 判断带来了赔率以外的信息，实际命中率应该接近模型概率。实际上强正 EV 的首选命中得比
  市场估计还少，负 EV 的首选反而命中得更多：自建模型与赔率的分歧来自它们自身的偏差，而不是
  市场漏看的信息。报告里的 EV 标签表示的是"模型与赔率的分歧"，不表示该结果更可能打出。
  真实期次回测里，关闭 EV 防冷规则后激进的全中次数 15 对 14、保守策略 ROI 从 107% 掉到 52%
  （2026-12-05 运行）：EV 调整成本厌恶 λ 确实在帮方案避开冷门，规则保留。
- **单场准确率的上限就在 52% 左右**，任何模型都很难超过。所以提高任九命中率主要靠三件事：
  尽量让每场都有赔率（新增 500 彩票网的平均欧赔）、临近截止再跑一次（收盘赔率比早盘更准，
  `--refresh`）、以及下面的多票组合。

#### 任九真实期次回测（最近 100 期官方赛单）

任九组合的命中与 ROI 不再用"每 14 场拼一组"的虚构赛单，而是取官方最近 100 期的 14 场赛单、
赛果与真实奖金回放（`ren9/periods.py`；`--periods` 调整期数）。期次数据优先读 **lottery_lab
本地库**（`providers/lottery_lab.py`；上游项目 vendored 于 `data/vendor/lottery_lab`，只读其
SQLite），库缺失/期数不足/打不开时自动回退体彩官方接口，每期的 source 字段记录实际来源。
回填/更新本地库（lottery_lab 要求 Python 3.13+，采集路径只需 httpx + pyyaml）：

```bash
git clone --depth 1 https://github.com/ahui-ABC/lottery_lab data/vendor/lottery_lab
python3.13 -m venv data/vendor/lottery_lab/.venv && data/vendor/lottery_lab/.venv/bin/pip install httpx pyyaml
cd data/vendor/lottery_lab && PYTHONPATH=src .venv/bin/python -m lottery_lab.cli collect-draws && cd ../..
```

每场概率用对应联赛的
walk-forward 模型（拟合数据严格早于比赛日期；期次范围完全晚于集成参数的拟合区间，无泄漏），
选 9 场与组合优化与实盘同一套逻辑，按官方赛果结算、按官方单注奖金（税后）算 ROI。
2026-12-05 运行的结果（第 26077 ~ 26176 期，期次数据经 lottery_lab 本地库回放；策略预算按
2026-12-04 的真实期次回测上调：均衡 32 注/5 票、激进 256 注）：

| 策略 | 期数 | 9 场全中 | 全中率 | 平均注数 | 累计成本(元) | 累计税后奖金(元) | ROI |
|---|---:|---:|---:|---:|---:|---:|---:|
| 保守 | 55 | 3 | 5.5% | 8.0 | 880 | 1,818 | 107% |
| 均衡 | 55 | 8 | 14.5% | 31.1 | 3,416 | 20,088 | 488% |
| 激进 | 55 | 15 | 27.3% | 252.2 | 27,746 | 1,592,611 | 5,640% |

调参过程（2026-12-04 在真实期次回测上做的变体实验，前 60% 调参、后 40% 验证；数字随数据刷新会漂移，结论稳定）：

- **预算/覆盖是主要杠杆**：均衡 24→32 注（5 张票）后 9 场全中 5→8 次（验证集 2→4），
  期望命中率 6.6%→7.8%；激进 128→256 注后 10→14 次（验证集 5→7），期望 17.1%→24.0%，ROI 未恶化。
- **选择打分不是瓶颈**：把概率/风险项换成市场概率、给有赔率场次加成、提高风险权重等变体，
  入选 9 场首选命中率都在 58.5%~59.3% 之间（基线 59.1%），差别在噪声内——选择器保持原样。
- **EV 防冷规则保留**：关闭后激进 14 对 15 次、保守策略 ROI 明显变差（EV 调 λ 确实在帮保守
  策略避开冷门）；EV 判断继续只作为分歧标签与防冷提示。

- **覆盖范围：** 可回放 806 / 1400 场、55 / 100 期。欧冠、欧罗巴、欧国联、世界杯、各国杯赛等
  约占 42% 的场次没有历史数据源，无法回放；这些赛事密集的期次（多为国际比赛日与杯赛周）整期跳过。
  可回放的场次里，中文队名经内置别名表与"对阵配对"自动推断映射到 football-data 的写法
  （本次推断学习 80 个队名，学到的映射运行时预测也复用）；回放场次的官方赛果与历史数据赛果
  完全一致（0 处不符），映射质量有交叉验证。
- **ROI 不能当作盈利预期。** 55 期里只有 3~15 次全中，奖金又集中在个别冷门期（单注奖金
  数千元甚至更高），ROI 由一两期的结果主导，统计上毫无稳定性；全中率本身 95% 置信区间也在
  ±5 个百分点以上。它能回答的只是"按当前系统组票，在真实任九赛单上大概多久中一次"。
- **对照：** 同一批期次上不带 EV 规则（激进 14 对 15，2026-12-05）与自建模型份额 0
  （激进 10 对 14，2026-12-04 实验）的全中次数差别在噪声内；自建模型份额 0 时均衡与激进的
  全中次数都更少，份额下限在新预算下依然让 EV 判断有独立于赔率的信息。

学习到的参数写入 `config/model_weights.learned.yaml`，仅当它在留出集上不差于初始权重时才写入；
删除该文件即恢复初始权重（Elo 0.15 / Poisson 0.20 / Dixon-Coles 0.35 / 市场 0.30，线性池化）。
把 `ensemble.min_model_share` 设为 0，有赔率的比赛就完全按回测结果（只用市场赔率）。
完整结果（含校准分箱、EV 检验、真实期次回测的逐期明细）在 `data/history/backtest_summary.json`，
每次生成报告时也会摘要在报告的"模型说明与历史评估"里。

## 策略与多票组合

| 策略 | 默认注数上限 | 最多几张票 | 成本厌恶 λ | 特点 |
|---|---:|---:|---:|---|
| conservative | 8 注（16 元） | 3 | 0.30 | 明确场次为主，控制成本 |
| balanced | 32 注（64 元） | 5 | 0.25 | 兼顾概率与成本（2026-12 按真实期次回测从 24 注/4 票上调） |
| aggressive | 256 注（512 元） | 6 | 0.05 | 允许保留部分冷门，扩大覆盖（从 128 注上调；回测全中率 17.9% → 25.0%） |
| cold（博冷） | 128 注（256 元） | 6 | 0.05 | 3 场大热门热门照买、加包热门翻车的冷门，博热门翻车时的高奖金（见下文） |

在 `config/settings.yaml` 的 `strategy.presets` 中调整，或用 `--budget` 临时指定预算。

**多票组合**：一张复式票覆盖的是各场选项相乘的"矩形"，其中不少组合概率极低（例如所有双选场同时
打出次选）。同样的注数拆成几张互不重叠的复式票——主票覆盖各场首选附近的组合，副票只在最不确定的
一两场换成次选——全中概率更高。报告"推荐 9 场"下面的**购买清单**逐票列出 9 场选择、注数、金额和
全中概率，并给出"同样预算只买一张复式"的对照；每张票单独购买，任意一张 9 场全中即中奖。
把某个策略的 `max_tickets` 设为 1 即恢复为只出一张复式。

真实期次回测（最近 100 期官方赛单中可回放的 55 期，2026-12-05 运行，默认配置；9 场全中期数）：

| 策略 | 平均注数 | 多票方案 9 场全中 | 同样预算只买一张复式 |
|---|---:|---:|---:|
| conservative | 8 | 3 / 55（5.5%） | 2 / 55（3.6%） |
| balanced | 31（单张复式平均 24） | 8 / 55（14.5%） | 5 / 55（9.1%） |
| aggressive | 252（单张复式平均 216） | 15 / 55（27.3%） | 12 / 55（21.8%） |

同一批期次上还有两组对照（全中次数依次为 保守、均衡、激进）：

| 对照 | 多票方案 | 只买一张复式 |
|---|---|---|
| 默认配置，但不带 EV 规则 | 3 / 8 / 14 | 2 / 4 / 11 |
| 自建模型份额 0（纯回测结果，2026-12-04 实验） | 3 / 7 / 10 | 3 / 4 / 11 |

多票方案的全中次数不低于单张复式，三组配置之间的差别在噪声内（每档只有 2~12 次）。

这些是每期全中的概率，不是收益：大多数期不会中，命中热门结果时奖金也低；
真实期次的 ROI 由个别冷门期的大额奖金主导，不能当作盈利预期（见"回测结果"）。
多选提高覆盖率的同时成本同比例增加，并不代表提高最终收益。

### 博冷策略

任九奖金按奖池浮动：一期里大热门都打出时全中的人多，单注奖金只有几十到几百元；有大热门翻车时，
绝大多数彩票（它们都把这场当胆、单选热门）一起出局，单注奖金成倍放大。普通策略把覆盖花在"三项接近"
的比赛上，大热门往往单选当胆——热门一翻车就出局，恰好错过高奖金期。

博冷策略（`--strategy cold`，实现见 `ren9/cold.py`）博的是**热门的冷**：

- 在选出的 9 场里挑 3 场大热门作为"博冷场"，**热门照买，再加上热门翻车的那个冷门结果**（双选，
  每张票都包含）。热门打出时和普通方案一样可能全中；热门翻车、打出所包冷门时，别人出局、本方案仍可能全中。
- 其余 6 场在剩下的预算（128 ÷ 2³ = 16 注）内照常按命中概率覆盖，同样支持多票组合。
- 博冷场怎么挑：热门 = 市场去水概率最高的结果；结果价值 = 模型概率 × 市场概率^(−β)；
  所包冷门 = 模型概率 ≥ 15% 的非热门结果里价值最高的一个；博冷价值 = 冷门价值 ÷ 热门价值，取最高的 3 场。
  候选条件：热门的市场概率 ≥ 50%（确实是大众都选的大热门）；满足条件的不足 3 场时用其余比赛补足，
  并在报告里标明。
- 奖金弹性 β = 1.1 用官方真实奖金标定：log(单注奖金) 对当期 14 场 Σ−log(赛果的赛前市场概率)
  的回归斜率为 0.89~1.18（39 期，R² 0.69~0.85）——冷门越冷，奖金放大得越多。
- 报告的"推荐 9 场"表里博冷场标为"双选·博冷"，下面单列**博冷场**清单：热门、博的冷门（市场 / 模型概率）、
  博冷价值，以及"全中且至少一场热门翻车"的模型概率（高奖金期的命中概率）。

真实期次回测（2026-12-10 运行，第 26081 ~ 26180 期中可回放的 52 期；"靠热门翻车命中"指全中的那期
至少一场博冷场打出了所包的冷门）：

| 策略 | 9 场全中 | 其中靠热门翻车命中 | 模型估计全中率 | 平均注数 | 累计成本(元) | 累计税后奖金(元) | ROI |
|---|---:|---:|---:|---:|---:|---:|---:|
| 激进（同样 128 注） | 10 | 0 | 17.0% | 126 | 13,116 | 686,759 | 5,136% |
| 博冷（128 注） | 8 | 4 | 11.4% | 128 | 13,312 | 343,149 | 2,478% |
| 激进（默认 256 注） | 14 | 0 | 23.9% | 252 | 26,226 | 1,572,739 | 5,897% |

博冷靠热门翻车命中的 4 期：26091 期（1,626 元，主胜热门输球）、26110 期（414 元）、26136 期
（10,334 元，两场主胜热门都打平）、26144 期（1,214 元）。调参时比较过的变体（128 注）：

- **博冷场数**：1~2 场时全中 7 次，但没有一次是靠热门翻车命中的——多分给其余场次的覆盖只在
  热门打出的期次里中奖，和普通方案没区别；3 场 8 次、4 次靠热门翻车；4 场 4 次——默认 3 场。
- β = 1.6 为 9 次 / 5 次，但前 60% 调参段反而更差（3 对 5），属于噪声，保留标定值 1.1；
  热门门槛（0~0.6）、冷门概率下限（0~0.2）、成本厌恶 λ 的变体只差 ±1 次，取原则性默认值。

如实说明：博冷确实让方案在热门翻车的期次里也能命中（同样花费的激进策略在这些期次全部出局），
但全中次数比同样花费的激进少，52 期里的 ROI 也更低——激进的 ROI 由一期 31,729 元的奖金主导，
博冷的由 26136 期主导。**回测没有证明博冷比激进更赚钱**，它是一种不同的风险偏好：把覆盖从"三项接近"
的比赛挪到大热门的冷门上。博冷价值依赖模型概率，而回测没有证实模型比市场更会判断冷门（见上文 EV 检验）。

## 复盘与防泄漏

- 每次生成报告都会把当时的全部输入与输出存为快照（`data/predictions/<期>/snapshot_*.json`），
  并写入历史库（`data/history/ren9.db`）。
- 复盘只评估**销售截止前**生成的最后一次预测；截止后生成的预测带 `post_deadline` 标记，默认不参与。
- ROI 使用官方公布的该期任九单注奖金（超过 1 万元按 20% 扣税）和方案真实成本；
  官方未公布奖金时不计算。
- `python scripts/review_results.py --summary` 查看累计指标；已复盘比赛达到 50 场后可用
  `--optimize-weights` 用实盘记录重新拟合权重。

## 定时运行

Skill 本身不内置定时器，由 Agent 平台或系统调度（cron / 任务计划程序）执行，例如：
上午 `generate_report.py --date today`；销售截止前 `generate_report.py --date today --refresh`
（更新赔率与首发）；开奖后 `review_results.py`。

## 可选：MCP 模式

```bash
pip install mcp
python mcp_server.py      # stdio
```

工具：`get_ren9_schedule`、`get_match_data`、`get_odds`、`predict_match`、`analyze_risk`、
`select_nine_matches`、`optimize_bet`、`generate_report`、`review_predictions`。
MCP 不是必需依赖，CLI 提供同样的功能。

## 目录结构

```text
SKILL.md            主 Skill 入口与调度规则
skills/             8 个子 Skill（skills/<名称>.md）
scripts/            CLI 入口
ren9/               核心库：schedule / teamdata / odds / ev（期望值）/ predict / risk / selector /
                    optimizer / portfolio（多票组合）/ cold（博冷）/ report / review / backtest /
                    periods（任九真实期次回测）/ pipeline / store
providers/          数据源适配器：sporttery / espn / football_data / c500 / clubelo / understat
models/             elo / poisson / dixon_coles / ensemble / metrics
config/             settings / data_sources / model_weights / team_aliases
templates/          daily_report.md / match_report.md
data/               cache / history / predictions / results（运行时生成）；
                    vendor/lottery_lab/ 为 vendored 上游项目（gitignore，回测数据源，不随包发布）
tests/              离线测试（pytest）
install.py          通用安装器
package.py          打包为上传用的 zip（两级目录；核心清单与策略清单检查；回测学习到的参数随包发布）
mcp_server.py       可选 MCP Server
```

## 打包发布

```bash
python package.py --check      # 只检查并列出清单
python package.py              # 生成 dist/ren9-analyst.zip（SKILL.md 位于压缩包根部）
python package.py --wrap       # 压缩包内再套一层 ren9-analyst/ 目录
```

打包前会检查：核心文件齐全；`ren9/`、`models/`、`providers/`、`scripts/`、`skills/` 里的运行文件都已列进
核心清单；`config/settings.yaml` 的每个策略预设（保守 / 均衡 / 激进 / 博冷）都已接进流程、期次回测、
报告与命令行——任何一项不满足都停止打包，不生成残缺的包。`data/`、缓存、`prd.md` 与打包脚本自身不进包；
`config/model_weights.learned.yaml`（回测学习到的参数）存在时随包发布，安装后不用重新回测。

## 多 Agent 兼容性

设计上只要求 Agent 能读取 `SKILL.md`、执行 Python、读取 stdout 的 JSON，核心代码不 import
任何平台 SDK（有测试检查）。已在 Claude Code 环境中用真实数据跑通全流程；
OpenClaw、Hermes、Codex、Cursor、Gemini CLI 尚未逐一实机验证，实际兼容性取决于各 Agent
对开放 Skill 规范的支持情况。

## 上游项目与许可

PRD 列出的参考项目（football-lottery-advisor、JetQiao/football-prediction-skill、
machina-sports/sports-skills、SportteryAPI、saowes/football-prediction-skill）在本版本中
**没有复制任何代码，也不是运行依赖**；Elo、Poisson、Dixon-Coles、赔率计算与数据适配器均为
依据公开算法文献与公开接口的独立实现。如果以后要适配或引入其中的代码，需要先逐个核实其许可证。
例外：[lottery_lab](https://github.com/ahui-ABC/lottery_lab)（2026-12 起）作为**回测数据源**
vendored 于 `data/vendor/lottery_lab`（gitignore，打包时整目录跳过，不随 Skill 分发）——
未修改其代码，ren9 只读取它采集的 SQLite 库；上游尚无 LICENSE 文件，仅限本地使用。

本项目以 MIT 许可发布（见 [LICENSE](LICENSE)）。数据来自第三方公开接口，
使用时请遵守各数据源的服务条款并控制请求频率（默认带本地缓存）。
