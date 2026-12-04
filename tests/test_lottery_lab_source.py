"""lottery_lab 本地库数据源：输出结构与官方接口一致、回测取数优先走库、库不可用时回退官方接口。"""
from __future__ import annotations

import json
import sqlite3

import pytest

from providers import lottery_lab
from providers.base import ProviderError

# lottery_lab 库（data/vendor/lottery_lab）中与回测取数相关的三张表的最小建表语句
SCHEMA = """
CREATE TABLE periods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_no TEXT NOT NULL UNIQUE,
  draw_date TEXT, sale_end TEXT, status TEXT);
CREATE TABLE period_matches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id INTEGER NOT NULL REFERENCES periods(id),
  seq INTEGER NOT NULL,
  home_name_cn TEXT NOT NULL, away_name_cn TEXT NOT NULL,
  match_time TEXT, match_id INTEGER, odds_json TEXT, league_cn TEXT,
  UNIQUE(period_id, seq));
CREATE TABLE draw_results (
  period_id INTEGER PRIMARY KEY REFERENCES periods(id),
  results_json TEXT NOT NULL, prizes_json TEXT);
"""

TOKENS_OK = "3,1,3,3,3,1,3,1,0,1,0,3,3,3"


def seed_db(path) -> None:                        # noqa: ANN001 - pytest tmp_path Path
    """三期的本地库：26198 只有 13 个赛果 token（不完整，应被过滤）、26199/26200 完整。"""
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    for period_no, draw_date, tokens, prizes in (
        ("26198", "2026-11-16", "3,1,3,3,3,1,3,1,0,1,0,3,3", '{"first": 100.0, "r9": 88.0}'),
        ("26199", "2026-11-23", TOKENS_OK, '{"first": 200.0, "r9": 150.0}'),
        ("26200", "2026-11-30", "1,0,3,1,3,0,1,3,1,0,3,1,0,3",
         '{"first": 300.0, "second": 40.0, "r9": 368.0}'),
    ):
        cur = conn.execute(
            "INSERT INTO periods(period_no, draw_date, status) VALUES (?,?,'historical')",
            (period_no, draw_date))
        for seq in range(1, 15):
            conn.execute(
                "INSERT INTO period_matches(period_id, seq, home_name_cn, away_name_cn,"
                " match_time, league_cn) VALUES (?,?,?,?,?,?)",
                (cur.lastrowid, seq, f"主{seq}", f"客{seq}", f"{draw_date} 20:00:00", "英超"))
        conn.execute(
            "INSERT INTO draw_results(period_id, results_json, prizes_json) VALUES (?,?,?)",
            (cur.lastrowid, tokens, prizes))
    conn.commit()
    conn.close()


def official_item(period: str, tokens: list[str]) -> dict:
    """构造 getHistoryPageListV1 的单期返回（字段同官方接口）。"""
    return {
        "lotteryDrawNum": period, "lotteryDrawTime": "2026-11-23",
        "lotteryDrawResult": " ".join(tokens),
        "matchList": [{"matchNum": seq, "masterTeamAllName": f"甲{seq}", "guestTeamAllName": f"乙{seq}",
                       "matchName": "英超", "startTime": "2026-11-20 20:00:00",
                       "result": tokens[seq - 1], "czScore": None, "czHalfScore": None}
                      for seq in range(1, 15)],
        "prizeLevelListRj": [{"prizeLevel": "任选9场", "stakeAmount": "1,234", "stakeCount": "12"}],
    }


def test_provider_returns_official_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("REN9_LOTTERY_LAB_DB", str(tmp_path / "football.db"))
    seed_db(tmp_path / "football.db")
    draws = lottery_lab.fetch_ren9_history(10)
    assert [d["period"] for d in draws] == ["26199", "26200"]       # 不完整期被过滤、按期号升序
    last = draws[-1]
    assert sorted(last) == sorted(["period", "draw_date", "draw_result", "results", "ren9_prize",
                                   "ren9_sales", "prizes", "complete", "source"])
    assert last["complete"] and last["draw_date"] == "2026-11-30"
    assert last["ren9_prize"] == {"amount": 368.0, "winners": None}
    assert last["prizes"]["二等奖"] == {"amount": 40.0, "winners": None}
    assert [m["seq"] for m in last["results"]] == list(range(1, 15))
    assert last["results"][3]["result"] == "1"                      # token 与场次对齐
    assert last["results"][3]["date"] == "2026-11-30"
    assert last["source"][0]["name"] == lottery_lab.SOURCE_NAME
    assert [d["period"] for d in lottery_lab.fetch_ren9_history(1)] == ["26200"]   # 取最近 count 期
    st = lottery_lab.status()
    assert st["periods"] == 3 and st["latest_period"] == "26200"


def test_missing_db_raises_provider_error(tmp_path, monkeypatch):
    monkeypatch.setenv("REN9_LOTTERY_LAB_DB", str(tmp_path / "nope.db"))
    with pytest.raises(ProviderError):
        lottery_lab.fetch_ren9_history(10)
    with pytest.raises(ProviderError):
        lottery_lab.status()


def test_period_fetch_prefers_local_db(tmp_path, monkeypatch):
    monkeypatch.setenv("REN9_LOTTERY_LAB_DB", str(tmp_path / "football.db"))
    seed_db(tmp_path / "football.db")
    from ren9 import periods
    draws = periods.fetch(2)          # 测试环境断网：能返回即说明走了本地库
    assert [d["period"] for d in draws] == ["26199", "26200"]
    assert draws[0]["source"][0]["name"] == lottery_lab.SOURCE_NAME


def test_period_fetch_falls_back_to_official_when_db_short(tmp_path, monkeypatch, fake_http):
    monkeypatch.setenv("REN9_LOTTERY_LAB_DB", str(tmp_path / "football.db"))
    seed_db(tmp_path / "football.db")
    items = [official_item(p, TOKENS_OK.split(",")) for p in ("26164", "26165", "26166", "26167", "26168")]
    payload = {"success": True, "value": {"list": items, "pages": 1}}
    fake_http({"getHistoryPageListV1": json.dumps(payload)})
    from ren9 import periods
    draws = periods.fetch(5)          # 库只有 2 期 < 5 → 回退官方接口
    assert [d["period"] for d in draws] == ["26164", "26165", "26166", "26167", "26168"]
    assert all(d["source"][0]["name"].startswith("中国体彩网") for d in draws)
    assert draws[-1]["ren9_prize"] == {"amount": 1234.0, "winners": 12.0}


def test_period_fetch_uses_db_when_official_down(tmp_path, monkeypatch):
    monkeypatch.setenv("REN9_LOTTERY_LAB_DB", str(tmp_path / "football.db"))
    seed_db(tmp_path / "football.db")
    from ren9 import periods
    draws = periods.fetch(5)          # 库期数不足且官方接口离线 → 用库里已有的期次
    assert [d["period"] for d in draws] == ["26199", "26200"]
