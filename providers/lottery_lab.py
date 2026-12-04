"""lottery_lab 本地 SQLite 库 —— 任九回测的数据源。

lottery_lab（https://github.com/ahui-ABC/lottery_lab，vendored 于 data/vendor/lottery_lab）
用同一批体彩官方接口把每期 14 场对阵、赛果与任九奖金回填到它的库
（periods / period_matches / draw_results 三张表）。这里只读访问该库，把每期
转换为与 sporttery.parse_ren9_draw 相同的结构；回测路径（ren9/periods.fetch）
优先取这里，库缺失/为空时由调用方回退体彩官方接口。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from providers.base import ProviderError
from ren9.common import ROOT, data_sources, now_iso

SOURCE_NAME = "lottery_lab-本地库"
DEFAULT_DB = "data/vendor/lottery_lab/data/football.db"
VALID_RESULTS = {"3", "1", "0", "*"}          # * = 推迟未补赛，任意选项算中（合法赛果）


def db_path() -> Path:
    """库文件路径：环境变量 REN9_LOTTERY_LAB_DB 优先，其次 config/data_sources.yaml。"""
    env = os.environ.get("REN9_LOTTERY_LAB_DB")
    if env:
        return Path(env).expanduser()
    cfg = (data_sources().get("sources") or {}).get("lottery_lab") or {}
    raw = cfg.get("db") or DEFAULT_DB
    path = Path(raw).expanduser()
    return path if path.is_absolute() else ROOT / path


def _connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise ProviderError(f"lottery_lab 库不存在：{path}（先在 data/vendor/lottery_lab 运行 "
                            f"`PYTHONPATH=src .venv/bin/python -m lottery_lab.cli collect-draws` 回填）")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error as exc:
        raise ProviderError(f"lottery_lab 库打不开：{path}（{exc}）") from exc


def status() -> dict:
    """库概况（check_sources 用）：期数、最新期号与开奖日期。"""
    path = db_path()
    conn = _connect(path)
    try:
        n = conn.execute("SELECT COUNT(*) FROM periods").fetchone()[0]
        latest = conn.execute(
            "SELECT period_no, draw_date FROM periods ORDER BY CAST(period_no AS INTEGER) DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error as exc:
        raise ProviderError(f"lottery_lab 库查询失败：{path}（{exc}）") from exc
    finally:
        conn.close()
    return {"path": str(path), "periods": n,
            "latest_period": latest["period_no"] if latest else None,
            "latest_draw_date": latest["draw_date"] if latest else None}


def _prizes(prizes_json: str | None) -> dict[str, dict]:
    """draw_results.prizes_json（{"first","second","r9"}）→ parse_ren9_draw 的 prizes 结构。

    只有 r9 有回测用途（任九单注奖金，税前）；lottery_lab 不存中奖注数（winners 置 None）。
    """
    out: dict[str, dict] = {}
    if not prizes_json:
        return out
    try:
        raw = json.loads(prizes_json)
    except ValueError:
        return out
    for key, level in (("first", "一等奖"), ("second", "二等奖"), ("r9", "任选9场")):
        amount = raw.get(key)
        if amount is not None:
            out[level] = {"amount": float(amount), "winners": None}
    return out


def fetch_ren9_history(count: int = 100, refresh: bool = False) -> list[dict]:
    """最近 count 期已完整开奖的期次（结构同 sporttery.parse_ren9_draw），按期号升序。

    refresh 无实际作用（本地库每次都直接读），保留参数与官方接口路径签名一致。
    """
    if count <= 0:
        return []
    path = db_path()
    conn = _connect(path)
    try:
        rows = conn.execute(
            "SELECT p.period_no, p.draw_date, d.results_json, d.prizes_json,"
            " pm.seq, pm.home_name_cn, pm.away_name_cn, pm.league_cn, pm.match_time"
            " FROM periods p"
            " JOIN draw_results d ON d.period_id = p.id"
            " JOIN period_matches pm ON pm.period_id = p.id"
            " ORDER BY CAST(p.period_no AS INTEGER), pm.seq"
        ).fetchall()
    except sqlite3.Error as exc:
        raise ProviderError(f"lottery_lab 库查询失败：{path}（{exc}）") from exc
    finally:
        conn.close()

    src = {"name": SOURCE_NAME, "url": str(path), "fetched_at": now_iso(),
           "from_cache": False, "stale": False}
    by_period: dict[str, dict] = {}
    for row in rows:
        d = by_period.setdefault(row["period_no"], {
            "period": row["period_no"], "draw_date": row["draw_date"], "matches": [],
            "results_json": row["results_json"], "prizes_json": row["prizes_json"],
        })
        d["matches"].append(row)
    if not by_period:
        raise ProviderError(f"lottery_lab 库为空：{path}")

    draws: list[dict] = []
    for period, d in sorted(by_period.items(), key=lambda kv: int(kv[0])):
        tokens = [t.strip() for t in (d["results_json"] or "").split(",") if t.strip()]
        results = []
        for m in d["matches"]:
            seq = int(m["seq"])
            results.append({
                "seq": seq,
                "home_team": (m["home_name_cn"] or "").strip(),
                "away_team": (m["away_name_cn"] or "").strip(),
                "competition": (m["league_cn"] or "").strip() or None,
                "date": (m["match_time"] or "")[:10] or None,      # 官方 startTime（北京时间）
                "result": tokens[seq - 1] if 0 < seq <= len(tokens) else None,
                "score": None, "half_score": None,                  # lottery_lab 不存比分
            })
        prizes = _prizes(d["prizes_json"])
        draws.append({
            "period": period,
            "draw_date": d["draw_date"],
            "draw_result": " ".join(tokens) or None,
            "results": results,
            "ren9_prize": prizes.get("任选9场"),
            "ren9_sales": None,                                    # lottery_lab 不存销售额
            "prizes": prizes,
            "complete": len(results) == 14 and len(tokens) == 14
            and all(r["result"] in VALID_RESULTS for r in results),
            "source": [src],
        })
    complete = [d for d in draws if d["complete"] and d["period"]]
    return complete[-count:]
