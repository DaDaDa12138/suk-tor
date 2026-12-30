import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import { compactDateTime, compactDateTimeSeconds } from "../format";
import type { CodeVersions, DeferredItem, SourceOption, Torrent } from "../types";

const codeVersions = vi.fn();
const codeLive = vi.fn();
const waitDeferred = vi.fn();
const deferred = vi.fn();

vi.mock("../api", () => ({
  asset: (path: string) => path,
  api: {
    codeVersions: (...args: unknown[]) => codeVersions(...args),
    codeLive: (...args: unknown[]) => codeLive(...args),
    waitDeferred: (...args: unknown[]) => waitDeferred(...args),
    deferred: (...args: unknown[]) => deferred(...args),
  },
}));

import { VersionsModal } from "./VersionsModal";
import { resetSmartStore, setSmart } from "../smart";

const HASH_A = "a".repeat(40);
const HASH_B = "b".repeat(40);
const HASH_C = "c".repeat(40);

function version(infohash: string, over: Partial<Torrent> = {}): Torrent {
  const base = {
    infohash,
    title: `【1080p】测试版本 ${infohash.slice(0, 4)}`,
    size_bytes: 6 * 1024 ** 3,
    seeders: 0,
    leechers: 0,
    completed: 0,
    source_kind: "javdb",
    code: "ABC-001",
    code_key: "ABC001",
    first_seen: 1_800_000_000,
    quality_label: "1080p",
    quality_tier: 3,
    quality_confidence: "high",
    quality_evidence: ["1080p"],
    eligible: true,
    sendable: false,
    availability: "unprobed",
    reasons: [],
    reason_text: "",
    ...over,
  } as Torrent;
  const options = over.source_options ?? [
    {
      source_id: over.source_id ?? 1,
      name: "JavDB 主源",
      kind: base.source_kind ?? "javdb",
      enabled: true,
      via: "relation",
      evidence_source: "source",
      evidence_rev: `rev-${infohash.slice(0, 4)}`,
      title: base.title,
      work_title: base.work_title ?? "",
      version_tags: base.version_tags ?? "",
      size_bytes: base.size_bytes,
      size_conflict: Boolean(base.size_conflict),
      first_seen: base.first_seen,
      time_kind: base.time_kind ?? "first_seen",
      time_precision: base.time_precision ?? "unknown",
      torrent_posted_at: base.torrent_posted_at ?? null,
      source_published_at: base.source_published_at ?? null,
      quality_label: base.quality_label,
      quality_tier: base.quality_tier,
      quality_evidence: base.quality_evidence,
      quality_confidence: base.quality_confidence,
      eligible: base.eligible,
      sendable: base.sendable,
      availability: base.availability,
      checked_at: base.checked_at ?? 0,
      reasons: base.reasons ?? [],
      reason_text: base.reason_text ?? "",
    },
  ];
  return { ...base, source_options: options } as Torrent;
}

function payload(items: Torrent[], over: Partial<CodeVersions> = {}): CodeVersions {
  return { code: "ABC-001", code_key: "ABC001", items, threshold: 2, probed: false, ...over } as CodeVersions;
}

type WaitItemFixture = DeferredItem & {
  source_id?: number | null;
  auth_source_id?: number | null;
  evidence_rev?: string | null;
  selected_rev?: string | null;
};

function deferredItem(hash: string, over: Partial<WaitItemFixture> = {}): WaitItemFixture {
  return {
    infohash: hash,
    status: "authorized_waiting",
    policy_state: "authorized",
    auth_state: "authorized",
    scope: "exact_hash",
    selected_source_id: 1,
    auth_source_id: 1,
    source_id: 1,
    evidence_rev: "rev-1",
    checking: false,
    auto_execute: true,
    retry_allowed: true,
    retry_action: "retry",
    retry_reason: null,
    ...over,
  };
}

function deferredPage(items: WaitItemFixture[]) {
  return {
    ok: true,
    items,
    stats: { enabled: true, waiting: items.length, sent: 0, cancelled: 0, expired: 0, due: 0, interval: 600, days: 7 },
    total: items.length,
    limit: 200,
    offset: 0,
    status: "",
    q: "",
    sort: "last_at",
    has_more: false,
  };
}

function deferredPromise<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function sourceOption(
  source_id: number,
  name: string,
  kind: string,
  over: Partial<SourceOption> = {},
): SourceOption {
  return {
    source_id,
    name,
    kind,
    enabled: true,
    via: "relation",
    evidence_source: "source",
    evidence_rev: `rev-${source_id}`,
    title: `测试版本 ${source_id}`,
    work_title: "",
    version_tags: "",
    size_bytes: 6 * 1024 ** 3,
    size_conflict: 0,
    first_seen: 1_800_000_000,
    time_kind: "source_published",
    time_precision: "second",
    torrent_posted_at: null,
    source_published_at: null,
    quality_label: "1080p",
    quality_tier: 3,
    quality_evidence: ["1080p"],
    quality_confidence: "high",
    eligible: true,
    sendable: false,
    availability: "unprobed",
    checked_at: 0,
    reasons: [],
    reason_text: "",
    ...over,
  };
}

beforeEach(() => {
  codeVersions.mockReset();
  codeLive.mockReset();
  waitDeferred.mockReset();
  deferred.mockReset();
  resetSmartStore();
});

describe("VersionsModal", () => {
  it("独立 infohash 展示，相近体积只标可能重复，不做强去重", async () => {
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_A, { size_bytes: 6 * 1024 ** 3 }),
        version(HASH_B, { size_bytes: 6 * 1024 ** 3 + 1024 }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getAllByText(/测试版本/)).toHaveLength(2));
    expect(screen.getAllByText(/可能重复/)).toHaveLength(2);
    expect(screen.getByText("当前查看")).toBeTruthy();
  });

  it("保留后端顺序，库内优选与未入选分组折叠并给出原因", async () => {
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_C, {
          size_bytes: 25 * 1024 ** 3,
          eligible: false,
          availability: "unprobed",
          quality_label: "2160p",
          quality_tier: 4,
          reason_text: "大小不在 1 GiB ≤ 大小 < 10 GiB 范围",
        }),
        version(HASH_B, { sendable: true, availability: "available", seeders: 3 }),
        version(HASH_A, { recommended: true, sendable: true, availability: "available", seeders: 5 }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_B} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText("库内最大候选")).toBeTruthy());
    const rows = document.querySelectorAll(".versions .version");
    expect(rows[0].textContent).toContain(HASH_B.slice(0, 4));
    expect(rows[1].textContent).toContain(HASH_A.slice(0, 4));
    const excluded = document.querySelector("details.version-excluded");
    expect(excluded?.textContent).toContain("未入选（1）");
    expect(excluded?.textContent).toContain("大小不在 1 GiB ≤ 大小 < 10 GiB 范围");
    expect(within(excluded as HTMLElement).queryByRole("button", { name: /发送此版本至 qB/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_C.slice(0, 8)}` }));
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    expect(within(bar).getByRole("button", { name: "不可发送" })).toBeDisabled();
  });

  it("工作台按符合条件/全部/未入选切换，未入选也能单独查看", async () => {
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_C, { eligible: false, size_bytes: 25 * 1024 ** 3, reason_text: "大小不在 1–10 GiB 范围" }),
        version(HASH_B, { sendable: true, availability: "available", seeders: 3 }),
        version(HASH_A, { recommended: true, sendable: true, availability: "available", seeders: 5 }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_B} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("group", { name: "版本对比工作台" })).toBeTruthy());
    const mainList = () => document.querySelector(".versions-workbench > .versions") as HTMLElement;
    expect(mainList().querySelectorAll(".version")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: /未入选 1/ }));
    const rows = mainList().querySelectorAll(".version");
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain(HASH_C.slice(0, 4));
    expect(document.querySelector("details.version-excluded")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /全部 3/ }));
    expect(mainList().querySelectorAll(".version")).toHaveLength(3);
  });

  it("先选择版本再操作：可发送走确认发送，未达标走等待登记", async () => {
    waitDeferred.mockResolvedValue({ ok: true });
    const onDownload = vi.fn(async () => true);
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_A, { sendable: true, availability: "available", seeders: 4 }),
        version(HASH_B, { sendable: false, availability: "insufficient", seeders: 0 }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={onDownload} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` })).toBeTruthy());
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    expect(within(bar).queryByRole("button", { name: "发送此版本至 qB" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_B.slice(0, 8)}` }));
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledWith(HASH_B, {
      source_id: 1,
      evidence_rev: "rev-bbbb",
    }));
    expect(onDownload).not.toHaveBeenCalled();
    expect(await screen.findByText(/已登记等待此版本/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    fireEvent.click(within(bar).getByRole("button", { name: "发送此版本至 qB" }));
    await waitFor(() => expect(onDownload).toHaveBeenCalledWith(
      expect.objectContaining({ infohash: HASH_A }),
      { source_id: 1, evidence_rev: "rev-aaaa" },
    ));
    expect(confirmSpy).toHaveBeenCalled();
    confirmSpy.mockRestore();
  });

  it("探测后合并实测状态，未达标版本不会变成可发送", async () => {
    codeVersions.mockResolvedValue(payload([version(HASH_A)]));
    const liveItem = version(HASH_A, {
      seeders: 0,
      sendable: false,
      availability: "insufficient",
      checked_at: 1_800_000_100,
    });
    codeLive.mockResolvedValue({
      code: "ABC-001",
      code_key: "ABC001",
      threshold: 2,
      checked_at: 1_800_000_100,
      cached: false,
      items: [{ ...liveItem, infohash: HASH_A, seeders: 0, leechers: 0, completed: 0 }],
    });
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: "实测整作品做种" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "实测整作品做种" }));
    await waitFor(() => expect(codeLive).toHaveBeenCalledWith("ABC001", false, undefined));
    await waitFor(() => expect(screen.getByText(/实测做种不足/)).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    expect(within(bar).queryByRole("button", { name: "发送此版本至 qB" })).toBeNull();
    expect(within(bar).getByRole("button", { name: "等待此版本可用并发送" })).toBeTruthy();
  });

  it("版本列表与实测都限定当前来源，并复用后端缓存（refresh=false）", async () => {
    codeVersions.mockResolvedValue(payload([version(HASH_A)]));
    codeLive.mockResolvedValue({ code: "ABC-001", code_key: "ABC001", threshold: 2, checked_at: 1_800_000_100, cached: true, items: [] });
    render(<ToastHost><VersionsModal codeKey="ABC001" sourceId={7} current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(codeVersions).toHaveBeenCalledWith("ABC001", 7, undefined, undefined));
    fireEvent.click(screen.getByRole("button", { name: "实测整作品做种" }));
    await waitFor(() => expect(codeLive).toHaveBeenCalledWith("ABC001", false, 7));
    expect(screen.getByText(/仅当前来源/)).toBeTruthy();
  });

  it("旧版本 time_kind=source 的上传时间不再当作种子发布时间", async () => {
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_A, { time_kind: "source", published_at: 1_799_000_000, torrent_posted_at: null, source_published_at: null, first_seen: 1_800_000_000, time_is_proxy: true }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(/发布时间未确认 · 首次发现/)).toBeTruthy());
    expect(screen.queryByText(/种子发布 /)).toBeNull();
  });

  it("种子发布时间未知时显示首次发现代理，日期精度不伪造时刻", async () => {
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_A, { time_kind: "first_seen", time_is_proxy: true, first_seen: 1_800_000_000, time_precision: "second" }),
        version(HASH_B, {
          time_kind: "source_published",
          torrent_posted_at: 1_799_000_000,
          time_precision: "day",
          time_is_proxy: false,
          size_bytes: 5 * 1024 ** 3,
        }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(/发布时间未确认 · 首次发现/)).toBeTruthy());
    expect(screen.getByText(/种子发布 .*（日期精度）/)).toBeTruthy();
  });

  it("同 hash 多来源选择不串上下文：JavBus 显示分享（分钟），Nyaa 显示种子发布（秒），作品发售单独", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const shareMinute = ts("2026-10-06T10:30:00+08:00");
    const upload = ts("2026-10-07T12:34:56+08:00");
    const release = ts("2026-10-01T00:00:00+08:00");
    const row = version(HASH_A, {
      source_id: 2,
      source_kind: "nyaa",
      time_source: "rss_pubdate",
      time_kind: "source_published",
      time_precision: "second",
      torrent_posted_at: upload,
      source_published_at: upload,
      time_is_proxy: false,
      time_conflict: false,
      site_release_at: release,
      work: {
        work_key: "ABC-001", work_id: "ABC-001", title: "测试作品",
        release_date: "2026-10-01", release_precision: "day", properties: [], tags: [],
      },
      source_options: [
        sourceOption(2, "Nyaa 镜像", "nyaa", {
          time_kind: "source_published", time_precision: "second",
          torrent_posted_at: upload, source_published_at: upload,
          site_release_at: release,
        }),
        sourceOption(1, "JavBus 正式源", "javbus", {
          time_kind: "source_published", time_precision: "minute",
          torrent_posted_at: null, source_published_at: shareMinute,
          site_release_at: release,
        }),
      ],
    });
    codeVersions.mockResolvedValue(payload([row]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(new RegExp(`种子发布 ${compactDateTimeSeconds(upload)}（秒级）`))).toBeTruthy());
    expect(screen.getAllByText(/作品发售 2026-10-01/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/JavBus 分享 /)).toBeNull();

    const select = screen.getByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    fireEvent.change(select, { target: { value: "1" } });
    await waitFor(() => expect(screen.getByText(new RegExp(`JavBus 分享 ${compactDateTime(shareMinute)}（分钟精度）`))).toBeTruthy());
    expect(screen.queryByText(/种子发布 /)).toBeNull();
    expect(screen.queryByText(/10:30:00/)).toBeNull();
    expect(screen.getByText(/JavBus 分享时间（不是种子发布时间）/)).toBeTruthy();
    expect(screen.getAllByText(/作品发售 2026-10-01/).length).toBeGreaterThan(0);

    fireEvent.change(select, { target: { value: "2" } });
    await waitFor(() => expect(screen.getByText(new RegExp(`种子发布 ${compactDateTimeSeconds(upload)}（秒级）`))).toBeTruthy());
    expect(screen.queryByText(/JavBus 分享 /)).toBeNull();
    expect(screen.getByText(/可信种子发布时间/)).toBeTruthy();
  });

  it("同 hash 新契约选源整体替换证据：JavBus 真实冲突与 Nyaa 秒精度切换，不串行级/别源字段", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const upload = ts("2026-10-07T12:34:56+08:00");
    const javbusRelease = ts("2026-09-30T00:00:00+08:00");
    const rowRelease = ts("2025-01-01T00:00:00+08:00");
    const row = version(HASH_A, {
      source_id: 2,
      source_kind: "nyaa",
      time_source: "rss_pubdate",
      time_kind: "source_published",
      time_precision: "second",
      torrent_posted_at: upload,
      source_published_at: upload,
      time_conflict: false,
      time_is_proxy: false,
      time_raw: "row-raw",
      site_release_at: rowRelease,
      first_seen: 1_800_000_000,
      source_options: [
        sourceOption(2, "Nyaa 镜像", "nyaa", {
          time_source: "rss_pubdate", time_kind: "source_published", time_precision: "second",
          torrent_posted_at: upload, source_published_at: upload,
          time_conflict: false, time_date: null, time_tz: null, time_raw: "nyaa-raw",
          time_is_proxy: false,
          work: { release_date: "2026-10-01", release_precision: "day" },
        }),
        sourceOption(1, "JavBus 正式源", "javbus", {
          time_source: "javbus_share_date", time_kind: "unknown", time_precision: "unknown",
          torrent_posted_at: null, source_published_at: null,
          time_conflict: true, time_date: null, time_tz: null, time_raw: "2026-10-06|2026-10-07",
          time_is_proxy: true, site_release_at: javbusRelease,
        }),
      ],
    });
    codeVersions.mockResolvedValue(payload([row]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(new RegExp(`种子发布 ${compactDateTimeSeconds(upload)}（秒级）`))).toBeTruthy());
    expect(screen.getAllByText(/作品发售 2025-01-01/).length).toBeGreaterThan(0);

    const select = screen.getByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    fireEvent.change(select, { target: { value: "1" } });
    await waitFor(() => expect(screen.getByText(/时间证据冲突，JavBus 分享未确认/)).toBeTruthy());
    expect(screen.queryByText(/种子发布 /)).toBeNull();
    expect(screen.getByText(/原始时间证据：2026-10-06\|2026-10-07/)).toBeTruthy();
    expect(screen.getByText(/来源 javbus_share_date/)).toBeTruthy();
    expect(screen.getAllByText(/作品发售 2026-09-30/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/作品发售 2025-01-01/)).toBeNull();
    expect(screen.queryByText(/作品发售 2026-10-01/)).toBeNull();

    fireEvent.change(select, { target: { value: "2" } });
    await waitFor(() => expect(screen.getByText(new RegExp(`种子发布 ${compactDateTimeSeconds(upload)}（秒级）`))).toBeTruthy());
    expect(screen.queryByText(/时间证据冲突/)).toBeNull();
    expect(screen.getByText(/原始时间证据：nyaa-raw/)).toBeTruthy();
    expect(screen.getAllByText(/作品发售 2026-10-01/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/作品发售 2026-09-30/)).toBeNull();
  });

  it("旧接口多来源缺本源冲突/发售字段时保守降级，不拿全局冲突或行级发售填本源", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const upload = ts("2026-10-07T12:34:56+08:00");
    const rowRelease = ts("2025-01-01T00:00:00+08:00");
    const row = version(HASH_A, {
      source_id: 2,
      source_kind: "nyaa",
      time_source: "rss_pubdate",
      time_kind: "source_published",
      time_precision: "second",
      torrent_posted_at: upload,
      source_published_at: upload,
      time_conflict: true,
      site_release_at: rowRelease,
      first_seen: 1_800_000_000,
      source_options: [
        sourceOption(2, "Nyaa 镜像", "nyaa", {
          time_kind: "source_published", time_precision: "second",
          torrent_posted_at: upload, source_published_at: upload,
        }),
        sourceOption(1, "JavBus 正式源", "javbus", {
          time_kind: "source_published", time_precision: "day",
          torrent_posted_at: null, source_published_at: ts("2026-10-06T00:00:00+08:00"),
        }),
      ],
    });
    codeVersions.mockResolvedValue(payload([row]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    const select = await screen.findByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    fireEvent.change(select, { target: { value: "2" } });
    await waitFor(() => expect(screen.getByText(new RegExp(`种子发布 ${compactDateTimeSeconds(upload)}（秒级）`))).toBeTruthy());
    expect(screen.queryByText(/时间证据冲突/)).toBeNull();
    expect(screen.queryByText(/作品发售 2025-01-01/)).toBeNull();
    expect(screen.getByText(/作品发售日期未知/)).toBeTruthy();
  });

  it("JavBus 单来源版本保留日精度与 Asia/Shanghai，作品发售独立", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const shareDay = ts("2026-10-06T00:00:00+08:00");
    const release = ts("2026-10-01T00:00:00+08:00");
    const row = version(HASH_A, {
      source_id: 1,
      source_kind: "javbus",
      time_source: "javbus_share_date",
      time_kind: "source_published",
      time_precision: "day",
      torrent_posted_at: null,
      source_published_at: shareDay,
      time_date: "2026-10-06",
      time_tz: "Asia/Shanghai",
      time_conflict: false,
      time_is_proxy: false,
      site_release_at: release,
      source_options: [
        sourceOption(1, "JavBus 正式源", "javbus", {
          time_kind: "source_published", time_precision: "day",
          torrent_posted_at: null, source_published_at: shareDay,
        }),
      ],
    });
    codeVersions.mockResolvedValue(payload([row]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(/JavBus 分享 2026-10-06（日期精度）/)).toBeTruthy());
    expect(screen.queryByText(/种子发布 /)).toBeNull();
    expect(screen.getAllByText(/作品发售 2026-10-01/).length).toBeGreaterThan(0);
    expect(screen.getByText(/JavBus 分享时间（不是种子发布时间）/)).toBeTruthy();
    expect(screen.getByText(/来源地日期 2026-10-06（Asia\/Shanghai）/)).toBeTruthy();
  });

  it("JavBus 单来源版本真冲突不猜测，不显示为种子发布", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const shareDay = ts("2026-10-06T00:00:00+08:00");
    const row = version(HASH_A, {
      source_id: 1,
      source_kind: "javbus",
      time_source: "javbus_share_date",
      time_kind: "source_published",
      time_precision: "day",
      torrent_posted_at: null,
      source_published_at: shareDay,
      time_date: "2026-10-06",
      time_tz: "Asia/Shanghai",
      time_conflict: true,
      first_seen: 1_800_000_000,
      source_options: [
        sourceOption(1, "JavBus 正式源", "javbus", {
          time_kind: "source_published", time_precision: "day",
          torrent_posted_at: null, source_published_at: shareDay,
        }),
      ],
    });
    codeVersions.mockResolvedValue(payload([row]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(/时间证据冲突，JavBus 分享未确认 · 首次发现/)).toBeTruthy());
    expect(screen.queryByText(/种子发布 /)).toBeNull();
    expect(screen.queryByText(/JavBus 分享 2026-10-06/)).toBeNull();
  });

  it("JavBus 单来源版本分享时间缺失时不猜测，作品发售与收录时间不冒充", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const release = ts("2026-10-01T00:00:00+08:00");
    const row = version(HASH_A, {
      source_id: 1,
      source_kind: "javbus",
      time_source: "javbus_share_date",
      time_kind: "unknown",
      time_precision: "unknown",
      torrent_posted_at: null,
      source_published_at: null,
      time_conflict: false,
      time_is_proxy: true,
      first_seen: 1_800_000_000,
      site_release_at: release,
      source_options: [
        sourceOption(1, "JavBus 正式源", "javbus", {
          time_kind: "unknown", time_precision: "unknown",
          torrent_posted_at: null, source_published_at: null,
        }),
      ],
    });
    codeVersions.mockResolvedValue(payload([row]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(/JavBus 分享未确认 · 首次发现/)).toBeTruthy());
    expect(screen.queryByText(/种子发布 /)).toBeNull();
    expect(screen.queryByText(/2026-10-06/)).toBeNull();
    expect(screen.getAllByText(/作品发售 2026-10-01/).length).toBeGreaterThan(0);
  });

  it("从新发现打开时默认只看当前筛选命中，窗口/全部只放宽查看", async () => {
    const discover = { category: "all", days: 1, anchor: 1_800_000_100 };
    const a = version(HASH_A, { discovery_categories: ["all", "new_version"], discovered_at: 1_800_000_050 });
    const b = version(HASH_B, { size_bytes: 8 * 1024 ** 3 });
    codeVersions.mockResolvedValue(
      payload([a, b], {
        hit_items: [a],
        window_items: [a, b],
        all_items: [a, b],
        hit_count: 1,
        window_count: 2,
        all_count: 2,
        discover: { ...discover, since: 1_800_000_100 - 86400 },
      }),
    );
    render(
      <ToastHost>
        <VersionsModal codeKey="ABC001" current={HASH_A} discover={discover} onClose={() => {}} onDownload={async () => true} busy={new Set()} />
      </ToastHost>,
    );
    await waitFor(() => expect(screen.getByRole("button", { name: "当前筛选命中 1" })).toBeTruthy());
    expect(screen.getByRole("button", { name: "本窗口全部事件 2" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "全部已知版本 2" })).toBeTruthy();
    expect(codeVersions).toHaveBeenCalledWith("ABC001", undefined, discover, undefined);
    expect(screen.queryByRole("button", { name: "选择版本 bbbbbbbb" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "全部已知版本 2" }));
    await waitFor(() => expect(screen.getByText(/浏览只读/)).toBeTruthy());
    expect(screen.getByRole("button", { name: "选择版本 bbbbbbbb" })).toBeTruthy();
  });

  it("并排对比只比较已加载数据，最多 3 个", async () => {
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_A, { seeders: 4 }),
        version(HASH_B, { size_bytes: 8 * 1024 ** 3, seeders: 9 }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: "加入对比 aaaaaaaa" })).toBeTruthy());
    expect(screen.queryByRole("region", { name: "版本并排对比" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "加入对比 aaaaaaaa" }));
    expect(screen.queryByRole("region", { name: "版本并排对比" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "加入对比 bbbbbbbb" }));
    const region = await screen.findByRole("region", { name: "版本并排对比" });
    expect(within(region).getByText(/并排对比（2\/3）/)).toBeTruthy();
    expect(within(region).getByText(/体积差（最大−最小）：2\.0 GiB/)).toBeTruthy();
    expect(codeLive).not.toHaveBeenCalled();
  });

  it("展示智能下载的版本决定并预选命中版本，但不自动发送", async () => {
    const onDownload = vi.fn(async () => true);
    codeVersions.mockResolvedValue(payload([
      version(HASH_A, { sendable: true, availability: "available", seeders: 3 }),
      version(HASH_B, { sendable: true, availability: "available", seeders: 9, size_bytes: 8 * 1024 ** 3, quality_label: "4K", quality_tier: 4, quality_evidence: ["2160p"] }),
    ]));
    setSmart("c:ABC001", {
      key: "c:ABC001", requestId: "req-smart-1", status: "sent", startedAt: 1_800_000_000,
      result: {
        ok: true, request_id: "req-smart-1", status: "sent",
        selected: {
          code: "ABC-001", code_key: "ABC001", infohash: HASH_B, source_id: 1,
          evidence_rev: "rev-bbbb", source_name: "JavDB 主源", quality_label: "4K",
          size_bytes: 8 * 1024 ** 3, seeders: 9, checked_at: 1_800_000_000,
        },
        candidate_summary: { included: 3, excluded: 1, probed: 2, available: 2, unknown: 0, truncated: false, reason: "有限比较：已核验 2 / 候选 3" },
        qbit_result: { ok: true, accepted: true },
      },
    });
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={onDownload} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByText(/展开版本决定 · 已核验 2 \/ 候选 3/)).toBeTruthy());
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    await waitFor(() => expect(within(bar).getByRole("button", { name: "发送此版本至 qB" })).toBeTruthy());
    expect(screen.getByText(/本次服务端选择：ABC-001 · 8.0 GiB · 4K（不影响发送）/)).toBeTruthy();
    expect(screen.getAllByText(/有限比较：已核验 2 \/ 候选 3/).length).toBeGreaterThan(0);
    expect(onDownload).not.toHaveBeenCalled();
  });

  it("智能决定遇到 no_eligible + fallback rate_limited 显示明确上游限流", async () => {
    const generic = "原来源没有合格候选，JavBus 兜底暂时不可用；未发送";
    codeVersions.mockResolvedValue(payload([version(HASH_A)]));
    setSmart("c:ABC001", {
      key: "c:ABC001", requestId: "req-rate-1", status: "no_eligible", startedAt: 1_800_000_000,
      result: {
        ok: false, request_id: "req-rate-1", status: "no_eligible", error: generic,
        submit_disposition: "not_attempted",
        fallback_attempted: true, fallback_result: "rate_limited", fallback_reason: "rate_limited",
      },
    });
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(document.querySelector(".smart-decision-err")).toBeTruthy());
    const text = document.querySelector(".smart-decision-err")?.textContent ?? "";
    expect(text).toMatch(/上游.*限流/);
    expect(text).not.toContain(generic);
  });

  it("智能决定限流时展开详情不重复旧通用候选说明，保留候选漏斗与原因", async () => {
    const generic = "原来源没有合格候选，JavBus 兜底暂时不可用；未发送";
    codeVersions.mockResolvedValue(payload([version(HASH_A)]));
    setSmart("c:ABC001", {
      key: "c:ABC001", requestId: "req-rate-detail", status: "no_eligible", startedAt: 1_800_000_000,
      result: {
        ok: false, request_id: "req-rate-detail", status: "no_eligible", error: generic,
        submit_disposition: "not_attempted",
        fallback_attempted: true, fallback_result: "unavailable", fallback_reason: "rate_limited",
        candidate_summary: {
          unique_hashes: 1, included: 1, excluded: 2, probed: 1, verified: 1,
          available: 0, below: 1, unknown: 0, truncated: false, unprobed: 0,
          scope_total: 3, primary_reasons: { below: 1 }, reason: generic,
        },
      },
    });
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(document.querySelector(".smart-decision")).toBeTruthy());
    const decision = document.querySelector(".smart-decision") as HTMLElement;
    expect(decision.textContent).toMatch(/上游.*限流/);
    expect(decision.textContent).not.toContain(generic);
    expect((decision.textContent?.match(/JavBus 上游限流/g) ?? []).length).toBe(1);
    expect(decision.textContent).toContain("候选漏斗");
    expect(decision.textContent).toContain("主要未入选原因");
    expect(decision.textContent).toContain("below ×1");
  });

  it("等待状态绑定 hash + 来源 + 证据版本，切换来源需显式更改单条授权", async () => {
    waitDeferred.mockResolvedValue({ ok: true });
    const multi = version(HASH_A, {
      source_options: [sourceOption(1, "来源一", "nyaa"), sourceOption(2, "来源二", "nyaa")],
      sendable: false,
      eligible: true,
      availability: "unprobed",
    });
    codeVersions.mockResolvedValue(payload([multi]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    const select = await screen.findByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    fireEvent.change(select, { target: { value: "1" } });
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledWith(HASH_A, {
      source_id: 1,
      evidence_rev: "rev-1",
    }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.change(select, { target: { value: "2" } });
    const change = await within(bar).findByRole("button", { name: "更改等待来源并发送" });
    expect(change).toBeEnabled();
    expect(within(bar).getByText(/不会创建第二份授权/)).toBeInTheDocument();
    fireEvent.click(change);
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(2));
    expect(waitDeferred).toHaveBeenLastCalledWith(HASH_A, {
      source_id: 2,
      evidence_rev: "rev-2",
    });
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByRole("button", { name: "更改等待来源并发送" })).toBeEnabled();
  });

  it("等待请求进行中切源不冒认新来源忙碌，失败不标记已等待", async () => {
    let rejectWait: (err: Error) => void = () => undefined;
    waitDeferred.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectWait = reject; }));
    const multi = version(HASH_A, {
      source_options: [sourceOption(1, "来源一", "nyaa"), sourceOption(2, "来源二", "nyaa")],
      sendable: false,
      eligible: true,
      availability: "unprobed",
    });
    codeVersions.mockResolvedValue(payload([multi]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    const select = await screen.findByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    fireEvent.change(select, { target: { value: "1" } });
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(1));

    fireEvent.change(select, { target: { value: "2" } });
    expect(within(bar).getByRole("button", { name: "正在登记其他来源…" })).toBeDisabled();
    expect(within(bar).queryByRole("button", { name: "登记中…" })).toBeNull();

    await act(async () => {
      rejectWait(new Error("后台 worker 未运行"));
      await Promise.resolve();
    });
    expect(await screen.findByText(/后台 worker 未运行/)).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "等待此版本可用并发送" })).toBeEnabled();
    expect(within(bar).queryByRole("button", { name: "已登记等待" })).toBeNull();
    expect(waitDeferred).toHaveBeenCalledTimes(1);
  });

  it("更改来源的等待登记失败时保留原来源授权状态，不把拒绝改成成功", async () => {
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new Error("正在复检或发送，请等待本轮结果"));
    deferred.mockResolvedValue(deferredPage([deferredItem(HASH_A, {
      checking: true,
      auto_execute: true,
      retry_allowed: false,
      retry_action: null,
      retry_reason: "正在复检或发送，请等待本轮结果",
    })]));
    const multi = version(HASH_A, {
      source_options: [sourceOption(1, "来源一", "nyaa"), sourceOption(2, "来源二", "nyaa")],
      sendable: false,
      eligible: true,
      availability: "unprobed",
    });
    codeVersions.mockResolvedValue(payload([multi]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    const select = await screen.findByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    fireEvent.change(select, { target: { value: "1" } });
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(1));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/正在复检或发送/)).toBeInTheDocument();
    await waitFor(() => expect(deferred).toHaveBeenCalledWith(expect.objectContaining({ q: HASH_A, status: "", limit: 200 })));
    expect(within(bar).getByRole("button", { name: "更改等待来源并发送" })).toBeEnabled();

    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
  });
});

describe("F4 等待授权冲突与只读状态核对", () => {
  async function openMulti(options = [sourceOption(1, "来源一", "nyaa"), sourceOption(2, "来源二", "nyaa")]) {
    const multi = version(HASH_A, {
      source_options: options,
      sendable: false,
      eligible: true,
      availability: "unprobed",
    });
    codeVersions.mockResolvedValue(payload([multi]));
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    const select = await screen.findByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    const bar = screen.getByRole("region", { name: "已选版本操作" });
    fireEvent.change(select, { target: { value: "1" } });
    return { select, bar };
  }

  it("真实 409 阻断后按只读状态清除旧等待，旧来源可显式重新登记且不自动提交", async () => {
    const conflict = Object.assign(new Error("该版本的来源证据已更新，请刷新版本列表后重试"), {
      status: 409,
      body: { detail: "该版本的来源证据已更新，请刷新版本列表后重试" },
    });
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(conflict)
      .mockResolvedValueOnce({ ok: true });
    deferred.mockResolvedValue(deferredPage([deferredItem(HASH_A, {
      status: "review_required",
      policy_state: "blocked",
      auth_state: "review",
      auto_execute: false,
      retry_allowed: true,
      retry_action: "requeue",
      retry_reason: "旧候补需按当前规则预览候选后确认",
    })]));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    expect(await screen.findByText(/该版本的来源证据已更新/)).toBeInTheDocument();
    await waitFor(() => expect(deferred).toHaveBeenCalledWith(expect.objectContaining({
      status: "", limit: 200, offset: 0, q: HASH_A, sort: "last_at",
    })));
    expect(await within(bar).findByText(/原等待授权已失效/)).toBeInTheDocument();

    fireEvent.change(select, { target: { value: "1" } });
    const retry = await within(bar).findByRole("button", { name: "等待此版本可用并发送" });
    expect(retry).toBeEnabled();
    expect(within(bar).queryByRole("button", { name: "已登记等待" })).toBeNull();
    expect(waitDeferred).toHaveBeenCalledTimes(2);

    fireEvent.click(retry);
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(3));
    expect(waitDeferred).toHaveBeenLastCalledWith(HASH_A, { source_id: 1, evidence_rev: "rev-1" });
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    expect(deferred).toHaveBeenCalledTimes(1);
  });

  it("policy_blocked 但只读状态仍为原来源已授权时不误清、不当作撤销", async () => {
    const conflict = Object.assign(new Error("不符合当前策略"), {
      status: 409,
      code: "policy_blocked",
      body: { detail: "不符合当前策略" },
    });
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(conflict);
    deferred.mockResolvedValue(deferredPage([deferredItem(HASH_A)]));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    expect(await screen.findByText("不符合当前策略")).toBeInTheDocument();
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(1));
    expect(within(bar).queryByText(/原等待授权已失效/)).toBeNull();

    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });

  it("错误响应携带可靠候补项目时优先采用，不额外读状态", async () => {
    const conflict = Object.assign(new Error("该版本的来源证据已更新，请刷新版本列表后重试"), {
      status: 409,
      body: {
        detail: "该版本的来源证据已更新，请刷新版本列表后重试",
        item: deferredItem(HASH_A, {
          policy_state: "blocked",
          auth_state: "review",
          auto_execute: false,
          retry_allowed: true,
          retry_action: "requeue",
          retry_reason: "授权已失效，请重新选择来源与版本后确认",
        }),
      },
    });
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(conflict);
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(within(bar).getByRole("button", { name: "等待此版本可用并发送" })).toBeEnabled());
    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByRole("button", { name: "等待此版本可用并发送" })).toBeEnabled();
    expect(deferred).not.toHaveBeenCalled();
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });

  it("只读核对失败时如实显示状态未同步并给安全入口，不自动重试", async () => {
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new Error("该版本的来源证据已更新，请刷新版本列表后重试"));
    deferred.mockRejectedValue(new Error("read failed"));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    expect(await screen.findByText(/该版本的来源证据已更新/)).toBeInTheDocument();
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(1));
    expect(await within(bar).findByText(/等待状态未同步/)).toBeInTheDocument();
    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByRole("button", { name: "等待此版本可用并发送" })).toBeEnabled();
    expect(within(bar).queryByRole("button", { name: "已登记等待" })).toBeNull();
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });

  it("只读状态为发送结果未确认时保留不可重新登记保护", async () => {
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new Error("发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记"));
    deferred.mockResolvedValue(deferredPage([deferredItem(HASH_A, {
      status: "review_required",
      policy_state: "uncertain",
      auth_state: "review",
      terminal_reason: "send_unconfirmed",
      auto_execute: false,
      retry_allowed: false,
      retry_action: null,
      retry_reason: "发送结果未确认，需先只读核对 qBittorrent 后处理，不能重新登记",
    })]));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(1));
    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByText(/当前候补状态不允许重新登记/)).toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "等待此版本可用并发送" })).toBeNull();
    expect(within(bar).queryByRole("button", { name: "已登记等待" })).toBeNull();
    expect(within(bar).getByRole("button", { name: "不可发送" })).toBeDisabled();
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });

  it("只读状态为已送入终态时保留不可重新登记保护", async () => {
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new Error("已送入 qB，不能重复登记，避免重复提交"));
    deferred.mockResolvedValue(deferredPage([deferredItem(HASH_A, {
      status: "sent",
      policy_state: "authorized",
      auth_state: "authorized",
      auto_execute: false,
      retry_allowed: false,
      retry_action: null,
      retry_reason: "已送入 qB 或已确认存在，不能重复登记",
    })]));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(1));
    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByText(/当前候补状态不允许重新登记/)).toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "等待此版本可用并发送" })).toBeNull();
    expect(within(bar).getByRole("button", { name: "不可发送" })).toBeDisabled();
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });

  it("正常切换来源只替换同 hash 标记，不误清且不影响其他 hash", async () => {
    const multiA = version(HASH_A, {
      source_options: [sourceOption(1, "来源一", "nyaa"), sourceOption(2, "来源二", "nyaa")],
      sendable: false, eligible: true, availability: "unprobed",
    });
    const multiB = version(HASH_B, {
      source_options: [sourceOption(1, "来源一", "nyaa"), sourceOption(2, "来源二", "nyaa")],
      sendable: false, eligible: true, availability: "unprobed",
    });
    codeVersions.mockResolvedValue(payload([multiA, multiB]));
    waitDeferred.mockResolvedValue({ ok: true });
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` })).toBeTruthy());
    const bar = screen.getByRole("region", { name: "已选版本操作" });

    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    let select = await screen.findByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    fireEvent.change(select, { target: { value: "1" } });
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_B.slice(0, 8)}` }));
    select = await screen.findByLabelText(`版本 ${HASH_B.slice(0, 8)} 的来源`);
    fireEvent.change(select, { target: { value: "1" } });
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_A.slice(0, 8)}` }));
    select = await screen.findByLabelText(`版本 ${HASH_A.slice(0, 8)} 的来源`);
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(3));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByRole("button", { name: "更改等待来源并发送" })).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: `选择版本 ${HASH_B.slice(0, 8)}` }));
    select = await screen.findByLabelText(`版本 ${HASH_B.slice(0, 8)} 的来源`);
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    expect(await within(bar).findByRole("button", { name: "更改等待来源并发送" })).toBeEnabled();
    expect(deferred).not.toHaveBeenCalled();
  });

  it("迟到的旧只读核对结果不覆盖切源后的新操作", async () => {
    const second = deferredPromise<{ ok: boolean }>();
    const read = deferredPromise<ReturnType<typeof deferredPage>>();
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockImplementationOnce(() => second.promise)
      .mockResolvedValueOnce({ ok: true });
    deferred.mockImplementationOnce(() => read.promise);
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(2));
    await act(async () => {
      second.reject(new Error("该版本的来源证据已更新，请刷新版本列表后重试"));
      await Promise.resolve();
    });
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(1));
    const again = await within(bar).findByRole("button", { name: "更改等待来源并发送" });
    expect(again).toBeEnabled();
    fireEvent.click(again);
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(3));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();

    await act(async () => {
      read.resolve(deferredPage([deferredItem(HASH_A, {
        policy_state: "blocked",
        auth_state: "review",
        auto_execute: false,
        retry_allowed: true,
        retry_action: "requeue",
        retry_reason: "授权已失效，请重新选择来源与版本后确认",
      })]));
      await Promise.resolve();
    });
    expect(within(bar).getByRole("button", { name: "已登记等待" })).toBeDisabled();
    expect(within(bar).queryByText(/原等待授权已失效/)).toBeNull();
    expect(waitDeferred).toHaveBeenCalledTimes(3);
  });

  it("按 hash 未命中时按番号只读核对，按番号授权不误当成单版本等待或已撤销", async () => {
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(Object.assign(new Error("按番号授权的候补不能按单 hash 直接换源"), {
        status: 409,
        code: "policy_blocked",
      }));
    deferred
      .mockResolvedValueOnce(deferredPage([]))
      .mockResolvedValueOnce(deferredPage([deferredItem(HASH_A, {
        infohash: "wc:ABC001",
        selected_hash: HASH_A,
        scope: "work_code",
        selected_source_id: 1,
        auth_source_id: 1,
        evidence_rev: "rev-1",
        retry_allowed: true,
        retry_action: "retry",
      })]));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(2));
    expect(deferred).toHaveBeenNthCalledWith(1, expect.objectContaining({ q: HASH_A }));
    expect(deferred).toHaveBeenNthCalledWith(2, expect.objectContaining({ q: "ABC001" }));
    fireEvent.change(select, { target: { value: "1" } });
    expect(await within(bar).findByText(/当前候补状态不允许重新登记/)).toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "等待此版本可用并发送" })).toBeNull();
    expect(within(bar).getByRole("button", { name: "不可发送" })).toBeDisabled();
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });

  it("错误体按作品候补 item 通过 selected_hash 归属当前 hash：零只读、保持保护不降级", async () => {
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(Object.assign(new Error("按番号授权的候补不能按单 hash 直接换源"), {
        status: 409,
        code: "policy_blocked",
        body: {
          detail: "按番号授权的候补不能按单 hash 直接换源",
          item: deferredItem(HASH_A, {
            infohash: "wc:ABC001",
            selected_hash: HASH_A,
            scope: "work_code",
            retry_allowed: true,
            retry_action: "retry",
          }),
        },
      }));
    deferred.mockRejectedValue(new Error("read failed"));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledTimes(2));
    expect(await within(bar).findByText(/当前候补状态不允许重新登记/)).toBeInTheDocument();
    expect(deferred).not.toHaveBeenCalled();
    fireEvent.change(select, { target: { value: "1" } });
    expect(within(bar).queryByRole("button", { name: "等待此版本可用并发送" })).toBeNull();
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });

  it("只读空列表或仅其他 hash 属未同步，支持显式只读重核对且不自动写", async () => {
    waitDeferred
      .mockResolvedValueOnce({ ok: true })
      .mockRejectedValueOnce(new Error("该版本的来源证据已更新，请刷新版本列表后重试"));
    deferred.mockResolvedValue(deferredPage([deferredItem(HASH_B)]));
    const { select, bar } = await openMulti();
    fireEvent.click(within(bar).getByRole("button", { name: "等待此版本可用并发送" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    fireEvent.change(select, { target: { value: "2" } });
    fireEvent.click(await within(bar).findByRole("button", { name: "更改等待来源并发送" }));
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(2));
    expect(await within(bar).findByText(/等待状态未同步/)).toBeInTheDocument();
    expect(within(bar).queryByText(/原等待授权已失效/)).toBeNull();
    expect(waitDeferred).toHaveBeenCalledTimes(2);

    fireEvent.change(select, { target: { value: "1" } });
    const recheck = await within(bar).findByRole("button", { name: "重新核对等待状态" });
    fireEvent.click(recheck);
    await waitFor(() => expect(deferred).toHaveBeenCalledTimes(4));
    expect(within(bar).getByText(/等待状态未同步/)).toBeInTheDocument();
    expect(waitDeferred).toHaveBeenCalledTimes(2);

    deferred.mockResolvedValueOnce(deferredPage([deferredItem(HASH_A)]));
    fireEvent.click(within(bar).getByRole("button", { name: "重新核对等待状态" }));
    expect(await within(bar).findByRole("button", { name: "已登记等待" })).toBeDisabled();
    expect(deferred).toHaveBeenCalledTimes(5);
    expect(waitDeferred).toHaveBeenCalledTimes(2);
  });
});