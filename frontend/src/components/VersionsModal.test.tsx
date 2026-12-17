import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { CodeVersions, Torrent } from "../types";

const codeVersions = vi.fn();
const codeLive = vi.fn();
const waitDeferred = vi.fn();

vi.mock("../api", () => ({
  asset: (path: string) => path,
  api: {
    codeVersions: (...args: unknown[]) => codeVersions(...args),
    codeLive: (...args: unknown[]) => codeLive(...args),
    waitDeferred: (...args: unknown[]) => waitDeferred(...args),
  },
}));

import { VersionsModal } from "./VersionsModal";

const HASH_A = "a".repeat(40);
const HASH_B = "b".repeat(40);
const HASH_C = "c".repeat(40);

function version(infohash: string, over: Partial<Torrent> = {}): Torrent {
  return {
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
}

function payload(items: Torrent[]): CodeVersions {
  return { code: "ABC-001", code_key: "ABC001", items, threshold: 2, probed: false } as CodeVersions;
}

beforeEach(() => {
  codeVersions.mockReset();
  codeLive.mockReset();
  waitDeferred.mockReset();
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

  it("按推荐与可发送排序，未入选折叠并给出原因", async () => {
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
    await waitFor(() => expect(screen.getByText("推荐")).toBeTruthy());
    const rows = document.querySelectorAll(".versions .version");
    expect(rows[0].textContent).toContain(HASH_A.slice(0, 4));
    expect(rows[1].textContent).toContain(HASH_B.slice(0, 4));
    const excluded = document.querySelector("details.version-excluded");
    expect(excluded?.textContent).toContain("未入选（1）");
    expect(excluded?.textContent).toContain("大小不在 1 GiB ≤ 大小 < 10 GiB 范围");
    expect(within(excluded as HTMLElement).queryByRole("button")).toBeNull();
    expect(screen.getByText("不可发送")).toBeTruthy();
  });

  it("只有实测可发送的行显示发送按钮；等待按钮登记原 infohash", async () => {
    waitDeferred.mockResolvedValue({ ok: true });
    const onDownload = vi.fn(async () => true);
    codeVersions.mockResolvedValue(
      payload([
        version(HASH_A, { sendable: true, availability: "available", seeders: 4 }),
        version(HASH_B, { sendable: false, availability: "insufficient", seeders: 0 }),
      ]),
    );
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={onDownload} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: "发送至 qB" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "等待此种可用" }));
    await waitFor(() => expect(waitDeferred).toHaveBeenCalledWith(HASH_B, {
      source_id: undefined,
      evidence_rev: undefined,
    }));
    expect(onDownload).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByText(/已登记等待该版本/)).toBeTruthy());
    expect(screen.getByRole("button", { name: "已登记等待" })).toBeTruthy();
  });

  it("探测后合并实测状态，未达标版本不会变成可发送", async () => {
    codeVersions.mockResolvedValue(payload([version(HASH_A)]));
    codeLive.mockResolvedValue({
      code: "ABC-001",
      code_key: "ABC001",
      threshold: 2,
      checked_at: 1_800_000_100,
      cached: false,
      items: [{ ...version(HASH_A), infohash: HASH_A, seeders: 0, leechers: 0, completed: 0, sendable: false, availability: "insufficient", checked_at: 1_800_000_100 }],
    });
    render(<ToastHost><VersionsModal codeKey="ABC001" current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(screen.getByRole("button", { name: "检测活跃度" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "检测活跃度" }));
    await waitFor(() => expect(codeLive).toHaveBeenCalledWith("ABC001", false, undefined));
    await waitFor(() => expect(screen.getByText(/实测做种不足/)).toBeTruthy());
    expect(screen.queryByRole("button", { name: "发送至 qB" })).toBeNull();
  });

  it("版本列表与实测都限定当前来源，并复用后端缓存（refresh=false）", async () => {
    codeVersions.mockResolvedValue(payload([version(HASH_A)]));
    codeLive.mockResolvedValue({ code: "ABC-001", code_key: "ABC001", threshold: 2, checked_at: 1_800_000_100, cached: true, items: [] });
    render(<ToastHost><VersionsModal codeKey="ABC001" sourceId={7} current={HASH_A} onClose={() => {}} onDownload={async () => true} busy={new Set()} /></ToastHost>);
    await waitFor(() => expect(codeVersions).toHaveBeenCalledWith("ABC001", 7));
    fireEvent.click(screen.getByRole("button", { name: "检测活跃度" }));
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
    await waitFor(() => expect(screen.getByText(/发布时间未知 · 首次发现/)).toBeTruthy());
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
    await waitFor(() => expect(screen.getByText(/发布时间未知 · 首次发现/)).toBeTruthy());
    expect(screen.getByText(/种子发布 .*（日期）/)).toBeTruthy();
  });
});
