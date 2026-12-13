#!/usr/bin/env python
"""把 Skill 打包成上传用的 zip：只包含 根目录/二级目录/文件 两级结构。

运行时数据（data/）、缓存、虚拟环境、备份/临时文件等不进包；data/ 会在首次运行时自动创建。
发布包包含按策略分别选场的回测实现，以及暴冷预警与博冷联动说明。
打包前会检查 REQUIRED 里的核心文件是否齐全，缺任何一个都直接报错，不生成残缺的包；
ren9 / models / providers / scripts / skills 里的运行文件也必须列进 REQUIRED（新增模块或脚本后
同样会提示补全），清单不会悄悄失去保护。
还会检查策略清单一致性：config/settings.yaml 的每个策略预设（保守 / 均衡 / 激进 / 暴冷预警博冷）都必须
接进流程、期次回测、报告与命令行（strategy_problems），新增策略漏接任何一处都停止打包。
回测学习到的参数（config/model_weights.learned.yaml）存在时会随包发布，安装后不用重新回测；
不存在时只给出提示——那样安装后用的是初始权重，需要先运行 scripts/backtest.py。

示例：
    python package.py                    # 生成 dist/ren9-analyst.zip（SKILL.md 位于压缩包根部）
    python package.py --wrap             # 压缩包内再套一层 ren9-analyst/ 目录
    python package.py --check            # 只检查并列出清单，不生成文件
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "ren9-analyst"
SKIP_DIRS = {"data", "dist", ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".idea", ".vscode", ".claude", ".zcode"}
SKIP_FILES = {"prd.md", ".gitignore", "package.py"}      # 打包脚本自身不属于 Skill 运行内容
SKIP_SUFFIX = {".pyc", ".pyo", ".zip", ".sqlite", ".db",
               ".backup", ".bak", ".orig", ".rej", ".tmp", ".swp", ".log"}      # 备份 / 临时文件
# 缺了就跑不起来的核心文件：入口、配置、模板，以及流水线各阶段的模块
REQUIRED = (
    "SKILL.md", "README.md", "LICENSE", "requirements.txt", "install.py", "mcp_server.py",
    "config/settings.yaml", "config/model_weights.yaml", "config/data_sources.yaml", "config/team_aliases.yaml",
    "templates/daily_report.md", "templates/match_report.md",
    "ren9/__init__.py", "ren9/common.py", "ren9/store.py", "ren9/teams.py", "ren9/history.py",
    "ren9/pipeline.py", "ren9/schedule.py", "ren9/teamdata.py", "ren9/odds.py", "ren9/ev.py", "ren9/form.py",
    "ren9/lineup.py", "ren9/predict.py", "ren9/risk.py", "ren9/selector.py", "ren9/optimizer.py",
    "ren9/portfolio.py", "ren9/cold.py", "ren9/report.py", "ren9/backtest.py", "ren9/periods.py", "ren9/review.py",
    "providers/__init__.py", "providers/base.py", "providers/espn.py", "providers/sporttery.py",
    "providers/football_data.py", "providers/c500.py", "providers/clubelo.py", "providers/understat.py",
    "providers/lottery_lab.py",
    "models/__init__.py", "models/elo.py", "models/poisson.py", "models/dixon_coles.py",
    "models/ensemble.py", "models/metrics.py",
    "scripts/_cli.py",
    "scripts/fetch_schedule.py", "scripts/fetch_team_data.py", "scripts/fetch_odds.py",
    "scripts/calculate_probability.py", "scripts/calculate_elo.py", "scripts/calculate_risk.py",
    "scripts/dixon_coles.py", "scripts/select_matches.py", "scripts/optimize_bet.py",
    "scripts/generate_report.py", "scripts/review_results.py", "scripts/backtest.py", "scripts/check_sources.py",
    "skills/ren9-schedule.md", "skills/football-data.md", "skills/football-odds.md",
    "skills/football-prediction.md", "skills/football-risk.md", "skills/ren9-selector.md",
    "skills/ren9-optimizer.md", "skills/ren9-review.md",
)
LEARNED = "config/model_weights.learned.yaml"      # 回测学习到的集成参数：有则随包发布
CORE_DIRS = {"ren9": ".py", "models": ".py", "providers": ".py", "scripts": ".py", "skills": ".md"}   # 目录 → 必须列入 REQUIRED 的文件类型
MAX_DEPTH = 1          # 相对路径里最多一个 "/"：根目录/二级目录/文件


def collect() -> list[str]:
    """返回要打包的相对路径（POSIX 写法）。出现超过两级的文件时报错，而不是悄悄丢掉。"""
    files, too_deep = [], []
    for p in sorted(ROOT.rglob("*")):
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]) or (p.is_dir() and p.name in SKIP_DIRS):
            continue
        if not p.is_file() or p.name in SKIP_FILES or p.suffix in SKIP_SUFFIX or p.name.endswith("~"):
            continue
        posix = rel.as_posix()
        (too_deep if posix.count("/") > MAX_DEPTH else files).append(posix)
    if too_deep:
        raise SystemExit("以下文件超过两级目录，请先移到二级目录内：\n  " + "\n  ".join(too_deep))
    absent = [f for f in REQUIRED if f not in files]
    if absent:
        raise SystemExit("缺少核心文件，停止打包：\n  " + "\n  ".join(absent))
    unlisted = sorted(f for f in files if f.count("/") == 1 and f not in REQUIRED
                      and f.endswith(CORE_DIRS.get(f.split("/")[0], "\0")))
    if unlisted:
        raise SystemExit("以下运行文件还没有列进核心清单 REQUIRED，请先补全再打包：\n  " + "\n  ".join(unlisted))
    return files


def strategy_problems() -> list[str]:
    """策略清单一致性：config/settings.yaml 的每个策略预设都必须接进流程、期次回测、报告与命令行，
    否则发布出去的包里用户选不到这个策略、回测不统计它、报告显示英文名。返回不一致之处（空 = 一致）。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import yaml

    from ren9 import periods, pipeline, report

    cfg = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    presets = set(cfg["strategy"]["presets"])
    cli = (ROOT / "scripts" / "_cli.py").read_text(encoding="utf-8")
    m = re.search(r'"--strategy",\s*choices=\[([^\]]*)\]', cli)
    places = {
        "ren9/pipeline.py STRATEGIES": set(pipeline.STRATEGIES),
        "ren9/periods.py STRATEGIES": set(periods.STRATEGIES),
        "ren9/report.py STRATEGY_ZH": set(report.STRATEGY_ZH),
        "scripts/_cli.py --strategy choices": set(re.findall(r'"(\w+)"', m.group(1))) if m else set(),
    }
    out = []
    for where, have in places.items():
        if have != presets:
            out.append(f"{where}：缺少 {sorted(presets - have) or '—'}，多出 {sorted(have - presets) or '—'}")
    if cfg["strategy"].get("default") not in presets:
        out.append(f"strategy.default = {cfg['strategy'].get('default')} 不是已有的策略预设")
    return out


def _strategy_names() -> dict:
    from ren9.report import STRATEGY_ZH

    return dict(STRATEGY_ZH)


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="打包 Ren9 Analyst Skill（两级目录）")
    ap.add_argument("--wrap", action="store_true", help=f"压缩包内再套一层 {NAME}/ 目录")
    ap.add_argument("--check", action="store_true", help="只检查，不生成 zip")
    ap.add_argument("--out", default=str(ROOT / "dist" / f"{NAME}.zip"))
    args = ap.parse_args()
    files = collect()
    bad = strategy_problems()
    if bad:
        raise SystemExit("策略清单不一致，停止打包（新增策略后要同时接进这些地方）：\n  " + "\n  ".join(bad))
    dirs = sorted({f.split("/")[0] for f in files if "/" in f})
    print("发布版本：2026-12-13（联合选场与成本扫描）")
    print(f"{len(files)} 个文件，二级目录：{', '.join(dirs)}")
    print("策略：" + " / ".join(f"{k}（{v}）" for k, v in _strategy_names().items()))
    if LEARNED in files:
        print(f"包含回测学习到的集成参数：{LEARNED}")
    else:
        print(f"提示：没有 {LEARNED}，安装后将使用初始权重；建议先运行 python scripts/backtest.py 再打包")
    if args.check:
        print("\n".join(files))
        return
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(ROOT / f, f"{NAME}/{f}" if args.wrap else f)
    print(f"已生成：{out}（{out.stat().st_size / 1024:.0f} KB）")


if __name__ == "__main__":
    main()
