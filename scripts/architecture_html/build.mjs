// The Markdown and all repository links share a directory with the exported page.
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import MarkdownIt from 'markdown-it'
import { renderMermaidSVG } from 'beautiful-mermaid'

const tool = dirname(fileURLToPath(import.meta.url))
const root = resolve(tool, '../..')
const source = join(root, 'docs/design/inspector-architecture.md')
const output = source.replace(/\.md$/, '.html')
const read = file => readFileSync(file, 'utf8').replace(/\r\n/g, '\n')
const argv = process.argv.slice(2)
if (argv.length && (argv.length !== 1 || argv[0] !== '--check')) {
  throw new Error('Usage: node scripts/architecture_html/build.mjs [--check]')
}
const md = new MarkdownIt({ html: false })
const escape = md.utils.escapeHtml
const context = {}
const tokens = md.parse(read(source), context)
const sections = []
const targets = new Set()
const labels = new Set()
let heading = ''
let title = ''
let diagrams = 0

for (const [i, token] of tokens.entries()) {
  if (token.type === 'heading_open') {
    heading = tokens[i + 1].content
    if (token.tag === 'h1') title = heading
    if (token.tag === 'h2') {
      const id = 'part-' + (sections.length + 1)
      sections.push({ id, heading })
      token.attrSet('id', id)
    }
  }
  if (token.type === 'fence' && token.info.trim() === 'mermaid') {
    token.meta = { heading, number: ++diagrams }
  }
  for (const child of token.children ?? []) {
    if (child.type === 'code_inline') labels.add(child.content)
    if (child.type !== 'link_open') continue
    const href = child.attrGet('href')
    if (/^https?:\/\//i.test(href)) continue
    const file = resolve(dirname(source), decodeURIComponent(href.split('#')[0]))
    if (!existsSync(file)) throw new Error('Broken link: ' + href)
    targets.add(file)
  }
}
if (!title || diagrams < 3) throw new Error('Expected title and architecture diagrams')

// Direct package roots and exclusions mirror modules.yaml. Never traverse node_modules.
for (const dir of ['multiprocess_framework/modules', 'Services', 'Plugins']) {
  const base = join(root, dir)
  for (const name of readdirSync(base)) {
    const path = join(base, name)
    if (['tests', '_shared'].includes(name) || !existsSync(join(path, '__init__.py'))) continue
    const present = dir === 'multiprocess_framework/modules' ? targets.has(path) : labels.has(name)
    if (!present) throw new Error('Missing module in architecture: ' + dir + '/' + name)
  }
}

const codeFence = md.renderer.rules.fence
md.renderer.rules.fence = (items, i, ...args) => {
  const token = items[i]
  if (token.info.trim() !== 'mermaid') return codeFence(items, i, ...args)
  const { number, heading } = token.meta
  // SVG images have isolated styles and marker IDs. Use only installed system fonts.
  const svg = renderMermaidSVG(token.content.trim(), {
    font: 'Segoe UI', bg: '#ffffff', fg: '#112f45', surface: '#f0f5fa',
    line: '#53738a', border: '#7894a7', accent: '#006858', muted: '#365369',
    padding: 18, layerSpacing: 24, nodeSpacing: 24
  }).replace(/@import\s+url\([^)]*\)\s*;/g, '')
  if (/@import|<script|<image\b/i.test(svg)) throw new Error('Unexpected resource in SVG')
  const encoded = Buffer.from(svg).toString('base64')
  const caption = 'Схема ' + number + ' · ' + escape(heading)
  return `<figure><figcaption>${caption}</figcaption>
    <button class="diagram" type="button" aria-label="Увеличить. ${caption}">
    <img alt="${caption}" src="data:image/svg+xml;base64,${encoded}">
    <span>Увеличить ↗</span></button></figure>`
}
md.renderer.rules.table_open = () => '<div class="scroll"><table>\n'
md.renderer.rules.table_close = () => '</table></div>\n'
const nav = sections.map(({id, heading}, i) =>
  `<a href="#${id}"><small>${String(i+1).padStart(2,'0')}</small>${escape(heading)}</a>`
).join('\n')
const values = { title: escape(title), nav, body: md.renderer.render(tokens, md.options, context) }
const page = read(join(tool, 'page.html')).replace(/{{(title|nav|body)}}/g, (_, key) => values[key])
if (argv[0] === '--check') {
  if (!existsSync(output) || read(output) !== page) throw new Error('Rebuild inspector-architecture.html')
} else {
  writeFileSync(output, page, 'utf8')
}
console.log(output, { sections: sections.length, diagrams, localTargets: targets.size })
