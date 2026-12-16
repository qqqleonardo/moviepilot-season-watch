import assert from 'node:assert/strict'
import test from 'node:test'
import { extractMonitoring, filterCards, formatLibrarySummary, formatStartSeason } from '../src/catalog.js'

test('formatLibrarySummary compacts multi-season counts without breaking text', () => {
  assert.deepEqual(formatLibrarySummary(''), { text: '未读取到入库季集', title: '未读取到入库季集', empty: true })
  assert.deepEqual(formatLibrarySummary('S01 已入库 10 集'), {
    text: '已入库 S01 · 10 集',
    title: 'S01 已入库 10 集',
    empty: false,
  })
  assert.deepEqual(formatLibrarySummary('S01 已入库 10 集 · S02 已入库 8 集'), {
    text: '已入库 S01 (10集) · S02 (8集)',
    title: 'S01 已入库 10 集 · S02 已入库 8 集',
    empty: false,
  })
  const sixSeasons = 'S01 已入库 6 集 · S02 已入库 6 集 · S03 已入库 6 集 · S04 已入库 6 集 · S05 已入库 6 集 · S06 已入库 6 集'
  assert.deepEqual(formatLibrarySummary(sixSeasons), {
    text: '已入库 S01–S06 · 6 季 共 36 集',
    title: sixSeasons,
    empty: false,
  })
  const nonContiguous = 'S01 已入库 8 集 · S03 已入库 8 集 · S05 已入库 10 集'
  assert.deepEqual(formatLibrarySummary(nonContiguous), {
    text: '已入库 S01 / S03 / S05 · 3 季 共 26 集',
    title: nonContiguous,
    empty: false,
  })
})

test('formatStartSeason shortens season check text while keeping full tooltip', () => {
  assert.deepEqual(formatStartSeason('起追 · 从 S07 检查'), {
    text: '起追 S07+',
    title: '起追 · 从 S07 检查',
  })
})

function mockCard(id, title, lib, start, detail = '') {
  return {
    component: 'VCol',
    props: { cols: 12, sm: 6, lg: 4 },
    content: [{
      component: 'VCard',
      content: [
        { component: 'div', content: [{ component: 'VImg', props: { src: `/p/${id}.jpg`, alt: `${title} 海报` } }] },
        {
          component: 'div',
          content: [
            { component: 'h4', text: title },
            { component: 'p', text: `媒体库 · ${lib}` },
            { component: 'p', text: start },
            ...(detail ? [{ component: 'p', text: detail }] : []),
            { component: 'VCheckbox', props: { model: `follow_${id}`, label: '监控新季', trueIcon: 'mdi-bookmark' } },
          ],
        },
      ],
    }],
  }
}

test('extractMonitoring flattens paginated cards and supports search + status filtering', () => {
  const monitoring = [{
    component: 'VRow',
    content: [
      { component: 'VCol', content: [{ component: 'h3', text: '剧集监控名单' }] },
      { component: 'VCol', content: [{ component: 'p', text: '当前监控 2 部剧' }] },
      {
        component: 'VCol',
        content: [{
          component: 'VWindow',
          content: [
            { component: 'VWindowItem', content: [{ component: 'VRow', content: [mockCard(95480, 'Slow Horses', 'S01 已入库 6 集 · S02 已入库 6 集 · S03 已入库 6 集', '起追 · 从 S04 检查', '已有订阅 S04 · 手填起点优先')] }] },
            { component: 'VWindowItem', content: [{ component: 'VRow', content: [mockCard(118357, '1883', 'S01 已入库 10 集', '起追 · 从 S02 检查')] }] },
          ],
        }],
      },
      { component: 'VCol', content: [{ component: 'div', content: [{ component: 'VPagination' }, { component: 'p', text: '共 2 部 · 每页 12 部' }] }] },
      { component: 'VCol', content: [{ component: 'details', content: [{ component: 'summary', text: 'ⓘ 名单说明' }] }] },
    ],
  }]

  const { before, cards, after } = extractMonitoring(monitoring)
  assert.equal(before[0].content.length, 1)
  assert.equal(after[0].content.length, 1)
  assert.equal(cards.length, 2)
  assert.equal(cards[0].library.text, '已入库 S01–S03 · 3 季 共 18 集')
  assert.equal(cards[0].start.text, '起追 S04+')
  assert.deepEqual(cards[0].details, ['已有订阅 S04', '手填起点优先'])

  const model = { follow_95480: true, follow_118357: false }
  assert.equal(filterCards(cards, model, 'slow', 'all').length, 1)
  assert.equal(filterCards(cards, model, '118357', 'all').length, 1)
  assert.equal(filterCards(cards, model, '', 'followed').map(c => c.tmdbId).join(','), '95480')
  assert.equal(filterCards(cards, model, '', 'unfollowed').map(c => c.tmdbId).join(','), '118357')
})

test('extractMonitoring preserves original nodes when there are no cards', () => {
  const empty = [{ component: 'VRow', content: [{ component: 'VCol', content: [{ component: 'p', text: '还没有候选。' }] }] }]
  const result = extractMonitoring(empty)
  assert.equal(result.cards.length, 0)
  assert.deepEqual(result.before, empty)
  assert.deepEqual(result.after, [])
})
