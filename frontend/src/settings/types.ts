// 设置页共用的表单类型、默认值与 settings → 表单的纯转换函数。
import type { SettingsMap } from "../types";

/** 面板统一使用的 toast 回调签名。 */
export type ToastFn = (kind: "ok" | "err" | "info", text: string) => void;

/** qBittorrent 探活结果，和全局类型共用一份定义。 */
export type { ProbeResult } from "../types";

export type Form = {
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
  deferredEnabled: boolean;
  deferredMinSeeders: number;
  deferredInterval: number;
  deferredDays: number;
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

export const EMPTY: Form = {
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
  deferredEnabled: true,
  deferredMinSeeders: 2,
  deferredInterval: 10,
  deferredDays: 7,
  interval: 600,
  maxItems: 300,
  javdbInterval: 3600,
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

export function fromSettings(settings: SettingsMap): Form {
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
    deferredEnabled: bool("qbit.deferred_enabled", true),
    deferredMinSeeders: num("qbit.deferred_min_seeders", 2),
    deferredInterval: num("qbit.deferred_interval", 10),
    deferredDays: num("qbit.deferred_days", 7),
    interval: num("feed.interval_sec", 600),
    maxItems: num("feed.max_items", 300),
    javdbInterval: num("feed.javdb_interval_sec", 3600),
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
