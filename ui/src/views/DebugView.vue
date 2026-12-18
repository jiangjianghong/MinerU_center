<template>
  <div class="debug-view">
    <header class="clay-header">
      <div class="logo-container">
        <div class="logo-icon">🐞</div>
        <div class="logo-text"><h1>{{ t('debug.title') }}</h1><p>{{ t('debug.subtitle') }}</p></div>
      </div>
      <div class="header-right">
        <button class="clay-btn-icon" @click="toggleLocale">{{ locale === 'zh' ? '中' : 'EN' }}</button>
        <button class="clay-btn-icon" @click="store.setView('dashboard')" :title="t('debug.backToDashboard')">←</button>
      </div>
    </header>

    <main class="debug-main">
      <section class="left">
        <UploadPanel
          :status="status"
          :position="position"
          :progress="progress"
          :error="error"
          :instances="instances"
          :max-upload-bytes="config.max_upload_bytes"
          :instance-name="executedInstanceName"
          @submit="onSubmit"
          @refresh-instances="store.fetchInstances()"
        />
      </section>
      <section class="right clay-card">
        <div v-if="!result" class="empty-state">{{ error || t('debug.empty') }}</div>
        <template v-else>
          <div class="tabs">
            <button v-for="tab in tabs" :key="tab.key" class="tab" :class="{ active: activeTab === tab.key }" @click="activeTab = tab.key">{{ tab.label }}</button>
          </div>
          <div class="tab-body">
            <MarkdownPreview v-if="activeTab === 'markdown'" :md-content="result.md_content" :images="images" :name="stem" />
            <ImageGallery v-else-if="activeTab === 'images'" :images="images" />
            <BboxViewer v-else-if="activeTab === 'bbox'" :file="file" :middle-json="result.middle_json" />
            <JsonViewer v-else :data="rawResult" :name="stem" />
          </div>
        </template>
      </section>
    </main>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { storeToRefs } from 'pinia'
import { useMainStore } from '../stores'
import { useI18n } from '../i18n'
import { debugApi } from '../api'
import { extractResult, buildDebugForm } from '../utils/debug.js'
import UploadPanel from '../components/debug/UploadPanel.vue'
import MarkdownPreview from '../components/debug/MarkdownPreview.vue'
import ImageGallery from '../components/debug/ImageGallery.vue'
import BboxViewer from '../components/debug/BboxViewer.vue'
import JsonViewer from '../components/debug/JsonViewer.vue'

const store = useMainStore()
const { instances, config } = storeToRefs(store)
const { t, locale, toggleLocale } = useI18n()

const status = ref('idle')
const position = ref(null)
const progress = ref(0)
const error = ref(null)
const executedInstanceName = ref(null)
const file = ref(null)
const rawResult = ref(null)
const activeTab = ref('markdown')
let pollTimer = null
let currentTaskId = null

const result = computed(() => (rawResult.value ? extractResult(rawResult.value) : null))
const images = computed(() => (result.value && result.value.images) || {})
const stem = computed(() => (file.value ? file.value.name.replace(/\.[^.]+$/, '') : 'result'))
const isPdf = computed(() => !!file.value && file.value.name.toLowerCase().endsWith('.pdf'))
const tabs = computed(() => {
  const r = result.value
  const list = []
  if (r && r.md_content != null) list.push({ key: 'markdown', label: t('debug.tabs.markdown') })
  if (Object.keys(images.value).length) list.push({ key: 'images', label: t('debug.tabs.images') })
  if (isPdf.value && r && r.middle_json) list.push({ key: 'bbox', label: t('debug.tabs.bbox') })
  list.push({ key: 'json', label: t('debug.tabs.json') })
  return list
})

function stopPoll() { if (pollTimer) { clearTimeout(pollTimer); pollTimer = null } }

async function onSubmit({ file: f, options }) {
  stopPoll()
  file.value = f
  rawResult.value = null; error.value = null; position.value = null; progress.value = 0; executedInstanceName.value = null
  status.value = 'uploading'; activeTab.value = 'markdown'
  try {
    const resp = await debugApi.create(buildDebugForm(f, options), (e) => {
      if (e.total) progress.value = Math.round((e.loaded / e.total) * 100)
    })
    currentTaskId = resp.data.task_id
    status.value = resp.data.status || 'pending'
    position.value = resp.data.position ?? null
    executedInstanceName.value = resp.data.instance_name ?? null
    poll()
  } catch (e) {
    status.value = 'failed'
    const code = e?.response?.status
    error.value = code === 429 ? t('debug.errors.queueFull')
      : code === 413 ? t('debug.errors.tooLarge')
      : (code === 400 || code === 404) ? t('debug.errors.instanceUnavailable')
      : t('debug.errors.network')
  }
}

function poll() {
  stopPoll()
  const id = currentTaskId
  pollTimer = setTimeout(async () => {
    if (!currentTaskId || id !== currentTaskId) return
    try {
      const { data } = await debugApi.get(id)
      if (id !== currentTaskId) return
      status.value = data.status
      position.value = data.position ?? null
      if (data.instance_name) executedInstanceName.value = data.instance_name
      if (data.status === 'completed') { rawResult.value = data.result; pickDefaultTab(); return }
      if (['failed', 'timeout', 'cancelled'].includes(data.status)) {
        status.value = 'failed'; error.value = data.error || t('debug.errors.failed'); return
      }
      poll()
    } catch (e) {
      if (id !== currentTaskId) return
      status.value = 'failed'; error.value = t('debug.errors.network')
    }
  }, 1500)
}

function pickDefaultTab() {
  const keys = tabs.value.map((x) => x.key)
  if (!keys.includes(activeTab.value)) activeTab.value = keys[0] || 'json'
}

onMounted(() => {
  store.fetchConfig()
  store.fetchInstances()
})

onUnmounted(stopPoll)
</script>

<style scoped>
.debug-view { min-height: 100vh; display: flex; flex-direction: column; position: relative; z-index: 1; }
.clay-header { display: flex; justify-content: space-between; align-items: center; padding: 16px 32px; background: var(--clay-surface); box-shadow: var(--shadow-convex-sm); position: sticky; top: 0; z-index: 100; }
.logo-container { display: flex; align-items: center; gap: 16px; }
.logo-icon { width: 50px; height: 50px; border-radius: 18px; background: linear-gradient(135deg, var(--accent-pink), var(--accent-purple)); display: flex; align-items: center; justify-content: center; font-size: 1.6rem; }
.logo-text h1 { font-size: 1.4rem; font-weight: 800; margin: 0; }
.logo-text p { font-size: 0.8rem; color: var(--text-light); margin: 0; }
.header-right { display: flex; gap: 12px; }
.clay-btn-icon { width: 46px; height: 46px; border-radius: 50%; background: var(--clay-surface); border: none; box-shadow: var(--shadow-convex-sm); color: var(--text-main); cursor: pointer; font-weight: 700; }
.debug-main { flex: 1; display: grid; grid-template-columns: 380px 1fr; gap: 24px; padding: 24px 32px; max-width: 1600px; margin: 0 auto; width: 100%; }
.right { min-height: 60vh; }
.empty-state { display: flex; align-items: center; justify-content: center; height: 60vh; color: var(--text-light); font-weight: 600; }
.tabs { display: flex; gap: 8px; margin-bottom: 16px; flex-wrap: wrap; }
.tab { padding: 8px 18px; border: none; border-radius: 14px; background: var(--clay-surface); box-shadow: var(--shadow-convex-sm); color: var(--text-light); font-weight: 700; cursor: pointer; }
.tab.active { background: var(--accent-blue); color: #43658b; }
@media (max-width: 1100px) { .debug-main { grid-template-columns: 1fr; } }
</style>
