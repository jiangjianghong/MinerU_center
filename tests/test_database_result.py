# tests/test_database_result.py
import pytest
from app.services import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))


async def test_update_and_get_task_result(temp_db):
    await database.init_database()
    await database.save_task(task_id="t1", status="pending", priority=5,
                             payload={"file_name": "a.pdf"}, file_name="a.pdf",
                             created_at="2026-10-10T00:00:00+00:00")
    await database.update_task_status(
        "t1", "completed",
        result={"backend": "vlm-engine", "version": "3.4.5",
                "results": {"a": {"md_content": "# x"}}},
    )
    row = await database.get_task("t1")
    assert row["status"] == "completed"
    assert row["result"]["results"]["a"]["md_content"] == "# x"


async def test_get_task_missing_returns_none(temp_db):
    await database.init_database()
    assert await database.get_task("nope") is None
