import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { AuthStatus, SmartSelected } from "./types";
import { clock } from "./format";
import type { Health, SettingsMap, Torrent } from "./types";
import { DownloadsPage } from "./components/DownloadsPage";
import { FeedPage } from "./components/FeedPage";
import { WatchlistPage } from "./components/WatchlistPage";
import { LoginPage } from "./components/LoginPage";
import { FirstRunSetupPage } from "./components/FirstRunSetupPage";

// 详情弹窗、订阅规则、设置页只在用到时才下载对应 chunk：
// 首屏只留种子库需要的代码，弱网下能早一点看到列表。
const DetailModal = lazy(() =>
  import("./components/DetailModal").then((mod) => ({ default: mod.DetailModal })),
);
const RulesPage = lazy(() =>
  import("./components/RulesPage").then((mod) => ({ default: mod.RulesPage })),
);
const SettingsPage = lazy(() =>
  import("./components/SettingsPage").then((mod) => ({ default: mod.SettingsPage })),
);
import { ErrorBoundary, Menu, ToastHost, useToast } from "./ui";
import { OversizeConfirm, type OversizeConfirmData } from "./components/OversizeConfirm";
import { sendOutcomeFromError } from "./downloadErrors";
import { resetSmartStore } from "./smart";

type Tab = "feed" | "watch" | "downloads" | "rules" | "settings";

/** 下载成功后对列表做的就地补丁：只改这一张卡，不重拉列表（否则滚动位置会被重置）。 */
export type DownloadPatch = {
  infohash: string;
  status: string;
  code_key?: string | null;
  deferred?: boolean;
  at: number;
};

function Shell() {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>(() => {
    const value = new URLSearchParams(window.location.search).get("tab");
    return value === "downloads" || value === "rules" || value === "settings" || value === "watch"
      ? value
      : "feed";
  });
  const [blur, setBlur] = useState(false);
  const [pageSize, setPageSize] = useState(48);
  const [settings, setSettings] = useState<SettingsMap>({});
  // 设置页有未保存改动时，切 tab / 关页面都要拦一下
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [health, setHealth] = useState<Health | null>(null);
  const [selected, setSelected] = useState<Torrent | null>(null);
  // 与种子库卡片同一已提交来源视图上下文；旧响应缺 source_view 时详情仍沿用列表口径。
  const [selectedSourceView, setSelectedSourceView] = useState<boolean | undefined>(undefined);
  // 已成功提交的列表来源 ID（混合/全库为 undefined）；详情按该来源重新请求 DTO。
  const [selectedSourceId, setSelectedSourceId] = useState<number | undefined>(undefined);
  // 详情弹窗里的「上一条/下一条」需要知道当前列表顺序
  const [navList, setNavList] = useState<Torrent[]>([]);
  // FeedPage 把「当前列表 / 续页能力」挂上来，详情翻到末尾时自动接下一页
  const feedApi = useRef<{ list: () => Torrent[]; loadMore: () => Promise<void>; hasMore: () => boolean } | null>(null);
  const [busy, setBusy] = useState<Set<string>>(new Set());
  // v2026-12-23r：手动发送遇到 >10 GiB 时的二次确认
  const [oversize, setOversize] = useState<{ data: OversizeConfirmData; busy?: boolean; error?: string } | null>(null);
  const oversizeRetry = useRef<((token: string) => Promise<void>) | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const [justAdded, setJustAdded] = useState<string | null>(null);
  // 智能下载结果跳下载页：带 hash 定位 qB 任务；n 自增让同一点击也能重新生效
  const [downloadFocus, setDownloadFocus] = useState<{ hash: string; request_id?: string; tab?: "live" | "deferred" | "history"; n: number } | null>(null);
  // 详情弹窗里点标签：关掉弹窗，把 tag 交给 FeedPage（n 每次自增，重复点同一个也生效）
  const [tagJump, setTagJump] = useState<{ tag: string; n: number } | null>(null);
  const [workPropJump, setWorkPropJump] = useState<{ token: string; sourceId?: number; n: number } | null>(null);
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  // 作品级关注：集合用于卡片/弹窗状态，未读计数用于导航角标（0 不显示红点）
  const [followedCodes, setFollowedCodes] = useState<Set<string>>(new Set());
  const [watchUnread, setWatchUnread] = useState(0);
  const watchSeq = useRef(0);
  const refreshWatch = useCallback(() => {
    const id = ++watchSeq.current;
    Promise.all([api.watchCodes(), api.watchUnread()])
      .then(([codes, unread]) => {
        if (id !== watchSeq.current) return;
        setFollowedCodes(new Set(codes.codes));
        setWatchUnread(unread.events || 0);
      })
      .catch(() => undefined);
  }, []);
  const toggleFollow = useCallback(
    async (codeKey: string) => {
      const key = String(codeKey || "").toUpperCase();
      if (!key) return;
      try {
        if (followedCodes.has(key)) {
          if (!window.confirm(`取消关注 ${key}？历史版本、已下载和发送记录都会保留。`)) return;
          await api.watchUnfollow(key);
          toast("ok", "已取消关注；历史与下载记录保留");
        } else {
          const out = await api.watchFollow(key);
          toast("ok", out.created ? "已关注：新版本/新来源会进入「我的关注」" : "已经关注这个作品");
        }
        refreshWatch();
      } catch (err) {
        toast("err", (err as Error).message);
      }
    },
    [followedCodes, refreshWatch, toast],
  );
  useEffect(() => {
    if (!auth || (auth.required && (!auth.authenticated || auth.setup_required))) {
      setFollowedCodes(new Set());
      setWatchUnread(0);
      return;
    }
    refreshWatch();
  }, [auth, refreshWatch]);
  // 记住每个 tab 的滚动位置：切回来还在原处，不会跳回顶部
  const scrollMem = useRef<Record<string, number>>({});

  // 登录用户切换时清掉内存里的发送状态，避免跨用户显示上一位的结果。
  useEffect(() => {
    resetSmartStore();
  }, [auth?.user]);

  const go = useCallback(
    (next: Tab) => {
      if (next === tab) return;
      if (tab === "settings" && settingsDirty && !window.confirm("设置还没保存，确定离开？")) {
        return;
      }
      scrollMem.current[tab] = window.scrollY;
      setTab(next);
      if (tab === "settings") setSettingsDirty(false);
      requestAnimationFrame(() => window.scrollTo(0, scrollMem.current[next] ?? 0));
    },
    [tab, settingsDirty],
  );

  const openDownloads = useCallback(
    (infohash?: string) => {
      setDownloadFocus((prev) => ({ hash: infohash || "", n: (prev?.n ?? 0) + 1 }));
      go("downloads");
    },
    [go],
  );

  const openDeferred = useCallback(
    (infohash: string) => {
      setDownloadFocus((prev) => ({ hash: infohash || "", tab: "deferred", n: (prev?.n ?? 0) + 1 }));
      go("downloads");
    },
    [go],
  );

  const openSendHistory = useCallback(
    (requestId?: string) => {
      setDownloadFocus((prev) => ({ hash: "", request_id: requestId || "", tab: "history", n: (prev?.n ?? 0) + 1 }));
      go("downloads");
    },
    [go],
  );

  const goDownloads = useCallback(() => {
    setDownloadFocus(null);
    go("downloads");
  }, [go]);

  // 当前 tab 也写进 URL，刷新后不会跳回种子库
  useEffect(() => {
    const names: Record<Tab, string> = {
      feed: "种子库",
      watch: "我的关注",
      downloads: "下载任务",
      rules: "订阅规则",
      settings: "设置",
    };
    document.title = `${names[tab]} · Suk`;
  }, [tab]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (tab === "feed") params.delete("tab");
    else params.set("tab", tab);
    const query = params.toString();
    window.history.replaceState(
      null,
      "",
      `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`,
    );
  }, [tab]);
  const [total, setTotal] = useState<number | null>(null);
  const feedSourceEpochRef = useRef(0);
  const handleFeedSourceChange = useCallback(() => {
    feedSourceEpochRef.current += 1;
    setTotal(null);
    oversizeRetry.current = null;
    setOversize(null);
  }, []);



  useEffect(() => {
    // 首屏那份 health 由 /api/bootstrap 一起带回来，这里只负责后续轮询
    const load = () =>
      api
        .health()
        .then(setHealth)
        .catch(() => undefined);
    // 标签页在后台时不轮询，切回来立刻补一次
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, 30000);
    const onVisible = () => {
      if (document.visibilityState === "visible") void load();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  useEffect(() => {
    // 一次拿全：要不要登录 + 健康状态 + 设置。原来是三个独立请求，
    // 而且 settings 要等 auth 回来才敢发（否则先吃一串 401）。
    let cancelled = false;
    api
      .bootstrap()
      .then(({ auth: state, health: data, settings: values }) => {
        if (cancelled) return;
        setAuth(state);
        setHealth(data);
        if (values && Object.keys(values).length) {
          setSettings(values);
          if (typeof values["ui.blur"] === "boolean") setBlur(values["ui.blur"]);
          if (typeof values["ui.page_size"] === "number") setPageSize(values["ui.page_size"]);
        }
      })
      .catch(() => {
        if (cancelled) return;
        setAuth({
          required: true,
          authenticated: false,
          username: "admin",
          user: null,
          has_password: true,
          setup_required: false,
        });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const [patch, setPatch] = useState<DownloadPatch | null>(null);

  const download = useCallback(
    async (
      item: Torrent,
      opts?: { source_id?: number; evidence_rev?: string },
    ): Promise<import("./downloadErrors").SendOutcome> => {
      const requestEpoch = feedSourceEpochRef.current;
      setBusy((prev) => new Set(prev).add(item.infohash));
      try {
        if (item.deferred) {
          // 普通发送入口绝不隐式改走候补复检：旧候补可能已过期/已复核，
          // 复检必须由用户在候补工作台显式操作。
          const message = "该版本已在候补队列；普通发送不会自动复检或重复登记。请到下载任务 → 候补查看，或重新选择版本。";
          toast("err", message);
          return { kind: "confirmed_not_sent", message };
        }
        // 发送必须带用户在版本面板选中的来源与证据版本；只有一条启用来源时
        // 旧调用方（卡片/详情）才允许回退到该唯一来源。多来源未选择时传空，
        // 由后端返回 source_required，绝不替用户猜。
        const enabledOpts = (item.source_options ?? []).filter((o) => o.enabled);
        const unique = enabledOpts.length === 1 ? enabledOpts[0] : undefined;
        const sourceId =
          opts?.source_id ??
          unique?.source_id ??
          (item.evidence_source === "source" ? item.source_id ?? undefined : undefined);
        const evidenceRev =
          opts?.evidence_rev ?? unique?.evidence_rev ?? (item.evidence_rev || undefined);
        const result = await api.download(item.infohash, {
          source_id: sourceId,
          evidence_rev: evidenceRev,
        });
        if (result.status === "confirmation_required" && result.confirmation_token && result.selected) {
          // >10 GiB：服务端核验后返回一次性 token；此时尚未提交，等用户明确确认
          if (feedSourceEpochRef.current !== requestEpoch) {
            return { kind: "confirmed_not_sent", message: "来源已切换，未提交；请在新来源重新选择版本" };
          }
          const sel = result.selected;
          const retry = async (token: string) => {
            if (feedSourceEpochRef.current !== requestEpoch) return;
            setOversize((prev) => (prev ? { ...prev, busy: true, error: "" } : prev));
            try {
              const res2 = await api.download(item.infohash, {
                source_id: sourceId,
                evidence_rev: evidenceRev,
                confirmation_token: token,
              });
              if (res2.status === "confirmation_required" && res2.confirmation_token && res2.selected) {
                if (feedSourceEpochRef.current !== requestEpoch) return;
                const s2 = res2.selected;
                setOversize({
                  data: {
                    from: "manual", infohash: s2.infohash, code: item.code ?? undefined, title: item.title,
                    source_id: s2.source_id, source_name: s2.source_name, size_bytes: s2.size_bytes,
                    evidence_rev: s2.evidence_rev, confirmation_token: res2.confirmation_token,
                    expires_at: res2.expires_at, target: res2.target, checked_at: Math.floor(Date.now() / 1000),
                  },
                });
                return;
              }
              const label2 = res2.name?.slice(0, 40) ?? item.title.slice(0, 40);
              toast("ok", res2.already ? res2.reason ?? `已在 qBittorrent 中：${label2}` : `已发送到 qBittorrent：${label2}`);
              setPatch({
                infohash: item.infohash,
                status: "added",
                code_key: item.code_key ?? null,
                at: Date.now(),
              });
              setJustAdded(item.infohash);
              window.setTimeout(() => setJustAdded(null), 2400);
              setOversize(null);
            } catch (err2) {
              if (feedSourceEpochRef.current !== requestEpoch) return;
              const msg2 = err2 instanceof Error ? err2.message : "发送失败";
              setOversize((prev) => (prev ? { ...prev, busy: false, error: msg2 } : prev));
            }
          };
          oversizeRetry.current = retry;
          setOversize({
            data: {
              from: "manual", infohash: sel.infohash, code: item.code ?? undefined, title: item.title,
              source_id: sel.source_id, source_name: sel.source_name, size_bytes: sel.size_bytes,
              evidence_rev: sel.evidence_rev, confirmation_token: result.confirmation_token,
              expires_at: result.expires_at, target: result.target,
              checked_at: Math.floor(Date.now() / 1000),
            },
          });
          return { kind: "confirmed_not_sent", message: "超过默认 10 GiB，等待再次确认后才会发送" };
        }
        const label = result.name?.slice(0, 40) ?? item.title.slice(0, 40);
        toast(
          "ok",
          result.already
            ? result.reason ?? `已在 qBittorrent 中：${label}`
            : `已发送到 qBittorrent：${label}`,
        );
        // 只给这张卡打补丁：以前这里 bump refreshToken，会触发 loadFirst()，
        // 列表被截回第一页、页面高度骤降，浏览器把滚动位置钳回去——就是"点下载页面跳一下"。
        setPatch({
          infohash: item.infohash,
          status: "added",
          code_key: item.code_key ?? null,
          at: Date.now(),
        });
        // 加完立刻高亮这张卡，让"到底加没加进去"一眼可见
        setJustAdded(item.infohash);
        window.setTimeout(() => setJustAdded(null), 2400);
        return result.already
          ? { kind: "already_present", message: result.reason ?? label }
          : { kind: "sent", message: label };
      } catch (err) {
        // 立即发送失败绝不自动登记候补：只有用户在版本面板明确点「等待此种可用」
        // 才会写入授权记录。这里只按后端机器码显示下一步，不改卡片状态。
        const outcome = sendOutcomeFromError(err);
        toast("err", outcome.message ?? (err as Error).message);
        if (outcome.kind === "sent" || outcome.kind === "already_present") return outcome;
        return { ...outcome, message: outcome.message };
      } finally {
        setBusy((prev) => {
          const next = new Set(prev);
          next.delete(item.infohash);
          return next;
        });
      }
    },
    [toast],
  );

  const smartDone = useCallback((selected: SmartSelected) => {
    // 只按服务端实际选中的精确 hash 打补丁；分组代表版本不因此标成已发送。
    setPatch({
      infohash: selected.infohash,
      status: "added",
      code_key: selected.code_key || null,
      at: Date.now(),
    });
    setJustAdded(selected.infohash);
    window.setTimeout(() => setJustAdded(null), 2400);
  }, []);

  const applySettings = (values: SettingsMap) => {
    setSettings(values);
    if (typeof values["ui.blur"] === "boolean") setBlur(values["ui.blur"]);
    if (typeof values["ui.page_size"] === "number") setPageSize(values["ui.page_size"]);
    setRefreshToken((value) => value + 1);
  };

  const feedOk = health?.feed?.last_ok ?? null;
  const feedError = health?.feed?.last_error ?? null;
  const intervalSec = health?.worker?.interval_sec ?? 600;
  const workerAlive = health?.worker?.feed?.alive;
  // SUK_WORKERS=0 的开发实例本来就不抓取，别一直挂「同步已停摆」的黄条
  const devMode = health?.workers === false;
  const ageSec = feedOk ? Math.max(0, Math.round(Date.now() / 1000 - feedOk)) : null;
  const stale =
    Boolean(feedOk) && !devMode && (workerAlive === false || (ageSec ?? 0) > intervalSec * 2.5);

  const syncNow = async () => {
    try {
      const result = await api.refresh();
      toast(result.ok ? "ok" : "err", result.ok ? `已同步，新增 ${result.new} 条` : "同步失败");
      setRefreshToken((value) => value + 1);
      api.health().then(setHealth).catch(() => undefined);
    } catch (err) {
      toast("err", (err as Error).message);
    }
  };

  if (!auth) {
    // 还不知道要不要登录，先别挂载业务页面，否则会先打一串 401
    return (
      <div className="lock">
        <div className="lock-card">
          <span className="logo">S</span>
          <p className="muted small">正在连接…</p>
        </div>
      </div>
    );
  }

  if (auth.required && !auth.authenticated) {
    return (
      <LoginPage
        onDone={async (username) => {
          let state: AuthStatus;
          try {
            state = await api.authStatus();
          } catch {
            // 状态接口临时失败时先按已登录处理，后续请求会再次给出真实状态
            state = { ...auth, authenticated: true, user: username, setup_required: false };
          }
          setAuth(state);
          // 默认凭据还没换过：先停在首次安全设置页，别去拉业务数据
          if (state.required && state.setup_required) return;
          setRefreshToken((value) => value + 1);
          api.health().then(setHealth).catch(() => undefined);
          // 登录前 bootstrap 里没有 settings（后端不给未登录的请求发），这里补一次
          api
            .settings()
            .then(({ settings: values }) => {
              setSettings(values);
              if (typeof values["ui.blur"] === "boolean") setBlur(values["ui.blur"]);
              if (typeof values["ui.page_size"] === "number") setPageSize(values["ui.page_size"]);
            })
            .catch(() => undefined);
        }}
      />
    );
  }

  if (auth.required && auth.authenticated && auth.setup_required) {
    return (
      <FirstRunSetupPage
        onDone={(username) => {
          setAuth({
            ...auth,
            authenticated: true,
            username,
            user: username,
            setup_required: false,
          });
          setRefreshToken((value) => value + 1);
          api.health().then(setHealth).catch(() => undefined);
          api
            .settings()
            .then(({ settings: values }) => {
              setSettings(values);
              if (typeof values["ui.blur"] === "boolean") setBlur(values["ui.blur"]);
              if (typeof values["ui.page_size"] === "number") setPageSize(values["ui.page_size"]);
            })
            .catch(() => undefined);
        }}
      />
    );
  }

  return (
    <div className="app">
      <a className="skip-link" href="#main">
        跳到内容
      </a>
      <header className="topbar">
        <button type="button" className="brand" onClick={() => go("feed")} aria-label="回到种子库">
          <span className="logo">S</span>
          <div>
            <strong>Suk</strong>
            <span className="muted small">视频种子索引</span>
          </div>
        </button>

        <nav className="tabs" aria-label="主导航">
          <button className={tab === "feed" ? "active" : ""} aria-current={tab === "feed" ? "page" : undefined} onClick={() => go("feed")}>
            种子库
            <span
              className="count"
              title={total === null && health?.db.total != null ? "全库种子总数（当前来源结果等待或失败时的回退值）" : undefined}
            >
              {total !== null ? total : health?.db.total != null ? `全库 ${health.db.total}` : 0}
            </span>
          </button>
          <button className={tab === "watch" ? "active" : ""} aria-current={tab === "watch" ? "page" : undefined} onClick={() => go("watch")}>
            我的关注
            {watchUnread > 0 ? <span className="count count-unread" aria-label={`${watchUnread} 个未读更新`}>{watchUnread}</span> : null}
          </button>
          <button className={tab === "downloads" ? "active" : ""} aria-current={tab === "downloads" ? "page" : undefined} onClick={goDownloads}>
            下载任务
          </button>
          <button className={tab === "rules" ? "active" : ""} aria-current={tab === "rules" ? "page" : undefined} onClick={() => go("rules")}>
            订阅规则
          </button>
          <button className={tab === "settings" ? "active" : ""} aria-current={tab === "settings" ? "page" : undefined} onClick={() => go("settings")}>
            设置
          </button>
        </nav>

        <div className="topbar-right">
          <span className={`sync-pill${feedError || stale ? " is-bad" : feedOk ? " is-ok" : ""}`}>
            <span className={`status-dot ${feedError || stale ? "bad" : feedOk ? "ok" : ""}`} />
            <span className="muted small">
              {feedError
                ? "订阅异常"
                : devMode
                  ? "开发模式 · 不抓取"
                  : stale
                    ? `同步已停 ${Math.round((ageSec ?? 0) / 60)} 分钟`
                    : feedOk
                      ? `同步于 ${clock(feedOk)}`
                      : "等待同步"}
            </span>
          </span>
          <Menu title="更多操作">
            <button type="button" className="menu-item" onClick={() => setBlur((value) => !value)}>
              <span>{blur ? "取消封面遮罩" : "模糊封面"}</span>
              <kbd>{blur ? "已开" : "已关"}</kbd>
            </button>
            {auth.required ? (
              <button
                type="button"
                className="menu-item"
                onClick={async () => {
                  await api.logout().catch(() => undefined);
                  setAuth({ ...auth, authenticated: false, user: null });
                }}
              >
                <span>退出登录</span>
                <kbd>{auth.user ?? auth.username}</kbd>
              </button>
            ) : null}
          </Menu>
        </div>
      </header>

      {stale ? (
        <div className="banner">
          <span>
            后台轮询已停摆（上次成功同步 {Math.round((ageSec ?? 0) / 60)} 分钟前，间隔 {intervalSec}s）。
            新种子不会自己进来，点右侧手动拉一次，或看后端日志 <code>data/logs/suk.log</code>。
          </span>
          <button className="ghost-btn" onClick={syncNow}>
            立即同步
          </button>
        </div>
      ) : null}

      <main id="main">
        <ErrorBoundary key={tab} label="页面">
        {/* 常驻挂载：切走再回来时列表、已加载页数和滚动位置都还在，不用重新拉一遍 */}
        <div className={tab === "feed" ? "" : "pane-hidden"}>
          <FeedPage
            justAdded={justAdded}
            patch={patch}
            blur={blur}
            pageSize={pageSize}
            onFeedApi={(api) => {
              feedApi.current = api;
            }}
            onOpen={(item, list, sourceView, sourceId) => {
              setNavList(list && list.length > 1 ? list : [item]);
              setSelectedSourceView(sourceView);
              setSelectedSourceId(sourceId);
              setSelected(item);
            }}
            onDownload={download}
            onSmartDone={smartDone}
            onGoDownloads={openDownloads}
            onGoDeferred={openDeferred}
            busy={busy}
            refreshToken={refreshToken}
            onStats={setTotal}
            onSourceChange={handleFeedSourceChange}
            tagJump={tagJump}
            workPropJump={workPropJump}
            active={tab === "feed"}
            user={auth?.user ?? null}
            onGoSendHistory={openSendHistory}
            followedCodes={followedCodes}
            onToggleFollow={(key) => void toggleFollow(key)}
          />
        </div>

        {tab === "watch" ? (
          <WatchlistPage
            active={tab === "watch"}
            blur={blur}
            onDownload={download}
            busy={busy}
            onGoFeed={() => go("feed")}
            onFollowChanged={refreshWatch}
          />
        ) : null}

        {tab === "downloads" ? (
          <DownloadsPage
            active={tab === "downloads"}
            blur={blur}
            focus={downloadFocus}
            onGoFeed={() => go("feed")}
            onViewQbit={openDownloads}
          />
        ) : null}

        {tab === "rules" ? (
          <Suspense fallback={<div className="page"><p className="muted">加载订阅规则…</p></div>}>
            <RulesPage />
          </Suspense>
        ) : null}
        {tab === "settings" ? (
          <Suspense fallback={<div className="page"><p className="muted">加载设置…</p></div>}>
            <SettingsPage onSaved={applySettings} onDirtyChange={setSettingsDirty} />
          </Suspense>
        ) : null}
        </ErrorBoundary>
      </main>

      {/* 手机上顶部标签栏换成底部固定导航，拇指够得着 */}
      <nav className="bottom-nav" aria-label="主导航">
        <button className={tab === "feed" ? "active" : ""} aria-current={tab === "feed" ? "page" : undefined} onClick={() => go("feed")}>
          <span className="bn-icon">▦</span>
          种子库
        </button>
        <button className={tab === "watch" ? "active" : ""} aria-current={tab === "watch" ? "page" : undefined} onClick={() => go("watch")}>
          <span className="bn-icon">♥</span>
          关注
          {watchUnread > 0 ? <span className="count count-unread">{watchUnread}</span> : null}
        </button>
        <button className={tab === "downloads" ? "active" : ""} aria-current={tab === "downloads" ? "page" : undefined} onClick={goDownloads}>
          <span className="bn-icon">↓</span>
          下载
        </button>
        <button className={tab === "rules" ? "active" : ""} aria-current={tab === "rules" ? "page" : undefined} onClick={() => go("rules")}>
          <span className="bn-icon">⚡</span>
          规则
        </button>
        <button className={tab === "settings" ? "active" : ""} aria-current={tab === "settings" ? "page" : undefined} onClick={() => go("settings")}>
          <span className="bn-icon">⚙</span>
          设置
        </button>
      </nav>

      {selected ? (
        <Suspense fallback={null}>
        <DetailModal
          item={selected}
          blur={blur}
          busy={busy.has(selected.infohash)}
          sourceView={selectedSourceView}
          sourceId={selectedSourceId}
          onClose={() => { setSelected(null); setSelectedSourceId(undefined); }}
          onDownload={download}
          onGoSendHistory={(requestId) => {
            setSelected(null);
            setSelectedSourceId(undefined);
            openSendHistory(requestId);
          }}
          onTagClick={(tag) => {
            setSelected(null);
            setTagJump((prev) => ({ tag, n: (prev?.n ?? 0) + 1 }));
            go("feed");
          }}
          onWorkPropClick={(role, propertyId) => {
            setSelected(null);
            setWorkPropJump((prev) => ({
              token: `${role}:${propertyId}`,
              sourceId: selected.source_id ?? undefined,
              n: (prev?.n ?? 0) + 1,
            }));
            go("feed");
          }}
          index={Math.max(0, navList.findIndex((x) => x.infohash === selected.infohash))}
          total={navList.length}
          onPrev={
            navList.findIndex((x) => x.infohash === selected.infohash) > 0
              ? () => {
                  const i = navList.findIndex((x) => x.infohash === selected.infohash);
                  setSelected(navList[i - 1]);
                }
              : undefined
          }
          onNext={() => {
            const i = navList.findIndex((x) => x.infohash === selected.infohash);
            if (i >= 0 && i < navList.length - 1) {
              setSelected(navList[i + 1]);
              return;
            }
            // 已经翻到已加载的最后一条：先把下一页拉进来，再继续
            const api = feedApi.current;
            if (!api || !api.hasMore()) return;
            void api.loadMore().then(async () => {
              // 等 React 把新一页渲染出来，itemsRef 才是新列表
              await new Promise((resolve) =>
                requestAnimationFrame(() => requestAnimationFrame(() => resolve(null))),
              );
              const list = api.list();
              setNavList(list);
              const j = list.findIndex((x) => x.infohash === selected.infohash);
              if (j >= 0 && j + 1 < list.length) setSelected(list[j + 1]);
            });
          }}
          onViewed={(infohash) => {
            setNavList((list) =>
              list.map((x) => (x.infohash === infohash ? { ...x, viewed: true } : x)),
            );
          }}
        />
        </Suspense>
      ) : null}

      {oversize ? (
        <OversizeConfirm
          data={oversize.data}
          busy={oversize.busy}
          error={oversize.error}
          onCancel={() => {
            oversizeRetry.current = null;
            setOversize(null);
          }}
          onConfirm={() => {
            const retry = oversizeRetry.current;
            if (!retry) return;
            void retry(oversize.data.confirmation_token);
          }}
        />
      ) : null}

      <footer className="foot">
        <span>
          数据来自 sukebei.nyaa.si · 仅索引 RSS 元数据
          {settings["qbit.url"] ? ` · ${String(settings["qbit.url"])}` : ""}
        </span>
      </footer>
    </div>
  );
}

export default function App() {
  return (
    <ToastHost>
      <Shell />
    </ToastHost>
  );
}
