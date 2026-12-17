import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { CodeLive, CodeVersions, LiveVersion, Torrent } from "../types";
import { bytes, compactDateTime, dateOnly, relative } from "../format";
import { Modal, Spinner, useToast } from "../ui";

/**
 * 同一番号的多个版本（不同压制/清晰度/体积）。
 * 每一条独立 infohash 独立展示；体积相近但 hash 不同只标「可能重复」，不做强去重。
 * 默认只显示符合 1–10 GiB 与来源/番号规则的版本；未入选版本折叠保留。
 */
type VersionRow = Torrent & Partial<LiveVersion>;

function confidenceRank(value: string | undefined): number {
  switch (value) {
    case "high":
      return 3;
    case "medium":
      return 2;
    case "low":
      return 1;
    default:
      return 0;
  }
}

function applyLive(items: Torrent[], live: Record<string, LiveVersion>, stale = false): VersionRow[] {
  return items.map((item) => {
    const stat = live[item.infohash];
    if (!stat) return item;
    return {
      ...item,
      seeders: stat.seeders ?? item.seeders,
      leechers: stat.leechers ?? item.leechers,
      completed: stat.completed ?? item.completed,
      quality_label: stat.quality_label ?? item.quality_label,
      quality_tier: stat.quality_tier ?? item.quality_tier,
      quality_evidence: stat.quality_evidence ?? item.quality_evidence,
      quality_confidence: stat.quality_confidence ?? item.quality_confidence,
      eligible: stat.eligible ?? item.eligible,
      sendable: stale ? false : (stat.sendable ?? item.sendable),
      availability: stale ? "expired" : (stat.availability ?? item.availability),
      checked_at: stat.checked_at ?? item.checked_at,
      reasons: stat.reasons ?? item.reasons,
      reason_text: stale ? "上次探测已过期，请重新检测活跃度" : (stat.reason_text ?? item.reason_text),
      recommended: stale ? false : (stat.recommended ?? item.recommended),
      wait_candidate: stat.wait_candidate ?? item.wait_candidate,
    };
  });
}

function seedTime(item: VersionRow): { label: string; note: string; trusted: boolean } {
  const trusted = item.torrent_posted_at || item.source_published_at;
  if (trusted) {
    const label = item.time_precision === "day" ? dateOnly(trusted) : compactDateTime(trusted);
    const precision = item.time_precision === "day" ? "日期" : "时间";
    return { label, note: `种子发布 ${label}（${precision}）`, trusted: true };
  }
  const first = item.first_seen || item.global_first_seen_at;
  return {
    label: first ? compactDateTime(first) : "未知",
    note: first ? `发布时间未知 · 首次发现 ${compactDateTime(first)}` : "发布时间未知",
    trusted: false,
  };
}

function availabilityText(item: VersionRow, threshold: number): string {
  switch (item.availability) {
    case "available":
      return `已实测可发送（做种 ${item.seeders}，阈值 ${threshold}）`;
    case "insufficient":
      return `实测做种不足（做种 ${item.seeders}，阈值 ${threshold}）`;
    case "expired":
      return "上次探测已过期（不视为死种，可重新检测）";
    case "unprobed":
      return "尚未实测（不视为死种）";
    default:
      return "尚未实测（不视为死种）";
  }
}

export function VersionsModal({
  codeKey,
  current,
  onClose,
  onDownload,
  busy,
  sourceId,
}: {
  codeKey: string;
  current: string;
  onClose: () => void;
  onDownload: (item: Torrent) => Promise<boolean>;
  busy: Set<string>;
  /** 当前来源视图：只参与该来源见过的版本与推荐 */
  sourceId?: number;
}) {
  const toast = useToast();
  const liveSeq = useRef(0);
  const [data, setData] = useState<CodeVersions | null>(null);
  const [error, setError] = useState("");
  const [live, setLive] = useState<Record<string, LiveVersion> | null>(null);
  const [threshold, setThreshold] = useState<number | undefined>(undefined);
  const [checking, setChecking] = useState(false);
  const [checkedAt, setCheckedAt] = useState(0);
  const [waiting, setWaiting] = useState<Set<string>>(new Set());
  const [waitingBusy, setWaitingBusy] = useState<Set<string>>(new Set());
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  const LIVE_TTL_SEC = 300;

  useEffect(() => {
    let alive = true;
    liveSeq.current += 1;
    setLive(null);
    setCheckedAt(0);
    setData(null);
    setError("");
    api
      .codeVersions(codeKey, sourceId)
      .then((result) => {
        if (alive) {
          setData(result);
          setThreshold(result.threshold);
        }
      })
      .catch((err: Error) => {
        if (alive) setError(err.message);
      });
    return () => {
      alive = false;
      liveSeq.current += 1;
    };
  }, [codeKey, sourceId]);

  useEffect(() => {
    if (!checkedAt) return;
    setNowSec(Math.floor(Date.now() / 1000));
    const timer = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 30000);
    return () => window.clearInterval(timer);
  }, [checkedAt]);

  const liveExpired = Boolean(checkedAt) && nowSec - checkedAt >= LIVE_TTL_SEC;

  const checkLive = async () => {
    if (checking) return;
    setChecking(true);
    const requestId = ++liveSeq.current;
    try {
      // 5 分钟内复用后端缓存，频繁点击不会放大公共 tracker 探测。
      const out: CodeLive = await api.codeLive(codeKey, false, sourceId);
      if (requestId !== liveSeq.current) return;
      setLive(Object.fromEntries(out.items.map((item) => [item.infohash, item])));
      setCheckedAt(out.checked_at);
      setThreshold(out.threshold);
      const available = out.items.filter((item) => item.sendable).length;
      const source = out.cached ? "缓存结果" : "已探测";
      if (available > 0) toast("ok", `${source}：${available} 个版本达到做种阈值，可发送`);
      else if (out.items.length) toast("info", `${source}：暂无达到做种阈值的版本；可登记等待`);
      else toast("info", `${source}：1–10 GiB 范围内暂无可发送版本`);
    } catch (err) {
      if (requestId === liveSeq.current) toast("err", (err as Error).message);
    } finally {
      if (requestId === liveSeq.current) setChecking(false);
    }
  };

  const rows = useMemo<VersionRow[]>(() => {
    if (!data) return [];
    const merged = applyLive(data.items, live ?? {}, liveExpired);
    return [...merged].sort((a, b) => {
      return (
        Number(Boolean(b.recommended)) - Number(Boolean(a.recommended)) ||
        Number(Boolean(b.sendable)) - Number(Boolean(a.sendable)) ||
        (b.quality_tier ?? 0) - (a.quality_tier ?? 0) ||
        confidenceRank(b.quality_confidence) - confidenceRank(a.quality_confidence) ||
        (b.seeders ?? 0) - (a.seeders ?? 0) ||
        (b.completed ?? 0) - (a.completed ?? 0) ||
        b.size_bytes - a.size_bytes ||
        a.infohash.localeCompare(b.infohash)
      );
    });
  }, [data, live, liveExpired]);

  const eligible = rows.filter((item) => item.eligible);
  const excluded = rows.filter((item) => !item.eligible);

  const approximate = useMemo(() => {
    const marked = new Set<string>();
    for (let i = 0; i < rows.length; i += 1) {
      for (let j = i + 1; j < rows.length; j += 1) {
        const a = rows[i];
        const b = rows[j];
        if (!a.size_bytes || !b.size_bytes) continue;
        const diff = Math.abs(a.size_bytes - b.size_bytes);
        const tolerance = Math.max(1024 * 1024, Math.max(a.size_bytes, b.size_bytes) * 0.01);
        if (diff <= tolerance) {
          marked.add(a.infohash);
          marked.add(b.infohash);
        }
      }
    }
    return marked;
  }, [rows]);

  const waitFor = async (item: VersionRow) => {
    if (waitingBusy.has(item.infohash) || waiting.has(item.infohash)) return;
    setWaitingBusy((prev) => new Set(prev).add(item.infohash));
    try {
      await api.waitDeferred(item.infohash, {
        source_id: item.source_id ?? sourceId,
        evidence_rev: item.evidence_rev,
      });
      setWaiting((prev) => new Set(prev).add(item.infohash));
      toast("ok", "已登记等待该版本；达到做种阈值后才会送入 qB（保留原始 infohash）");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setWaitingBusy((prev) => {
        const next = new Set(prev);
        next.delete(item.infohash);
        return next;
      });
    }
  };

  const send = async (item: VersionRow) => {
    if (busy.has(item.infohash)) return;
    await onDownload(item);
  };

  const row = (item: VersionRow, excludedRow = false) => {
    const isCurrent = item.infohash === current;
    const time = seedTime(item);
    const release = item.site_release_at || item.release_date;
    const stat = live?.[item.infohash];
    const isWaiting = waiting.has(item.infohash);
    const waitBusy = waitingBusy.has(item.infohash);
    const evidence = item.quality_evidence?.length ? item.quality_evidence.join("、") : "无";
    const why = item.reason_text || (item.reasons?.length ? item.reasons.join("；") : "");
    return (
      <div
        key={item.infohash}
        className={`version${isCurrent ? " current" : ""}${excludedRow ? " excluded" : ""}`}
      >
        <div className="version-main">
          <div className="version-title" title={item.title}>
            {item.quality_label ? (
              <span className="chip chip-res">{item.quality_label}</span>
            ) : null}
            {item.recommended ? <span className="chip chip-live">推荐</span> : null}
            {item.sendable ? <span className="chip chip-live">可发送</span> : null}
            {isCurrent ? <span className="chip">当前查看</span> : null}
            {item.title}
          </div>
          <div className="version-meta muted small">
            {bytes(item.size_bytes)} · 来源 {item.source_kind || "未知"} · {time.note}
            {release ? ` · 作品发售 ${dateOnly(release)}` : ""}
          </div>
          <div className="version-meta muted small">
            质量依据：{evidence}
            {item.quality_confidence ? ` · 置信 ${item.quality_confidence}` : ""}
          </div>
          <div className="version-meta muted small">
            活跃度：{availabilityText(item, threshold ?? 0)}
            {item.checked_at || checkedAt
              ? ` · 检测于 ${compactDateTime(item.checked_at || checkedAt)}（${relative(
                  item.checked_at || checkedAt,
                )}）`
              : ""}
            {stat ? ` · 实测 ▲ ${stat.seeders} · ▼ ${stat.leechers} · ✓ ${stat.completed}` : ""}
          </div>
          {item.downloaded || item.code_downloaded ? (
            <div className="version-meta muted small">同番号已下载过（仅提示，不影响选择）</div>
          ) : null}
          {approximate.has(item.infohash) ? (
            <div className="version-meta muted small">
              可能重复：与其它版本体积相近但 infohash 不同（仅提示，不做强去重）
            </div>
          ) : null}
          {excludedRow || !item.eligible ? (
            <div className="version-meta muted small">未入选：{why || "不满足 1–10 GiB 或来源/番号规则"}</div>
          ) : null}
        </div>
        {item.eligible ? (
          item.sendable ? (
            <button
              className="primary-btn"
              disabled={busy.has(item.infohash)}
              onClick={() => send(item)}
            >
              {busy.has(item.infohash)
                ? "发送中…"
                : item.download_status === "completed" || item.downloaded
                  ? "再次发送至 qB"
                  : "发送至 qB"}
            </button>
          ) : (
            <button
              className="ghost-btn"
              disabled={isWaiting || waitBusy}
              onClick={() => waitFor(item)}
              title="未实测或做种不足；只登记等待这个 infohash，不立即发送"
            >
              {isWaiting ? "已登记等待" : waitBusy ? "登记中…" : "等待此种可用"}
            </button>
          )
        ) : (
          <span className="muted small">不可发送</span>
        )}
      </div>
    );
  };

  return (
    <Modal
      title={data?.code ?? codeKey}
      subtitle={`${eligible.length} 个符合 1–10 GiB 的版本 · 独立 infohash 展示 · 做种阈值 ${threshold ?? "—"}${sourceId ? " · 仅当前来源" : ""}`}
      onClose={onClose}
      wide
    >
      {error ? <p className="error">{error}</p> : null}
      {!data && !error ? <Spinner label="加载版本列表…" /> : null}
      {data ? (
        <div className="versions-tools">
          <button className="ghost-btn" onClick={checkLive} disabled={checking}>
            {checking ? "探测中…" : "检测活跃度"}
          </button>
          <span className="muted small">
            {checkedAt
              ? `实时做种 · ${compactDateTime(checkedAt)}（${relative(checkedAt)}）· ${
                  liveExpired
                    ? "已过期，请重新检测（过期结果不视为可发送）"
                    : `约 ${Math.max(1, Math.ceil((LIVE_TTL_SEC - (nowSec - checkedAt)) / 60))} 分钟内有效`
                }`
              : "默认仅展示库内元数据；探测后按实测做种标出可发送版本。未探测不视为死种。"}
          </span>
        </div>
      ) : null}

      {data ? (
        <>
          <div className="versions">
            {eligible.length ? (
              eligible.map((item) => row(item))
            ) : (
              <p className="muted">
                没有符合 1–10 GiB、来源与番号有效的版本；未入选记录保留在下方。
              </p>
            )}
          </div>
          {excluded.length ? (
            <details className="version-excluded">
              <summary>未入选（{excluded.length}）· 超出 1–10 GiB、大小未知或来源不符</summary>
              <div className="versions">{excluded.map((item) => row(item, true))}</div>
            </details>
          ) : null}
        </>
      ) : null}
    </Modal>
  );
}

/** 卡片上显示用：番号 + 版本数。 */
export function codeLabel(item: Torrent): string | null {
  if (!item.code) return null;
  const variants = item.version_count ?? item.variants ?? 0;
  return variants > 1 ? `${item.code} ×${variants}` : item.code;
}
