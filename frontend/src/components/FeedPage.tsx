import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "../api";
import type { Category, FilterOption, JavdbFacets, Source, SourcePreset, Torrent } from "../types";
import { TorrentCard } from "./TorrentCard";
import { VersionsModal } from "./VersionsModal";
import { useToast } from "../ui";
import { bytes } from "../format";
import { feedShareUrl, readFeedState, writeFeedState, type FeedState } from "../urlState";
import { feedQueryFrom, feedStateToInputs } from "../feedQuery";
import { mergeTopItems, shouldDeferMerge } from "../feedList";
import { activeFilters } from "../feedFilters";

const DAYS = [
  { value: 0, label: "全部时间" },
  { value: 1, label: "最近 24 小时" },
  { value: 3, label: "最近 3 天" },
  { value: 7, label: "最近 7 天" },
  { value: 30, label: "最近 30 天" },
];

// JavDB 的分面分类只有这几种；老数据里偶尔混进来的 Sukebei 分类（2_2 等）不显示
const JD_SCOPES = new Set(["censored", "uncensored", "western", "fc2", "anime", "ranking"]);

const SIZES = [
  { value: 0, label: "全部体积" },
  { value: 1024 ** 3, label: "≥ 1 GB" },
  { value: 3 * 1024 ** 3, label: "≥ 3 GB" },
  { value: 5 * 1024 ** 3, label: "≥ 5 GB" },
  { value: 10 * 1024 ** 3, label: "≥ 10 GB" },
];

const AUTO_REFRESH_MS = 60_000;

const SORTS = [
  { value: "date", label: "最新发布" },
  // 番号站（JavDB）列表按「最近收录」排，条目本身的发行日期可能是十几年前
  { value: "added", label: "最近收录" },
  // 评分只有 JavDB 有的番号才有，没评分的排在最后（不是 0 分）
  { value: "rating", label: "评分最高" },
  { value: "seeders", label: "做种最多" },
  { value: "leechers", label: "下载最多" },
  { value: "size", label: "体积最大" },
];

/**
 * 分块虚拟化：每 48 条一个 grid 块，离视口超过约 1200px 的块只留一个等高的占位 div。
 *
 * 为什么按块而不是按卡片：布局是 `auto-fill minmax(220px,1fr)`，列数随窗口宽度变化，
 * 单卡位置算起来很脆；按块测量高度、整块卸载既保住滚动位置，又不用管断点。
 * 占位高度用 ResizeObserver 实测，回滚上来时不会跳。
 */
function VirtualBlock({
  id,
  initialHeight,
  onHeight,
  children,
}: {
  id: string;
  initialHeight: number;
  onHeight: (id: string, height: number) => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [height, setHeight] = useState(initialHeight);
  const [active, setActive] = useState(true);

  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      ([entry]) => setActive(entry.isIntersecting),
      { rootMargin: "1200px 0px 1200px 0px" },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    const el = ref.current;
    if (!el || !active) return;
    const ro = new ResizeObserver((entries) => {
      const next = Math.round(entries[0]?.contentRect.height ?? 0);
      if (next > 0) {
        setHeight(next);
        onHeight(id, next);
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [active, id, onHeight]);

  return (
    <div
      ref={ref}
      className="feed-block"
      style={active ? undefined : { height: height || 900 }}
      data-block-id={id}
      data-virtualized={active ? "0" : "1"}
    >
      {active ? children : null}
    </div>
  );
}

export function FeedPage({
  blur,
  pageSize,
  onOpen,
  onFeedApi,
  onDownload,
  busy,
  justAdded,
  patch,
  refreshToken,
  onStats,
  tagJump,
  active = true,
}: {
  blur: boolean;
  pageSize: number;
  onOpen: (item: Torrent, list?: Torrent[]) => void;
  /** 把「当前列表 / 还能不能再拉」交给上层，详情弹窗翻到末尾时能自动续页 */
  onFeedApi?: (api: { list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean }) => void;
  onDownload: (item: Torrent) => void;
  busy: Set<string>;
  justAdded?: string | null;
  /** 下载成功后就地更新那一张卡（不重拉列表，避免滚动位置被重置） */
  patch?: { infohash: string; status: string; code_key?: string | null; at: number } | null;
  refreshToken: number;
  onStats: (total: number) => void;
  /** 详情弹窗里点了标签：上层把弹窗关掉并把 tag 带回来（n 变一次就应用一次） */
  tagJump?: { tag: string; n: number } | null;
  active?: boolean;
}) {
  const toast = useToast();
  // 初始值来自 URL（优先）或 localStorage，刷新/分享链接都能还原同一视图。
  const [initial] = useState(readFeedState);
  const [items, setItems] = useState<Torrent[]>([]);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const [pendingNew, setPendingNew] = useState(0);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(0);
  const [loaded, setLoaded] = useState(0); // 已加载到第几页
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  // 加载更多失败单独记：已经加载出来的内容不能被一条错误顶掉
  const [moreError, setMoreError] = useState("");
  const [query, setQuery] = useState(initial.q);
  const [debounced, setDebounced] = useState(initial.q.trim());
  const [sort, setSort] = useState(initial.sort);
  const [minSeeders, setMinSeeders] = useState(initial.seeders);
  const [coverOnly, setCoverOnly] = useState(initial.cover);
  // 隐藏已下载过的（自己下过 + 同番号下过）
  const [showDownloaded, setShowDownloaded] = useState(initial.showDl);
  // 默认把同一个番号的多个版本合并成一张卡（做种最多的那条），
  // 勾上「所有版本」才逐条显示；否则同一部片会在相邻几页反复出现。
  const [allVersions, setAllVersions] = useState(initial.allVer);
  // 游标：无限滚动不再用 page/offset（抓取插入新条目会让后面的页重复），
  // hideBefore：打开这一页的时间，只隐藏这之前下载过的番号，刚点的下载先留着
  const cursorRef = useRef("");
  const hideBeforeRef = useRef(Math.floor(Date.now() / 1000));
  const [done, setDone] = useState(false);
  const [minYear, setMinYear] = useState(initial.minYear);
  const [hideViewed, setHideViewed] = useState(initial.viewed);
  const [cols, setCols] = useState(initial.cols);
  const [minSize, setMinSize] = useState(initial.size);
  const [days, setDays] = useState(initial.days);
  const [sourceId, setSourceId] = useState(initial.src);
  const [sources, setSources] = useState<Source[]>([]);
  // JavDB 的「分类」：榜单 / 标签页各是一条源，这里只做切换，不重抓
  const [jdPresets, setJdPresets] = useState<SourcePreset[]>([]);
  const [cats, setCats] = useState<Category[]>([]);
  const [filters, setFilters] = useState<FilterOption[]>([]);
  // 视图过滤档位（No filter / No remakes / Trusted only）：既筛本地列表，也决定「抓一轮」用哪档
  const [catFilter, setCatFilter] = useState(initial.flt || "0");
  const [cat, setCat] = useState(initial.cat);
  const [tag, setTag] = useState(initial.tag);
  // 评分下限：0 = 不限，4 / 4.5 / 3.5 = 「★N 以上」，-1 = 只看还没评分的
  const [minRating, setMinRating] = useState(initial.minRating);
  // 标签 chip 默认只放 30 个，避免整条工具栏被标签淹掉
  const [tagsOpen, setTagsOpen] = useState(false);
  // 详情弹窗里点标签 → 上层把 tag 送回来。只在 n 变化时应用一次，
  // 否则用户点了「全部」清掉标签，下一次重渲染又会被这条 effect 塞回去。
  useEffect(() => {
    if (!tagJump) return;
    setTag(tagJump.tag);
    setCat("");
    window.scrollTo({ top: 0 });
  }, [tagJump]);
  // zh = 优先显示中文标题（有译文时），src = 只看原文
  const [lang, setLang] = useState<"zh" | "src">(initial.lang === "src" ? "src" : "zh");
  const [facets, setFacets] = useState<JavdbFacets | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [versions, setVersions] = useState<Torrent | null>(null);
  const [showTop, setShowTop] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [activated, setActivated] = useState(active);
  // 手机上「列数」只给 1/2 列（4/5/6 在窄屏只会把封面压更小）
  const [narrow, setNarrow] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(max-width: 900px)").matches,
  );

  useEffect(() => {
    const mq = window.matchMedia("(max-width: 900px)");
    const onChange = () => setNarrow(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const firstQuery = useRef(true);
  const seq = useRef(0); // 每次重置 +1，晚到的响应直接丢掉
  const loadingRef = useRef(false);
  const sentinel = useRef<HTMLDivElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    // 桌面习惯：按 / 直接搜，Esc 清空并退出输入框。
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing =
        target &&
        (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable);
      if (event.key === "/" && !typing) {
        event.preventDefault();
        searchRef.current?.focus();
        return;
      }
      if (event.key === "Escape" && document.activeElement === searchRef.current) {
        if (query) setQuery("");
        else searchRef.current?.blur();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [query]);

  useEffect(() => {
    // 首次挂载不要覆盖从 URL 还原的搜索词
    if (firstQuery.current) {
      firstQuery.current = false;
      return;
    }
    const timer = window.setTimeout(() => {
      setDebounced(query.trim());
    }, 320);
    return () => window.clearTimeout(timer);
  }, [query]);

  // 所有筛选收成一个对象：URL、localStorage、接口参数都从它出发
  const feedFilters = useMemo<FeedState>(
    () => ({
      q: query,
      sort,
      seeders: minSeeders,
      size: minSize,
      cover: coverOnly,
      src: sourceId,
      cat,
      flt: catFilter,
      days,
      tag,
      showDl: showDownloaded,
      viewed: hideViewed,
      cols,
      lang,
      allVer: allVersions,
      minYear,
      minRating,
    }),
    [
      query, sort, minSeeders, minSize, coverOnly, sourceId, cat, catFilter,
      days, tag, showDownloaded, hideViewed, cols, lang, allVersions, minYear,
      minRating,
    ],
  );

  // 筛选 → URL + localStorage（输入时防抖，避免每个字符都改历史记录）
  useEffect(() => {
    const timer = window.setTimeout(() => {
      writeFeedState(feedFilters);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [feedFilters]);

  // 浏览器前进/后退时把筛选同步回来
  useEffect(() => {
    const onPop = () => {
      const next = feedStateToInputs(readFeedState());
      setQuery(next.query);
      setDebounced(next.query.trim());
      setSort(next.sort);
      setMinSeeders(next.minSeeders);
      setMinSize(next.minSize);
      setCoverOnly(next.coverOnly);
      setShowDownloaded(next.showDownloaded);
      setAllVersions(next.allVersions);
      setMinYear(next.minYear);
      setMinRating(next.minRating);
      setHideViewed(next.hideViewed);
      setCols(next.cols);
      setSourceId(next.sourceId);
      setCat(next.cat);
      setTag(next.tag);
      setLang(next.lang);
      setCatFilter(next.catFilter);
      setDays(next.days);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  // 选中的是 JavDB 源时，分类条换成番号站自己的分面（有码/无码 + 标签）；
  // 放在 fetchPage 之前是因为发请求时要用它决定 category/scope 走哪个参数
  const activeSource = sourceId ? sources.find((item) => item.id === sourceId) : undefined;
  const isJavdb = activeSource?.kind === "javdb";

  const fetchPage = useCallback(
    (page: number, cursor = "") =>
      api.feed(
        feedQueryFrom(
          { ...feedFilters, q: debounced },
          {
            page,
            limit: pageSize,
            cursor,
            hideBefore: hideBeforeRef.current,
            // JavDB 视图的「分类」是站点口径（有碼/無碼/歐美…），走 scope；
            // 其它视图还是 nyaa 的分类（`2_2` 这种），走 category
            scopeIsCat: isJavdb,
          },
        ),
      ),
    [pageSize, debounced, feedFilters, isJavdb],
  );

  // 第一页：筛选变化、手动刷新、外部 refreshToken 都会走这里，整列表重置
  const loadFirst = useCallback(
    async (silent = false) => {
      const id = ++seq.current;
      if (!silent) setLoading(true);
      // hideBefore 在会话开始时定一次：每次 loadFirst 都刷新它，会让「加载期间
      // 点过下载」的条目在下一次刷新后突然消失，滚动位置和 total 一起跳。
      cursorRef.current = "";
      setDone(false);
      try {
        const result = await fetchPage(1);
        if (id !== seq.current) return;
        cursorRef.current = result.next_cursor || "";
        setItems(result.items);
        setTotal(result.total);
        setPages(result.pages);
        setLoaded(1);
        setError("");
        onStats(result.total);
      } catch (err) {
        if (id !== seq.current) return;
        if (!silent) setError((err as Error).message);
      } finally {
        if (id === seq.current && !silent) setLoading(false);
      }
    },
    [fetchPage, onStats],
  );

  // 滚动到底再要下一页，追加到现有列表后面
  const loadMore = useCallback(async () => {
    if (loadingRef.current || loading || loaded === 0 || done) return;
    loadingRef.current = true;
    setLoadingMore(true);
    const id = seq.current;
    try {
      const result = await fetchPage(loaded + 1, cursorRef.current);
      if (id !== seq.current) return;
      cursorRef.current = result.next_cursor || "";
      if (!result.next_cursor) setDone(true);
      setItems((prev) => {
        const seen = new Set(prev.map((item) => item.infohash));
        const extra = result.items.filter((item) => !seen.has(item.infohash));
        return extra.length ? [...prev, ...extra] : prev;
      });
      setTotal(result.total);
      setPages(result.pages);
      setLoaded((value) => value + 1);
      onStats(result.total);
      setError("");
      setMoreError("");
    } catch (err) {
      if (id === seq.current) setMoreError((err as Error).message);
    } finally {
      if (id === seq.current) {
        loadingRef.current = false;
        setLoadingMore(false);
      }
    }
  }, [fetchPage, loading, loaded, done, onStats]);

  // 静默刷新只把「新」条目插到最前，绝不重排已有内容；用户已经滚离顶部时
  // 先挂横幅，等人回顶或点横幅再并入，避免正在看的卡片被顶走。
  const mergeTop = useCallback(async () => {
    const id = seq.current;
    try {
      const result = await fetchPage(1);
      if (id !== seq.current) return;
      const merged = mergeTopItems(itemsRef.current, result.items);
      if (merged.added > 0) {
        if (shouldDeferMerge(window.scrollY, merged.added)) {
          setPendingNew((value) => value + merged.added);
        } else {
          setItems(merged.items);
        }
      }
      setTotal(result.total);
      setPages(result.pages);
      onStats(result.total);
    } catch {
      /* 静默刷新失败不打扰用户，下一轮再试 */
    }
  }, [fetchPage, onStats]);

  const applyPending = useCallback(() => {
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
        if (item.infohash === patch.infohash) {
          return { ...item, downloaded: true, download_status: patch.status as Torrent["download_status"], code_downloaded: true };
        }
        if (patch.code_key && item.code_key === patch.code_key) {
          return { ...item, code_downloaded: true };
        }
        return item;
      }),
    );
  }, [patch]);

  // 首次切到种子库时才真正发请求：如果直接从 ?tab=settings 打开，不必先拉一遍列表
  useEffect(() => {
    if (active) setActivated(true);
  }, [active]);

  // 筛选条件变了就先清空列表：否则新数据回来之前，旧卡片还挂在屏幕上，
  // 点开的详情会拿着上一套筛选的列表做「下一条」，翻出来的是不该出现的条目。
  const filterSig = `${debounced}|${sort}|${minSeeders}|${minSize}|${days}|${coverOnly}|${showDownloaded}|${hideViewed}|${sourceId}|${cat}|${catFilter}|${tag}|${allVersions}|${minYear}`;
  const lastSig = useRef(filterSig);

  useEffect(() => {
    if (!activated) return;
    if (lastSig.current !== filterSig) {
      lastSig.current = filterSig;
      setItems([]);
      setLoaded(0);
      setTotal(0);
      setPages(0);
      setPendingNew(0);
      // 筛选一变列表就从第一页重新开始，滚动位置必须一起回顶，
      // 否则停在上一屏底部会看到空白，接着触底又把旧筛选的下一页拼进来。
      window.scrollTo({ top: 0 });
    }
    void loadFirst();
  }, [activated, loadFirst, reloadKey, refreshToken, filterSig]);

  // 源列表 + 推荐源 + 分类档位：三份数据都跟筛选无关，合成一个请求拿
  // （/api/bootstrap/meta）。原来这里是三个 useEffect、三个往返。
  useEffect(() => {
    let cancelled = false;
    api
      .bootstrapMeta()
      .then(({ sources: rows, presets, categories: payload }) => {
        if (cancelled) return;
        setSources(rows.items);
        setJdPresets(presets.items.filter((item) => item.kind === "javdb"));
        setCats(payload.categories);
        setFilters(payload.filters);
      })
      .catch(() => {
        if (cancelled) return;
        setSources([]);
        setJdPresets([]);
        setCats([]);
      });
    return () => {
      cancelled = true;
    };
  }, [refreshToken, reloadKey]);

  const pickFilter = (value: string) => {
    setCatFilter(value);
    window.scrollTo({ top: 0 });
  };

  // 后台每 60 秒静默拉一次第一页：后端 RSS 轮询是 10 分钟一轮，前端不刷新的话
  // 页面会一直停在你打开那一刻，看起来就像「数据不更新」。
  useEffect(() => {
    const tick = () => {
      if (active && document.visibilityState === "visible") void mergeTop();
    };
    const timer = window.setInterval(tick, AUTO_REFRESH_MS);
    document.addEventListener("visibilitychange", tick);
    window.addEventListener("focus", tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
      window.removeEventListener("focus", tick);
    };
  }, [mergeTop, active]);

  // 触底加载：提前 800px 就开始要下一页，滚到底时基本已经接上了
  useEffect(() => {
    const el = sentinel.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) void loadMore();
      },
      { rootMargin: "800px 0px" },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [loadMore]);

  // 回到顶部按钮
  useEffect(() => {
    const onScroll = () => setShowTop(window.scrollY > 1400);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  const refreshFeed = async () => {
    try {
      const result = await api.refresh();
      toast(result.ok ? "ok" : "err", result.ok ? `已刷新，新增 ${result.new} 条${result.skipped ? `，跳过 ${result.skipped} 条已下载番号` : ""}` : "刷新失败");
      setReloadKey((key) => key + 1);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  // 已加载的条目按块切开，交给 VirtualBlock 决定哪块真正挂载
  // 上层（详情弹窗）翻到下一条时要知道还能不能继续拉，以及拉完后的最新列表
  const moreRef = useRef<() => Promise<void>>(async () => undefined);
  const hasMoreRef = useRef(false);
  hasMoreRef.current = loaded > 0 && loaded < pages;

  useEffect(() => {
    moreRef.current = loadMore;
  }, [loadMore]);

  useEffect(() => {
    onFeedApi?.({
      list: () => itemsRef.current,
      loadMore: () => moreRef.current(),
      hasMore: () => hasMoreRef.current,
    });
  }, [onFeedApi]);

  const blockHeights = useRef(new Map<string, number>());
  const rememberHeight = useCallback((id: string, height: number) => {
    blockHeights.current.set(id, height);
  }, []);

  // 块的 id 取块首 infohash：用序号当 key 的话，前面插入/删除一条会让同一序号
  // 对应的内容整体换掉，高度缓存和挂载状态全对不上，回滚时就会跳。
  const blocks = useMemo(() => {
    const out: { id: string; rows: Torrent[] }[] = [];
    for (let i = 0; i < items.length; i += pageSize) {
      const rows = items.slice(i, i + pageSize);
      out.push({ id: rows[0]?.infohash || `block-${i}`, rows });
    }
    return out;
  }, [items, pageSize]);

  const reachedEnd = loaded > 0 && loaded >= pages;
  // 摘要只列「和默认值不同」的项；默认展示已下载不该算一条筛选。
  const filterNames = useMemo(
    () => ({
      source: sources.find((item) => item.id === sourceId)?.name,
      category: cats.find((item) => item.id === cat)?.name,
    }),
    [sources, sourceId, cats, cat],
  );
  const chips = useMemo(() => activeFilters(feedFilters, filterNames), [feedFilters, filterNames]);
  const applyFilterPatch = useCallback((patch: Partial<FeedState>) => {
    if (patch.sort !== undefined) setSort(patch.sort);
    if (patch.seeders !== undefined) setMinSeeders(patch.seeders);
    if (patch.size !== undefined) setMinSize(patch.size);
    if (patch.days !== undefined) setDays(patch.days);
    if (patch.minYear !== undefined) setMinYear(patch.minYear);
    if (patch.minRating !== undefined) setMinRating(patch.minRating);
    if (patch.cover !== undefined) setCoverOnly(patch.cover);
    if (patch.src !== undefined) setSourceId(patch.src);
    if (patch.cat !== undefined) setCat(patch.cat);
    if (patch.tag !== undefined) setTag(patch.tag);
    if (patch.allVer !== undefined) setAllVersions(patch.allVer);
    if (patch.showDl !== undefined) setShowDownloaded(patch.showDl);
    if (patch.viewed !== undefined) setHideViewed(patch.viewed);
  }, []);

  // 分类条只对 sukebei 有意义：混入 Knaben / TPB / 通用 RSS 时，它们的
  // category_id 不是 1_1 / 2_2 这套编号，硬显示会多出「5001000」这种看不懂的 chip。
  // 选中的是 JavDB 源时，分类条换成番号站自己的分面（有码/无码 + 标签）
  // 同类的 JavDB 源（榜单 / 标签页）在同一条「分类」切换条里列出来
  const jdSources = sources.filter((item) => item.kind === "javdb");
  const jdMissing = jdPresets.filter((preset) => !sources.some((item) => item.name === preset.name));
  useEffect(() => {
    if (!isJavdb) {
      setFacets(null);
      return;
    }
    // 分面按当前源统计：切到「JavDB · 有码」时就不该再显示另一条源的「無碼 27」
    api.javdbFacets(sourceId).then(setFacets).catch(() => setFacets(null));
  }, [isJavdb, sourceId, reloadKey]);

  const showCats =
    sources.length === 0
      ? true
      : sourceId
        ? (sources.find((item) => item.id === sourceId)?.kind ?? "nyaa") === "nyaa"
        : sources.filter((item) => item.enabled).every((item) => (item.kind ?? "nyaa") === "nyaa");

  useEffect(() => {
    if (!showCats && !isJavdb && cat) setCat("");
  }, [showCats, cat]);

  const leaves = cats.filter((item) => item.id !== "0_0");
  const allCount = cats
    .filter((item) => item.id !== "0_0" && item.depth === 1)
    .reduce((sum, item) => sum + item.count, 0);
  const fetchCategory = async (target: string = cat) => {
    if (!target || fetching) return;
    setFetching(true);
    const label = cats.find((item) => item.id === target)?.label ?? target;
    toast("ok", `正在抓「${label}」…`);
    try {
      const result = await api.fetchCategory(target, catFilter);
      toast("ok", `「${label}」抓到 ${result.items} 条（新增 ${result.new}）`);
      setReloadKey((value) => value + 1);
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setFetching(false);
    }
  };

  // 点分类：本地没数据就当场去抓一轮，省得再点一次按钮
  // 直接打开带 ?src= 的链接（或刷新后还原）时也要切到「最近收录」：
  // 只在该源第一次生效时切一次，之后用户手动改回「最新发布」不会被反复覆盖。
  const autoSorted = useRef<number | null>(null);
  useEffect(() => {
    const active = sources.find((item) => item.id === sourceId);
    if (!active || autoSorted.current === sourceId) return;
    autoSorted.current = sourceId;
    if ((active.kind ?? "nyaa") !== "nyaa" && sort === "date") setSort("added");
  }, [sources, sourceId, sort]);

  const pickSource = (next: number) => {
    if (next === sourceId) return;
    const target = sources.find((item) => item.id === next);
    // 分类只属于 Sukebei：切到别的源时把分类清掉，否则会拿着 2_2 去筛 Knaben
    if (next && target && (target.kind ?? "nyaa") !== "nyaa") {
      setCat("");
      // 番号站的「最新」是收录时间，不是发行日期：不切排序的话会看到一堆老片
      setSort("added");
    } else if (sort === "added") {
      setSort("date");
    }
    setTag("");
    setSourceId(next);
    window.scrollTo({ top: 0, behavior: "auto" });
  };

  // 点「添加」：按推荐源建一条，建完直接切过去（榜单/标签页都是独立源）
  const addJdPreset = async (preset: SourcePreset) => {
    try {
      const { source } = await api.addPreset(preset.key);
      const { items } = await api.sources();
      setSources(items);
      setSourceId(source.id);
      setSort("added");
      setCat("");
      setTag("");
      toast("ok", `已添加「${preset.name}」`);
    } catch (err) {
      toast("err", (err as Error).message || "添加失败");
    }
  };

  const chooseCat = (id: string) => {
    setCat(id);
    const known = cats.find((item) => item.id === id);
    if (id && known && known.count === 0) void fetchCategory(id);
  };

  return (
    <div className="page">
      <div className="toolbar">
        <div className="search">
          <span className="search-icon">⌕</span>
          <input
            ref={searchRef}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索标题 / infohash（按 / 聚焦）"
            aria-label="搜索标题或 infohash"
            enterKeyHint="search"
            spellCheck={false}
          />
          {query ? (
            <button className="icon-btn small" onClick={() => setQuery("")} aria-label="清空">
              ✕
            </button>
          ) : null}
        </div>

        <div className="toolbar-primary">
          <select value={sort} onChange={(event) => setSort(event.target.value)} aria-label="排序">
            {SORTS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.value === "added" && isJavdb ? "站点最新" : item.label}
              </option>
            ))}
          </select>

          <select
            value={minSeeders}
            onChange={(event) => setMinSeeders(Number(event.target.value))}
            aria-label="做种数"
          >
            <option value={0}>全部做种</option>
            <option value={1}>≥ 1 做种</option>
            <option value={5}>≥ 5 做种</option>
            <option value={10}>≥ 10 做种</option>
            <option value={20}>≥ 20 做种</option>
          </select>

          <select value={minSize} onChange={(event) => setMinSize(Number(event.target.value))} aria-label="体积">
            {SIZES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>

          <select
            value={days}
            onChange={(event) => setDays(Number(event.target.value))}
            title="只显示最近一段时间发布的种子"
            aria-label="发布时间"
          >
            {DAYS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </div>

          <button
            className={`ghost-btn filter-toggle${filtersOpen ? " active" : ""}`}
            onClick={() => setFiltersOpen((value) => !value)}
            aria-expanded={filtersOpen}
            aria-controls="filter-sheet"
          >
            筛选{chips.length ? ` · ${chips.length}` : ""}
          </button>

        {total > 0 ? (
          <span className="toolbar-summary muted small" title="已加载条目合计">
            {total} 条 · 已加载 {items.length} 条（{bytes(totalSize(items))}）
          </span>
        ) : null}
      </div>

      {filtersOpen ? (
        <>
          <button
            type="button"
            className="filter-backdrop"
            aria-label="关闭筛选"
            onClick={() => setFiltersOpen(false)}
          />
          <div className="filter-sheet" id="filter-sheet" role="dialog" aria-label="更多筛选">
            <header className="filter-sheet-head">
              <strong>更多筛选</strong>
              <button className="icon-btn" aria-label="关闭" onClick={() => setFiltersOpen(false)}>
                ✕
              </button>
            </header>

            <div className="filter-grid">
              <label>
                <span>排序</span>
                <select value={sort} onChange={(event) => setSort(event.target.value)}>
                  {SORTS.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.value === "added" && isJavdb ? "站点最新" : item.label}
                    </option>
                  ))}
                </select>
              </label>

              <label>
                <span>做种数</span>
                <select
                  value={minSeeders}
                  onChange={(event) => setMinSeeders(Number(event.target.value))}
                >
                  <option value={0}>全部做种</option>
                  <option value={1}>≥ 1 做种</option>
                  <option value={5}>≥ 5 做种</option>
                  <option value={10}>≥ 10 做种</option>
                  <option value={20}>≥ 20 做种</option>
                </select>
              </label>

              <label>
                <span>体积</span>
                <select value={minSize} onChange={(event) => setMinSize(Number(event.target.value))}>
                  {SIZES.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>

              <label>
                <span>发布时间</span>
                <select value={days} onChange={(event) => setDays(Number(event.target.value))}>
                  {DAYS.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>

              <label>
                <span>年份</span>
                <select
                  value={minYear}
                  onChange={(event) => setMinYear(Number(event.target.value))}
                  title="按发售年份过滤：JavDB 的『站点最新』里会混进被补种的老片"
                >
                  <option value={0}>全部年份</option>
                  <option value={2026}>2026 年后</option>
                  <option value={2025}>2025 年后</option>
                  <option value={2024}>2024 年后</option>
                  <option value={2022}>2022 年后</option>
                </select>
              </label>

              <label>
                <span>列数</span>
                <select
                  value={cols}
                  onChange={(event) => setCols(Number(event.target.value))}
                  title={narrow ? "手机上每行显示几张（1 列 = 封面最大）" : "每行显示几张卡片（自动 = 按窗口宽度）"}
                >
                  <option value={0}>自动</option>
                  {narrow ? (
                    <>
                      <option value={1}>1 列</option>
                      <option value={2}>2 列</option>
                    </>
                  ) : (
                    <>
                      <option value={4}>4 列</option>
                      <option value={5}>5 列</option>
                      <option value={6}>6 列</option>
                    </>
                  )}
                </select>
              </label>
            </div>

            <div className="filter-checks">
              <label className="check">
                <input
                  type="checkbox"
                  checked={coverOnly}
                  onChange={(event) => setCoverOnly(event.target.checked)}
                />
                只看有封面
              </label>

              <label className="check" title="默认不显示下过的番号（含同番号其它版本）；勾上就全部显示">
                <input
                  type="checkbox"
                  checked={showDownloaded}
                  onChange={(event) => setShowDownloaded(event.target.checked)}
                />
                显示已下载
              </label>

              <label
                className="check"
                title="同一个番号的 4K / 中字 / 720p 各显示一张卡；默认只留做种最多的一条，其余在详情里看「版本」"
              >
                <input
                  type="checkbox"
                  checked={allVersions}
                  onChange={(event) => setAllVersions(event.target.checked)}
                />
                所有版本
              </label>

              <label className="check" title="点开过详情页的种子，下次不再显示">
                <input
                  type="checkbox"
                  checked={hideViewed}
                  onChange={(event) => setHideViewed(event.target.checked)}
                />
                隐藏已浏览
              </label>
            </div>

            <div className="filter-actions">
              <button
                className="ghost-btn"
                title={lang === "zh" ? "当前显示中文标题（鼠标悬停可看原文）" : "当前只显示原文标题"}
                onClick={() => setLang(lang === "zh" ? "src" : "zh")}
              >
                {lang === "zh" ? "标题：中文" : "标题：原文"}
              </button>
              <button className="ghost-btn" onClick={refreshFeed}>
                抓取最新
              </button>
              <button
                className="ghost-btn"
                title="复制当前筛选的分享链接"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(
                      feedShareUrl({
                        q: query, sort, seeders: minSeeders, size: minSize,
                        cover: coverOnly, src: sourceId, cat, flt: catFilter, days, tag,
                        showDl: showDownloaded, viewed: hideViewed, cols, lang, allVer: allVersions, minYear,
                        minRating,
                      }),
                    );
                    toast("ok", "链接已复制，打开就是当前筛选");
                  } catch {
                    toast("err", "复制失败，可以直接复制地址栏");
                  }
                }}
              >
                复制链接
              </button>
              <button className="primary-btn" onClick={() => setFiltersOpen(false)}>
                完成
              </button>
            </div>
          </div>
        </>
      ) : null}

      {chips.length ? (
        <div className="filter-chips" aria-label="当前筛选">
          {chips.map((chip) => (
            <button
              key={chip.key}
              type="button"
              className="filter-chip"
              onClick={() => applyFilterPatch(chip.patch)}
              aria-label={`移除筛选：${chip.label}`}
              title={`移除：${chip.label}`}
            >
              <span>{chip.label}</span>
              <span className="filter-chip-x" aria-hidden>
                ×
              </span>
            </button>
          ))}
          <button
            type="button"
            className="filter-clear"
            onClick={() =>
              applyFilterPatch({
                sort: "date",
                seeders: 0,
                size: 0,
                days: 0,
                minYear: 0,
                minRating: 0,
                cover: false,
                src: 0,
                cat: "",
                tag: "",
                allVer: false,
                showDl: true,
                viewed: false,
              })
            }
          >
            清空筛选
          </button>
        </div>
      ) : null}

      {error ? (
        <div className="feed-error" role="alert">
          <span>{error}</span>
          <button className="ghost-btn" onClick={() => void loadFirst(true)}>
            重试
          </button>
        </div>
      ) : null}

      {sources.length > 1 ? (
        <div className="src-bar" role="group" aria-label="订阅源">
          <span className="src-label">源</span>
          <button
            className={`src-chip${sourceId === 0 ? " active" : ""}`}
            onClick={() => pickSource(0)}
            aria-pressed={sourceId === 0}
          >
            全部
            {total ? <span className="cat-count">{total}</span> : null}
          </button>
          {sources
            .filter((source) => source.kind !== "javdb")
            .map((source) => (
              <button
                key={source.id}
                className={`src-chip${sourceId === source.id ? " active" : ""}${source.enabled ? "" : " off"}`}
                onClick={() => pickSource(source.id)}
                aria-pressed={sourceId === source.id}
                title={source.url}
              >
                {source.name}
                {source.count ? <span className="cat-count">{source.count}</span> : null}
              </button>
            ))}
          {jdSources.length ? (
            // 番号站的几条源（最新/榜单/标签页）收成一个入口，细分类放到下面的「站点」条，
            // 否则光 JavDB 就能占满一整行
            <button
              className={`src-chip${isJavdb ? " active" : ""}`}
              onClick={() => pickSource(isJavdb ? sourceId : jdSources[0].id)}
              aria-pressed={isJavdb}
              title="JavDB：最新 / 榜单 / 标签页"
            >
              JavDB
            </button>
          ) : null}
          {isJavdb && (jdSources.length > 1 || jdMissing.length) ? (
            // 站点（最新 / 榜单 / 标签页）是「源」的细分，塞成一个下拉：
            // 八个站点点成一排会把首屏种子顶下去一百多像素
            <label className="site-select" title="JavDB 站点">
              <span className="src-label">站点</span>
              <select
                value={String(sourceId)}
                onChange={(event) => {
                  const value = event.target.value;
                  if (value.startsWith("new:")) {
                    const preset = jdMissing.find((item) => item.key === value.slice(4));
                    if (preset) void addJdPreset(preset);
                    return;
                  }
                  pickSource(Number(value));
                }}
              >
                {jdSources.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name.replace(/^JavDB\s*·\s*/, "")}
                    {item.count ? ` · ${item.count}` : ""}
                  </option>
                ))}
                {jdMissing.length ? (
                  <optgroup label="还没订阅">
                    {jdMissing.map((preset) => (
                      <option key={preset.key} value={`new:${preset.key}`}>
                        ＋ {preset.name.replace(/^JavDB\s*·\s*/, "")}
                      </option>
                    ))}
                  </optgroup>
                ) : null}
              </select>
            </label>
          ) : null}
          {/* 评分是按番号 JOIN 的，跟来源无关：所以它不能待在 isJavdb 那个块里
              （那样 nyaa 分类视图就筛不了评分）。放进「源」条尾部，跟站点下拉同一行，
              首屏高度不变。 */}
          <label className="site-select rate-select" title="按 JavDB 观众评分筛选">
            <span className="src-label">评分</span>
            <select
              value={String(minRating)}
              onChange={(event) => {
                setMinRating(Number(event.target.value));
                window.scrollTo({ top: 0 });
              }}
            >
              <option value="0">全部</option>
              <option value="4.5">★4.5 以上</option>
              <option value="4">★4 以上</option>
              <option value="3.5">★3.5 以上</option>
              <option value="-1">未评分</option>
            </select>
          </label>
        </div>
      ) : null}

      {isJavdb ? (
        <div className="cat-wrap">
          <div className="cat-bar" role="group" aria-label="JavDB 分类">
            <button
              className={`cat-chip${!cat && !tag ? " active" : ""}`}
              onClick={() => {
                setCat("");
                setTag("");
                window.scrollTo({ top: 0 });
              }}
              aria-pressed={!cat && !tag}
            >
              全部
            </button>
            {(facets?.categories ?? []).filter((item) => JD_SCOPES.has(item.key ?? "")).map((item) => (
              <button
                key={item.key}
                className={`cat-chip${cat === item.key && !tag ? " active" : ""}`}
                onClick={() => {
                  setCat(cat === item.key ? "" : item.key ?? "");
                  setTag("");
                  window.scrollTo({ top: 0 });
                }}
                aria-pressed={cat === item.key && !tag}
                title={`JavDB ${item.label}`}
              >
                {item.label}
                <span className="cat-count">{item.count}</span>
              </button>
            ))}
            {(facets?.tags ?? []).slice(0, tagsOpen ? 200 : 30).map((item) => (
              <button
                key={item.tag}
                className={`cat-chip tag-chip${tag === item.tag ? " active" : ""}`}
                onClick={() => {
                  setTag(tag === item.tag ? "" : item.tag ?? "");
                  window.scrollTo({ top: 0 });
                }}
                aria-pressed={tag === item.tag}
                title={`标签：${item.tag}`}
              >
                #{item.tag}
                <span className="cat-count">{item.count}</span>
              </button>
            ))}
            {(facets?.tags?.length ?? 0) > 30 ? (
              <button
                className={`cat-chip add${tagsOpen ? " active" : ""}`}
                onClick={() => setTagsOpen((v) => !v)}
                title={`共 ${facets?.tags?.length ?? 0} 个标签`}
              >
                {tagsOpen ? "收起" : `更多标签 +${(facets?.tags?.length ?? 0) - 30}`}
              </button>
            ) : null}
          </div>
        </div>
      ) : showCats ? (
      <div className="cat-wrap">
      <div className="cat-bar" role="group" aria-label="分类">
        <button
          className={`cat-chip${cat === "" ? " active" : ""}`}
          onClick={() => chooseCat("")}
          aria-pressed={cat === ""}
        >
          全部{allCount ? <span className="cat-count">{allCount}</span> : null}
        </button>
        {leaves.map((item) => (
          <button
            key={item.id}
            className={`cat-chip${cat === item.id ? " active" : ""}${item.count ? "" : " blank"}`}
            onClick={() => chooseCat(item.id)}
            aria-pressed={cat === item.id}
            title={item.id}
          >
            {item.name}
            {item.count ? <span className="cat-count">{item.count}</span> : null}
          </button>
        ))}
      </div>
        <label className="cat-filter" title="点空分类去抓时用哪档过滤">
          <span>抓取过滤</span>
          <select value={catFilter} onChange={(event) => pickFilter(event.target.value)}>
            {(filters.length ? filters : [{ id: "0", name: "No filter" }]).map((item) => (
              <option key={item.id} value={item.id} title={item.name}>
                {item.name.split("（")[0]}
              </option>
            ))}
          </select>
          <button
            className="ghost-btn small"
            onClick={() => void fetchCategory(cat)}
            disabled={!cat || fetching}
            title="按上面这档过滤，把当前分类重新抓一轮（已有的不会重复入库）"
          >
            {fetching ? "抓取中…" : "抓一轮"}
          </button>
        </label>
      </div>
      ) : null}

      {pendingNew > 0 ? (
        <button type="button" className="new-items-banner" onClick={applyPending}>
          有 {pendingNew} 条新内容 · 回顶查看
        </button>
      ) : null}

      <div className={`feed${loading ? " loading" : ""}`}>
        {loading && items.length === 0 ? (
          <div className="grid skeleton-grid">
            {Array.from({ length: 12 }).map((_, index) => (
              <div className="card skeleton" key={index}>
                <div className="cover">
                  <div className="sk-cover" />
                </div>
                <div className="sk-body">
                  <span className="sk-line" />
                  <span className="sk-line short" />
                </div>
              </div>
            ))}
          </div>
        ) : null}
        {blocks.map((block, index) => (
          <VirtualBlock
            key={block.id}
            id={block.id}
            initialHeight={blockHeights.current.get(block.id) ?? 900}
            onHeight={rememberHeight}
          >
            <div className={`grid${cols ? ` density-${cols}` : ""}`}>
              {block.rows.map((item, i) => (
                <TorrentCard
                  key={item.infohash}
                  item={item}
                  blur={blur}
                  busy={busy.has(item.infohash)}
                  flash={justAdded === item.infohash}
                  onOpen={(picked) => onOpen(picked, items)}
                  onDownload={onDownload}
                  onCode={setVersions}
                  lang={lang}
                  siteView={isJavdb}
                  priority={index === 0 && i < 8}
                />
              ))}
            </div>
          </VirtualBlock>
        ))}
        {!loading && items.length === 0 ? (
          <div className="empty-state">
            <p>{cat ? `「${cats.find((item) => item.id === cat)?.label ?? cat}」还没有入库的种子` : "没有匹配的种子"}</p>
            {chips.length ? (
              <button className="ghost-btn" onClick={() => applyFilterPatch({
                sort: "date", seeders: 0, size: 0, days: 0, minYear: 0, minRating: 0,
                cover: false, src: 0, cat: "", tag: "", allVer: false, showDl: true, viewed: false,
              })}>
                清空筛选
              </button>
            ) : null}
            {cat ? (
              <>
                <p className="muted small">
                  会新建一条订阅源并按
                  {filters.find((item) => item.id === catFilter)?.name ?? "No filter"}
                  抓一轮（RSS 一次最多 75 条）。
                </p>
                <button className="primary-btn" onClick={() => void fetchCategory()} disabled={fetching}>
                  {fetching ? "抓取中…" : "抓取这个分类"}
                </button>
              </>
            ) : null}
          </div>
        ) : null}
      </div>

      <div ref={sentinel} className="feed-sentinel" aria-hidden />

      {items.length > 0 ? (
        <div className="feed-foot">
          {loadingMore ? <span>正在加载…</span> : null}
          {moreError && !loadingMore ? (
            <>
              <span className="error">加载失败：{moreError}</span>
              <button className="ghost-btn" onClick={() => void loadMore()}>
                重试
              </button>
            </>
          ) : null}
          {reachedEnd ? <span>已经到底了 · 共 {total} 条</span> : null}
          {!reachedEnd && !loadingMore && !moreError ? (
            <button className="ghost-btn" onClick={() => void loadMore()}>
              加载更多
            </button>
          ) : null}
        </div>
      ) : null}

      {versions?.code ? (
        <VersionsModal
          codeKey={versions.code_key ?? versions.code}
          current={versions.infohash}
          onClose={() => setVersions(null)}
          onDownload={onDownload}
          busy={busy}
        />
      ) : null}

      {showTop ? (
        <button
          className="to-top"
          onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
          title="回到顶部"
        >
          ↑
        </button>
      ) : null}
    </div>
  );
}

function totalSize(items: { size_bytes?: number }[]): number {
  return items.reduce((sum, item) => sum + (item.size_bytes ?? 0), 0);
}
