import { defineComponent, h, ref } from 'vue'
import './style.css'

function section(node, monitoring) {
  return !node.content ? node : node.component === 'VRow'
    ? { ...node, content: node.content.filter(child => (child.section === 'monitoring') === monitoring) }
    : node
}

export function formSection(form, monitoring) {
  return form.map(node => section(node, monitoring))
}

export const FormNodes = defineComponent({
  props: { nodes: { type: Array, required: true }, model: { type: Object, required: true } },
  setup(props) {
    const failed = ref(new Set())
    function render(node, key) {
      const p = node.props ?? {}
      const read = () => props.model[p.model]
      const write = value => { props.model[p.model] = value }
      const children = () => node.content?.map((n, i) => render(n, `${key}.${i}`)) ?? node.text ?? ''
      const controlId = `sw-${key}`
      switch (node.component) {
        case 'VWindow': {
          const wanted = node.content.findIndex(n => n.props?.value === read())
          const index = Math.max(0, wanted)
          return render(node.content[index], `${key}.${index}`)
        }
        case 'VPagination': {
          const current = Math.min(Math.max(Number(read()) || 1, 1), p.length)
          const pages = [...new Set([1, ...[current - 1, current, current + 1].filter(n => n >= 1 && n <= p.length), p.length])].sort((a,b) => a-b)
          const button = (label, action, options = {}) => h('button', { type: 'button', onClick: action, ...options }, label)
          return h('nav', { class: 'sw-pages', 'aria-label': p['aria-label'] }, [
            button('‹', () => write(current - 1), { disabled: current === 1, 'aria-label': '上一页' }),
            ...pages.flatMap((n, i) => [i > 0 && n - pages[i - 1] > 1 ? h('span', '…') : null,
              button(String(n), () => write(n), { 'aria-current': n === current ? 'page' : undefined })]),
            button('›', () => write(current + 1), { disabled: current === p.length, 'aria-label': '下一页' }),
          ])
        }
        case 'VCheckbox':
        case 'VSwitch': {
          const checked = read() === (p.trueValue ?? true)
          const bookmark = p.trueIcon === 'mdi-bookmark'
          const label = p['aria-label'] || p.label
          return h('label', { class: ['sw-check', bookmark && 'sw-bookmark'] }, [
            h('input', { type: 'checkbox', checked, 'aria-label': label,
              onChange: e => write(e.target.checked ? (p.trueValue ?? true) : (p.falseValue ?? false)) }),
            bookmark ? h('span', { class: ['mdi', checked ? 'mdi-bookmark' : 'mdi-bookmark-outline'], 'aria-hidden': 'true' }) : null,
            h('span', p.label),
          ])
        }
        case 'VSelect':
          return h('label', { class: 'sw-field', for: controlId }, [h('span', p.label),
            h('select', { id: controlId, value: read(), onChange: e => {
              const item = p.items.find(i => String(i.value) === e.target.value)
              if (item) write(item.value)
            } }, p.items.map(i => h('option', { value: i.value, selected: i.value === read() }, i.title)))])
        case 'VTextarea':
        case 'VTextField':
          return h('label', { class: 'sw-field', for: controlId }, [h('span', p.label),
            h(node.component === 'VTextarea' ? 'textarea' : 'input', {
              id: controlId, rows: p.rows, type: p.type || 'text', value: read() ?? '', placeholder: p.placeholder,
              onInput: e => write(e.target.value),
            }), p.hint ? h('small', p.hint) : null])
        case 'VImg':
          if (failed.value.has(p.src)) return node.slots?.error ? render(node.slots.error, `${key}.error`) : null
          return h('img', { src: p.src, alt: p.alt, width: p.width, height: p.height, class: 'sw-poster',
            loading: 'lazy', decoding: 'async', referrerpolicy: 'no-referrer',
            onError: () => { failed.value.add(p.src) } })
        case 'VIcon':
          return h('span', { class: ['mdi', p.icon], 'aria-hidden': 'true' })
        case 'VCard':
          return h('article', { class: ['sw-card', p.class] }, children())
        case 'VRow':
          return h('div', { class: ['sw-row', p.class] }, children())
        case 'VCol':
          return h('div', { class: ['sw-col', p.cols === 6 && 'sw-half', p.sm === 6 && 'sw-tile'] }, children())
        case 'VWindowItem':
          return h('div', { key }, children())
        default: {
          const tag = ['div', 'p', 'span', 'h3', 'h4', 'details', 'summary'].includes(node.component) ? node.component : 'div'
          return h(tag, { class: p.class, style: p.style }, children())
        }
      }
    }
    return () => props.nodes.map((node, i) => render(node, String(i)))
  },
})
