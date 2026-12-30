// 订阅源管理：我的来源优先，单条展开编辑，独立添加向导与只读预检。
import { useEffect, useRef, useState } from "react";
import { api, appPath } from "../../api";
import { dateTime, relative } from "../../format";
import { javbusRoundShare } from "../../javbusRoundShare";
import type {
  CategoryList,
  Source,
  SourceHealthItem,
  SourceKind,
  SourcePreflight,
  SourcePreset,
} from "../../types";
import { Modal } from "../../ui";
import { ExternalApiCandidatePanel } from "../../components/ExternalApiCandidate";
import type { ToastFn } from "../types";

/** 从订阅源地址里解析站点分类 / 过滤 / 关键词；非 sukebei 地址返回 null。 */
function parseSourceUrl(url: string): { cat: string; filter: string; q: string } | null {
  try {
    const parsed = new URL(url);
    if (!parsed.hostname.endsWith("sukebei.nyaa.si")) return null;
    return {
      cat: parsed.searchParams.get("c") ?? "",
      filter: parsed.searchParams.get("f") ?? "",
      q: parsed.searchParams.get("q") ?? "",
    };
  } catch {
    return null;
  }
}

const KIND_LABEL: Record<SourceKind, string> = {
  nyaa: "Sukebei",
  knaben: "Knaben 聚合",
  apibay: "The Pirate Bay",
  javdb: "JavDB 番号站",
  javbus: "JavBus API 正式源",
  rss: "通用 RSS / Atom / Torznab",
};

type Draft = {
  name: string;
  url: string;
  category: string;
  keyword: string;
  scope: string;
  freshOnly: boolean;
  cookie: string;
  path: string;
  translate: string;
};

const draftCache: {
  drafts: Record<number, Draft>;
  activeId: number | null;
  filter: string;
} = { drafts: {}, activeId: null, filter: "all" };

function draftFrom(source: Source): Draft {
  return {
    name: source.name,
    url: source.url,
    category: source.default_category ?? "",
    keyword: String((source.params as { query?: string } | undefined)?.query ?? ""),
    scope: String((source.params as { scope?: string } | undefined)?.scope ?? "censored"),
    freshOnly: Boolean((source.params as { fresh_only?: boolean } | undefined)?.fresh_only),
    cookie: "",
    translate: String((source.params as { title_language?: string } | undefined)?.title_language ?? "original"),
    path: String((source.params as { path?: string } | undefined)?.path ?? ""),
  };
}

function PreflightView({ result }: { result: SourcePreflight }) {
  const labels: Record<string, string> = {
    readable: "可读订阅",
    partial: "可读，部分字段冲突",
    metadata_only: "仅文章元数据",
    empty: "真实空源",
    format_error: "格式错误",
    rejected: "地址被拒绝",
    access_restricted: "访问受限",
    rate_limited: "被限流，稍后再试",
    failed: "读取失败",
    unsupported: "该类型不支持只读预检",
  };
  const c = result.counts ?? {};
  return (
    <div className={"preflight-card " + (result.ok ? "ok" : "bad")} role="status">
      <div className="preflight-head">
        <strong>{labels[result.status] ?? result.status}</strong>
        {result.root || result.version ? (
          <span className="muted small">
            {result.root ?? ""}{result.version ? ` v${result.version}` : ""}{result.encoding ? ` · ${result.encoding}` : ""}
          </span>
        ) : null}
      </div>
      {result.error ? <p className="error small">{result.error}</p> : null}
      {result.message ? <p className="muted small">{result.message}</p> : null}
      {result.counts ? (
        <div className="preflight-counts">
          <span>条目 {c.entries ?? 0}</span>
          <span>可解析 {c.parsed_items ?? 0}</span>
          <span>合法 hash {c.valid_hash ?? 0}</span>
          <span>合法磁力 {c.legal_magnet ?? 0}</span>
          <span>可信体积 {c.trusted_size ?? 0}</span>
          <span>番号 {c.code ?? 0}</span>
          <span>可信发布时间 {c.publish_time_trusted ?? 0}</span>
          {result.truncated ? <span>已截断</span> : null}
        </div>
      ) : null}
      {result.missing_fields && Object.values(result.missing_fields).some((v) => v > 0) ? (
        <p className="muted small">缺少字段：{Object.entries(result.missing_fields).filter(([, v]) => v > 0).map(([k, v]) => `${k}×${v}`).join("、")}</p>
      ) : null}
      {result.conflicts && Object.values(result.conflicts).some((v) => v > 0) ? (
        <p className="muted small">冲突：{Object.entries(result.conflicts).filter(([, v]) => v > 0).map(([k, v]) => `${k}×${v}`).join("、")}</p>
      ) : null}
      <p className="muted small">只读预检：不写库、不触发后台抓取、不访问 qBittorrent；不显示真实标题。</p>
    </div>
  );
}

export function SourcesPanel({
  toast,
  interval,
  delay,
  maxItems,
  workers,
  javdbInterval,
  onInterval,
  onDelay,
  onMaxItems,
  onWorkers,
  onJavdbInterval,
  javdbMinYear,
  onJavdbMinYear,
}: {
  toast: ToastFn;
  interval: number;
  delay: number;
  maxItems: number;
  workers: number;
  javdbInterval: number;
  onInterval: (value: number) => void;
  onDelay: (value: number) => void;
  onMaxItems: (value: number) => void;
  onWorkers: (value: number) => void;
  onJavdbInterval: (value: number) => void;
  javdbMinYear: number;
  onJavdbMinYear: (value: number) => void;
}) {
  const [items, setItems] = useState<Source[]>([]);
  const [drafts, setDrafts] = useState<Record<number, Draft>>(() => ({ ...draftCache.drafts }));
  const [health, setHealth] = useState<Record<number, SourceHealthItem>>({});
  const [healthFresh, setHealthFresh] = useState(false);
  const loadRequest = useRef(0);
  const [busy, setBusy] = useState<number | null>(null);
  const [activeId, setActiveId] = useState<number | null>(draftCache.activeId);
  const [filter, setFilter] = useState(draftCache.filter);
  const [tests, setTests] = useState<Record<number, SourcePreflight>>({});
  const [wizard, setWizard] = useState(false);
  const [cats, setCats] = useState<CategoryList | null>(null);
  const [presets, setPresets] = useState<SourcePreset[]>([]);
  const [fresh, setFresh] = useState({ name: "", url: "", category: "", translate: "original" });
  const [kind, setKind] = useState<SourceKind>("rss");
  const [pick, setPick] = useState({ cat: "2_2", filter: "2", kw: "" });
  const [knScope, setKnScope] = useState<"video" | "all">("video");
  const [jdScope, setJdScope] = useState("censored");
  const [jdFresh, setJdFresh] = useState(false);
  const [keyword, setKeyword] = useState("");
  const [preflight, setPreflight] = useState<SourcePreflight | null>(null);
  const [preflightKey, setPreflightKey] = useState("");
  const preflightReq = useRef(0);
  const [preflightBusy, setPreflightBusy] = useState(false);
  const deepLinkRef = useRef(false);
  const [authOk, setAuthOk] = useState(false);

  // Any URL/kind/scope/translation change invalidates the previous preflight.
  useEffect(() => {
    setPreflight(null);
    setPreflightKey("");
    preflightReq.current += 1;
  }, [fresh.url, fresh.translate, kind, knScope, jdScope, jdFresh, keyword]);

  useEffect(() => {
    draftCache.drafts = drafts;
  }, [drafts]);
  useEffect(() => {
    draftCache.activeId = activeId;
    draftCache.filter = filter;
  }, [activeId, filter]);

  const loadHealth = async (request: number) => {
    try {
      const snap = await api.sourceHealth();
      if (request !== loadRequest.current) return;
      setHealth(Object.fromEntries(snap.items.map((h) => [h.id, h])));
      setHealthFresh(!snap.stale && !snap.cache?.stale);
    } catch {
      /* 保留已有状态；刷新开始时已撤下旧轮次的分享日。 */
    }
  };

  const load = async () => {
    const request = ++loadRequest.current;
    setHealthFresh(false);
    try {
      const { items: list } = await api.sources();
      if (request !== loadRequest.current) return;
      setItems(list);
      if (!deepLinkRef.current) {
        deepLinkRef.current = true;
        const wanted = Number(new URLSearchParams(window.location.search).get("source") || 0);
        if (wanted && list.some((row) => row.id === wanted)) setActiveId(wanted);
      }
      setDrafts((prev) => {
        const next: Record<number, Draft> = {};
        for (const s of list) next[s.id] = prev[s.id] ?? draftFrom(s);
        return next;
      });
      void loadHealth(request);
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  useEffect(() => {
    void load();
    api.categories().then(setCats).catch(() => setCats(null));
    api.sourcePresets().then((data) => setPresets(data.items)).catch(() => setPresets([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const patchDraft = (id: number, key: keyof Draft, value: string | boolean) =>
    setDrafts((prev) => ({ ...prev, [id]: { ...prev[id], [key]: value } }));

  const pickForSource = async (id: number, cat: string, filterValue: string, kw: string) => {
    try {
      const { url } = await api.rssUrl(cat, filterValue, kw);
      patchDraft(id, "url", url);
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const applyPick = async (next: { cat: string; filter: string; kw: string }) => {
    setPick(next);
    try {
      const { url } = await api.rssUrl(next.cat, next.filter, next.kw);
      setFresh((prev) => ({ ...prev, url }));
    } catch {
      /* 参数非法时保持原地址 */
    }
  };

  const saveRow = async (source: Source) => {
    const draft = drafts[source.id];
    if (!draft) return;
    setBusy(source.id);
    try {
      const params: Record<string, unknown> = { ...(source.params ?? {}) };
      params.title_language = draft.translate === "zh" ? "zh" : "original";
      if (source.kind === "javdb") {
        params.scope = draft.scope;
        if (draft.path.trim()) params.path = draft.path.trim();
        else delete params.path;
        params.fresh_only = draft.freshOnly;
        if (draft.cookie.trim()) params.cookie = draft.cookie.trim();
        else delete params.cookie;
      } else if (source.kind === "rss" || source.kind === "knaben" || source.kind === "apibay") {
        const keyword = draft.keyword.trim();
        if (keyword) params.query = keyword;
        else delete params.query;
      }
      await api.updateSource(source.id, {
        name: draft.name,
        url: draft.url,
        kind: source.kind ?? "nyaa",
        params,
        default_category: draft.category || null,
        enabled: source.enabled,
      });
      setDrafts((prev) => ({ ...prev, [source.id]: { ...draft, cookie: "" } }));
      await load();
      toast("ok", "订阅源已保存（未触发抓取）");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const toggle = async (source: Source) => {
    if (!source.enabled) {
      const h = health[source.id];
      if (!h || h.status === "never") {
        if (!window.confirm("这个来源还没有成功抓取记录。启用后后台会按轮询计划访问它；请确认已获授权并查看过只读预检结果。仍要启用？")) return;
      }
    }
    try {
      await api.updateSource(source.id, {
        name: source.name,
        url: source.url,
        default_category: source.default_category,
        enabled: !source.enabled,
      });
      await load();
      toast("ok", source.enabled ? "已停用" : "已启用（后台将按轮询计划抓取）");
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const remove = async (source: Source) => {
    if (!window.confirm(`删除订阅源「${source.name}」？种子库和历史记录不会被删除，只停止这个源的后续抓取。`)) return;
    try {
      await api.deleteSource(source.id);
      if (activeId === source.id) setActiveId(null);
      await load();
      toast("ok", "已删除（种子库与历史保留）");
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const test = async (source: Source) => {
    setBusy(source.id);
    try {
      const result = await api.testSource(source.id);
      setTests((prev) => ({ ...prev, [source.id]: result }));
      toast(result.ok ? "ok" : "err", result.error ?? (result.readable ? "只读检查完成" : "检查完成，但订阅不可用"));
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const buildPayload = () => {
    if (kind === "knaben") {
      return {
        kind,
        url: "https://api.knaben.org/v1",
        params: {
          query: keyword.trim() || "*",
          categories: knScope === "video" ? [5001000] : [5001000, 5005000],
          size: 100,
        },
      };
    }
    if (kind === "javdb") {
      return {
        kind,
        url: "javdb://default",
        params: { scope: jdScope, pages: jdFresh ? 3 : 2, magnet_only: true, fresh_only: jdFresh },
      };
    }
    if (kind === "apibay") {
      return {
        kind,
        url: "https://apibay.org/q.php",
        params: { query: keyword.trim() || "porn", cat: "500", size: 100 },
      };
    }
    return {
      kind,
      url: fresh.url.trim(),
      params: { title_language: fresh.translate },
    };
  };

  const runPreflight = async () => {
    const payload = buildPayload();
    if (!payload.url) {
      toast("err", "先填订阅地址");
      return;
    }
    if (!authOk) {
      toast("err", "请先确认已获得该订阅的访问授权");
      return;
    }
    const key = JSON.stringify({ url: payload.url, kind: payload.kind, params: payload.params });
    const seq = ++preflightReq.current;
    setPreflightBusy(true);
    setPreflight(null);
    setPreflightKey("");
    try {
      const result = await api.preflightSource({ url: payload.url, kind: payload.kind, params: payload.params });
      if (seq !== preflightReq.current) return; // stale response after edit
      setPreflight(result);
      setPreflightKey(result.config_revision ? key : "");
    } catch (err) {
      if (seq !== preflightReq.current) return;
      setPreflight({ ok: false, status: "failed", error: (err as Error).message });
    } finally {
      if (seq === preflightReq.current) setPreflightBusy(false);
    }
  };

  const create = async () => {
    const payload = buildPayload();
    if (!payload.url) {
      toast("err", "先填订阅地址");
      return;
    }
    if (!authOk) {
      toast("err", "请先确认已获得该订阅的访问授权");
      return;
    }
    const currentKey = JSON.stringify({ url: payload.url, kind: payload.kind, params: payload.params });
    if (!preflight || !preflightKey || preflightKey !== currentKey) {
      toast("err", "配置已变更，请先重新执行只读预检再保存");
      return;
    }
    const generic = kind === "rss" || kind === "nyaa";
    if (generic && !["readable", "partial", "metadata_only", "empty"].includes(preflight.status)) {
      toast("err", "预检未通过：当前订阅不可读，不能保存");
      return;
    }
    try {
      const created = await api.createSource({
        name: fresh.name.trim() || payload.url,
        url: payload.url,
        kind: payload.kind as SourceKind,
        params: payload.params,
        default_category: fresh.category.trim() || null,
        enabled: false,
      });
      draftCache.drafts[(created.source as Source).id] = draftFrom(created.source as Source);
      setFresh({ name: "", url: "", category: "", translate: "original" });
      setKeyword("");
      setPreflight(null);
      setPreflightKey("");
      setWizard(false);
      await load();
      toast("ok", "订阅源已添加，默认停用；确认无误后再手动启用");
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const addPreset = async (preset: SourcePreset) => {
    try {
      await api.createSource({
        name: preset.name,
        kind: preset.kind,
        url: preset.url,
        params: preset.params,
        enabled: false,
      });
      await load();
      toast("ok", `已添加「${preset.name}」，默认停用`);
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const statusOf = (source: Source): { key: string; label: string } => {
    const h = health[source.id];
    if (h) return { key: h.status, label: h.status_label };
    if (!source.enabled) return { key: "disabled", label: "已禁用" };
    if (source.last_error) return { key: "failed", label: "失败" };
    if (source.last_run) return { key: "ok", label: "正常" };
    return { key: "never", label: "待验证" };
  };

  const shown = items.filter((source) => {
    const st = statusOf(source);
    if (filter === "enabled") return source.enabled;
    if (filter === "attention") return ["failed", "rate_limited", "unknown", "auth", "partial"].includes(st.key);
    if (filter === "pending") return st.key === "never" || st.key === "disabled";
    return true;
  });

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>订阅源</h2>
          <p className="muted small">
            这里先显示已经配置的来源。轮询按顺序串行抓取；「检查」是只读预检，不会触发抓取、写库或访问 qBittorrent。
          </p>
        </div>
        <div className="source-head-actions">
          <button className="ghost-btn" onClick={() => void load()}>刷新</button>
          <button className="primary-btn" onClick={() => { setWizard(true); setPreflight(null); setAuthOk(false); }}>添加订阅源</button>
        </div>
      </header>

      <ExternalApiCandidatePanel />

      <div className="source-filters" role="tablist" aria-label="来源筛选">
        {[
          ["all", `全部 ${items.length}`],
          ["enabled", "已启用"],
          ["attention", "需关注"],
          ["pending", "待验证 / 已禁用"],
        ].map(([key, label]) => (
          <button
            key={key}
            role="tab"
            aria-selected={filter === key}
            className={"chip" + (filter === key ? " active" : "")}
            onClick={() => setFilter(key)}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="sources">
        {shown.map((source) => {
          const st = statusOf(source);
          const h = health[source.id];
          const active = activeId === source.id;
          const draft = drafts[source.id];
          const isFormal = source.kind === "javbus";
          const latest = healthFresh && h?.kind === "javbus" ? h.latest_round : null;
          return (
            <div className={`source source-row ${source.enabled ? "" : "off"}${active ? " active" : ""}`} key={source.id}>
              <div className="source-head">
                <button
                  className="source-summary"
                  aria-expanded={active}
                  onClick={() => setActiveId(active ? null : source.id)}
                >
                  <strong>{source.name}</strong>
                  <span className="chip chip-kind">{KIND_LABEL[(source.kind ?? "nyaa") as SourceKind] ?? source.kind}</span>
                  <span className={`chip source-status status-${st.key}`}>{st.label}</span>
                  <span className="muted small source-meta">
                    {source.enabled ? "已启用" : "已禁用"}
                    {" · "}上次成功 {h?.last_ok_at ? relative(h.last_ok_at) : source.last_run && !source.last_error ? relative(source.last_run) : "尚无记录"}
                    {" · "}上次结果 {h?.last_count ?? source.last_count ?? "—"} 条
                    {h?.last_attempt_at ? ` · 最近尝试 ${dateTime(h.last_attempt_at)}` : ""}
                    {h?.next_run_at ? ` · 下次计划 ${dateTime(h.next_run_at)}` : ""}
                    {h?.rate_limit_remaining ? ` · 刷新间隔剩余 ${Math.ceil(h.rate_limit_remaining / 60)} 分钟` : ""}
                    {h?.gate_remaining ? ` · 同站冷却 ${h.gate_remaining}s` : ""}
                    {h?.backoff_remaining ? ` · 全局退避 ${h.backoff_remaining}s` : ""}
                    {isFormal ? " · 正式源请在外部 API 管理中检查、启停或撤销" : ""}
                  </span>
                  {isFormal ? (
                    <span className="muted small source-meta">
                      {latest ? `最新轮次${latest.id != null ? ` #${latest.id}` : ""} · 本轮最新分享日（上海） ${javbusRoundShare(latest)}`
                        : healthFresh && h ? "尚无轮次记录" : "最新轮次暂不可用"}
                    </span>
                  ) : null}
                </button>
                <div className="source-actions">
                  <button className="ghost-btn" onClick={() => window.location.assign(appPath(`?source_health=${source.id}`))} title="查看这个来源的当前结果、失败证据与最近轮次">
                    查看诊断
                  </button>
                  {isFormal ? (
                    <button className="ghost-btn" onClick={() => document.getElementById("external-api-candidate")?.scrollIntoView({ behavior: "smooth", block: "start" })}>
                      外部 API 管理
                    </button>
                  ) : (
                    <>
                      <button className="ghost-btn" onClick={() => void test(source)} disabled={busy === source.id}>
                        {busy === source.id ? "检查中…" : "检查"}
                      </button>
                      <button className="ghost-btn" onClick={() => setActiveId(active ? null : source.id)}>
                        {active ? "收起" : "编辑"}
                      </button>
                      <button className="ghost-btn" onClick={() => void toggle(source)}>
                        {source.enabled ? "停用" : "启用"}
                      </button>
                    </>
                  )}
                </div>
              </div>
              {tests[source.id] ? <PreflightView result={tests[source.id]} /> : null}
              {active && draft ? (
                <div className="source-edit">
                  {source.last_error ? <p className="error small">最近错误：{source.last_error}</p> : null}
                  <div className="form-grid">
                    <label>
                      <span>名称</span>
                      <input value={draft.name} onChange={(e) => patchDraft(source.id, "name", e.target.value)} spellCheck={false} />
                    </label>
                    <label>
                      <span>qBittorrent 分类</span>
                      <input value={draft.category} onChange={(e) => patchDraft(source.id, "category", e.target.value)} placeholder="可选" spellCheck={false} />
                    </label>
                    <label>
                      <span>标题翻译偏好</span>
                      <select value={draft.translate} onChange={(e) => patchDraft(source.id, "translate", e.target.value)}>
                        <option value="original">保持原文（默认）</option>
                        <option value="zh">希望中文标题（未配置翻译服务时保持原文）</option>
                      </select>
                      <em>只影响本来源；未配置翻译服务时不发送标题。</em>
                    </label>
                    {source.kind === "javdb" ? (
                      <>
                        <label>
                          <span>范围</span>
                          <select value={draft.scope} onChange={(e) => patchDraft(source.id, "scope", e.target.value)}>
                            <option value="censored">有码</option>
                            <option value="uncensored">无码</option>
                            <option value="fc2">FC2</option>
                            <option value="western">欧美</option>
                          </select>
                        </label>
                        <label className="span-2">
                          <span>列表路径（可选，填了就覆盖上面的范围）</span>
                          <input value={draft.path} onChange={(e) => patchDraft(source.id, "path", e.target.value)} placeholder="/makers/xxx、/series/xxx、/actors/xxx、/tags?c10=1" spellCheck={false} />
                        </label>
                        <label className="span-2 check">
                          <input type="checkbox" checked={draft.freshOnly} onChange={(e) => patchDraft(source.id, "freshOnly", e.target.checked)} />
                          只收今日新种（标签「今日新種 / 今日首種」）
                        </label>
                        <label className="span-2">
                          <span>登录 Cookie（留空 = 保持原值不变）</span>
                          <input type="password" value={draft.cookie} onChange={(e) => patchDraft(source.id, "cookie", e.target.value)} placeholder="不回显已保存的 Cookie" spellCheck={false} autoComplete="off" />
                        </label>
                      </>
                    ) : (source.kind ?? "nyaa") !== "nyaa" ? (
                      <>
                        <label>
                          <span>关键词（* 表示全部）</span>
                          <input value={draft.keyword} onChange={(e) => patchDraft(source.id, "keyword", e.target.value)} spellCheck={false} />
                        </label>
                        <label className="span-2">
                          <span>接口地址</span>
                          <input value={draft.url} onChange={(e) => patchDraft(source.id, "url", e.target.value)} spellCheck={false} />
                        </label>
                      </>
                    ) : (
                      <>
                        {(() => {
                          const parsed = parseSourceUrl(draft.url);
                          return parsed ? (
                            <>
                              <label>
                                <span>站点分类</span>
                                <select value={parsed.cat} onChange={(e) => void pickForSource(source.id, e.target.value, parsed.filter || "0", parsed.q)}>
                                  {(cats?.categories ?? []).filter((item) => item.id !== "0_0").map((item) => (
                                    <option key={item.id} value={item.id}>{item.label}</option>
                                  ))}
                                </select>
                              </label>
                              <label>
                                <span>过滤</span>
                                <select value={parsed.filter} onChange={(e) => void pickForSource(source.id, parsed.cat, e.target.value, parsed.q)}>
                                  {(cats?.filters ?? []).map((item) => (
                                    <option key={item.id} value={item.id}>{item.name}</option>
                                  ))}
                                </select>
                              </label>
                            </>
                          ) : null;
                        })()}
                        <label className="span-2">
                          <span>订阅地址</span>
                          <input value={draft.url} onChange={(e) => patchDraft(source.id, "url", e.target.value)} spellCheck={false} />
                        </label>
                      </>
                    )}
                  </div>
                  <div className="source-edit-actions">
                    <button className="primary-btn" onClick={() => void saveRow(source)} disabled={busy === source.id}>
                      {busy === source.id ? "保存中…" : "保存修改"}
                    </button>
                    <span className="muted small">保存只写配置，不执行抓取；测试/停用是独立操作。</span>
                    <button className="ghost-btn danger" onClick={() => void remove(source)}>删除来源</button>
                  </div>
                </div>
              ) : null}
            </div>
          );
        })}
        {items.length === 0 ? <p className="muted small">还没有订阅源。点右上角「添加订阅源」，先只读预检再保存。</p> : null}
        {items.length > 0 && shown.length === 0 ? <p className="muted small">当前筛选下没有来源。</p> : null}
      </div>

      {wizard ? (
        <Modal title="添加订阅源" subtitle="先填写并只读预检；新来源默认停用，不补抓历史。" onClose={() => setWizard(false)} wide>
          {presets.length ? (
            <details className="source-presets-fold">
              <summary>从推荐源快速添加（{presets.length} 个，添加后默认停用）</summary>
              <div className="preset-row">
                {presets.map((preset) => (
                  <div className="preset" key={preset.key}>
                    <div className="preset-head">
                      <strong>{preset.name}</strong>
                      <span className="chip chip-kind">{KIND_LABEL[preset.kind]}</span>
                    </div>
                    <p className="muted small">{preset.note}</p>
                    <button className="ghost-btn" onClick={() => void addPreset(preset)}>添加（停用）</button>
                  </div>
                ))}
              </div>
            </details>
          ) : null}
          <div className="form-grid source-new">
            <label>
              <span>协议 / 类型</span>
              <select value={kind} onChange={(e) => { setKind(e.target.value as SourceKind); setPreflight(null); }}>
                {(Object.keys(KIND_LABEL) as SourceKind[]).filter((key) => key !== "javbus").map((key) => (
                  <option key={key} value={key}>{KIND_LABEL[key]}</option>
                ))}
              </select>
            </label>
            <label>
              <span>名称</span>
              <input value={fresh.name} onChange={(e) => setFresh({ ...fresh, name: e.target.value })} placeholder="留空则用地址" spellCheck={false} />
            </label>
            <label>
              <span>qBittorrent 分类（可选）</span>
              <input value={fresh.category} onChange={(e) => setFresh({ ...fresh, category: e.target.value })} placeholder="比如 siro" spellCheck={false} />
            </label>
            <label>
              <span>标题翻译偏好</span>
              <select value={fresh.translate} onChange={(e) => setFresh({ ...fresh, translate: e.target.value })}>
                <option value="original">保持原文（默认）</option>
                <option value="zh">希望中文标题（未配置翻译服务时保持原文）</option>
              </select>
              <em>只保存偏好；不会把标题、URL、hash 或 Cookie 发给未授权的第三方。</em>
            </label>
            {kind === "nyaa" ? (
              <>
                <label>
                  <span>分类</span>
                  <select value={pick.cat} onChange={(e) => void applyPick({ ...pick, cat: e.target.value })}>
                    {(cats?.categories ?? []).filter((item) => item.id !== "0_0").map((item) => (
                      <option key={item.id} value={item.id}>{item.label}</option>
                    ))}
                  </select>
                </label>
                <label>
                  <span>过滤</span>
                  <select value={pick.filter} onChange={(e) => void applyPick({ ...pick, filter: e.target.value })}>
                    {(cats?.filters ?? [{ id: "2", name: "Trusted only" }]).map((item) => (
                      <option key={item.id} value={item.id}>{item.name}</option>
                    ))}
                  </select>
                </label>
                <label className="span-2">
                  <span>关键词（可选）</span>
                  <input value={pick.kw} onChange={(e) => void applyPick({ ...pick, kw: e.target.value })} spellCheck={false} />
                </label>
              </>
            ) : null}
            {kind === "knaben" ? (
              <>
                <label>
                  <span>范围</span>
                  <select value={knScope} onChange={(e) => setKnScope(e.target.value as "video" | "all")}>
                    <option value="video">XXX / Video</option>
                    <option value="all">XXX / Video + Other</option>
                  </select>
                </label>
                <label>
                  <span>关键词（* 表示全部）</span>
                  <input value={keyword} onChange={(e) => setKeyword(e.target.value)} spellCheck={false} />
                </label>
              </>
            ) : null}
            {kind === "javdb" ? (
              <>
                <label className="span-2">
                  <span>范围</span>
                  <select value={jdScope} onChange={(e) => setJdScope(e.target.value)}>
                    <option value="censored">有码（/censored）</option>
                    <option value="uncensored">无码（需登录 Cookie）</option>
                    <option value="fc2">FC2（需登录 Cookie）</option>
                    <option value="western">欧美</option>
                  </select>
                </label>
                <label className="span-2 check">
                  <input type="checkbox" checked={jdFresh} onChange={(e) => setJdFresh(e.target.checked)} />只收今日新种
                </label>
              </>
            ) : null}
            {kind === "apibay" ? (
              <label className="span-2">
                <span>关键词</span>
                <input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="porn / JAV / FC2" spellCheck={false} />
              </label>
            ) : null}
            {kind === "rss" || kind === "nyaa" ? (
              <label className="span-2">
                <span>订阅地址（协议由内容自动识别 RSS / Atom / Torznab）</span>
                <input value={fresh.url} onChange={(e) => { setFresh({ ...fresh, url: e.target.value }); setPreflight(null); }} placeholder="https://example.com/feed.xml" spellCheck={false} />
              </label>
            ) : null}
            <p className="span-2 muted small">
              {kind === "rss" || kind === "nyaa"
                ? "只做一次有界只读请求：校验协议/主机/解析地址，逐跳检查重定向，限制大小并禁止 DTD/ENTITY。"
                : "该类型使用专用采集接口，不支持只读预检；保存后保持停用，由后台正式采集流程验证，不会写入历史或触发 qBittorrent。"}
            </p>
            <label className="span-2 check">
              <input type="checkbox" checked={authOk} onChange={(e) => setAuthOk(e.target.checked)} />
              我确认已获得该订阅的访问授权，且只提交合法、可访问的内容；不绕过登录、限流或访问限制
            </label>
            <div className="span-2 source-wizard-actions">
              <button className="ghost-btn" onClick={() => void runPreflight()} disabled={preflightBusy || !authOk}>
                {preflightBusy ? "预检中…" : "只读预检"}
              </button>
              <button className="primary-btn" onClick={() => void create()} disabled={!preflight || preflightBusy || !authOk}>
                确认保存（默认停用）
              </button>
              <button className="ghost-btn" onClick={() => setWizard(false)}>取消</button>
            </div>
            {preflight ? <div className="span-2"><PreflightView result={preflight} /></div> : null}
            <p className="span-2 muted small">
              未验证来源保存后显示「待验证」且不参与抓取；启用前请确认预检能力、来源合法性与授权范围。需要登录/授权的订阅不会在预检中携带任何 Cookie。
            </p>
          </div>
        </Modal>
      ) : null}

      <div className="form-grid source-polling">
        <label>
          <span>轮询间隔（秒）</span>
          <input type="number" min={60} max={86400} value={interval} onChange={(e) => onInterval(Number(e.target.value))} />
          <em>所有源共用，最小 60 秒</em>
        </label>
        <label>
          <span>番号站刷新间隔（秒）</span>
          <input type="number" min={1800} max={86400} step={600} value={javdbInterval} onChange={(e) => onJavdbInterval(Number(e.target.value))} />
          <em>JavDB 单独节奏，默认 3600；低于 1800 会被钳住</em>
        </label>
        <label>
          <span>番号站只收这年后的片</span>
          <select value={javdbMinYear} onChange={(e) => onJavdbMinYear(Number(e.target.value))}>
            <option value={0}>不限</option>
            <option value={2022}>2022 年及以后</option>
            <option value={2024}>2024 年及以后</option>
            <option value={2025}>2025 年及以后</option>
            <option value={2026}>2026 年及以后</option>
          </select>
        </label>
        <label>
          <span>封面请求间隔（秒）</span>
          <input type="number" min={0.5} max={30} step={0.5} value={delay} onChange={(e) => onDelay(Number(e.target.value))} />
          <em>同一站点相邻两次请求的间隔</em>
        </label>
        <label>
          <span>封面并发</span>
          <input type="number" min={1} max={6} value={workers} onChange={(e) => onWorkers(Number(e.target.value))} />
          <em>同时抓几张封面</em>
        </label>
        <label>
          <span>种子库目标条数</span>
          <input type="number" min={0} max={5000} step={50} value={maxItems} onChange={(e) => onMaxItems(Number(e.target.value))} />
          <em>0 = 只抓 RSS；填 300 会用列表页往回补齐</em>
        </label>
      </div>
    </section>
  );
}
