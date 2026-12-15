// MoviePilot 的插件客户端会保留标准响应外层，部分宿主直接返回业务数据。
function payload(response, fallback) {
  if (response?.success === false) throw Error(response.message || fallback)
  return response?.success === true ? response.data : response
}

export async function readForm(api, pluginId, label) {
  const message = `未能读取${label}`
  const result = payload(await api.get(`plugin/form/${encodeURIComponent(pluginId)}`), message)
  if (!Array.isArray(result?.conf) || !result.model || typeof result.model !== 'object' || Array.isArray(result.model)) {
    throw Error(`${message}，请检查 MoviePilot 日志中的 get_form 错误`)
  }
  return result
}

export async function readRecords(api, pluginId) {
  const message = '未能读取巡检记录'
  const result = payload(await api.get(`plugin/page/${encodeURIComponent(pluginId)}`), message)
  if (!Array.isArray(result?.page)) throw Error(message)
  return result.page
}

export async function saveList(api, pluginId, model) {
  payload(await api.put(`plugin/${encodeURIComponent(pluginId)}`, model), '保存名单失败')
}
