export function unwrap(value) {
  for (let i = 0; i < 3; i++) {
    if (value?.success === false) throw Error(value.message || '操作失败')
    if (value?.success === true && Object.hasOwn(value, 'data')) value = value.data
    else if (typeof value?.status === 'number' && Object.hasOwn(value, 'data')) value = value.data
    else return value
  }
  return value
}

export function client(api, pluginId = 'ThemeMusic') {
  const root = `plugin/${encodeURIComponent(pluginId)}`
  return {
    async state(page, search, status, kind = 'all') {
      const data = unwrap(await api.get(`${root}/state`, { params: { page, search, status, kind } }))
      if (!Array.isArray(data?.items) || !data.stats || !data.progress) throw Error('名单响应格式不正确，请检查已安装插件版本')
      return data
    },
    async settings() {
      const data = unwrap(await api.get(`${root}/settings`))
      if (!data?.config) throw Error('无法读取设置，请查看 MoviePilot 日志')
      return data
    },
    async scan() { return unwrap(await api.post(`${root}/scan`, {})) },
    async action(id, action, extra = {}) { return unwrap(await api.post(`${root}/action`, { ...extra, id, action })) },
    async audio(id) {
      const data = unwrap(await api.get(`${root}/audio/${encodeURIComponent(id)}`, { responseType: 'blob' }))
      if (!(data instanceof Blob)) throw Error('无法读取本地音频')
      return data
    },
    async poster(id) {
      const data = unwrap(await api.get(`${root}/poster/${encodeURIComponent(id)}`, { responseType: 'blob' }))
      if (!(data instanceof Blob)) throw Error('无法读取本地海报')
      return data
    },
  }
}
