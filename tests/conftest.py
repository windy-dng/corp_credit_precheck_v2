import os
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# 隔离运行期目录与真实 .env：避免单测误用本地 API Key 触发外网请求
os.environ.setdefault("PRECHECK_RUNTIME_DIR", tempfile.mkdtemp(prefix="precheck_test_"))
os.environ["LLM_MODE"] = "off"
os.environ["LLM_API_KEY"] = ""

AS_OF = date(2026, 11, 3)


@pytest.fixture
def svc(tmp_path):
    from src.db.database import Database
    from src.workflow.service import PrecheckService

    return PrecheckService(Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF)


@pytest.fixture
def client(svc):
    from fastapi.testclient import TestClient
    from src.api.main import create_app

    return TestClient(create_app(svc))


def login_headers(client, username: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def H(client):          # 客户经理 李
    return login_headers(client, "user:officer_li", "officer123")


@pytest.fixture
def OFF(H):
    return H


@pytest.fixture
def W(client):          # 客户经理 王（用于水平越权测试）
    return login_headers(client, "user:officer_wang", "officer123")


@pytest.fixture
def A(client):          # 审批岗 赵
    return login_headers(client, "user:approver_zhao", "approver123")


@pytest.fixture
def APP(A):
    return A
