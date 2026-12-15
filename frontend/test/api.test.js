import assert from 'node:assert/strict'
import test from 'node:test'
import { readForm, readRecords, saveList } from '../src/api.js'

const form = { conf: [{ component: 'VRow' }], model: { follow_1: false, preview: true } }
const page = [{ component: 'p', text: '最近巡检' }]

for (const wrapped of [true, false]) {
  test(`load list, settings, records and save (wrapped=${wrapped})`, async () => {
    const result = data => wrapped ? { success: true, message: '', data } : data
    const api = {
      get: async path => result({ 'plugin/form/SeasonWatch': form, 'plugin/page/SeasonWatch': { page } }[path]),
      put: async (path, value) => {
        assert.equal(path, 'plugin/SeasonWatch')
        assert.deepEqual(value, form.model)
        return result(null)
      },
    }
    for (const label of ['监控名单', '插件设置']) {
      assert.deepEqual(await readForm(api, 'SeasonWatch', label), form)
    }
    assert.deepEqual(await readRecords(api, 'SeasonWatch'), page)
    await saveList(api, 'SeasonWatch', form.model)
  })
}

test('report host errors even when the payload looks valid', async () => {
  const fail = async () => ({ success: false, message: '读取失败', data: { ...form, page } })
  const api = { get: fail, put: fail }
  await assert.rejects(readForm(api, 'SeasonWatch', '监控名单'), /读取失败/)
  await assert.rejects(readRecords(api, 'SeasonWatch'), /读取失败/)
  await assert.rejects(saveList(api, 'SeasonWatch', {}), /读取失败/)
})

test('reject incomplete forms instead of saving empty settings', async () => {
  for (const data of [null, {}, { conf: [] }, { conf: [], model: [] }]) {
    const api = { get: async () => ({ success: true, data }) }
    await assert.rejects(readForm(api, 'SeasonWatch', '监控名单'), /get_form/)
  }
})
