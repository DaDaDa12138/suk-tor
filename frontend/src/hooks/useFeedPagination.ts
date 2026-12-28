import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api";
import { dedupeTorrents, mergeTopItems, shouldDeferMerge, torrentListKey } from "../feedList";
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

/** 游标失效后自动重载首屏的可见提示（绑定所属查询签名）。 */
export type CursorNotice = { sig: string; tone: "info" | "error"; text: string };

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
  /** 分类/来源解析完成前禁止首屏/续页请求（含手动重试与游标恢复）。 */
  ready?: boolean;
  /** 当前列表来源：0=全局，>0=单个来源；结果提交后绑定来源，切换时不能复用旧来源状态。 */
  sourceId?: number;
  reloadKey: number;
  refreshToken: number;
  /** 全版本模式按独立规范 hash 作为列表身份，折叠模式按 group_key。 */
  allVersions?: boolean;
  /** 当前请求实际使用的排序/新发现/来源视图口径；只有结果成功提交后才更新给卡片文案。 */
  sort?: string;
  discover?: string;
  sourceView?: boolean;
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
  ready = true,
  sourceId = 0,
  reloadKey,
  refreshToken,
  allVersions = false,
  sort = "date",
  discover = "",
  sourceView = false,
  patch,
}: Args) {
  const [items, setItems] = useState<Torrent[]>([]);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  /**
   * 同步更新列表引用再提交 state：多个请求在同一批 React 提交前先后返回时，
   * 后到的合并/续页都基于最新列表计算，不会拿旧 itemsRef 覆盖已追加的下一页。
   */
  const commitItems = useCallback((updater: (prev: Torrent[]) => Torrent[]) => {
    const prev = itemsRef.current;
    const next = updater(prev);
    if (next === prev) return prev;
    itemsRef.current = next;
    setItems(next);
    return next;
  }, []);
  const [pendingNew, setPendingNew] = useState(0);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(0);
  const [loaded, setLoaded] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadKind, setLoadKind] = useState<FirstLoadKind>("initial");
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [errorKind, setErrorKind] = useState<FeedErrorKind | "">("");
  /** 当前 error 所属来源；切换来源首帧不显示另一来源的错误。 */
  const [errorSourceId, setErrorSourceId] = useState<number | null>(null);
  // 加载更多失败单独记：已经加载出来的内容不能被一条错误顶掉
  const [moreError, setMoreError] = useState("");
  const [moreErrorKind, setMoreErrorKind] = useState<FeedErrorKind | "">("");
  const [cursorNotice, setCursorNotice] = useState<CursorNotice | null>(null);
  /** 游标失效后阻断旧列表续页的查询签名；首屏成功提交或切到新查询才解除。 */
  const [cursorBlockedSig, setCursorBlockedSig] = useState<string | null>(null);
  /** 首屏请求在途（含静默刷新/游标恢复），用于让 canLoadMore 与 loadMore 守卫一致。 */
  const [firstPending, setFirstPending] = useState(false);
  const [done, setDone] = useState(false);
  const [discoverInfo, setDiscoverInfo] = useState<DiscoverInfo | null>(null);
  /** 当前 items 对应的筛选签名；和 filterSig 不同就说明屏幕上是上一次的结果。 */
  const [resultSig, setResultSig] = useState("");
  /** 当前 items 已提交来源；null 表示当前来源尚无成功结果。 */
  const [resultSourceId, setResultSourceId] = useState<number | null>(sourceId);
  /** 当前 items 对应的已提交模式；旧列表保留期间 UI/块 key 必须继续用它。 */
  const [resultAllVersions, setResultAllVersions] = useState(allVersions);
  /** 当前 items 对应的已提交排序/新发现口径；新请求未返回前卡片文案继续用旧值。 */
  const [resultSort, setResultSort] = useState(sort);
  const [resultDiscover, setResultDiscover] = useState(discover);
  /** 当前 items 对应的已提交来源视图口径；旧列表保留期间不提前显示/隐藏站点位次。 */
  const [resultSourceView, setResultSourceView] = useState(sourceView);

  // 游标：无限滚动不再用 page/offset（抓取插入新条目会让后面的页重复）
  const cursorRef = useRef("");
  // hideBefore：打开这一页的时间，只隐藏这之前下载过的番号，刚点的下载先留着
  const hideBeforeRef = useRef(Math.floor(Date.now() / 1000));
  const seq = useRef(0);
  // 已读但尚未合并的变更分组键：同一分组重复轮询只算一条，pendingNew 不累加。
  const pendingKeysRef = useRef<Set<string>>(new Set());
  const loadingRef = useRef(false);
  const lastSig = useRef(filterSig);
  const lastMode = useRef(allVersions);
  const allVersionsRef = useRef(allVersions);
  allVersionsRef.current = allVersions;
  const sortRef = useRef(sort);
  sortRef.current = sort;
  const discoverRef = useRef(discover);
  discoverRef.current = discover;
  const sourceViewRef = useRef(sourceView);
  sourceViewRef.current = sourceView;
  /** 当前 items 对应的模式；与 allVersions 不同即说明屏幕上是上一次模式的结果。 */
  const resultModeRef = useRef(allVersions);
  // 调用方通常传内联箭头函数；如果让它们进依赖，父组件每次重渲染都会重新拉第一页。
  // 这里只保留最新引用，加载函数本身保持稳定。
  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;
  const statsRef = useRef(onStats);
  statsRef.current = onStats;
  const sigRef = useRef(filterSig);
  sigRef.current = filterSig;
  const readyRef = useRef(ready);
  readyRef.current = ready;
  const resultSigRef = useRef(resultSig);
  resultSigRef.current = resultSig;
  const firstCtrl = useRef<AbortController | null>(null);
  const moreCtrl = useRef<AbortController | null>(null);
  // 同一查询已自动因 cursor_invalid 重载过一次；再失效就停止自动重试，避免死循环。
  const cursorRecoveryRef = useRef<{ sig: string; active: boolean }>({ sig: "", active: false });
  const cursorBlockedSigRef = useRef<string | null>(null);
  const sourceIdRef = useRef(sourceId);
  sourceIdRef.current = sourceId;
  const resultSourceIdRef = useRef<number | null>(resultSourceId);
  resultSourceIdRef.current = resultSourceId;
  const lastSourceRef = useRef(sourceId);

  // 来源切换：清掉旧来源的已提交列表/错误/分页状态，避免首帧、在途或失败时
  // 把另一来源的卡片、计数、版本合并或分页尾部当成当前来源显示。
  useEffect(() => {
    if (lastSourceRef.current === sourceId) return;
    lastSourceRef.current = sourceId;
    seq.current += 1;
    firstCtrl.current?.abort();
    firstCtrl.current = null;
    moreCtrl.current?.abort();
    moreCtrl.current = null;
    loadingRef.current = false;
    cursorRef.current = "";
    pendingKeysRef.current.clear();
    cursorBlockedSigRef.current = null;
    cursorRecoveryRef.current = { sig: "", active: false };
    resultSigRef.current = "";
    resultModeRef.current = allVersionsRef.current;
    resultSourceIdRef.current = null;
    itemsRef.current = [];
    setItems([]);
    setPendingNew(0);
    setTotal(0);
    setPages(0);
    setLoaded(0);
    setDone(false);
    setLoadingMore(false);
    setMoreError("");
    setMoreErrorKind("");
    setCursorNotice(null);
    setCursorBlockedSig(null);
    setResultSig("");
    setResultAllVersions(allVersionsRef.current);
    setResultSort(sortRef.current);
    setResultDiscover(discoverRef.current);
    setResultSourceView(sourceViewRef.current);
    setResultSourceId(null);
    setFirstPending(false);
    setError("");
    setErrorKind("");
    setErrorSourceId(null);
  }, [sourceId]);

  const loadFirst = useCallback(async (
    silent = false,
    opts: { cursorRecovery?: boolean; expectedSig?: string } = {},
  ) => {
    if (!readyRef.current) return;
    const recovery = Boolean(opts.cursorRecovery);
    const sig = sigRef.current;
    if (opts.expectedSig !== undefined && opts.expectedSig !== sig) return;
    const id = ++seq.current;
    const mode = allVersionsRef.current;
    const sortValue = sortRef.current;
    const discoverValue = discoverRef.current;
    const sourceViewValue = sourceViewRef.current;
    const sourceValue = sourceIdRef.current;
    const blockedSig = cursorBlockedSigRef.current;
    if (recovery) {
      setCursorNotice({ sig, tone: "info", text: "游标已失效，正在按当前筛选重新加载第一页…" });
    } else if (blockedSig === sig) {
      // 同一查询的恢复/刷新在途：阻断保持到首屏成功提交，期间只更新提示。
      setCursorNotice({ sig, tone: "info", text: "游标已失效，正在按当前筛选重新加载第一页…" });
    } else if (blockedSig === null) {
      // 没有阻断时开始普通查询/刷新：清掉旧查询的游标恢复提示与一次性重试标记。
      cursorRecoveryRef.current = { sig: "", active: false };
      setCursorNotice(null);
    }
    // 若旧列表 A 仍被阻断，切 B 的首屏请求不提前清除 A 的阻断与提示；
    // 只有匹配的首屏成功，或 B 成功替换旧列表时才在成功分支清理。
    const hasItems = resultSourceIdRef.current === sourceValue && itemsRef.current.length > 0;
    const kind: FirstLoadKind =
      !hasItems ? "initial" : resultSigRef.current !== sig || resultModeRef.current !== mode ? "scope" : "refresh";
    // 上一个首屏/续页请求已经过时：直接中止，既省带宽也避免它晚到后抢写状态。
    firstCtrl.current?.abort();
    firstCtrl.current = null;
    moreCtrl.current?.abort();
    moreCtrl.current = null;
    loadingRef.current = false;
    const controller = new AbortController();
    firstCtrl.current = controller;
    setFirstPending(true);
    if (!silent) {
      setLoading(true);
      setLoadKind(kind);
      setError("");
      setErrorKind("");
      setErrorSourceId(null);
      setMoreError("");
      setMoreErrorKind("");
      setLoadingMore(false);
    }
    // 已提交列表的游标/done 原子保留到新首屏成功提交：普通首屏待定、失败、
    // 取消或请求重叠期间都不能把清空值当成旧状态；只有 cursor_invalid 会主动清空并阻断。
    try {
      const result = await fetchRef.current(1, undefined, controller.signal);
      if (
        id !== seq.current
        || sig !== sigRef.current
        || mode !== allVersionsRef.current
        || sortValue !== sortRef.current
        || discoverValue !== discoverRef.current
        || sourceViewValue !== sourceViewRef.current
        || sourceValue !== sourceIdRef.current
      ) return;
      cursorRef.current = result.next_cursor || "";
      setDiscoverInfo(result.discover ?? null);
      resultSigRef.current = sig;
      resultModeRef.current = mode;
      resultSourceIdRef.current = sourceValue;
      setResultSourceId(sourceValue);
      setResultAllVersions(mode);
      setResultSort(sortValue);
      setResultDiscover(discoverValue);
      setResultSourceView(sourceViewValue);
      commitItems(() => dedupeTorrents(result.items, mode));
      setTotal(result.total);
      setPages(result.pages);
      setLoaded(1);
      // 只有一页时不要等触底再拿 page=2 才发现没有下一页
      setDone(!result.next_cursor);
      setResultSig(sig);
      setError("");
      setErrorKind("");
      setErrorSourceId(null);
      setMoreError("");
      setMoreErrorKind("");
      pendingKeysRef.current.clear();
      setPendingNew(0);
      const blockedBeforeSuccess = cursorBlockedSigRef.current;
      const wasBlocked = blockedBeforeSuccess !== null && blockedBeforeSuccess === sig;
      const hadBlock = blockedBeforeSuccess !== null;
      if (hadBlock) {
        cursorBlockedSigRef.current = null;
        setCursorBlockedSig(null);
      }
      if (recovery || wasBlocked) {
        cursorRecoveryRef.current = { sig, active: true };
        setCursorNotice({ sig, tone: "info", text: "游标已失效，已按当前筛选重新加载第一页" });
      } else if (hadBlock) {
        // 另一个查询成功替换了旧列表：旧阻断随旧列表一起结束，不把旧提示带到新结果。
        cursorRecoveryRef.current = { sig: "", active: false };
        setCursorNotice(null);
      }
      statsRef.current(result.total);
    } catch (err) {
      if (
        id !== seq.current
        || sig !== sigRef.current
        || mode !== allVersionsRef.current
        || sortValue !== sortRef.current
        || discoverValue !== discoverRef.current
        || sourceViewValue !== sourceViewRef.current
        || sourceValue !== sourceIdRef.current
      ) return;
      if (recovery || cursorBlockedSigRef.current === sig) {
        // 保留旧列表供查看，但继续阻断旧列表续页并给出明确失败提示，直到同查询首屏成功。
        cursorBlockedSigRef.current = sig;
        setCursorBlockedSig(sig);
        cursorRecoveryRef.current = { sig, active: true };
        setDone(true);
        setMoreError("");
        setMoreErrorKind("");
        setCursorNotice({
          sig,
          tone: "error",
          text: `游标已失效，重新加载第一页失败：${(err as Error).message || "加载失败"}`,
        });
        return;
      }
      if (!silent) {
        setError((err as Error).message || "加载失败");
        setErrorKind(classifyFeedError(err));
        setErrorSourceId(sourceValue);
      }
    } finally {
      if (id === seq.current) {
        if (firstCtrl.current === controller) firstCtrl.current = null;
        setFirstPending(false);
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
      setFirstPending(false);
      setLoading(false);
      setLoadKind("");
      setError("已取消本次加载");
      setErrorKind("cancelled");
      setErrorSourceId(sourceIdRef.current);
    }
    if (more) {
      setLoadingMore(false);
      setMoreError("已取消加载下一页");
      setMoreErrorKind("cancelled");
    }
  }, []);

  const loadMore = useCallback(async () => {
    if (!readyRef.current || firstCtrl.current || loadingRef.current || loading || loaded === 0 || done) return;
    if (resultSourceIdRef.current !== sourceIdRef.current) return;
    const sig = sigRef.current;
    const mode = allVersionsRef.current;
    const sortValue = sortRef.current;
    const discoverValue = discoverRef.current;
    const sourceValue = sourceIdRef.current;
    // 游标失效恢复/失败/手动重试期间阻断所有旧列表续页路径（触底/按钮/详情）；
    // 阻断与已提交列表及其签名同寿命，切到别的筛选请求未成功前也不能绕开。
    const blockedSig = cursorBlockedSigRef.current;
    if (blockedSig !== null && (blockedSig === sig || blockedSig === resultSigRef.current)) return;
    // 屏幕上的 items 还属于旧筛选/旧模式时不续页，避免把新结果拼到旧卡片后面。
    if (resultSigRef.current !== sig || resultModeRef.current !== mode) return;
    // 绝不在没有游标时按旧页码发 OFFSET 请求。
    if (!cursorRef.current) return;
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
      if (
        id !== seq.current
        || sig !== sigRef.current
        || mode !== allVersionsRef.current
        || sortValue !== sortRef.current
        || discoverValue !== discoverRef.current
        || sourceValue !== sourceIdRef.current
      ) return;
      if (resultSigRef.current !== sig || resultModeRef.current !== mode) return;
      cursorRef.current = result.next_cursor || "";
      if (!result.next_cursor) setDone(true);
      commitItems((prev) => {
        const seen = new Set(prev.map((item) => torrentListKey(item, mode)));
        const extra: Torrent[] = [];
        for (const item of result.items) {
          const key = torrentListKey(item, mode);
          if (seen.has(key)) continue;
          seen.add(key);
          extra.push(item);
        }
        return extra.length ? [...prev, ...extra] : prev;
      });
      setTotal(result.total);
      setPages(result.pages);
      setLoaded((value) => value + 1);
      statsRef.current(result.total);
      setError("");
      setErrorKind("");
      setErrorSourceId(null);
      setMoreError("");
      setMoreErrorKind("");
      cursorRecoveryRef.current = { sig: "", active: false };
      setCursorNotice(null);
    } catch (err) {
      if (
        id !== seq.current
        || sig !== sigRef.current
        || mode !== allVersionsRef.current
        || sortValue !== sortRef.current
        || discoverValue !== discoverRef.current
        || sourceValue !== sourceIdRef.current
      ) return;
      if (err instanceof ApiError && err.code === "cursor_invalid") {
        // 筛选/排序签名变了、旧版游标或 JavDB 位次采样更新：旧游标已作废，
        // 丢弃它并用当前查询重载首屏；旧响应若已切筛选会在上面的守卫里直接丢弃。
        cursorRef.current = "";
        setMoreError("");
        setMoreErrorKind("");
        loadingRef.current = false;
        setLoadingMore(false);
        cursorBlockedSigRef.current = sig;
        setCursorBlockedSig(sig);
        if (cursorRecoveryRef.current.active && cursorRecoveryRef.current.sig === sig) {
          setDone(true);
          setCursorNotice({
            sig,
            tone: "error",
            text: "游标连续失效，已停止自动重试；请重新加载第一页或调整筛选",
          });
          return;
        }
        cursorRecoveryRef.current = { sig, active: true };
        setDone(true);
        setCursorNotice({ sig, tone: "info", text: "游标已失效，正在按当前筛选重新加载第一页…" });
        void loadFirst(true, { cursorRecovery: true });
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
  }, [loading, loaded, done, loadFirst]);

  // 静默刷新按列表身份键合并：已有项原地更新，只有真正的新头部内容才
  // 插到最前；用户已经滚离顶部时先挂横幅，等人回顶或点横幅后由服务端
  // 权威第一页重建列表，避免正在看的卡片被顶走。
  const mergeTop = useCallback(async () => {
    if (!readyRef.current) return;
    if (resultSourceIdRef.current !== sourceIdRef.current) return;
    const id = seq.current;
    const sig = sigRef.current;
    const mode = allVersionsRef.current;
    const sortValue = sortRef.current;
    const discoverValue = discoverRef.current;
    const sourceValue = sourceIdRef.current;
    // 旧结果仍显示、首屏/续页在途或游标恢复阻断期间不静默合并，避免覆盖重载结果。
    if (resultSigRef.current !== sig || resultModeRef.current !== mode) return;
    const blockedSig = cursorBlockedSigRef.current;
    if (blockedSig !== null && (blockedSig === sig || blockedSig === resultSigRef.current)) return;
    if (firstCtrl.current || loadingRef.current) return;
    try {
      const result = await fetchRef.current(1);
      if (
        id !== seq.current
        || sig !== sigRef.current
        || mode !== allVersionsRef.current
        || sortValue !== sortRef.current
        || discoverValue !== discoverRef.current
        || sourceValue !== sourceIdRef.current
      ) return;
      if (resultSigRef.current !== sig || resultModeRef.current !== mode) return;
      const blockedAfter = cursorBlockedSigRef.current;
      if (blockedAfter !== null && (blockedAfter === sig || blockedAfter === resultSigRef.current)) return;
      const merged = mergeTopItems(itemsRef.current, result.items, mode);
      if (merged.changed > 0) {
        if (shouldDeferMerge(window.scrollY, merged.changed)) {
          merged.changedKeys.forEach((key) => pendingKeysRef.current.add(key));
          setPendingNew(pendingKeysRef.current.size);
        } else {
          pendingKeysRef.current.clear();
          setPendingNew(0);
          commitItems(() => merged.items);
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
    if (!readyRef.current) return;
    if (resultSourceIdRef.current !== sourceIdRef.current) return;
    pendingKeysRef.current.clear();
    setPendingNew(0);
    window.scrollTo({ top: 0 });
    void loadFirst(true);
  }, [loadFirst]);

  // 下载成功：只把这张卡（以及同番号的其它版本）改成「已添加」，
  // 不走 loadFirst()——那会把列表截回第一页，滚动位置跟着乱跳。
  useEffect(() => {
    if (!patch) return;
    commitItems((prev) =>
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
  }, [patch, commitItems]);

  // 筛选条件变了：不清空屏幕上的内容，只把滚动拉回顶部；hook 里 resultSig 还停在
  // 上一个签名，界面据此把旧卡片标成「上一次筛选结果」直到新数据落地。
  // 旧代码之所以清空，是怕旧卡片被当成新筛选的结果——现在有了 stale 标记和
  // 请求序号，清空反而会让慢查询期间页面只剩骨架，还造成滚动/列数跳动。
  useEffect(() => {
    if (!activated || !ready) return;
    if (lastSig.current !== filterSig || lastMode.current !== allVersions) {
      lastSig.current = filterSig;
      lastMode.current = allVersions;
      pendingKeysRef.current.clear();
      setPendingNew(0);
      // 筛选/模式一变列表就从第一页重新开始，滚动位置必须一起回顶，
      // 否则停在上一屏底部会看到空白，接着触底又把旧筛选的下一页拼进来。
      window.scrollTo({ top: 0 });
    }
    void loadFirst();
  }, [activated, ready, allVersions, loadFirst, reloadKey, refreshToken, filterSig]);

  const sourceMatched = resultSourceId === sourceId;
  const visibleError = errorSourceId === sourceId ? error : "";
  const visibleErrorKind = visibleError ? errorKind : "";
  const displayItems = sourceMatched ? items : [];
  const displayPendingNew = sourceMatched ? pendingNew : 0;
  const displayTotal = sourceMatched ? total : 0;
  const displayPages = sourceMatched ? pages : 0;
  const displayLoaded = sourceMatched ? loaded : 0;
  const displayDone = sourceMatched ? done : false;
  const displayLoadingMore = sourceMatched ? loadingMore : false;
  const displayMoreError = sourceMatched ? moreError : "";
  const displayMoreErrorKind = sourceMatched ? moreErrorKind : "";
  const displayDiscoverInfo = sourceMatched ? discoverInfo : null;
  // 来源不匹配时首帧即进入当前来源的加载态；当前来源失败则显示其错误而不是旧来源内容。
  const displayLoading = sourceMatched ? loading : (visibleError ? false : true);
  const stale = sourceMatched && items.length > 0 && (resultSig !== filterSig || resultAllVersions !== allVersions);
  // 阻断与已提交列表及其签名同寿命：旧列表还在屏幕上，就算当前筛选已切走也仍处于阻断。
  const cursorBlocked = sourceMatched && cursorBlockedSig !== null && cursorBlockedSig === resultSig;
  // 提示绑定实际当前查询与已提交结果：B 首屏失败时不把 A 的提示/重试操作显示到 B。
  const visibleCursorNotice = sourceMatched
    && cursorNotice !== null
    && cursorNotice.sig === filterSig
    && cursorNotice.sig === resultSig
    ? cursorNotice
    : null;
  const loadMoreAvailable = sourceMatched
    && Boolean(cursorRef.current)
    && displayLoaded > 0
    && displayLoaded < displayPages
    && !displayDone
    && !displayLoading
    && !displayLoadingMore
    && !firstPending
    && !cursorBlocked
    && resultSig === filterSig
    && resultAllVersions === allVersions;
  const canLoadMore = loadMoreAvailable && ready;

  return {
    items: displayItems, setItems, itemsRef, pendingNew: displayPendingNew,
    total: displayTotal, pages: displayPages, loaded: displayLoaded,
    loading: displayLoading, loadKind, loadingMore: displayLoadingMore,
    error: visibleError, errorKind: visibleErrorKind,
    moreError: displayMoreError, moreErrorKind: displayMoreErrorKind, done: displayDone,
    cursorNotice: visibleCursorNotice, cursorBlocked, canLoadMore, loadMoreAvailable,
    resultSig, resultSourceId, resultAllVersions, resultSort, resultDiscover, resultSourceView, stale,
    cursorRef, hideBeforeRef, discoverInfo: displayDiscoverInfo,
    loadFirst, loadMore, mergeTop, applyPending, cancel,
  };
}
