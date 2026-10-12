# tests/test_envelope.py
from app.models.task import Task, TaskStatus
from app.utils.envelope import build_envelope, envelope_status


def test_envelope_status_mapping():
    assert envelope_status(TaskStatus.COMPLETED) == "completed"
    assert envelope_status(TaskStatus.PENDING) == "pending"
    assert envelope_status(TaskStatus.RUNNING) == "processing"
    assert envelope_status(TaskStatus.FAILED) == "failed"
    assert envelope_status(TaskStatus.TIMEOUT) == "failed"
    assert envelope_status(TaskStatus.CANCELLED) == "failed"


def test_build_envelope_completed_with_results():
    task = Task(payload={"file_name": "霍邱建设项目.pdf"})
    task.status = TaskStatus.COMPLETED
    task.result = {"backend": "vlm-engine", "version": "3.4.5",
                   "results": {"霍邱建设项目": {"md_content": "# x"}}}
    env = build_envelope(task, "http://127.0.0.1:8000", include_results=True)

    assert env["task_id"] == task.id
    assert env["status"] == "completed"
    assert env["backend"] == "vlm-engine"
    assert env["version"] == "3.4.5"
    assert env["file_names"] == ["霍邱建设项目"]
    assert env["error"] is None
    assert env["status_url"] == f"http://127.0.0.1:8000/tasks/{task.id}"
    assert env["result_url"] == f"http://127.0.0.1:8000/tasks/{task.id}/result"
    assert env["results"]["霍邱建设项目"]["md_content"] == "# x"


def test_build_envelope_pending_omits_results():
    task = Task(payload={"file_name": "a.pdf"})
    env = build_envelope(task, "http://h/", include_results=False)
    assert env["status"] == "pending"
    assert env["results"] == {}
    assert env["backend"] is None
    assert env["status_url"] == "http://h/tasks/" + task.id  # base 末尾 / 被去掉
