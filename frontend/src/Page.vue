<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { FormNodes, formSection, Icon, StyleSheet } from './form.js'
import { readForm, readRecords, saveList } from './api.js'
import { extractMonitoring, filterCards, isCardFollowed } from './catalog.js'

const PAGE_SIZE = 12

const props = defineProps({ api: { type: [Object, Function], required: true }, pluginId: String, show_switch: { type: Boolean, default: true } })
const emit = defineEmits(['switch', 'close', 'layout'])
const model = ref({}), form = ref([]), base = ref({}), loading = ref(true), saving = ref(false), error = ref(''), notice = ref('')
const records = ref(null), showRecords = ref(false), recordsLoading = ref(false)
const searchQuery = ref(''), statusFilter = ref('all'), currentPage = ref(1)
let recordsRequest = 0
const pluginId = computed(() => props.pluginId || 'SeasonWatch')
const fetchList = () => readForm(props.api, pluginId.value, '监控名单')
const monitoring = computed(() => formSection(form.value, true))
const extracted = computed(() => extractMonitoring(monitoring.value))
const allCards = computed(() => extracted.value.cards)
const followedCount = computed(() => allCards.value.filter(card => isCardFollowed(card, model.value)).length)
const unfollowedCount = computed(() => allCards.value.length - followedCount.value)
const filteredCards = computed(() => filterCards(allCards.value, model.value, searchQuery.value, statusFilter.value))
const totalPages = computed(() => Math.max(1, Math.ceil(filteredCards.value.length / PAGE_SIZE)))
const activePage = computed(() => Math.min(Math.max(currentPage.value, 1), totalPages.value))
const visibleCards = computed(() => filteredCards.value.slice((activePage.value - 1) * PAGE_SIZE, activePage.value * PAGE_SIZE))
const isFiltering = computed(() => searchQuery.value.trim() !== '' || statusFilter.value !== 'all')
const pageItems = computed(() => {
  const total = totalPages.value
  const cur = activePage.value
  const nums = [...new Set([1, ...[cur - 1, cur, cur + 1].filter(n => n >= 1 && n <= total), total])].sort((a, b) => a - b)
  return nums.flatMap((n, i) => [i > 0 && n - nums[i - 1] > 1 ? '…' : null, n]).filter(Boolean)
})
const monitoringKey = key => key === 'catalog_approved' || /^follow_[1-9][0-9]{0,11}$/.test(key)
const changes = computed(() => Object.fromEntries(Object.entries(model.value).filter(([k,v]) => monitoringKey(k) && base.value[k] !== v)))
const changeCount = computed(() => Object.keys(changes.value).length)
const dirty = computed(() => changeCount.value > 0)
const windowConfirm = () => window.confirm('重新读取会放弃未保存的名单改动，是否继续？')
let alive = true
onUnmounted(() => { alive = false })
watch([searchQuery, statusFilter], () => { currentPage.value = 1 })

function reset(data) {
  const saved = { ...data.model }
  form.value = data.conf
  model.value = { ...saved }
  base.value = saved
}

function toggleCard(card, checked) {
  const trueValue = card.bookmarkProps?.trueValue ?? true
  const falseValue = card.bookmarkProps?.falseValue ?? false
  model.value[card.key] = checked ? trueValue : falseValue
}

function clearFilters() {
  searchQuery.value = ''
  statusFilter.value = 'all'
  currentPage.value = 1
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
        <FormNodes v-if="extracted.before.length" :nodes="extracted.before" :model="model" />

        <template v-if="allCards.length">
          <div class="sw-toolbar">
            <label class="sw-search">
              <Icon name="search" />
              <input
                v-model="searchQuery"
                type="search"
                placeholder="搜索剧名或 TMDB ID…"
                aria-label="搜索剧名或 TMDB ID"
              />
              <button v-if="searchQuery" type="button" class="sw-search-clear" title="清空搜索" aria-label="清空搜索" @click="searchQuery = ''">
                <Icon name="close" />
              </button>
            </label>
            <div class="sw-filter-group" role="tablist" aria-label="监控状态筛选">
              <button type="button" class="sw-filter-pill" :class="{ 'is-active': statusFilter === 'all' }" @click="statusFilter = 'all'">
                全部 <span class="sw-filter-count">{{ allCards.length }}</span>
              </button>
              <button type="button" class="sw-filter-pill" :class="{ 'is-active': statusFilter === 'followed' }" @click="statusFilter = 'followed'">
                已监控 <span class="sw-filter-count">{{ followedCount }}</span>
              </button>
              <button type="button" class="sw-filter-pill" :class="{ 'is-active': statusFilter === 'unfollowed' }" @click="statusFilter = 'unfollowed'">
                未监控 <span class="sw-filter-count">{{ unfollowedCount }}</span>
              </button>
            </div>
          </div>

          <div v-if="visibleCards.length" class="sw-row sw-card-grid">
            <div v-for="card in visibleCards" :key="card.key" class="sw-col sw-tile">
              <article class="sw-card sw-show-card" :class="isCardFollowed(card, model) ? 'is-followed' : 'is-unfollowed'">
                <div class="sw-show-poster">
                  <FormNodes :nodes="[card.posterNode]" :model="{}" />
                </div>
                <div class="sw-show-main">
                  <div class="sw-show-info">
                    <h4 class="sw-show-title" :title="card.title">{{ card.title }}</h4>
                    <p class="sw-show-lib" :class="{ 'is-empty': card.library.empty }" :title="card.library.title">{{ card.library.text }}</p>
                    <div v-if="card.details.length" class="sw-show-tags">
                      <span v-for="tag in card.details" :key="tag" class="sw-tag">{{ tag }}</span>
                    </div>
                  </div>
                  <div class="sw-show-foot">
                    <span v-if="card.start.text" class="sw-start-badge" :title="card.start.title">{{ card.start.text }}</span>
                    <label class="sw-check sw-bookmark" :class="{ 'is-checked': isCardFollowed(card, model) }">
                      <input
                        type="checkbox"
                        :checked="isCardFollowed(card, model)"
                        :aria-label="card.bookmarkProps['aria-label'] || `${card.title}：监控新季`"
                        @change="e => toggleCard(card, e.target.checked)"
                      />
                      <Icon name="bookmark" :filled="isCardFollowed(card, model)" />
                      <span>{{ isCardFollowed(card, model) ? '已监控' : '未监控' }}</span>
                    </label>
                  </div>
                </div>
              </article>
            </div>
          </div>
          <div v-else class="sw-empty-search">
            <p>没有找到匹配的剧集{{ searchQuery.trim() ? `（“${searchQuery.trim()}”）` : '' }}</p>
            <button type="button" class="sw-secondary" @click="clearFilters">清空筛选</button>
          </div>

          <div class="sw-pagination-wrap">
            <nav v-if="totalPages > 1" class="sw-pages" aria-label="剧集监控名单分页">
              <button type="button" :disabled="activePage === 1" aria-label="上一页" @click="currentPage = activePage - 1">‹</button>
              <template v-for="(item, idx) in pageItems" :key="`${item}-${idx}`">
                <span v-if="item === '…'">…</span>
                <button v-else type="button" :aria-current="item === activePage ? 'page' : undefined" @click="currentPage = item">{{ item }}</button>
              </template>
              <button type="button" :disabled="activePage === totalPages" aria-label="下一页" @click="currentPage = activePage + 1">›</button>
            </nav>
            <p class="sw-list-summary">
              <template v-if="isFiltering">筛选命中 {{ filteredCards.length }} / 共 {{ allCards.length }} 部</template>
              <template v-else>共 {{ allCards.length }} 部<template v-if="totalPages > 1"> · 每页 {{ PAGE_SIZE }} 部</template></template>
            </p>
          </div>
        </template>

        <div v-if="extracted.after.length" class="sw-after-section">
          <FormNodes :nodes="extracted.after" :model="model" />
        </div>
      </fieldset>
    </div>
    <footer v-if="dirty || notice" class="sw-footer">
      <span class="sw-footer-status" :class="dirty ? 'is-dirty' : 'is-notice'" role="status">{{ dirty ? `名单有 ${changeCount} 项未保存的修改` : notice }}</span>
      <button v-if="dirty" type="button" class="sw-primary" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存名单' }}</button>
    </footer>
  </section>
</template>
