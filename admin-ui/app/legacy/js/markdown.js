/**
 * 对话 Markdown 渲染
 *
 * - 用 marked 解析 GFM（表格、列表、代码块、引用等）
 * - 输出前按白名单清理 HTML：模型回复里的 script/style/事件属性一律丢掉
 * - 只返回节点，不把原始 HTML 直接塞进页面
 */
import { marked } from "marked";

const ALLOWED_TAGS = new Set([
  "p", "br", "strong", "em", "del", "code", "pre", "blockquote",
  "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6",
  "hr", "a", "table", "thead", "tbody", "tr", "th", "td", "img", "span",
]);
const ALLOWED_ATTRS = new Set(["href", "title", "class", "lang", "src", "alt"]);
const DROP_TAGS = new Set(["script", "style", "iframe", "object", "embed", "form", "input", "button", "textarea", "select", "svg", "math"]);

/** 只允许站内、http(s)、mailto；javascript/data 一律去掉 */
function safeUrl(value, allowDataImage = false) {
  const url = String(value || "").trim();
  if (!url) return "";
  if (allowDataImage && /^data:image\//i.test(url)) return url;
  if (url.startsWith("/") || url.startsWith("#")) return url;
  if (/^(https?:|mailto:)/i.test(url)) return url;
  return "";
}

function sanitize(html) {
  const template = document.createElement("template");
  template.innerHTML = html;

  const walk = (node) => {
    for (const child of [...node.childNodes]) {
      if (child.nodeType === Node.TEXT_NODE) continue;
      if (child.nodeType !== Node.ELEMENT_NODE) {
        child.remove();
        continue;
      }

      const tag = child.tagName.toLowerCase();
      if (DROP_TAGS.has(tag)) {
        child.remove();
        continue;
      }
      if (!ALLOWED_TAGS.has(tag)) {
        // 未知标签保留文字内容，别让普通 HTML 把整段回复吃掉
        child.replaceWith(...child.childNodes);
        continue;
      }

      for (const attr of [...child.attributes]) {
        const name = attr.name.toLowerCase();
        if (name.startsWith("on") || !ALLOWED_ATTRS.has(name)) {
          child.removeAttribute(attr.name);
        }
      }

      if (tag === "a") {
        const href = safeUrl(child.getAttribute("href"));
        if (!href) child.removeAttribute("href");
        else {
          child.setAttribute("href", href);
          if (/^https?:/i.test(href)) {
            child.setAttribute("target", "_blank");
            child.setAttribute("rel", "noreferrer noopener");
          }
        }
      }
      if (tag === "img") {
        const src = safeUrl(child.getAttribute("src"), true);
        if (!src) child.remove();
        else {
          child.setAttribute("src", src);
          child.setAttribute("loading", "lazy");
        }
      }
      walk(child);
    }
  };

  walk(template.content);
  return template.content;
}

/** 把一段 Markdown 变成可安全插入页面的节点 */
export function renderMarkdown(text) {
  const box = document.createElement("div");
  box.className = "agent-markdown";
  const source = String(text || "");
  if (!source.trim()) return box;

  let html = "";
  try {
    html = marked.parse(source, { gfm: true, breaks: false });
  } catch {
    box.textContent = source;
    return box;
  }
  box.appendChild(sanitize(html));
  return box;
}

/** 消息时间：今天只显示时:分，更早显示月-日 时:分 */
export function fmtMessageTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (number) => String(number).padStart(2, "0");
  const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const now = new Date();
  const sameDay = date.getFullYear() === now.getFullYear()
    && date.getMonth() === now.getMonth()
    && date.getDate() === now.getDate();
  return sameDay ? clock : `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${clock}`;
}