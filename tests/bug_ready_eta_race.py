"""就绪跳 ETA 红测·丙：两路抢「提前就绪互斥」，无锁禁止双成。

就绪修锚：未到期标就绪必须拦截。本文件只核到期拦截证据。
双路压测走 duel_ready_skip_eta。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB = ROOT / "data" / "bug_ready_eta_race.db"
READY_GUARD = "timelock-ready:{qid}"
READY_GUARD_REASON = "提前就绪互斥"

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB
    if DB.exists():
        DB.unlink()
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, user, password):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _seed_overdue_queued():
    """直接落一条已过 ETA 的 queued 条目，排除到期闸干扰，只测互斥。"""
    now = time.time()
    tag = time.time_ns()
    with dbmod.connect() as conn:
        pid = conn.execute(
            "SELECT id FROM proposals WHERE status='passed' ORDER BY id LIMIT 1"
        ).fetchone()
        if pid is None:
            pid = conn.execute(
                "SELECT id FROM proposals WHERE status='queued' ORDER BY id LIMIT 1"
            ).fetchone()
        pid = pid["id"]
        conn.execute("UPDATE proposals SET status='queued' WHERE id=?", (pid,))
        qid = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at,note) "
            "VALUES(?,?,?,?,?,?,?)",
            (f"TL-RACE-{tag}", pid, 1, "queued", now - 60, now - 120, "race"),
        ).lastrowid
        conn.commit()
    return pid, qid


def duel_ready_skip_eta(client, headers_a, headers_b, qid):
    """双路同时抢 mark-ready；返回两路响应，供断言“至多一路成功”。"""
    barrier = threading.Barrier(2)
    out = {}

    def _fire(name, headers):
        barrier.wait()
        out[name] = client.post(f"/api/timelock/{qid}/mark-ready", headers=headers)

    threads = [
        threading.Thread(target=_fire, args=("a", headers_a)),
        threading.Thread(target=_fire, args=("b", headers_b)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


def test_ready_guard_blocks_second_path(client):
    ha = _auth(client, "admin", "admin123")
    hb = _auth(client, "delegate", "delegate123")
    _, qid = _seed_overdue_queued()
    key = READY_GUARD.format(qid=qid)

    # 外路先持「提前就绪互斥」
    r = client.post(
        "/api/locks/acquire",
        headers=hb,
        json={"resource_key": key, "reason": READY_GUARD_REASON},
    )
    assert r.status_code == 200, r.text

    r = client.post(f"/api/timelock/{qid}/mark-ready", headers=ha)
    assert r.status_code == 409, r.text
    assert READY_GUARD_REASON in r.text

    q = client.get(f"/api/timelock/{qid}", headers=ha).json()
    assert q["status"] == "queued", q
    client.post("/api/locks/release", headers=hb, json={"resource_key": key})


def test_duel_ready_skip_eta_at_most_one_success(client):
    ha = _auth(client, "admin", "admin123")
    hb = _auth(client, "delegate", "delegate123")
    _, qid = _seed_overdue_queued()

    out = duel_ready_skip_eta(client, ha, hb, qid)
    codes = {name: r.status_code for name, r in out.items()}
    successes = [name for name, r in out.items() if r.status_code == 200]
    assert len(successes) <= 1, codes
    assert not [name for name, r in out.items() if r.status_code >= 500], codes
    loser = [name for name, r in out.items() if name not in successes]
    for name in loser:
        assert out[name].status_code == 409, codes
        # 败方禁止成功句：不得出现“到期可执行”这类成功措辞
        assert "到期可执行" not in out[name].text, out[name].text

    q = client.get(f"/api/timelock/{qid}", headers=ha).json()
    assert q["status"] in ("queued", "ready")
    with dbmod.connect() as conn:
        ready_audits = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='timelock.ready' AND target=?",
            (q["code"],),
        ).fetchone()["c"]
    assert ready_audits == len(successes)
