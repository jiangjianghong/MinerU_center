<template>
  <div class="json-viewer">
    <div class="json-toolbar">
      <button class="clay-mini-btn" @click="dl">{{ t('debug.download.json') }}</button>
    </div>
    <div class="json-scroll"><JsonNode :value="data" /></div>
  </div>
</template>

<script setup>
import JsonNode from './JsonNode.vue'
import { downloadText } from '../../utils/download.js'
import { useI18n } from '../../i18n'
const props = defineProps({ data: { default: null }, name: { type: String, default: 'result' } })
const { t } = useI18n()
function dl() { downloadText(`${props.name}.result.json`, JSON.stringify(props.data, null, 2), 'application/json') }
</script>

<style scoped>
.json-viewer { display: flex; flex-direction: column; gap: 12px; }
.json-toolbar { display: flex; justify-content: flex-end; }
.json-scroll { max-height: 60vh; overflow: auto; background: #fff; border-radius: 16px; padding: 16px; box-shadow: var(--shadow-concave); }
.clay-mini-btn { padding: 6px 14px; border: none; border-radius: 12px; background: var(--accent-blue); color: #43658b; font-weight: 700; cursor: pointer; }
</style>
