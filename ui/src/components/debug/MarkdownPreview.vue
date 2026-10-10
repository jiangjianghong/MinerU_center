<template>
  <div class="md-preview">
    <div class="md-toolbar">
      <button class="clay-mini-btn" @click="dl">{{ t('debug.download.md') }}</button>
    </div>
    <div ref="content" class="markdown-body" v-html="html"></div>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick, onMounted } from 'vue'
import MarkdownIt from 'markdown-it'
import renderMathInElement from 'katex/contrib/auto-render'
import 'katex/dist/katex.min.css'
import { rewriteMarkdownImages } from '../../utils/debug.js'
import { downloadText } from '../../utils/download.js'
import { useI18n } from '../../i18n'

const props = defineProps({
  mdContent: { type: String, default: '' },
  images: { type: Object, default: () => ({}) },
  name: { type: String, default: 'result' },
})
const { t } = useI18n()
const md = new MarkdownIt({ html: true, linkify: true })
const content = ref(null)
const html = computed(() => md.render(rewriteMarkdownImages(props.mdContent || '', props.images)))

function renderMath() {
  if (!content.value) return
  try {
    renderMathInElement(content.value, {
      delimiters: [
        { left: '$$', right: '$$', display: true },
        { left: '$', right: '$', display: false },
        { left: '\\(', right: '\\)', display: false },
        { left: '\\[', right: '\\]', display: true },
      ],
      throwOnError: false,
    })
  } catch (e) { /* graceful: leave raw */ }
}

watch(html, async () => { await nextTick(); renderMath() })
onMounted(async () => { await nextTick(); renderMath() })
function dl() { downloadText(`${props.name}.md`, props.mdContent || '', 'text/markdown') }
</script>

<style scoped>
.md-preview { display: flex; flex-direction: column; gap: 12px; }
.md-toolbar { display: flex; justify-content: flex-end; }
.markdown-body { background: #fff; border-radius: 16px; padding: 24px; box-shadow: var(--shadow-concave); overflow-x: auto; line-height: 1.7; }
.markdown-body :deep(img) { max-width: 100%; }
.markdown-body :deep(table) { border-collapse: collapse; }
.markdown-body :deep(td), .markdown-body :deep(th) { border: 1px solid #ddd; padding: 6px 10px; }
.clay-mini-btn { padding: 6px 14px; border: none; border-radius: 12px; background: var(--accent-blue); color: #43658b; font-weight: 700; cursor: pointer; box-shadow: var(--shadow-convex-sm); }
</style>
