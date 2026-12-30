import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, ApiError } from "../api";
import type { Category, FilterOption, JavdbFacets, Source, SourceCoverageReport, SourcePreset, SmartResult, SmartSelected, Torrent } from "../types";
import { TorrentCard } from "./TorrentCard";
import { FeedToolbar } from "./FeedToolbar";
import { QuickViewsBar } from "./QuickViewsBar";
import type { QuickView } from "../quickViews";
import { VersionsModal } from "./VersionsModal";
import { OversizeConfirm, type OversizeConfirmData } from "./OversizeConfirm";
import { DownloadHistoryModal } from "./DownloadHistoryModal";
import { SourceRelationsModal } from "./SourceRelationsModal";
import { SourceHealthPanel } from "./SourceHealthPanel";
import { SourceWorkbenchModal } from "./SourceWorkbenchModal";
import { useToast } from "../ui";
import { feedQueryFrom, feedQuerySignature } from "../feedQuery";
import { effectiveFeedSort } from "../feedSort";
import { takeFeedNotice, type FeedState } from "../urlState";
import { torrentListKey } from "../feedList";
import { activeFilters, categoryValidForSource, clearFiltersPatch, sourceCompatibilityPatch } from "../feedFilters";
import { useFeedFilters } from "../hooks/useFeedFilters";
import { useFeedPagination, FEED_TIMEOUT_MS, type FeedErrorKind } from "../hooks/useFeedPagination";
import {
  clearSmart, forgetSmartRef, getSmart, isSmartBusy, loadSmartRefs, newRequestId, rememberSmartRef,
  resetSmartStore, setSmart, smartCodeKey, smartFallbackRateLimitText, smartMatchOperation, smartProvenNotSent,
  smartResultLine, smartStateFromOperation, smartSuccess, smartTarget, smartUserScope,
} from "../smart";

const AUTO_REFRESH_MS = 60_000;

/** 与某次成功提交的列表结果绑定的查询快照；版本弹窗/详情来源都只认这份快照。 */
type CommittedFeedSnapshot = {
  state: FeedState;
  effectiveSort: string;
  scopeIsCat: boolean;
  q: string;
  discover: { category: string; days: number; anchor: number } | null;
  days: number;
  windowAnchor?: number;
  hideBefore: number;
  limit: number;
  sourceId: number;
};

type OversizeAttemptGuard = {
  id: number;
  user: string;
  accountEpoch: number;
  sourceEpoch: number;
  key: string;
  mode: "work" | "exact";
  requestId: string;
  submitted: boolean;
  cancelled: boolean;
};

function versionsScopeFromSnapshot(snapshot: CommittedFeedSnapshot) {
  const full = feedQueryFrom(
    { ...snapshot.state, sort: snapshot.effectiveSort, q: snapshot.q },
    {
      page: 1,
      limit: snapshot.limit,
      hideBefore: snapshot.hideBefore,
      windowAnchor: snapshot.windowAnchor,
      scopeIsCat: snapshot.scopeIsCat,
    },
  );
  const { page: _page, limit: _limit, cursor: _cursor, ...rest } = full;
  return {
    ...rest,
    discover: snapshot.discover?.category,
    days: snapshot.discover ? snapshot.discover.days : snapshot.state.days,
  };
}

// 错误类型写给人看的短标签：超时 / 取消 / 网络 / 服务端 / 被拒绝 分开显示，
// 不让用户以为「加载失败」都是同一回事。
const FEED_ERROR_LABEL: Record<FeedErrorKind, string> = {
  timeout: "超时",
  cancelled: "已取消",
  network: "网络错误",
  server: "服务端错误",
  client: "请求被拒绝",
  unknown: "未知错误",
};
function feedErrorSuffix(kind: FeedErrorKind | ""): string {
  // 超时/取消的文案本身已经说清楚了，不再叠一层括号标签
  if (!kind || kind === "timeout" || kind === "cancelled") return "";
  return `（${FEED_ERROR_LABEL[kind]}）`;
}

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT") return true;
  if (target.isContentEditable) return true;
  const editable = target.closest<HTMLElement>("[contenteditable]");
  return Boolean(editable && editable.getAttribute("contenteditable")?.toLowerCase() !== "false");
}

function isVisibleDialog(dialog: HTMLElement): boolean {
  // 隐藏/关闭但仍挂在 DOM 里的 dialog 不能把全局快捷键永久关掉。
  if (dialog.closest('[hidden], [aria-hidden="true"], [inert]')) return false;
  if (dialog.tagName === "DIALOG" && !dialog.hasAttribute("open")) return false;
  const checkVisibility = (dialog as HTMLElement & {
    checkVisibility?: (options?: { checkOpacity?: boolean; checkVisibilityCSS?: boolean }) => boolean;
  }).checkVisibility;
  if (checkVisibility && !checkVisibility.call(dialog, { checkOpacity: false, checkVisibilityCSS: true })) {
    return false;
  }
  for (let node: HTMLElement | null = dialog; node; node = node.parentElement) {
    const style = window.getComputedStyle(node);
    if (
      style.display === "none" ||
      style.visibility === "hidden" ||
      style.visibility === "collapse" ||
      style.getPropertyValue("content-visibility") === "hidden"
    ) {
      return false;
    }
  }
  return true;
}

function hasOpenDialog(): boolean {
  if (typeof document === "undefined") return false;
  return Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"], dialog[open]'))
    .some(isVisibleDialog);
}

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
  workPropJump,
  active = true,
  onSmartDone,
  onGoDownloads,
  onGoSendHistory,
  onGoDeferred,
  user,
  followedCodes,
  onToggleFollow,
  onSourceChange,
}: {
  blur: boolean;
  pageSize: number;
  onOpen: (item: Torrent, list?: Torrent[], sourceView?: boolean, sourceId?: number) => void;
  /** 把「当前列表 / 还能不能再拉」交给上层，详情弹窗翻到末尾时能自动续页 */
  onFeedApi?: (api: { list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean }) => void;
  onDownload: (item: Torrent, opts?: { source_id?: number; evidence_rev?: string }) => Promise<boolean | import("../downloadErrors").SendOutcome>;
  busy: Set<string>;
  justAdded?: string | null;
  /** 下载成功后就地更新那一张卡（不重拉列表，避免滚动位置被重置） */
  patch?: { infohash: string; status: string; code_key?: string | null; at: number } | null;
  refreshToken: number;
  onStats: (total: number) => void;
  /** 详情弹窗里点了标签：上层把弹窗关掉并把 tag 带回来（n 变一次就应用一次） */
  tagJump?: { tag: string; n: number } | null;
  /** 详情弹窗里点了作品属性：只应用稳定 Property ID 的本地筛选 */
  workPropJump?: { token: string; sourceId?: number; n: number } | null;
  active?: boolean;
  /** 智能下载成功：只按选中的精确 hash 打补丁，不把分组代表版本标成已发送 */
  onSmartDone?: (selected: SmartSelected, status: SmartResult["status"]) => void;
  /** 跳到下载页并按 hash 定位 qB 任务 */
  onGoDownloads?: (infohash?: string) => void;
  /** 跳到本人发送记录并按 request_id 定位（非第一页也可） */
  onGoSendHistory?: (requestId?: string) => void;
  /** 跳到下载任务 → Suk 待发送并按 hash 定位候补记录 */
  onGoDeferred?: (infohash: string) => void;
  /** 当前登录用户（只用于发送记录的本地隔离与恢复） */
  user?: string | null;
  /** 已关注番号集合（作品级关注） */
  followedCodes?: Set<string>;
  onToggleFollow?: (codeKey: string) => void;
  /** 真实来源切换通知（用于 App 顶栏计数/旧来源确认失效） */
  onSourceChange?: (sourceId: number) => void;
}) {
  const toast = useToast();
  // 旧 URL 参数迁移/冲突的一次性提示（v2026-12-23t 统一下载记录筛选）。
  useEffect(() => {
    const notice = takeFeedNotice();
    if (notice) toast("info", notice);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 初始值来自 URL（优先）或 localStorage，刷新/分享链接都能还原同一视图。
  const feedApi = useFeedFilters(undefined, tagJump);
  const {
    query, setQuery, debounced, allVersions, cols, density, sourceId, setSourceId,
    catFilter, setCatFilter, cat, setCat, setTag, lang, feedFilters, applyFilterPatch,
  } = feedApi;
  useEffect(() => {
    if (!workPropJump) return;
    applyFilterPatch({
      workProps: [workPropJump.token],
      workPropMode: "all",
      ...(workPropJump.sourceId ? { src: workPropJump.sourceId } : {}),
    });
    window.scrollTo({ top: 0 });
  }, [workPropJump?.n, workPropJump?.token, workPropJump?.sourceId]);
  // 「新发现」是种子库上的一个服务端窗口视图：只读本库收录时间，不改动用户原有筛选，
  // 关闭后原筛选和滚动位置原样回来。锚点在打开/切换窗口/分类时固定，分页不漂移。
  const [discOpen, setDiscOpen] = useState(false);
  const [discCat, setDiscCat] = useState("all");
  const [discDays, setDiscDays] = useState(1);
  const [discAnchor, setDiscAnchor] = useState(() => Math.floor(Date.now() / 1000));
  // 每次应用快速视图都重新取锚点：同一视图再点一次也要刷新相对时间窗口。
  const [anchorNonce, setAnchorNonce] = useState(0);
  const discScrollRef = useRef(0);
  const restoreScrollRef = useRef<number | null>(null);

  const [sources, setSources] = useState<Source[]>([]);
  // 来源元数据决定 cat 是 category 还是 JavDB scope；分类非空时必须等它落定。
  const [metaStatus, setMetaStatus] = useState<"loading" | "ready" | "error">("loading");
  const [metaConfirmedKey, setMetaConfirmedKey] = useState("");
  const [metaError, setMetaError] = useState("");
  const [metaRetry, setMetaRetry] = useState(0);
  // JavDB 的「分类」：榜单 / 标签页各是一条源，这里只做切换，不重抓
  const [jdPresets, setJdPresets] = useState<SourcePreset[]>([]);
  const [cats, setCats] = useState<Category[]>([]);
  const [filters, setFilters] = useState<FilterOption[]>([]);
  // 标签 chip 默认只放 30 个，避免整条工具栏被标签淹掉
  const [tagsOpen, setTagsOpen] = useState(false);
  const [facets, setFacets] = useState<JavdbFacets | null>(null);
  /** 当前 facets 所属来源；切源首帧不显示旧来源分面。 */
  const [facetsSourceId, setFacetsSourceId] = useState(0);
  const [reloadKey, setReloadKey] = useState(0);
  const [versions, setVersions] = useState<Torrent | null>(null);
  // v2026-12-23r：按卡片选择来源（只影响该卡片的发送来源，不改全局 feed 来源筛选）
  const [pickedSource, setPickedSource] = useState<Record<string, number>>({});
  const [historyTarget, setHistoryTarget] = useState<{ codeKey?: string; infohash?: string; title?: string } | null>(null);
  const [relationsTarget, setRelationsTarget] = useState<Torrent | null>(null);
  const [workbench, setWorkbench] = useState<{ sourceId: number; workKey?: string; sourceName?: string; sourceKind?: string } | null>(null);
  const [oversize, setOversize] = useState<{ data: OversizeConfirmData; busy?: boolean; error?: string; sourceEpoch?: number; attemptId?: number } | null>(null);
  const oversizeRetry = useRef<((token: string) => Promise<void>) | null>(null);
  const oversizeAttemptRef = useRef<OversizeAttemptGuard | null>(null);
  const oversizeAttemptSeq = useRef(0);
  const closeOversizeAttempt = useCallback((attemptId?: number) => {
    const current = oversizeAttemptRef.current;
    if (!current) return;
    if (attemptId !== undefined && current.id !== attemptId) return;
    current.cancelled = true;
    oversizeAttemptRef.current = null;
    oversizeRetry.current = null;
    setOversize((prev) => (prev && (attemptId === undefined || prev.attemptId === attemptId) ? null : prev));
  }, []);
  const facetsRequestRef = useRef(0);
  const facetsSourceRef = useRef<number | null>(null);
  // 来源代际：A→B→A 返回同一 sourceId 时，旧来源的异步结果仍必须失效。
  const sourceEpochRef = useRef(0);
  const lastEpochSourceRef = useRef(sourceId);
  if (lastEpochSourceRef.current !== sourceId) {
    lastEpochSourceRef.current = sourceId;
    sourceEpochRef.current += 1;
  }
  const userRef = useRef(user);
  userRef.current = user;
  // 账号代际：A→B→A 回到同一账号时，旧账号会话的迟到结果仍必须失效。
  const userScope = smartUserScope(user);
  const accountEpochRef = useRef(0);
  const lastUserScopeRef = useRef(userScope);
  if (lastUserScopeRef.current !== userScope) {
    lastUserScopeRef.current = userScope;
    accountEpochRef.current += 1;
  }
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);
  const [versionsEpoch, setVersionsEpoch] = useState(-1);
  const [relationsEpoch, setRelationsEpoch] = useState(-1);
  const openVersions = useCallback((item: Torrent) => {
    setVersions(item);
    setVersionsEpoch(sourceEpochRef.current);
  }, []);
  const openRelations = useCallback((item: Torrent) => {
    setRelationsTarget(item);
    setRelationsEpoch(sourceEpochRef.current);
  }, []);

  // 真实切源/切账号：关闭绑定旧来源或旧账号的弹窗，并让旧尝试失效。
  const modalSourceRef = useRef(sourceId);
  useEffect(() => {
    if (modalSourceRef.current === sourceId) return;
    modalSourceRef.current = sourceId;
    setVersions(null);
    setRelationsTarget(null);
    closeOversizeAttempt();
  }, [sourceId, closeOversizeAttempt]);
  const modalUserRef = useRef(userScope);
  useEffect(() => {
    if (modalUserRef.current === userScope) return;
    modalUserRef.current = userScope;
    closeOversizeAttempt();
    // 与 App 登录切换一致：切账号后不把上一账号的进行中/终态内存结果带到新账号。
    resetSmartStore();
  }, [userScope, closeOversizeAttempt]);

  const notifiedSourceRef = useRef(sourceId);
  useLayoutEffect(() => {
    if (notifiedSourceRef.current === sourceId) return;
    notifiedSourceRef.current = sourceId;
    onSourceChange?.(sourceId);
  }, [sourceId, onSourceChange]);
  const [showTop, setShowTop] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const initialHealthSource = (() => {
    const raw = Number(new URLSearchParams(window.location.search).get("source_health") || 0);
    return Number.isFinite(raw) && raw > 0 ? raw : null;
  })();
  const [healthOpen, setHealthOpen] = useState(initialHealthSource != null);
  const [healthSourceId, setHealthSourceId] = useState<number | null>(initialHealthSource);
  const [sourceCov, setSourceCov] = useState<SourceCoverageReport | null>(null);
  /** 当前 coverage 状态所属来源；切源首帧不把旧来源覆盖统计当当前显示。 */
  const [covSourceId, setCovSourceId] = useState(0);
  const [covOpen, setCovOpen] = useState(false);
  const [covLoading, setCovLoading] = useState(false);
  const [covError, setCovError] = useState<string | null>(null);
  const [covNonce, setCovNonce] = useState(0);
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

  const sentinel = useRef<HTMLDivElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    // 桌面习惯：按 / 直接搜，Esc 清空并退出输入框。
    // 弹窗/筛选工作台打开时让按键留给当前层；组合输入、修饰键和编辑控件也放行。
    const onKey = (event: KeyboardEvent) => {
      const modified = event.ctrlKey || event.metaKey || event.altKey;
      const composing = event.isComposing || event.keyCode === 229;
      if (
        event.key === "/" &&
        !isTypingTarget(event.target) &&
        !modified &&
        !composing &&
        !hasOpenDialog()
      ) {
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
  }, [query, setQuery]);

  // 选中的是 JavDB 源时，分类条换成番号站自己的分面（有码/无码 + 标签）；
  // 放在 fetchPage 之前是因为发请求时要用它决定 category/scope 走哪个参数
  const activeSource = sourceId ? sources.find((item) => item.id === sourceId) : undefined;
  const isJavdb = activeSource?.kind === "javdb";
  // 只有「来源元数据已确认且未显式指定排序」才解析为 source_order；其它视图 date。
  const effectiveSort = effectiveFeedSort(feedFilters.sort, feedFilters.sortExplicit, isJavdb);
  // 非空分类必须等来源资料确定它属于 category 还是 JavDB scope；无效分类先清掉再发列表请求。
  const metaRequestKey = `${refreshToken}:${reloadKey}`;
  const metaConfirmed = metaStatus === "ready" && metaConfirmedKey === metaRequestKey;
  const categoryResolved =
    !cat ||
    (metaConfirmed &&
      categoryValidForSource(sourceId, sources, cat, cats.map((item) => item.id)));
  const waitingForCategory = Boolean(cat) && !categoryResolved;
  const listReady = !waitingForCategory;
  const categoryMetaError = waitingForCategory && metaStatus === "error";
  const discoverKey = discOpen ? `${discCat}:${discDays}:${discAnchor}` : "";

  const hideBeforeRef = useRef(Math.floor(Date.now() / 1000));
  // 结果签名直接派生自发给服务端的完整查询（含 limit、分类口径、来源、评分、语言等），
  // 不再手写字段列表；bootstrap 后 isJavdb 从 false 变成 true 也会触发新查询。
  const filterSig = useMemo(
    () =>
      feedQuerySignature(
        { ...feedFilters, sort: effectiveSort, q: debounced },
        { limit: pageSize, scopeIsCat: isJavdb },
      ) + (discOpen
        ? "|discover:" + discCat + ":" + discDays + ":" + discAnchor
        : feedFilters.days > 0 ? "|window:" + anchorNonce : ""),
    [feedFilters, effectiveSort, debounced, pageSize, isJavdb, discOpen, discCat, discDays, discAnchor, anchorNonce],
  );
  // One time-window anchor per filter signature: feed pages, scope token and
  // smart validation all share the exact same cutoff.
  const windowAnchor = useMemo(() => Math.floor(Date.now() / 1000), [filterSig]);
  const coverageFilters = useMemo(
    () => ({
      ...feedQueryFrom(
        { ...feedFilters, sort: effectiveSort, q: debounced },
        {
          page: 1,
          limit: pageSize,
          hideBefore: hideBeforeRef.current,
          windowAnchor: discOpen ? discAnchor : feedFilters.days > 0 ? windowAnchor : undefined,
          scopeIsCat: isJavdb,
        },
      ),
      discover: discOpen ? discCat : undefined,
      days: discOpen ? discDays : feedFilters.days,
    }),
    [feedFilters, effectiveSort, debounced, pageSize, isJavdb, discOpen, discCat, discDays, discAnchor, windowAnchor],
  );
  const currentQuerySnapshot = useMemo<CommittedFeedSnapshot>(
    () => ({
      state: feedFilters,
      effectiveSort,
      scopeIsCat: isJavdb,
      q: debounced,
      discover: discOpen ? { category: discCat, days: discDays, anchor: discAnchor } : null,
      days: discOpen ? discDays : feedFilters.days,
      windowAnchor: discOpen ? discAnchor : feedFilters.days > 0 ? windowAnchor : undefined,
      hideBefore: hideBeforeRef.current,
      limit: pageSize,
      sourceId,
    }),
    [feedFilters, effectiveSort, isJavdb, debounced, discOpen, discCat, discDays, discAnchor, windowAnchor, pageSize, sourceId],
  );
  const querySnapshotBySig = useRef<Map<string, CommittedFeedSnapshot>>(new Map());
  useEffect(() => {
    const map = querySnapshotBySig.current;
    map.set(filterSig, currentQuerySnapshot);
    if (map.size > 128) {
      for (const key of [...map.keys()].slice(0, map.size - 64)) map.delete(key);
    }
  }, [filterSig, currentQuerySnapshot]);
  // 覆盖摘要：切筛选时保留上一次的数字并标「更新中」，不再先清空——原来每次筛选
  // 都 setSourceCov(null)，摘要条整块闪掉、布局跟着跳。只有换来源才清空（数字属于
  // 另一个来源），换筛选只做覆盖式更新。
  const covSourceRef = useRef(0);
  const covRequestRef = useRef(0);
  useEffect(() => {
    const requestId = ++covRequestRef.current;
    if (waitingForCategory) {
      covSourceRef.current = 0;
      setCovSourceId(0);
      setSourceCov(null);
      setCovLoading(false);
      setCovError(null);
      return;
    }
    if (!sourceId) {
      covSourceRef.current = 0;
      setCovSourceId(0);
      setSourceCov(null);
      setCovLoading(false);
      setCovError(null);
      return;
    }
    if (covSourceRef.current !== sourceId) {
      covSourceRef.current = sourceId;
      setSourceCov(null);
    }
    setCovSourceId(sourceId);
    let cancelled = false;
    setCovLoading(true);
    setCovError(null);
    api.sourceCoverage(sourceId, coverageFilters, { timeoutMs: FEED_TIMEOUT_MS })
      .then((cov) => {
        if (!cancelled && requestId === covRequestRef.current) { setSourceCov(cov); setCovError(null); }
      })
      .catch((err) => {
        if (!cancelled && requestId === covRequestRef.current) {
          setCovError((err as Error).message || "覆盖统计读取失败");
        }
      })
      .finally(() => {
        if (!cancelled && requestId === covRequestRef.current) setCovLoading(false);
      });
    return () => { cancelled = true; };
  }, [sourceId, coverageFilters, covNonce, waitingForCategory]);
  // 恢复上一有效筛选：每个筛选签名留一份当时的 FeedState 快照（有界），
  // 新筛选加载失败时按 resultSig 找回最后一份成功的筛选并一键还原。
  const snapshotBySig = useRef<Map<string, FeedState>>(new Map());
  useEffect(() => {
    const map = snapshotBySig.current;
    map.set(filterSig, feedFilters);
    if (map.size > 24) {
      for (const key of [...map.keys()].slice(0, map.size - 12)) map.delete(key);
    }
  }, [filterSig, feedFilters]);
  const fetchPage = useCallback(
    (page: number, cursor = "", signal?: AbortSignal) =>
      api.feed(
        {
          ...feedQueryFrom(
            { ...feedFilters, sort: effectiveSort, q: debounced },
            {
              page,
              limit: pageSize,
              cursor,
              hideBefore: hideBeforeRef.current,
              windowAnchor: discOpen ? discAnchor : feedFilters.days > 0 ? windowAnchor : undefined,
              scopeIsCat: isJavdb,
            },
          ),
          discover: discOpen ? discCat : undefined,
          days: discOpen ? discDays : feedFilters.days,
        },
        { signal, timeoutMs: FEED_TIMEOUT_MS },
      ),
    [pageSize, debounced, feedFilters, effectiveSort, isJavdb, windowAnchor, discOpen, discCat, discDays, discAnchor],
  );

  const {
    items, itemsRef, pendingNew, total, pages, loaded,
    loading, loadKind, loadingMore, error, errorKind, moreError, moreErrorKind,
    cursorNotice, canLoadMore, loadMoreAvailable,
    resultSig, resultAllVersions, resultSort, resultDiscover, resultSourceView, stale, discoverInfo,
    loadFirst, loadMore, mergeTop, applyPending, cancel,
  } = useFeedPagination({
    fetchPage,
    onStats,
    filterSig,
    activated,
    ready: listReady,
    sourceId,
    reloadKey,
    refreshToken,
    allVersions,
    sort: effectiveSort,
    discover: discoverKey,
    sourceView: isJavdb,
    patch,
  });

  // 屏幕上的列表属于上一次筛选（stale）且这次加载失败时，按 resultSig 找回
  // 最后一次成功的筛选快照，给用户一个「恢复上一有效筛选」的出口。
  const restoreFilters = stale && resultSig ? snapshotBySig.current.get(resultSig) : undefined;
  // 版本弹窗与详情来源只跟随已成功提交的列表结果：A→B 请求在途或失败时，
  // 旧 A 卡仍绑定 A 的来源与查询快照；只有 B 成功提交后才切到 B。
  const committedSnapshot = resultSig
    ? querySnapshotBySig.current.get(resultSig)
    : currentQuerySnapshot;
  const versionsContext = committedSnapshot ?? currentQuerySnapshot;
  const versionsScope = useMemo(() => versionsScopeFromSnapshot(versionsContext), [versionsContext]);
  const versionsSourceId = versionsContext.sourceId > 0 ? versionsContext.sourceId : undefined;
  const versionsDiscover = versionsContext.discover ?? undefined;

  // 首次切到种子库时才真正发请求：如果直接从 ?tab=settings 打开，不必先拉一遍列表
  useEffect(() => {
    if (active) setActivated(true);
  }, [active]);

  // 源列表 + 推荐源 + 分类档位：三份数据都跟筛选无关，合成一个请求拿
  // （/api/bootstrap/meta）。原来这里是三个 useEffect、三个往返。
  useEffect(() => {
    const requestKey = `${refreshToken}:${reloadKey}`;
    let cancelled = false;
    setMetaStatus("loading");
    setMetaError("");
    api
      .bootstrapMeta({ timeoutMs: FEED_TIMEOUT_MS })
      .then(({ sources: rows, presets, categories: payload }) => {
        if (cancelled) return;
        setSources(rows.items);
        setJdPresets(presets.items.filter((item) => item.kind === "javdb"));
        setCats(payload.categories);
        setFilters(payload.filters);
        setMetaConfirmedKey(requestKey);
        setMetaStatus("ready");
      })
      .catch((err) => {
        if (cancelled) return;
        setSources([]);
        setJdPresets([]);
        setCats([]);
        setMetaError((err as Error)?.message || "来源资料加载失败");
        setMetaStatus("error");
      });
    return () => {
      cancelled = true;
    };
  }, [refreshToken, reloadKey, metaRetry]);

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

  const handleSmart = useCallback(
    async (item: Torrent, mode: "work" | "exact") => {
      const target = smartTarget(item, allVersions);
      const requestEpoch = sourceEpochRef.current;
      const requestAccountEpoch = accountEpochRef.current;
      const pickedSid = pickedSource[item.infohash];
      const current = getSmart(target.key);
      if (isSmartBusy(current)) return;
      const requestId = newRequestId();
      const startedAt = Date.now();
      setSmart(target.key, { key: target.key, requestId, status: "checking", startedAt });
      const query = {
        ...feedQueryFrom(
          { ...feedFilters, sort: effectiveSort, q: debounced },
          {
            page: 1, limit: pageSize, hideBefore: hideBeforeRef.current,
            windowAnchor: discOpen ? discAnchor : feedFilters.days > 0 ? windowAnchor : undefined,
            scopeIsCat: isJavdb,
          },
        ),
        // One-click must use the same explicit discovery scope as the list.
        ...(discOpen ? { discover: discCat, days: discDays } : {}),
        // v2026-12-23r：卡片上选择的来源进入 scope 指纹，不改全局 feed 来源筛选
        ...(pickedSid ? { source_id: pickedSid } : {}),
      };
      // 本地阶段：拿到范围令牌之前可证明未提交；POST 已发出后只能以服务端账本为准。
      let postAttempted = false;
      try {
        const scope = await api.feedScope(query, {
          mode,
          code_key: item.code_key || undefined,
          infohash: item.infohash,
        });
        if (!aliveRef.current || userRef.current !== user || accountEpochRef.current !== requestAccountEpoch) return;
        if (sourceEpochRef.current !== requestEpoch) {
          if (getSmart(target.key)?.requestId === requestId) clearSmart(target.key);
          return;
        }
        if (getSmart(target.key)?.requestId !== requestId) return;
        setSmart(target.key, { key: target.key, requestId, status: "verifying", startedAt });
        // 明确选源时保留预检的原条目供提交时复核；work 仍可在同源内择优。
        const submitTarget = {
          mode,
          ...(item.code_key ? { code_key: item.code_key } : {}),
          ...(mode === "exact" || pickedSid ? { infohash: item.infohash } : {}),
          ...(pickedSid ? { source_id: pickedSid } : {}),
        };
        // 引用在真实 POST 发出前一刻才持久化；此前 scope 失败只记未尝试标记。
        const baseRef = {
          request_id: requestId,
          user,
          key: target.key,
          mode: target.mode,
          code_key: smartCodeKey(item),
          infohash: String(item.infohash || "").toLowerCase(),
          created_at: startedAt,
          submit_attempted: true,
          ...(pickedSid ? { source_id: pickedSid } : {}),
        };
        rememberSmartRef(baseRef);
        postAttempted = true;
        const result = await api.smartDownload({
          request_id: requestId,
          ...submitTarget,
          scope_token: scope.scope_token,
        });
        if (!aliveRef.current || userRef.current !== user || accountEpochRef.current !== requestAccountEpoch) return;
        if (getSmart(target.key)?.requestId !== requestId) return;
        setSmart(target.key, {
          key: target.key,
          requestId,
          status: result.status,
          result,
          startedAt,
        });
        rememberSmartRef({
          ...baseRef,
          infohash: String(result.selected?.infohash || item.infohash || "").toLowerCase(),
        });
        if (!smartSuccess(result) && result.status !== "in_progress" && result.status !== "uncertain"
          && result.status !== "confirmation_required" && smartProvenNotSent(result)) {
          forgetSmartRef(user, target.key, requestId);
        }
        if (sourceEpochRef.current !== requestEpoch) return;
        if (smartSuccess(result)) {
          if (result.selected) onSmartDone?.(result.selected, result.status);
          toast("ok", smartResultLine(result));
        } else if (result.status === "confirmation_required" && result.confirmation_token && result.selected) {
          // >10 GiB：服务端已核验并返回一次性 token；此时尚未提交，等用户确认
          const sel = result.selected;
          const scopeToken = scope.scope_token;
          const attemptId = oversizeAttemptSeq.current + 1;
          oversizeAttemptSeq.current = attemptId;
          const attempt: OversizeAttemptGuard = {
            id: attemptId,
            user: smartUserScope(user),
            accountEpoch: requestAccountEpoch,
            sourceEpoch: requestEpoch,
            key: target.key,
            mode: target.mode,
            requestId,
            submitted: false,
            cancelled: false,
          };
          const retry = async (token: string) => {
            // 每次确认回调最多消费一次：账号/来源/范围/当前尝试都必须匹配。
            if (!aliveRef.current) return;
            if (userRef.current !== user || accountEpochRef.current !== requestAccountEpoch) return;
            if (sourceEpochRef.current !== requestEpoch) return;
            if (oversizeAttemptRef.current !== attempt) return;
            if (attempt.cancelled || attempt.submitted) return;
            if (getSmart(target.key)?.requestId !== requestId) return;
            attempt.submitted = true;
            const retryId = newRequestId();
            const retryAt = Date.now();
            const retryInfohash = String(sel.infohash || item.infohash || "").toLowerCase();
            // 新提交在发出前先替换同账号同范围的引用；重载只查询这个实际提交编号。
            rememberSmartRef({
              request_id: retryId,
              user,
              key: target.key,
              mode: target.mode,
              code_key: smartCodeKey(item),
              infohash: retryInfohash,
              created_at: retryAt,
              submit_attempted: true,
              ...(pickedSid ? { source_id: pickedSid } : {}),
            });
            setOversize((prev) => (prev && prev.attemptId === attemptId ? { ...prev, busy: true, error: "" } : prev));
            setSmart(target.key, { key: target.key, requestId: retryId, status: "verifying", startedAt: retryAt });
            let res2: SmartResult;
            try {
              res2 = await api.smartDownload({
                request_id: retryId,
                ...submitTarget,
                scope_token: scopeToken,
                confirmation_token: token,
              });
            } catch (err2) {
              if (!aliveRef.current || userRef.current !== user || accountEpochRef.current !== requestAccountEpoch) return;
              if (getSmart(target.key)?.requestId !== retryId) return;
              const msg2 = err2 instanceof ApiError ? err2.message : (err2 as Error).message || "提交失败";
              const uncertainResult: SmartResult = {
                ok: false, request_id: retryId, status: "uncertain",
                submit_disposition: "may_have_submitted", error: msg2,
              };
              setSmart(target.key, {
                key: target.key, requestId: retryId, status: "uncertain", result: uncertainResult,
                startedAt: retryAt, error: msg2,
              });
              const sameSourceNow = sourceEpochRef.current === requestEpoch;
              const wasCancelled = attempt.cancelled;
              closeOversizeAttempt(attemptId);
              if (sameSourceNow && !wasCancelled) toast("err", msg2);
              return;
            }
            if (!aliveRef.current || userRef.current !== user || accountEpochRef.current !== requestAccountEpoch) return;
            if (getSmart(target.key)?.requestId !== retryId) return;
            const normalizedResult: SmartResult = res2.status === "uncertain" && !res2.submit_disposition
              ? { ...res2, submit_disposition: "may_have_submitted" }
              : res2;
            setSmart(target.key, {
              key: target.key, requestId: retryId, status: normalizedResult.status,
              result: normalizedResult, startedAt: retryAt,
            });
            if (!smartSuccess(normalizedResult) && normalizedResult.status !== "in_progress"
              && normalizedResult.status !== "uncertain" && smartProvenNotSent(normalizedResult)) {
              forgetSmartRef(user, target.key, retryId);
            }
            const sameSourceNow = sourceEpochRef.current === requestEpoch;
            const wasCancelled = attempt.cancelled;
            // 旧确认框对应的尝试已发出并已有结果：一律关闭旧框/清回调，绝不重开过时弹窗。
            closeOversizeAttempt(attemptId);
            if (!sameSourceNow) return;
            if (smartSuccess(normalizedResult)) {
              if (normalizedResult.selected) onSmartDone?.(normalizedResult.selected, normalizedResult.status);
              toast("ok", smartResultLine(normalizedResult));
            } else if (normalizedResult.status === "confirmation_required") {
              // 已消费的旧确认不能重开；状态已记录，需要新操作时由既有入口重新发起。
            } else {
              const errorText = smartFallbackRateLimitText(normalizedResult) || normalizedResult.error || smartResultLine(normalizedResult);
              if (!wasCancelled) toast("err", errorText);
            }
          };
          if (oversizeAttemptRef.current) oversizeAttemptRef.current.cancelled = true;
          oversizeAttemptRef.current = attempt;
          oversizeRetry.current = retry;
          setOversize({
            data: {
              from: "smart", infohash: sel.infohash, code: item.code || sel.code, title: item.title,
              source_id: sel.source_id, source_name: sel.source_name, size_bytes: sel.size_bytes,
              evidence_rev: sel.evidence_rev, confirmation_token: result.confirmation_token,
              expires_at: result.expires_at, target: result.target, checked_at: sel.checked_at,
              seeders: sel.seeders,
            },
            sourceEpoch: requestEpoch,
            attemptId,
          });
        } else if (result.status === "oversize_available") {
          if (sourceEpochRef.current === requestEpoch) {
            toast("err", result.error || "只有超过 10 GiB 的候选，请明确选择具体版本后再发送");
            openVersions(item);
          }
        } else {
          toast("err", smartFallbackRateLimitText(result) || result.error || smartResultLine(result));
        }
      } catch (err) {
        if (!aliveRef.current || userRef.current !== user || accountEpochRef.current !== requestAccountEpoch) return;
        if (sourceEpochRef.current !== requestEpoch && !postAttempted) {
          if (getSmart(target.key)?.requestId === requestId) clearSmart(target.key);
          return;
        }
        const message = err instanceof ApiError ? err.message : (err as Error).message || "提交失败";
        const body = err instanceof ApiError && err.body && typeof err.body === "object"
          ? (err.body as { request_id?: string; status?: string; error?: string; submit_disposition?: string })
          : null;
        // 只有两种本地/服务端合同可证明的未提交：还没拿到范围令牌（POST 未发出），
        // 或后端按合同对同一 request_id 返回 status=failed 且去向不是可能已提交。
        // 代理/网关任意 4xx、网络中断、5xx 都可能是响应丢失，统一保守锁定。
        const bodyDisposition = typeof body?.submit_disposition === "string" ? body.submit_disposition : "";
        const dispositionAllowsUnsubmitted = !bodyDisposition
          || bodyDisposition === "not_attempted" || bodyDisposition === "confirmed_not_sent";
        const errStatus = err instanceof ApiError ? err.status : 0;
        const serverRejected = errStatus >= 400 && errStatus < 500 && !!body && body.request_id === requestId
          && body.status === "failed" && dispositionAllowsUnsubmitted;
        const provablyUnsubmitted = !postAttempted || serverRejected;
        const status: SmartResult["status"] = provablyUnsubmitted ? (serverRejected ? "failed" : "not_sent") : "uncertain";
        const submitDisposition = provablyUnsubmitted ? "not_attempted" : "may_have_submitted";
        const reason = serverRejected ? (body?.error || message) : message;
        const shown = provablyUnsubmitted ? `未提交：${reason}` : "提交结果未确认，请查看发送历史或 qB 状态，勿重复提交";
        const result: SmartResult = {
          ok: false, request_id: requestId, status, submit_disposition: submitDisposition, error: shown,
        };
        if (getSmart(target.key)?.requestId === requestId) {
          setSmart(target.key, { key: target.key, requestId, status, result, startedAt, error: shown });
          if (provablyUnsubmitted) {
            if (!postAttempted) {
              // 范围接口在真实 POST 前失败：只记录明确未尝试的本地引用，方便重载后解锁重试，
              // 恢复逻辑不会把它当成已提交请求锁成 uncertain。
              rememberSmartRef({
                request_id: requestId,
                user,
                key: target.key,
                mode: target.mode,
                code_key: smartCodeKey(item),
                infohash: String(item.infohash || "").toLowerCase(),
                created_at: startedAt,
                submit_attempted: false,
                error: shown,
                ...(pickedSid ? { source_id: pickedSid } : {}),
              });
            } else {
              // POST 已被合同证明未提交：只清理本次同账号同范围请求引用，保留其它历史。
              forgetSmartRef(user, target.key, requestId);
            }
          }
        }
        if (sourceEpochRef.current === requestEpoch) toast("err", shown);
      }
    },
    [allVersions, debounced, feedFilters, effectiveSort, isJavdb, onSmartDone, openVersions, pageSize, pickedSource, toast, user, windowAnchor, discOpen, discCat, discDays, discAnchor, closeOversizeAttempt],
  );

  // 刷新/重新登录后只读恢复最近请求的结果；不重发、不存 token。
  // 页面可见时低频（30s）向服务端账本核对本机未决引用；不可见时不请求，
  // 请求失败保留现有状态，登录隔离依赖按 user 读取本机引用与切换用户时清空内存态。
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let inFlight = false;
    const visible = () => typeof document === "undefined" || document.visibilityState !== "hidden";
    const recover = () => {
      if (cancelled || inFlight || !visible()) return;
      // 每次节奏点重新读取引用，才能覆盖挂载后才创建的操作；没有未决引用时不发请求。
      const refs = loadSmartRefs(user).filter((ref) => {
        const current = getSmart(ref.key);
        if (!current) return true;
        if (current.requestId !== ref.request_id) return false;
        return current.status === "in_progress" || current.status === "uncertain";
      });
      if (!refs.length) return;
      // submit_attempted === false 是纯本地“已知未尝试”标记：只做本地恢复与精确清理，
      // 绝不贡献 smartOperations 请求编号，也不占用回查预算；缺省该字段的旧 refs 仍按已尝试核对。
      const localUnattempted = refs.filter((ref) => ref.submit_attempted === false);
      const queryRefs = refs.filter((ref) => ref.submit_attempted !== false);
      localUnattempted.forEach((ref) => {
        const current = getSmart(ref.key);
        if (current && current.requestId !== ref.request_id) return;
        if (current && (current.status === "checking" || current.status === "verifying")) return;
        const error = ref.error || "发送前范围核验失败，未提交；可以重新发送";
        const result: SmartResult = {
          ok: false, request_id: ref.request_id, status: "not_sent",
          submit_disposition: "not_attempted", error,
        };
        setSmart(ref.key, {
          key: ref.key, requestId: ref.request_id, status: "not_sent",
          startedAt: ref.created_at, result, error,
        });
        forgetSmartRef(user, ref.key, ref.request_id);
      });
      if (!queryRefs.length) return;
      inFlight = true;
      const queryAccountEpoch = accountEpochRef.current;
      const querySourceEpoch = sourceEpochRef.current;
      // Bounded own unresolved list: ask only about request ids saved on this
      // device, not the latest-30 history window (older unresolved ops still recover).
      api.smartOperations({ request_ids: queryRefs.map((ref) => ref.request_id).join(","), limit: 40 }).then((res) => {
        if (cancelled || !aliveRef.current || userRef.current !== user
          || accountEpochRef.current !== queryAccountEpoch
          || sourceEpochRef.current !== querySourceEpoch) return;
        if (!res || res.ok === false || !Array.isArray(res.items)) return;
        const allRefs = loadSmartRefs(user).filter((ref) => ref.submit_attempted !== false);
        const refSet = allRefs.length ? allRefs : queryRefs;
        queryRefs.forEach((ref) => {
          const current = getSmart(ref.key);
          if (current && current.requestId !== ref.request_id) return;
          if (current && (current.status === "checking" || current.status === "verifying")) return;
          const op = smartMatchOperation(ref, res.items, refSet);
          if (op) {
            const state = smartStateFromOperation(op, user);
            if (state) {
              // 兼容显示番号归一/后端小写历史别名：结果始终写回本机引用所在的账号+范围键。
              setSmart(ref.key, { ...state, key: ref.key, requestId: ref.request_id });
            }
            return;
          }
          const lowerId = ref.request_id.toLowerCase();
          const hasRelated = res.items.some(
            (item) => item.request_id === ref.request_id || (lowerId !== ref.request_id && item.request_id === lowerId),
          );
          // 服务器虽有记录但账号/范围/来源/唯一性不匹配：绝不把别的操作写进本机引用。
          if (hasRelated) return;
          // 没有记录不等于没提交：可能仍在处理、记录已过期，或请求从未到达。
          // 只有超过 5 秒仍查不到时才降级为「未确认」，不提示可重新发起。
          if (Date.now() - ref.created_at < 5000) return;
          const error = "暂未找到操作记录（可能已过期或尚未落库），结果未确认；请查看发送历史或 qB 状态";
          const result: SmartResult = {
            ok: false, request_id: ref.request_id, status: "uncertain",
            submit_disposition: "may_have_submitted", error,
          };
          setSmart(ref.key, {
            key: ref.key, requestId: ref.request_id, status: "uncertain", startedAt: ref.created_at,
            error, result,
          });
        });
      }).catch(() => undefined).finally(() => { inFlight = false; });
    };
    recover();
    const timer = window.setInterval(recover, 30_000);
    const onVisibility = () => { if (visible()) recover(); };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [active, user]);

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
  hasMoreRef.current = canLoadMore;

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

  // 块的 id 取块首列表身份键：折叠模式用分组键（代表种子换了也不跳屏），
  // 全版本模式用独立规范 hash，避免同番号不同版本共用块 id/高度缓存。
  // 必须用已提交列表对应的 resultAllVersions：切模式后旧列表还在屏幕上时，
  // 新 allVersions 尚未对应到这些条目，不能让两个版本块首撞成同一个 group key。
  const blocks = useMemo(() => {
    const out: { id: string; rows: Torrent[] }[] = [];
    for (let i = 0; i < items.length; i += pageSize) {
      const rows = items.slice(i, i + pageSize);
      out.push({ id: rows[0] ? torrentListKey(rows[0], resultAllVersions) : `block-${i}`, rows });
    }
    return out;
  }, [items, pageSize, resultAllVersions]);

  const reachedEnd = loaded > 0 && loaded >= pages;
  // 摘要只列「和默认值不同」的项；默认展示已下载不该算一条筛选。
  const filterNames = useMemo(
    () => ({
      source: sources.find((item) => item.id === sourceId)?.name,
      category: cats.find((item) => item.id === cat)?.name,
      filter: filters.find((item) => item.id === catFilter)?.name?.split("（")[0],
    }),
    [sources, sourceId, cats, cat, filters, catFilter],
  );
  const chips = useMemo(
    () => activeFilters(feedFilters, filterNames, effectiveSort),
    [feedFilters, filterNames, effectiveSort],
  );

  // 分类条只对 sukebei 有意义：混入 Knaben / TPB / 通用 RSS 时，它们的
  // category_id 不是 1_1 / 2_2 这套编号，硬显示会多出「5001000」这种看不懂的 chip。
  // 选中的是 JavDB 源时，分类条换成番号站自己的分面（有码/无码 + 标签）
  // 同类的 JavDB 源（榜单 / 标签页）在同一条「分类」切换条里列出来
  const jdSources = sources.filter((item) => item.kind === "javdb");
  const jdMissing = jdPresets.filter((preset) => !sources.some((item) => item.name === preset.name));
  const visibleFacets = isJavdb && facetsSourceId === sourceId ? facets : null;
  useEffect(() => {
    const requestId = ++facetsRequestRef.current;
    if (!isJavdb) {
      facetsSourceRef.current = null;
      setFacets(null);
      setFacetsSourceId(0);
      return;
    }
    if (facetsSourceRef.current !== sourceId) {
      facetsSourceRef.current = sourceId;
      setFacets(null);
    }
    let alive = true;
    // 分面按当前源统计：切到「JavDB · 有码」时就不该再显示另一条源的「無碼 27」。
    // 请求序号 + 当前来源判断共同丢弃迟到旧响应/旧错误（含 A→B→A）。
    api.javdbFacets(sourceId)
      .then((data) => {
        if (!alive || requestId !== facetsRequestRef.current) return;
        setFacets(data);
        setFacetsSourceId(sourceId);
      })
      .catch(() => {
        if (!alive || requestId !== facetsRequestRef.current) return;
        setFacets(null);
        setFacetsSourceId(sourceId);
      });
    return () => { alive = false; };
  }, [isJavdb, sourceId, reloadKey]);

  const showCats =
    sources.length === 0
      ? true
      : sourceId
        ? (activeSource ? (activeSource.kind ?? "nyaa") === "nyaa" : false)
        : sources.filter((item) => item.enabled).every((item) => (item.kind ?? "nyaa") === "nyaa");

  // 来源确定后按当前分类域规则校验：无效/未知/不支持分类的来源只清 cat，
  // 保留用户选中的 src 与其他筛选；未解析/失败时不在加载期抢先清空。
  useEffect(() => {
    if (!metaConfirmed || !cat) return;
    if (categoryValidForSource(sourceId, sources, cat, cats.map((item) => item.id))) return;
    applyFilterPatch({ cat: "" });
  }, [metaConfirmed, cat, sourceId, sources, cats, applyFilterPatch]);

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

  const pickSource = (next: number) => {
    if (next === sourceId) return;
    // 与筛选工作台共用同一套字段兼容/分类域语义。
    applyFilterPatch(sourceCompatibilityPatch(next, sources, {
      currentSourceId: sourceId,
      currentCat: cat,
      categoryIds: cats.length ? cats.map((item) => item.id) : undefined,
    }));
    window.scrollTo({ top: 0, behavior: "auto" });
  };

  // 点「添加」：按推荐源建一条，建完直接切过去（榜单/标签页都是独立源）
  const addJdPreset = async (preset: SourcePreset) => {
    try {
      const { source } = await api.addPreset(preset.key);
      const { items } = await api.sources();
      setSources(items);
      setSourceId(source.id);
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

  const openDiscover = () => {
    discScrollRef.current = window.scrollY;
    setDiscCat("all"); setDiscDays(1); setDiscAnchor(Math.floor(Date.now() / 1000));
    setDiscOpen(true);
  };
  const closeDiscover = () => {
    restoreScrollRef.current = discScrollRef.current;
    setDiscOpen(false);
  };
  const changeDiscover = (nextCat: string, nextDays: number) => {
    setDiscCat(nextCat); setDiscDays(nextDays); setDiscAnchor(Math.floor(Date.now() / 1000));
  };
  const applyQuickView = (view: QuickView) => {
    if (view.discover) {
      if (!discOpen) discScrollRef.current = window.scrollY;
      setDiscCat(view.discover.category);
      setDiscDays(view.discover.days);
      setDiscAnchor(Math.floor(Date.now() / 1000));
      setDiscOpen(true);
    } else if (discOpen) {
      setDiscOpen(false);
    }
    setAnchorNonce((n) => n + 1);
    applyFilterPatch(view.filters);
    window.scrollTo({ top: 0 });
  };
  useEffect(() => {
    if (discOpen || restoreScrollRef.current == null) return;
    const y = restoreScrollRef.current;
    restoreScrollRef.current = null;
    const timer = window.setTimeout(() => window.scrollTo({ top: y }), 60);
    return () => window.clearTimeout(timer);
  }, [discOpen]);

  return (
    <div className="page">
      <div className={`discover-bar${discOpen ? " is-open" : " is-collapsed"}`} role="region" aria-label="新发现">
        <div className="discover-head">
          <button type="button" className={discOpen ? "primary-btn" : "ghost-btn"}
            onClick={() => (discOpen ? closeDiscover() : openDiscover())} aria-pressed={discOpen}>
            {discOpen ? "返回种子库" : "新发现"}
          </button>
          {discOpen ? (
            <>
              <span className="discover-note">按本库收录时间统计，不是来源发布时间或 JavBus 分享时间；当前来源筛选会一起生效。</span>
              <span className="seg" role="group" aria-label="新发现时间窗口">
                {[1, 7].map((d) => (
                  <button key={d} type="button" className={discDays === d ? "on" : ""}
                    onClick={() => changeDiscover(discCat, d)}>{d === 1 ? "近 24 小时" : "近 7 天"}</button>
                ))}
              </span>
              <button type="button" className={feedFilters.watch ? "ghost-btn on" : "ghost-btn"}
                aria-pressed={feedFilters.watch}
                title="只显示你已关注番号的版本；与分类、时间窗口、来源等筛选一起生效"
                onClick={() => applyFilterPatch({ watch: !feedFilters.watch })}>
                {feedFilters.watch ? "★ 只看关注" : "☆ 只看关注"}
              </button>
            </>
          ) : null}
        </div>
        {discOpen ? (
          <>
            <div className="seg discover-cats" role="group" aria-label="新发现分类">
              {[["all", "全部"], ["new_work", "新作品"], ["new_version", "新版本"],
                ["new_relation", "新来源"], ["downloaded_new", "已下载新版本"]].map(([key, label]) => {
                const counts = discoverInfo?.counts;
                const win = counts ? (key === "all" ? counts.window.hashes : counts.window.categories[key] ?? 0) : null;
                const hit = counts ? (key === "all" ? counts.filtered.hashes : counts.filtered.categories[key] ?? 0) : null;
                return (
                  <button key={key} type="button" className={discCat === key ? "on" : ""}
                    aria-pressed={discCat === key}
                    title={counts ? `窗口内全部新收录 ${win} 个 hash；当前筛选命中 ${hit} 个 hash（保留其它筛选）` : key === "new_work" ? "首次入库的作品" : key === "new_version" ? "已有作品的新 hash" : key === "new_relation" ? "已有 hash 出现新的来源关系（不是新 hash）" : key === "downloaded_new" ? "同番号有下载历史的新版本" : "全部发现事件"}
                    onClick={() => changeDiscover(key, discDays)}>
                    {label}{" "}
                    {counts ? <span className="discover-cat-count" title={`窗口内 ${win} · 当前筛选命中 ${hit}`}>{win}/{hit}</span> : null}
                  </button>
                );
              })}
            </div>
            <p className="muted discover-summary">
              {discoverInfo
                ? `窗口内 ${discoverInfo.counts.window.hashes} 个新收录 hash（同 hash 多来源合并）· 当前筛选命中 ${discoverInfo.counts.filtered.hashes} 个 hash / ${discoverInfo.counts.filtered.groups ?? total} 组 · 统计本库入库或新增启用来源事件，不是种子发布时间或 JavBus 分享时间`
                : "正在读取窗口计数…"}
            </p>
          </>
        ) : null}
      </div>
      <FeedToolbar
        filters={feedApi}
        searchRef={searchRef}
        chips={chips}
        total={total}
        itemsCount={items.length}
        totalSize={totalSize(items)}
        isJavdb={isJavdb}
        sources={sources}
        jdSources={jdSources}
        jdMissing={jdMissing}
        facets={visibleFacets}
        tagsOpen={tagsOpen}
        setTagsOpen={setTagsOpen}
        filtersOpen={filtersOpen}
        setFiltersOpen={setFiltersOpen}
        narrow={narrow}
        showCats={showCats}
        leaves={leaves}
        allCount={allCount}
        filterOptions={filters}
        fetching={fetching}
        onPickSource={pickSource}
        onAddJdPreset={addJdPreset}
        onChooseCat={chooseCat}
        onPickFilter={pickFilter}
        onFetchCategory={() => void fetchCategory(cat)}
        onRefreshFeed={refreshFeed}
        onOpenSourceHealth={() => { setHealthSourceId(null); setHealthOpen(true); }}
      />

      <QuickViewsBar
        user={user}
        filters={feedFilters}
        discover={discOpen ? { category: discCat, days: discDays } : null}
        sources={sources}
        onApply={applyQuickView}
        onNotify={(message, kind) => toast(kind === "warn" ? "err" : "ok", message)}
      />

      {metaStatus === "error" ? (
        <div className="feed-banner alert" role="alert">
          <span>
            {categoryMetaError
              ? `来源资料加载失败，无法确认分类参数${metaError ? `：${metaError}` : ""}；列表请求已暂停，不会发送猜测分类。`
              : `来源资料加载失败${metaError ? `：${metaError}` : ""}；当前列表仍可正常加载，可重试刷新来源资料。`}
          </span>
          <span className="feed-banner-actions">
            <button type="button" className="ghost-btn" onClick={() => setMetaRetry((value) => value + 1)}>
              重试加载来源
            </button>
          </span>
        </div>
      ) : null}

      {sourceId && !waitingForCategory && covSourceId === sourceId && (sourceCov || covLoading || covError) ? (
        <div className="source-coverage-strip" role="status" aria-live="polite">
          {!sourceCov && covLoading ? (
            <div className="scs-main"><span className="muted">正在按当前来源与筛选读取覆盖统计…</span></div>
          ) : !sourceCov && covError ? (
            <div className="scs-main">
              <span>覆盖统计暂不可用：{covError}</span>
              <button type="button" className="ghost-btn" onClick={() => setCovNonce((n) => n + 1)}>重试</button>
            </div>
          ) : sourceCov ? (
            <>
              <div className="scs-main">
                <span><b>{sourceCov.views.selected ?? total}</b> 当前作品</span>
                <span className="scs-sep">·</span>
                <span><b>{sourceCov.distinct_hashes}</b> 版本</span>
                <span className="scs-extra">
                  <span className="scs-sep">/</span>
                  <span><b>{sourceCov.logical_groups ?? sourceCov.groups}</b> 来源逻辑作品</span>
                  <span className="scs-sep">/</span>
                  <span><b>{sourceCov.relations}</b> 来源关系</span>
                </span>
                {covLoading ? <span className="scs-updating muted small">· 按新筛选更新中…</span> : null}
                {covError && !covLoading ? (
                  <span className="scs-error small">
                    更新失败：{covError}
                    <button type="button" className="ghost-btn" onClick={() => setCovNonce((n) => n + 1)}>重试</button>
                  </span>
                ) : null}
                <button
                  type="button"
                  className="ghost-btn"
                  aria-expanded={covOpen}
                  onClick={() => setCovOpen((value) => !value)}
                >
                  为何数量不同
                </button>
              </div>
              {covOpen ? (
                <div className="scs-detail">
                  <p>
                    当前列表按全局番号键折叠，<b>{sourceCov.views.selected ?? total}</b> 是当前筛选下的原始分组数
                    （全部 {sourceCov.views.total} 组 / 优选 {sourceCov.views.preferred} 组 / 未入选 {sourceCov.views.excluded} 组）。
                    「来源逻辑作品」为全来源口径，当前筛选下的逻辑组未单独计算；列表并未按逻辑作品合并。
                  </p>
                  <ul>
                    <li>
                      来源关系 {sourceCov.relations} → 全局投影原始组 {sourceCov.groups} → 已确认逻辑组 {sourceCov.logical_groups ?? sourceCov.groups}
                      {sourceCov.verified_alias_groups ? `（${sourceCov.verified_alias_groups} 组有别名证据）` : ""}；
                      独立版本 {sourceCov.distinct_hashes} 个 hash。
                    </li>
                    <li>
                      来源自己的番号组 {sourceCov.source_groups ?? "未记录"}；
                      被其他来源改写全局番号投影的关系 {sourceCov.projection_changed_relations ?? 0} 条；
                      原始来源证据与全局展示键分开保存。
                    </li>
                    <li>
                      默认来源视图 {sourceCov.funnel?.default_groups ?? sourceCov.views.default} 组；
                      用户筛选排除 {sourceCov.funnel?.user_filtered_groups == null ? "不适用" : sourceCov.funnel.user_filtered_groups} 组；
                      筛选后 {sourceCov.funnel?.filtered_groups ?? sourceCov.views.total} 组；
                      隐藏已下载 {sourceCov.funnel?.downloaded_hidden_groups == null ? "不适用" : sourceCov.funnel.downloaded_hidden_groups} 组。
                    </li>
                    <li>
                      优选口径排除 {sourceCov.funnel?.preferred_excluded_groups == null ? "不适用" : sourceCov.funnel.preferred_excluded_groups} 组；
                      当前视图与全部差异 {sourceCov.funnel?.view_excluded_groups == null ? "不适用" : sourceCov.funnel.view_excluded_groups} 组。
                      {sourceCov.identity ? `身份别名：已确认 ${sourceCov.identity.verified_alias_relations} 条关系、歧义 ${sourceCov.identity.ambiguous_relations} 条关系、缺番号 ${sourceCov.identity.missing_code_relations} 条关系。` : ""}
                    </li>
                    <li>
                      体积证据（来源关系数）：冲突 {sourceCov.size.conflict} / 未知 {sourceCov.size.unknown} /
                      不在 1–10 GiB {sourceCov.size.out_of_range} / 合规 {sourceCov.size.in_range}。
                    </li>
                    <li>
                      时间证据：有效来源时间（种子发布或 JavBus 分享）{sourceCov.time.trusted} / 未知 {sourceCov.time.unknown} /
                      冲突 {sourceCov.time.conflict}；活跃度：未知 {sourceCov.availability.unknown} /
                      已知 {sourceCov.availability.known}（来源关系数）。
                    </li>
                  </ul>
                  <p className="muted small">
                    统计更新于 {sourceCov.as_of ? new Date(sourceCov.as_of * 1000).toLocaleTimeString("zh-CN", { hour12: false }) : "未记录"}
                    {sourceCov.as_of ? ` · 读取于 ${new Date(sourceCov.as_of * 1000).toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit"})}` : ""}
                    {sourceCov.views_consistent === false ? " · 优选与未入选之和不等于全部，视图口径不一致" : ""}
                  </p>
                </div>
              ) : null}
            </>
          ) : null}
        </div>
      ) : null}

      {pendingNew > 0 ? (
        <button type="button" className="new-items-banner" onClick={applyPending} disabled={!listReady}>
          有 {pendingNew} 条新增或更新 · 回顶查看
        </button>
      ) : null}

      {loading && items.length > 0 && loadKind === "scope" ? (
        <div className="feed-banner" role="status" aria-live="polite">
          <span>正在加载新筛选结果… 当前显示的是上一次筛选结果</span>
          <button type="button" className="ghost-btn" onClick={cancel}>取消</button>
        </div>
      ) : null}
      {loading && items.length > 0 && loadKind === "refresh" ? (
        <div className="feed-banner quiet" role="status" aria-live="polite">
          <span>正在刷新当前结果…</span>
          <button type="button" className="ghost-btn" onClick={cancel}>取消</button>
        </div>
      ) : null}
      {!loading && error && items.length > 0 ? (
        <div className="feed-banner alert" role="alert">
          <span>
            {stale ? "新筛选未加载成功" : "刷新未完成"}：{error}{feedErrorSuffix(errorKind)}
            {stale ? " · 当前显示的是上一次筛选结果" : " · 下方仍是上一次成功的结果"}
          </span>
          <span className="feed-banner-actions">
            <button type="button" className="ghost-btn" onClick={() => void loadFirst()} disabled={!listReady}>重试</button>
            {restoreFilters ? (
              <button type="button" className="ghost-btn" onClick={() => applyFilterPatch(restoreFilters)}>
                恢复上一有效筛选
              </button>
            ) : null}
          </span>
        </div>
      ) : null}
      {cursorNotice ? (
        <div
          className={`feed-banner${cursorNotice.tone === "error" ? " alert" : " quiet"}`}
          role={cursorNotice.tone === "error" ? "alert" : "status"}
          aria-live="polite"
        >
          <span>{cursorNotice.text}</span>
          {cursorNotice.tone === "error" ? (
            <span className="feed-banner-actions">
              <button
                type="button"
                className="ghost-btn"
                onClick={() => void loadFirst(true, { cursorRecovery: true, expectedSig: cursorNotice.sig })}
                disabled={!listReady}
              >
                重试加载第一页
              </button>
            </span>
          ) : null}
        </div>
      ) : null}

      <div className={`feed${loading && items.length === 0 ? " loading" : ""}`}>
        {loading && items.length === 0 && !categoryMetaError ? (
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
            <div className={`grid${cols ? ` density-${cols}` : ""}${density === "compact" ? " compact-cards" : ""}`}>
              {block.rows.map((item, i) => (
                <TorrentCard
                  key={item.infohash}
                  item={item}
                  blur={blur}
                  busy={busy.has(item.infohash)}
                  flash={justAdded === item.infohash}
                  onOpen={(picked) => onOpen(picked, items, resultSourceView, versionsSourceId)}
                  onDownload={onDownload}
                  onCode={openVersions}
                  onSmart={handleSmart}
                  onGoDownloads={onGoDownloads}
                  onGoSendHistory={onGoSendHistory}
                  onViewDeferred={onGoDeferred}
                  onRefresh={() => void loadFirst(true)}
                  refreshDisabled={!listReady}
                  lang={lang}
                  siteView={resultSourceView}
                  sort={resultSort}
                  discover={Boolean(resultDiscover)}
                  priority={index === 0 && i < 8}
                  allVersions={allVersions}
                  followed={Boolean(item.code_key && followedCodes?.has(item.code_key))}
                  onToggleFollow={onToggleFollow}
                  pickedSourceId={pickedSource[item.infohash]}
                  onPickSource={(picked, sourceId) => {
                    setPickedSource((prev) => ({ ...prev, [picked.infohash]: sourceId }));
                  }}
                  onOpenHistory={(picked) => {
                    setHistoryTarget({ codeKey: picked.code_key || picked.code || undefined, infohash: picked.infohash, title: picked.title });
                  }}
                  onOpenRelations={openRelations}
                  onOpenWorkbench={(_picked, sourceId, clickedKind) => {
                    const clickedSource = sources.find((item) => item.id === sourceId);
                    setWorkbench({
                      sourceId,
                      sourceName: clickedSource?.name,
                      sourceKind: clickedKind || clickedSource?.kind,
                    });
                  }}
                />
              ))}
            </div>
          </VirtualBlock>
        ))}
        {!loading && error && items.length === 0 ? (
          <div className="empty-state" role="alert">
            <p className="error">加载失败：{error}{feedErrorSuffix(errorKind)}</p>
            {errorKind === "timeout" ? (
              <p className="muted small">服务端在 {Math.round(FEED_TIMEOUT_MS / 1000)} 秒内没有返回，本次请求已中止；可以直接重试。</p>
            ) : errorKind === "cancelled" ? (
              <p className="muted small">你已取消本次加载，列表尚未更新。</p>
            ) : null}
            <div className="feed-error-actions">
              <button className="primary-btn" onClick={() => void loadFirst()} disabled={!listReady}>
                重试
              </button>
              {restoreFilters ? (
                <button className="ghost-btn" onClick={() => applyFilterPatch(restoreFilters)}>
                  恢复上一有效筛选
                </button>
              ) : null}
            </div>
          </div>
        ) : null}
        {!loading && !error && items.length === 0 ? (
          <div className="empty-state">
            <span className="empty-icon" aria-hidden>⌕</span>
            {discOpen ? (
              <p>此窗口没有新增，可扩大范围到近 7 天，或返回种子库。</p>
            ) : (
              <p>{cat ? `「${cats.find((item) => item.id === cat)?.label ?? cat}」还没有入库的种子` : "没有匹配的种子"}</p>
            )}
            {!discOpen && query.trim() ? (
              <p className="muted small">
                当前搜索「{query.trim()}」没有命中；可以清空搜索，或调整筛选后再试。
              </p>
            ) : null}
            <div className="empty-action">
              {!discOpen && query.trim() ? (
                <button className="primary-btn" onClick={() => { setQuery(""); searchRef.current?.focus(); }}>
                  清空搜索
                </button>
              ) : null}
              {chips.length ? (
                <button className="ghost-btn" onClick={() => applyFilterPatch(clearFiltersPatch())}>
                  清空筛选
                </button>
              ) : null}
            </div>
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
          <span className="feed-count">已加载 {items.length} / 共 {total} 条</span>
          {loadingMore ? <span>正在加载下一页…</span> : null}
          {loadingMore ? (
            <button className="ghost-btn" onClick={cancel}>
              取消
            </button>
          ) : null}
          {moreError && !loadingMore ? (
            <>
              <span className="error">下一页加载失败：{moreError}{feedErrorSuffix(moreErrorKind)}</span>
              <button className="ghost-btn" onClick={() => void loadMore()} disabled={!listReady}>
                重试下一页
              </button>
            </>
          ) : null}
          {reachedEnd ? <span>已经到底了 · 已加载 {items.length} / 共 {total} 条</span> : null}
          {loadMoreAvailable && !moreError ? (
            <button className="ghost-btn" onClick={() => void loadMore()} disabled={!listReady}>
              加载更多
            </button>
          ) : null}
        </div>
      ) : null}

      {versions?.code && versionsEpoch === sourceEpochRef.current ? (
        <VersionsModal
          codeKey={versions.code_key ?? versions.code}
          current={versions.infohash}
          onClose={() => setVersions(null)}
          onDownload={onDownload}
          busy={busy}
          sourceId={versionsSourceId}
          discover={versionsDiscover}
          scope={versionsScope}
          followed={Boolean(versions.code_key && followedCodes?.has(versions.code_key))}
          onToggleFollow={onToggleFollow}
        />
      ) : null}

      {healthOpen ? (
        <SourceHealthPanel
          initialSourceId={healthSourceId}
          coverageFilters={{
            ...feedQueryFrom(
              { ...feedFilters, sort: effectiveSort, q: debounced },
              {
                page: 1,
                limit: pageSize,
                hideBefore: hideBeforeRef.current,
                windowAnchor: discOpen ? discAnchor : feedFilters.days > 0 ? windowAnchor : undefined,
                scopeIsCat: isJavdb,
              },
            ),
            discover: discOpen ? discCat : undefined,
            days: discOpen ? discDays : feedFilters.days,
          }}
          onViewSource={(sid) => {
            setHealthOpen(false);
            applyFilterPatch(sourceCompatibilityPatch(sid, sources, {
              currentSourceId: sourceId,
              currentCat: cat,
              categoryIds: cats.length ? cats.map((item) => item.id) : undefined,
            }));
          }}
          onCoveragePreferred={(value) => applyFilterPatch({ pref: value })}
          onClose={() => {
            setHealthOpen(false);
            if (new URLSearchParams(window.location.search).has("source_health")) {
              const url = new URL(window.location.href);
              url.searchParams.delete("source_health");
              window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
            }
          }}
          onViewDiscover={(sid) => {
            setHealthOpen(false);
            applyFilterPatch(sourceCompatibilityPatch(sid, sources, {
              currentSourceId: sourceId,
              currentCat: cat,
              categoryIds: cats.length ? cats.map((item) => item.id) : undefined,
            }));
            setDiscCat("all");
            setDiscDays(1);
            setDiscAnchor(Math.floor(Date.now() / 1000));
            setDiscOpen(true);
          }}
        />
      ) : null}

      {relationsTarget && relationsEpoch === sourceEpochRef.current ? (
        <SourceRelationsModal
          infohash={relationsTarget.infohash}
          codeLabel={relationsTarget.code || relationsTarget.code_key || undefined}
          title={relationsTarget.title}
          selectedSourceId={pickedSource[relationsTarget.infohash] ?? undefined}
          sources={sources}
          onClose={() => setRelationsTarget(null)}
          onOpenVersions={() => {
            const picked = relationsTarget;
            setRelationsTarget(null);
            openVersions(picked);
          }}
        />
      ) : null}

      {workbench ? (
        <SourceWorkbenchModal
          key={workbench.sourceId}
          sourceId={workbench.sourceId}
          sourceName={workbench.sourceName ?? sources.find((src) => src.id === workbench.sourceId)?.name}
          sourceKind={workbench.sourceKind ?? sources.find((src) => src.id === workbench.sourceId)?.kind}
          initialWorkKey={workbench.workKey}
          onClose={() => setWorkbench(null)}
        />
      ) : null}

      {historyTarget ? (
        <DownloadHistoryModal
          codeKey={historyTarget.codeKey}
          infohash={historyTarget.infohash}
          title={historyTarget.title}
          onClose={() => setHistoryTarget(null)}
        />
      ) : null}

      {oversize
        && oversize.attemptId !== undefined
        && oversizeAttemptRef.current?.id === oversize.attemptId
        && oversizeAttemptRef.current.user === userScope
        && oversize.sourceEpoch === sourceEpochRef.current ? (
        <OversizeConfirm
          data={oversize.data}
          busy={oversize.busy}
          error={oversize.error}
          onCancel={() => {
            closeOversizeAttempt(oversize.attemptId);
          }}
          onConfirm={() => {
            const attempt = oversizeAttemptRef.current;
            if (!attempt || attempt.id !== oversize.attemptId || attempt.cancelled || attempt.submitted) return;
            const retry = oversizeRetry.current;
            if (!retry) return;
            void retry(oversize.data.confirmation_token);
          }}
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
