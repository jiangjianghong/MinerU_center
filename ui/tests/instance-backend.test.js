import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { reactive, ref } from 'vue'

// Run the actual form handlers with only their API/message dependencies replaced.
function form() {
  const source = readFileSync(new URL('../src/components/InstancePanel.vue', import.meta.url), 'utf8')
  const script = source.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*$/gm, '')
  const calls = []
  const warnings = []
  const store = {
    addInstance: async (...args) => { calls.push(args); return true },
    updateInstance: async (...args) => { calls.push(args); return true }
  }
  const context = vm.createContext({
    reactive, ref, useMainStore: () => store,
    storeToRefs: () => ({ instances: ref([]) }), useI18n: () => ({ t: key => key }),
    ElMessage: { warning: value => warnings.push(value), success() {}, error() {} }
  })
  const handlers = vm.runInContext(`${script}\n;({ newInstance, editInstance, openEditDialog, addInstance, saveEditInstance })`, context)
  return { ...handlers, calls, warnings }
}

test('add submits custom text and resets the form after success', async () => {
  const f = form()
  Object.assign(f.newInstance, { name: 'node', url: 'http://mineru', backend: 'custom', customBackend: ' My Backend/自定义 ' })
  await f.addInstance()
  assert.equal(f.calls[0][2], 'My Backend/自定义')
  assert.equal(f.newInstance.backend, 'auto')
  assert.equal(f.newInstance.customBackend, '')
})

test('blank custom backends block add and edit submissions', async () => {
  const f = form()
  Object.assign(f.newInstance, { name: 'node', url: 'http://mineru', backend: 'custom', customBackend: '  ' })
  await f.addInstance()
  f.openEditDialog({ id: '1', name: 'node', url: 'http://mineru', backend: 'custom-value' })
  f.editInstance.customBackend = '\t '
  await f.saveEditInstance()
  assert.equal(f.calls.length, 0)
  assert.equal(f.warnings.length, 2)
})

test('edit restores custom values, including the literal custom, and sends their text', async () => {
  for (const backend of ['My Backend', 'custom']) {
    const f = form()
    f.openEditDialog({ id: '1', name: 'node', url: 'http://mineru', backend, active_task_count: 1 })
    assert.equal(f.editInstance.backend, 'custom')
    assert.equal(f.editInstance.customBackend, backend)
    await f.saveEditInstance()
    assert.equal(f.calls[0][1].backend, backend)
    assert.equal('url' in f.calls[0][1], false)
  }
})

test('scheduling values submit, reset, and restore independently of protocol', async () => {
  const f = form()
  Object.assign(f.newInstance, { name: 'node', url: 'http://mineru', maxConcurrency: 4, schedulePriority: 7 })
  await f.addInstance()
  assert.equal(f.calls[0][3].max_concurrency, 4)
  assert.equal(f.calls[0][3].schedule_priority, 7)
  assert.equal(f.newInstance.maxConcurrency, 1)
  assert.equal(f.newInstance.schedulePriority, 0)
  f.openEditDialog({ id: '1', name: 'node', url: 'http://mineru', max_concurrency: 6,
    schedule_priority: 0, active_task_count: 2, current_task_id: null })
  assert.equal(f.editInstance.maxConcurrency, 6)
  assert.equal(f.editInstance.schedulePriority, 0)
  f.editInstance.maxConcurrency = 3
  await f.saveEditInstance()
  assert.equal(f.calls[1][1].max_concurrency, 3)
  assert.equal(f.calls[1][1].schedule_priority, 0)
  assert.equal('url' in f.calls[1][1], false)
})

test('all presets submit as-is and opening another instance clears custom text', async () => {
  for (const backend of ['auto', 'pipeline', 'vlm-engine', 'hybrid-engine', 'vlm-http-client', 'hybrid-http-client']) {
    const f = form()
    Object.assign(f.newInstance, { name: 'node', url: 'http://mineru', backend, customBackend: 'ignored' })
    await f.addInstance()
    assert.equal(f.calls[0][2], backend)
    f.openEditDialog({ id: '1', name: 'node', url: 'http://mineru', backend: 'previous-custom' })
    f.openEditDialog({ id: '2', name: 'node', url: 'http://mineru', backend })
    assert.equal(f.editInstance.backend, backend)
    assert.equal(f.editInstance.customBackend, '')
    await f.saveEditInstance()
    assert.equal(f.calls[1][1].backend, backend)
  }
})

test('legacy vllm-async-engine opens as custom and openEditDialog preserves/refreshes concurrency', async () => {
  const source = readFileSync(new URL('../src/components/InstancePanel.vue', import.meta.url), 'utf8')
  const script = source.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*$/gm, '')
  let resolveFetch
  const store = {
    addInstance: async () => true,
    updateInstance: async () => true,
    fetchInstances: () => new Promise((resolve) => { resolveFetch = resolve })
  }
  const context = vm.createContext({
    reactive, ref, useMainStore: () => store,
    storeToRefs: () => ({ instances: ref([]) }), useI18n: () => ({ t: key => key }),
    ElMessage: { warning() {}, success() {}, error() {} }
  })
  const handlers = vm.runInContext(`${script}\n;({ editInstance, openEditDialog })`, context)
  handlers.openEditDialog({
    id: 'n1', name: 'node', url: 'http://mineru', backend: 'vllm-async-engine',
    max_concurrency: 5, schedule_priority: 0, poll_interval: 4
  })
  assert.equal(handlers.editInstance.backend, 'custom')
  assert.equal(handlers.editInstance.customBackend, 'vllm-async-engine')
  assert.equal(handlers.editInstance.maxConcurrency, 5)
  assert.equal(handlers.editInstance.schedulePriority, 0)
  assert.equal(handlers.editInstance.pollInterval, 4)

  resolveFetch([{
    id: 'n1', name: 'node-fresh', url: 'http://mineru', backend: 'hybrid-engine',
    max_concurrency: 8, schedule_priority: 3, poll_interval: 5
  }])
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(handlers.editInstance.maxConcurrency, 8)
  assert.equal(handlers.editInstance.schedulePriority, 3)
  assert.equal(handlers.editInstance.backend, 'hybrid-engine')
})
