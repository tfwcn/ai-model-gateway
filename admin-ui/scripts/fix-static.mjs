// Nuxt generate 在部分环境下会把 index.html 的 payload 追加两次；
// 这里截断到第一个完整的 </body></html>，避免页面底部出现原始脚本文本。
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const file = fileURLToPath(new URL('../.output/public/index.html', import.meta.url))
if (!fs.existsSync(file)) process.exit(0)

const text = fs.readFileSync(file, 'utf8')
const end = '</body></html>'
const index = text.indexOf(end)
if (index >= 0 && text.length > index + end.length) {
  fs.writeFileSync(file, text.slice(0, index + end.length))
  console.log('[fix-static] trimmed duplicated index.html payload')
}
