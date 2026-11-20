// 订阅源面板：推荐源、新建源、逐条编辑/测试/启停，以及轮询与封面抓取参数。
import { useEffect, useState } from "react";
import { api } from "../../api";
import type { CategoryList, Source, SourceKind, SourcePreset } from "../../types";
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
  rss: "通用 RSS",
};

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
  const [drafts, setDrafts] = useState<
    Record<
      number,
      { name: string; url: string; category: string; keyword: string; scope: string; freshOnly: boolean; cookie: string; path: string }
    >
  >({});
  const [busy, setBusy] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [fresh, setFresh] = useState({ name: "", url: "", category: "" });
  const [cats, setCats] = useState<CategoryList | null>(null);
  // 分类向导：选完分类/过滤/关键词就把地址填好，也可以直接手改地址
  const [pick, setPick] = useState({ cat: "2_2", filter: "2", kw: "" });
  // 站点类型：nyaa 用分类向导，knaben/apibay 用关键词 + 分类 id，rss 只填地址
  const [kind, setKind] = useState<SourceKind>("nyaa");
  const [knScope, setKnScope] = useState<"video" | "all">("video");
  const [jdScope, setJdScope] = useState("censored");
  const [jdFresh, setJdFresh] = useState(false);
  const [keyword, setKeyword] = useState("");
  const [presets, setPresets] = useState<SourcePreset[]>([]);

  useEffect(() => {
    api.categories().then(setCats).catch(() => setCats(null));
    api
      .sourcePresets()
      .then((data) => setPresets(data.items))
      .catch(() => setPresets([]));
  }, []);

  const addPreset = async (preset: SourcePreset) => {
    try {
      await api.createSource({
        name: preset.name,
        kind: preset.kind,
        url: preset.url,
        params: preset.params,
        enabled: true,
      });
      await load();
      toast("ok", `已添加「${preset.name}」`);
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

  const load = async () => {
    try {
      const { items: list } = await api.sources();
      setItems(list);
      setDrafts(
        Object.fromEntries(
          list.map((s) => [
            s.id,
            {
              name: s.name,
              url: s.url,
              category: s.default_category ?? "",
              keyword: String((s.params as { query?: string } | undefined)?.query ?? ""),
              scope: String((s.params as { scope?: string } | undefined)?.scope ?? "censored"),
              freshOnly: Boolean((s.params as { fresh_only?: boolean } | undefined)?.fresh_only),
              cookie: String((s.params as { cookie?: string } | undefined)?.cookie ?? ""),
              path: String((s.params as { path?: string } | undefined)?.path ?? ""),
            },
          ]),
        ),
      );
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const patchDraft = (
    id: number,
    key: "name" | "url" | "category" | "keyword" | "scope" | "cookie" | "path",
    value: string,
  ) => setDrafts((prev) => ({ ...prev, [id]: { ...prev[id], [key]: value } }));

  const patchFlag = (id: number, key: "freshOnly", value: boolean) =>
    setDrafts((prev) => ({ ...prev, [id]: { ...prev[id], [key]: value } }));

  // 改分类或过滤：按新参数重写这条源的 RSS 地址（关键词保持不变）
  const pickForSource = async (id: number, cat: string, filter: string, kw: string) => {
    try {
      const { url } = await api.rssUrl(cat, filter, kw);
      patchDraft(id, "url", url);
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const saveRow = async (source: Source) => {
    const draft = drafts[source.id];
    if (!draft) return;
    setBusy(source.id);
    try {
      const params: Record<string, unknown> = { ...(source.params ?? {}) };
      if (source.kind === "javdb") {
        params.scope = draft.scope;
        if (draft.path.trim()) params.path = draft.path.trim();
        else delete params.path;
        params.fresh_only = draft.freshOnly;
        if (draft.cookie.trim()) params.cookie = draft.cookie.trim();
        else delete params.cookie;
      } else if ((source.kind ?? "nyaa") !== "nyaa" && draft.keyword.trim()) {
        params.query = draft.keyword.trim();
      }
      await api.updateSource(source.id, {
        name: draft.name,
        url: draft.url,
        kind: source.kind ?? "nyaa",
        params,
        default_category: draft.category || null,
        enabled: source.enabled,
      });
      await load();
      toast("ok", "订阅源已保存");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const toggle = async (source: Source) => {
    try {
      await api.updateSource(source.id, {
        name: source.name,
        url: source.url,
        default_category: source.default_category,
        enabled: !source.enabled,
      });
      await load();
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const remove = async (source: Source) => {
    if (!window.confirm(`删除订阅源「${source.name}」？已入库的种子不会被删。`)) return;
    try {
      await api.deleteSource(source.id);
      await load();
      toast("ok", "已删除");
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  const test = async (source: Source) => {
    setBusy(source.id);
    try {
      const result = await api.testSource(source.id);
      toast(
        result.ok ? "ok" : "err",
        result.ok ? `解析到 ${result.count} 条：${result.sample?.[0]?.title ?? ""}` : result.error ?? "解析失败",
      );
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
    return { kind, url: fresh.url.trim(), params: {} };
  };

  const create = async () => {
    const payload = buildPayload();
    if (!payload.url) {
      toast("err", "先填 RSS 地址");
      return;
    }
    try {
      await api.createSource({
        name: fresh.name.trim() || payload.url,
        url: payload.url,
        kind: payload.kind as SourceKind,
        params: payload.params,
        default_category: fresh.category.trim() || null,
        enabled: true,
      });
      setFresh({ name: "", url: "", category: "" });
      setKeyword("");
      setCreating(false);
      await load();
      toast("ok", "订阅源已添加");
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>订阅源</h2>
          <p className="muted small">
            可以同时跟多个分类或关键词；轮询按顺序串行抓，站点 Crawl-delay 是 5 秒。
          </p>
        </div>
        <button className="ghost-btn" onClick={() => setCreating((prev) => !prev)}>
          {creating ? "取消" : "添加订阅源"}
        </button>
      </header>

      {presets.length ? (
        <div className="presets">
          <p className="muted small">推荐源：点「添加」直接接入，之后可以改关键词或分类</p>
          <div className="preset-row">
            {presets.map((preset) => (
              <div className="preset" key={preset.key}>
                <div className="preset-head">
                  <strong>{preset.name}</strong>
                  <span className="chip chip-kind">{KIND_LABEL[preset.kind]}</span>
                </div>
                <p className="muted small">{preset.note}</p>
                <button className="ghost-btn" onClick={() => void addPreset(preset)}>
                  添加
                </button>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {creating ? (
        <div className="form-grid source-new">
          <label>
            <span>类型</span>
            <select value={kind} onChange={(event) => setKind(event.target.value as SourceKind)}>
              {(Object.keys(KIND_LABEL) as SourceKind[]).map((key) => (
                <option key={key} value={key}>
                  {KIND_LABEL[key]}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>名称</span>
            <input
              value={fresh.name}
              onChange={(event) => setFresh({ ...fresh, name: event.target.value })}
              placeholder="留空则用地址"
              spellCheck={false}
            />
          </label>
          <label>
            <span>qBittorrent 分类（可选）</span>
            <input
              value={fresh.category}
              onChange={(event) => setFresh({ ...fresh, category: event.target.value })}
              placeholder="比如 siro"
              spellCheck={false}
            />
          </label>
          {kind === "nyaa" ? (
            <>
              <label>
                <span>分类</span>
                <select
                  value={pick.cat}
                  onChange={(event) => void applyPick({ ...pick, cat: event.target.value })}
                >
                  {(cats?.categories ?? [])
                    .filter((item) => item.id !== "0_0")
                    .map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                <span>过滤</span>
                <select
                  value={pick.filter}
                  onChange={(event) => void applyPick({ ...pick, filter: event.target.value })}
                >
                  {(cats?.filters ?? [{ id: "2", name: "Trusted only" }]).map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="span-2">
                <span>关键词（可选，留空就是整分类）</span>
                <input
                  value={pick.kw}
                  onChange={(event) => void applyPick({ ...pick, kw: event.target.value })}
                  placeholder="比如 SIRO、FC2-PPV；会拼成 &q="
                  spellCheck={false}
                />
              </label>
              <label className="span-2">
                <span>RSS 地址（上面三个选完自动填，也可以直接改）</span>
                <input
                  value={fresh.url}
                  onChange={(event) => setFresh({ ...fresh, url: event.target.value })}
                  placeholder="https://sukebei.nyaa.si/?page=rss&c=2_1&f=2"
                  spellCheck={false}
                />
              </label>
            </>
          ) : null}
          {kind === "knaben" ? (
            <>
              <label>
                <span>范围</span>
                <select
                  value={knScope}
                  onChange={(event) => setKnScope(event.target.value as "video" | "all")}
                >
                  <option value="video">XXX / Video</option>
                  <option value="all">XXX / Video + Other</option>
                </select>
              </label>
              <label>
                <span>关键词（* 表示全部）</span>
                <input
                  value={keyword}
                  onChange={(event) => setKeyword(event.target.value)}
                  placeholder="* / JAV / FC2 / 具体番号"
                  spellCheck={false}
                />
              </label>
            </>
          ) : null}
          {kind === "javdb" ? (
            <>
              <label className="span-2">
                <span>范围（只收「含磁链」的条目，新片每天都有）</span>
                <select value={jdScope} onChange={(event) => setJdScope(event.target.value)}>
                  <option value="censored">有码（/censored）</option>
                  <option value="uncensored">无码（/uncensored，需登录 Cookie）</option>
                  <option value="fc2">FC2（/fc2，需登录 Cookie）</option>
                  <option value="western">欧美（/western）</option>
                </select>
              </label>
              <label className="span-2 check">
                <input type="checkbox" checked={jdFresh} onChange={(event) => setJdFresh(event.target.checked)} />
                只收今日新种（当日更新源）
              </label>
            </>
          ) : null}
          {kind === "apibay" ? (
            <label className="span-2">
              <span>关键词（TPB 是关键词检索，不能留空）</span>
              <input
                value={keyword}
                onChange={(event) => setKeyword(event.target.value)}
                placeholder="porn / JAV / FC2"
                spellCheck={false}
              />
            </label>
          ) : null}
          {kind === "rss" ? (
            <label className="span-2">
              <span>RSS 地址（条目里要带磁力或 infoHash）</span>
              <input
                value={fresh.url}
                onChange={(event) => setFresh({ ...fresh, url: event.target.value })}
                placeholder="https://www.tokyotosho.info/rss.php?filter=1&cats=4"
                spellCheck={false}
              />
            </label>
          ) : null}
          <div className="span-2">
            <button className="primary-btn" onClick={create}>
              添加
            </button>
          </div>
        </div>
      ) : null}

      <div className="sources">
        {items.map((source) => (
          <div className={`source ${source.enabled ? "" : "off"}`} key={source.id}>
            <div className="source-head">
              <label className="check tight">
                <input type="checkbox" checked={source.enabled} onChange={() => void toggle(source)} />
                {source.enabled ? "启用" : "已停用"}
              </label>
              <span className="chip chip-kind">{KIND_LABEL[(source.kind ?? "nyaa") as SourceKind]}</span>
              <span className="muted small">
                {source.last_run
                  ? `上次 ${source.last_count ?? 0} 条${source.last_error ? ` · 失败：${source.last_error}` : ""}`
                  : "还没抓过"}
              </span>
              <div className="source-actions">
                <button className="ghost-btn" onClick={() => void test(source)} disabled={busy === source.id}>
                  测试
                </button>
                <button className="ghost-btn" onClick={() => void saveRow(source)} disabled={busy === source.id}>
                  保存
                </button>
                <button className="ghost-btn danger" onClick={() => void remove(source)}>
                  删除
                </button>
              </div>
            </div>
            <div className="form-grid">
              <label>
                <span>名称</span>
                <input
                  value={drafts[source.id]?.name ?? source.name}
                  onChange={(event) => patchDraft(source.id, "name", event.target.value)}
                  spellCheck={false}
                />
              </label>
              <label>
                <span>qBittorrent 分类</span>
                <input
                  value={drafts[source.id]?.category ?? ""}
                  onChange={(event) => patchDraft(source.id, "category", event.target.value)}
                  placeholder="可选"
                  spellCheck={false}
                />
              </label>
              {(() => {
                if (source.kind === "javdb") {
                  return (
                    <>
                      <label>
                        <span>范围</span>
                        <select
                          value={drafts[source.id]?.scope ?? "censored"}
                          onChange={(event) => patchDraft(source.id, "scope", event.target.value)}
                        >
                          <option value="censored">有码</option>
                          <option value="uncensored">无码</option>
                          <option value="fc2">FC2</option>
                          <option value="western">欧美</option>
                        </select>
                      </label>
                      <label className="span-2">
                        <span>列表路径（可选，填了就覆盖上面的范围）</span>
                        <input
                          value={drafts[source.id]?.path ?? ""}
                          onChange={(event) => patchDraft(source.id, "path", event.target.value)}
                          placeholder="/makers/xxx、/series/xxx、/actors/xxx、/tags?c10=1"
                          spellCheck={false}
                        />
                      </label>
                      <label className="span-2 check">
                        <input
                          type="checkbox"
                          checked={drafts[source.id]?.freshOnly ?? false}
                          onChange={(event) => patchFlag(source.id, "freshOnly", event.target.checked)}
                        />
                        只收今日新种（标签「今日新種 / 今日首種」）
                      </label>
                      <label className="span-2">
                        <span>登录 Cookie（可选，解锁无码 / FC2 分类）</span>
                        <input
                          value={drafts[source.id]?.cookie ?? ""}
                          onChange={(event) => patchDraft(source.id, "cookie", event.target.value)}
                          placeholder="留空 = 匿名抓有码；无码/FC2 需要你登录后的 Cookie"
                          spellCheck={false}
                        />
                      </label>
                      <p className="span-2 muted small">
                        JavDB 番号站：列表页给官方封面和番号，详情页给磁力链与体积。已入库的番号会跳过详情页，所以日常抓取只有一两个列表请求。
                      </p>
                    </>
                  );
                }
                if ((source.kind ?? "nyaa") !== "nyaa") {
                  return (
                    <>
                      <label>
                        <span>关键词（* 表示全部）</span>
                        <input
                          value={drafts[source.id]?.keyword ?? ""}
                          onChange={(event) => patchDraft(source.id, "keyword", event.target.value)}
                          placeholder={source.kind === "apibay" ? "porn / JAV / FC2" : "* / JAV / FC2"}
                          spellCheck={false}
                        />
                      </label>
                      <label>
                        <span>接口地址</span>
                        <input
                          value={drafts[source.id]?.url ?? source.url}
                          onChange={(event) => patchDraft(source.id, "url", event.target.value)}
                          spellCheck={false}
                        />
                      </label>
                      <p className="span-2 muted small">
                        {source.kind === "knaben"
                          ? "Knaben 是聚合索引（1337x / TPB / TokyoTosho 等），分类在 params.categories 里，5001000 = XXX / Video。"
                          : source.kind === "apibay"
                            ? "The Pirate Bay 的关键词检索接口，cat=500 是成人分类。"
                            : "通用 RSS：条目里带磁力或 infoHash 就能收。"}
                      </p>
                    </>
                  );
                }
                const parsed = parseSourceUrl(drafts[source.id]?.url ?? source.url);
                if (!parsed) {
                  return (
                    <label className="span-2">
                      <span>站点分类</span>
                      <span className="muted small">
                        这个地址不是 sukebei 的 RSS，分类/过滤只能手改地址。
                      </span>
                    </label>
                  );
                }
                return (
                  <>
                    <label>
                      <span>站点分类</span>
                      <select
                        value={parsed.cat}
                        onChange={(event) =>
                          void pickForSource(source.id, event.target.value, parsed.filter || "0", parsed.q)
                        }
                      >
                        {(cats?.categories ?? [])
                          .filter((item) => item.id !== "0_0")
                          .map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.label}
                            </option>
                          ))}
                      </select>
                    </label>
                    <label>
                      <span>过滤</span>
                      <select
                        value={parsed.filter}
                        onChange={(event) =>
                          void pickForSource(source.id, parsed.cat, event.target.value, parsed.q)
                        }
                      >
                        {(cats?.filters ?? []).map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.name}
                          </option>
                        ))}
                      </select>
                    </label>
                  </>
                );
              })()}
              {(source.kind ?? "nyaa") === "nyaa" ? (
                <label className="span-2">
                  <span>RSS 地址</span>
                  <input
                    value={drafts[source.id]?.url ?? source.url}
                    onChange={(event) => patchDraft(source.id, "url", event.target.value)}
                    spellCheck={false}
                  />
                </label>
              ) : null}
            </div>
          </div>
        ))}
        {items.length === 0 ? <p className="muted small">还没有订阅源，点右上角添加。</p> : null}
      </div>

      <div className="form-grid">
        <label>
          <span>轮询间隔（秒）</span>
          <input
            type="number"
            min={60}
            max={86400}
            value={interval}
            onChange={(event) => onInterval(Number(event.target.value))}
          />
          <em>所有源共用，最小 60 秒</em>
        </label>
        <label>
          <span>番号站刷新间隔（秒）</span>
          <input
            type="number"
            min={1800}
            max={86400}
            step={600}
            value={javdbInterval}
            onChange={(event) => onJavdbInterval(Number(event.target.value))}
          />
          <em>JavDB 单独节奏，默认 3600（1 小时）；低于 1800 会被钳住，太频繁会被站点风控</em>
        </label>
        <label>
          <span>番号站只收这年后的片</span>
          <select
            value={javdbMinYear}
            onChange={(event) => onJavdbMinYear(Number(event.target.value))}
          >
            <option value={0}>不限（站点怎么排就怎么收）</option>
            <option value={2022}>2022 年及以后</option>
            <option value={2024}>2024 年及以后</option>
            <option value={2025}>2025 年及以后</option>
            <option value={2026}>2026 年及以后</option>
          </select>
          <em>JavDB 的「最新」按最近更新排，老片被补种/中字会重新顶上来；设了年份就在列表阶段丢掉，连详情页都不请求</em>
        </label>
        <label>
          <span>封面请求间隔（秒）</span>
          <input
            type="number"
            min={0.5}
            max={30}
            step={0.5}
            value={delay}
            onChange={(event) => onDelay(Number(event.target.value))}
          />
          <em>同一站点相邻两次请求的间隔，避免打扰源站</em>
        </label>
        <label>
          <span>封面并发</span>
          <input
            type="number"
            min={1}
            max={6}
            value={workers}
            onChange={(event) => onWorkers(Number(event.target.value))}
          />
          <em>同时抓几张封面，2~3 张时冷启动时间减半</em>
        </label>
        <label>
          <span>种子库目标条数</span>
          <input
            type="number"
            min={0}
            max={5000}
            step={50}
            value={maxItems}
            onChange={(event) => onMaxItems(Number(event.target.value))}
          />
          <em>0 = 只抓 RSS（每源最新 75 条）；填 300 就会用列表页往回补齐到 300 条</em>
        </label>
      </div>
    </section>
  );
}
