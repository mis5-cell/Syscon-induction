import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
import app as appmod  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HR_PASSWORD", "hr-secret")
    a = appmod.create_app("sqlite:///" + str(tmp_path / "t.db"))
    return a.test_client()


def reg(c, code="E101", name="Asha Patil", pin="1234"):
    return c.post("/api/register", json={"name": name, "code": code, "pin": pin})


def test_pages_serve(client):
    assert client.get("/").status_code == 200
    assert client.get("/hr").status_code == 200
    assert client.get("/healthz").data == b"ok"


def test_register_progress_and_resume(client):
    r = reg(client)
    assert r.status_code == 200
    tok = r.json["token"]
    p = client.post("/api/progress", json={"token": tok, "modules": [1, 2, 3, 3, 99, "x", True, 0]})
    assert sorted(p.json["done"], key=int) == ["1", "2", "3"]
    # another device resumes with the PIN and sees the same progress
    r2 = client.post("/api/resume", json={"code": "e101", "pin": "1234"})
    assert r2.status_code == 200 and sorted(r2.json["done"]) == ["1", "2", "3"]


def test_duplicate_code_and_bad_input(client):
    assert reg(client).status_code == 200
    assert reg(client, name="Someone Else", pin="9999").status_code == 409
    assert reg(client, code="E2", pin="12").status_code == 400
    assert reg(client, code="E3", name="  ").status_code == 400


def test_wrong_pin_locks_then_rejects(client):
    reg(client)
    for _ in range(appmod.MAX_TRIES):
        assert client.post("/api/resume", json={"code": "E101", "pin": "0000"}).status_code == 401
    assert client.post("/api/resume", json={"code": "E101", "pin": "1234"}).status_code == 429


def test_progress_needs_valid_token_and_old_token_dies_on_resume(client):
    tok = reg(client).json["token"]
    assert client.post("/api/progress", json={"token": "E101.bad", "modules": [1]}).status_code == 401
    assert client.post("/api/progress", json={"modules": [1]}).status_code == 401
    # a second joiner's token cannot write to the first joiner
    tok2 = reg(client, code="E102", name="B").json["token"]
    client.post("/api/progress", json={"token": tok2, "modules": [5]})
    r = client.get("/api/hr/rows")
    assert r.status_code == 401
    client.post("/api/resume", json={"code": "E101", "pin": "1234"})  # issues a new token
    assert client.post("/api/progress", json={"token": tok, "modules": [1]}).status_code == 401


def test_completion_time_set_at_21(client):
    tok = reg(client).json["token"]
    p = client.post("/api/progress", json={"token": tok, "modules": list(range(1, 22))})
    assert p.json["completedAt"]


def test_hr_requires_password_and_lists(client):
    tok = reg(client, name="=cmd|evil").json["token"]
    client.post("/api/progress", json={"token": tok, "modules": [1, 2]})
    assert client.get("/api/hr/rows").status_code == 401
    assert client.get("/hr/export.csv").status_code == 401
    assert client.post("/hr/login", json={"password": "nope"}).status_code == 401
    assert client.post("/hr/login", json={"password": "hr-secret"}).status_code == 200
    rows = client.get("/api/hr/rows").json
    assert rows["total"] == 21 and rows["rows"][0]["count"] == 2
    csv = client.get("/hr/export.csv").data.decode()
    assert "'=cmd|evil" in csv and "E101" in csv
    client.post("/hr/logout")
    assert client.get("/api/hr/rows").status_code == 401


def test_hr_disabled_without_password(tmp_path, monkeypatch):
    monkeypatch.delenv("HR_PASSWORD", raising=False)
    c = appmod.create_app("sqlite:///" + str(tmp_path / "n.db")).test_client()
    assert c.post("/hr/login", json={"password": ""}).status_code == 503
