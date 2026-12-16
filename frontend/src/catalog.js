const SEASON_RE = /S(\d+)\s*已入库\s*(\d+)\s*集/g
const START_RE = /^起追\s*·\s*从\s*(S\d+)\s*检查$/

function padSeason(num) {
  return `S${String(num).padStart(2, '0')}`
}

export function formatLibrarySummary(raw) {
  const text = String(raw || '').trim()
  if (!text || text === '未读取到入库季集') {
    return { text: '未读取到入库季集', title: text || '未读取到入库季集', empty: true }
  }
  const seasons = []
  for (const match of text.matchAll(SEASON_RE)) {
    seasons.push({ season: Number(match[1]), episodes: Number(match[2]) })
  }
  if (!seasons.length) {
    return { text, title: text, empty: false }
  }
  if (seasons.length === 1) {
    const { season, episodes } = seasons[0]
    return { text: `已入库 ${padSeason(season)} · ${episodes} 集`, title: text, empty: false }
  }
  if (seasons.length === 2) {
    const parts = seasons.map(s => `${padSeason(s.season)} (${s.episodes}集)`).join(' · ')
    return { text: `已入库 ${parts}`, title: text, empty: false }
  }
  const sorted = [...seasons].sort((a, b) => a.season - b.season)
  const totalEpisodes = sorted.reduce((sum, s) => sum + s.episodes, 0)
  const contiguous = sorted.every((s, idx) => idx === 0 || s.season === sorted[idx - 1].season + 1)
  const range = contiguous
    ? `${padSeason(sorted[0].season)}–${padSeason(sorted[sorted.length - 1].season)}`
    : sorted.length <= 4
      ? sorted.map(s => padSeason(s.season)).join(' / ')
      : `${padSeason(sorted[0].season)}…${padSeason(sorted[sorted.length - 1].season)}`
  return {
    text: `已入库 ${range} · ${sorted.length} 季 共 ${totalEpisodes} 集`,
    title: text,
    empty: false,
  }
}

export function formatStartSeason(raw) {
  const text = String(raw || '').trim()
  const match = text.match(START_RE)
  if (match) {
    return { text: `起追 ${match[1]}+`, title: text }
  }
  return { text, title: text }
}

function parseCardCol(col) {
  const card = col?.content?.[0]
  if (card?.component !== 'VCard' || !Array.isArray(card.content) || card.content.length < 2) return null
  const posterNode = card.content[0]?.content?.[0]
  const body = card.content[1]?.content
  if (!posterNode || !Array.isArray(body)) return null
  const bookmark = body.find(n => n.component === 'VCheckbox' && /^follow_[1-9][0-9]{0,11}$/.test(n.props?.model || ''))
  if (!bookmark) return null
  const key = bookmark.props.model
  const tmdbId = key.slice('follow_'.length)
  const title = body.find(n => n.component === 'h4')?.text || `TMDB ${tmdbId}`
  const texts = body.filter(n => n.component === 'p').map(n => String(n.text || ''))
  const libraryLine = texts.find(t => t.startsWith('媒体库 · ')) || ''
  const startLine = texts.find(t => t.startsWith('起追 · ')) || ''
  const detailLine = texts.find(t => t && t !== libraryLine && t !== startLine) || ''
  const libraryRaw = libraryLine ? libraryLine.slice('媒体库 · '.length) : ''
  return {
    key,
    tmdbId,
    title,
    posterNode,
    library: formatLibrarySummary(libraryRaw),
    start: formatStartSeason(startLine),
    details: detailLine ? detailLine.split(' · ').filter(Boolean) : [],
    bookmarkProps: bookmark.props,
  }
}

function collectCards(node) {
  if (!node) return []
  if (node.component === 'VWindow') {
    return (node.content || []).flatMap(item => (item.content || []).flatMap(collectCards))
  }
  if (node.component === 'VRow') {
    const cards = (node.content || []).map(parseCardCol)
    return cards.length > 0 && cards.every(Boolean) ? cards : []
  }
  return []
}

function hasPagination(node) {
  if (!node) return false
  if (node.component === 'VPagination') return true
  return Array.isArray(node.content) && node.content.some(hasPagination)
}

export function extractMonitoring(monitoringNodes) {
  const before = []
  const after = []
  const cards = []
  const root = monitoringNodes?.[0]
  if (root?.component !== 'VRow' || !Array.isArray(root.content)) {
    return { before: monitoringNodes || [], cards: [], after: [] }
  }
  let seenGrid = false
  for (const col of root.content) {
    const child = col?.content?.[0]
    const extracted = collectCards(child)
    if (extracted.length > 0) {
      cards.push(...extracted)
      seenGrid = true
      continue
    }
    // Skip backend's built-in pagination/count block when we render our own card grid + pagination.
    if (seenGrid && (hasPagination(child) || (child?.component === 'p' && /^共\s*\d+\s*部/.test(child.text || '')))) {
      continue
    }
    // Skip the plain "当前监控 X 部剧" line when cards are present since the filter toolbar shows live counts.
    if (!seenGrid && child?.component === 'p' && /^当前监控\s*\d+\s*部剧$/.test(child.text || '')) {
      continue
    }
    if (seenGrid) after.push(col)
    else before.push(col)
  }
  if (!cards.length) {
    return { before: monitoringNodes || [], cards: [], after: [] }
  }
  const wrap = cols => cols.length ? [{ ...root, content: cols }] : []
  return { before: wrap(before), cards, after: wrap(after) }
}

export function isCardFollowed(card, model) {
  const trueValue = card.bookmarkProps?.trueValue ?? true
  return model[card.key] === trueValue
}

export function filterCards(cards, model, query, status) {
  const keyword = String(query || '').trim().toLowerCase()
  return cards.filter(card => {
    const followed = isCardFollowed(card, model)
    if (status === 'followed' && !followed) return false
    if (status === 'unfollowed' && followed) return false
    if (!keyword) return true
    return card.title.toLowerCase().includes(keyword) || card.tmdbId.includes(keyword)
  })
}
