"""数据库约束异常 -> 业务码 的全局翻译测试（team-lead 2026-11-18 要求）。

覆盖面：
1. 唯一键冲突（UNIQUE constraint / Duplicate entry）-> 409 + code=2002，中文提示；
2. 其他约束（NOT NULL / CHECK / FOREIGN KEY）-> 500 + code=4001，中文提示；
3. 任何情况下响应体都不得出现 SQL 原文 / 表名 / 列名（前端只能看到人话）。

为什么用 monkeypatch 而不是真造冲突：真实唯一键（users.username）在 service 层已被
预检掉，DB 层的 IntegrityError 属于"兜底分支"，只有注入异常才能覆盖到。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.main import _integrity_is_unique, app
from app.services import auth_service
from app.services.auth_service import create_user
from app.utils.responses import CODE_CONFLICT, CODE_INTERNAL

# 典型驱动措辞：SQLite / MySQL / PostgreSQL
_UNIQUE_MESSAGES = (
    "UNIQUE constraint failed: users.username",
    "(1062, \"Duplicate entry 'alice' for key 'users.username'\")",
    'duplicate key value violates unique constraint "users_username_key"',
)
_OTHER_MESSAGES = (
    "NOT NULL constraint failed: consumable.current_stock",
    "CHECK constraint failed: low_stock_threshold >= 0",
    "FOREIGN KEY constraint failed",
)


def _integrity_error(message: str) -> IntegrityError:
    """构造一个带原始驱动报错的 IntegrityError（statement/params 给空壳即可）。"""
    return IntegrityError("INSERT INTO users (username) VALUES (?)", ("alice",), Exception(message))


@pytest.fixture
def client(db):
    """已登录 admin 的 TestClient；已注册的全局异常处理器才会被走到。"""
    create_user(db, "admin", "admin123", "admin")
    # raise_server_exceptions=False：断言的是"响应体"，不是"异常是否逃逸"
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        assert resp.json()["code"] == 0
        yield c


# ---------------- 单元层：判定函数 ----------------

@pytest.mark.parametrize("message", _UNIQUE_MESSAGES)
def test_looks_like_unique_conflict(message):
    """三种驱动的唯一键措辞都要被识别为 2002。"""
    assert _integrity_is_unique(_integrity_error(message)) is True


@pytest.mark.parametrize("message", _OTHER_MESSAGES)
def test_looks_like_other_constraint(message):
    """NOT NULL / CHECK / FK 都不许被误判成唯一键冲突。"""
    assert _integrity_is_unique(_integrity_error(message)) is False


# ---------------- API 层：全局翻译 ----------------

def test_api_unique_conflict_maps_2002(client, monkeypatch):
    """唯一键冲突 -> HTTP 409 / code 2002，并且不回显 SQL。"""
    def _boom(*args, **kwargs):
        raise _integrity_error("UNIQUE constraint failed: users.username")

    monkeypatch.setattr(auth_service, "create_user", _boom)
    r = client.post("/api/users", json={"username": "alice", "password": "alice123"})
    body = r.json()

    assert r.status_code == 409
    assert body["code"] == CODE_CONFLICT == 2002
    assert "已存在" in body["message"]
    text = r.text.lower()
    for leaked in ("unique constraint", "insert into", "users.username", "sqlalchemy", "traceback"):
        assert leaked not in text, f"响应体泄漏了 {leaked}"


def test_api_other_constraint_maps_4001(client, monkeypatch):
    """NOT NULL 等其它约束 -> HTTP 500 / code 4001，提示"检查表单"而非 SQL 报错。"""
    def _boom(*args, **kwargs):
        raise _integrity_error("NOT NULL constraint failed: consumable.current_stock")

    monkeypatch.setattr(auth_service, "create_user", _boom)
    r = client.post("/api/users", json={"username": "bob", "password": "bob12345"})
    body = r.json()

    assert r.status_code == 500
    assert body["code"] == CODE_INTERNAL == 4001
    assert "数据保存失败" in body["message"]
    text = r.text.lower()
    for leaked in ("not null constraint", "current_stock", "insert into", "traceback"):
        assert leaked not in text, f"响应体泄漏了 {leaked}"


def test_api_integrity_error_does_not_break_next_request(client, monkeypatch):
    """异常被翻译后连接不脏：紧接着的正常请求仍返回 code=0。"""
    def _boom(*args, **kwargs):
        raise _integrity_error("NOT NULL constraint failed: consumable.current_stock")

    monkeypatch.setattr(auth_service, "create_user", _boom)
    assert client.post("/api/users", json={"username": "bob", "password": "bob12345"}).json()["code"] == 4001

    monkeypatch.undo()
    ok = client.post("/api/users", json={"username": "bob", "password": "bob12345"})
    assert ok.status_code == 200 and ok.json()["code"] == 0
