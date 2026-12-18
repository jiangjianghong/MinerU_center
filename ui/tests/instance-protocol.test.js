// ui/tests/instance-protocol.test.js
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { reactive, ref } from 'vue'

function form() {
  const source = readFileSync(new URL('../src/components/InstancePanel.vue', import.meta.url), 'utf8')
  const script = source.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*$/gm, '')
  const calls = []
  const store = {
    addInstance: async (...args) => { calls.push(args); return true },
    updateInstance: async (...args) => { calls.push(args); return true }
  }
  const context = vm.createContext({
    reactive, ref, useMainStore: () => store,
    storeToRefs: () => ({ instances: ref([]) }), useI18n: () => ({ t: k => k }),
    ElMessage: { warning() {}, success() {}, error() {} }
  })
  return { ...vm.runInContext(`${script}\n;({ newInstance, editInstance, openEditDialog, addInstance, saveEditInstance })`, context), calls }
}

test('async_gateway submit carries protocol fields in extra arg', async () => {
  const f = form()
  Object.assign(f.newInstance, {
    name: 'gw', url: 'http://gw', backend: 'auto',
    protocol: 'async_gateway', apiKey: 'sk-1', model: 'Mineru-3.4.5-SS', pollInterval: 5
  })
  await f.addInstance()
  const extra = f.calls[0][3]
  assert.equal(extra.protocol, 'async_gateway')
  assert.equal(extra.api_key, 'sk-1')
  assert.equal(extra.model, 'Mineru-3.4.5-SS')
  assert.equal(extra.poll_interval, 5)
})

test('default submit sends mineru_async protocol with poll_interval', async () => {
  const f = form()
  Object.assign(f.newInstance, { name: 'n', url: 'http://x', pollInterval: 4 })
  await f.addInstance()
  assert.equal(f.calls[0][2], 'auto')
  assert.equal(f.calls[0][3].protocol, 'mineru_async')
  assert.equal(f.calls[0][3].poll_interval, 4)
})

test('explicit file_parse submit sends file_parse protocol', async () => {
  const f = form()
  Object.assign(f.newInstance, { name: 'n', url: 'http://x', backend: 'pipeline', protocol: 'file_parse' })
  await f.addInstance()
  assert.equal(f.calls[0][3].protocol, 'file_parse')
})
