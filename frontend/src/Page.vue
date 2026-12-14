<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { FormNodes, formSection } from './form.js'

const props = defineProps({ api: { type: [Object, Function], required: true }, pluginId: String, show_switch: { type: Boolean, default: true } })
const emit = defineEmits(['switch', 'close', 'layout'])
const model = ref({}), form = ref([]), base = ref({}), loading = ref(true), saving = ref(false), error = ref(''), notice = ref('')
const records = ref(null), showRecords = ref(false)
const formPath = () => `plugin/form/${encodeURIComponent(props.pluginId || 'SeasonWatch')}`
const monitoring = computed(() => formSection(form.value, true))
const monitoringKey = key => key === 'catalog_approved' || /^follow_[1-9][0-9]{0,11}$/.test(key)
const changes = computed(() => Object.fromEntries(Object.entries(model.value).filter(([k,v]) => monitoringKey(k) && base.value[k] !== v)))
const dirty = computed(() => Object.keys(changes.value).length > 0)
const windowConfirm = () => window.confirm('重新读取会放弃未保存的名单改动，是否继续？')
let alive = true
onUnmounted(() => { alive = false })

function reset(data) {
  if (!Array.isArray(data?.conf) || !data.model) throw Error('未能读取监控名单')
  const saved = { ...data.model }
  form.value = data.conf
  model.value = { ...saved }
  base.value = saved
}

async function load() {
  loading.value = true
  error.value = ''
  try { const data = await props.api.get(formPath()); if (alive) reset(data) }
  catch (e) { if (alive) error.value = e.message || '读取监控名单失败' }
  finally { if (alive) loading.value = false }
}

async function save() {
  if (!dirty.value || saving.value) return
  const patch = changes.value
  saving.value = true
  error.value = ''; notice.value = ''
  try {
    const latest = await props.api.get(formPath())
    if (!alive) return
    const current = latest?.model
    if (!current || !Array.isArray(latest.conf)) throw Error('未能读取最新名单，请重试')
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
    const data = await props.api.put(`plugin/${encodeURIComponent(props.pluginId || 'SeasonWatch')}`, { ...current, ...patch })
    if (data?.success === false) throw Error(data.message || '保存失败')
    if (!alive) return
    const saved = await props.api.get(formPath())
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

async function openRecords() {
  showRecords.value = !showRecords.value
  if (!showRecords.value || records.value) return
  try {
    const data = await props.api.get(`plugin/page/${encodeURIComponent(props.pluginId || 'SeasonWatch')}`)
    if (alive) records.value = data?.page || []
  } catch (e) { if (alive) error.value = e.message || '读取巡检记录失败' }
}

onMounted(() => { emit('layout', { maxWidth: '82rem' }); load() })
</script>

<template>
  <section class="sw-shell">
    <header class="sw-header">
      <h2>剧集新季追订</h2>
      <div class="sw-actions">
        <button type="button" class="sw-icon" title="巡检记录" aria-label="巡检记录" @click="openRecords"><span class="mdi mdi-history" aria-hidden="true" /></button>
        <button v-if="show_switch" type="button" class="sw-icon" title="插件设置" aria-label="插件设置" :disabled="saving" @click="move('switch')"><span class="mdi mdi-cog-outline" aria-hidden="true" /></button>
        <button type="button" class="sw-icon" title="关闭" aria-label="关闭" :disabled="saving" @click="move('close')"><span class="mdi mdi-close" aria-hidden="true" /></button>
      </div>
    </header>
    <div class="sw-body">
      <p v-if="loading" role="status">正在读取剧集…</p>
      <p v-if="error" class="sw-error" role="alert">{{ error }} <button type="button" @click="move('close')" v-if="!form.length">关闭</button></p>
      <button v-if="error && !loading && !saving" type="button" @click="!dirty || windowConfirm() ? load() : undefined">重新读取</button>
      <aside v-if="showRecords" class="sw-records" aria-label="巡检记录">
        <p v-if="!records" role="status">正在读取巡检记录…</p>
        <FormNodes v-else :nodes="records" :model="{}" />
      </aside>
      <fieldset v-if="form.length && !loading" class="sw-list" :disabled="saving">
        <FormNodes :nodes="monitoring" :model="model" />
      </fieldset>
    </div>
    <footer v-if="dirty || notice" class="sw-footer">
      <span role="status">{{ dirty ? '名单有未保存的修改' : notice }}</span>
      <button v-if="dirty" type="button" class="sw-primary" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存名单' }}</button>
    </footer>
  </section>
</template>
