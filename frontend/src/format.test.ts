import { describe, expect, it } from "vitest";
import { bytes, compactDateTime, compactDateTimeSeconds, dateMinute, eta, formatEvidenceTime, issueTimeOf, percent, precisionLabel, quality, speed, stateLabel, workReleaseOf } from "./format";

describe("bytes", () => {
  it("按 1024 进位，小单位保留一位小数", () => {
    expect(bytes(1024)).toBe("1.0 KiB");
    expect(bytes(1536)).toBe("1.5 KiB");
    expect(bytes(3 * 1024 ** 3)).toBe("3.0 GiB");
  });

  it("字节数取整，不做 1.0 这种没意义的精度", () => {
    expect(bytes(512)).toBe("512 B");
  });

  it("空值和 0 都给破折号", () => {
    expect(bytes(0)).toBe("—");
    expect(bytes(undefined)).toBe("—");
    expect(bytes(null)).toBe("—");
  });
});

describe("speed", () => {
  it("没速度时给破折号，有速度时带 /s", () => {
    expect(speed(0)).toBe("—");
    expect(speed(1024 * 1024)).toBe("1.0 MiB/s");
  });
});

describe("eta", () => {
  it("按量级换单位", () => {
    expect(eta(45)).toBe("45s");
    expect(eta(90)).toBe("1m 30s");
    expect(eta(3700)).toBe("1h 1m");
  });

  it("无穷和空值有专门的说法", () => {
    expect(eta(0)).toBe("—");
    expect(eta(undefined)).toBe("—");
    expect(eta(8640000)).toBe("∞");
  });
});

describe("percent", () => {
  it("保留一位小数", () => {
    expect(percent(0.456)).toBe("45.6%");
    expect(percent(1)).toBe("100%");
    expect(percent(undefined)).toBe("0%");
  });
});

describe("quality", () => {
  it("只认分辨率关键词，不猜字幕", () => {
    expect(quality("[4K] ABC-123 标题")).toBe("4K");
    expect(quality("ABC-123 2160p 标题")).toBe("4K");
    expect(quality("ABC-123 [FHD] 标题")).toBe("1080p");
    expect(quality("ABC-123 [720p] 标题")).toBe("720p");
  });

  it("认不出来就返回 null，不要瞎猜", () => {
    expect(quality("ABC-123 [中字] 标题")).toBeNull();
    expect(quality("ABC-123 没有标签")).toBeNull();
  });
});

describe("stateLabel", () => {
  it("认识的映射成中文，不认识的原样透出", () => {
    expect(stateLabel("downloading")).toBe("下载中");
    expect(stateLabel("stalledUP")).toBe("空闲做种");
    expect(stateLabel("somethingElse")).toBe("somethingElse");
    expect(stateLabel(undefined)).toBe("未知");
  });
});

describe("compactDateTime", () => {
  it("按上海时区输出两位年 + 月日时分", () => {
    // 2026-12-02 14:31:00 +08:00
    expect(compactDateTime(1796193060)).toBe("26-12-02 14:31");
  });

  it("空时间给破折号", () => {
    expect(compactDateTime(0)).toBe("—");
  });
});

describe("精度感知的时间格式化", () => {
  const ts = 1796193067; // 2026-12-02 14:31:07 +08:00

  it("日/分钟/秒分别输出，不补假时刻也不丢秒", () => {
    expect(dateMinute(ts)).toBe("2026-12-02 14:31");
    expect(compactDateTimeSeconds(ts)).toBe("26-12-02 14:31:07");
    expect(formatEvidenceTime(ts, "day", "2026-12-02")).toBe("2026-12-02");
    expect(formatEvidenceTime(ts, "day")).toBe("2026-12-02");
    expect(formatEvidenceTime(ts, "minute")).toBe("2026-12-02 14:31");
    expect(formatEvidenceTime(ts, "minute", null, true)).toBe("26-12-02 14:31");
    expect(formatEvidenceTime(ts, "second")).toBe("2026-12-02 14:31:07");
    expect(formatEvidenceTime(ts, "second", null, true)).toBe("26-12-02 14:31:07");
    expect(formatEvidenceTime(0, "second")).toBeNull();
    expect(precisionLabel("day")).toBe("日期精度");
    expect(precisionLabel("minute")).toBe("分钟精度");
    expect(precisionLabel("second")).toBe("秒级");
    expect(precisionLabel("unknown")).toBe("精度未知");
  });
});

describe("issueTimeOf", () => {
  const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
  const dayTs = ts("2026-10-06T00:00:00+08:00");
  const minuteTs = ts("2026-10-06T10:30:00+08:00");
  const secondTs = ts("2026-10-06T10:30:45+08:00");

  it("JavBus share_date 归为分享而不是种子发布，并保留日/分钟/秒与上海时区", () => {
    const day = issueTimeOf({
      time_source: "javbus_share_date", time_kind: "source_published", time_precision: "day",
      torrent_posted_at: null, source_published_at: dayTs,
      time_date: "2026-10-06", time_tz: "Asia/Shanghai", time_conflict: false, time_is_proxy: false,
    });
    expect(day).toMatchObject({
      kind: "javbus_share", timestamp: dayTs, precision: "day",
      display: "2026-10-06", precisionLabel: "日期精度", conflict: false,
    });
    const minute = issueTimeOf({
      time_source: "javbus_share_date", time_kind: "source_published", time_precision: "minute",
      torrent_posted_at: null, source_published_at: minuteTs, time_conflict: false,
    });
    expect(minute).toMatchObject({
      kind: "javbus_share", display: "2026-10-06 10:30", compact: "26-10-06 10:30",
      precisionLabel: "分钟精度",
    });
    const second = issueTimeOf({
      time_source: "javbus_share_date", time_kind: "source_published", time_precision: "second",
      torrent_posted_at: null, source_published_at: secondTs, time_conflict: false,
    });
    expect(second).toMatchObject({
      kind: "javbus_share", display: "2026-10-06 10:30:45", compact: "26-10-06 10:30:45",
      precisionLabel: "秒级",
    });
  });

  it("可信种子原发布时间取 torrent_posted_at，不把只有 source_published_at 的值猜成可信发布", () => {
    const pub = issueTimeOf({
      time_source: "rss_pubdate", time_kind: "source_published", time_precision: "second",
      torrent_posted_at: secondTs, source_published_at: secondTs, time_conflict: false,
    });
    expect(pub).toMatchObject({
      kind: "torrent_published", timestamp: secondTs, display: "2026-10-06 10:30:45",
    });
    const onlySource = issueTimeOf({
      time_source: "rss_pubdate", time_kind: "source_published", time_precision: "second",
      torrent_posted_at: null, source_published_at: secondTs, time_conflict: false,
    });
    expect(onlySource).toMatchObject({ kind: "unknown", timestamp: 0, display: null });
  });

  it("真冲突与缺值不猜测；SourceOption 缺 time_source 时仅在 javbus 来源按分享处理", () => {
    const conflict = issueTimeOf({
      time_source: "javbus_share_date", time_kind: "unknown", time_precision: "day",
      torrent_posted_at: null, source_published_at: dayTs, time_conflict: true,
    });
    expect(conflict).toMatchObject({
      kind: "unknown", expectedKind: "javbus_share", conflict: true, timestamp: 0, display: null,
    });
    const missing = issueTimeOf({
      time_source: "javbus_share_date", time_kind: "source_published", time_precision: "day",
      torrent_posted_at: null, source_published_at: null,
    });
    expect(missing).toMatchObject({ kind: "javbus_share", timestamp: 0, display: null });
    const fallback = issueTimeOf({
      source_kind: "javbus", time_kind: "source_published", time_precision: "minute",
      source_published_at: minuteTs, torrent_posted_at: null,
    });
    expect(fallback).toMatchObject({
      kind: "javbus_share", display: "2026-10-06 10:30", precisionLabel: "分钟精度",
    });
    const proxy = issueTimeOf({
      time_source: "javbus_share_date", time_kind: "source_published", time_precision: "day",
      source_published_at: dayTs, torrent_posted_at: null, time_is_proxy: true,
    });
    expect(proxy).toMatchObject({ kind: "javbus_share", timestamp: 0, display: null });
    const legacy = issueTimeOf({
      time_source: "rss_pubdate", time_kind: "source", time_precision: "second",
      torrent_posted_at: secondTs, source_published_at: secondTs,
    });
    expect(legacy).toMatchObject({ kind: "unknown", timestamp: 0, display: null });
  });
});

describe("workReleaseOf", () => {
  const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);

  it("作品发售独立取正式字段并按日精度显示，不回退分享、发布或收录时间", () => {
    const release = ts("2026-10-01T00:00:00+08:00");
    expect(workReleaseOf({
      site_release_at: release,
      source_published_at: ts("2026-10-06T00:00:00+08:00"),
      first_seen: ts("2026-10-20T00:00:00+08:00"),
    })).toMatchObject({ date: "2026-10-01", field: "site_release_at" });
    expect(workReleaseOf({ release_date: release })).toMatchObject({ date: "2026-10-01", field: "release_date" });
    expect(workReleaseOf({
      work: { release_date: "2026-09-30", release_precision: "day" },
    })).toMatchObject({ date: "2026-09-30", field: "work.release_date", timestamp: null });
    expect(workReleaseOf({
      source_published_at: ts("2026-10-06T00:00:00+08:00"),
      first_seen: ts("2026-10-20T00:00:00+08:00"),
    })).toBeNull();
  });
});