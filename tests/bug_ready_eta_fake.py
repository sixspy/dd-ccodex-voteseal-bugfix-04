"""就绪跳 ETA 红测·乙：提前 ready 不得被当成可执行，执行页禁止假绿。

就绪修锚：未到期标就绪必须拦截。本文件只核到期拦截证据。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB = ROOT / "data" / "bug_ready_eta_fake.db"

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB
    if DB.exists():
        DB.unlink()
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _seed_early_ready(h):
    """构造“正式已 ready、但 ETA 未到”的遗留条目，并把 l1 空桩闸打开。"""
    now = time.time()
    tag = time.time_ns()
    with dbmod.connect() as conn:
        pid = conn.execute(
            "SELECT id FROM proposals WHERE status='passed' ORDER BY id LIMIT 1"
        ).fetchone()["id"]
        conn.execute("UPDATE proposals SET status='queued' WHERE id=?", (pid,))
        qid = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at,note) "
            "VALUES(?,?,?,?,?,?,?)",
            (f"TL-EARLY-{tag}", pid, 1, "ready", now + 3600, now, "提前 ready"),
        ).lastrowid
        if not conn.execute(
            "SELECT 1 FROM audit_logs WHERE action='stub.l1_ready' LIMIT 1"
        ).fetchone():
            conn.execute(
                "INSERT INTO audit_logs(code,actor,action,target,detail,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"AUD-L1-{tag}", "admin", "stub.l1_ready", "l1_rpc", "测试闸", now),
            )
        conn.commit()
    return pid, qid, now + 3600


def test_execute_early_ready_is_rejected(client):
    h = _auth(client)
    pid, qid, eta = _seed_early_ready(h)

    q = client.get(f"/api/timelock/{qid}", headers=h).json()
    assert q["status"] == "ready"
    assert q["eta_at"] > time.time()

    r = client.post(
        "/api/execute",
        headers=h,
        json={"code": f"RX-EARLY-{time.time_ns()}", "queue_id": qid, "note": "fake green"},
    )
    assert r.status_code == 409, r.text
    assert "未到期" in r.text

    after = client.get(f"/api/timelock/{qid}", headers=h).json()
    assert after["status"] == "ready"
    prop = client.get(f"/api/proposals/{pid}", headers=h).json()
    assert prop["status"] == "queued"
    receipts = client.get("/api/execute/receipts", headers=h).json()
    assert not [r for r in receipts if r["proposal_id"] == pid and r["status"] == "official"]
