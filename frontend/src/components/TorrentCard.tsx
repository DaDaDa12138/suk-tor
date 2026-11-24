import { useEffect, useState } from "react";
import { asset } from "../api";
import type { Torrent } from "../types";
import { bytes, dateOnly, dateTime, quality, relative } from "../format";
import { codeLabel } from "./VersionsModal";

export type DownloadBadge = { badge: string; button: string; hint: string; soft?: boolean };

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
  code_downloaded?: boolean;
}): DownloadBadge | null {
  if (!item.downloaded) {
    // 自己没下过，但同番号的别的版本下过——半透明标一下，避免重复下载
    return item.code_downloaded
      ? { badge: "⚠ 同番号已下过", button: "仍要下载", hint: "这个番号的其它版本已经下载过，别重复下", soft: true }
      : null;
  }
  if (item.download_status === "completed") {
    return { badge: "✓ 已下载", button: "✓ 已下载", hint: "已经下载完成，点一下可以再发一次" };
  }
  if (item.download_status === "removed") {
    return item.download_finished_at
      ? { badge: "✓ 已下载过", button: "再次下载", hint: "下载过，任务已从 qBittorrent 移除" }
      : { badge: "✓ 已添加过", button: "再次下载", hint: "加过，任务已从 qBittorrent 移除" };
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
  onReadUpTo,
  flash,
  lang = "zh",
  siteView = false,
}: {
  item: Torrent;
  blur: boolean;
  busy: boolean;
  onOpen: (item: Torrent) => void;
  onDownload: (item: Torrent) => void;
  onCode?: (item: Torrent) => void;
  /** 「已读至此」：这一张及以上都算看过，下次不再显示 */
  onReadUpTo?: (item: Torrent) => void;
  flash?: boolean;
  lang?: "zh" | "src";
  siteView?: boolean;
}) {
  // 手机上「下载」紧挨着「已读至此」，误点会直接把种子发给 qBittorrent。
  // 点一次进入确认态（3 秒后自动复位），再点一次才真的发送；桌面单击照旧。
  const [confirming, setConfirming] = useState(false);
  useEffect(() => {
    if (!confirming) return;
    const timer = window.setTimeout(() => setConfirming(false), 3000);
    return () => window.clearTimeout(timer);
  }, [confirming]);

  const [revealed, setRevealed] = useState(false);
  const [imgLoaded, setImgLoaded] = useState(false);

  const masked = blur && !revealed;
  const res = quality(item.title);
  const showZh = lang !== "src" && Boolean(item.title_zh);
  const pendingZh = lang !== "src" && !item.title_zh && item.title_zh_status === "pending";
  const dl = downloadBadge(item);

  return (
    <article
      className={`card${item.downloaded ? " added" : ""}${!item.downloaded && item.code_downloaded ? " sibling" : ""}${flash ? " flash" : ""}`}
    >
      <div
        className={`cover${masked ? " masked" : ""}${item.cover ? "" : " empty"}`}
        onClick={() => onOpen(item)}
      >
        {item.cover ? (
          <img
            className={`cover-main${imgLoaded ? " loaded" : ""}`}
            src={asset(item.cover)}
            alt=""
            loading="lazy"
            onLoad={() => setImgLoaded(true)}
          />
        ) : (
          <div
            className={`cover-empty ${item.cover_status ?? ""}`}
            style={item.cover_status === "none" ? { background: tileGradient(item.infohash) } : undefined}
          >
            <span className="cover-empty-icon">
              {item.cover_status === "pending" ? "◌" : "▦"}
            </span>
            <span className="cover-empty-text">
              {item.cover_status === "pending"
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
            {onReadUpTo ? (
              <button
                className="ghost-btn read-btn"
                title="这一张和它上面的种子都算看过：下次打开不再显示，本地封面也一起删掉"
                onClick={() => onReadUpTo(item)}
              >
                已读至此
              </button>
            ) : null}
            <button
              className={`primary-btn${dl ? " is-done" : ""}${confirming ? " is-confirming" : ""}`}
              disabled={busy}
              title={confirming ? "再点一次才会真的发给 qBittorrent" : dl?.hint}
              onClick={() => {
                // 已经下过/在下载里的不再问（按钮本身就是「再发一次」，不是误触高发区）
                if (dl || busy) {
                  onDownload(item);
                  return;
                }
                const narrow =
                  typeof window !== "undefined" &&
                  window.matchMedia("(max-width: 640px)").matches;
                if (narrow && !confirming) {
                  setConfirming(true);
                  return;
                }
                setConfirming(false);
                onDownload(item);
              }}
            >
              {confirming ? "确认下载？" : busy ? "添加中…" : dl ? dl.button : "下载"}
            </button>
          </div>
        </div>
      </div>
    </article>
  );
}
