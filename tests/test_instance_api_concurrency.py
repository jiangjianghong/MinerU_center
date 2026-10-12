import httpx
import pytest

from app.api.instances import get_instance_pool
from app.models.instance import InstanceStatus
from app.services import database
from app.services.instance_pool import InstancePool


@pytest.fixture
async def api(tmp_path, monkeypatch):
    from app.main import app
    monkeypatch.setattr(database, 'DB_PATH', str(tmp_path / 'test.db'))
    await database.init_database()
    pool = InstancePool()
    app.dependency_overrides[get_instance_pool] = lambda: pool
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        yield client, pool
    app.dependency_overrides.pop(get_instance_pool, None)


async def test_create_defaults_and_patch_roundtrip(api):
    client, pool = api
    default = await client.post('/api/instances', json={'name': 'default', 'url': 'http://x'})
    assert default.status_code == 200
    assert default.json()['max_concurrency'] == 1
    assert default.json()['schedule_priority'] == 0
    response = await client.post('/api/instances', json={
        'name': 'n', 'url': 'http://y', 'max_concurrency': 4, 'schedule_priority': 2})
    assert response.status_code == 200
    body = response.json()
    assert (body['max_concurrency'], body['schedule_priority'], body['active_task_count']) == (4, 2, 0)
    iid = body['id']
    response = await client.patch(f'/api/instances/{iid}', json={'max_concurrency': 5, 'schedule_priority': 0})
    assert response.status_code == 200
    assert (response.json()['max_concurrency'], response.json()['schedule_priority']) == (5, 0)
    row = next(r for r in await database.load_instances() if r['id'] == iid)
    assert (row['max_concurrency'], row['schedule_priority']) == (5, 0)


async def test_guards_use_all_active_tasks_and_enable_preserves_busy(api):
    client, pool = api
    inst = pool.add_instance('http://x', 'n', max_concurrency=2)
    pool.assign_task(inst.id, 'a')
    pool.assign_task(inst.id, 'b')
    pool.release_task(inst.id, 'a')
    inst.current_task_id = None  # Prove guards use the set, not the legacy pointer.
    assert (await client.delete(f'/api/instances/{inst.id}')).status_code == 400
    assert (await client.patch(f'/api/instances/{inst.id}', json={'url': 'http://y'})).status_code == 400
    assert (await client.patch(f'/api/instances/{inst.id}', json={'max_concurrency': 1})).status_code == 200
    assert (await client.get('/api/instances')).json()[0]['active_task_count'] == 1
    await client.post(f'/api/instances/{inst.id}/disable')
    await client.post(f'/api/instances/{inst.id}/enable')
    assert inst.status == InstanceStatus.BUSY


@pytest.mark.parametrize('fields', [{'max_concurrency': 0}, {'max_concurrency': 1001}, {'schedule_priority': -1}])
async def test_invalid_scheduling_fields_rejected(api, fields):
    client, pool = api
    assert (await client.post('/api/instances', json={'name': 'n', 'url': 'http://x', **fields})).status_code == 422
    inst = pool.add_instance('http://x', 'n')
    assert (await client.patch(f'/api/instances/{inst.id}', json=fields)).status_code == 422
