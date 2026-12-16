<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { FormNodes, formSection, Icon, StyleSheet } from './form.js'
import { readForm } from './api.js'

const props = defineProps({ api: { type: [Object, Function], required: true }, pluginId: String, initialConfig: Object })
const emit = defineEmits(['switch', 'save', 'close', 'layout'])
const initial = props.initialConfig || {}
const form = ref([]), model = ref({ ...initial }), base = ref({ ...initial }), error = ref('')
const settings = computed(() => formSection(form.value, false))
const normalize = (key, value) => key === 'max_add' && value !== '' && Number.isFinite(Number(value)) ? Number(value) : value
const dirty = computed(() => {
  const keys = new Set([...Object.keys(base.value), ...Object.keys(model.value)])
  for (const key of keys) {
    if (normalize(key, base.value[key]) !== normalize(key, model.value[key])) return true
  }
  return false
})
let alive = true
onUnmounted(() => { alive = false })
onMounted(async () => {
  emit('layout', { maxWidth: '62rem' })
  try {
    const data = await readForm(props.api, props.pluginId || 'SeasonWatch', '插件设置')
    if (!alive) return
    form.value = data.conf
    model.value = { ...data.model }
    base.value = { ...model.value }
  } catch (e) { if (alive) error.value = e.message || '读取设置失败' }
})
function save() {
  const payload = { ...model.value }
  if (payload.max_add !== '' && Number.isFinite(Number(payload.max_add))) {
    payload.max_add = Number(payload.max_add)
  }
  base.value = { ...payload }
  model.value = { ...payload }
  emit('save', payload)
}
function move(event) {
  if (!dirty.value || window.confirm('设置尚未保存，确定离开？')) emit(event)
}
</script>

<template>
  <section class="sw-shell sw-config-shell">
    <StyleSheet />
    <header class="sw-header">
      <div class="sw-actions">
        <button type="button" class="sw-icon sw-icon-back" title="返回监控名单" aria-label="返回监控名单" @click="move('switch')"><Icon name="arrow-left" /></button>
        <h2 class="sw-title">插件设置</h2>
      </div>
      <button type="button" class="sw-icon sw-icon-close" title="关闭" aria-label="关闭" @click="move('close')"><Icon name="close" /></button>
    </header>
    <div class="sw-body">
      <p v-if="error" class="sw-error-banner sw-error" role="alert">{{ error }}</p>
      <p v-else-if="!form.length" class="sw-status" role="status">正在读取设置…</p>
      <FormNodes v-else :nodes="settings" :model="model" />
    </div>
    <footer v-if="form.length" class="sw-footer">
      <span class="sw-footer-hint">书签和候选确认请返回监控名单操作。</span>
      <button type="button" class="sw-primary" @click="save">保存设置</button>
    </footer>
  </section>
</template>
