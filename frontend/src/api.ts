import type {
  JavdbFacets,
  SourcePresets,
  DownloadItem,
  DownloadsResponse,
  DeferredItem,
  DeferredResponse,
  WorkPreviewResponse,
  WorkConfirmResponse,
  CodeVersions,
  CodeLive,
  Rule,
  RuleHit,
  RulePreview,
  FeedResponse,
  Health,
  ProbeResult,
  MaintenanceResult,
  MaintenanceStats,
  MaintenanceOverview,
  SettingsMap,
  Source,
  SourcePreflight,
  SourceCoverageReport,
  SourceHealthSnapshot,
  SourceRoundsResponse,
  SourceRound,
  SourceRetryResponse,
  TorrentDetail,
  CategoryList,
  AuthStatus,
  TranslateInfo,
  DownloadedCodeList,
  IngestSkip,
  DuplicateList,
  RatingList,
  RatingBackfill,
  RatingOne,
  NetStatus,
  NetTest,
  NetRotated,
  NetNodeList,
  NetSweep,
  NetSlot,
  SmartResult,
  ExternalApiCandidate,
  ExternalApiCandidateInput,
  ExternalApiFormalActivateInput,
  ExternalApiFormalResult,
  SmartOperation,
  SmartOperationsResponse,
  SmartVerifyResult,
  FeedScopeResponse,
  WatchListResponse,
  WatchUnreadResponse,
  WatchItemResponse,
  WatchFollowResponse,
  WatchState,
} from "./types";

export class ApiError extends Error {
  status: number;
  /** 机器可读错误码（后端 error responses 的 code 字段）；旧接口可能没有 */
  code?: string;
  /** 解析后的响应体（可能为 null）；仅用于区分后端明确拒绝与代理/网关 4xx */
  body?: unknown;
  constructor(message: string, status: number, code?: string, body?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.body = body;
  }
}

const TOKEN_KEY = "suk.token";

export function getToken(): string {
  try {
    return localStorage.getItem(TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setToken(token: string): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* 隐私模式下 localStorage 会抛，忽略即可 */
  }
}

// 子路径部署时页面会被注入 <base href="/suk/">，这里统一按 baseURI 解析，
// 于是 "/api/feed" 会变成 "/suk/api/feed"，根路径部署则保持 "/api/feed"。
/** 把后端给的相对资源路径（如 covers/xxx.webp）按 <base> 解析成可用地址。 */
export function asset(path: string): string {
  return new URL(path.replace(/^\//, ""), document.baseURI).toString();
}

/**
 * 应用内导航地址：保留子路径部署前缀（<base href="/suk/">）。
 * 例：根路径返回 "/?tab=downloads"，子路径返回 "/suk/?tab=downloads"。
 * 供 window.location.assign 与 <a href> 使用，别再硬编码根绝对路径。
 */
export function appPath(search = ""): string {
  const raw = String(search || "");
  const query = raw.startsWith("?") || raw.startsWith("#") ? raw : raw ? `?${raw}` : "";
  const resolved = new URL(query, document.baseURI);
  return `${resolved.pathname}${resolved.search}${resolved.hash}`;
}

function url(path: string): string {
  return new URL(path.replace(/^\//, ""), document.baseURI).toString();
}

// GET 的 ETag 缓存：后端内容没变时回 304，这里直接把上次解析好的对象还回去，
// 省掉一次 30 KB 的下载和一次 JSON.parse。
const getCache = new Map<string, { etag: string; data: unknown }>();

async function req<T>(path: string, init?: RequestInit, opts?: { timeoutMs?: number }): Promise<T> {
  const token = getToken();
  const isGet = !init?.method || init.method.toUpperCase() === "GET";
  const target = url(path);
  const cached = isGet ? getCache.get(target) : undefined;
  // 超时与取消都走 AbortSignal：调用方给 signal 表示「用户可以取消」，
  // timeoutMs 到点由这里自己中止，并把两种情况翻译成不同 code，
  // 免得界面把「超时」「用户取消」「网络断了」混成一条错误。
  const outer = init?.signal ?? null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let timedOut = false;
  let controller: AbortController | null = null;
  if (opts?.timeoutMs || outer) {
    controller = new AbortController();
    if (outer) {
      if (outer.aborted) controller.abort();
      else outer.addEventListener("abort", () => controller?.abort(), { once: true });
    }
    if (opts?.timeoutMs) {
      timer = setTimeout(() => {
        timedOut = true;
        controller?.abort();
      }, opts.timeoutMs);
    }
  }
  const signal = controller ? controller.signal : undefined;
  try {
    const res = await fetch(target, {
      ...init,
      ...(signal ? { signal } : {}),
      credentials: "same-origin",
      headers: {
        "content-type": "application/json",
        ...(token ? { "x-suk-token": token } : {}),
        ...(cached ? { "if-none-match": cached.etag } : {}),
        ...(init?.headers ?? {}),
      },
    });
    if (res.status === 304 && cached) return cached.data as T;
    const text = await res.text();
    let data: unknown = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = text;
    }
    if (!res.ok) {
      const body = data as { detail?: string; error?: string; code?: string } | null;
      const detail =
        body?.detail ??
        body?.error ??
        (typeof data === "string" ? data : `HTTP ${res.status}`);
      throw new ApiError(detail, res.status, body?.code, data);
    }
    const etag = res.headers.get("etag");
    if (isGet && etag) getCache.set(target, { etag, data });
    return data as T;
  } catch (err) {
    if (timedOut) {
      throw new ApiError(`请求超时（超过 ${Math.round((opts?.timeoutMs ?? 0) / 1000)} 秒）`, 0, "timeout");
    }
    if (outer?.aborted) throw new ApiError("已取消本次请求", 0, "cancelled");
    throw err;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

export type FeedQuery = {
  page: number;
  limit: number;
  q: string;
  sort: string;
  min_seeders: number;
  min_size?: number;
  max_size?: number;
  code?: string;
  maker?: string;
  max_rating?: number;
  days?: number;
  tag?: string;
  cover: string;
  source_id?: number;
  category?: string;
  filter?: string;
  lang?: string;
  include_downloaded?: boolean;
  history?: "no_history" | "same_code_new" | "in_qb" | "current" | "other" | "unknown" | "not_current";
  /** v2026-12-23r: 隐藏精确已发送 / 隐藏有同番号历史（互斥，默认都不传） */
  hide_exact_downloaded?: boolean;
  hide_code_history?: boolean;
  all_versions?: boolean;
  min_year?: number;
  /** 只要 JavDB 评分 ≥ 这个值（0/缺省 = 不限） */
  scope?: string;
  min_rating?: number;
  /** 只看还没抓到评分（或明确无分）的番号 */
  unrated?: boolean;
  /** 游标翻页：无限滚动用它替代 page/offset，抓取插入新条目也不会重复 */
  cursor?: string;
  /** 打开这一页的时间：只隐藏这之前下载过的番号，刚点的下载本次继续显示 */
  hide_before?: number;
  hide_viewed?: boolean;
  /** preferred = 1–10 GiB 硬规则内；excluded = 未入选；缺省/空 = 全部 */
  preferred?: string;
  /** 时间窗口锚点：同一视图的翻页与智能发送范围用同一个 cutoff */
  window_anchor?: number;
  /** 新发现视图分类：all/new_work/new_version/new_relation/downloaded_new */
  discover?: string;
  /** 只看当前登录用户关注的作品 */
  watch?: boolean;
  /** 来源作品属性过滤，token = role:property_id；仅稳定 Property ID */
  work_prop?: string;
  work_prop_mode?: "all" | "any";
};

export function feedParams(query: FeedQuery): URLSearchParams {

    const params = new URLSearchParams();
    params.set("page", String(query.page));
    params.set("limit", String(query.limit));
    if (query.q) params.set("q", query.q);
    if (query.sort) params.set("sort", query.sort);
    if (query.min_seeders) params.set("min_seeders", String(query.min_seeders));
    if (query.min_size) params.set("min_size", String(query.min_size));
    if (query.max_size) params.set("max_size", String(query.max_size));
    if (query.code) params.set("code", query.code);
    if (query.maker) params.set("maker", query.maker);
    if (query.max_rating) params.set("max_rating", String(query.max_rating));
    if (query.days) params.set("days", String(query.days));
    if (query.tag) params.set("tag", query.tag);
    if (query.include_downloaded) params.set("include_downloaded", "1");
    if (query.history) params.set("history", query.history);
    if (query.hide_exact_downloaded) params.set("hide_exact_downloaded", "1");
    if (query.hide_code_history) params.set("hide_code_history", "1");
    if (query.all_versions) params.set("all_versions", "1");
    if (query.min_year) params.set("min_year", String(query.min_year));
    if (query.min_rating) params.set("min_rating", String(query.min_rating));
    if (query.unrated) params.set("unrated", "1");
    if (query.cursor) params.set("cursor", query.cursor);
    if (query.hide_before) params.set("hide_before", String(query.hide_before));
    if (query.hide_viewed) params.set("hide_viewed", "1");
    if (query.preferred) params.set("preferred", query.preferred);
    if (query.window_anchor) params.set("window_anchor", String(query.window_anchor));
    if (query.discover) params.set("discover", query.discover);
    if (query.watch) params.set("watch", "1");
    if (query.work_prop) params.set("work_prop", query.work_prop);
    if (query.work_prop_mode) params.set("work_prop_mode", query.work_prop_mode);
    if (query.cover && query.cover !== "any") params.set("cover", query.cover);
    if (query.source_id) params.set("source_id", String(query.source_id));
    if (query.category) params.set("category", query.category);
    if (query.scope) params.set("scope", query.scope);
    if (query.filter && query.filter !== "0") params.set("filter", query.filter);

    return params;
}

export const api = {
  translateStatus: () => req<TranslateInfo>("/api/translate"),
  translateRun: () =>
    req<{ ok: boolean; queued: number; total?: number; status?: Record<string, number>; overview?: Record<string, unknown>; error?: string }>(
      "/api/translate/run",
      { method: "POST", body: "{}" },
    ),
  translateTest: () =>
    req<{ ok: boolean; source: string; result?: string; ms?: number; provider?: string; error?: string }>(
      "/api/translate/test",
      { method: "POST", body: "{}" },
    ),
  translateOne: (infohash: string, sourceId?: number) =>
    req<{ ok: boolean; items?: { source_id: number; status: string; title_zh?: string; error?: string }[]; ok_count?: number; failed_count?: number; not_needed_count?: number; skipped_count?: number; error?: string }>(
      `/api/torrents/${infohash}/translate${sourceId ? `?source_id=${sourceId}` : ""}`,
      { method: "POST", body: "{}" },
    ),
  javdbFacets: (sourceId = 0) =>
    req<JavdbFacets>(`/api/javdb/facets${sourceId ? `?source_id=${sourceId}` : ""}`),
  javdbStatus: () => req<import("./types").JavdbStatus>("/api/javdb"),
  javdbLogin: (username: string, password: string) =>
    req<{ ok: boolean; sources_updated: number; attempts: number }>("/api/javdb/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  javdbCheck: () =>
    req<{ ok: boolean; boxes: number; error?: string }>("/api/javdb/check", {
      method: "POST",
      body: JSON.stringify({}),
    }),
  javdbClear: () => req<{ ok: boolean }>("/api/javdb", { method: "DELETE" }),
  feed(query: FeedQuery, opts: { signal?: AbortSignal; timeoutMs?: number } = {}) {
    return req<FeedResponse>(
      `/api/feed?${feedParams(query).toString()}`,
      opts.signal ? { signal: opts.signal } : undefined,
      opts.timeoutMs ? { timeoutMs: opts.timeoutMs } : undefined,
    );
  },
  feedScope(query: FeedQuery, opts: { mode: "work" | "exact"; code_key?: string; infohash?: string }) {
    const params = feedParams(query);
    params.set("mode", opts.mode);
    if (opts.code_key) params.set("code_key", opts.code_key);
    if (opts.infohash) params.set("infohash", opts.infohash);
    return req<FeedScopeResponse>(`/api/feed/scope?${params.toString()}`);
  },
  smartDownload(body: {
    request_id: string;
    mode: "work" | "exact";
    code_key?: string;
    infohash?: string;
    source_id?: number;
    scope_token: string;
    /** v2026-12-23r: 仅用于 >10 GiB 二次确认；不接受 allow_oversize 之类的布尔捷径 */
    confirmation_token?: string;
  }) {
    return req<SmartResult>("/api/downloads/smart", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },
  smartOperations(params: { limit?: number; offset?: number; status?: string; code_key?: string; request_ids?: string } = {}) {
    const q = new URLSearchParams();
    if (params.limit !== undefined) q.set("limit", String(params.limit));
    if (params.offset) q.set("offset", String(params.offset));
    if (params.status) q.set("status", params.status);
    if (params.code_key) q.set("code_key", params.code_key);
    if (params.request_ids) q.set("request_ids", params.request_ids);
    const suffix = q.toString();
    return req<SmartOperationsResponse>(`/api/downloads/smart/operations${suffix ? `?${suffix}` : ""}`);
  },
  smartOperation(requestId: string) {
    return req<SmartOperation>(`/api/downloads/smart/operations/${encodeURIComponent(requestId)}`);
  },
  verifySmartOperation(requestId: string) {
    return req<SmartVerifyResult>(`/api/downloads/smart/operations/${encodeURIComponent(requestId)}/verify`, {
      method: "POST",
      body: "{}",
    });
  },
  categories() {
    return req<CategoryList>("/api/categories");
  },
  fetchCategory(category: string, filter: string, query = "") {
    return req<{ ok: boolean; created: boolean; source_id: number; items: number; new: number }>(
      "/api/categories/fetch",
      { method: "POST", body: JSON.stringify({ category, filter, query }) },
    );
  },
  rssUrl(c: string, f: string, q = "") {
    const params = new URLSearchParams({ c, f });
    if (q.trim()) params.set("q", q.trim());
    return req<{ url: string }>(`/api/categories/rss?${params.toString()}`);
  },
  duplicates(limit = 20, q = "") {
    const params = new URLSearchParams({ limit: String(limit) });
    if (q.trim()) params.set("q", q.trim());
    return req<DuplicateList>(`/api/duplicates/codes?${params.toString()}`);
  },
  ratings(limit = 20) {
    return req<RatingList>(`/api/ratings?limit=${limit}`);
  },
  backfillRatings(limit?: number) {
    return req<RatingBackfill>("/api/ratings/backfill", {
      method: "POST",
      body: JSON.stringify(limit ? { limit } : {}),
    });
  },
  fetchRating(codeKey: string, url?: string) {
    const q = url ? `?url=${encodeURIComponent(url)}` : "";
    return req<RatingOne>(`/api/ratings/${encodeURIComponent(codeKey)}${q}`, {
      method: "POST",
      body: "{}",
    });
  },
  forgetRating(codeKey: string) {
    return req<{ ok: boolean }>(`/api/ratings/${encodeURIComponent(codeKey)}`, { method: "DELETE" });
  },
  netStatus() {
    return req<NetStatus>("/api/net/status");
  },
  saveNetSubscription(url: string, enabled?: boolean) {
    return req<NetStatus & { ok: boolean; restarted: boolean }>("/api/net/subscription", {
      method: "POST",
      body: JSON.stringify(enabled === undefined ? { url } : { url, enabled }),
    });
  },
  testNet(slots: string[] = []) {
    return req<NetTest>("/api/net/test", { method: "POST", body: JSON.stringify({ slots }) });
  },
  rotateNet(slots: string[] = []) {
    return req<NetRotated>("/api/net/rotate", { method: "POST", body: JSON.stringify({ slots }) });
  },
  resetNet() {
    return req<{ ok: boolean; cleared: number } & { slots: unknown[] }>("/api/net/reset", {
      method: "POST",
      body: "{}",
    });
  },
  restartNet() {
    return req<NetStatus & { ok: boolean }>("/api/net/restart", { method: "POST", body: "{}" });
  },
  netNodes(only = "", limit = 200) {
    return req<NetNodeList>(`/api/net/nodes?limit=${limit}${only ? `&only=${only}` : ""}`);
  },
  sweepNet(limit?: number) {
    return req<NetSweep & { slots: NetSlot[] }>("/api/net/sweep", {
      method: "POST",
      body: JSON.stringify(limit ? { limit } : {}),
    });
  },
  blockNodes(nodes: string[]) {
    return req<{ ok: boolean; blocked: number }>("/api/net/nodes/block", {
      method: "POST",
      body: JSON.stringify({ nodes }),
    });
  },
  pruneNet() {
    return req<{ ok: boolean; removed: number; kept?: number; before?: number; reason?: string }>(
      "/api/net/prune",
      { method: "POST" },
    );
  },
  unblockNodes(nodes: string[] = []) {
    return req<{ ok: boolean; unblocked: number }>("/api/net/nodes/unblock", {
      method: "POST",
      body: JSON.stringify({ nodes }),
    });
  },
  codeVersions(
    codeKey: string,
    sourceId?: number,
    discover?: { category: string; days: number; anchor: number },
    scope?: Record<string, string | number | boolean | undefined | null>,
  ) {
    const params = new URLSearchParams();
    if (sourceId) params.set("source_id", String(sourceId));
    if (discover) {
      params.set("discover", discover.category);
      params.set("days", String(discover.days));
      params.set("window_anchor", String(discover.anchor));
    }
    if (scope) {
      for (const [k, v] of Object.entries(scope)) {
        if (v === undefined || v === null || v === "" || v === false) continue;
        params.set(k, String(v));
      }
    }
    const q = params.toString();
    return req<CodeVersions>(`/api/codes/${encodeURIComponent(codeKey)}${q ? `?${q}` : ""}`);
  },
  codeLive(codeKey: string, refresh = false, sourceId?: number) {
    const params = new URLSearchParams();
    if (refresh) params.set("refresh", "1");
    if (sourceId) params.set("source_id", String(sourceId));
    const q = params.toString();
    return req<CodeLive>(`/api/codes/${encodeURIComponent(codeKey)}/live${q ? `?${q}` : ""}`);
  },
  retryCovers() {
    return req<{ ok: boolean; requeued: number }>("/api/covers/retry", { method: "POST" });
  },

  buildGallery(infohash: string, refresh = false, sourceId?: number) {
    const params = new URLSearchParams();
    if (refresh) params.set("refresh", "true");
    if (sourceId && sourceId > 0) params.set("source_id", String(sourceId));
    const q = params.toString();
    return req<{ ok: boolean; status: string }>(
      `/api/torrents/${infohash}/gallery${q ? `?${q}` : ""}`,
      { method: "POST" },
    );
  },
  torrent(infohash: string, refresh = false, sourceId?: number) {
    const params = new URLSearchParams();
    if (refresh) params.set("refresh", "true");
    if (sourceId && sourceId > 0) params.set("source_id", String(sourceId));
    const q = params.toString();
    return req<TorrentDetail>(`/api/torrents/${infohash}${q ? `?${q}` : ""}`);
  },
  markViewed: (infohash: string) =>
    req<{ ok: boolean }>(`/api/torrents/${infohash}/viewed`, { method: "POST", body: "{}" }),
  readUpTo(hashes: string[], purgeCovers = true) {
    return req<{ ok: boolean; viewed: number; purged: number; freed_bytes: number }>(
      "/api/feed/read-upto",
      { method: "POST", body: JSON.stringify({ hashes, purge_covers: purgeCovers }) },
    );
  },
  rules() {
    return req<{ items: Rule[]; hits: RuleHit[] }>("/api/rules");
  },
  createRule(body: Partial<Rule>) {
    return req<{ ok: boolean; rule: Rule }>("/api/rules", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },
  updateRule(id: number, body: Partial<Rule>) {
    return req<{ ok: boolean; rule: Rule }>(`/api/rules/${id}`, {
      method: "PUT",
      body: JSON.stringify(body),
    });
  },
  deleteRule(id: number) {
    return req<{ ok: boolean }>(`/api/rules/${id}`, { method: "DELETE" });
  },
  previewRule(body: Partial<Rule>) {
    return req<RulePreview>("/api/rules/preview", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },
  scanRules(limit = 30, ruleId?: number) {
    return req<{ ok: boolean; scanned: number; results: { infohash: string; rule: string; action: string }[] }>(
      "/api/rules/scan",
      { method: "POST", body: JSON.stringify({ limit, rule_id: ruleId ?? null }) },
    );
  },
  refresh() {
    return req<{ ok: boolean; new: number; skipped?: number; results: unknown[] }>("/api/refresh", {
      method: "POST",
    });
  },
  deferred(params: {
    status?: string;
    limit?: number;
    offset?: number;
    q?: string;
    sort?: string;
  } = {}) {
    const query = new URLSearchParams();
    if (params.status !== undefined) query.set("status", params.status);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    if (params.q) query.set("q", params.q);
    if (params.sort) query.set("sort", params.sort);
    const suffix = query.toString();
    return req<DeferredResponse>(`/api/deferred${suffix ? `?${suffix}` : ""}`);
  },
  workPreview(codes: string[]) {
    return req<WorkPreviewResponse>("/api/deferred/work/preview", {
      method: "POST",
      body: JSON.stringify({ codes }),
    });
  },
  workConfirm(items: { code: string; preview_token: string }[]) {
    return req<WorkConfirmResponse>("/api/deferred/work/confirm", {
      method: "POST",
      body: JSON.stringify({ items }),
    });
  },
  archiveDeferred(infohashes: string[], reason = "manual_archive") {
    return req<{ ok: boolean; items?: { infohash: string; ok: boolean; error?: string }[]; ok_count?: number; failed_count?: number; error?: string }>(
      "/api/deferred/archive",
      { method: "POST", body: JSON.stringify({ infohashes, reason }) },
    );
  },
  restoreDeferred(infohashes: string[]) {
    return req<{ ok: boolean; items?: { infohash: string; ok: boolean; error?: string }[]; ok_count?: number; failed_count?: number; error?: string }>(
      "/api/deferred/restore",
      { method: "POST", body: JSON.stringify({ infohashes }) },
    );
  },
  reconcileDeferred() {
    return req<{ ok: boolean; checked?: number; confirmed?: number; archived?: number; error?: string }>(
      "/api/deferred/reconcile",
      { method: "POST", body: "{}" },
    );
  },
  cancelDeferred(infohash: string) {
    return req<{ ok: boolean; already?: boolean }>(`/api/deferred/${infohash}`, { method: "DELETE" });
  },
  retryDeferred(
    infohash: string,
    action: "retry" | "requeue" = "retry",
    opts: { source_id?: number; evidence_rev?: string } = {},
  ) {
    return req<{ ok: boolean; started?: boolean; action?: string; item?: DeferredItem }>(
      `/api/deferred/${infohash}/retry`,
      {
        method: "POST",
        body: JSON.stringify({
          action,
          source_id: opts.source_id,
          evidence_rev: opts.evidence_rev,
        }),
      },
    );
  },
  waitDeferred(infohash: string, opts: { source_id?: number; evidence_rev?: string } = {}) {
    return req<{ ok: boolean; started?: boolean; action?: string; item?: DeferredItem }>(
      "/api/deferred/wait",
      {
        method: "POST",
        body: JSON.stringify({ infohash, source_id: opts.source_id, evidence_rev: opts.evidence_rev }),
      },
    );
  },
  download(infohash: string, opts: { source_id?: number; evidence_rev?: string; confirmation_token?: string } = {}) {
    return req<import("./types").DownloadResult>("/api/downloads", {
      method: "POST",
      body: JSON.stringify({
        infohash,
        source_id: opts.source_id,
        evidence_rev: opts.evidence_rev,
        confirmation_token: opts.confirmation_token,
      }),
    });
  },
  downloadHistory(params: { code_key?: string; infohash?: string; limit?: number } = {}) {
    const q = new URLSearchParams();
    if (params.code_key) q.set("code_key", params.code_key);
    if (params.infohash) q.set("infohash", params.infohash);
    if (params.limit) q.set("limit", String(params.limit));
    return req<import("./types").DownloadHistoryResponse>(`/api/downloads/history${q.toString() ? `?${q}` : ""}`);
  },
  torrentRelations(infohash: string, sourceId?: number, limit = 50, offset = 0) {
    const q = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (sourceId) q.set("source_id", String(sourceId));
    return req<import("./types").SourceRelationsResponse>(
      `/api/torrents/${encodeURIComponent(infohash)}/relations?${q.toString()}`,
    );
  },
  downloads() {
    return req<DownloadsResponse>("/api/downloads");
  },
  downloadedCodes(query = "", page = 1, limit = 50) {
    const params = new URLSearchParams({ page: String(page), limit: String(limit) });
    if (query) params.set("q", query);
    return req<DownloadedCodeList>(`/api/downloaded-codes?${params.toString()}`);
  },
  addDownloadedCode(code: string, note = "") {
    return req<{ ok: boolean; code: string; code_key: string }>("/api/downloaded-codes", {
      method: "POST",
      body: JSON.stringify({ code, note }),
    });
  },
  removeDownloadedCode(key: string) {
    return req<{ ok: boolean }>(`/api/downloaded-codes/${encodeURIComponent(key)}`, {
      method: "DELETE",
    });
  },
  unblockAllCodes() {
    return req<{ ok: boolean; unblocked: number }>("/api/downloaded-codes/unblock-all", {
      method: "POST",
      body: "{}",
    });
  },
  downloadedSkips(limit = 20) {
    return req<{ items: IngestSkip[] }>(`/api/downloaded-codes/skips?limit=${limit}`);
  },
  settings() {
    return req<{ settings: SettingsMap; editable: string[] }>("/api/settings");
  },
  // 首屏合并请求：auth + health + settings 一次拿回（原来三个往返）
  bootstrap() {
    return req<{ auth: AuthStatus; health: Health; settings: SettingsMap }>("/api/bootstrap");
  },
  // 种子库页面挂载时只要这一份：源列表 + 推荐源 + 分类/档位
  bootstrapMeta(opts: { timeoutMs?: number } = {}) {
    return req<{
      sources: { items: Source[]; count: number };
      presets: SourcePresets;
      categories: CategoryList;
    }>(
      "/api/bootstrap/meta",
      undefined,
      opts.timeoutMs ? { timeoutMs: opts.timeoutMs } : undefined,
    );
  },
  saveSettings(patch: SettingsMap) {
    return req<{ ok: boolean; settings: SettingsMap }>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(patch),
    });
  },
  testQbit(payload: { url?: string; username?: string; password?: string }) {
    return req<ProbeResult>("/api/settings/test-qbit", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  sources() {
    return req<{ items: Source[]; count: number }>("/api/sources");
  },
  preflightSource(payload: { id?: number; url?: string; kind?: string; params?: Record<string, unknown> }) {
    return req<SourcePreflight>("/api/sources/preflight", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  sourcePresets() {
    return req<SourcePresets>("/api/sources/presets");
  },
  addPreset(key: string) {
    return req<{ source: Source; created: boolean }>(`/api/sources/presets/${encodeURIComponent(key)}`, {
      method: "POST",
    });
  },
  createSource(payload: Partial<Source>) {
    return req<{ source: Source }>("/api/sources", { method: "POST", body: JSON.stringify(payload) });
  },
  updateSource(id: number, payload: Partial<Source>) {
    return req<{ source: Source }>(`/api/sources/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },
  deleteSource(id: number) {
    return req<{ ok: boolean }>(`/api/sources/${id}`, { method: "DELETE" });
  },
  testSource(id: number) {
    return req<SourcePreflight>(`/api/sources/${id}/test`, { method: "POST" });
  },
  sourceHealth(signal?: AbortSignal, refresh = false) {
    return req<SourceHealthSnapshot>(
      `/api/sources/health${refresh ? "?refresh=1" : ""}`,
      signal ? { signal } : undefined,
    );
  },
  sourceWorks(
    sourceId: number,
    params: {
      q?: string;
      role?: string;
      property_id?: string;
      metadata_only?: boolean;
      status?: string;
      limit?: number;
      offset?: number;
    } = {},
    opts: { signal?: AbortSignal; timeoutMs?: number } = {},
  ) {
    const qs = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === "") continue;
      qs.set(key, String(value));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<import("./types").SourceWorksResponse>(
      `/api/sources/${sourceId}/works${suffix}`,
      opts.signal ? { signal: opts.signal } : undefined,
      opts.timeoutMs ? { timeoutMs: opts.timeoutMs } : undefined,
    );
  },
  sourceWork(
    sourceId: number,
    workKey: string,
    opts: { signal?: AbortSignal; timeoutMs?: number } = {},
  ) {
    return req<import("./types").SourceWorkDetailResponse>(
      `/api/sources/${sourceId}/works/${encodeURIComponent(workKey)}`,
      opts.signal ? { signal: opts.signal } : undefined,
      opts.timeoutMs ? { timeoutMs: opts.timeoutMs } : undefined,
    );
  },
  sourceCoverage(
    sourceId: number,
    filters: Record<string, string | number | boolean | undefined> = {},
    opts: { signal?: AbortSignal; timeoutMs?: number } = {},
  ) {
    const qs = new URLSearchParams();
    for (const [key, value] of Object.entries(filters)) {
      if (value === undefined || value === "") continue;
      qs.set(key, String(value));
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return req<SourceCoverageReport>(
      `/api/sources/${sourceId}/coverage${suffix}`,
      opts.signal ? { signal: opts.signal } : undefined,
      opts.timeoutMs ? { timeoutMs: opts.timeoutMs } : undefined,
    );
  },
  sourceRounds(sourceId: number, limit = 10, offset = 0, signal?: AbortSignal) {
    return req<SourceRoundsResponse>(
      `/api/sources/health/rounds?source_id=${sourceId}&limit=${limit}&offset=${offset}`,
      signal ? { signal } : undefined,
    );
  },
  sourceRound(roundId: number, sourceId: number, signal?: AbortSignal) {
    return req<SourceRound & { source_id: number }>(
      `/api/sources/health/rounds/${roundId}?source_id=${sourceId}`,
      signal ? { signal } : undefined,
    );
  },
  retrySource(id: number) {
    return req<SourceRetryResponse>(`/api/sources/${id}/retry`, {
      method: "POST",
      body: JSON.stringify({}),
    });
  },
  externalApiCandidate(opts: { signal?: AbortSignal; timeoutMs?: number } = {}) {
    return req<ExternalApiCandidate>(
      "/api/external-api/candidate",
      opts.signal ? { signal: opts.signal } : undefined,
      opts.timeoutMs ? { timeoutMs: opts.timeoutMs } : undefined,
    );
  },
  saveExternalApiCandidate(payload: ExternalApiCandidateInput) {
    return req<ExternalApiCandidate>("/api/external-api/candidate", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },
  clearExternalApiCredential(confirm: boolean) {
    return req<ExternalApiCandidate>("/api/external-api/candidate/credential", {
      method: "DELETE",
      body: JSON.stringify({ confirm }),
    });
  },
  clearExternalApiCandidate(confirm: boolean) {
    return req<ExternalApiCandidate>("/api/external-api/candidate", {
      method: "DELETE",
      body: JSON.stringify({ confirm }),
    });
  },
  checkExternalApiCandidate() {
    return req<ExternalApiCandidate>("/api/external-api/candidate/check", {
      method: "POST",
      body: "{}",
    });
  },
  activateExternalApiFormal(payload: ExternalApiFormalActivateInput) {
    return req<ExternalApiFormalResult>("/api/external-api/formal/activate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  checkExternalApiFormal(id: number) {
    return req<ExternalApiFormalResult>(`/api/external-api/formal/${id}/check`, {
      method: "POST",
      body: "{}",
    });
  },
  setExternalApiFormalEnabled(id: number, enabled: boolean) {
    return req<ExternalApiFormalResult>(`/api/external-api/formal/${id}/enable`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    });
  },
  revokeExternalApiFormal(id: number, confirm: boolean) {
    return req<ExternalApiFormalResult>(`/api/external-api/formal/${id}/revoke`, {
      method: "POST",
      body: JSON.stringify({ confirm }),
    });
  },
  maintenance() {
    return req<MaintenanceStats>("/api/maintenance");
  },
  maintenanceOverview(refresh = false) {
    return req<MaintenanceOverview>(
      `/api/maintenance/overview${refresh ? "?refresh=1" : ""}`,
    );
  },
  runMaintenance(body: { retain_days?: number; vacuum?: boolean; dry_run?: boolean }) {
    return req<MaintenanceResult>("/api/maintenance/run", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },
  notifyState() {
    return req<{
      enabled: boolean;
      on_new: boolean;
      on_done: boolean;
      channels: Record<string, boolean>;
      ready: boolean;
      status: { last_check: number | null; completed: number; error: string | null };
      recent: { kind: string; ref: string; channel: string; ok: number; detail: string; created_at: number }[];
    }>("/api/notify");
  },
  reconcileDownloads() {
    return req<{ ok: boolean; error?: string; in_qbit?: number; checked?: number; restored?: number; removed?: number; restored_keys?: number }>(
      "/api/downloads/reconcile",
      { method: "POST" },
    );
  },
  testNotify() {
    return req<{
      ok: boolean;
      skipped?: string;
      error?: string;
      channels?: Record<string, { ok: boolean; detail: string }>;
    }>("/api/settings/test-notify", { method: "POST" });
  },
  testFeed(url: string) {
    return req<{ ok: boolean; count?: number; sample?: string[]; error?: string }>(
      "/api/settings/test-feed",
      { method: "POST", body: JSON.stringify({ url }) },
    );
  },
  health() {
    return req<Health>("/api/health");
  },
  authStatus() {
    return req<AuthStatus>("/api/auth");
  },
  login(username: string, password: string) {
    return req<{ ok: boolean; username: string; setup_required: boolean }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
  },
  firstRunSetup(username: string, newPassword: string) {
    return req<{ ok: boolean; username: string; setup_required: boolean }>("/api/auth/setup", {
      method: "POST",
      body: JSON.stringify({ username, new_password: newPassword }),
    });
  },
  logout() {
    return req<null>("/api/auth/logout", { method: "POST" });
  },
  changePassword(current: string, next: string, username?: string) {
    return req<{ ok: boolean; username: string; relogin: boolean }>("/api/auth/password", {
      method: "POST",
      body: JSON.stringify({
        current_password: current,
        new_password: next,
        username: username ?? null,
      }),
    });
  },
  watchlist(params: { tab?: string; q?: string; sort?: string; limit?: number; offset?: number } = {}) {
    const sp = new URLSearchParams();
    if (params.tab) sp.set("tab", params.tab);
    if (params.q) sp.set("q", params.q);
    if (params.sort) sp.set("sort", params.sort);
    if (params.limit != null) sp.set("limit", String(params.limit));
    if (params.offset != null) sp.set("offset", String(params.offset));
    const qs = sp.toString();
    return req<WatchListResponse>(`/api/watchlist${qs ? `?${qs}` : ""}`);
  },
  watchUnread() {
    return req<WatchUnreadResponse>("/api/watchlist/unread");
  },
  watchCodes() {
    return req<{ ok: boolean; codes: string[] }>("/api/watchlist/codes");
  },
  watchItem(codeKey: string) {
    return req<WatchItemResponse>(`/api/watchlist/${encodeURIComponent(codeKey)}`);
  },
  watchFollow(codeKey: string) {
    return req<WatchFollowResponse>(`/api/watchlist/${encodeURIComponent(codeKey)}`, { method: "PUT" });
  },
  watchUnfollow(codeKey: string) {
    return req<WatchFollowResponse>(`/api/watchlist/${encodeURIComponent(codeKey)}`, { method: "DELETE" });
  },
  watchMarkRead(codeKey: string, keys: { key: string; at: number }[]) {
    return req<{ ok: boolean; code_key: string; state: WatchState; previous: { read_through: number; read_keys: string[]; revision?: number }; undo_token: string; marked: number; unread: number }>(
      "/api/watchlist/read",
      { method: "POST", body: JSON.stringify({ code_key: codeKey, keys }) },
    );
  },
  watchUndoRead(codeKey: string, undoToken: string) {
    return req<{ ok: boolean; code_key: string; state: { read_through: number; read_keys: string[] } }>(
      "/api/watchlist/read/undo",
      { method: "POST", body: JSON.stringify({ code_key: codeKey, undo_token: undoToken }) },
    );
  },
  downloadItem: (items: DownloadItem[], infohash: string) =>
    items.find((item) => item.infohash === infohash),
};

/** 导出 CSV：走原生 fetch，因为 req() 只会解析 JSON。 */
export async function downloadCodesCsv(): Promise<void> {
  const token = getToken();
  const res = await fetch(url("/api/downloaded-codes/export"), {
    credentials: "same-origin",
    headers: token ? { "x-suk-token": token } : {},
  });
  if (!res.ok) throw new Error(`导出失败（${res.status}）`);
  const blob = await res.blob();
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "downloaded-codes.csv";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(link.href);
}