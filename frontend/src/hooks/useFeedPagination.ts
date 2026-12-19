import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api";
import { mergeTopItems, shouldDeferMerge, torrentGroupKey } from "../feedList";
import type { DiscoverInfo, FeedResponse, Torrent } from "../types";

export type DownloadPatch = {
  infohash: string;
  status: string;
  code_key?: string | null;
  deferred?: boolean;
  at: number;
};

type Args = {
  fetchPage: (page: number, cursor?: string) => Promise<FeedResponse>;
  onStats: (total: number) => void;
  filterSig: string;
  activated: boolean;
  reloadKey: number;
  refreshToken: number;
  patch?: DownloadPatch | null;
};

/**
 * 列表分页：首屏、触底续页、静默合并新条目、筛选重置。
 *
 * 这一块最容易出错的是「序号」：筛选一变就要把旧请求作废，否则晚到的第二页
 * 会拼到新列表后面。所有请求都带同一个 `seq`，回来时对不上就丢弃。
 */
export function useFeedPagination({
  fetchPage,
  onStats,
  filterSig,
  activated,
  reloadKey,
  refreshToken,
  patch,
}: Args) {
  const [items, setItems] = useState<Torrent[]>([]);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const [pendingNew, setPendingNew] = useState(0);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(0);
  const [loaded, setLoaded] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  // 加载更多失败单独记：已经加载出来的内容不能被一条错误顶掉
  const [moreError, setMoreError] = useState("");
  const [done, setDone] = useState(false);
  const [discoverInfo, setDiscoverInfo] = useState<DiscoverInfo | null>(null);

  // 游标：无限滚动不再用 page/offset（抓取插入新条目会让后面的页重复）
  const cursorRef = useRef("");
  // hideBefore：打开这一页的时间，只隐藏这之前下载过的番号，刚点的下载先留着
  const hideBeforeRef = useRef(Math.floor(Date.now() / 1000));
  const seq = useRef(0);
  // 已读但尚未合并的变更分组键：同一分组重复轮询只算一条，pendingNew 不累加。
  const pendingKeysRef = useRef<Set<string>>(new Set());
  const loadingRef = useRef(false);
  const lastSig = useRef(filterSig);
  // 调用方通常传内联箭头函数；如果让它们进依赖，父组件每次重渲染都会重新拉第一页。
  // 这里只保留最新引用，加载函数本身保持稳定。
  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;
  const statsRef = useRef(onStats);
  statsRef.current = onStats;

  const loadFirst = useCallback(
    async (silent = false) => {
      const id = ++seq.current;
      if (!silent) setLoading(true);
      // hideBefore 在会话开始时定一次：每次 loadFirst 都刷新它，会让「加载期间
      // 点过下载」的条目在下一次刷新后突然消失，滚动位置和 total 一起跳。
      cursorRef.current = "";
      setDone(false);
      try {
        const result = await fetchRef.current(1);
        if (id !== seq.current) return;
        cursorRef.current = result.next_cursor || "";
        setDiscoverInfo(result.discover ?? null);
        setItems(result.items);
        setTotal(result.total);
        setPages(result.pages);
        setLoaded(1);
        // 只有一页时不要等触底再拿 page=2 才发现没有下一页
        setDone(!result.next_cursor);
        setError("");
        setMoreError("");
        pendingKeysRef.current.clear();
        setPendingNew(0);
        statsRef.current(result.total);
      } catch (err) {
        if (id !== seq.current) return;
        if (!silent) setError((err as Error).message);
      } finally {
        if (id === seq.current && !silent) setLoading(false);
      }
    },
    [],
  );

  const loadMore = useCallback(async () => {
    if (loadingRef.current || loading || loaded === 0 || done) return;
    loadingRef.current = true;
    setLoadingMore(true);
    const id = seq.current;
    try {
      const result = await fetchRef.current(loaded + 1, cursorRef.current);
      if (id !== seq.current) return;
      cursorRef.current = result.next_cursor || "";
      if (!result.next_cursor) setDone(true);
      setItems((prev) => {
        const seen = new Set(prev.map((item) => torrentGroupKey(item)));
        const extra = result.items.filter((item) => !seen.has(torrentGroupKey(item)));
        return extra.length ? [...prev, ...extra] : prev;
      });
      setTotal(result.total);
      setPages(result.pages);
      setLoaded((value) => value + 1);
      statsRef.current(result.total);
      setError("");
      setMoreError("");
    } catch (err) {
      if (id !== seq.current) return;
      if (err instanceof ApiError && err.code === "cursor_invalid") {
        // 筛选/排序签名变了或游标过期：继续用旧游标只会重复或跳页。
        // 明确丢弃游标并从第一页重新加载，由服务端给出权威列表。
        cursorRef.current = "";
        setMoreError((err as Error).message);
        setDone(true);
        loadingRef.current = false;
        setLoadingMore(false);
        void loadFirst(true);
        return;
      }
      setMoreError((err as Error).message);
    } finally {
      if (id === seq.current) {
        loadingRef.current = false;
        setLoadingMore(false);
      }
    }
  }, [loading, loaded, done]);

  // 静默刷新按后端分组键合并：已有分组原地更新，只有真正的新头部内容才
  // 插到最前；用户已经滚离顶部时先挂横幅，等人回顶或点横幅后由服务端
  // 权威第一页重建列表，避免正在看的卡片被顶走。
  const mergeTop = useCallback(async () => {
    const id = seq.current;
    try {
      const result = await fetchRef.current(1);
      if (id !== seq.current) return;
      const merged = mergeTopItems(itemsRef.current, result.items);
      if (merged.changed > 0) {
        if (shouldDeferMerge(window.scrollY, merged.changed)) {
          merged.changedKeys.forEach((key) => pendingKeysRef.current.add(key));
          setPendingNew(pendingKeysRef.current.size);
        } else {
          pendingKeysRef.current.clear();
          setPendingNew(0);
          setItems(merged.items);
        }
      }
      setTotal(result.total);
      setPages(result.pages);
      statsRef.current(result.total);
    } catch {
      /* 静默刷新失败不打扰用户，下一轮再试 */
    }
  }, []);

  const applyPending = useCallback(() => {
    pendingKeysRef.current.clear();
    setPendingNew(0);
    window.scrollTo({ top: 0 });
    void loadFirst(true);
  }, [loadFirst]);

  // 下载成功：只把这张卡（以及同番号的其它版本）改成「已添加」，
  // 不走 loadFirst()——那会把列表截回第一页，滚动位置跟着乱跳。
  useEffect(() => {
    if (!patch) return;
    setItems((prev) =>
      prev.map((item) => {
        if (patch.deferred) {
          return item.infohash === patch.infohash ? { ...item, deferred: true } : item;
        }
        if (item.infohash === patch.infohash) {
          return { ...item, deferred: false, downloaded: true, download_status: patch.status as Torrent["download_status"], code_downloaded: true };
        }
        if (patch.code_key && item.code_key === patch.code_key) {
          return { ...item, code_downloaded: true };
        }
        return item;
      }),
    );
  }, [patch]);

  // 筛选条件变了就先清空列表：否则新数据回来之前，旧卡片还挂在屏幕上，
  // 点开的详情会拿着上一套筛选的列表做「下一条」，翻出来的是不该出现的条目。
  useEffect(() => {
    if (!activated) return;
    if (lastSig.current !== filterSig) {
      lastSig.current = filterSig;
      setItems([]);
      setLoaded(0);
      setTotal(0);
      setPages(0);
      pendingKeysRef.current.clear();
      setPendingNew(0);
      // 筛选一变列表就从第一页重新开始，滚动位置必须一起回顶，
      // 否则停在上一屏底部会看到空白，接着触底又把旧筛选的下一页拼进来。
      window.scrollTo({ top: 0 });
    }
    void loadFirst();
  }, [activated, loadFirst, reloadKey, refreshToken, filterSig]);

  return {
    items, setItems, itemsRef, pendingNew, total, pages, loaded,
    loading, loadingMore, error, moreError, done,
    cursorRef, hideBeforeRef, discoverInfo,
    loadFirst, loadMore, mergeTop, applyPending,
  };
}
