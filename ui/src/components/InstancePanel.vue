<template>
  <div class="panel-container">
    <!-- Panel Header -->
    <div class="panel-header">
      <div class="header-left">
        <span class="header-icon">🖥️</span>
        <span class="header-title">{{ t('instances.title') }}</span>
        <span class="count-pill">{{ t('instances.nodeCount', { n: instances.length }) }}</span>
      </div>
      <button class="add-btn" @click="showAddDialog = true">
        <span class="btn-icon">+</span>
        <span class="btn-text">{{ t('instances.add') }}</span>
      </button>
    </div>

    <!-- Instances List -->
    <div class="instances-list">
      <TransitionGroup name="server">
        <div
          v-for="(instance, index) in instances"
          :key="instance.id"
          class="server-card"
          :class="[instance.status, { disabled: !instance.enabled }]"
        >
          <!-- Status Indicator -->
          <div class="status-indicator" :class="instance.status">
            <span class="status-dot"></span>
          </div>

          <!-- Server Info -->
          <div class="server-main">
            <div class="server-header">
              <div class="server-name">
                <span class="name-label">节点</span>
                <span class="name-value">{{ String(index + 1).padStart(2, '0') }}</span>
              </div>
              <div class="status-badge" :class="instance.status">
                {{ instance.status.toUpperCase() }}
              </div>
            </div>

            <div class="server-details">
              <div class="detail-row">
                <span class="detail-icon">📛</span>
                <span class="detail-value">{{ instance.name }}</span>
              </div>
              <div class="detail-row">
                <span class="detail-icon">🔗</span>
                <span class="detail-value url">{{ instance.url }}</span>
              </div>
              <div class="detail-row">
                <span class="detail-icon">⚙️</span>
                <span class="detail-value">{{ instance.backend || 'auto' }}</span>
                <span class="meta-chip">{{ protocolLabel(instance.protocol) }}</span>
                <span class="meta-chip">P{{ instance.schedule_priority ?? 0 }}</span>
              </div>
              <div class="detail-row" :class="{ active: (instance.active_task_count || 0) > 0 }">
                <span class="detail-icon">⚡</span>
                <span class="detail-value">
                  {{ t('instances.inFlight') }} {{ instance.active_task_count || 0 }}/{{ instance.max_concurrency || 1 }}
                </span>
              </div>
            </div>
          </div>

          <!-- Server Controls -->
          <div class="server-controls">
            <button
              class="ctrl-btn"
              @click="openEditDialog(instance)"
              :title="t('common.edit')"
            >
              ✏️
            </button>
            <button
              class="ctrl-btn"
              :class="instance.enabled ? 'active' : ''"
              @click="toggleInstance(instance.id, !instance.enabled)"
              :title="instance.enabled ? t('common.disable') : t('common.enable')"
            >
              {{ instance.enabled ? '⏸' : '▶' }}
            </button>
            <button
              class="ctrl-btn danger"
              @click="removeInstance(instance.id)"
              :disabled="(instance.active_task_count || 0) > 0"
              :title="t('common.remove')"
            >
              🗑️
            </button>
          </div>
        </div>
      </TransitionGroup>

      <!-- Empty State -->
      <div v-if="instances.length === 0" class="empty-state">
        <div class="empty-icon">🖥️</div>
        <p class="empty-text">{{ t('instances.noInstances') }}</p>
        <button class="add-btn-empty" @click="showAddDialog = true">
          + {{ t('instances.initNode') }}
        </button>
      </div>
    </div>

    <!-- Add Dialog -->
    <Teleport to="body">
      <Transition name="modal">
        <div v-if="showAddDialog" class="modal-overlay" @click.self="showAddDialog = false">
          <div class="modal-content">
            <!-- Modal Header -->
            <div class="modal-header">
              <div class="modal-title">
                <span class="title-icon">🖥️</span>
                <span>{{ t('instances.newNode') }}</span>
              </div>
              <button class="close-btn" @click="showAddDialog = false">×</button>
            </div>

            <!-- Modal Body -->
            <div class="modal-body">
              <div class="form-group">
                <label class="form-label">{{ t('instances.nodeName') }}</label>
                <input
                  v-model="newInstance.name"
                  type="text"
                  class="clay-input"
                  placeholder="MinerU-Server-01"
                />
              </div>
              <div class="form-group">
                <label class="form-label">{{ t('instances.nodeAddr') }}</label>
                <input
                  v-model="newInstance.url"
                  type="text"
                  class="clay-input"
                  placeholder="http://192.168.1.100:8080"
                />
              </div>
              <div class="form-group">
                <label class="form-label">{{ t('instances.backend') }}</label>
                <div class="backend-selector">
                  <button
                    v-for="option in backendOptions"
                    :key="option.value"
                    type="button"
                    class="backend-option"
                    :class="{ active: newInstance.backend === option.value }"
                    :aria-pressed="newInstance.backend === option.value"
                    @click="newInstance.backend = option.value"
                  >
                    <span class="backend-label">{{ option.label || t('instances.backendCustom') }}</span>
                    <span class="backend-desc">{{ option.description || t('instances.backendCustomDesc') }}</span>
                  </button>
                </div>
                <input
                  v-if="newInstance.backend === 'custom'"
                  v-model="newInstance.customBackend"
                  type="text"
                  class="clay-input custom-backend-input"
                  :aria-label="t('instances.backendCustom')"
                  :placeholder="t('instances.backendCustomPlaceholder')"
                />
              </div>
              <div class="form-group">
                <label for="new-max-concurrency" class="form-label">{{ t('instances.maxConcurrency') }}</label>
                <input id="new-max-concurrency" v-model.number="newInstance.maxConcurrency"
                       type="number" min="1" max="1000" step="1" class="clay-input" />
                <label for="new-schedule-priority" class="form-label">{{ t('instances.schedulePriority') }}</label>
                <input id="new-schedule-priority" v-model.number="newInstance.schedulePriority"
                       type="number" min="0" step="1" class="clay-input" />
              </div>
              <div class="form-group">
                <label class="form-label">{{ t('instances.protocol') }}</label>
                <select v-model="newInstance.protocol" class="clay-input">
                  <option value="mineru_async">{{ t('instances.protocolMineruAsync') }}</option>
                  <option value="file_parse">{{ t('instances.protocolFileParse') }}</option>
                  <option value="async_gateway">{{ t('instances.protocolAsyncGateway') }}</option>
                </select>
                <template v-if="newInstance.protocol === 'async_gateway'">
                  <label class="form-label">{{ t('instances.apiKey') }}</label>
                  <input v-model="newInstance.apiKey" type="password" class="clay-input"
                         :placeholder="t('instances.apiKeyPlaceholder')" />
                  <label class="form-label">{{ t('instances.model') }}</label>
                  <input v-model="newInstance.model" class="clay-input"
                         :placeholder="t('instances.modelPlaceholder')" />
                </template>
                <template v-if="newInstance.protocol === 'mineru_async' || newInstance.protocol === 'async_gateway'">
                  <label class="form-label">{{ t('instances.pollInterval') }}</label>
                  <input v-model.number="newInstance.pollInterval" type="number" min="1" max="60"
                         class="clay-input" />
                </template>
              </div>
            </div>

            <!-- Modal Footer -->
            <div class="modal-footer">
              <button class="clay-btn neutral" @click="showAddDialog = false">
                {{ t('common.cancel') }}
              </button>
              <button class="clay-btn primary" @click="addInstance">
                {{ t('instances.connect') }}
              </button>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>

    <!-- Edit Dialog -->
    <Teleport to="body">
      <Transition name="modal">
        <div v-if="showEditDialog" class="modal-overlay" @click.self="showEditDialog = false">
          <div class="modal-content">
            <!-- Modal Header -->
            <div class="modal-header">
              <div class="modal-title">
                <span class="title-icon">✏️</span>
                <span>{{ t('instances.editNode') }}</span>
              </div>
              <button class="close-btn" @click="showEditDialog = false">×</button>
            </div>

            <!-- Modal Body -->
            <div class="modal-body" @input="editDirty = true" @change="editDirty = true">
              <div class="form-group">
                <label class="form-label">{{ t('instances.nodeName') }}</label>
                <input
                  v-model="editInstance.name"
                  type="text"
                  class="clay-input"
                  placeholder="MinerU-Server-01"
                />
              </div>
              <div class="form-group">
                <label class="form-label">{{ t('instances.nodeAddr') }}</label>
                <input
                  v-model="editInstance.url"
                  type="text"
                  class="clay-input"
                  placeholder="http://192.168.1.100:8080"
                  :disabled="editInstance.hasRunningTask"
                />
                <span v-if="editInstance.hasRunningTask" class="form-hint">
                  {{ t('instances.cannotEditUrl') }}
                </span>
              </div>
              <div class="form-group">
                <label class="form-label">{{ t('instances.backend') }}</label>
                <div class="backend-selector">
                  <button
                    v-for="option in backendOptions"
                    :key="option.value"
                    type="button"
                    class="backend-option"
                    :class="{ active: editInstance.backend === option.value }"
                    :aria-pressed="editInstance.backend === option.value"
                    @click="editInstance.backend = option.value"
                  >
                    <span class="backend-label">{{ option.label || t('instances.backendCustom') }}</span>
                    <span class="backend-desc">{{ option.description || t('instances.backendCustomDesc') }}</span>
                  </button>
                </div>
                <input
                  v-if="editInstance.backend === 'custom'"
                  v-model="editInstance.customBackend"
                  type="text"
                  class="clay-input custom-backend-input"
                  :aria-label="t('instances.backendCustom')"
                  :placeholder="t('instances.backendCustomPlaceholder')"
                />
              </div>
              <div class="form-group">
                <label for="edit-max-concurrency" class="form-label">{{ t('instances.maxConcurrency') }}</label>
                <input id="edit-max-concurrency" v-model.number="editInstance.maxConcurrency"
                       type="number" min="1" max="1000" step="1" class="clay-input" />
                <label for="edit-schedule-priority" class="form-label">{{ t('instances.schedulePriority') }}</label>
                <input id="edit-schedule-priority" v-model.number="editInstance.schedulePriority"
                       type="number" min="0" step="1" class="clay-input" />
              </div>
              <div class="form-group">
                <label class="form-label">{{ t('instances.protocol') }}</label>
                <select v-model="editInstance.protocol" class="clay-input">
                  <option value="mineru_async">{{ t('instances.protocolMineruAsync') }}</option>
                  <option value="file_parse">{{ t('instances.protocolFileParse') }}</option>
                  <option value="async_gateway">{{ t('instances.protocolAsyncGateway') }}</option>
                </select>
                <template v-if="editInstance.protocol === 'async_gateway'">
                  <label class="form-label">{{ t('instances.apiKey') }}</label>
                  <input v-model="editInstance.apiKey" type="password" class="clay-input"
                         :placeholder="t('instances.apiKeyPlaceholder')" />
                  <label class="form-label">{{ t('instances.model') }}</label>
                  <input v-model="editInstance.model" class="clay-input"
                         :placeholder="t('instances.modelPlaceholder')" />
                </template>
                <template v-if="editInstance.protocol === 'mineru_async' || editInstance.protocol === 'async_gateway'">
                  <label class="form-label">{{ t('instances.pollInterval') }}</label>
                  <input v-model.number="editInstance.pollInterval" type="number" min="1" max="60"
                         class="clay-input" />
                </template>
              </div>
            </div>

            <!-- Modal Footer -->
            <div class="modal-footer">
              <button class="clay-btn neutral" @click="showEditDialog = false">
                {{ t('common.cancel') }}
              </button>
              <button class="clay-btn primary" @click="saveEditInstance">
                {{ t('common.save') }}
              </button>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>

<script setup>
import { ref, reactive } from 'vue'
import { storeToRefs } from 'pinia'
import { ElMessage } from 'element-plus'
import { useMainStore } from '../stores'
import { useI18n } from '../i18n'

const store = useMainStore()
const { instances } = storeToRefs(store)
const { t } = useI18n()

const backendPresets = [
  { value: 'auto', label: 'Auto', description: 'auto' },
  { value: 'pipeline', label: 'Pipeline', description: 'pipeline' },
  { value: 'vlm-engine', label: 'VLM Engine', description: 'vlm-engine' },
  { value: 'hybrid-engine', label: 'Hybrid Engine', description: 'hybrid-engine' },
  { value: 'vlm-http-client', label: 'VLM HTTP Client', description: 'vlm-http-client' },
  { value: 'hybrid-http-client', label: 'Hybrid HTTP Client', description: 'hybrid-http-client' }
]
const backendOptions = [...backendPresets, { value: 'custom' }]

function protocolLabel(protocol) {
  if (protocol === 'file_parse') return 'SYNC'
  if (protocol === 'async_gateway') return 'GW'
  return 'ASYNC'
}

function resolveBackend(form) {
  return (form.backend === 'custom' ? form.customBackend : form.backend).trim()
}

function protocolExtra(form) {
  const extra = { protocol: form.protocol }
  if (form.protocol === 'mineru_async') {
    extra.poll_interval = Number(form.pollInterval) || 3
  } else if (form.protocol === 'async_gateway') {
    extra.api_key = form.apiKey.trim()
    extra.model = form.model.trim()
    extra.poll_interval = Number(form.pollInterval) || 3
  }
  return extra
}

function schedulingExtra(form) {
  return {
    max_concurrency: Number(form.maxConcurrency),
    schedule_priority: Number(form.schedulePriority),
  }
}

const showAddDialog = ref(false)
const newInstance = reactive({ name: '', url: '', backend: 'auto', customBackend: '',
  protocol: 'mineru_async', apiKey: '', model: '', pollInterval: 3,
  maxConcurrency: 1, schedulePriority: 0 })

const showEditDialog = ref(false)
let editDirty = false
const editInstance = reactive({ id: '', name: '', url: '', backend: 'auto', customBackend: '',
  hasRunningTask: false, protocol: 'mineru_async', apiKey: '', model: '', pollInterval: 3,
  maxConcurrency: 1, schedulePriority: 0 })

function applyEditSnapshot(instance) {
  editInstance.id = instance.id
  editInstance.name = instance.name
  editInstance.url = instance.url
  const backend = instance.backend || 'auto'
  const isPreset = backendPresets.some(option => option.value === backend)
  editInstance.backend = isPreset ? backend : 'custom'
  editInstance.customBackend = isPreset ? '' : backend
  editInstance.hasRunningTask = (instance.active_task_count || 0) > 0
  editInstance.protocol = instance.protocol || 'mineru_async'
  editInstance.apiKey = instance.api_key || ''
  editInstance.model = instance.model || ''
  editInstance.pollInterval = instance.poll_interval ?? 3
  editInstance.maxConcurrency = instance.max_concurrency ?? 1
  editInstance.schedulePriority = instance.schedule_priority ?? 0
}

function openEditDialog(instance) {
  editDirty = false
  applyEditSnapshot(instance)
  showEditDialog.value = true
  if (typeof store.fetchInstances === 'function') {
    store.fetchInstances().then((freshList) => {
      if (!showEditDialog.value || editDirty || editInstance.id !== instance.id || !Array.isArray(freshList)) {
        return
      }
      const latest = freshList.find(item => item.id === instance.id)
      if (latest) {
        applyEditSnapshot(latest)
      }
    })
  }
}

async function saveEditInstance() {
  if (!editInstance.name || !editInstance.url) {
    ElMessage.warning(t('instances.fillAllFields'))
    return
  }
  const backend = resolveBackend(editInstance)
  if (!backend) {
    ElMessage.warning(t('instances.backendRequired'))
    return
  }
  const data = {
    name: editInstance.name,
    backend
  }
  Object.assign(data, protocolExtra(editInstance))
  Object.assign(data, schedulingExtra(editInstance))
  // Only include URL if no running task
  if (!editInstance.hasRunningTask) {
    data.url = editInstance.url
  }
  const success = await store.updateInstance(editInstance.id, data)
  if (success) {
    ElMessage.success(t('instances.updateSuccess'))
    showEditDialog.value = false
  } else {
    ElMessage.error(t('instances.updateFailed'))
  }
}

async function addInstance() {
  if (!newInstance.name || !newInstance.url) {
    ElMessage.warning(t('instances.fillAllFields'))
    return
  }
  const backend = resolveBackend(newInstance)
  if (!backend) {
    ElMessage.warning(t('instances.backendRequired'))
    return
  }
  const extra = { ...protocolExtra(newInstance), ...schedulingExtra(newInstance) }
  const success = await store.addInstance(newInstance.name, newInstance.url, backend, extra)
  if (success) {
    ElMessage.success(t('instances.addSuccess'))
    showAddDialog.value = false
    newInstance.name = ''
    newInstance.url = ''
    newInstance.backend = 'auto'
    newInstance.customBackend = ''
    newInstance.protocol = 'mineru_async'
    newInstance.apiKey = ''
    newInstance.model = ''
    newInstance.pollInterval = 3
    newInstance.maxConcurrency = 1
    newInstance.schedulePriority = 0
  } else {
    ElMessage.error(t('instances.addFailed'))
  }
}

async function removeInstance(id) {
  const success = await store.removeInstance(id)
  if (success) {
    ElMessage.success(t('instances.removeSuccess'))
  } else {
    ElMessage.error(t('instances.removeFailed'))
  }
}

async function toggleInstance(id, enable) {
  const success = await store.toggleInstance(id, enable)
  if (success) {
    ElMessage.success(enable ? t('instances.enableSuccess') : t('instances.disableSuccess'))
  } else {
    ElMessage.error(t('instances.updateFailed'))
  }
}
</script>

<style scoped>
.panel-container {
  background: var(--clay-surface);
  border-radius: 30px;
  border: 2px solid rgba(255, 255, 255, 0.3);
  box-shadow: var(--shadow-convex);
  height: clamp(380px, calc(100vh - 460px), 780px);
  min-height: 380px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* Panel Header */
.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 20px 24px;
  border-bottom: 2px solid rgba(255, 255, 255, 0.2);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.header-icon {
  font-size: 1.3rem;
}

.header-title {
  font-size: 1.1rem;
  font-weight: 700;
  color: var(--text-main);
}

.count-pill {
  padding: 4px 10px;
  border-radius: 14px;
  background: var(--bg-dark);
  color: var(--text-light);
  font-size: 0.75rem;
  font-weight: 700;
}

.meta-chip {
  padding: 2px 8px;
  border-radius: 10px;
  background: var(--bg-dark);
  color: var(--text-light);
  font-size: 0.7rem;
  font-weight: 700;
  flex-shrink: 0;
}

.add-btn {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 18px;
  background: linear-gradient(135deg, var(--accent-blue), var(--accent-purple));
  border: none;
  border-radius: 25px;
  color: white;
  font-family: 'Nunito', sans-serif;
  font-size: 0.9rem;
  font-weight: 700;
  cursor: pointer;
  box-shadow: var(--shadow-convex-sm);
  transition: all 0.2s var(--transition-smooth);
}

.add-btn:hover {
  transform: translateY(-3px);
  box-shadow: var(--shadow-hover);
}

.add-btn:active {
  transform: translateY(0);
  box-shadow: var(--shadow-active);
}

.btn-icon {
  font-size: 1rem;
  font-weight: 800;
}

/* Instances List */
.instances-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scrollbar-gutter: stable;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* Server Card - Claymorphism */
.server-card {
  position: relative;
  display: flex;
  align-items: stretch;
  flex-shrink: 0;
  background: var(--clay-surface);
  border-radius: 20px;
  border: 2px solid rgba(255, 255, 255, 0.25);
  box-shadow: var(--shadow-convex-sm);
  transition: all 0.3s var(--transition-bounce);
  overflow: hidden;
}

.server-card:hover {
  transform: translateY(-4px);
  box-shadow: var(--shadow-hover);
}

.server-card.disabled {
  opacity: 0.6;
}

/* Status Indicator */
.status-indicator {
  width: 50px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 20px 0 0 20px;
}

.status-indicator.idle { background: var(--accent-green); }
.status-indicator.busy { background: var(--accent-purple); }
.status-indicator.error { background: var(--accent-coral); }
.status-indicator.offline { background: var(--text-dim); }
.status-indicator.disabled { background: var(--text-dim); }

.status-dot {
  width: 12px;
  height: 12px;
  background: rgba(255, 255, 255, 0.8);
  border-radius: 50%;
  box-shadow: 0 0 8px rgba(255, 255, 255, 0.5);
}

.status-indicator.busy .status-dot {
  animation: pulseSoft 1.5s ease-in-out infinite;
}

/* Server Main */
.server-main {
  flex: 1;
  padding: 16px 20px;
  min-width: 0;
}

.server-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}

.server-name {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.name-label {
  font-size: 0.75rem;
  color: var(--text-light);
  font-weight: 600;
}

.name-value {
  font-size: 1.25rem;
  font-weight: 800;
  color: var(--text-main);
}

/* Status Badge */
.status-badge {
  padding: 5px 12px;
  border-radius: 15px;
  font-size: 0.7rem;
  font-weight: 700;
  letter-spacing: 0.5px;
}

.status-badge.idle {
  background: var(--accent-green);
  color: #3d6b4f;
}

.status-badge.busy {
  background: var(--accent-purple);
  color: #5a4669;
}

.status-badge.error {
  background: var(--accent-coral);
  color: #7a4238;
}

.status-badge.offline {
  background: var(--bg-dark);
  color: var(--text-dim);
}

.status-badge.disabled {
  background: var(--bg-dark);
  color: var(--text-dim);
}

/* Server Details */
.server-details {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.detail-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 0.85rem;
}

.detail-icon {
  font-size: 0.9rem;
}

.detail-value {
  color: var(--text-light);
  font-weight: 600;
}

.detail-value.url {
  font-family: monospace;
  font-size: 0.8rem;
}

.detail-row.active {
  color: var(--accent-purple-dark);
}

.detail-row.active .detail-value {
  color: var(--accent-purple-dark);
}

/* Server Controls */
.server-controls {
  display: flex;
  flex-direction: column;
  padding: 8px;
  gap: 6px;
}

.ctrl-btn {
  width: 36px;
  height: 36px;
  background: var(--clay-surface);
  border: 2px solid rgba(255, 255, 255, 0.2);
  border-radius: 12px;
  box-shadow: var(--shadow-convex-sm);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.9rem;
  transition: all 0.2s var(--transition-smooth);
}

.ctrl-btn:hover {
  transform: translateY(-2px);
  box-shadow: var(--shadow-hover);
}

.ctrl-btn:active {
  transform: translateY(0);
  box-shadow: var(--shadow-active);
}

.ctrl-btn.active {
  background: var(--accent-green);
}

.ctrl-btn.danger:hover {
  background: var(--accent-coral);
}

.ctrl-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
  transform: none;
}

/* Empty State */
.empty-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  padding: 40px;
}

.empty-icon {
  font-size: 3rem;
  opacity: 0.5;
}

.empty-text {
  font-size: 1rem;
  color: var(--text-light);
  font-weight: 600;
}

.add-btn-empty {
  padding: 14px 28px;
  background: var(--clay-surface);
  border: 2px dashed var(--accent-blue);
  border-radius: 25px;
  color: var(--accent-blue-dark);
  font-family: 'Nunito', sans-serif;
  font-size: 0.95rem;
  font-weight: 700;
  cursor: pointer;
  transition: all 0.2s var(--transition-smooth);
}

.add-btn-empty:hover {
  border-style: solid;
  background: var(--accent-blue);
  color: #43658b;
  box-shadow: var(--shadow-convex-sm);
}

/* Modal - Claymorphism */
.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(224, 229, 236, 0.8);
  backdrop-filter: blur(8px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  z-index: 1000;
}

.modal-content {
  position: relative;
  width: 90%;
  max-width: 520px;
  max-height: 90vh;
  background: var(--clay-surface);
  border-radius: 30px;
  border: 2px solid rgba(255, 255, 255, 0.3);
  box-shadow: var(--shadow-convex);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 20px 24px;
  border-bottom: 2px solid rgba(255, 255, 255, 0.2);
  flex-shrink: 0;
}

.modal-title {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 1.1rem;
  font-weight: 700;
  color: var(--text-main);
}

.title-icon {
  font-size: 1.2rem;
}

.close-btn {
  width: 36px;
  height: 36px;
  background: var(--clay-surface);
  border: 2px solid rgba(255, 255, 255, 0.2);
  border-radius: 50%;
  box-shadow: var(--shadow-convex-sm);
  color: var(--text-light);
  font-size: 1.25rem;
  cursor: pointer;
  transition: all 0.2s var(--transition-smooth);
}

.close-btn:hover {
  background: var(--accent-coral);
  color: #7a4238;
}

.modal-body {
  padding: 24px;
  display: flex;
  flex-direction: column;
  gap: 20px;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.form-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.form-label {
  font-size: 0.9rem;
  font-weight: 700;
  color: var(--text-main);
  padding-left: 10px;
}

.clay-input {
  padding: 14px 18px;
  background: var(--clay-surface);
  border: none;
  border-radius: 20px;
  box-shadow: var(--shadow-concave);
  font-family: 'Nunito', sans-serif;
  font-size: 1rem;
  font-weight: 600;
  color: var(--text-main);
  outline: none;
  transition: box-shadow 0.2s ease;
}

.clay-input::placeholder {
  color: var(--text-dim);
  font-weight: 500;
}

.clay-input:focus {
  box-shadow:
    inset 8px 8px 12px rgba(163, 177, 198, 0.8),
    inset -8px -8px 12px rgba(255, 255, 255, 0.9);
}

.clay-input:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.form-hint {
  font-size: 0.8rem;
  color: var(--accent-coral);
  padding-left: 10px;
  margin-top: 6px;
}

.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  padding: 20px 24px;
  border-top: 2px solid rgba(255, 255, 255, 0.2);
  flex-shrink: 0;
}

.clay-btn {
  padding: 12px 24px;
  font-family: 'Nunito', sans-serif;
  font-size: 0.95rem;
  font-weight: 700;
  border: none;
  border-radius: 25px;
  cursor: pointer;
  box-shadow: var(--shadow-convex-sm);
  transition: all 0.2s var(--transition-smooth);
}

.clay-btn.neutral {
  background: var(--clay-surface);
  color: var(--text-light);
}

.clay-btn.neutral:hover {
  transform: translateY(-2px);
}

.clay-btn.primary {
  background: linear-gradient(135deg, var(--accent-blue), var(--accent-purple));
  color: white;
}

.clay-btn.primary:hover {
  transform: translateY(-3px);
  box-shadow: var(--shadow-hover);
}

.clay-btn:active {
  transform: translateY(0);
  box-shadow: var(--shadow-active);
}

/* Backend Selector */
.backend-selector {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.custom-backend-input {
  margin-top: 12px;
}

.backend-option {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 14px 12px;
  background: var(--clay-surface);
  border: 2px solid rgba(255, 255, 255, 0.2);
  border-radius: 20px;
  box-shadow: var(--shadow-concave);
  cursor: pointer;
  transition: all 0.2s var(--transition-smooth);
  font-family: 'Nunito', sans-serif;
}

.backend-option.active {
  background: linear-gradient(135deg, var(--accent-blue), var(--accent-purple));
  border-color: transparent;
  box-shadow: var(--shadow-convex-sm);
}

.backend-option:hover:not(.active) {
  transform: translateY(-2px);
  box-shadow: var(--shadow-convex-sm);
}

.backend-label {
  font-size: 0.95rem;
  font-weight: 700;
  color: var(--text-main);
}

.backend-option.active .backend-label {
  color: white;
}

.backend-desc {
  overflow-wrap: anywhere;
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--text-light);
}

.backend-option.active .backend-desc {
  color: rgba(255, 255, 255, 0.8);
}

/* Transitions */
.server-enter-active,
.server-leave-active {
  transition: all 0.3s var(--transition-bounce);
}

.server-enter-from {
  opacity: 0;
  transform: translateX(-20px) scale(0.95);
}

.server-leave-to {
  opacity: 0;
  transform: translateX(20px) scale(0.95);
}

.modal-enter-active,
.modal-leave-active {
  transition: all 0.3s var(--transition-smooth);
}

.modal-enter-from,
.modal-leave-to {
  opacity: 0;
}

.modal-enter-from .modal-content,
.modal-leave-to .modal-content {
  transform: scale(0.9);
}
</style>
