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

/** 首屏/续页请求的客户端时限：到点主动中止并按「超时」展示，而不是无限等下去。 */
export const FEED_TIMEOUT_MS = 30_000;

export type FeedErrorKind = "timeout" | "cancelled" | "network" | "server" | "client" | "unknown";

/** 首屏请求的三种来由：首载（无内容）、切筛选（旧内容还在）、同 scope 刷新。 */
export type FirstLoadKind = "" | "initial" | "scope" | "refresh";

export function classifyFeedError(err: unknown): FeedErrorKind {
  if (err instanceof ApiError) {
    if (err.code === "timeout") return "timeout";
    if (err.code === "cancelled") return "cancelled";
    if (err.status >= 500) return "server";
    if (err.status >= 400) return "client";
    return "unknown";
  }
  if (err instanceof DOMException) {
    if (err.name === "TimeoutError") return "timeout";
    if (err.name === "AbortError") return "cancelled";
    return "unknown";
  }
  if (err instanceof TypeError) return "network";
  const message = err instanceof Error ? err.message : String(err ?? "");
  if (/超时|timeout/i.test(message)) return "timeout";
  if (/取消|cancel|abort/i.test(message)) return "cancelled";
  if (/网络|network|failed to fetch|load failed/i.test(message)) return "network";
  return "unknown";
}

type Args = {
  fetchPage: (page: number, cursor?: string, signal?: AbortSignal) => Promise<FeedResponse>;
  onStats: (total: number) => void;
  filterSig: string;
  activated: boolean;
  reloadKey: number;
  refreshToken: number;
  patch?: DownloadPatch | null;
};

/**
 * 列表分页：首屏、触底续页、静默合并新条目、筛选切换。
 *
 * 三条规则，缺一条就会出「旧数据冒充新筛选」的问题：
 * 1. 每次首屏请求带 `seq`，回来时对不上就丢弃；切筛选还会中止上一个请求。
 * 2. 切筛选不清空已显示内容，而是让 `stale` 为真：界面明确标成「上一次的结果」，
 *    新结果回来再整体替换。同 scope 刷新（reloadKey/refreshToken）连 stale 都不是。
 * 3. 下一页失败只写 moreError，不动 items/total；首屏失败只写 error，旧内容照旧留着。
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
  const [loadKind, setLoadKind] = useState<FirstLoadKind>("initial");
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [errorKind, setErrorKind] = useState<FeedErrorKind | "">("");
  // 加载更多失败单独记：已经加载出来的内容不能被一条错误顶掉
  const [moreError, setMoreError] = useState("");
  const [moreErrorKind, setMoreErrorKind] = useState<FeedErrorKind | "">("");
  const [done, setDone] = useState(false);
  const [discoverInfo, setDiscoverInfo] = useState<DiscoverInfo | null>(null);
  /** 当前 items 对应的筛选签名；和 filterSig 不同就说明屏幕上是上一次的结果。 */
  const [resultSig, setResultSig] = useState("");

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
  const sigRef = useRef(filterSig);
  sigRef.current = filterSig;
  const resultSigRef = useRef(resultSig);
  resultSigRef.current = resultSig;
  const firstCtrl = useRef<AbortController | null>(null);
  const moreCtrl = useRef<AbortController | null>(null);

  const loadFirst = useCallback(async (silent = false) => {
    const id = ++seq.current;
    const sig = sigRef.current;
    const hasItems = itemsRef.current.length > 0;
    const kind: FirstLoadKind = !hasItems ? "initial" : resultSigRef.current !== sig ? "scope" : "refresh";
    // 上一个首屏/续页请求已经过时：直接中止，既省带宽也避免它晚到后抢写状态。
    firstCtrl.current?.abort();
    firstCtrl.current = null;
    moreCtrl.current?.abort();
    moreCtrl.current = null;
    loadingRef.current = false;
    const controller = new AbortController();
    firstCtrl.current = controller;
    if (!silent) {
      setLoading(true);
      setLoadKind(kind);
      setError("");
      setErrorKind("");
      setMoreError("");
      setMoreErrorKind("");
      setLoadingMore(false);
    }
    // hideBefore 在会话开始时定一次：每次 loadFirst 都刷新它，会让「加载期间
    // 点过下载」的条目在下一次刷新后突然消失，滚动位置和 total 一起跳。
    cursorRef.current = "";
    setDone(false);
    try {
      const result = await fetchRef.current(1, undefined, controller.signal);
      if (id !== seq.current) return;
      cursorRef.current = result.next_cursor || "";
      setDiscoverInfo(result.discover ?? null);
      setItems(result.items);
      setTotal(result.total);
      setPages(result.pages);
      setLoaded(1);
      // 只有一页时不要等触底再拿 page=2 才发现没有下一页
      setDone(!result.next_cursor);
      resultSigRef.current = sig;
      setResultSig(sig);
      setError("");
      setErrorKind("");
      setMoreError("");
      setMoreErrorKind("");
      pendingKeysRef.current.clear();
      setPendingNew(0);
      statsRef.current(result.total);
    } catch (err) {
      if (id !== seq.current) return;
      if (!silent) {
        setError((err as Error).message || "加载失败");
        setErrorKind(classifyFeedError(err));
      }
    } finally {
      if (id === seq.current) {
        if (firstCtrl.current === controller) firstCtrl.current = null;
        // 静默刷新也可能取代一个还没回来的首屏请求：这里统一收尾，避免 loading 卡住
        setLoading(false);
        setLoadKind("");
      }
    }
  }, []);

  /** 用户主动取消：作废在途响应并给出明确的「已取消」状态，而不是干等。 */
  const cancel = useCallback(() => {
    const first = firstCtrl.current;
    const more = moreCtrl.current;
    if (!first && !more) return;
    seq.current += 1;
    first?.abort();
    more?.abort();
    firstCtrl.current = null;
    moreCtrl.current = null;
    loadingRef.current = false;
    if (first) {
      setLoading(false);
      setLoadKind("");
      setError("已取消本次加载");
      setErrorKind("cancelled");
    }
    if (more) {
      setLoadingMore(false);
      setMoreError("已取消加载下一页");
      setMoreErrorKind("cancelled");
    }
  }, []);

  const loadMore = useCallback(async () => {
    if (loadingRef.current || loading || loaded === 0 || done) return;
    loadingRef.current = true;
    setLoadingMore(true);
    setMoreError("");
    setMoreErrorKind("");
    const id = seq.current;
    moreCtrl.current?.abort();
    const controller = new AbortController();
    moreCtrl.current = controller;
    try {
      const result = await fetchRef.current(loaded + 1, cursorRef.current, controller.signal);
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
      setErrorKind("");
      setMoreError("");
      setMoreErrorKind("");
    } catch (err) {
      if (id !== seq.current) return;
      if (err instanceof ApiError && err.code === "cursor_invalid") {
        // 筛选/排序签名变了或游标过期：继续用旧游标只会重复或跳页。
        // 明确丢弃游标并从第一页重新加载，由服务端给出权威列表。
        cursorRef.current = "";
        setMoreError((err as Error).message);
        setMoreErrorKind("client");
        setDone(true);
        loadingRef.current = false;
        setLoadingMore(false);
        void loadFirst(true);
        return;
      }
      // 下一页失败只影响下一页：items/total/loaded 全部保持原样
      setMoreError((err as Error).message || "加载下一页失败");
      setMoreErrorKind(classifyFeedError(err));
    } finally {
      if (id === seq.current) {
        if (moreCtrl.current === controller) moreCtrl.current = null;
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

  // 筛选条件变了：不清空屏幕上的内容，只把滚动拉回顶部；hook 里 resultSig 还停在
  // 上一个签名，界面据此把旧卡片标成「上一次筛选结果」直到新数据落地。
  // 旧代码之所以清空，是怕旧卡片被当成新筛选的结果——现在有了 stale 标记和
  // 请求序号，清空反而会让慢查询期间页面只剩骨架，还造成滚动/列数跳动。
  useEffect(() => {
    if (!activated) return;
    if (lastSig.current !== filterSig) {
      lastSig.current = filterSig;
      pendingKeysRef.current.clear();
      setPendingNew(0);
      // 筛选一变列表就从第一页重新开始，滚动位置必须一起回顶，
      // 否则停在上一屏底部会看到空白，接着触底又把旧筛选的下一页拼进来。
      window.scrollTo({ top: 0 });
    }
    void loadFirst();
  }, [activated, loadFirst, reloadKey, refreshToken, filterSig]);

  const stale = items.length > 0 && resultSig !== filterSig;

  return {
    items, setItems, itemsRef, pendingNew, total, pages, loaded,
    loading, loadKind, loadingMore, error, errorKind, moreError, moreErrorKind, done,
    resultSig, stale,
    cursorRef, hideBeforeRef, discoverInfo,
    loadFirst, loadMore, mergeTop, applyPending, cancel,
  };
}
