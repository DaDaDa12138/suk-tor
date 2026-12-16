import { useState, type CSSProperties } from "react";
import { asset } from "../api";
import type { Torrent } from "../types";
import { bytes, compactDateTime, dateOnly, dateTime, quality, relative } from "../format";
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
      badge: "⏳ 已登记",
      button: "重试",
      hint: "手动发送时 tracker 没有做种，已登记为待补种；后台会定期复检并自动补发，也可点「重试」立即检测",
      disabled: false,
      pending: true,
    };
  }
  const progress = item.download_progress ?? 0;
  const done = item.download_status === "completed" || progress >= 0.999;
  if (item.download_status === "stalled") {
    return {
      badge: "⚠ 已停滞",
      button: "重新下载",
      hint: "长时间无进度、无 peer，已停止让位；点一下可以重新发送",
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
}: {
  item: Torrent;
  blur: boolean;
  busy: boolean;
  onOpen: (item: Torrent) => void;
  onDownload: (item: Torrent) => void;
  onCode?: (item: Torrent) => void;
  flash?: boolean;
  lang?: "zh" | "src";
  siteView?: boolean;
  /** 首屏前几张：图片提前抓、不延迟解码 */
  priority?: boolean;
}) {
  const [revealed, setRevealed] = useState(false);
  const [imgLoaded, setImgLoaded] = useState(false);
  // 文件被清理脚本换掉/维护任务删掉时，浏览器会拿着旧 URL 404；
  // 显示破图标比显示占位块更像「坏了」，这里兜一层。
  const [imgFailed, setImgFailed] = useState(false);

  const masked = blur && !revealed;
  const res = quality(item.title);
  const showZh = lang !== "src" && Boolean(item.title_zh);
  const pendingZh = lang !== "src" && !item.title_zh && item.title_zh_status === "pending";
  const dl = downloadBadge(item);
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
        <h3 title={item.title} onClick={() => onOpen(item)}>
          {showZh ? item.title_zh : item.title}
        </h3>
        {showZh ? (
          <p className="title-src" title={item.title}>{item.title}</p>
        ) : (
          <p className="title-src muted">{pendingZh ? "标题翻译中…" : ""}</p>
        )}

        {(() => {
          // 默认列表按「源站上架时间」排：nyaa 是 RSS 的发布时刻；番号站没有
          // 精确发帖时间，用首次看到它的时刻（posted_at），不能拿番号发售日排。
          const posted = item.posted_at || (item.source_kind === "nyaa" ? item.published_at : (item.first_seen || item.published_at));
          if (!posted) return null;
          const label = item.source_kind === "nyaa" ? "发布" : "收录";
          return (
            <div className="card-meta" title={`${dateTime(posted)} ${label}（上海时间）`}>
              <span className="card-pub">{compactDateTime(posted)}</span>
              <span className="card-meta-label">{label}</span>
              {item.source_kind !== "nyaa" && item.site_release_at ? (
                <span className="card-meta-release">· 发行 {dateOnly(item.site_release_at).slice(2)}</span>
              ) : null}
            </div>
          );
        })()}

        <div className="card-stats">
          <span className="chip chip-size" title="视频大小">
            {bytes(item.size_bytes)}
          </span>
          <span
            className={`chip chip-seed${item.seeders === 0 ? " dead" : ""}`}
            title={
              item.seeders === 0
                ? "tracker 没报做种数（番号站入库时也没有），不代表一定下不动"
                : "做种 / 下载中（来自公开 tracker 的 scrape）"
            }
          >
            ▲ {item.seeders}
            <span className="leech">
              <i>/</i>▼ {item.leechers}
            </span>
          </span>
        </div>

        <div className="card-actions">
          <span
            className="card-time"
            title={
              siteView && item.site_rank_at
                ? `站点第 ${(item.site_rank ?? 0) + 1} 位 · 更新 ${dateTime(item.site_rank_at)} · 收录 ${dateTime(item.first_seen ?? item.published_at)} · 发行 ${item.site_release_at ? dateOnly(item.site_release_at) : dateTime(item.published_at)}${item.site_release_at && Math.abs(item.site_release_at - item.published_at) > 86400 ? ` · 种子发布 ${dateTime(item.published_at)}` : ""}（上海时间）`
                : item.source_kind && item.source_kind !== "nyaa"
                  ? `收录 ${dateTime(item.first_seen ?? item.published_at)} · 发行 ${dateTime(item.published_at)}（上海时间）`
                  : `${dateTime(item.published_at)}（上海时间）`
            }
          >
            {siteView && item.site_rank_at
              ? `更新 ${relative(item.site_rank_at)}`
              : item.source_kind && item.source_kind !== "nyaa"
                ? `收录 ${relative(item.first_seen ?? item.published_at)}`
                : relative(item.published_at)}
          </span>
          <div className="card-btns">
            <button className="ghost-btn" onClick={() => onOpen(item)}>
              详情
            </button>
            <button
              className={`primary-btn${dl?.disabled || dl?.pending ? " is-pending" : dl ? " is-done" : ""}`}
              disabled={busy || Boolean(dl?.disabled)}
              title={dl?.hint}
              onClick={() => onDownload(item)}
            >
              {busy ? "添加中…" : dl ? dl.button : "下载"}
            </button>
          </div>
        </div>
      </div>
    </article>
  );
}
