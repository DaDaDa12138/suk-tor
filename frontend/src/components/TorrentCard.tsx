import { useState, type CSSProperties } from "react";
import { asset } from "../api";
import type { Torrent } from "../types";
import { bytes, compactDateTime, dateOnly, dateTime, relative } from "../format";
import { codeLabel } from "./VersionsModal";
import {
  isSmartBusy,
  smartError,
  smartResultLine,
  smartStageText,
  smartSuccess,
  smartTarget,
  useSmart,
} from "../smart";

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
      button: "立即检查",
      hint: "已登记到待发送 / 种子候补，保留原 infohash；后台复检达到做种阈值后才会送入 qB，点此可安排立即复检",
      disabled: false,
      pending: true,
    };
  }
  const progress = item.download_progress ?? 0;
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
  priority = false,
  allVersions = false,
  onSmart,
  onGoDownloads,
  onGoSendHistory,
  onRefresh,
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
  /** 首屏前几张：图片提前抓、不延迟解码 */
  priority?: boolean;
  /** 全版本视图：只展示本条 hash 自身属性，不混入同番号推荐 */
  allVersions?: boolean;
  /** 一键智能下载：由服务端核验候选、实测做种并只提交一个精确 hash */
  onSmart?: (item: Torrent, mode: "work" | "exact") => void;
  /** 跳到下载页并按 hash 定位 qB 任务 */
  onGoDownloads?: (infohash?: string) => void;
  onGoSendHistory?: (requestId?: string) => void;
  /** 筛选范围失效时让列表按当前条件重新加载 */
  onRefresh?: () => void;
}) {
  const [revealed, setRevealed] = useState(false);
  const [imgLoaded, setImgLoaded] = useState(false);
  // 文件被清理脚本换掉/维护任务删掉时，浏览器会拿着旧 URL 404；
  // 显示破图标比显示占位块更像「坏了」，这里兜一层。
  const [imgFailed, setImgFailed] = useState(false);

  const masked = blur && !revealed;
  const rec = allVersions ? null : item.recommended_version || null;
  const res = allVersions ? item.quality_label || null : rec?.quality_label || null;
  const showZh = lang !== "src" && Boolean(item.title_zh);
  const pendingZh = lang !== "src" && !item.title_zh && item.title_zh_status === "pending";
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
  const trustedTime = item.torrent_posted_at || item.source_published_at || 0;
  // 首次发现只用当前视图的时间：来源视图用该来源的 first_at，绝不回退到全局值。
  const firstSeen = item.first_seen || 0;
  const workRelease = item.site_release_at || item.release_date || 0;
  const groupTime = item.group_time_at && item.group_time_at > 0 ? item.group_time_at : 0;
  const groupKind = item.group_time_kind || "";
  const groupPrecision = item.group_time_precision || "unknown";
  const shownTime = groupTime || trustedTime || firstSeen;
  const shownKind = groupTime
    ? groupKind === "source_published" ? "source_published" : "first_seen"
    : trustedTime ? "source_published" : "first_seen";
  const isProxy = shownKind !== "source_published";
  const dayPrecision = groupTime
    ? groupPrecision === "day"
    : (item.time_precision || (trustedTime ? "second" : "unknown")) === "day";
  const timeText = (ts: number, day: boolean) => (day ? dateOnly(ts) : compactDateTime(ts));
  const timeLabel = groupTime
    ? shownKind === "source_published" ? "最新种子发布" : "最近发现"
    : shownKind === "source_published" ? "种子发布" : "首次发现";
  const timeTitle = [
    groupTime
      ? `分组排序时间：${dateTime(groupTime)}（${groupKind === "source_published" ? "种子发布" : "首次发现"}${item.group_time_hash ? "，" + item.group_time_hash.slice(0, 8) : ""}）`
      : "",
    trustedTime
      ? "种子发布：" + dateTime(trustedTime) + "（" + (item.time_precision === "day" ? "日期精度" : "秒级") + "，" + (item.time_source || "源站") + "）"
      : "种子发布时间未知",
    firstSeen ? "首次发现：" + dateTime(firstSeen) : "",
    workRelease ? "作品发售：" + dateOnly(workRelease) : "",
  ].filter(Boolean).join(" · ");
  const recOtherHash = Boolean(rec && rec.infohash !== item.infohash);
  const displayTitle = recOtherHash
    ? (rec?.work_title || item.work_title || rec?.title || item.title)
    : showZh ? (item.title_zh || item.title) : item.title;
  const displaySize = allVersions ? item.size_bytes : rec?.size_bytes || item.size_bytes;
  const displaySeeders = !allVersions && rec && typeof rec.seeders === "number" ? rec.seeders : item.seeders;
  const displayLeechers = !allVersions && rec && typeof rec.leechers === "number" ? rec.leechers : item.leechers;
  const seedTitle = rec
    ? "候选版本的存储做种数（历史记录，非本次实测）"
    : item.seeders === 0
      ? "tracker 没报做种数（番号站入库时也没有），不代表一定下不动"
      : "存储的做种 / 下载中（历史记录，非本次实测）";
  const versionCount = item.version_count ?? 0;
  const recText = allVersions
    ? ""
    : rec
      ? bytes(rec.size_bytes) + (versionCount > 1 ? " · " + versionCount + " 个版本" : "")
      : item.code_key
        ? "当前筛选下暂无库内最大候选"
        : "";
  // 横版图（DVD 封底、截图站整页图）塞进 2:3 的卡片会被 object-fit: cover
  // 裁掉大半，只剩中间一条；这类图改成完整显示。
  const wide = Boolean(item.cover_w && item.cover_h && item.cover_w / item.cover_h > 1.2);

  return (
    <article
      className={`card${item.downloaded ? " added" : ""}${!item.downloaded && item.code_downloaded ? " sibling" : ""}${flash ? " flash" : ""}`}
    >
      <div
        className={`cover${masked ? " masked" : ""}${item.cover ? "" : " empty"}${wide ? " wide" : ""}`}
        style={
          wide && item.cover_w && item.cover_h
            ? ({ "--cover-ratio": `${item.cover_w} / ${item.cover_h}` } as CSSProperties)
            : undefined
        }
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
        {item.cover && !imgFailed && wide ? (
          <div
            className="cover-blur"
            aria-hidden
            style={{ backgroundImage: `url(${asset(item.cover)})` }}
          />
        ) : null}
        {item.cover && !imgFailed ? (
          <img
            className={`cover-main${wide ? " wide" : ""}${imgLoaded ? " loaded" : ""}`}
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
          {versionCount > 1 ? <span className="chip">{versionCount} 个版本</span> : null}
          {item.code_key ? null : <span className="muted small">不可发送</span>}
        </div>
        <h3 title={displayTitle} onClick={() => onOpen(item)}>
          {displayTitle}
        </h3>
        {showZh ? (
          <p className="title-src" title={item.title}>{item.title}</p>
        ) : (
          <p className="title-src muted">{pendingZh ? "标题翻译中…" : ""}</p>
        )}

        {shownTime ? (
          <div className="card-meta card-time-row" title={timeTitle}>
            <span className={"card-time-kind" + (isProxy ? " proxy" : "")}>
              {timeLabel}
            </span>
            <span className="card-pub">{timeText(shownTime, shownKind === "source_published" ? dayPrecision : false)}</span>
            {isProxy ? <span className="card-time-note">发布时间未知</span> : null}
            {workRelease ? (
              <span className="card-meta-release">· 作品发售 {dateOnly(workRelease)}</span>
            ) : null}
          </div>
        ) : workRelease ? (
          <div className="card-meta card-time-row" title={timeTitle}>
            <span className="card-time-kind proxy">时间未知</span>
            <span className="card-meta-release">作品发售 {dateOnly(workRelease)}</span>
          </div>
        ) : (
          <div className="card-meta card-time-row" title={timeTitle}>
            <span className="card-time-kind proxy">时间未知</span>
          </div>
        )}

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
          <span
            className={`chip chip-seed${displaySeeders === 0 ? " dead" : ""}`}
            title={seedTitle}
          >
            ▲ {displaySeeders}
            <span className="leech">
              <i>/</i>▼ {displayLeechers}
            </span>
          </span>
        </div>

        <div className="card-actions">
          <span className="card-time" title={timeTitle}>
            {siteView && item.site_rank_at
              ? "站点第 " + ((item.site_rank ?? 0) + 1) + " 位 · 更新 " + relative(item.site_rank_at)
              : shownTime
                ? timeLabel + " " + relative(shownTime)
                : "时间未知"}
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
              const smartUncertain = smartStatus === "uncertain" || smartStatus === "unknown";
              const smartReview = smartStatus === "duplicate_review";
              const smartStale = smartStatus === "scope_changed";
              const smartConflict = smartStatus === "unresolved_conflict";
              const smartTargetChanged = smartStatus === "target_changed";
              const smartRetryable = Boolean(
                smartFail && !smartUncertain && !smartReview && !smartStale && !smartConflict && !smartTargetChanged &&
                ["failed", "no_live", "no_eligible", "evidence_changed", "not_sent"].includes(String(smartStatus)),
              );
              const smartLabel = deferredPending
                ? dl?.button || "立即检查"
                : manualAgain
                  ? "再次下载"
                  : smartInProgress
                    ? "查看处理进度"
                    : smartBusy
                    ? smart?.status === "checking" ? "检查中…"
                      : smart?.stage === "submitting" ? "提交中…"
                        : smart?.status === "verifying" ? "核验版本…" : "处理中…"
                    : smartOk
                      ? "查看任务"
                      : smartUncertain
                        ? "查看发送记录"
                        : smartReview
                          ? "查看版本"
                          : smartStale || smartTargetChanged
                            ? "刷新后重试"
                            : smartConflict
                              ? "查看发送记录"
                              : smartRetryable
                                ? "重试检查"
                              : exactBlocked
                                ? "不可发送"
                                : target.mode === "work"
                                  ? "一键发送"
                                  : "发送此版本";
              const label = smartLabel;
              const disabled =
                busy ||
                (smartBusy && !smartInProgress) ||
                (smartOk && !smartSelectedHash && !onGoSendHistory) ||
                (smartOk && smartSelectedHash && !onGoDownloads) ||
                (!deferredPending && !manualAgain && !smartOk && !smartUncertain && !smartReview && !smartStale && !smartTargetChanged && !smartConflict && Boolean(exactBlocked)) ||
                (!deferredPending && !manualAgain && !onSmart && !smartOk && !smartUncertain && !smartReview && !smartStale && !smartTargetChanged && !smartConflict);
              const title = deferredPending
                ? dl?.hint
                : manualAgain
                  ? "打开版本列表，手动确认来源后再次发送具体版本"
                  : smartInProgress
                    ? "服务器仍在处理同一请求；打开发送记录查看进度，不会重复提交"
                    : smartBusy
                    ? "正在核验候选并提交，请稍候"
                    : smartOk
                      ? (smartSelectedHash ? "已送入 qB；打开下载任务查看该 hash" : "已确认；打开发送记录查看该请求")
                      : smartUncertain
                        ? "上次发送结果未确认；打开发送记录查看同一请求，勿重复提交"
                        : smartReview
                          ? "同番号已有任务或历史记录；打开版本列表人工确认"
                          : smartStale
                        ? "筛选范围或证据已变化；刷新列表后重新核验"
                        : smartRetryable
                          ? "重新生成请求编号并再次核验；不会自动重试"
                          : exactBlocked
                            ? exactBlocked
                            : target.mode === "work"
                              ? "自动选择已确认活跃中体积最大的版本：按体积降序，同体积比较实测做种，只发送该精确 hash"
                              : "只下载当前这个版本；服务端仍会核验来源与实测做种";
              const onClick = () => {
                if (deferredPending || manualAgain) {
                  if (manualAgain && onCode) onCode(item);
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
                if (smartUncertain) {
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
                {smart?.status === "checking" ? "检查中…"
                  : smart?.stage === "submitting" ? "提交中…"
                    : smart?.status === "verifying" ? "核验并提交…" : "处理中…"}
              </span>
              <span className="smart-text">
                {smart?.status === "checking" ? "正在生成当前筛选范围凭证"
                  : smart?.status === "in_progress" ? `${smartStageText(smart?.stage)}；这是服务器上同一请求的状态，请稍候，不会重复提交`
                    : "正在核验候选并实测做种，尚未提交"}
              </span>
            </div>
          ) : smartResult ? (
            <>
              <div className={`smart-line${smartOk ? " ok" : (smartResult.status === "uncertain" || smartResult.status === "unknown" || smartResult.status === "duplicate_review" || smartResult.status === "scope_changed" || smartResult.status === "unresolved_conflict" || smartResult.status === "target_changed") ? " warn" : " err"}`}>
                <span className={`smart-badge${smartOk ? " ok" : (smartResult.status === "uncertain" || smartResult.status === "unknown" || smartResult.status === "duplicate_review" || smartResult.status === "scope_changed" || smartResult.status === "unresolved_conflict" || smartResult.status === "target_changed") ? " warn" : " err"}`}>
                  {smartOk ? "✓" : "!"} {smartOk ? (smartResult.status === "sent" ? "已发送" : "已在 qB")
                    : (smartResult.status === "uncertain" || smartResult.status === "unknown") ? "未确认"
                      : smartResult.status === "duplicate_review" ? "需确认"
                        : smartResult.status === "unresolved_conflict" ? "需核对"
                          : (smartResult.status === "scope_changed" || smartResult.status === "target_changed") ? "需刷新"
                            : "未提交"}
                </span>
                <span className="smart-text">
                  {smartOk ? smartResultLine(smartResult) : smartError(smartResult)}
                </span>
              </div>
              {smartResult.candidate_summary && typeof smartResult.candidate_summary.probed === "number" && typeof smartResult.candidate_summary.included === "number" ? (
                <>
                  <div className="smart-summary">
                    已核验 {smartResult.candidate_summary.probed} / 候选 {smartResult.candidate_summary.included}
                    {smartResult.candidate_summary.unknown > 0 || smartResult.candidate_summary.truncated
                      ? `（未知 ${smartResult.candidate_summary.unknown}，有限比较）`
                      : ""}
                    {smartResult.candidate_summary.reason ? ` · ${smartResult.candidate_summary.reason}` : ""}
                  </div>
                  <details className="smart-funnel">
                    <summary className="muted small">查看候选漏斗与未入选原因（服务端实测）</summary>
                    <div className="smart-summary muted small">
                      {smartResult.candidate_summary.unique_hashes !== undefined
                        ? `唯一 hash ${smartResult.candidate_summary.unique_hashes} · `
                        : ""}
                      符合条件 {smartResult.candidate_summary.included} · 未入选 {smartResult.candidate_summary.excluded} · 进入实测{" "}
                      {smartResult.candidate_summary.probed} · 已核验{" "}
                      {smartResult.candidate_summary.verified ?? smartResult.candidate_summary.probed} · 实测达标{" "}
                      {smartResult.candidate_summary.available}
                      {smartResult.candidate_summary.below !== undefined
                        ? ` · 实测不足 ${smartResult.candidate_summary.below}`
                        : ""}
                      {smartResult.candidate_summary.unknown > 0 ? ` · 未知 ${smartResult.candidate_summary.unknown}` : ""}
                      {smartResult.candidate_summary.unprobed !== undefined
                        ? ` · 符合但未入池 ${smartResult.candidate_summary.unprobed}`
                        : ""}
                      {smartResult.candidate_summary.truncated || smartResult.candidate_summary.scope_truncated
                        ? " · 有限比较，不声称全局最优"
                        : ""}
                    </div>
                    {smartResult.candidate_summary.primary_reasons && Object.keys(smartResult.candidate_summary.primary_reasons).length ? (
                      <div className="smart-summary muted small">
                        主要未入选原因：
                        {Object.entries(smartResult.candidate_summary.primary_reasons)
                          .map(([code, n]) => `${code} ×${n}`)
                          .join("；")}
                      </div>
                    ) : null}
                    <div className="smart-summary muted small">
                      以上为本次服务端实测结果；卡片「库内最大候选」只是库内静态体积元数据建议，不代表实时可发送；清晰度不影响发送。
                    </div>
                  </details>
                </>
              ) : null}
              <div className="smart-actions">
                {smartOk && smartSelectedHash && onGoDownloads ? (
                  <button
                    className="link-btn"
                    onClick={() => onGoDownloads(smartSelectedHash)}
                  >
                    查看 qB 任务
                  </button>
                ) : null}
                {(!smartOk || !smartSelectedHash) && (smartOk || smartResult.status === "uncertain" || smartResult.status === "unknown" || smartResult.status === "unresolved_conflict" || smartResult.status === "duplicate_review") && onGoSendHistory ? (
                  <button
                    className="link-btn"
                    onClick={() => onGoSendHistory(smartRequestId)}
                  >
                    查看发送记录
                  </button>
                ) : null}
                {onCode && item.code_key ? (
                  <button className="link-btn" onClick={() => onCode(item)}>
                    查看所选版本
                  </button>
                ) : null}
                {smartFail && !smartOk ? (
                  smartResult.status === "scope_changed" && onRefresh ? (
                    <button className="link-btn" onClick={onRefresh}>刷新列表</button>
                  ) : smartResult.status === "duplicate_review" ? (
                    onCode ? <button className="link-btn" onClick={() => onCode(item)}>查看版本</button> : null
                  ) : ["failed", "no_live", "no_eligible", "evidence_changed"].includes(String(smartResult.status)) ? (
                    <button
                      className="link-btn"
                      disabled={smartBusy}
                      onClick={() => onSmart?.(item, target.mode)}
                    >
                      重试检查
                    </button>
                  ) : null
                ) : null}
              </div>
            </>
          ) : null}
        </div>
      </div>
    </article>
  );
}