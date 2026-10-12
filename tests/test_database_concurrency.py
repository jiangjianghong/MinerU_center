import sqlite3

import pytest

from app.models.config import CenterConfig
from app.services import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    path = str(tmp_path / 'test.db')
    monkeypatch.setattr(database, 'DB_PATH', path)
    return path


async def test_save_update_and_load_concurrency(temp_db):
    await database.init_database()
    await database.save_instance('i', 'n', 'http://x', max_concurrency=6, schedule_priority=3)
    row, = await database.load_instances()
    assert (row['max_concurrency'], row['schedule_priority']) == (6, 3)
    await database.update_instance_config('i', max_concurrency=8, schedule_priority=0)
    row, = await database.load_instances()
    assert (row['max_concurrency'], row['schedule_priority']) == (8, 0)
    await database.save_config(CenterConfig(schedule_strategy='round_robin'))
    assert (await database.load_config()).schedule_strategy == 'round_robin'


async def test_migrate_real_legacy_database_idempotently(temp_db):
    with sqlite3.connect(temp_db) as db:
        db.execute('CREATE TABLE instances (id TEXT PRIMARY KEY, name TEXT, url TEXT, enabled INTEGER, total_tasks INTEGER, failed_tasks INTEGER, created_at TEXT)')
        db.execute("INSERT INTO instances VALUES ('legacy', 'n', 'http://x', 1, 4, 1, '2026-01-01')")
    await database.init_database()
    await database.init_database()
    row, = await database.load_instances()
    assert (row['max_concurrency'], row['schedule_priority']) == (1, 0)
    assert row['total_tasks'] == 4


async def test_startup_restores_config_but_not_runtime_slots(temp_db, monkeypatch):
    import app.main as main
    from app.services.instance_pool import InstancePool
    from app.services.queue_manager import QueueManager
    from app.services.scheduler import Scheduler

    pool = InstancePool()
    queue = QueueManager()
    config = CenterConfig()
    sched = Scheduler(queue, pool, config)
    monkeypatch.setattr(main, 'instance_pool', pool)
    monkeypatch.setattr(main, 'queue_manager', queue)
    monkeypatch.setattr(main, 'scheduler', sched)
    monkeypatch.setattr(main, 'config', config)
    await database.init_database()
    await database.save_instance('i', 'n', 'http://x', max_concurrency=4, schedule_priority=7)
    await database.save_config(CenterConfig(schedule_strategy='fill_first'))
    await main.load_persisted_data()
    inst = pool.get_instance('i')
    assert (inst.max_concurrency, inst.schedule_priority) == (4, 7)
    assert inst.active_task_count == 0
    assert sched.config.schedule_strategy == 'fill_first'
