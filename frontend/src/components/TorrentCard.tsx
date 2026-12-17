import { useState, type CSSProperties } from "react";
import { asset } from "../api";
import type { Torrent } from "../types";
import { bytes, compactDateTime, dateOnly, dateTime, relative } from "../format";
import { codeLabel } from "./VersionsModal";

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
    ? "推荐版本做种 / 下载中（来自公开 tracker 的 scrape）"
    : item.seeders === 0
      ? "tracker 没报做种数（番号站入库时也没有），不代表一定下不动"
      : "做种 / 下载中（来自公开 tracker 的 scrape）";
  const unsendable = item.deferred
    ? ""
    : !item.code_key
      ? "无番号，不能发送到 qB；请在详情补全番号"
      : item.evidence_source === "missing"
      ? "当前来源已不包含这个种子，不能发送"
      : item.size_conflict
        ? "同一种子在不同来源的大小记录冲突，不能发送"
        : "";
  const versionCount = item.version_count ?? 0;
  const recText = allVersions
    ? ""
    : rec
      ? bytes(rec.size_bytes) + (versionCount > 1 ? " · " + versionCount + " 个版本" : "")
      : item.code_key
        ? "当前筛选下暂无库内优选版本"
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

        {item.cover ? (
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
          <div className={"card-reco" + (rec ? "" : " empty")} title="库内优选只依据已存储的自身清晰度标签与 1–10 GiB 体积，不代表实时做种可发送；是否可发送要在版本面板实时确认">
            <span className="card-reco-label">库内优选</span>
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
            <button className="ghost-btn" onClick={() => onOpen(item)}>
              详情
            </button>
            {(() => {
              const chooseVersion = Boolean(item.code_key) && !dl?.pending && !item.deferred;
              const actionLabel = chooseVersion
                ? allVersions ? "查看该番号全部版本" : rec ? "查看推荐版本" : "选择版本"
                : dl ? dl.button : "下载";
              return (
                <button
                  className={`primary-btn${dl?.disabled || dl?.pending || unsendable ? " is-pending" : dl ? " is-done" : ""}`}
                  disabled={busy || Boolean(dl?.disabled) || Boolean(unsendable && !chooseVersion)}
                  title={chooseVersion
                    ? allVersions
                      ? "打开该番号全部版本（脱离当前筛选，仍按发送政策）"
                      : "打开版本列表，按实测做种选择具体 infohash；不会直接发送代表版本"
                    : unsendable || dl?.hint}
                  onClick={() => (chooseVersion ? (onCode ? onCode(item) : onOpen(item)) : onDownload(item))}
                >
                  {busy ? "处理中…" : unsendable && !chooseVersion ? "不可发送" : actionLabel}
                </button>
              );
            })()}
          </div>
        </div>
      </div>
    </article>
  );
}