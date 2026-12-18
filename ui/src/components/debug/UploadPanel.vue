<template>
  <div class="upload-panel clay-card">
    <div class="dropzone" :class="{ active: dragOver }"
         @click="pick" @dragover.prevent="dragOver = true"
         @dragleave.prevent="dragOver = false" @drop.prevent="onDrop">
      <input ref="input" type="file" accept="application/pdf,.pdf" hidden @change="onInput" />
      <template v-if="!file">
        <div class="dz-icon">📄</div>
        <div class="dz-hint">{{ t('debug.dropHint') }}</div>
      </template>
      <div v-else class="dz-file">
        <span class="dz-name">{{ file.name }}</span>
        <span class="dz-size">{{ sizeText }}</span>
        <button class="clay-mini-btn" @click.stop="clear">{{ t('debug.clear') }}</button>
      </div>
    </div>

    <div v-if="localError" class="form-error">{{ localError }}</div>

    <div class="options">
      <div class="opt-title">{{ t('debug.options.title') }}</div>
      <label class="opt-row">
        <span>{{ t('debug.options.targetInstance') }}</span>
        <div class="node-select-wrap">
          <select v-model="opts.instance_id" class="node-select">
            <option value="">{{ t('debug.options.autoDispatch') }}</option>
            <option v-for="inst in availableInstances" :key="inst.id" :value="inst.id">
              {{ inst.name }} ({{ inst.active_task_count || 0 }}/{{ inst.max_concurrency || 1 }} · {{ inst.backend || 'auto' }})
            </option>
          </select>
          <button
            type="button"
            class="clay-mini-btn"
            :title="t('debug.options.refreshNodes')"
            @click="$emit('refresh-instances')"
          >
            ↻
          </button>
        </div>
      </label>
      <div v-if="availableInstances.length === 0" class="node-hint">
        {{ t('debug.options.noAvailableInstance') }}
      </div>
      <div v-else-if="selectedUnavailable" class="form-error">
        {{ t('debug.errors.instanceUnavailable') }}
      </div>
      <label class="opt-row toggle"><span>{{ t('debug.options.returnMd') }}</span><input v-model="opts.return_md" type="checkbox" /></label>
      <label class="opt-row toggle"><span>{{ t('debug.options.returnMiddleJson') }}</span><input v-model="opts.return_middle_json" type="checkbox" /></label>
      <label class="opt-row toggle"><span>{{ t('debug.options.returnImages') }}</span><input v-model="opts.return_images" type="checkbox" /></label>
      <label class="opt-row toggle"><span>{{ t('debug.options.returnModelOutput') }}</span><input v-model="opts.return_model_output" type="checkbox" /></label>
      <label class="opt-row"><span>{{ t('debug.options.priority') }}</span><input v-model.number="opts.priority" type="number" min="1" max="10" /></label>
      <div class="opt-row range">
        <label><span>{{ t('debug.options.startPage') }}</span><input v-model="opts.start_page_id" type="number" min="0" /></label>
        <label><span>{{ t('debug.options.endPage') }}</span><input v-model="opts.end_page_id" type="number" min="0" :placeholder="t('debug.options.allPages')" /></label>
      </div>
    </div>

    <button class="clay-btn btn-primary submit-btn" :disabled="busy || !file || selectedUnavailable" @click="submit">
      {{ busy ? t('debug.submitting') : (isTerminal ? t('debug.resend') : t('debug.submit')) }}
    </button>

    <div v-if="status !== 'idle'" class="status-box" :class="statusClass">
      <div class="status-line">{{ t('debug.statusLabel') }}: {{ statusText }}</div>
      <div v-if="instanceName" class="status-node">{{ t('debug.executedOn') }}: {{ instanceName }}</div>
      <div v-if="status === 'uploading'" class="progress"><div class="bar" :style="{ width: progress + '%' }"></div></div>
      <div v-if="error" class="status-err">{{ error }}</div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed } from 'vue'
import { MAX_UPLOAD_BYTES, validateFile } from '../../utils/debug.js'
import { useI18n } from '../../i18n'

const props = defineProps({
  status: { type: String, default: 'idle' },
  position: { default: null },
  progress: { type: Number, default: 0 },
  error: { type: String, default: null },
  instances: { type: Array, default: () => [] },
  maxUploadBytes: { type: Number, default: MAX_UPLOAD_BYTES },
  instanceName: { type: String, default: null },
})
const emit = defineEmits(['submit', 'refresh-instances'])
const { t } = useI18n()

const input = ref(null)
const file = ref(null)
const dragOver = ref(false)
const localError = ref('')
const opts = reactive({
  instance_id: '',
  return_md: true, return_middle_json: true, return_images: true, return_model_output: false,
  priority: 5, start_page_id: 0, end_page_id: '',
})

const availableInstances = computed(() =>
  (props.instances || []).filter(i => i.enabled && (i.status === 'idle' || i.status === 'busy'))
)
const selectedUnavailable = computed(
  () => !!opts.instance_id && !availableInstances.value.some(i => i.id === opts.instance_id)
)
const busy = computed(() => ['uploading', 'pending', 'running'].includes(props.status))
const isTerminal = computed(() => ['completed', 'failed'].includes(props.status))
const sizeText = computed(() => (file.value ? `${(file.value.size / 1048576).toFixed(2)} MB` : ''))

const statusText = computed(() => {
  switch (props.status) {
    case 'uploading': return t('debug.uploadProgress', { n: props.progress })
    case 'pending': return props.position != null && props.position > 1
      ? t('debug.position', { n: props.position - 1 }) : t('debug.waitingInstance')
    case 'running': return t('debug.running')
    case 'completed': return t('status.completed')
    case 'failed': return t('status.failed')
    default: return ''
  }
})
const statusClass = computed(() => ({
  running: ['uploading', 'pending', 'running'].includes(props.status),
  done: props.status === 'completed', fail: props.status === 'failed',
}))

function pick() { input.value?.click() }
function onInput(e) { setFile(e.target.files?.[0]) }
function onDrop(e) { dragOver.value = false; setFile(e.dataTransfer.files?.[0]) }
function setFile(f) {
  localError.value = ''
  if (!f) return
  const v = validateFile(f, { maxBytes: props.maxUploadBytes })
  if (!v.ok) {
    if (v.reason === 'size') {
      const mb = Math.round((props.maxUploadBytes || MAX_UPLOAD_BYTES) / (1024 * 1024))
      localError.value = t('debug.errors.sizeLimit', { mb })
    } else {
      localError.value = t('debug.errors.type')
    }
    file.value = null
    if (input.value) input.value.value = ''
    return
  }
  file.value = f
}
function clear() { file.value = null; if (input.value) input.value.value = '' }
function submit() {
  if (!file.value || selectedUnavailable.value) return
  const options = {
    return_md: opts.return_md ? 'true' : 'false',
    return_middle_json: opts.return_middle_json ? 'true' : 'false',
    return_images: opts.return_images ? 'true' : 'false',
    return_model_output: opts.return_model_output ? 'true' : 'false',
    priority: opts.priority,
    start_page_id: opts.start_page_id,
    end_page_id: opts.end_page_id === '' ? '99999' : opts.end_page_id,
  }
  if (opts.instance_id) {
    options.instance_id = opts.instance_id
  }
  emit('submit', { file: file.value, options })
}
</script>

<style scoped>
.upload-panel { display: flex; flex-direction: column; gap: 18px; }
.dropzone { border: 2px dashed rgba(163,177,198,0.6); border-radius: 20px; padding: 32px; text-align: center; cursor: pointer; box-shadow: var(--shadow-concave); transition: all .2s; }
.dropzone.active { border-color: var(--accent-blue); }
.dz-icon { font-size: 2.5rem; }
.dz-hint { color: var(--text-light); font-weight: 600; margin-top: 8px; }
.dz-file { display: flex; align-items: center; gap: 10px; justify-content: center; flex-wrap: wrap; }
.dz-name { font-weight: 700; }
.dz-size { color: var(--text-light); font-size: 0.8rem; }
.form-error { color: #c0392b; font-size: 0.85rem; }
.options { display: flex; flex-direction: column; gap: 10px; }
.opt-title { font-weight: 800; color: var(--text-main); }
.opt-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-weight: 600; color: var(--text-light); }
.opt-row.range { gap: 16px; }
.opt-row.range label { display: flex; align-items: center; gap: 8px; flex: 1; justify-content: space-between; }
.opt-row input[type=text], .opt-row input[type=number], .opt-row select { padding: 8px 12px; border: none; border-radius: 12px; background: var(--clay-surface); box-shadow: var(--shadow-concave); color: var(--text-main); outline: none; }
.opt-row input[type=number] { width: 90px; }
.submit-btn { width: 100%; }
.status-box { border-radius: 16px; padding: 14px 18px; box-shadow: var(--shadow-concave); }
.status-box.running { background: var(--accent-yellow); }
.status-box.done { background: var(--accent-green); }
.status-box.fail { background: var(--accent-coral); }
.status-line { font-weight: 700; color: rgba(0,0,0,0.7); }
.progress { height: 8px; border-radius: 4px; background: rgba(255,255,255,0.5); margin-top: 8px; overflow: hidden; }
.progress .bar { height: 100%; background: var(--accent-blue); transition: width .2s; }
.status-err { margin-top: 8px; color: #8a2b2b; font-size: 0.85rem; }
.node-select-wrap { display: flex; align-items: center; gap: 6px; min-width: 0; max-width: 230px; }
.node-select { flex: 1; min-width: 0; }
.node-hint { font-size: 0.8rem; color: var(--text-dim); font-weight: 600; }
.status-node { margin-top: 4px; font-size: 0.8rem; font-weight: 700; color: rgba(0,0,0,0.65); }
.clay-mini-btn { padding: 4px 12px; border: none; border-radius: 10px; background: var(--accent-coral); color: #7a3b3b; font-weight: 700; cursor: pointer; }
</style>
