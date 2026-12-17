import type { Torrent } from "./types";

/** 稳定分组键：后端返回 group_key，缺省按番号/哈希推导。 */
export function torrentGroupKey(item: Torrent): string {
  if (item.group_key) return item.group_key;
  return item.code_key ? `c:${item.code_key}` : `h:${item.infohash}`;
}

/**
 * 静默刷新：按后端分组键合并，不重排已有卡片。
 *
 * - 已存在分组：原地更新字段（代表种子换了也不新增卡片）；
 * - 未见过的分组：只有当它出现在第一页里、且排在首个已有分组之前时，才视为
 *   真正的新头部内容插到最前；其余未见分组留待用户回顶/手动刷新时由
 *   服务端权威列表重建，避免把翻页边界当成新内容。
 * - 不移动已有分组的相对位置；推荐种子变化不会让卡片跳动或重复。
 */
export function mergeTopItems(
  prev: Torrent[],
  incoming: Torrent[],
): { items: Torrent[]; added: number; updated: number; changed: number; changedKeys: string[] } {
  const prevByGroup = new Map(prev.map((item) => [torrentGroupKey(item), item]));
  const firstExistingIdx = incoming.findIndex((item) => prevByGroup.has(torrentGroupKey(item)));
  const topNew: Torrent[] = [];
  const updates = new Map<string, Torrent>();
  const changedKeys = new Set<string>();
  let updated = 0;
  incoming.forEach((item, idx) => {
    const key = torrentGroupKey(item);
    const old = prevByGroup.get(key);
    if (old) {
      if (JSON.stringify(old) !== JSON.stringify(item)) {
        updates.set(key, item);
        changedKeys.add(key);
        updated += 1;
      }
    } else if (firstExistingIdx === -1 || idx < firstExistingIdx) {
      topNew.push(item);
      changedKeys.add(key);
    }
  });
  const added = topNew.length;
  if (!added && !updated) return { items: prev, added: 0, updated: 0, changed: 0, changedKeys: [] };
  const next = prev.map((item) => updates.get(torrentGroupKey(item)) ?? item);
  return { items: [...topNew, ...next], added, updated, changed: added + updated, changedKeys: [...changedKeys] };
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

/** 顶部「有 N 条新内容」提示的显示条件：用户已经滚离顶部，且本次确有新增或更新。 */
export function shouldDeferMerge(scrollY: number, added: number): boolean {
  return added > 0 && scrollY > 200;
}
