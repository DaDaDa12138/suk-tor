import { useCallback, useEffect, useState } from "react";
import { api, downloadCodesCsv } from "../api";
import { bytes, clock, dateTime } from "../format";
import type {
  TranslateInfo,
  CategoryList,
  JavdbStatus,
  MaintenanceResult,
  MaintenanceStats,
  ProbeResult,
  SettingsMap,
  Source,
  SourceKind,
  SourcePreset,
  DownloadedCodeList,
  IngestSkip,
  DuplicateList,
} from "../types";
import { Spinner, useToast } from "../ui";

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

type Form = {
  url: string;
  username: string;
  password: string;
  apiKey: string;
  trackers: string;
  savepath: string;
  category: string;
  tags: string;
  startPaused: boolean;
  onlyVideo: boolean;
  dropSmallVideos: boolean;
  smallVideoMb: number;
  maxActive: number;
  globalLimit: number;
  interval: number;
  maxItems: number;
  javdbInterval: number;
  javdbMinYear: number;
  delay: number;
  workers: number;
  blur: boolean;
  pageSize: number;
  retainDays: number;
  galleryOn: boolean;
  galleryMax: number;
  notifyOn: boolean;
  notifyNew: boolean;
  notifyDone: boolean;
  webhook: string;
  telegram: string;
  bark: string;
};

const EMPTY: Form = {
  url: "http://127.0.0.1:8080",
  username: "admin",
  password: "",
  apiKey: "",
  trackers: "",
  savepath: "",
  category: "suk",
  tags: "suk",
  startPaused: false,
  onlyVideo: true,
  dropSmallVideos: true,
  smallVideoMb: 200,
  maxActive: 0,
  globalLimit: 0,
  interval: 600,
  maxItems: 0,
  javdbInterval: 10800,
  javdbMinYear: 0,
  delay: 2,
  workers: 3,
  blur: true,
  pageSize: 48,
  retainDays: 0,
  galleryOn: true,
  galleryMax: 10,
  notifyOn: false,
  notifyNew: true,
  notifyDone: true,
  webhook: "",
  telegram: "",
  bark: "",
};

function fromSettings(settings: SettingsMap): Form {
  const str = (key: string, fallback = "") => {
    const value = settings[key];
    return typeof value === "string" ? value : fallback;
  };
  const num = (key: string, fallback: number) => {
    const value = settings[key];
    return typeof value === "number" ? value : fallback;
  };
  const bool = (key: string, fallback: boolean) => {
    const value = settings[key];
    return typeof value === "boolean" ? value : fallback;
  };
  return {
    url: str("qbit.url", EMPTY.url),
    username: str("qbit.username", EMPTY.username),
    password: "",
    savepath: str("qbit.savepath"),
    category: str("qbit.category", EMPTY.category),
    tags: str("qbit.tags", EMPTY.tags),
    startPaused: bool("qbit.start_paused", false),
    onlyVideo: bool("qbit.only_video", true),
    dropSmallVideos: bool("qbit.drop_small_videos", true),
    smallVideoMb: num("qbit.small_video_mb", 200),
    maxActive: num("qbit.max_active", 0),
    globalLimit: num("qbit.global_dl_limit", 0),
    interval: num("feed.interval_sec", 600),
    maxItems: num("feed.max_items", 0),
    javdbInterval: num("feed.javdb_interval_sec", 10800),
    javdbMinYear: num("feed.javdb_min_year", 0),
    delay: num("cover.delay_sec", 2),
    workers: num("cover.workers", 3),
    blur: bool("ui.blur", true),
    pageSize: num("ui.page_size", 48),
    retainDays: num("db.retain_days", 0),
    galleryOn: bool("gallery.enabled", true),
    galleryMax: num("gallery.max_images", 10),
    apiKey: "",
    trackers: str("qbit.trackers"),
    notifyOn: bool("notify.enabled", false),
    notifyNew: bool("notify.on_new", true),
    notifyDone: bool("notify.on_done", true),
    webhook: str("notify.webhook"),
    telegram: str("notify.telegram"),
    bark: str("notify.bark"),
  };
}

export function SettingsPage({
  onSaved,
}: {
  onSaved: (settings: SettingsMap) => void;
}) {
  const toast = useToast();
  const [form, setForm] = useState<Form>(EMPTY);
  const [passwordSet, setPasswordSet] = useState(false);
  const [apiKeySet, setApiKeySet] = useState(false);
  const [account, setAccount] = useState("admin");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [probe, setProbe] = useState<ProbeResult | null>(null);
  const [testing, setTesting] = useState(false);
  const [notifyProbe, setNotifyProbe] = useState<string>("");

  useEffect(() => {
    api
      .settings()
      .then(({ settings }) => {
        setForm(fromSettings(settings));
        setApiKeySet(Boolean(settings["qbit.api_key_set"]));
        setAccount(String(settings["auth.username"] ?? "admin"));
        setPasswordSet(Boolean(settings["qbit.password_set"]));
      })
      .catch((err: Error) => toast("err", err.message))
      .finally(() => setLoading(false));
  }, [toast]);

  const set = <K extends keyof Form>(key: K, value: Form[K]) =>
    setForm((prev) => ({ ...prev, [key]: value }));

  const save = async () => {
    setSaving(true);
    try {
      const patch: SettingsMap = {
        "qbit.url": form.url,
        "qbit.username": form.username,
        "qbit.savepath": form.savepath,
        "qbit.category": form.category,
        "qbit.tags": form.tags,
        "qbit.start_paused": form.startPaused,
        "qbit.only_video": form.onlyVideo,
        "qbit.drop_small_videos": form.dropSmallVideos,
        "qbit.small_video_mb": form.smallVideoMb,
        "qbit.max_active": form.maxActive,
        "qbit.global_dl_limit": form.globalLimit,
        "feed.interval_sec": form.interval,
        "feed.max_items": form.maxItems,
        "feed.javdb_interval_sec": form.javdbInterval,
        "feed.javdb_min_year": form.javdbMinYear,
        "cover.delay_sec": form.delay,
        "cover.workers": form.workers,
        "ui.blur": form.blur,
        "ui.page_size": form.pageSize,
        "db.retain_days": form.retainDays,
        "gallery.enabled": form.galleryOn,
        "gallery.max_images": form.galleryMax,
        "notify.enabled": form.notifyOn,
        "notify.on_new": form.notifyNew,
        "notify.on_done": form.notifyDone,
        "notify.webhook": form.webhook,
        "notify.telegram": form.telegram,
        "notify.bark": form.bark,
      };
      if (form.password.trim()) patch["qbit.password"] = form.password.trim();
      if (form.apiKey.trim()) patch["qbit.api_key"] = form.apiKey.trim();
    patch["qbit.trackers"] = form.trackers;
      const result = await api.saveSettings(patch);
      onSaved(result.settings);
      set("password", "");
      set("apiKey", "");
      setPasswordSet(Boolean(result.settings["qbit.password_set"]));
      setApiKeySet(Boolean(result.settings["qbit.api_key_set"]));
      toast("ok", "设置已保存");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const testQbit = async () => {
    setTesting(true);
    try {
      const result = await api.testQbit({
        url: form.url,
        username: form.username,
        ...(form.password.trim() ? { password: form.password.trim() } : {}),
      });
      setProbe(result);
      toast(result.ok ? "ok" : "err", result.ok ? "连接成功" : result.error ?? "连接失败");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setTesting(false);
    }
  };

  const testNotify = async () => {
    setNotifyProbe("发送中…");
    try {
      const result = await api.testNotify();
      if (result.ok) {
        const sent = Object.entries(result.channels ?? {})
          .map(([name, value]) => `${name} ${value.ok ? "✓" : `✗ ${value.detail}`}`)
          .join(" · ");
        setNotifyProbe(`已发送：${sent}`);
      } else {
        setNotifyProbe(`未发送：${result.error ?? result.skipped ?? "没有可用通道"}`);
      }
    } catch (err) {
      setNotifyProbe(`失败：${(err as Error).message}`);
    }
  };

  if (loading) {
    return (
      <div className="page">
        <Spinner label="读取设置…" />
      </div>
    );
  }

  return (
    <div className="page narrow">
      <DiskPanel />

      <section className="panel">
        <header className="panel-head">
          <div>
            <h2>qBittorrent</h2>
            <p className="muted small">
              服务端代理登录，浏览器不直接访问 qBittorrent；密码加密保存在本地数据库。
            </p>
          </div>
          <button className="ghost-btn" onClick={testQbit} disabled={testing}>
            {testing ? "测试中…" : "测试连接"}
          </button>
        </header>

        <div className="form-grid">
          <label>
            <span>WebUI 地址</span>
            <input
              value={form.url}
              onChange={(event) => set("url", event.target.value)}
              placeholder="http://127.0.0.1:8080"
              spellCheck={false}
            />
            <em>包含端口，不要带 /api/v2 后缀</em>
          </label>

          <label>
            <span>用户名</span>
            <input
              value={form.username}
              onChange={(event) => set("username", event.target.value)}
              spellCheck={false}
            />
          </label>

          <label>
            <span>密码</span>
            <input
              type="password"
              value={form.password}
              onChange={(event) => set("password", event.target.value)}
              placeholder={passwordSet ? "已保存，留空则不修改" : "未设置"}
              spellCheck={false}
            />
          </label>

          <label>
            <span>API 密钥（可选）</span>
            <input
              type="password"
              value={form.apiKey}
              onChange={(event) => set("apiKey", event.target.value)}
              placeholder={apiKeySet ? "已保存，留空则不修改" : "qbt_xxx，留空则用上面的用户名密码"}
              spellCheck={false}
            />
            <em>
              qBittorrent 5.2+ 可在「选项 → Web UI → API 密钥」生成；填了就优先用它，不再走登录换 cookie
            </em>
          </label>

          <label className="span-2">
            <span>额外 tracker（可选，每行一个）</span>
            <textarea
              rows={3}
              value={form.trackers}
              onChange={(event) => set("trackers", event.target.value)}
              placeholder={"udp://tracker.example.com:6969/announce\nhttps://tracker.example.org/announce"}
              spellCheck={false}
            />
            <em>
              发送给 qBittorrent 的磁力会带上内置的 10 个公共 tracker；这里填的会追加在后面。
              慢的主因通常是做种数少，不是缺 tracker。
            </em>
          </label>

          <label>
            <span>保存路径</span>
            <input
              value={form.savepath}
              onChange={(event) => set("savepath", event.target.value)}
              placeholder="/data/downloads"
              spellCheck={false}
            />
            <em>qBittorrent 所在主机的绝对路径</em>
          </label>

          <label>
            <span>分类</span>
            <input
              value={form.category}
              onChange={(event) => set("category", event.target.value)}
              placeholder="suk"
              spellCheck={false}
            />
            <em>不存在时自动创建</em>
          </label>

          <label>
            <span>标签</span>
            <input
              value={form.tags}
              onChange={(event) => set("tags", event.target.value)}
              placeholder="suk"
              spellCheck={false}
            />
          </label>
        </div>

        <label className="check">
          <input
            type="checkbox"
            checked={form.startPaused}
            onChange={(event) => set("startPaused", event.target.checked)}
          />
          添加后暂停（stopped 状态，手动开始）
        </label>

        <label className="check">
          <input
            type="checkbox"
            checked={form.onlyVideo}
            onChange={(event) => set("onlyVideo", event.target.checked)}
          />
          只下载视频文件（自动跳过 jpg / url / nfo 等附件，字幕保留）
        </label>

        <label className="check">
          <input
            type="checkbox"
            checked={form.dropSmallVideos}
            onChange={(event) => set("dropSmallVideos", event.target.checked)}
          />
          过滤小体积广告视频（夹在正片里的推广 mp4）
        </label>

        <div className="form-grid">
          <label className="span-2">
            <span>广告视频阈值（MB）</span>
            <input
              className="short"
              type="number"
              min={0}
              max={5000}
              value={form.smallVideoMb}
              onChange={(event) => set("smallVideoMb", Number(event.target.value))}
            />
            <em>同时满足「小于该体积」和「小于最大视频的 2%」才会跳过，避免误伤 FC2 的多段正片；0 = 只按比例</em>
          </label>
        </div>

        <div className="form-grid">
          <label>
            <span>最大同时下载数</span>
            <input
              type="number"
              min={0}
              max={50}
              value={form.maxActive}
              onChange={(event) => set("maxActive", Number(event.target.value))}
            />
            <em>0 = 不修改 qBittorrent 现有设置</em>
          </label>

          <label>
            <span>全局限速（MB/s）</span>
            <input
              type="number"
              min={0}
              step="0.5"
              value={form.globalLimit}
              onChange={(event) => set("globalLimit", Number(event.target.value))}
            />
            <em>0 = 不限速；保存后立即生效</em>
          </label>
        </div>

        {probe ? (
          <div className={`probe ${probe.ok ? "ok" : "bad"}`}>
            {probe.ok ? (
              <>
                <strong>连接正常</strong>
                <span>版本 {probe.version}</span>
                <span>Web API {probe.webapi}</span>
                <span>延迟 {probe.latency_ms} ms</span>
                <span>剩余空间 {bytes(probe.free_space ?? 0)}</span>
                <span>分类 {probe.categories?.length ?? 0} 个</span>
                <span>认证 {probe.auth === "api_key" ? "API 密钥" : "用户名密码"}</span>
              </>
            ) : (
              <>
                <strong>连接失败</strong>
                <span>{probe.error}</span>
              </>
            )}
          </div>
        ) : null}
      </section>

      <MaintenancePanel
        toast={toast}
        retainDays={form.retainDays}
        onRetainDays={(value) => set("retainDays", value)}
        galleryOn={form.galleryOn}
        galleryMax={form.galleryMax}
        onGalleryOn={(value) => set("galleryOn", value)}
        onGalleryMax={(value) => set("galleryMax", value)}
      />

      <SourcesPanel toast={toast} interval={form.interval} delay={form.delay}
        maxItems={form.maxItems} workers={form.workers} javdbInterval={form.javdbInterval}
        onInterval={(value) => set("interval", value)} onDelay={(value) => set("delay", value)}
        onMaxItems={(value) => set("maxItems", value)}
        onJavdbInterval={(value) => set("javdbInterval", value)}
        javdbMinYear={form.javdbMinYear}
        onJavdbMinYear={(value) => set("javdbMinYear", value)}
        onWorkers={(value) => set("workers", value)} />

      <DownloadedCodesPanel toast={toast} />

      <DuplicatesPanel />

      <JavdbPanel toast={toast} />

      <TranslationPanel toast={toast} />

      <AccountPanel toast={toast} username={account} />

      <section className="panel">
        <header className="panel-head">
          <div>
            <h2>界面</h2>
            <p className="muted small">默认遮罩封面，适合公共场合打开。</p>
          </div>
        </header>

        <label className="check">
          <input
            type="checkbox"
            checked={form.blur}
            onChange={(event) => set("blur", event.target.checked)}
          />
          默认模糊封面
        </label>

        <div className="form-grid">
          <label>
            <span>每页数量</span>
            <input
              type="number"
              min={12}
              max={200}
              value={form.pageSize}
              onChange={(event) => set("pageSize", Number(event.target.value))}
            />
          </label>
        </div>
      </section>

      <section className="panel">
        <header className="panel-head">
          <div>
            <h2>通知</h2>
            <p className="muted small">
              新片命中规则、下载完成时推一条。三个通道可任选，留空即跳过。
            </p>
          </div>
          <button className="ghost-btn" onClick={testNotify}>
            发测试通知
          </button>
        </header>

        <label className="check">
          <input
            type="checkbox"
            checked={form.notifyOn}
            onChange={(event) => set("notifyOn", event.target.checked)}
          />
          启用通知
        </label>

        <div className="form-grid">
          <label>
            <span>Webhook</span>
            <input
              value={form.webhook}
              onChange={(event) => set("webhook", event.target.value)}
              placeholder="https://example.com/hook"
              spellCheck={false}
            />
            <em>POST JSON：title / body / kind / ts</em>
          </label>

          <label>
            <span>Telegram</span>
            <input
              value={form.telegram}
              onChange={(event) => set("telegram", event.target.value)}
              placeholder="bot_token|chat_id"
              spellCheck={false}
            />
            <em>token 本身带冒号，用竖线分隔</em>
          </label>

          <label className="span-2">
            <span>Bark</span>
            <input
              value={form.bark}
              onChange={(event) => set("bark", event.target.value)}
              placeholder="https://api.day.app/你的key"
              spellCheck={false}
            />
            {notifyProbe ? <em>{notifyProbe}</em> : null}
          </label>
        </div>

        <label className="check">
          <input
            type="checkbox"
            checked={form.notifyNew}
            onChange={(event) => set("notifyNew", event.target.checked)}
          />
          新片命中时通知
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={form.notifyDone}
            onChange={(event) => set("notifyDone", event.target.checked)}
          />
          下载完成时通知（后台每 60 秒查一次）
        </label>
      </section>

      <div className="save-bar">
        <span className="hint">
          配置保存在本地 SQLite，密码加密后落盘；保存后立即生效。
        </span>
        <button className="primary-btn" onClick={save} disabled={saving}>
          {saving ? "保存中…" : "保存设置"}
        </button>
      </div>
    </div>
  );
}

function SourcesPanel({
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
  toast: (kind: "ok" | "err" | "info", text: string) => void;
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

function DiskPanel() {
  const [stats, setStats] = useState<MaintenanceStats | null>(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    setBusy(true);
    try {
      setStats(await api.maintenance());
    } catch {
      /* 统计失败就保持上一次的数字 */
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 20_000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>磁盘占用</h2>
          <p className="muted small">
            本项目在主机上占的全部空间：数据库、封面、详情图集、日志。设了保留天数时，清理会连图集一起删。
          </p>
        </div>
        <button className="ghost-btn" onClick={() => void load()} disabled={busy}>
          {busy ? "统计中…" : "刷新"}
        </button>
      </header>

      <div className="disk">
        <div className="disk-total">
          <span className="muted small">合计</span>
          <strong>{stats ? bytes(stats.data_bytes) : "读取中…"}</strong>
          {stats ? <code className="muted small">{stats.data_path}</code> : null}
        </div>
        <dl className="disk-parts">
          <div>
            <dt>数据库</dt>
            <dd>{stats ? bytes(stats.db_bytes) : "—"}</dd>
            <em>{stats ? `${stats.rows} 条种子` : ""}</em>
          </div>
          <div>
            <dt>封面</dt>
            <dd>{stats ? bytes(stats.cover_bytes) : "—"}</dd>
            <em>{stats ? `${stats.cover_files} 张` : ""}</em>
          </div>
          <div>
            <dt>图集</dt>
            <dd>{stats ? bytes(stats.gallery_bytes) : "—"}</dd>
            <em>{stats ? `${stats.gallery_files} 张` : ""}</em>
          </div>
          <div>
            <dt>日志</dt>
            <dd>{stats ? bytes(stats.log_bytes) : "—"}</dd>
            <em>{stats ? `${stats.log_files} 个文件` : ""}</em>
          </div>
        </dl>
      </div>
    </section>
  );
}

function MaintenancePanel({
  toast,
  retainDays,
  onRetainDays,
  galleryOn,
  galleryMax,
  onGalleryOn,
  onGalleryMax,
}: {
  toast: (kind: "ok" | "err", message: string) => void;
  retainDays: number;
  onRetainDays: (value: number) => void;
  galleryOn: boolean;
  galleryMax: number;
  onGalleryOn: (value: boolean) => void;
  onGalleryMax: (value: number) => void;
}) {
  const [result, setResult] = useState<MaintenanceResult | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (dryRun: boolean) => {
    setBusy(true);
    try {
      const data = await api.runMaintenance({
        retain_days: retainDays,
        dry_run: dryRun,
        vacuum: !dryRun,
      });
      setResult(data);
      toast("ok", data.skipped ?? (dryRun ? "预览完成" : "清理完成"));
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>数据维护</h2>
          <p className="muted small">
            按保留期清理老种子，同时删掉对应封面并压缩数据库。下过的种子永不自动删。
          </p>
        </div>
        <div className="row-btns">
          <button
            className="ghost-btn"
            title="把标记为「抓取失败 / 无封面」的种子重新排进封面队列"
            onClick={async () => {
              try {
                const data = await api.retryCovers();
                toast(
                  data.requeued ? "ok" : "err",
                  data.requeued ? `已重新排队 ${data.requeued} 张封面` : "没有需要重抓的封面",
                );
              } catch (err) {
                toast("err", (err as Error).message);
              }
            }}
          >
            重抓封面
          </button>
          <button className="ghost-btn" disabled={busy} onClick={() => void run(true)}>
            预览
          </button>
          <button className="primary-btn" disabled={busy} onClick={() => void run(false)}>
            {busy ? "处理中…" : "立即清理"}
          </button>
        </div>
      </header>

      <div className="form-grid">
        <label>
          <span>保留天数</span>
          <input
            type="number"
            min={0}
            max={3650}
            value={retainDays}
            onChange={(event) => onRetainDays(Number(event.target.value))}
          />
          <em>0 = 永久保留（默认）；修改后点底部「保存设置」生效</em>
        </label>

        <label>
          <span>详情图集张数</span>
          <input
            type="number"
            min={1}
            max={30}
            value={galleryMax}
            disabled={!galleryOn}
            onChange={(event) => onGalleryMax(Number(event.target.value))}
          />
          <em>每个种子最多抓几张（1..30）；图集按需抓，只在打开详情时下载</em>
        </label>
      </div>

      <label className="check">
        <input
          type="checkbox"
          checked={galleryOn}
          onChange={(event) => onGalleryOn(event.target.checked)}
        />
        抓取详情图集（会占用额外磁盘，关闭后不再抓新的）
      </label>

      {result ? (
        <div className={`probe ${result.ok ? "ok" : "bad"}`}>
          {result.skipped ? (
            <span>{result.skipped}</span>
          ) : (
            <>
              <strong>{result.dry_run ? "预览" : "已清理"}</strong>
              <span>命中 {result.candidates} 条</span>
              <span>删除 {result.deleted} 条</span>
              <span>封面 {result.removed_files} 张</span>
              <span>释放 {bytes(result.freed_bytes)}</span>
              <span>{result.vacuumed ? "已压缩" : "未压缩"}</span>
            </>
          )}
        </div>
      ) : null}
    </section>
  );
}

function AccountPanel({
  toast,
  username,
}: {
  toast: (kind: "ok" | "err" | "info", text: string) => void;
  username: string;
}) {
  const [user, setUser] = useState(username);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => setUser(username), [username]);

  const submit = async () => {
    if (next.length < 6) {
      toast("err", "新密码至少 6 位");
      return;
    }
    if (next !== confirm) {
      toast("err", "两次输入的新密码不一致");
      return;
    }
    setBusy(true);
    try {
      const result = await api.changePassword(current, next, user.trim());
      toast("ok", result.relogin ? "账号已更新，请重新登录" : "账号已更新");
      setCurrent("");
      setNext("");
      setConfirm("");
      if (result.relogin) {
        // 改了密码或用户名，旧会话立刻失效，直接回登录页最省事
        await api.logout().catch(() => undefined);
        window.setTimeout(() => window.location.reload(), 600);
      }
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>账号安全</h2>
          <p className="muted small">
            登录用的用户名和密码。默认是 admin / adminadmin，第一次部署后建议立刻改掉。
          </p>
        </div>
        <button
          className="ghost-btn"
          onClick={async () => {
            await api.logout().catch(() => undefined);
            window.location.reload();
          }}
        >
          退出登录
        </button>
      </header>

      <div className="form-grid">
        <label>
          <span>用户名</span>
          <input value={user} onChange={(event) => setUser(event.target.value)} spellCheck={false} />
          <em>改用户名也要填当前密码</em>
        </label>
        <label>
          <span>当前密码</span>
          <input
            type="password"
            value={current}
            autoComplete="current-password"
            onChange={(event) => setCurrent(event.target.value)}
          />
        </label>
        <label>
          <span>新密码</span>
          <input
            type="password"
            value={next}
            autoComplete="new-password"
            placeholder="至少 6 位"
            onChange={(event) => setNext(event.target.value)}
          />
        </label>
        <label>
          <span>确认新密码</span>
          <input
            type="password"
            value={confirm}
            autoComplete="new-password"
            onChange={(event) => setConfirm(event.target.value)}
          />
        </label>
      </div>

      <div className="row-btns">
        <button
          className="primary-btn"
          disabled={busy || !current || !next}
          onClick={submit}
        >
          {busy ? "保存中…" : "保存账号"}
        </button>
      </div>
    </section>
  );
}

function JavdbPanel({ toast }: { toast: (kind: "ok" | "err" | "info", text: string) => void }) {
  const [status, setStatus] = useState<JavdbStatus | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.javdbStatus().then(setStatus).catch(() => undefined);
  }, []);

  useEffect(load, [load]);
  useEffect(() => {
    if (status?.username && !username) setUsername(status.username);
  }, [status, username]);

  async function signIn() {
    if (!username.trim() || !password) {
      toast("err", "请先填写 JavDB 账号和密码");
      return;
    }
    setBusy(true);
    try {
      const out = await api.javdbLogin(username.trim(), password);
      setPassword("");
      toast("ok", `登录成功，已写入 ${out.sources_updated} 个 JavDB 源（试了 ${out.attempts} 次验证码）`);
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "登录失败");
    } finally {
      setBusy(false);
    }
  }

  async function verify() {
    setBusy(true);
    try {
      const out = await api.javdbCheck();
      if (out.ok) toast("ok", `Cookie 有效（无码分类能打开，${out.boxes} 个条目）`);
      else toast("err", out.error || "Cookie 已失效");
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "检查失败");
    } finally {
      setBusy(false);
    }
  }

  async function forget() {
    setBusy(true);
    try {
      await api.javdbClear();
      toast("ok", "已清除 JavDB 账号与 Cookie");
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "清除失败");
    } finally {
      setBusy(false);
    }
  }

  const age = status?.cookie_age;
  const ageText = age == null ? "还没有" : age < 3600 ? `${Math.round(age / 60)} 分钟前` : `${(age / 3600).toFixed(1)} 小时前`;

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>JavDB 账号</h2>
          <p className="muted small">
            无码、FC2、标签页这些分类要登录才看得到。填账号密码，服务端会自动过图形验证码拿 Cookie，
            之后每 6 小时检查一次、失效就重登，不用手动粘贴。
            抓取已改为串行（每跳 2.5 秒、单轮最多 60 个详情页），避免再次触发站点风控。
          </p>
        </div>
      </header>

      {status?.banned ? (
        <p className="sibling-hint">
          ⚠ 这个账号已被 JavDB 判定为「User has been baned」：抓取会暂停，24 小时内不再自动登录。
          换一个账号登录即可恢复；Cookie 也可以先用「手动粘贴」兜底。
        </p>
      ) : null}

      <div className="form-grid">
        <label>
          <span>账号（用户名或邮箱）</span>
          <input value={username} onChange={(event) => setUsername(event.target.value)} placeholder="javdb 用户名" spellCheck={false} />
        </label>
        <label>
          <span>密码</span>
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder={status?.cookie_set ? "已保存，留空则不变" : "javdb 密码"}
            autoComplete="current-password"
          />
        </label>
      </div>

      <div className="row-btns">
        <button className="primary-btn" onClick={signIn} disabled={busy}>
          {busy ? "处理中…" : status?.cookie_set ? "重新登录" : "登录并抓取 Cookie"}
        </button>
        <button className="ghost-btn" onClick={verify} disabled={busy || !status?.cookie_set}>测试 Cookie</button>
        <button className="ghost-btn" onClick={forget} disabled={busy || !status?.cookie_set}>清除</button>
      </div>

      <p className="muted small">
        Cookie：{status?.cookie_set ? `已保存 · ${ageText}更新` : "未保存"}
        {status?.last?.error ? ` · 上次失败：${status.last.error}` : ""}
        {status?.last?.ok ? ` · 上次登录成功（${status.last.attempts} 次过码）` : ""}
      </p>
    </section>
  );
}

function TranslationPanel({
  toast,
}: {
  toast: (kind: "ok" | "err" | "info", text: string) => void;
}) {
  const [info, setInfo] = useState<TranslateInfo | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [provider, setProvider] = useState("oneshot");
  const [target, setTarget] = useState("zh-Hans");
  const [endpoint, setEndpoint] = useState("");
  const [batch, setBatch] = useState(20);
  const [delay, setDelay] = useState(1);
  const [fallback, setFallback] = useState(true);
  const [busy, setBusy] = useState(false);
  const [sample, setSample] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(() => {
    api
      .translateStatus()
      .then((data) => {
        setInfo(data);
        const st = data.status;
        setEnabled(st.enabled);
        setProvider(st.provider);
        setTarget(st.target);
        setEndpoint(st.endpoint);
        setBatch(st.batch);
        setDelay(st.delay);
        setFallback((st.fallback ?? []).length > 0);
      })
      .catch(() => undefined);
  }, []);

  useEffect(load, [load]);

  async function save() {
    setBusy(true);
    try {
      await api.saveSettings({
        "translate.enabled": enabled,
        "translate.provider": provider,
        "translate.target": target,
        "translate.endpoint": endpoint.trim(),
        "translate.batch": batch,
        "translate.delay_sec": delay,
        "translate.fallback": fallback ? "mymemory,google" : "",
      });
      toast("ok", "翻译设置已保存");
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setBusy(true);
    try {
      const out = await api.translateTest();
      if (out.ok) {
        setSample({ ok: true, text: `${out.source} → ${out.result}（${out.ms} ms）` });
        toast("ok", "翻译通道正常");
      } else {
        setSample({ ok: false, text: out.error ?? "翻译失败" });
        toast("err", out.error ?? "翻译失败");
      }
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "翻译失败");
    } finally {
      setBusy(false);
    }
  }

  async function runAll() {
    setBusy(true);
    try {
      const out = await api.translateRun();
      toast("ok", `已排队 ${out.queued} 条，后台慢慢翻`);
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "排队失败");
    } finally {
      setBusy(false);
    }
  }

  const st = info?.status;
  const worker = info?.worker;

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>标题翻译</h2>
          <p className="muted small">
            抓到的标题大多是日文/英文，这里用 DeepL 的免密钥通道翻成中文，卡片上中文当主标题、原文留在下面一行。
            通道走服务端，不需要 API key；也可以指向自建的 DLX / DeepLX-Serverless 端点。
            上游挂了会自动切到 MyMemory / Google，全挂才暂停。
          </p>
        </div>
      </header>

      {st ? (
        <p className="muted small">
          已翻译 {st.done} · 待翻译 {st.pending} · 跳过 {st.skip} · 失败 {st.failed} · 放弃 {st.giveup}
          {worker ? ` · 队列 ${worker.queued}` : ""}
          {st.paused ? " · 已暂停（连续失败，10 分钟后自动重试）" : ""}
          {st.cooling?.length
            ? ` · ${st.cooling.map((c) => `${c.provider} 冷却 ${c.seconds}s`).join("、")}`
            : ""}
          {st.last?.at ? ` · 上次 ${st.last.ok ? "成功" : "失败"}` : ""}
        </p>
      ) : null}

      <div className="form-grid">
        <label>
          <span>启用</span>
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
        </label>
        <label>
          <span>通道</span>
          <select value={provider} onChange={(e) => setProvider(e.target.value)}>
            {(info?.providers ?? [{ key: "oneshot", label: "DeepL 免密钥（直连）" }]).map((item) => (
              <option key={item.key} value={item.key}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>目标语言</span>
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            {(info?.targets ?? [{ key: "zh-Hans", label: "简体中文" }]).map((item) => (
              <option key={item.key} value={item.key}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>每批条数</span>
          <input
            type="number"
            min={1}
            max={50}
            value={batch}
            onChange={(e) => setBatch(Number(e.target.value))}
          />
        </label>
        <label>
          <span>批间隔（秒）</span>
          <input
            type="number"
            min={0.2}
            max={10}
            step={0.2}
            value={delay}
            onChange={(e) => setDelay(Number(e.target.value))}
          />
        </label>
        <label className="span-2">
          <span>端点</span>
          <input
            value={endpoint}
            onChange={(e) => setEndpoint(e.target.value)}
            placeholder="https://oneshot-free.www.deepl.com/v1/translate"
          />
        </label>
        <label className="span-2">
          <span>上游失败时自动切换备用通道</span>
          <span className="check tight">
            <input type="checkbox" checked={fallback} onChange={(e) => setFallback(e.target.checked)} />
            <em>顺序 MyMemory → Google（都不需要 key）；刚失败的通道冷却 10 分钟</em>
          </span>
        </label>
      </div>

      {sample ? (
        <div className="preview-box">
          <p className={sample.ok ? "preview-result" : "preview-result err"}>{sample.text}</p>
        </div>
      ) : null}

      <div className="row-btns">
        <button className="primary-btn" disabled={busy} onClick={() => void save()}>
          保存翻译设置
        </button>
        <button className="ghost-btn" disabled={busy} onClick={() => void test()}>
          测试翻译
        </button>
        <button className="ghost-btn" disabled={busy} onClick={() => void runAll()}>
          立即翻译全部
        </button>
      </div>
    </section>
  );
}

/** 重复番号总览：多版本番号、以及「同一个文件发了两遍」的行数。 */
function DuplicatesPanel() {
  const [data, setData] = useState<DuplicateList | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    api
      .duplicates(8)
      .then((res) => {
        if (alive) setData(res);
      })
      .catch((err: Error) => {
        if (alive) setError(err.message);
      });
    return () => {
      alive = false;
    };
  }, []);

  const summary = data?.summary;

  return (
    <section className="panel">
      <h3>重复番号</h3>
      <p className="muted small">
        一个番号常有 4K / 1080p / 中字几个真不同版本，这是应该的；但两个站把<b>同一个文件</b>各发一遍时，
        体积差不到 1%，封面和译文都不必存两份。
      </p>

      {error ? <p className="error">{error}</p> : null}
      {!summary && !error ? <Spinner label="统计中…" /> : null}

      {summary ? (
        <>
          <div className="rules">
            <div>
              <b>{summary.codes}</b> 个番号有多个版本，共 <b>{summary.rows}</b> 条种子，其中{" "}
              <b>{summary.same_file_rows}</b> 条与别的行是<b>同一份文件</b>（按体积桶认出来的）
            </div>
          </div>

          {data && data.items.length > 0 ? (
            <div className="rules">
              {data.items.map((row) => (
                <div key={row.code_key} className="rule dup-row">
                  <div className="dup-head">
                    <b>{row.code ?? row.code_key}</b>
                    <span className="muted small">
                      {row.rows} 条 · {row.payloads} 份文件
                    </span>
                  </div>
                  <div className="muted small">
                    {bytes(row.bytes)} · 最多 ▲ {row.seeders}
                    {row.rows > row.payloads ? ` · 其中 ${row.rows - row.payloads} 条重复` : ""}
                  </div>
                </div>
              ))}
            </div>
          ) : null}

          <p className="muted small">
            同一份文件的封面已经合成一份（硬链接，`/covers/…` 的 URL 全部照旧）；抓新封面时会先看兄弟行有没有现成的，
            有就直接复用，不再重复下载。
          </p>
        </>
      ) : null}
    </section>
  );
}

function DownloadedCodesPanel({ toast }: { toast: (kind: "ok" | "err" | "info", text: string) => void }) {
  const [list, setList] = useState<DownloadedCodeList | null>(null);
  const [skips, setSkips] = useState<IngestSkip[]>([]);
  const [query, setQuery] = useState("");
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [skipOn, setSkipOn] = useState(true);
  const [skipDays, setSkipDays] = useState(30);

  const load = useCallback(async (q: string) => {
    try {
      setList(await api.downloadedCodes(q));
    } catch (err) {
      toast("err", (err as Error).message);
    }
  }, [toast]);

  useEffect(() => {
    void load("");
    void api.downloadedSkips(10).then((r) => setSkips(r.items)).catch(() => undefined);
    void api.settings().then((r) => {
      setSkipOn(r.settings["feed.skip_downloaded"] !== false);
      setSkipDays(Number(r.settings["feed.skip_log_days"] ?? 30));
    }).catch(() => undefined);
  }, [load]);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    try {
      await work();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const add = () => run(async () => {
    const code = draft.trim();
    if (!code) return;
    const res = await api.addDownloadedCode(code);
    setDraft("");
    toast("ok", `已加入台账：${res.code}`);
    await load(query);
  });

  const unblock = (key: string, code: string) => run(async () => {
    await api.removeDownloadedCode(key);
    toast("ok", `${code} 已解除，下次抓取会重新收录`);
    await load(query);
  });

  const unblockAll = () => run(async () => {
    const res = await api.unblockAllCodes();
    toast("ok", `已解除 ${res.unblocked} 个番号`);
    await load(query);
  });

  const exportCsv = () => run(async () => {
    await downloadCodesCsv();
    toast("ok", "CSV 已导出");
  });

  const saveSkip = () => run(async () => {
    await api.saveSettings({ "feed.skip_downloaded": skipOn, "feed.skip_log_days": skipDays });
    toast("ok", "已保存");
  });

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>已下载番号</h2>
          <p className="muted small">
            只记番号（如 SSIS-858）。抓取时遇到台账里的番号，连详情页都不请求，也不会入库、不会显示。
          </p>
        </div>
      </header>

      <div className="row-between">
        <div className="muted small">
          台账 {list?.total ?? 0} 条 · 正在挡 {list?.blocked ?? 0} 个番号
        </div>
        <div className="row-btns">
          <button className="ghost-btn" onClick={() => void exportCsv()} disabled={busy}>导出 CSV</button>
          <button className="ghost-btn" onClick={() => void unblockAll()} disabled={busy || !list?.blocked}>全部解除</button>
        </div>
      </div>

      <div className="form-grid">
        <label>
          手动加入番号
          <input value={draft} placeholder="SSIS-858 / FC2-PPV-5004007" onChange={(e) => setDraft(e.target.value)} />
        </label>
        <label>
          搜索台账
          <input
            value={query}
            placeholder="番号关键词"
            onChange={(e) => { setQuery(e.target.value); void load(e.target.value); }}
          />
        </label>
      </div>
      <div className="row-btns">
        <button className="primary-btn" onClick={() => void add()} disabled={busy || !draft.trim()}>加入台账</button>
      </div>

      {list && list.items.length > 0 ? (
        <div className="rules">
          {list.items.slice(0, 12).map((row) => (
            <div className="rule" key={row.code_key}>
              <div className="rule-head">
                <strong>{row.code}</strong>
                <span className={`chip ${row.blocked ? "chip-warn" : "chip-code"}`}>
                  {row.blocked ? "拦截中" : "已解除"}
                </span>
                <span className="muted small">{row.times} 次 · {row.status}</span>
                <span className="muted small">
                  {row.last_at ? dateTime(row.last_at) : ""}
                </span>
                <button className="ghost-btn small" onClick={() => void unblock(row.code_key, row.code)} disabled={busy || !row.blocked}>
                  解除
                </button>
              </div>
              {row.title ? <div className="muted small">{row.title}</div> : null}
            </div>
          ))}
        </div>
      ) : (
        <p className="muted small">台账里还没有番号。下载任意种子后会自动记一条。</p>
      )}
      {list && list.items.length > 12 ? (
        <p className="muted small">只显示前 12 条（共 {list.total} 条）——用上面的搜索框筛选，或导出 CSV 看全部。</p>
      ) : null}

      <h4>最近跳过的抓取</h4>
      {skips.length > 0 ? (
        <div className="hits">
          {skips.map((row, index) => (
            <div className="hit" key={`${row.code_key}-${row.infohash}-${index}`}>
              <span className="chip chip-code">{row.code || row.code_key}</span>
              <span className="hit-title">{row.title}</span>
              <span className="muted small">{row.source_name || "?"} · {clock(row.seen_at)}</span>
            </div>
          ))}
        </div>
      ) : (
        <p className="muted small">还没有跳过记录。</p>
      )}

      <div className="form-grid">
        <label className="span-2">
          抓取时跳过已下载番号
          <span className="check tight">
            <input type="checkbox" checked={skipOn} onChange={(e) => setSkipOn(e.target.checked)} />
            开启（关掉后会把下过的番号重新抓回来）
          </span>
        </label>
        <label>
          跳过记录保留天数
          <input
            type="number"
            min={0}
            max={3650}
            value={skipDays}
            onChange={(e) => setSkipDays(Number(e.target.value))}
          />
        </label>
      </div>
      <div className="row-btns">
        <button className="ghost-btn" onClick={() => void saveSkip()} disabled={busy}>保存跳过设置</button>
      </div>
    </section>
  );
}
