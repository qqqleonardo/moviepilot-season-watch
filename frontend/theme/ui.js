import { h } from 'vue'
import css from './style.css?inline'

export const Styles = () => h('style', { 'data-theme-music': '' }, css)

const paths = {
  settings: 'M10 2h4l.6 2.7 2 .9L19 4.3l2.7 4.5-2 1.9v2.6l2 1.9-2.7 4.5-2.4-1.3-2 .9L14 22h-4l-.6-2.7-2-.9L5 19.7l-2.7-4.5 2-1.9v-2.6l-2-1.9L5 4.3l2.4 1.3 2-.9Z M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0',
  close: 'M5 5l14 14M19 5 5 19',
  back: 'M20 12H4m7-7-7 7 7 7',
  refresh: 'M20 7v5h-5M20 12a8 8 0 1 0-2 5',
  music: 'M9 18V5l12-2v13M9 5v4l12-2M9 18c0 4-7 4-7 0s7-4 7 0M21 16c0 4-7 4-7 0s7-4 7 0',
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm9 16-4.35-4.35',
  play: 'M8 5v14l11-7Z',
  download: 'M12 3v12m0 0-4-4m4 4 4-4M4 19h16',
  link: 'M10 13a5 5 0 0 0 7.07 0l2.12-2.12a5 5 0 0 0-7.07-7.07L10.7 5.2M14 11a5 5 0 0 0-7.07 0L4.8 13.12a5 5 0 1 0 7.07 7.07L13.3 18.8',
  trash: 'M3 6h18M8 6V4h8v2m-9 0 1 14h8l1-14M10 11v6M14 11v6',
}

export const Icon = ({ name, size = 18 }) => h('svg', {
  viewBox: '0 0 24 24',
  width: size,
  height: size,
  fill: 'none',
  stroke: 'currentColor',
  'stroke-width': 1.8,
  'stroke-linecap': 'round',
  'stroke-linejoin': 'round',
  'aria-hidden': 'true',
}, [h('path', { d: paths[name] })])

export const labels = {
  new: '待匹配',
  matched: '已匹配',
  missing: '未收录',
  error: '处理失败',
  existing: '已有音乐',
  ignored: '已忽略',
  downloading: '下载中',
  downloaded: '已下载',
}

const POSTER_RE = /^\/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)$/

export function poster(path) {
  return POSTER_RE.test(path || '') ? `https://image.tmdb.org/t/p/w185${path}` : ''
}

export function posterProxy(path) {
  const direct = poster(path)
  return direct ? `/api/v1/system/img/1?imgurl=${encodeURIComponent(direct)}&cache=true` : ''
}
