<script setup>
import { computed, onMounted, ref } from 'vue'
import { FormNodes, formSection, Icon } from './form.js'
import { readForm } from './api.js'

const props = defineProps({ api: { type: [Object, Function], required: true }, pluginId: String, initialConfig: Object })
const emit = defineEmits(['switch', 'save', 'close', 'layout'])
const initial = props.initialConfig || {}
const form = ref([]), model = ref({ ...initial }), base = ref({ ...initial }), error = ref('')
const settings = computed(() => formSection(form.value, false))
const dirty = computed(() => JSON.stringify(base.value) !== JSON.stringify(model.value))
onMounted(async () => {
  emit('layout', { maxWidth: '62rem' })
  try {
    const data = await readForm(props.api, props.pluginId || 'SeasonWatch', '插件设置')
    form.value = data.conf
    model.value = { ...data.model }
    base.value = { ...model.value }
  } catch (e) { error.value = e.message || '读取设置失败' }
})
function move(event) {
  if (!dirty.value || window.confirm('设置尚未保存，确定离开？')) emit(event)
}
</script>

<template>
  <section class="sw-shell sw-config-shell">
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
      <button type="button" class="sw-primary" @click="emit('save', { ...model })">保存设置</button>
    </footer>
  </section>
</template>
