<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { client } from './api.js'
import { Styles, Icon, labels, poster, posterProxy } from './ui.js'

const props = defineProps({ api: { type: [Object, Function], required: true }, pluginId: String, show_switch: { type: Boolean, default: true } })
const emit = defineEmits(['switch', 'close', 'layout'])
const api = client(props.api, props.pluginId || 'ThemeMusic')
const data = ref(null), loading = ref(false), error = ref(''), note = ref(''), pending = ref(false)
const page = ref(1), search = ref(''), filter = ref('all'), kind = ref('all'), posterStage = ref({})
const localPosters = ref({}), localPosterFailed = ref({})
const editId = ref(''), link = ref(''), localAudio = ref(''), audioTitle = ref(''), audioId = ref(''), audioLoading = ref(false), audioEl = ref(null)
const busy = computed(() => pending.value || data.value?.progress.busy)
let timer, alive = true, request = 0, audioRequest = 0, posterRequest = 0

function clearLocalPosters(keepIds = null) {
  const next = {}
  for (const [id, url] of Object.entries(localPosters.value)) {
    if (keepIds && keepIds.has(id)) next[id] = url
    else URL.revokeObjectURL(url)
  }
  localPosters.value = next
}

async function syncLocalPosters(items) {
  const seq = ++posterRequest
  const keep = new Set(items.filter(r => r.has_local_poster).map(r => r.id))
  clearLocalPosters(keep)
  const missing = items.filter(r => r.has_local_poster && !localPosters.value[r.id] && !localPosterFailed.value[r.id])
  await Promise.all(missing.map(async row => {
    try {
      const blob = await api.poster(row.id)
      if (!alive || seq !== posterRequest) return
      localPosters.value = { ...localPosters.value, [row.id]: URL.createObjectURL(blob) }
    } catch {
      if (alive && seq === posterRequest) {
        localPosterFailed.value = { ...localPosterFailed.value, [row.id]: true }
      }
    }
  }))
}

function posterSrc(row) {
  if (localPosters.value[row.id]) return localPosters.value[row.id]
  if (row.has_local_poster && !localPosterFailed.value[row.id]) return ''
  const path = row.poster
  if (!path) return ''
  const stage = posterStage.value[path] || 0
  if (stage === 0) return poster(path)
  if (stage === 1) return posterProxy(path)
  return ''
}

function onPosterError(row) {
  if (localPosters.value[row.id]) {
    URL.revokeObjectURL(localPosters.value[row.id])
    const next = { ...localPosters.value }
    delete next[row.id]
    localPosters.value = next
    localPosterFailed.value = { ...localPosterFailed.value, [row.id]: true }
    return
  }
  const path = row.poster
  if (!path) return
  const stage = posterStage.value[path] || 0
  posterStage.value = { ...posterStage.value, [path]: stage + 1 }
}

async function load(silent = false) {
  clearTimeout(timer)
  const seq = ++request
  if (!silent) loading.value = true
  try {
    const next = await api.state(page.value, search.value.trim(), filter.value, kind.value)
    if (!alive || seq !== request) return
    data.value = next; page.value = next.page; error.value = ''
    syncLocalPosters(next.items)
    if (next.progress.busy) timer = setTimeout(() => load(true), 1500)
  } catch (e) { if (alive && seq === request) error.value = e.message || '读取失败' }
  finally { if (alive && seq === request) loading.value = false }
}

function find() { page.value = 1; stopAudio(); load() }
function clearSearch() { search.value = ''; find() }
function flip(n) { page.value = n; editId.value = ''; stopAudio(); load() }

function stopAudio() {
  audioRequest++
  audioEl.value?.pause()
  if (localAudio.value) URL.revokeObjectURL(localAudio.value)
  localAudio.value = ''; audioTitle.value = ''; audioId.value = ''; audioLoading.value = false
}

async function act(fn, message) {
  if (busy.value) return
  pending.value = true; error.value = ''; note.value = ''
  try { await fn(); if (!alive) return; note.value = message; await load() }
  catch (e) { if (alive) error.value = e.message || '操作失败' }
  finally { if (alive) pending.value = false }
}

async function listen(row) {
  const seq = ++audioRequest
  const prevTitle = audioTitle.value
  const prevId = audioId.value
  audioEl.value?.pause()
  audioTitle.value = row.title
  audioId.value = row.id
  audioLoading.value = true
  try {
    const blob = await api.audio(row.id)
    if (!alive || seq !== audioRequest) return
    const prevUrl = localAudio.value
    const nextUrl = URL.createObjectURL(blob)
    localAudio.value = nextUrl
    audioLoading.value = false
    if (prevUrl) URL.revokeObjectURL(prevUrl)
    await nextTick()
    if (!alive || seq !== audioRequest) return
    if (audioEl.value) {
      audioEl.value.load()
      audioEl.value.play().catch(() => {})
    }
  } catch (e) {
    if (!alive || seq !== audioRequest) return
    audioLoading.value = false
    if (localAudio.value) {
      audioTitle.value = prevTitle
      audioId.value = prevId
    } else {
      audioTitle.value = ''
      audioId.value = ''
    }
    error.value = e.message || '试听失败'
  }
}

function edit(row) { editId.value = editId.value === row.id ? '' : row.id; link.value = row.manual_url || row.play_url || '' }

async function saveSource(row) {
  await act(() => api.action(row.id, 'source', { url: link.value }), '音乐选择已保存，不会立即下载')
  if (!error.value) editId.value = ''
}

async function removeLocal(row) {
  if (busy.value || data.value?.preview) return
  if (!window.confirm(`确定删除「${row.title}」的本地主题音乐文件吗？此操作无法撤销。`)) return
  if (audioId.value === row.id) stopAudio()
  await act(() => api.action(row.id, 'delete'), '已删除本地主题音乐')
}

onMounted(() => { emit('layout', { maxWidth: '82rem' }); load() })
onUnmounted(() => { alive = false; clearTimeout(timer); stopAudio(); clearLocalPosters() })
</script>

<template>
  <Styles />
  <section class="tm-shell">
    <header class="tm-header">
      <div class="tm-brand">
        <h2><Icon name="music" :size="20" /> 影视主题音乐</h2>
        <small>让每部影视，都有熟悉的旋律</small>
      </div>
      <div class="tm-actions">
        <button type="button" class="tm-action-btn" title="刷新状态" aria-label="刷新状态" :disabled="loading" @click="load()"><Icon name="refresh" :size="16" /><span>刷新</span></button>
        <button v-if="show_switch" type="button" class="tm-action-btn" title="插件设置" aria-label="插件设置" @click="emit('switch')"><Icon name="settings" :size="16" /><span>设置</span></button>
        <button type="button" class="tm-icon tm-icon-close" title="关闭" aria-label="关闭" @click="emit('close')"><Icon name="close" :size="18" /></button>
      </div>
    </header>
    <main class="tm-main">
      <div v-if="error" class="tm-error" role="alert">
        <span>{{ error }}</span>
        <button type="button" class="tm-secondary" @click="load()">重新读取</button>
      </div>
      <p v-if="note" class="tm-toast" role="status">{{ note }}</p>
      <p v-if="loading && !data" class="tm-status" role="status">正在读取媒体列表…</p>
      <template v-if="data">
        <section class="tm-toolbar">
          <div class="tm-summary">
            <strong>{{ data.stats.total }} 部影视</strong>
            <span class="tm-stat-chip">{{ data.stats.existing }} 部已有音乐</span>
            <span v-if="data.stats.downloaded" class="tm-stat-chip is-downloaded">{{ data.stats.downloaded }} 部已下载</span>
            <span class="tm-stat-chip is-matched">{{ data.stats.matched }} 部已匹配</span>
            <span v-if="data.preview" class="tm-badge tm-preview-pill">预览模式 · 不下载</span>
          </div>
          <div class="tm-search">
            <label class="tm-search-box">
              <Icon name="search" :size="16" />
              <input v-model="search" type="search" aria-label="搜索影视" placeholder="搜索片名、年份或 TMDB ID…" @keyup.enter="find" />
              <button v-if="search" type="button" class="tm-search-clear" title="清空搜索" aria-label="清空搜索" @click="clearSearch"><Icon name="close" :size="14" /></button>
            </label>
            <select v-model="kind" aria-label="影视类型" @change="find">
              <option value="all">全部类型</option>
              <option value="movie">电影{{ typeof data.stats.movie === 'number' ? ` (${data.stats.movie})` : '' }}</option>
              <option value="tv">电视剧{{ typeof data.stats.tv === 'number' ? ` (${data.stats.tv})` : '' }}</option>
            </select>
            <select v-model="filter" aria-label="音乐状态" @change="find">
              <option value="all">全部状态</option>
              <option v-for="(label, key) in labels" :key="key" :value="key">{{ label }}</option>
            </select>
            <button type="button" class="tm-secondary" @click="find">搜索</button>
            <button type="button" class="tm-primary" :disabled="busy" @click="act(() => api.scan(), '扫描已提交，只匹配，不下载')">{{ busy ? '任务运行中…' : '扫描与匹配' }}</button>
          </div>
          <p class="tm-muted">只处理设置中指定的本地目录。已有音乐默认跳过，手动选择不会被数据库结果覆盖。</p>
        </section>

        <div v-if="data.progress.busy" role="status" class="tm-progress">
          <span>{{ data.progress.message }}</span>
          <span v-if="data.progress.total" class="tm-progress-count">{{ data.progress.done }} / {{ data.progress.total }}</span>
        </div>

        <details v-if="!data.runtime.ready" class="tm-warning">
          <summary>下载环境未就绪，扫描与匹配仍可使用</summary>
          <div class="tm-checks">
            <span v-for="(ok, name) in data.runtime.checks" :key="name" class="tm-check-pill" :class="ok ? 'is-ok' : 'is-miss'">{{ ok ? '✓' : '缺少' }} {{ name }}</span>
          </div>
          <p>插件不自动改动容器。安装步骤见仓库「主题音乐」说明。</p>
        </details>

        <div v-if="data.items.length" class="tm-grid">
          <article v-for="row in data.items" :key="row.id" class="tm-card" :class="`is-${row.display_state}`">
            <div class="tm-card-top">
              <img
                v-if="posterSrc(row)"
                :key="`${row.id}-${posterSrc(row)}`"
                :src="posterSrc(row)"
                :alt="`${row.title} 海报`"
                width="68"
                height="102"
                loading="lazy"
                referrerpolicy="no-referrer"
                @error="onPosterError(row)"
              />
              <div v-else class="tm-poster"><Icon name="music" :size="22" /></div>
              <div class="tm-card-info">
                <h3 :title="row.title">{{ row.title }}</h3>
                <p class="tm-meta">{{ row.kind === 'tv' ? '电视剧' : '电影' }} · {{ row.year || '年份未知' }} · TMDB {{ row.tmdb_id }}</p>
                <div class="tm-badge-row">
                  <span class="tm-badge" :data-state="row.display_state">{{ labels[row.display_state] || row.display_state }}</span>
                  <span v-if="row.manual_url" class="tm-source-tag">手动</span>
                </div>
                <p class="tm-note" :title="row.display_state === 'existing' ? '已有主题音乐，不会自动覆盖' : row.note || '等待扫描匹配'">
                  {{ row.display_state === 'existing' ? '已有主题音乐，不会自动覆盖' : row.note || '等待扫描匹配' }}
                </p>
              </div>
            </div>
            <div class="tm-card-buttons">
              <button v-if="row.has_file" type="button" class="tm-btn-soft" :class="{ 'is-active': audioId === row.id }" @click="listen(row)"><Icon name="play" :size="13" />试听本地</button>
              <button v-if="row.has_file" type="button" class="tm-btn-danger" :disabled="busy || data.preview" :title="data.preview ? '预览模式不删除本地文件' : '删除本地主题音乐'" @click="removeLocal(row)"><Icon name="trash" :size="13" />删除</button>
              <a v-if="row.play_url" class="tm-btn-outline" :href="row.play_url" target="_blank" rel="noopener noreferrer">试听来源 ↗</a>
              <button type="button" class="tm-btn-outline" :class="{ 'is-active': editId === row.id }" :disabled="busy" @click="edit(row)"><Icon name="link" :size="13" />指定链接</button>
              <button v-if="!row.has_file" type="button" class="tm-primary tm-btn-sm" :disabled="busy || data.preview || !data.runtime.ready || !!row.ignored || !row.play_url" @click="act(() => api.action(row.id, 'download'), '下载任务已提交')"><Icon name="download" :size="13" />下载</button>
              <button type="button" class="tm-btn-ghost" :disabled="busy" @click="act(() => api.action(row.id, 'ignore', { ignored: !row.ignored }), row.ignored ? '已恢复处理' : '已忽略，不删除文件')">{{ row.ignored ? '恢复' : '忽略' }}</button>
            </div>
            <form v-if="editId === row.id" class="tm-link-form" @submit.prevent="saveSource(row)">
              <label>单个 YouTube 视频链接<input v-model="link" type="text" placeholder="https://www.youtube.com/watch?v=…" maxlength="2048" /></label>
              <small>留空恢复数据库选择。已有音乐不会被替换。</small>
              <div class="tm-link-actions">
                <button type="submit" :disabled="busy" class="tm-primary tm-btn-sm">保存选择</button>
                <button type="button" class="tm-secondary" @click="editId = ''">取消</button>
              </div>
            </form>
          </article>
        </div>

        <div v-else class="tm-empty">
          <Icon name="music" :size="28" />
          <p>{{ data.stats.total ? '没有符合条件的影视' : '还没有影视列表' }}</p>
          <small v-if="!data.stats.total">先通过右上角「设置」填写本地目录，再点击「扫描与匹配」。</small>
        </div>

        <nav v-if="data.pages > 1" class="tm-pages" aria-label="影视分页">
          <button type="button" class="tm-secondary" :disabled="page <= 1 || loading" @click="flip(page - 1)">上一页</button>
          <span>{{ page }} / {{ data.pages }} · 共 {{ data.total }} 部 · 每页 12 部</span>
          <button type="button" class="tm-secondary" :disabled="page >= data.pages || loading" @click="flip(page + 1)">下一页</button>
        </nav>

        <details v-if="data.warnings.total" class="tm-warning">
          <summary>{{ data.warnings.total }} 条扫描提示</summary>
          <p v-for="(item, index) in data.warnings.items" :key="index">{{ item }}</p>
        </details>

        <p v-if="data.report" class="tm-report">上次任务：{{ data.report.finished_at }} · {{ data.report.message }}</p>

        <details class="tm-info-box">
          <summary>ⓘ 匹配与保存说明</summary>
          <p>ThemerrDB 是社区选曲，不代表每首都符合你的喜好。试听来源会在新标签打开 YouTube；本地音频可直接试听，不满意可在关闭预览模式后删除再重新指定链接下载。</p>
          <p>只下载你有权保存的内容，不绕过付费或 DRM。电视剧支持在设置中选择保存至剧集根目录或 Season 季目录，扫描时会自动识别根目录、theme-music 与 Season 目录中的已有音乐。</p>
        </details>
      </template>
    </main>
    <footer v-if="localAudio || audioLoading" class="tm-player" role="region" aria-label="本地音频试听">
      <div class="tm-player-title" :title="audioTitle">
        <Icon name="music" :size="16" />
        <span>{{ audioLoading ? '正在加载：' : '正在试听：' }}{{ audioTitle }}</span>
      </div>
      <audio ref="audioEl" :src="localAudio || undefined" controls />
      <button type="button" class="tm-secondary" @click="stopAudio">关闭试听</button>
    </footer>
  </section>
</template>
