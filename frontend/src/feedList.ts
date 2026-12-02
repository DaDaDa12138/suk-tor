import type { Torrent } from "./types";

/**
 * 静默刷新只做「插入」，不做「重排」。
 *
 * 旧实现是 `[...result.items, ...prev.filter(不在 result 里)]`：服务端第一页
 * 一旦因为 hide_viewed / 隐藏已下载而变化，已经在列表里的条目就会被搬到顶部，
 * 用户滚到一半看到已浏览内容重现、滚动位置乱跳。这里只把 prev 里没有的
 * infohash 插到最前，已有条目的相对顺序永远不动。
 */
export function mergeTopItems(
  prev: Torrent[],
  incoming: Torrent[],
): { items: Torrent[]; added: number } {
  const seen = new Set(prev.map((item) => item.infohash));
  const fresh = incoming.filter((item) => !seen.has(item.infohash));
  if (!fresh.length) return { items: prev, added: 0 };
  return { items: [...fresh, ...prev], added: fresh.length };
}

/** 标记已浏览：只改字段，不删条目、不改总数（删条目会让滚动位置和游标错位）。 */
export function markViewed(items: Torrent[], hashes: Iterable<string>): Torrent[] {
  const gone = new Set(hashes);
  let changed = false;
  const next = items.map((item) => {
    if (!gone.has(item.infohash) || item.viewed) return item;
    changed = true;
    return { ...item, viewed: true };
  });
  return changed ? next : items;
}

/** 顶部「有 N 条新内容」提示的显示条件：用户已经滚离顶部，且本次确实有新条目。 */
export function shouldDeferMerge(scrollY: number, added: number): boolean {
  return added > 0 && scrollY > 200;
}
