import { useEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { asset } from "../api";
import type { Torrent } from "../types";
import { bytes, compactDateTime, dateTime, formatEvidenceTime, issueTimeOf, relative, workReleaseOf } from "../format";
import { siteRankOf } from "../siteRank";
import { codeLabel } from "./VersionsModal";
import {
  isSmartBusy,
  smartBadgeText,
  smartCanRetry,
  smartCompactLine,
  smartError,
  smartLimited,
  smartMayHaveSubmitted,
  smartMaxLabel,
  smartRetryLabel,
  smartResultLine,
  smartStageText,
  smartSuccess,
  smartTarget,
  useSmart,
} from "../smart";

/**
 * v2026-12-23w：≤640px 时来源选择器是「底部浮层」（position: fixed）。
 * 但它挂在卡片里，卡片的 hover transform 与 .feed-block 的 contain: layout 都会
 * 成为 fixed 的包含块，卡片 overflow: hidden 再把下半截裁掉 —— 320px 下
 * 「查看来源证据详情」按钮点不到。窄屏改挂到 body，fixed 才真正相对视口。
 */
function PickerPortal({ children }: { children: ReactNode }) {
  const [narrow, setNarrow] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia("(max-width: 640px)");
    const sync = () => setNarrow(mq.matches);
    sync();
    mq.addEventListener?.("change", sync);
    return () => mq.removeEventListener?.("change", sync);
  }, []);
  if (!narrow || typeof document === "undefined") return <>{children}</>;
  return createPortal(children, document.body);
}

export type DownloadBadge = { badge: string; button: string; hint: string; soft?: boolean; disabled?: boolean; pending?: boolean };

/**
 * 「已添加」不只表示"正在下载"：下完了、乃至后来从 qBittorrent 里删掉，
 * 都要继续标出来，否则用户清理完任务列表就分不清哪些下过了。
 */
/** 没封面的种子（外站源基本都是）：用 infohash 生成一块稳定的渐变色砖，避免整屏灰块。 */
function tileGradient(infohash: string): string {
  const seed = parseInt(infohash.slice(0, 6) || "0", 16) || 0;
  const hue = seed % 360;
  return `linear-gradient(155deg, hsl(${hue} 42% 19%) 0%, hsl(${(hue + 36) % 360} 38% 11%) 100%)`;
}

export function downloadBadge(item: {
  downloaded: boolean;
  /** v2026-12-23r 双层语义：精确当前版本的下载状态 */
  download_state?: string | null;
  exact_downloaded?: boolean;
  same_code_history?: {
    exists?: boolean;
    count?: number;
    current_hash_in_history?: boolean;
    last_at?: number | null;
    ambiguous?: boolean;
  } | null;
  download_status?: string | null;
  download_finished_at?: number | null;
  download_progress?: number | null;
  code_downloaded?: boolean;
  code_status?: string | null;
  deferred?: boolean;
}): DownloadBadge | null {
  if (item.deferred) {
    return {
      badge: "⏳ 候补已登记",
      button: "查看候补",
      hint: "已登记到待发送 / 种子候补，保留原 infohash；点此打开「下载任务 → Suk 待发送」并按 hash 定位；复检/发送仍由候补工作台按既有授权与保护执行",
      disabled: false,
      pending: true,
    };
  }
  const progress = item.download_progress ?? 0;
  const state = item.download_state || "";
  if (state) {
    // v2026-12-23r：主状态只说「当前版本」，同番号其它版本历史另见卡片软提示。
    if (state === "completed") {
      return {
        badge: "✓ 当前版本已完成",
        button: "再次下载",
        hint: "当前这个版本已经下载完成（只按同一 hash，不含同番号其它版本）；点一下可以再发一次",
      };
    }
    if (state === "removed") {
      return {
        badge: "↻ 当前版本曾添加后移除",
        button: "再次下载",
        hint: "当前这个版本曾送入 qBittorrent，任务后来被移除；点一下可以再发一次",
      };
    }
    if (state === "active") {
      if (item.download_status === "stalled") {
        return {
          badge: "⚠ 当前版本已停滞",
          button: "再次发送",
          hint: "qBittorrent 报告该任务长时间无进度（只读状态，不会自动暂停或删除）；点一下可把此版本再次发送",
        };
      }
      return {
        badge: progress > 0 ? `⬇ 当前版本进行中 ${Math.floor(progress * 100)}%` : "⬇ 当前版本进行中",
        button: "下载中",
        hint: "qBittorrent 正在下载当前这个版本，点一下可以再发一次",
      };
    }
    if (state === "added") {
      return {
        badge: "✓ 当前版本已添加",
        button: "再次下载",
        hint: "当前这个版本已在 qBittorrent 里；点一下可以再发一次",
      };
    }
    if (state === "unknown") {
      return {
        badge: "? 当前版本状态未确认",
        button: "再次下载",
        hint: "当前版本的发送结果未确认（可能是异常中断）；请先查看下载任务，再决定是否重发",
        soft: true,
      };
    }
    // never：当前版本没有下载记录，同番号历史由卡片下方的软提示说明
    return null;
  }
  // 兼容旧数据（没有 download_state 字段）：保留原有单层徽章
  const done = item.download_status === "completed" || progress >= 0.999;
  if (item.download_status === "stalled") {
    return {
      badge: "⚠ 已停滞",
      button: "再次发送",
      hint: "qBittorrent 报告该任务长时间无进度（只读状态，不会自动暂停或删除）；点一下可把此版本再次发送",
    };
  }
  if (!item.downloaded) {
    // 自己没下过，但同番号的别的版本下过——半透明标一下，避免重复下载。
    // qB 下完会自动删任务，所以不能只看 download_log，还要看番号台账。
    if (!item.code_downloaded && item.code_status !== "completed") return null;
    return {
      badge: item.code_status === "completed" || item.code_downloaded ? "⚠ 同番号已下过" : "⚠ 同番号下过",
      button: "仍要下载",
      hint: "这个番号的其它版本已经下载过，别重复下",
      soft: true,
    };
  }
  if (item.download_status === "removed") {
    // 任务已被 qB 清掉：finished_at 或进度 100% 都算下完，否则只能说「添加过」。
    return done || item.download_finished_at
      ? { badge: "✓ 已下载过", button: "再次下载", hint: "下载过，任务已从 qBittorrent 移除" }
      : { badge: "✓ 已添加过", button: "再次下载", hint: "加过，任务已从 qBittorrent 移除" };
  }
  if (done) {
    return { badge: "✓ 已下载", button: "✓ 已下载", hint: "已经下载完成，点一下可以再发一次" };
  }
  if (progress > 0) {
    return {
      badge: `⬇ ${Math.floor(progress * 100)}%`,
      button: "下载中",
      hint: "qBittorrent 正在下载，点一下可以再发一次",
    };
  }
  return { badge: "✓ 已添加", button: "✓ 已添加", hint: "已在 qBittorrent 里，点一下可以再发一次" };
}

export function TorrentCard({
  item,
  blur,
  busy,
  onOpen,
  onDownload,
  onCode,
  flash,
  lang = "zh",
  siteView = false,
  sort,
  discover = false,
  priority = false,
  allVersions = false,
  onSmart,
  onGoDownloads,
  onGoSendHistory,
  onViewDeferred,
  onRefresh,
  refreshDisabled = false,
  followed = false,
  onToggleFollow,
  onPickSource,
  pickedSourceId,
  onOpenHistory,
  onOpenRelations,
  onOpenWorkbench,
}: {
  item: Torrent;
  blur: boolean;
  busy: boolean;
  onOpen: (item: Torrent) => void;
  onDownload: (item: Torrent, opts?: { source_id?: number; evidence_rev?: string }) => void;
  onCode?: (item: Torrent) => void;
  flash?: boolean;
  lang?: "zh" | "src";
  siteView?: boolean;
  /** 当前列表实际生效的排序（用于区分主动 first_seen / date 回退/新发现分组） */
  sort?: string;
  /** 当前已提交结果是否处于新发现视图；旧列表保留期间不随新选择提前变化 */
  discover?: boolean;
  /** 首屏前几张：图片提前抓、不延迟解码 */
  priority?: boolean;
  /** 全版本视图：只展示本条 hash 自身属性，不混入同番号推荐 */
  allVersions?: boolean;
  /** 一键智能下载：由服务端核验候选、实测做种并只提交一个精确 hash */
  onSmart?: (item: Torrent, mode: "work" | "exact") => void;
  /** 跳到下载页并按 hash 定位 qB 任务 */
  onGoDownloads?: (infohash?: string) => void;
  onGoSendHistory?: (requestId?: string) => void;
  /** 跳到下载页的 Suk 待发送并按 hash 定位候补记录 */
  onViewDeferred?: (infohash: string) => void;
  /** 筛选范围失效时让列表按当前条件重新加载 */
  onRefresh?: () => void;
  /** 列表来源尚未确认或加载失败时，禁用会触发列表刷新的入口 */
  refreshDisabled?: boolean;
  /** 已关注这个番号（关注是作品级，不是种子收藏） */
  followed?: boolean;
  onToggleFollow?: (codeKey: string) => void;
  /** v2026-12-23r：按卡片选择来源（只影响当前卡片的发送来源，不改全局 feed 来源筛选） */
  onPickSource?: (item: Torrent, sourceId: number) => void;
  pickedSourceId?: number;
  onOpenHistory?: (item: Torrent) => void;
  onOpenRelations?: (item: Torrent) => void;
  /** v2026-12-23aa：打开该来源的作品资料工作台（只读本地库） */
  onOpenWorkbench?: (item: Torrent, sourceId: number, sourceKind?: string) => void;
}) {
  const [revealed, setRevealed] = useState(false);
  const [imgLoaded, setImgLoaded] = useState(false);
  // 文件被清理脚本换掉/维护任务删掉时，浏览器会拿着旧 URL 404；
  // 显示破图标比显示占位块更像「坏了」，这里兜一层。
  const [imgFailed, setImgFailed] = useState(false);

  const masked = blur && !revealed;
  const rec = allVersions ? null : item.recommended_version || null;
  const res = allVersions ? item.quality_label || null : rec?.quality_label || null;
  const titleSource = rec && rec.infohash !== item.infohash ? rec : item;
  const translationStatus = titleSource.translation_status || titleSource.title_zh_status || "";
  const originalTitle =
    (rec && rec.infohash !== item.infohash
      ? rec.title_original || rec.work_title || rec.title
      : item.title_original || item.title) || "";
  const translatedTitle = lang !== "src" ? titleSource.title_zh || "" : "";
  const showZh = lang !== "src" && Boolean(translatedTitle);
  const pendingZh = lang !== "src" && !translatedTitle && (translationStatus === "pending" || !translationStatus);
  const relations = item.source_relations ?? [];
  const relTotal = Math.max(item.source_relations_total ?? 0, relations.length);
  const [srcOpen, setSrcOpen] = useState(false);
  const pickedRel =
    relations.find((r) => r.source_id === pickedSourceId) ??
    relations.find((r) => r.selected) ??
    relations[0];
  // v2026-12-23t：主状态只讲当前 hash；其它版本/台账/身份歧义用可点开的软提示。
  const historyHint = (() => {
    const ambiguous = item.ambiguous ?? item.same_code_history?.ambiguous ?? item.identity?.status === "ambiguous";
    if (ambiguous) {
      return {
        text: "身份待核实",
        title: "番号身份尚未核验（歧义）；只读下载历史不会自动合并其它别名，点此查看",
        soft: true,
      };
    }
    if (item.ledger_only || item.unknown_hash_history) {
      return {
        text: "仅历史台账·版本未核实",
        title: "本地台账有同番号记录但没有可核验的版本 hash；点此查看只读历史",
        soft: true,
      };
    }
    const others = item.known_other_hash_count ?? item.same_code_history?.count ?? 0;
    if (others > 0) {
      return {
        text: `有其它版本记录（${others}）`,
        title: "同番号其它版本有下载历史（只读本地台账，不触 qB）；点此查看",
        soft: false,
      };
    }
    return null;
  })();
  const dl = downloadBadge(item);
  const target = smartTarget(item, allVersions);
  const smart = useSmart(target.key);
  const smartBusy = isSmartBusy(smart);
  const smartResult = smart?.result;
  const smartOk = smartSuccess(smartResult);
  const smartFail = Boolean(smartResult && !smartOk && !smartBusy);
  const smartInProgress = Boolean(smartBusy && smart?.status === "in_progress");
  const smartRequestId = smartResult?.request_id || smart?.requestId || "";
  const smartSelectedHash = smartOk ? smartResult?.selected?.infohash || "" : "";
  const deferredPending = Boolean(item.deferred);
  const exactBlocked =
    target.mode === "exact"
      ? !item.code_key
        ? "无番号，无法下载此版本"
        : item.evidence_source === "missing"
          ? "当前来源已不包含这个种子"
          : item.size_conflict
            ? "同一种子在不同来源的大小记录冲突"
            : item.eligible === false
              ? item.reason_text || "当前版本不符合发送条件"
              : ""
      : "";
  const manualAgain = Boolean(item.downloaded) && !deferredPending;
  const issueTime = issueTimeOf(item);
  const timeConflict = issueTime.conflict;
  // 首次发现只用当前视图的时间：来源视图用该来源的 first_at，绝不回退到全局值。
  const firstSeen = item.first_seen || 0;
  const workRelease = workReleaseOf(item);
  const workReleaseDate = workRelease?.date || "";
  const work = item.work || null;
  const workProps = work?.properties ?? [];
  const firstProp = (role: string) => workProps.find((p) => p.role === role)?.name || "";
  const workLine = work
    ? [
        work.duration_min != null ? `${work.duration_min} 分钟` : "",
        firstProp("director") ? `导演 ${firstProp("director")}` : "",
        firstProp("star") ? `演员 ${firstProp("star")}` : "",
      ].filter(Boolean).join(" · ")
    : "";
  const groupTime = item.group_time_at && item.group_time_at > 0 ? item.group_time_at : 0;
  const groupKind = item.group_time_kind || "";
  const groupPrecision = item.group_time_precision || "unknown";
  const discoverMode = Boolean(discover) || groupKind === "discovered";
  const siteRank = siteRankOf(item, siteView);
  // 分组时间来自同组某条版本；只有能确认它属于当前条目的同一来源上下文时才沿用条目语义。
  // 全局混合视图里 group_time_hash 指向别的版本时，DTO 没有 group_time_source，不猜发布/分享。
  const groupUsesItemContext =
    item.source_view === true || !item.group_time_hash || item.group_time_hash === item.infohash;
  const groupMatchedIssue =
    groupKind === "source_published" && groupUsesItemContext ? issueTime : null;
  const groupSemantic =
    groupKind === "discovered"
      ? "discovered"
      : groupKind === "first_seen"
        ? "first_seen"
        : groupKind === "source_published"
          ? groupMatchedIssue?.kind === "javbus_share" && groupMatchedIssue.timestamp > 0
            ? "javbus_share"
            : groupMatchedIssue?.kind === "torrent_published" && groupMatchedIssue.timestamp > 0
              ? "source_published"
              : "source_published_unknown"
          : "unknown";
  const shownTime = groupTime || issueTime.timestamp || firstSeen;
  const shownKind = groupTime
    ? discoverMode ? "discovered" : groupSemantic
    : issueTime.timestamp
      ? issueTime.kind
      : "first_seen";
  const isProxy = shownKind !== "source_published" && shownKind !== "javbus_share";
  // 日期/分钟/秒精度统一由共享格式化处理；日精度优先采用后端按时区算好的日历日期。
  const shownText = groupTime
    ? formatEvidenceTime(groupTime, groupPrecision, item.group_time_date, true) || compactDateTime(groupTime)
    : issueTime.timestamp
      ? issueTime.compact || ""
      : firstSeen
        ? formatEvidenceTime(firstSeen, "second", null, true) || ""
        : "";
  const timeLabel = groupTime
    ? discoverMode
      ? "新发现"
      : groupSemantic === "source_published"
        ? "最新发布"
        : groupSemantic === "javbus_share"
          ? "JavBus 分享"
          : groupSemantic === "first_seen"
            ? "最近发现"
            : groupSemantic === "discovered"
              ? "新发现"
              : groupKind === "source_published"
                ? "最新时间"
                : "最近发现"
    : issueTime.timestamp
      ? issueTime.kind === "javbus_share" ? "JavBus 分享" : "发布"
      : firstSeen
        ? "发现"
        : issueTime.kind === "javbus_share"
          ? "JavBus 分享"
          : "未确认";
  const groupTimeText =
    groupTime ? formatEvidenceTime(groupTime, groupPrecision, item.group_time_date, false) || dateTime(groupTime) : "";
  const groupTimeKindText = groupTime
    ? discoverMode
      ? "新发现分组时间：本库收录/新增来源事件，不是种子发布时间"
      : groupKind === "source_published"
        ? groupSemantic === "javbus_share"
          ? "JavBus 分享时间（不是种子发布时间）"
          : groupSemantic === "source_published"
            ? "可信发布时间（种子发布）"
            : "来源时间口径 source_published（DTO 未提供 group_time_source，无法确认是种子发布还是 JavBus 分享）"
        : groupKind === "first_seen" && sort === "first_seen"
          ? "首次发现：主动选择 first_seen 排序"
          : groupKind === "first_seen" && sort === "date"
            ? "首次发现：date 回退（可信发布时间缺失或冲突）"
            : groupKind === "first_seen"
              ? "首次发现（未确认排序口径）"
              : "分组时间口径未知（不推断为回退）"
    : "";
  // 分组时间（first_seen / 新发现）与当前版本自己的来源时间分开：只有版本时间
  // 真实缺失或冲突时才提示未确认，不能因为分组用了发现时间就误报。
  const showPublishNote = timeConflict || !issueTime.timestamp;
  const publishNote = timeConflict
    ? issueTime.expectedKind === "javbus_share"
      ? "时间冲突 · JavBus 分享未确认"
      : "时间冲突 · 发布时间未确认"
    : issueTime.kind === "javbus_share" || issueTime.expectedKind === "javbus_share"
      ? "JavBus 分享未确认"
      : "发布时间未确认";
  const issueMeta = issueTime.timestamp
    ? `${issueTime.precisionLabel}，${issueTime.precision === "day" ? (issueTime.tz || "时区未记录") : "Asia/Shanghai"}，来源 ${issueTime.source || "未记录"}`
    : "";
  const timeTitle = [
    groupTime
      ? `分组排序时间：${groupTimeText}（${groupTimeKindText}${item.group_time_hash ? "，" + item.group_time_hash.slice(0, 8) : ""}${groupPrecision === "day" ? "，" + (item.group_time_tz || "时区未记录") : ""}）`
      : "",
    timeConflict
      ? issueTime.expectedKind === "javbus_share"
        ? "JavBus 分享：时间证据冲突，已按未确认处理（不参与时间排序与筛选）"
        : "种子发布时间：证据冲突，已按未确认处理（不参与发布时间排序与筛选）"
      : issueTime.timestamp
        ? `${issueTime.kind === "javbus_share" ? "JavBus 分享" : "种子发布"}：${issueTime.display}（${issueMeta}）`
        : issueTime.kind === "javbus_share"
          ? "JavBus 分享时间未确认"
          : "种子发布时间未确认",
    firstSeen ? "首次发现：" + dateTime(firstSeen) : "",
    workRelease ? "作品发售：" + workRelease.date : "",
  ].filter(Boolean).join(" · ");
  const displayTitle = lang === "src"
    ? originalTitle || titleSource.title || item.title
    : translatedTitle || originalTitle || titleSource.title || item.title;
  const displaySize = allVersions ? item.size_bytes : rec?.size_bytes || item.size_bytes;
  const displaySeeders = !allVersions && rec && typeof rec.seeders === "number" ? rec.seeders : item.seeders;
  const displayLeechers = !allVersions && rec && typeof rec.leechers === "number" ? rec.leechers : item.leechers;
  const displaySeedersKnown = rec && typeof rec.seeders_known === "boolean"
    ? rec.seeders_known
    : item.seeders_known !== false;
  const peersAt = rec?.peers_at || item.peers_at || 0;
  const seedTitle = rec
    ? peersAt
      ? `候选版本同 hash 实测做种（${dateTime(peersAt)}）`
      : "候选版本的存储做种数（来源提供，尚未实测）"
    : displaySeedersKnown
      ? peersAt
        ? `同 hash 实测做种 / 下载中（${dateTime(peersAt)}）`
        : "存储的做种 / 下载中（来源提供，尚未实测）"
      : "来源未提供做种数（未知），不代表 0，也不代表一定下不动";
  const versionCount = item.version_count ?? 0;
  const recText = allVersions
    ? ""
    : rec
      ? bytes(rec.size_bytes) + (versionCount > 1 ? " · " + versionCount + " 个版本" : "")
      : item.code_key
        ? "当前筛选下暂无库内最大候选"
        : "";

  return (
    <article
      className={`card${item.downloaded ? " added" : ""}${!item.downloaded && item.code_downloaded ? " sibling" : ""}${flash ? " flash" : ""}`}
    >
      <div
        className={`cover${masked ? " masked" : ""}${item.cover ? "" : " empty"}`}
        onClick={() => onOpen(item)}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onOpen(item);
          }
        }}
        role="button"
        tabIndex={0}
        aria-label={`查看详情：${item.title}`}
      >
        {item.cover && !imgFailed ? (
          <img
            className={`cover-main${imgLoaded ? " loaded" : ""}`}
            src={asset(item.cover)}
            alt=""
            loading={priority ? "eager" : "lazy"}
            decoding="async"
            fetchPriority={priority ? "high" : "auto"}
            onLoad={() => setImgLoaded(true)}
            onError={() => setImgFailed(true)}
          />
        ) : (
          <div
            className={`cover-empty ${imgFailed ? "missing" : item.cover_status ?? ""}`}
            style={{ background: tileGradient(item.infohash) }}
          >
            <span className="cover-empty-icon">
              {item.cover_status === "pending" ? "◌" : "▦"}
            </span>
            <span className="cover-empty-text">
              {imgFailed
                ? "封面待重抓"
                : item.cover_status === "pending"
                  ? "封面抓取中…"
                  : item.cover_status === "missing"
                    ? "封面抓取失败"
                    : "无封面"}
            </span>
          </div>
        )}

        {item.cover && blur ? (
          <button
            className="reveal"
            onClick={(event) => {
              event.stopPropagation();
              setRevealed((value) => !value);
            }}
          >
            {masked ? "显示" : "隐藏"}
          </button>
        ) : null}

      </div>

      <div className="cover-meta">
        <div className="cover-badges">
          {item.upcoming ? (
            <span className="badge badge-upcoming" title="发行日期在未来，暂时没有可用资源">
              未发售
            </span>
          ) : null}
          {dl ? (
            <span className={`badge badge-done${dl.soft ? " soft" : ""}`}>{dl.badge}</span>
          ) : null}
          {item.trusted && item.cover ? (
            <span className="badge badge-trust" title="nyaa 上的 Trusted 上传者">
              Trusted
            </span>
          ) : null}
        </div>

        {res ? <span className="cover-res">{res}</span> : null}

        {item.rating ? (
          <span
            className={`cover-score${item.rating >= 4.4 ? " high" : item.rating < 3.8 ? " low" : ""}`}
            title={`JavDB 观众评分 ${item.rating.toFixed(2)} 分（${item.rating_votes ?? 0} 人评价）`}
          >
            <b>★</b>
            {item.rating.toFixed(1)}
            {item.rating_votes ? <em>{item.rating_votes}</em> : null}
          </span>
        ) : null}

        {item.download_progress && item.download_progress > 0 && item.download_progress < 1 ? (
          <span
            className="cover-progress"
            aria-hidden
            title={`下载进度 ${Math.floor(item.download_progress * 100)}%`}
          >
            <span style={{ width: `${Math.min(100, item.download_progress * 100)}%` }} />
          </span>
        ) : null}

        {codeLabel(item) ? (
          <button
            className={`cover-code${(item.variants ?? 0) > 1 ? " multi" : ""}`}
            title={
              (item.variants ?? 0) > 1
                ? `同番号共 ${item.variants} 个版本，点击对比`
                : "按番号查看"
            }
            onClick={(event) => {
              event.stopPropagation();
              onCode?.(item);
            }}
          >
            {codeLabel(item)}
          </button>
        ) : null}
      </div>

      <div className="card-body">
        <div className="card-code-row">
          <span className="chip card-code">{item.code || "无番号"}</span>
          {item.identity?.status === "verified" && item.identity.keys.length > 1 ? (
            <span
              className="chip chip-alias"
              title={`已确认同一作品别名：${item.identity.keys.join(" / ")}（只读证据；原始记录与 code_key 保留）`}
            >
              别名 {item.identity.keys.filter((k) => k !== item.code_key).join(" / ")}
            </span>
          ) : null}
          {item.identity?.status === "ambiguous" ? (
            <span className="chip chip-alias ambiguous" title="可能重复，待核验；未自动合并，也未任意选择一条">
              可能重复，待核验
            </span>
          ) : null}
          {versionCount > 1 ? <span className="chip">{versionCount} 个版本</span> : null}
          {item.code_key ? null : <span className="muted small">不可发送</span>}
          {item.code_key && onToggleFollow ? (
            <button
              type="button"
              className={`follow-btn${followed ? " on" : ""}`}
              aria-pressed={followed}
              aria-label={followed ? `取消关注 ${item.code || item.code_key}` : `关注 ${item.code || item.code_key}`}
              title={followed ? "已关注：新版本/新来源会进入我的关注收件箱" : "关注这个番号，新版本/新来源进入收件箱"}
              onClick={(event) => {
                event.stopPropagation();
                onToggleFollow(item.code_key as string);
              }}
            >
              {followed ? "★ 已关注" : "☆ 关注"}
            </button>
          ) : null}
        </div>
        {relations.length && pickedRel ? (
          <div className="card-sources">
            <button
              type="button"
              className="src-pill"
              aria-expanded={srcOpen}
              aria-haspopup="listbox"
              title="选择这个版本的来源；只影响当前卡片的发送来源，不改全局来源筛选"
              onClick={(event) => {
                event.stopPropagation();
                setSrcOpen((value) => !value);
              }}
            >
              <span className="src-pill-name">{pickedRel.display_name}</span>
              {relTotal > 1 ? <span className="src-pill-more" title={`共 ${relTotal} 个来源，卡片展示前 ${relations.length} 个`}>+{relTotal - 1}</span> : null}
            </button>
            {srcOpen ? (
              <PickerPortal>
              <div
                className="src-picker"
                role="listbox"
                aria-label="选择来源"
                onClick={(event) => event.stopPropagation()}
              >
                {relations.map((rel) => (
                  <button
                    key={rel.source_id}
                    type="button"
                    role="option"
                    aria-selected={rel.source_id === pickedRel.source_id}
                    className={`src-option${rel.source_id === pickedRel.source_id ? " selected" : ""}${rel.can_send ? "" : " blocked"}`}
                    disabled={!rel.can_send}
                    onClick={() => {
                      setSrcOpen(false);
                      onPickSource?.(item, rel.source_id);
                    }}
                    title={rel.reason || (rel.can_send ? "可用此来源发送" : "此来源当前不可发送")}
                  >
                    <span className="src-option-name">{rel.display_name}</span>
                    <span className="src-option-kind">{rel.kind}</span>
                    <span className="src-option-meta">
                      {rel.via === "owner" ? "主来源" : "关联来源"} · {rel.has_magnet ? "有磁链" : "无磁链"} ·{" "}
                      {rel.size_bytes ? bytes(rel.size_bytes) : "大小未知"} · {rel.evidence_status}
                    </span>
                    <span className="src-option-state">
                      {rel.can_send
                        ? rel.needs_confirmation
                          ? "可发送（超过 10 GiB，需确认）"
                          : "可发送"
                        : rel.reason || "不可发送"}
                    </span>
                  </button>
                ))}
                <p className="src-picker-note">
                  静态证据：这里的「可发送」是发送前预检（含静态体积/冲突核验），不代表实时做种；真正发送前会按同一来源范围复核。
                </p>
                <button
                  type="button"
                  className="src-picker-all"
                  onClick={(event) => {
                    event.stopPropagation();
                    setSrcOpen(false);
                    onOpenRelations?.(item);
                  }}
                >
                  {relTotal > relations.length ? `查看全部关系（共 ${relTotal} 个）` : "查看来源证据详情"}
                </button>
                {onOpenWorkbench ? (
                  <button
                    type="button"
                    className="src-picker-all src-picker-work"
                    onClick={(event) => {
                      event.stopPropagation();
                      setSrcOpen(false);
                      onOpenWorkbench(item, pickedRel.source_id, pickedRel.kind);
                    }}
                  >
                    查看该来源作品资料
                  </button>
                ) : null}
              </div>
              </PickerPortal>
            ) : null}
          </div>
        ) : null}
        <h3 title={displayTitle} onClick={() => onOpen(item)}>
          {displayTitle}
        </h3>
        {showZh && originalTitle && originalTitle !== displayTitle ? (
          <p className="title-src" title={originalTitle}>{originalTitle}</p>
        ) : pendingZh ? (
          <p className="title-src muted">原标题 · 待翻译</p>
        ) : null}
        {work && (workLine || work.metadata_status) ? (
          <div
            className="card-work"
            title={`来源规范化作品资料（${work.metadata_status || "状态未知"}）；不是版本，也不扩大发送范围`}
          >
            <span className="card-work-label">作品资料</span>
            {workLine || "待补"}
            {work.metadata_status === "backfill_partial" ? " · 历史回填，属性未确认" : ""}
          </div>
        ) : null}
        {lang !== "src" && ["not_needed", "pending", "failed", "giveup", "stale"].includes(translationStatus) ? (
          <span className={`translation-badge status-${translationStatus}`} title="来源内标题翻译状态">
            {translationStatus === "not_needed" ? "无需翻译" : translationStatus === "pending" ? "待翻译" : translationStatus === "failed" ? "翻译失败" : translationStatus === "giveup" ? "已放弃翻译" : "翻译已过期"}
          </span>
        ) : null}

        {shownTime ? (
          <div className="card-meta card-time-row" title={timeTitle}>
            <span className={"card-time-kind" + (isProxy ? " proxy" : "")}>
              {timeLabel}
            </span>
            <span className="card-pub">{shownText}</span>
            {showPublishNote ? <span className="card-time-note">{publishNote}</span> : null}
            {workRelease ? (
              <span className="card-meta-release">· 作品发售 {workReleaseDate}</span>
            ) : null}
          </div>
        ) : workRelease ? (
          <div className="card-meta card-time-row" title={timeTitle}>
            <span className="card-time-kind proxy">{issueTime.kind === "javbus_share" ? "JavBus 分享" : "未确认"}</span>
            <span className="card-time-note">{publishNote}</span>
            <span className="card-meta-release">· 作品发售 {workReleaseDate}</span>
          </div>
        ) : (
          <div className="card-meta card-time-row" title={timeTitle}>
            <span className="card-time-kind proxy">{issueTime.kind === "javbus_share" ? "JavBus 分享" : "未确认"}</span>
            <span className="card-time-note">{publishNote}</span>
          </div>
        )}

        {item.discover_summary ? (
          <div className="card-discover" title="按本库收录事件统计：首次入库或新增启用来源；不是来源发布时间。只统计当前筛选范围内的版本。">
            <span>窗口 {item.discover_summary.window_count} 个版本</span>
            {item.discover_summary.new_version_count ? (
              <span>新增 {item.discover_summary.new_version_count} 版本</span>
            ) : null}
            {item.discover_summary.new_relation_count ? (
              <span>新来源 {item.discover_summary.new_relation_count}</span>
            ) : null}
            <span>全部 {item.discover_summary.all_count} 版本</span>
            {item.discover_summary.latest_event_at ? (
              <span>最近 {relative(item.discover_summary.latest_event_at)}</span>
            ) : null}
          </div>
        ) : null}

        {recText ? (
          <div className={"card-reco" + (rec ? "" : " empty")} title="库内最大候选只依据已存储的可信体积（1–10 GiB）与来源关系，不代表实时做种可发送；是否可发送由一键发送实时核验">
            <span className="card-reco-label">库内最大候选</span>
            <span>{recText}</span>
          </div>
        ) : null}

        <div className="card-stats">
          {rec ? null : (
            <span className="chip chip-size" title="本条种子的视频大小">
              {bytes(displaySize)}
            </span>
          )}
          {displaySeedersKnown ? (
            <span
              className={`chip chip-seed${displaySeeders === 0 ? " dead" : ""}`}
              title={seedTitle}
            >
              ▲ {displaySeeders}
              <span className="leech">
                <i>/</i>▼ {displayLeechers}
              </span>
            </span>
          ) : (
            <span className="chip chip-seed unknown" title={seedTitle}>
              活跃度未知
            </span>
          )}
          {!item.rating ? (
            <span className="chip chip-rating-state" title={ratingStateTitle(item)}>
              {ratingStateLabel(item)}
            </span>
          ) : null}
        </div>

        {historyHint ? (
          <button
            type="button"
            className={`card-history-hint${historyHint.soft ? " soft" : ""}`}
            title={historyHint.title}
            onClick={(event) => {
              event.stopPropagation();
              onOpenHistory?.(item);
            }}
          >
            {historyHint.text}
          </button>
        ) : null}

        <div className="card-actions">
          <span
            className="card-time"
            title={siteRank ? siteRank.title : timeTitle}
          >
            {siteRank
              ? `站点位次 第 ${siteRank.rankNumber} 位 · ${siteRank.label} · 位次采样时间 ${relative(siteRank.rankAt)}`
              : shownTime
                ? timeLabel + " " + relative(shownTime)
                : issueTime.kind === "javbus_share"
                  ? "JavBus 分享未确认"
                  : "发布时间未确认"}
          </span>
          <div className="card-btns">
            {item.code_key ? (
              <button
                className="ghost-btn"
                aria-label={`查看 ${item.code || "该番号"} 的版本（${versionCount || 1} 个）`}
                onClick={() => (onCode ? onCode(item) : onOpen(item))}
              >
                版本{versionCount > 0 ? ` ${versionCount}` : ""}
              </button>
            ) : null}
            {(() => {
              const smartStatus = smartResult?.status;
              const smartMaySubmitted = smartMayHaveSubmitted(smartResult);
              const smartReview = smartStatus === "duplicate_review";
              const smartStale = smartStatus === "scope_changed";
              const smartConflict = smartStatus === "unresolved_conflict";
              const smartTargetChanged = smartStatus === "target_changed";
              const smartRetryable = Boolean(smartResult && !smartBusy && smartCanRetry(smartResult));
              const smartLabel = deferredPending
                ? dl?.button || "查看候补"
                : manualAgain
                  ? "再次下载"
                  : smartInProgress
                    ? "查看处理进度"
                    : smartBusy
                    ? `${smartStageText(smart?.stage)}…`
                    : smartOk
                      ? "查看任务"
                      : smartMaySubmitted
                        ? "查看发送记录"
                        : smartReview
                          ? "查看版本"
                          : smartStale || smartTargetChanged
                            ? "刷新后重试"
                            : smartConflict
                              ? "查看发送记录"
                              : smartRetryable
                                ? smartRetryLabel(smartResult)
                              : exactBlocked
                                ? "不可发送"
                                : target.mode === "work"
                                  ? "一键发送"
                                  : "发送此版本";
              const label = smartLabel;
              const refreshCta = smartLabel === "刷新后重试";
              const disabled = deferredPending
                ? busy || !onViewDeferred
                : busy ||
                  (smartBusy && !smartInProgress) ||
                  (refreshCta && refreshDisabled) ||
                  (smartOk && (smartSelectedHash ? !onGoDownloads : !onGoSendHistory)) ||
                  (smartMaySubmitted && !onGoSendHistory) ||
                  (smartConflict && !onGoSendHistory) ||
                  (!smartOk && !smartMaySubmitted && !smartReview && !smartStale && !smartTargetChanged && !smartConflict &&
                    (smartRetryable
                      ? !onSmart
                      : (manualAgain ? false : Boolean(exactBlocked) || !onSmart)));
              const title = deferredPending
                ? (onViewDeferred ? dl?.hint : "请到下载任务 → Suk 待发送查看候补记录")
                : manualAgain
                  ? "打开版本列表，手动确认来源后再次发送具体版本"
                  : smartInProgress
                    ? "服务器仍在处理同一请求；打开发送记录查看进度，不会重复提交"
                    : smartBusy
                    ? `正在处理：${smartStageText(smart?.stage)}，请稍候`
                    : smartOk
                      ? (smartSelectedHash ? "已确认在 qB 中；打开下载任务查看该 hash" : "已确认；打开发送记录查看该请求")
                      : smartMaySubmitted
                        ? "服务端未能证明未提交；只允许查看发送记录并做只读核对，不会自动重发"
                        : smartReview
                          ? "同番号已有任务或历史记录；打开版本列表人工确认"
                          : smartStale
                        ? "筛选范围或证据已变化；刷新列表后重新核验"
                        : smartRetryable
                          ? "服务端已确认未进入 qB 添加；点击后生成新的请求编号重新核验，不会自动重试"
                          : exactBlocked
                            ? exactBlocked
                            : target.mode === "work"
                              ? "自动选择已确认活跃中体积最大的版本：按体积降序，同体积比较实测做种，只发送该精确 hash"
                              : "只下载当前这个版本；服务端仍会核验来源与实测做种";
              const onClick = () => {
                if (deferredPending) {
                  if (onViewDeferred) onViewDeferred(String(item.infohash || "").toLowerCase());
                  return;
                }
                if (manualAgain) {
                  if (onCode) onCode(item);
                  else onDownload(item);
                  return;
                }
                if (smartInProgress) {
                  onGoSendHistory?.(smartRequestId);
                  return;
                }
                if (smartOk) {
                  if (smartSelectedHash) onGoDownloads?.(smartSelectedHash);
                  else onGoSendHistory?.(smartRequestId);
                  return;
                }
                if (smartMaySubmitted) {
                  onGoSendHistory?.(smartRequestId);
                  return;
                }
                if (smartReview) {
                  if (onCode) onCode(item);
                  else onOpen(item);
                  return;
                }
                if (smartStale || smartTargetChanged) {
                  onRefresh?.();
                  return;
                }
                if (smartConflict) {
                  onGoSendHistory?.(smartRequestId);
                  return;
                }
                onSmart?.(item, target.mode);
              };
              return (
                <button
                  className={`primary-btn smart-cta${smartOk ? " is-done" : ""}${smartFail ? " is-error" : ""}`}
                  disabled={disabled}
                  aria-label={`${label}：${item.code || item.title}`}
                  title={title}
                  onClick={onClick}
                >
                  {busy ? "处理中…" : label}
                </button>
              );
            })()}
          </div>
        </div>

        <div className="smart-status" aria-live="polite">
          {smartBusy ? (
            <div className="smart-line">
              <span className="smart-badge busy">
                {smart?.status === "checking" ? "核验候选…" : `${smartStageText(smart?.stage)}…`}
              </span>
              <span className="smart-text">
                {smart?.status === "checking" ? "正在生成当前筛选范围凭证"
                  : smart?.status === "in_progress" ? `${smartStageText(smart?.stage)}；服务器上同一请求，请稍候，不会重复提交`
                    : `${smartStageText(smart?.stage)}，尚未提交`}
              </span>
            </div>
          ) : smartResult ? (
            (() => {
              const status = smartResult.status;
              const summary = smartResult.candidate_summary;
              const warn = smartOk ? false : ["uncertain", "unknown", "duplicate_review", "scope_changed", "unresolved_conflict", "target_changed"].includes(String(status));
              const tone = smartOk ? " ok" : warn ? " warn" : " err";
              const verified = summary?.verified ?? summary?.probed;
              const limited = smartLimited(summary);
              const maxLabel = smartMaxLabel(summary);
              return (
                <>
                  <div className={`smart-line${tone}`}>
                    <span className={`smart-badge${tone}`}>
                      {smartOk ? "✓" : "!"} {smartBadgeText(smartResult)}
                    </span>
                    <span className="smart-text smart-text-compact">
                      {smartCompactLine(smartResult, false)}
                    </span>
                  </div>
                  <details className="smart-details">
                    <summary className="muted small">
                      详情
                      {summary && typeof summary.probed === "number" && typeof summary.included === "number"
                        ? ` · 已核验 ${verified ?? summary.probed} / 候选 ${summary.included}`
                        : ""}
                      {maxLabel ? ` · ${maxLabel}` : ""}
                    </summary>
                    {smartResult.selected ? (
                      <div className="smart-summary">
                        来源 {smartResult.selected.source_name || "未知"}（#{smartResult.selected.source_id ?? "?"}）
                        {" · "}实测时间 {compactDateTime(smartResult.selected.checked_at)}
                        {" · "}hash <span className="mono">{smartResult.selected.infohash}</span>
                        {" · "}清晰度 {smartResult.selected.quality_label || "未知"}（不影响发送）
                        {" · "}证据 {smartResult.selected.evidence_rev}
                      </div>
                    ) : null}
                    {summary && typeof summary.probed === "number" && typeof summary.included === "number" ? (
                      <>
                        <div className="smart-summary">
                          {summary.unique_hashes !== undefined ? `唯一 hash ${summary.unique_hashes} · ` : ""}
                          符合 {summary.included} · 未入选 {summary.excluded} · 进入核验 {summary.probed} · 成功实测{" "}
                          {verified ?? summary.probed} · 实测达标 {summary.available}
                          {summary.below !== undefined ? ` · 实测不足 ${summary.below}` : ""}
                          {summary.unknown > 0 ? ` · 未知 ${summary.unknown}` : ""}
                          {summary.unprobed !== undefined ? ` · 符合但未核验 ${summary.unprobed}` : ""}
                        </div>
                        {limited || maxLabel ? (
                          <div className="smart-summary">
                            {maxLabel || "有限比较"}
                            {summary.unverified_larger || summary.unverified_equal || summary.unprobed_smaller || summary.scope_truncated ? (
                              <span>
                                {" · "}未核验更大 {summary.unverified_larger ?? 0} · 未核验同体积 {summary.unverified_equal ?? 0}
                                {" · "}未核验更小 {summary.unprobed_smaller ?? 0}
                                {summary.scope_truncated ? " · 候选范围被有界读取截断" : ""}
                              </span>
                            ) : null}
                          </div>
                        ) : null}
                        {summary.primary_reasons && Object.keys(summary.primary_reasons).length ? (
                          <div className="smart-summary">
                            主要未入选原因：
                            {Object.entries(summary.primary_reasons)
                              .map(([code, n]) => `${code} ×${n}`)
                              .join("；")}
                          </div>
                        ) : null}
                      </>
                    ) : null}
                    {smartResult.error ? (
                      <div className="smart-summary muted small">{smartError(smartResult)}</div>
                    ) : smartResult.selected ? (
                      <div className="smart-summary muted small">{smartResultLine(smartResult)}</div>
                    ) : null}
                    <div className="smart-summary muted small">
                      以上为服务端实测结果；卡片「库内最大候选」只是库内静态体积元数据建议；清晰度不影响发送。
                    </div>
                  </details>
                  <div className="smart-actions">
                    {smartOk && smartSelectedHash && onGoDownloads ? (
                      <button className="link-btn" onClick={() => onGoDownloads(smartSelectedHash)}>
                        查看 qB 任务
                      </button>
                    ) : null}
                    {(!smartOk || !smartSelectedHash) && (smartOk || smartMayHaveSubmitted(smartResult) || status === "unresolved_conflict" || status === "duplicate_review") && onGoSendHistory ? (
                      <button className="link-btn" onClick={() => onGoSendHistory(smartRequestId)}>
                        查看发送记录
                      </button>
                    ) : null}
                    {onCode && item.code_key ? (
                      <button className="link-btn" onClick={() => onCode(item)}>
                        查看所选版本
                      </button>
                    ) : null}
                    {status === "scope_changed" && onRefresh ? (
                      <button className="link-btn" disabled={refreshDisabled} onClick={onRefresh}>刷新列表</button>
                    ) : null}
                  </div>
                </>
              );
            })()
          ) : null}
        </div>
      </div>
    </article>
  );
}

function ratingStateLabel(item: Torrent): string {
  const state = item.rating_state || "";
  if (state === "rate_limited") return "评分刷新限流";
  if (state === "login") return "评分需登录";
  if (state === "error") return "评分刷新失败";
  if (state === "unfetched") return "尚未取分";
  if (state === "none") return "暂无评分";
  return item.code_key ? "尚未取分" : "无番号";
}

function ratingStateTitle(item: Torrent): string {
  const parts = ["没有有效评分，不会显示为 0 分"];
  if (item.rating_attempted_at) parts.push(`最近尝试：${dateTime(item.rating_attempted_at)}`);
  if (item.rating_error) parts.push(`原因：${item.rating_error}`);
  if (item.rating_retry_after) parts.push(`重试等待至：${dateTime(item.rating_retry_after)}`);
  return parts.join("；");
}
