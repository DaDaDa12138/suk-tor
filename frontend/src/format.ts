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

/** 卡片用紧凑时间：26-12-02 14:31（上海，2 位年） */
export function compactDateTime(timestamp: number): string {
  if (!timestamp) return "—";
  return `${dateOnly(timestamp).slice(2)} ${clock(timestamp).slice(6, 11)}`;
}

/** 短时间：11-07 19:24:07（上海） */
export function clock(timestamp: number | null | undefined): string {
  if (!timestamp) return "从未";
  return clockFmt.format(new Date(timestamp * 1000)).replace(/\//g, "-");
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