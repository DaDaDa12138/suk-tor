/** 全站统一时区：所有绝对时间都按上海时间渲染，跟浏览器/服务器所在时区无关。 */
export const TZ = "Asia/Shanghai";

const dateTimeFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: TZ,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const clockFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: TZ,
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const dateMinuteFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: TZ,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

export function bytes(value: number | undefined | null): string {
  if (!value || value <= 0) return "—";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size >= 100 || unit === 0 ? Math.round(size) : size.toFixed(1)} ${units[unit]}`;
}

export function speed(value: number | undefined | null): string {
  if (!value || value <= 0) return "—";
  return `${bytes(value)}/s`;
}

export function relative(timestamp: number): string {
  if (!timestamp) return "—";
  const now = Date.now() / 1000;
  // 番号站的 published_at 是发售日，预购条目会落在未来；直接 clamp 成 0 会全部显示「刚刚」
  const ahead = timestamp - now;
  if (ahead > 86400) {
    const days = Math.round(ahead / 86400);
    return days <= 90 ? `${days} 天后发售` : `${dateTime(timestamp).slice(0, 10)} 发售`;
  }
  if (ahead > 60) return `${Math.ceil(ahead / 3600)} 小时后发售`;
  const diff = Math.max(0, now - timestamp);
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  if (diff < 86400 * 30) return `${Math.floor(diff / 86400)} 天前`;
  return dateTime(timestamp).slice(0, 10);
}

/** 只有日期：2026-12-16（上海）。番号站的发售日只有日期，别补一个假的 00:00:00 上去 */
const dateFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: TZ,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

export function dateOnly(timestamp: number): string {
  if (!timestamp) return "—";
  return dateFmt.format(new Date(timestamp * 1000)).replace(/\//g, "-");
}

/** 完整时间：2026-11-07 19:24:07（上海） */
export function dateTime(timestamp: number | null | undefined): string {
  if (!timestamp) return "—";
  return dateTimeFmt.format(new Date(timestamp * 1000)).replace(/\//g, "-");
}

/** 分钟精度时间：2026-11-07 19:24（上海），不补秒 */
export function dateMinute(timestamp: number | null | undefined): string {
  if (!timestamp) return "—";
  return dateMinuteFmt.format(new Date(timestamp * 1000)).replace(/\//g, "-");
}

/** 卡片用紧凑时间：26-12-02 14:31（上海，2 位年） */
export function compactDateTime(timestamp: number): string {
  if (!timestamp) return "—";
  return `${dateOnly(timestamp).slice(2)} ${clock(timestamp).slice(6, 11)}`;
}

/** 秒精度卡片时间：26-12-02 14:31:07（上海，保留秒） */
export function compactDateTimeSeconds(timestamp: number): string {
  if (!timestamp) return "—";
  return `${dateOnly(timestamp).slice(2)} ${clock(timestamp).slice(6)}`;
}

/** 短时间：11-07 19:24:07（上海） */
export function clock(timestamp: number | null | undefined): string {
  if (!timestamp) return "从未";
  return clockFmt.format(new Date(timestamp * 1000)).replace(/\//g, "-");
}

export type TimeEvidenceFields = {
  torrent_posted_at?: number | null;
  source_published_at?: number | null;
  time_kind?: string | null;
  time_precision?: string | null;
  time_source?: string | null;
  time_conflict?: number | boolean | null;
  time_date?: string | null;
  time_tz?: string | null;
  time_is_proxy?: boolean | null;
  first_seen?: number | null;
  site_release_at?: number | null;
  release_date?: number | null;
  source_kind?: string | null;
  work?: { release_date?: string | null; release_precision?: string | null } | null;
};

export type IssueTimeKind = "torrent_published" | "javbus_share" | "unknown";
export type IssueTimeExpectedKind = "torrent_published" | "javbus_share" | "unknown";

export type IssueTimeEvidence = {
  kind: IssueTimeKind;
  expectedKind: IssueTimeExpectedKind;
  timestamp: number;
  precision: string;
  precisionLabel: string;
  date: string | null;
  tz: string | null;
  conflict: boolean;
  source: string;
  /** 按精度格式化的完整时间（日只给日期，分钟不补秒，秒保留秒；上海时区） */
  display: string | null;
  /** 卡片/版本列表用的紧凑时间（同样保留精度） */
  compact: string | null;
};

export type WorkReleaseEvidence = {
  date: string;
  timestamp: number | null;
  precision: string;
  field: "site_release_at" | "release_date" | "work.release_date";
};

function positiveNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0;
}

export function precisionLabel(precision: string | null | undefined): string {
  switch (String(precision || "").toLowerCase()) {
    case "day":
      return "日期精度";
    case "hour":
      return "小时精度";
    case "minute":
      return "分钟精度";
    case "second":
      return "秒级";
    default:
      return "精度未知";
  }
}

/** 统一按 Asia/Shanghai 展示，但不伪造精度：日只出日期、分钟不补秒、秒保留秒。 */
export function formatEvidenceTime(
  timestamp: number | null | undefined,
  precision: string | null | undefined,
  date?: string | null,
  compact = false,
): string | null {
  const ts = positiveNumber(timestamp);
  if (!ts) return null;
  const p = String(precision || "").toLowerCase();
  const explicitDate = date && date.trim() ? date.trim() : "";
  if (p === "day") return explicitDate || dateOnly(ts);
  if (p === "minute") return compact ? compactDateTime(ts) : dateMinute(ts);
  if (p === "second") return compact ? compactDateTimeSeconds(ts) : dateTime(ts);
  if (p === "hour") {
    const full = `${dateTime(ts).slice(0, 13)}:00`;
    return compact ? `${dateOnly(ts).slice(2)} ${full.slice(11)}` : full;
  }
  // 旧响应精度缺失时不宣称日/分钟/秒；保留时间本身的上海时区展示。
  return compact ? compactDateTime(ts) : dateTime(ts);
}

/**
 * 解析一行 DTO 的来源时间语义。
 *
 * 关键区分：`time_source=javbus_share_date` 的 `source_published_at` 是 JavBus
 * shareDate（分享/上架时间），不是种子发布时间；`torrent_posted_at` 才是显式
 * 可信种子原发布时间。冲突或时间类型不是 source_published 时一律不信任。
 * SourceOption DTO 缺少 time_source 时，仅当 kind=javbus 且只有 source_published_at
 * 的正式字段组合才按 JavBus 分享处理，绝不把 JavBus 的日期猜成种子发布。
 */
export function issueTimeOf(source: TimeEvidenceFields): IssueTimeEvidence {
  const rawSource = String(source.time_source || "").trim();
  const sourceKind = String(source.source_kind || "").trim().toLowerCase();
  const timeKind = String(source.time_kind || "").trim();
  const precision = String(source.time_precision || "unknown").toLowerCase();
  const date = source.time_date?.trim() || null;
  const tz = source.time_tz?.trim() || null;
  const conflict = Boolean(source.time_conflict);
  const tPost = positiveNumber(source.torrent_posted_at);
  const sPub = positiveNumber(source.source_published_at);
  const explicitJavbus = rawSource.toLowerCase().startsWith("javbus");
  const fallbackJavbus = !rawSource && sourceKind === "javbus";
  const trustedKind = timeKind === "source_published" && source.time_is_proxy !== true;
  const expectedKind: IssueTimeExpectedKind = explicitJavbus || (fallbackJavbus && trustedKind)
    ? "javbus_share"
    : trustedKind && tPost > 0
      ? "torrent_published"
      : "unknown";
  const make = (kind: IssueTimeKind, timestamp: number): IssueTimeEvidence => ({
    kind,
    expectedKind,
    timestamp,
    precision,
    precisionLabel: precisionLabel(precision),
    date,
    tz,
    conflict,
    source: rawSource,
    display: formatEvidenceTime(timestamp, precision, date, false),
    compact: formatEvidenceTime(timestamp, precision, date, true),
  });
  if (conflict) return make("unknown", 0);
  // 新契约显式声明代理/不可信时，不再把时间当作有效来源时间；JavBus 仍保留“分享未确认”语义。
  if (source.time_is_proxy === true) return make(explicitJavbus ? "javbus_share" : "unknown", 0);
  if (explicitJavbus) return make("javbus_share", sPub);
  if (!trustedKind) return make("unknown", 0);
  if (fallbackJavbus) return make("javbus_share", sPub || tPost);
  if (tPost > 0) return make("torrent_published", tPost);
  return make("unknown", 0);
}

/** 作品发售日单独取值，绝不回退到种子发布、JavBus 分享或收录时间。 */
export function workReleaseOf(source: TimeEvidenceFields): WorkReleaseEvidence | null {
  const site = positiveNumber(source.site_release_at);
  if (site) return { date: dateOnly(site), timestamp: site, precision: "day", field: "site_release_at" };
  const release = positiveNumber(source.release_date);
  if (release) return { date: dateOnly(release), timestamp: release, precision: "day", field: "release_date" };
  const workDate = source.work?.release_date?.trim();
  if (workDate) {
    return {
      date: workDate,
      timestamp: null,
      precision: String(source.work?.release_precision || "day"),
      field: "work.release_date",
    };
  }
  return null;
}

export function eta(seconds: number | undefined): string {
  if (seconds === undefined || seconds === null) return "—";
  if (seconds >= 8640000) return "∞";
  if (seconds <= 0) return "—";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export function percent(value: number | undefined): string {
  return `${Math.round((value ?? 0) * 1000) / 10}%`;
}

export function stateLabel(state: string | undefined): string {
  const map: Record<string, string> = {
    downloading: "下载中",
    uploading: "做种中",
    stalledDL: "等待中",
    stalledUP: "空闲做种",
    pausedDL: "已暂停",
    pausedUP: "已暂停",
    stoppedDL: "已停止",
    stoppedUP: "已停止",
    queuedDL: "排队中",
    queuedUP: "排队做种",
    checkingDL: "校验中",
    checkingUP: "校验中",
    metaDL: "获取元数据",
    forcedMetaDL: "获取元数据",
    forcedDL: "强制下载",
    forcedUP: "强制做种",
    error: "错误",
    missingFiles: "文件丢失",
    moving: "移动中",
    unknown: "未知",
  };
  return map[state ?? ""] ?? state ?? "未知";
}

/** 从标题里猜画质，纯展示用（不参与筛选）。 */
export function quality(title: string): string | null {
  const text = title.toLowerCase();
  if (/(^|[^a-z])(4k|2160p|uhd)([^a-z]|$)/.test(text)) return "4K";
  if (/(^|[^a-z])(1080p|fhd)([^a-z]|$)/.test(text)) return "1080p";
  if (/(^|[^a-z])(720p|hd)([^a-z]|$)/.test(text)) return "720p";
  if (/(^|[^a-z])(480p|sd)([^a-z]|$)/.test(text)) return "480p";
  if (/(^|[^a-z])vr([^a-z]|$)/.test(text)) return "VR";
  return null;
}