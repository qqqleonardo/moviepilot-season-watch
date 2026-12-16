<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { FormNodes, formSection, Icon, StyleSheet } from './form.js'
import { readForm, readRecords, saveList } from './api.js'

const props = defineProps({ api: { type: [Object, Function], required: true }, pluginId: String, show_switch: { type: Boolean, default: true } })
const emit = defineEmits(['switch', 'close', 'layout'])
const model = ref({}), form = ref([]), base = ref({}), loading = ref(true), saving = ref(false), error = ref(''), notice = ref('')
const records = ref(null), showRecords = ref(false), recordsLoading = ref(false)
let recordsRequest = 0
const pluginId = computed(() => props.pluginId || 'SeasonWatch')
const fetchList = () => readForm(props.api, pluginId.value, '监控名单')
const monitoring = computed(() => formSection(form.value, true))
const monitoringKey = key => key === 'catalog_approved' || /^follow_[1-9][0-9]{0,11}$/.test(key)
const changes = computed(() => Object.fromEntries(Object.entries(model.value).filter(([k,v]) => monitoringKey(k) && base.value[k] !== v)))
const dirty = computed(() => Object.keys(changes.value).length > 0)
const windowConfirm = () => window.confirm('重新读取会放弃未保存的名单改动，是否继续？')
let alive = true
onUnmounted(() => { alive = false })

function reset(data) {
  const saved = { ...data.model }
  form.value = data.conf
  model.value = { ...saved }
  base.value = saved
}

async function load() {
  loading.value = true
  error.value = ''
  try { const data = await fetchList(); if (alive) reset(data) }
  catch (e) { if (alive) error.value = e.message || '读取监控名单失败' }
  finally { if (alive) loading.value = false }
}

async function save() {
  if (!dirty.value || saving.value) return
  const patch = changes.value
  saving.value = true
  error.value = ''; notice.value = ''
  try {
    const latest = await fetchList()
    if (!alive) return
    const current = latest.model
    if (['catalog_paths', 'catalog_enabled', 'catalog_approved', 'catalog_subscriptions', 'catalog_auto_new'].some(k => base.value[k] !== current[k])) {
      throw Error('监控范围已变更，请刷新名单后重新操作')
    }
    if (patch.catalog_approved !== undefined) {
      const confirmation = latest.conf.flatMap(row => row.content || []).flatMap(col => col.content || [])
        .find(node => node.props?.model === 'catalog_approved')
      if (!confirmation || patch.catalog_approved !== confirmation.props.trueValue) {
        throw Error('候选名单已变化，请刷新后再确认')
      }
    }
    await saveList(props.api, pluginId.value, { ...current, ...patch })
    if (!alive) return
    const saved = await fetchList()
    if (!alive) return
    reset(saved)
    records.value = null
    notice.value = '已保存监控名单'
  } catch (e) { if (alive) error.value = e.message || '保存名单失败' }
  finally { if (alive) saving.value = false }
}

function move(event) {
  if (!saving.value && (!dirty.value || window.confirm('监控名单改动尚未保存，确定离开？'))) emit(event)
}

async function loadRecords() {
  const token = ++recordsRequest
  recordsLoading.value = true
  try {
    const page = await readRecords(props.api, pluginId.value)
    if (alive && token === recordsRequest) records.value = page
  } catch (e) {
    if (alive && token === recordsRequest) {
      if (!records.value) showRecords.value = false
      error.value = e.message || '读取巡检记录失败'
    }
  } finally {
    if (alive && token === recordsRequest) recordsLoading.value = false
  }
}

async function openRecords() {
  showRecords.value = !showRecords.value
  if (!showRecords.value) return
  await loadRecords()
}

onMounted(() => { emit('layout', { maxWidth: '82rem' }); load() })
</script>

<template>
  <section class="sw-shell sw-page-shell">
    <StyleSheet />
    <header class="sw-header">
      <h2 class="sw-title">剧集新季追订</h2>
      <div class="sw-actions">
        <button type="button" class="sw-action-btn" :class="{ 'is-active': showRecords }" title="巡检记录" aria-label="巡检记录" @click="openRecords"><Icon name="history" /><span>巡检记录</span></button>
        <button v-if="show_switch" type="button" class="sw-action-btn" title="插件设置" aria-label="插件设置" :disabled="saving" @click="move('switch')"><Icon name="cog-outline" /><span>设置</span></button>
        <button type="button" class="sw-icon sw-icon-close" title="关闭" aria-label="关闭" :disabled="saving" @click="move('close')"><Icon name="close" /></button>
      </div>
    </header>
    <div class="sw-body">
      <p v-if="loading" class="sw-status" role="status">正在读取剧集…</p>
      <div v-if="error" class="sw-error-banner" role="alert">
        <span class="sw-error">{{ error }}</span>
        <div class="sw-error-actions">
          <button v-if="!loading && !saving" type="button" class="sw-secondary" @click="!dirty || windowConfirm() ? load() : undefined">重新读取</button>
          <button v-if="!form.length" type="button" class="sw-secondary" @click="move('close')">关闭</button>
        </div>
      </div>
      <aside v-if="showRecords" class="sw-records" aria-label="巡检记录">
        <div class="sw-records-header">
          <span>巡检记录</span>
          <button type="button" class="sw-secondary" :disabled="recordsLoading" @click="loadRecords">{{ recordsLoading ? '刷新中…' : '刷新' }}</button>
        </div>
        <p v-if="!records" class="sw-status" role="status">正在读取巡检记录…</p>
        <FormNodes v-else :nodes="records" :model="{}" />
      </aside>
      <fieldset v-if="form.length && !loading" class="sw-list" :disabled="saving">
        <FormNodes :nodes="monitoring" :model="model" />
      </fieldset>
    </div>
    <footer v-if="dirty || notice" class="sw-footer">
      <span class="sw-footer-status" :class="dirty ? 'is-dirty' : 'is-notice'" role="status">{{ dirty ? '名单有未保存的修改' : notice }}</span>
      <button v-if="dirty" type="button" class="sw-primary" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存名单' }}</button>
    </footer>
  </section>
</template>
