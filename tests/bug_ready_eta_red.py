"""就绪跳 ETA 红测·甲：未到期 mark-ready 必须整笔拒写，时锁正式仍为 queued。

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

DB = ROOT / "data" / "bug_ready_eta_red.db"

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB
    if DB.exists():
        DB.unlink()
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, user="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _passed_proposal(client, h):
    """建提案后落为 passed，供入队使用（入队需要 passed 提案）。"""
    code = f"PROP-ETA-R-{time.time_ns()}"
    r = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": code,
            "council_id": 1,
            "title": "ETA 红测甲",
            "body": "未到期不得标就绪",
            "calldata_digest": f"cd-{code}",
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    with dbmod.connect() as conn:
        conn.execute("UPDATE proposals SET status='passed' WHERE id=?", (pid,))
        conn.commit()
    return pid


def _enqueue_future(client, h, pid):
    """入队得到未到期条目；ETA 必须明显在未来。"""
    code = f"TL-ETA-R-{time.time_ns()}"
    r = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": code, "proposal_id": pid, "note": "red"},
    )
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["status"] == "queued"
    assert q["eta_at"] > time.time(), q
    return q


def test_mark_ready_before_eta_is_rejected(client):
    h = _auth(client)
    pid = _passed_proposal(client, h)
    q = _enqueue_future(client, h, pid)

    before = client.get(f"/api/timelock/{q['id']}", headers=h).json()
    assert before["status"] == "queued"
    assert before["eta_at"] > time.time()

    r = client.post(f"/api/timelock/{q['id']}/mark-ready", headers=h)
    assert r.status_code == 409, r.text
    assert "未到期" in r.text

    after = client.get(f"/api/timelock/{q['id']}", headers=h).json()
    assert after["status"] == "queued", after
    assert after["eta_at"] == before["eta_at"]
    prop = client.get(f"/api/proposals/{pid}", headers=h).json()
    assert prop["status"] == "queued"

    with dbmod.connect() as conn:
        hit = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='timelock.ready' AND target=?",
            (q["code"],),
        ).fetchone()["c"]
    assert hit == 0
