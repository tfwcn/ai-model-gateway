// Nuxt generate 在部分环境下会把 index.html 的 payload 追加两次；
// 这里截断到第一个完整的 </body></html>，避免页面底部出现原始脚本文本。
import fs from 'node:fs'
import path from 'node:path'

// 管理台「编译前端」会通过 NUXT_OUTPUT_DIR 指定临时产物目录，这里要跟着走
const outputDir = process.env.NUXT_OUTPUT_DIR || '.output'
const file = path.resolve(process.cwd(), outputDir, 'public', 'index.html')
if (!fs.existsSync(file)) process.exit(0)

const text = fs.readFileSync(file, 'utf8')
const end = '</body></html>'
const index = text.indexOf(end)
if (index >= 0 && text.length > index + end.length) {
  fs.writeFileSync(file, text.slice(0, index + end.length))
  console.log('[fix-static] trimmed duplicated index.html payload')
}
