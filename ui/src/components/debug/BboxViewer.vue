<template>
  <div class="bbox-viewer">
    <div v-if="!hasData" class="empty-hint">{{ t('debug.noBbox') }}</div>
    <template v-else>
      <div class="bbox-toolbar">
        <button class="clay-mini-btn" :disabled="page <= 1" @click="page--">‹</button>
        <span class="page-info">{{ t('debug.pageNav', { cur: page, total: numPages }) }}</span>
        <button class="clay-mini-btn" :disabled="page >= numPages" @click="page++">›</button>
        <span class="legend">
          <span v-for="(c, type) in COLORS" :key="type" class="legend-item">
            <span class="swatch" :style="{ background: c }"></span>{{ type }}
          </span>
        </span>
      </div>
      <div class="canvas-wrap">
        <canvas ref="canvasEl"></canvas>
        <div class="overlay" :style="{ width: canvasW + 'px', height: canvasH + 'px' }">
          <div v-for="(b, i) in pageBoxes" :key="i" class="bbox" :style="boxStyle(b)" :title="b.type"></div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import * as pdfjsLib from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { collectBlocks, scaleBbox } from '../../utils/debug.js'
import { useI18n } from '../../i18n'

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl

const COLORS = {
  title: '#ff6b6b', text: '#4dabf7', table: '#51cf66',
  image: '#cc5de8', equation: '#ffa94d', interline_equation: '#ffa94d',
}
const props = defineProps({
  file: { type: Object, default: null },
  middleJson: { type: Object, default: null },
})
const { t } = useI18n()

const canvasEl = ref(null)
const page = ref(1)
const numPages = ref(0)
const canvasW = ref(0)
const canvasH = ref(0)
let pdfDoc = null
let renderToken = 0
let renderTask = null

const blocks = computed(() => (props.middleJson ? collectBlocks(props.middleJson) : []))
const hasData = computed(() => !!props.file && blocks.value.length > 0)
const pageBoxes = computed(() => blocks.value.filter((b) => b.page_idx === page.value - 1 && b.page_size))

function colorFor(type) { return COLORS[type] || '#868e96' }
function boxStyle(b) {
  const r = scaleBbox(b.bbox, b.page_size, canvasW.value, canvasH.value)
  return { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px', borderColor: colorFor(b.type) }
}

async function loadPdf() {
  if (!props.file) return
  const buf = await props.file.arrayBuffer()
  await destroyPdf()
  pdfDoc = await pdfjsLib.getDocument({ data: buf }).promise
  numPages.value = pdfDoc.numPages
  page.value = 1
  await renderPage()
}

async function renderPage() {
  if (!pdfDoc || !canvasEl.value) return
  const token = ++renderToken
  if (renderTask) { try { renderTask.cancel() } catch (e) { /* ignore */ } renderTask = null }
  const pdfPage = await pdfDoc.getPage(page.value)
  const viewport = pdfPage.getViewport({ scale: 1.5 })
  if (token !== renderToken) return
  const canvas = canvasEl.value
  const ctx = canvas.getContext('2d')
  canvas.width = viewport.width
  canvas.height = viewport.height
  canvasW.value = viewport.width
  canvasH.value = viewport.height
  renderTask = pdfPage.render({ canvasContext: ctx, viewport })
  try {
    await renderTask.promise
  } catch (e) {
    /* render cancelled by a newer page/document */
  } finally {
    if (token === renderToken) renderTask = null
  }
}

async function destroyPdf() {
  if (renderTask) { try { renderTask.cancel() } catch (e) { /* ignore */ } renderTask = null }
  if (pdfDoc) {
    const doc = pdfDoc
    pdfDoc = null
    try { await doc.destroy() } catch (e) { /* ignore */ }
  }
}

watch(() => props.file, loadPdf)
watch(page, renderPage)
onMounted(loadPdf)
onUnmounted(destroyPdf)
</script>

<style scoped>
.bbox-viewer { display: flex; flex-direction: column; gap: 12px; }
.bbox-toolbar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.page-info { font-weight: 700; }
.legend { display: flex; gap: 10px; flex-wrap: wrap; margin-left: auto; }
.legend-item { display: flex; align-items: center; gap: 4px; font-size: 0.75rem; color: var(--text-light); }
.swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
.canvas-wrap { position: relative; overflow: auto; max-height: 70vh; border-radius: 16px; box-shadow: var(--shadow-concave); background: #fff; }
.canvas-wrap canvas { display: block; }
.overlay { position: absolute; top: 0; left: 0; pointer-events: none; }
.bbox { position: absolute; border: 2px solid; border-radius: 2px; }
.clay-mini-btn { padding: 4px 14px; border: none; border-radius: 10px; background: var(--accent-blue); color: #43658b; font-weight: 700; cursor: pointer; }
.clay-mini-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.empty-hint { padding: 40px; text-align: center; color: var(--text-light); }
</style>
