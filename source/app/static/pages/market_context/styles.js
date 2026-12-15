/**
 * 环境与事件页局部样式。
 *
 * 该页此前完全没有样式（`.mc-*` 在任何样式表里都不存在），渲染结果是一堆
 * 裸 `<section>/<ul>`，与全站「冷白半透明 + 青绿」语言割裂。这里只补齐本页
 * 需要的卡片、分组、键值行与状态标签，复用全站语义令牌
 * （--surface-elevated / --border / --ink / --accent 等），不新建主题。
 */

const MC_STYLE_HREF = "/static/pages/market_context/context.css";
const MC_STYLE_KEY = "market_context/context.css";

const pendingStyles = new WeakMap();

export function ensureContextStyles() {
  if (typeof document === "undefined") return Promise.resolve();
  let link = document.querySelector(`link[rel="stylesheet"][href*="${MC_STYLE_KEY}"]`);
  if (link?.sheet) return Promise.resolve();
  if (link && pendingStyles.has(link)) return pendingStyles.get(link);
  const created = !link;
  link ||= document.createElement("link");
  link.rel = "stylesheet";
  link.href = MC_STYLE_HREF;
  const ready = new Promise((resolve, reject) => {
    link.addEventListener("load", resolve, { once: true });
    link.addEventListener("error", () => {
      link.remove();
      pendingStyles.delete(link);
      reject(new Error("环境页面样式加载失败"));
    }, { once: true });
  });
  pendingStyles.set(link, ready);
  if (created) document.head.appendChild(link);
  return ready;
}
