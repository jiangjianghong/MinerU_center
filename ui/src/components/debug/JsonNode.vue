<template>
  <div class="json-node">
    <details v-if="isObject" open>
      <summary>
        <span v-if="label !== null" class="json-key">{{ label }}:</span>
        <span class="json-type">{{ typeLabel }}</span>
      </summary>
      <div class="json-children">
        <JsonNode v-for="(v, k) in value" :key="k" :label="String(k)" :value="v" />
      </div>
    </details>
    <div v-else class="json-leaf">
      <span v-if="label !== null" class="json-key">{{ label }}:</span>
      <span class="json-val" :class="valClass">{{ display }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
const props = defineProps({ label: { default: null }, value: { default: null } })
const isObject = computed(() => props.value !== null && typeof props.value === 'object')
const typeLabel = computed(() =>
  Array.isArray(props.value) ? `Array(${props.value.length})` : `Object(${Object.keys(props.value || {}).length})`)
const display = computed(() => {
  const v = props.value
  if (typeof v === 'string') return v.length > 200 ? `"${v.slice(0, 200)}…"` : `"${v}"`
  return String(v)
})
const valClass = computed(() => typeof props.value)
</script>

<style scoped>
.json-node { font-family: 'Courier New', monospace; font-size: 0.82rem; }
.json-children { padding-left: 18px; border-left: 1px dashed rgba(163,177,198,0.5); margin-left: 4px; }
.json-key { color: var(--accent-purple); font-weight: 700; margin-right: 4px; }
.json-type { color: var(--text-light); font-size: 0.8rem; }
.json-leaf { padding: 1px 0; word-break: break-all; }
.json-val.string { color: #3d6b4f; }
.json-val.number { color: #43658b; }
.json-val.boolean { color: #8a4860; }
</style>
