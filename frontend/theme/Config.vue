<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { client } from './api.js'
import { Styles, Icon } from './ui.js'

const props = defineProps({ api: { type: [Object, Function], required: true }, pluginId: String, initialConfig: Object })
const emit = defineEmits(['switch', 'save', 'close', 'layout'])
const model = ref(null), error = ref(''), base = ref(''), notice = ref('')
const dirty = computed(() => !!model.value && JSON.stringify(model.value) !== base.value)
let alive = true

onMounted(async () => {
  emit('layout', { maxWidth: '58rem' })
  try {
    const data = await client(props.api, props.pluginId || 'ThemeMusic').settings()
    if (!alive) return
    model.value = { ...data.config }
    base.value = JSON.stringify(model.value)
    notice.value = data.error || ''
  } catch (e) { if (alive) error.value = e.message || '读取设置失败' }
})
onUnmounted(() => { alive = false })

function save() {
  if (!model.value) return
  const payload = { ...model.value }
  if (payload.max_downloads !== '' && Number.isFinite(Number(payload.max_downloads))) {
    payload.max_downloads = Number(payload.max_downloads)
  }
  model.value = { ...payload }
  base.value = JSON.stringify(payload)
  emit('save', payload)
}

function move(event) { if (!dirty.value || window.confirm('设置未保存，确定离开？')) emit(event) }
</script>

<template>
  <Styles />
  <section class="tm-shell tm-config-shell">
    <header class="tm-header">
      <div class="tm-actions">
        <button type="button" class="tm-icon tm-icon-back" title="返回音乐列表" aria-label="返回音乐列表" @click="move('switch')"><Icon name="back" :size="18" /></button>
        <h2>主题音乐设置</h2>
      </div>
      <button type="button" class="tm-icon tm-icon-close" title="关闭" aria-label="关闭" @click="move('close')"><Icon name="close" :size="18" /></button>
    </header>
    <main class="tm-main">
      <p v-if="error" class="tm-error" role="alert">{{ error }}</p>
      <p v-else-if="!model" class="tm-status" role="status">正在读取设置…</p>
      <form v-if="model" id="tm-settings-form" class="tm-settings" @submit.prevent="save">
        <p v-if="notice" class="tm-error" role="alert">当前配置错误：{{ notice }}</p>
        <div class="tm-switches">
          <label class="tm-switch" :class="{ 'is-checked': model.enabled }">
            <input v-model="model.enabled" type="checkbox" role="switch" />
            <span class="tm-switch-track" aria-hidden="true"></span>
            <span class="tm-switch-label">定时检查</span>
          </label>
          <label class="tm-switch" :class="{ 'is-checked': model.watch_transfer }">
            <input v-model="model.watch_transfer" type="checkbox" role="switch" />
            <span class="tm-switch-track" aria-hidden="true"></span>
            <span class="tm-switch-label">入库自动匹配</span>
          </label>
          <label class="tm-switch" :class="{ 'is-checked': model.preview }">
            <input v-model="model.preview" type="checkbox" role="switch" />
            <span class="tm-switch-track" aria-hidden="true"></span>
            <span class="tm-switch-label">预览模式</span>
          </label>
          <label class="tm-switch" :class="{ 'is-checked': model.auto_download }">
            <input v-model="model.auto_download" type="checkbox" role="switch" />
            <span class="tm-switch-track" aria-hidden="true"></span>
            <span class="tm-switch-label">自动下载已匹配音乐</span>
          </label>
        </div>
        <details class="tm-info-box">
          <summary>ⓘ 开关说明</summary>
          <p>开启「定时检查」后会按计划扫描；开启「入库自动匹配」后，MoviePilot 整理入库完成会自动延迟 30 秒触发一次匹配（连续入库会合并处理，且只响应已配置目录内的新片）。</p>
          <p>预览模式不写入音乐。关闭预览后可逐部点击下载；只有同时开启「定时检查」和「自动下载」时，定时或入库触发才会自动写入 theme.mp3。列表上的「扫描与匹配」始终不下载。</p>
        </details>
        <label class="tm-field">
          <span>电影目录</span>
          <textarea v-model="model.movie_paths" rows="4" placeholder="容器内绝对路径，每行一个；每部电影需独立文件夹" />
        </label>
        <label class="tm-field">
          <span>电视剧目录</span>
          <textarea v-model="model.tv_paths" rows="4" placeholder="容器内绝对路径，每行一个；读取 tvshow.nfo 的 TMDB ID" />
          <small>目录留空就不扫描这一类。只读取指定目录，不自动扩展到整个媒体服务器。需要已刮削、含 TMDB ID 的 NFO 文件。</small>
        </label>
        <label class="tm-field">
          <span>电视剧音乐保存位置</span>
          <select v-model="model.tv_theme_location">
            <option value="root">剧集根目录（剧名/theme.mp3）</option>
            <option value="season">季目录（剧名/Season x/theme.mp3，适配 Emby 季目录播放）</option>
          </select>
          <small>扫描时会自动识别剧集根目录、theme-music 及 Season 目录里的已有音乐。选择「季目录」时多季剧优先硬链接共享同一文件；无季子目录时自动回退到剧集根目录。</small>
        </label>
        <div class="tm-setting-row">
          <label class="tm-field">
            <span>定时计划（Asia/Shanghai）</span>
            <input v-model="model.cron" required placeholder="0 */6 * * *" />
          </label>
          <label class="tm-field">
            <span>每轮最多下载数（1–20）</span>
            <input v-model.number="model.max_downloads" type="number" min="1" max="20" required />
          </label>
        </div>
        <details class="tm-info-box">
          <summary>连接与下载（可选）</summary>
          <label class="tm-field">
            <span>下载代理</span>
            <input v-model="model.proxy" placeholder="http://地址:端口；留空沿用环境" autocomplete="off" />
          </label>
          <label class="tm-field">
            <span>Cookies 文件路径</span>
            <input v-model="model.cookies_file" placeholder="容器内路径；不要把 Cookies 内容粘贴到这里" autocomplete="off" />
          </label>
          <p>仅在来源要求登录时使用你自己的 Netscape 格式 Cookies 文件，建议只读挂载。下载器只使用临时副本，不修改原文件，也不会从浏览器读取账号。</p>
        </details>
      </form>
    </main>
    <footer v-if="model" class="tm-footer">
      <span class="tm-footer-status" :class="dirty ? 'is-dirty' : ''">{{ dirty ? '有未保存的设置' : '保存不会立即下载' }}</span>
      <button type="submit" form="tm-settings-form" class="tm-primary">保存设置</button>
    </footer>
  </section>
</template>
