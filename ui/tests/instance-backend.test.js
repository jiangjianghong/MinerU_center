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
  assert.equal(f.newInstance.backend, 'pipeline')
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
    f.openEditDialog({ id: '1', name: 'node', url: 'http://mineru', backend, current_task_id: 'running' })
    assert.equal(f.editInstance.backend, 'custom')
    assert.equal(f.editInstance.customBackend, backend)
    await f.saveEditInstance()
    assert.equal(f.calls[0][1].backend, backend)
    assert.equal('url' in f.calls[0][1], false)
  }
})

test('all presets submit as-is and opening another instance clears custom text', async () => {
  for (const backend of ['pipeline', 'vllm-async-engine', 'vllm-engine']) {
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
