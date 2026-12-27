import type { Torrent } from "./types";

/** 规范 hash：与后端写入、发送链路一致，统一 trim + 小写。 */
export function canonicalInfohash(infohash: string | null | undefined): string {
  return String(infohash ?? "").trim().toLowerCase();
}

/** 折叠模式的分组键：后端返回 group_key，缺省按番号/哈希推导。 */
export function torrentGroupKey(item: Torrent): string {
  if (item.group_key) return item.group_key;
  return item.code_key ? `c:${item.code_key}` : `h:${canonicalInfohash(item.infohash)}`;
}

/**
 * 全版本模式的版本键：每个独立 hash 一张卡，使用与后端 h:<hash> 兼容的
 * 规范键（小写 hash），不能沿用同番号共享的 group_key。
 */
export function torrentVersionKey(item: Torrent): string {
  return `h:${canonicalInfohash(item.infohash)}`;
}

/** 列表身份键：折叠按 group_key，全版本按独立 hash。 */
export function torrentListKey(item: Torrent, allVersions = false): string {
  return allVersions ? torrentVersionKey(item) : torrentGroupKey(item);
}

/** 按列表身份去重（保留首次出现顺序）；无重复时返回原数组。 */
export function dedupeTorrents(items: Torrent[], allVersions = false): Torrent[] {
  const seen = new Set<string>();
  const out: Torrent[] = [];
  for (const item of items) {
    const key = torrentListKey(item, allVersions);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out.length === items.length ? items : out;
}

/**
 * 静默刷新：按列表身份键合并，不重排已有卡片。
 *
 * - 折叠模式按 group_key、全版本模式按规范 hash；已存在项原地更新字段
 *   （代表种子换了也不新增卡片）；
 * - 未见过的键：只有当它出现在第一页里、且排在首个已有键之前时，才视为
 *   真正的新头部内容插到最前；其余未见项留待用户回顶/手动刷新时由
 *   服务端权威列表重建，避免把翻页边界当成新内容。
 * - 同一批响应内的重复键只保留首次出现，避免重复计数或重复插卡；
 * - 不移动已有项的相对位置；推荐种子变化不会让卡片跳动或重复。
 */
export function mergeTopItems(
  prev: Torrent[],
  incoming: Torrent[],
  allVersions = false,
): { items: Torrent[]; added: number; updated: number; changed: number; changedKeys: string[] } {
  const keyOf = (item: Torrent) => torrentListKey(item, allVersions);
  const prevByKey = new Map(prev.map((item) => [keyOf(item), item]));
  const firstExistingIdx = incoming.findIndex((item) => prevByKey.has(keyOf(item)));
  const topNew: Torrent[] = [];
  const updates = new Map<string, Torrent>();
  const changedKeys = new Set<string>();
  const seenIncoming = new Set<string>();
  let updated = 0;
  incoming.forEach((item, idx) => {
    const key = keyOf(item);
    if (seenIncoming.has(key)) return;
    seenIncoming.add(key);
    const old = prevByKey.get(key);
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
  const next = prev.map((item) => updates.get(keyOf(item)) ?? item);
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
