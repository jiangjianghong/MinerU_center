<template>
  <Teleport to="body">
    <Transition name="modal">
      <div v-if="visible" class="modal-overlay" @click.self="close">
        <div class="modal-content">
          <!-- Modal Header -->
          <div class="modal-header">
            <div class="modal-title">
              <span class="title-icon">📊</span>
              <span>{{ t('instances.statusTitle') }}</span>
            </div>
            <div class="header-actions">
              <button class="icon-btn" @click="refreshNow" :title="t('common.refresh')">
                ↻
              </button>
              <button class="close-btn" @click="close">×</button>
            </div>
          </div>

          <!-- Modal Body -->
          <div class="modal-body">
            <!-- Summary Strip -->
            <div class="summary-grid">
              <div class="summary-card slots">
                <div class="summary-label">{{ t('instances.slotUtilization') }}</div>
                <div class="summary-value">
                  {{ usedSlots }}<span class="summary-den">/{{ totalSlots }}</span>
                  <span class="summary-pct">{{ slotUsagePercent }}%</span>
                </div>
                <div class="mini-progress">
                  <div class="mini-progress-fill" :style="{ width: slotUsagePercent + '%' }"></div>
                </div>
              </div>

              <div class="summary-card busy">
                <div class="summary-label">{{ t('instances.statusRunning') }}</div>
                <div class="summary-value">{{ busyCount }}</div>
                <div class="summary-sub">{{ t('stats.idle') }} {{ idleCount }}</div>
              </div>

              <div class="summary-card queue">
                <div class="summary-label">{{ t('stats.pending') }}</div>
                <div class="summary-value">{{ stats.queue.pending }}</div>
                <div class="summary-sub">{{ t('stats.running') }} {{ stats.queue.running }}</div>
              </div>

              <div class="summary-card health">
                <div class="summary-label">{{ t('stats.offline') }} / {{ t('stats.disabled') }}</div>
                <div class="summary-value">
                  {{ offlineCount }}<span class="summary-den"> / {{ disabledCount }}</span>
                </div>
                <div class="summary-sub">{{ t('instances.nodeCount', { n: instances.length }) }}</div>
              </div>
            </div>

            <!-- Status Filter Tabs -->
            <div class="filter-tabs">
              <button
                v-for="tab in filterTabs"
                :key="tab.key"
                type="button"
                class="filter-pill"
                :class="{ active: activeFilter === tab.key }"
                @click="activeFilter = tab.key"
              >
                <span>{{ tab.label }}</span>
                <span class="filter-count">{{ tab.count }}</span>
              </button>
            </div>

            <!-- Empty -->
            <div v-if="filteredInstances.length === 0" class="empty-state">
              <span class="empty-icon">🖥️</span>
              <span>{{ t('instances.noInstances') }}</span>
            </div>

            <!-- Node Cards Grid -->
            <div v-else class="nodes-grid">
              <div
                v-for="(inst, idx) in filteredInstances"
                :key="inst.id"
                class="node-card"
                :class="[nodeStateClass(inst)]"
              >
                <div class="node-accent" :class="[nodeStateClass(inst)]"></div>

                <div class="node-header">
                  <div class="node-title-wrap">
                    <span class="node-idx">#{{ String(idx + 1).padStart(2, '0') }}</span>
                    <span class="node-name" :title="inst.name">{{ inst.name }}</span>
                  </div>
                  <span class="status-pill" :class="[nodeStateClass(inst)]">
                    {{ statusText(inst) }}
                  </span>
                </div>

                <div class="node-url" :title="inst.url">{{ inst.url }}</div>

                <div class="node-chips">
                  <span class="chip">{{ inst.backend || 'auto' }}</span>
                  <span class="chip">{{ protocolText(inst.protocol) }}</span>
                  <span class="chip">P{{ inst.schedule_priority ?? 0 }}</span>
                </div>

                <!-- Concurrency Slots -->
                <div class="slots-section">
                  <div class="slots-header">
                    <span class="slots-label">{{ t('instances.activeSlots') }}</span>
                    <span class="slots-ratio">
                      {{ activeCount(inst) }}/{{ inst.max_concurrency || 1 }}
                    </span>
                  </div>

                  <div v-if="(inst.max_concurrency || 1) <= 16" class="slots-pills">
                    <div
                      v-for="slotIndex in (inst.max_concurrency || 1)"
                      :key="slotIndex"
                      class="slot-pill"
                      :class="{ occupied: slotIndex <= activeCount(inst) }"
                      :title="`Slot ${slotIndex}`"
                    ></div>
                  </div>
                  <div v-else class="slots-bar-track">
                    <div
                      class="slots-bar-fill"
                      :style="{ width: instUtilization(inst) + '%' }"
                    ></div>
                  </div>
                </div>

                <!-- Active Tasks List -->
                <div class="active-tasks-box">
                  <div v-if="nodeTasks(inst).length === 0" class="no-tasks">
                    {{ t('instances.noRunningTasks') }}
                  </div>
                  <div v-else class="tasks-list">
                    <div
                      v-for="task in nodeTasks(inst)"
                      :key="task.id"
                      class="active-task-row"
                    >
                      <div class="task-row-main">
                        <span class="task-file" :title="task.file_name || task.id">
                          📄 {{ task.file_name || task.id.slice(0, 12) }}
                        </span>
                        <div class="task-row-sub">
                          <span v-if="task.request_url" class="task-sub-item">
                            {{ task.request_url }}
                          </span>
                          <span v-if="task.priority != null" class="task-sub-item">
                            P{{ task.priority }}
                          </span>
                          <span class="task-sub-item elapsed">
                            ⏱ {{ formatElapsed(task.started_at || task.created_at) }}
                          </span>
                        </div>
                      </div>
                      <button
                        type="button"
                        class="task-cancel-btn"
                        :title="t('instances.cancelRunningTask')"
                        @click="cancelRunningTask(task.id)"
                      >
                        ×
                      </button>
                    </div>
                  </div>
                </div>

                <!-- Footer -->
                <div class="node-footer">
                  <span>
                    {{ t('instances.statsSummary', { total: inst.total_tasks ?? 0, failed: inst.failed_tasks ?? 0 }) }}
                  </span>
                  <span>
                    {{ t('instances.lastHeartbeat') }}: {{ formatHeartbeat(inst.last_heartbeat) }}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { storeToRefs } from 'pinia'
import { ElMessage } from 'element-plus'
import { useMainStore } from '../stores'
import { useI18n } from '../i18n'

const props = defineProps({
  visible: {
    type: Boolean,
    default: false
  }
})

const emit = defineEmits(['update:visible'])

const store = useMainStore()
const { instances, stats, runningTasks } = storeToRefs(store)
const { t } = useI18n()

const activeFilter = ref('all')
const nowTs = ref(Date.now())
let tickTimer = null

function close() {
  emit('update:visible', false)
}

function handleKeydown(event) {
  if (event.key === 'Escape' && props.visible) {
    close()
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', handleKeydown)
  if (tickTimer) {
    clearInterval(tickTimer)
    tickTimer = null
  }
})

watch(
  () => props.visible,
  (visible) => {
    if (visible) {
      nowTs.value = Date.now()
      store.refreshDashboard({ force: true })
      if (!tickTimer) {
        tickTimer = setInterval(() => {
          nowTs.value = Date.now()
        }, 1000)
      }
    } else if (tickTimer) {
      clearInterval(tickTimer)
      tickTimer = null
    }
  }
)

function refreshNow() {
  store.refreshDashboard({ force: true })
}

function nodeStateClass(inst) {
  if (!inst.enabled) return 'disabled'
  return inst.status || 'offline'
}

function statusText(inst) {
  if (!inst.enabled) return t('instances.statusDisabled')
  switch (inst.status) {
    case 'busy': return t('instances.statusRunning')
    case 'idle': return t('instances.statusIdle')
    default: return t('instances.statusOffline')
  }
}

function protocolText(protocol) {
  if (protocol === 'file_parse') return 'SYNC /file_parse'
  if (protocol === 'async_gateway') return 'Async Gateway'
  return 'MinerU Async'
}

const busyCount = computed(() =>
  instances.value.filter(i => i.enabled && i.status === 'busy').length
)
const idleCount = computed(() =>
  instances.value.filter(i => i.enabled && i.status === 'idle').length
)
const offlineCount = computed(() =>
  instances.value.filter(i => i.enabled && (i.status === 'offline' || i.status === 'error')).length
)
const disabledCount = computed(() =>
  instances.value.filter(i => !i.enabled).length
)

const totalSlots = computed(() =>
  instances.value
    .filter(i => i.enabled && (i.status === 'idle' || i.status === 'busy'))
    .reduce((sum, i) => sum + (i.max_concurrency || 1), 0)
)
const usedSlots = computed(() =>
  instances.value
    .filter(i => i.enabled && (i.status === 'idle' || i.status === 'busy'))
    .reduce((sum, i) => sum + activeCount(i), 0)
)
const slotUsagePercent = computed(() =>
  totalSlots.value > 0 ? Math.min(100, Math.round((usedSlots.value / totalSlots.value) * 100)) : 0
)

const filterTabs = computed(() => [
  { key: 'all', label: t('instances.statusAll'), count: instances.value.length },
  { key: 'busy', label: t('instances.statusRunning'), count: busyCount.value },
  { key: 'idle', label: t('instances.statusIdle'), count: idleCount.value },
  { key: 'offline', label: t('instances.statusOffline'), count: offlineCount.value },
  { key: 'disabled', label: t('instances.statusDisabled'), count: disabledCount.value }
])

const filteredInstances = computed(() => {
  if (activeFilter.value === 'all') return instances.value
  if (activeFilter.value === 'disabled') {
    return instances.value.filter(i => !i.enabled)
  }
  if (activeFilter.value === 'offline') {
    return instances.value.filter(i => i.enabled && (i.status === 'offline' || i.status === 'error'))
  }
  return instances.value.filter(i => i.enabled && i.status === activeFilter.value)
})

function activeCount(inst) {
  const fromField = inst.active_task_count ?? 0
  const fromIds = Array.isArray(inst.active_task_ids) ? inst.active_task_ids.length : 0
  return Math.max(fromField, fromIds)
}

function instUtilization(inst) {
  const maxConc = inst.max_concurrency || 1
  return Math.min(100, Math.round((activeCount(inst) / maxConc) * 100))
}

function nodeTasks(inst) {
  const matched = runningTasks.value.filter(task => task.instance_id === inst.id)
  const matchedIds = new Set(matched.map(task => task.id))
  const fallbackIds = (inst.active_task_ids || []).filter(id => !matchedIds.has(id))
  return [
    ...matched,
    ...fallbackIds.map(id => ({ id, file_name: null, started_at: null, priority: null }))
  ]
}

function normalizeUtc(isoString) {
  return /(?:Z|[+-]\d{2}:\d{2})$/.test(isoString) ? isoString : `${isoString}Z`
}

function formatElapsed(isoString) {
  if (!isoString) return '--'
  const secs = Math.max(0, Math.floor((nowTs.value - new Date(normalizeUtc(isoString)).getTime()) / 1000))
  if (secs < 60) return `${secs}s`
  if (secs < 3600) return `${Math.floor(secs / 60)}m ${secs % 60}s`
  return `${Math.floor(secs / 3600)}h ${Math.floor((secs % 3600) / 60)}m`
}

function formatHeartbeat(isoString) {
  if (!isoString) return '--'
  const secs = Math.max(0, Math.floor((nowTs.value - new Date(normalizeUtc(isoString)).getTime()) / 1000))
  if (secs < 60) return t('time.secondsAgo', { n: secs })
  if (secs < 3600) return t('time.minutesAgo', { n: Math.floor(secs / 60) })
  return t('time.hoursAgo', { n: Math.floor(secs / 3600) })
}

async function cancelRunningTask(taskId) {
  const ok = await store.cancelTask(taskId)
  if (ok) {
    ElMessage.success(t('queue.cancelSuccess'))
  } else {
    ElMessage.error(t('queue.cancelFailed'))
  }
}
</script>

<style scoped>
.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(224, 229, 236, 0.82);
  backdrop-filter: blur(8px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  z-index: 1000;
}

.modal-content {
  width: 94%;
  max-width: 1120px;
  max-height: 90vh;
  background: var(--clay-surface);
  border-radius: 30px;
  border: 2px solid rgba(255, 255, 255, 0.35);
  box-shadow: var(--shadow-convex);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 18px 26px;
  border-bottom: 2px solid rgba(255, 255, 255, 0.25);
  flex-shrink: 0;
}

.modal-title {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 1.15rem;
  font-weight: 800;
  color: var(--text-main);
}

.title-icon {
  font-size: 1.35rem;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.icon-btn,
.close-btn {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  background: var(--clay-surface);
  border: 2px solid rgba(255, 255, 255, 0.25);
  box-shadow: var(--shadow-convex-sm);
  color: var(--text-light);
  font-size: 1.2rem;
  font-weight: 700;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: all 0.2s var(--transition-smooth);
}

.icon-btn:hover {
  background: var(--accent-blue);
  color: #2f4f73;
}

.close-btn:hover {
  background: var(--accent-coral);
  color: #7a4238;
}

.modal-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 22px 26px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

/* Top Summary Cards */
.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.summary-card {
  background: var(--clay-surface);
  border-radius: 20px;
  padding: 14px 18px;
  border: 2px solid rgba(255, 255, 255, 0.28);
  box-shadow: var(--shadow-convex-sm);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.summary-label {
  font-size: 0.78rem;
  font-weight: 700;
  color: var(--text-light);
}

.summary-value {
  font-size: 1.45rem;
  font-weight: 800;
  color: var(--text-main);
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.summary-den {
  font-size: 0.95rem;
  font-weight: 700;
  color: var(--text-light);
}

.summary-pct {
  margin-left: auto;
  font-size: 0.85rem;
  font-weight: 800;
  color: #5a4669;
  background: var(--accent-purple);
  padding: 2px 8px;
  border-radius: 10px;
}

.summary-sub {
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--text-dim);
}

.mini-progress {
  height: 8px;
  border-radius: 6px;
  background: var(--bg-dark);
  box-shadow: var(--shadow-concave);
  overflow: hidden;
  margin-top: 2px;
}

.mini-progress-fill {
  height: 100%;
  border-radius: 6px;
  background: linear-gradient(90deg, var(--accent-blue), var(--accent-purple));
  transition: width 0.3s ease;
}

/* Filter Pills */
.filter-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.filter-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border-radius: 18px;
  border: 2px solid rgba(255, 255, 255, 0.25);
  background: var(--clay-surface);
  box-shadow: var(--shadow-convex-sm);
  color: var(--text-light);
  font-family: 'Nunito', sans-serif;
  font-size: 0.85rem;
  font-weight: 700;
  cursor: pointer;
  transition: all 0.2s ease;
}

.filter-pill.active {
  background: linear-gradient(135deg, var(--accent-blue), var(--accent-purple));
  color: #2f3b52;
  border-color: transparent;
}

.filter-count {
  padding: 2px 7px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.45);
  font-size: 0.75rem;
}

/* Node Cards Grid */
.nodes-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
  gap: 18px;
}

.node-card {
  position: relative;
  background: var(--clay-surface);
  border-radius: 24px;
  border: 2px solid rgba(255, 255, 255, 0.3);
  box-shadow: var(--shadow-convex-sm);
  padding: 18px 18px 14px 22px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow: hidden;
}

.node-card.disabled {
  opacity: 0.72;
}

.node-accent {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 7px;
}

.node-accent.idle { background: var(--accent-green); }
.node-accent.busy { background: var(--accent-purple); }
.node-accent.offline { background: var(--text-dim); }
.node-accent.error { background: var(--accent-coral); }
.node-accent.disabled { background: #b8c1ce; }

.node-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.node-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.node-idx {
  padding: 3px 8px;
  border-radius: 10px;
  background: var(--bg-dark);
  color: var(--text-light);
  font-size: 0.75rem;
  font-weight: 800;
  flex-shrink: 0;
}

.node-name {
  font-size: 1rem;
  font-weight: 800;
  color: var(--text-main);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-pill {
  padding: 4px 10px;
  border-radius: 14px;
  font-size: 0.72rem;
  font-weight: 800;
  flex-shrink: 0;
}

.status-pill.idle { background: var(--accent-green); color: #365f46; }
.status-pill.busy { background: var(--accent-purple); color: #533e63; }
.status-pill.offline,
.status-pill.disabled { background: var(--bg-dark); color: var(--text-dim); }
.status-pill.error { background: var(--accent-coral); color: #7a4238; }

.node-url {
  font-family: monospace;
  font-size: 0.78rem;
  color: var(--text-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.node-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip {
  padding: 3px 9px;
  border-radius: 10px;
  background: var(--bg-dark);
  color: var(--text-light);
  font-size: 0.72rem;
  font-weight: 700;
}

/* Concurrency Slots */
.slots-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.slots-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 0.78rem;
  font-weight: 700;
}

.slots-label {
  color: var(--text-light);
}

.slots-ratio {
  color: var(--text-main);
  font-weight: 800;
}

.slots-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.slot-pill {
  flex: 1 1 16px;
  min-width: 14px;
  max-width: 34px;
  height: 11px;
  border-radius: 6px;
  background: var(--bg-dark);
  box-shadow: var(--shadow-concave);
  transition: all 0.25s ease;
}

.slot-pill.occupied {
  background: linear-gradient(135deg, var(--accent-purple), var(--accent-blue));
  box-shadow: var(--shadow-convex-sm);
}

.slots-bar-track {
  height: 10px;
  border-radius: 6px;
  background: var(--bg-dark);
  box-shadow: var(--shadow-concave);
  overflow: hidden;
}

.slots-bar-fill {
  height: 100%;
  background: linear-gradient(90deg, var(--accent-purple), var(--accent-blue));
  transition: width 0.3s ease;
}

/* Active Tasks */
.active-tasks-box {
  background: var(--bg-dark);
  border-radius: 16px;
  padding: 10px 12px;
  box-shadow: var(--shadow-concave);
  min-height: 52px;
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.no-tasks {
  text-align: center;
  font-size: 0.78rem;
  font-weight: 600;
  color: var(--text-dim);
}

.tasks-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 170px;
  overflow-y: auto;
}

.active-task-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 12px;
  background: var(--clay-surface);
  box-shadow: var(--shadow-convex-sm);
}

.task-row-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.task-file {
  font-size: 0.8rem;
  font-weight: 700;
  color: var(--text-main);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-row-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 0.7rem;
  font-weight: 600;
  color: var(--text-light);
}

.task-sub-item.elapsed {
  color: #533e63;
}

.task-cancel-btn {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  border: none;
  background: var(--bg-dark);
  color: var(--text-light);
  font-weight: 800;
  cursor: pointer;
  flex-shrink: 0;
  transition: all 0.2s ease;
}

.task-cancel-btn:hover {
  background: var(--accent-coral);
  color: #7a4238;
}

.node-footer {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 0.72rem;
  font-weight: 600;
  color: var(--text-dim);
  padding-top: 4px;
  border-top: 1px solid rgba(163, 177, 198, 0.25);
}

.empty-state {
  padding: 48px;
  text-align: center;
  color: var(--text-dim);
  font-weight: 700;
  display: flex;
  flex-direction: column;
  gap: 10px;
  align-items: center;
}

.empty-icon {
  font-size: 2.4rem;
}

@media (max-width: 900px) {
  .summary-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .nodes-grid {
    grid-template-columns: 1fr;
  }
}

.modal-enter-active,
.modal-leave-active {
  transition: all 0.25s ease;
}

.modal-enter-from,
.modal-leave-to {
  opacity: 0;
}
</style>
