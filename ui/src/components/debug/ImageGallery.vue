<template>
  <div v-if="entries.length" class="gallery">
    <div v-for="[key, val] in entries" :key="key" class="img-card">
      <img :src="toUri(val)" :alt="key" loading="lazy" />
      <div class="img-foot">
        <span class="img-name" :title="key">{{ shortName(key) }}</span>
        <button class="clay-mini-btn" @click="dl(key, val)">{{ t('debug.download.image') }}</button>
      </div>
    </div>
  </div>
  <div v-else class="empty-hint">{{ t('debug.noImages') }}</div>
</template>

<script setup>
import { computed } from 'vue'
import { imageToDataUri } from '../../utils/debug.js'
import { downloadDataUri } from '../../utils/download.js'
import { useI18n } from '../../i18n'

const props = defineProps({ images: { type: Object, default: () => ({}) } })
const { t } = useI18n()
const entries = computed(() => Object.entries(props.images || {}))
function toUri(v) { return imageToDataUri(v) }
function shortName(k) { return k.split('/').pop() }
function dl(k, v) { downloadDataUri(shortName(k), imageToDataUri(v)) }
</script>

<style scoped>
.gallery { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; }
.img-card { background: var(--clay-surface); border-radius: 16px; padding: 10px; box-shadow: var(--shadow-convex-sm); }
.img-card img { width: 100%; border-radius: 10px; display: block; background: #fff; }
.img-foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 8px; }
.img-name { font-size: 0.75rem; color: var(--text-light); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.empty-hint { padding: 40px; text-align: center; color: var(--text-light); }
.clay-mini-btn { padding: 4px 10px; border: none; border-radius: 10px; background: var(--accent-green); color: #3d6b4f; font-weight: 700; cursor: pointer; }
</style>
