import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import type { SourceOption, Torrent } from "../types";

const torrent = vi.fn();
const markViewed = vi.fn();
const buildGallery = vi.fn();

vi.mock("../api", () => ({
  api: {
    torrent: (...args: unknown[]) => torrent(...args),
    markViewed: (...args: unknown[]) => markViewed(...args),
    buildGallery: (...args: unknown[]) => buildGallery(...args),
    fetchRating: vi.fn(),
    translateOne: vi.fn(),
  },
  asset: (path: string) => path,
}));

import { DetailModal } from "./DetailModal";

const GIB = 1024 ** 3;

function option(source_id: number, name: string, enabled: boolean, size: number, rev: string): SourceOption {
  return {
    source_id,
    name,
    kind: "javdb",
    enabled,
    via: "relation",
    evidence_source: "source",
    evidence_rev: rev,
    title: "测试标题",
    work_title: "",
    version_tags: "1080p",
    size_bytes: size,
    size_conflict: 0,
    first_seen: 1_800_000_000,
    time_kind: "first_seen",
    time_precision: "unknown",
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
  };
}

function baseItem(options: SourceOption[]): Torrent {
  return {
    infohash: "a".repeat(40),
    title: "测试标题",
    code: "ABC-001",
    code_key: "ABC001",
    size_bytes: 5 * GIB,
    seeders: 0,
    leechers: 0,
    completed: 0,
    source_id: 1,
    evidence_source: "source",
    evidence_rev: "rev-a",
    source_options: options,
    first_seen: 1_800_000_000,
  } as Torrent;
}

describe("DetailModal 来源选择", () => {
  beforeEach(() => {
    torrent.mockReset().mockImplementation(async () => ({
      ...baseItem(options),
      images: [],
      gallery_status: "done",
    }));
    markViewed.mockReset().mockResolvedValue({ ok: true });
    buildGallery.mockReset().mockResolvedValue({ ok: true });
    window.scrollTo = vi.fn();
  });

  const options = [
    option(1, "JavDB 主源", true, 5 * GIB, "rev-a"),
    option(2, "RSS 镜像", true, 25 * GIB, "rev-b"),
    option(3, "已禁用来源", false, 6 * GIB, "rev-c"),
  ];

  it("多来源时先选择来源，发送携带该来源的 evidence_rev", async () => {
    const user = userEvent.setup();
    const onDownload = vi.fn(async () => true);
    render(
      <ToastHost>
        <DetailModal item={baseItem(options)} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    const select = await screen.findByLabelText("发送来源");
    const send = screen.getByRole("button", { name: /发送到 qBittorrent/ });
    expect(send).toBeDisabled();
    expect(select).toHaveValue("");
    expect(screen.getByText(/请选择来源（2 个可用）/)).toBeInTheDocument();
    await user.selectOptions(select, "2");
    expect(send).not.toBeDisabled();
    await user.click(send);
    await waitFor(() => expect(onDownload).toHaveBeenCalledWith(
      expect.objectContaining({ infohash: "a".repeat(40) }),
      { source_id: 2, evidence_rev: "rev-b" },
    ));
    expect(await screen.findByText(/已发送到 qBittorrent/)).toBeInTheDocument();
  });

  it("只有禁用来源时不可发送并说明原因", async () => {
    const disabled = [option(3, "已禁用来源", false, 6 * GIB, "rev-c")];
    torrent.mockImplementation(async () => ({
      ...baseItem(disabled),
      evidence_source: "global",
      source_id: undefined,
      images: [],
      gallery_status: "done",
    }));
    render(
      <ToastHost>
        <DetailModal item={baseItem(disabled)} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await screen.findByLabelText("发送来源");
    expect(screen.getByRole("button", { name: /发送到 qBittorrent/ })).toBeDisabled();
    expect(screen.getByText(/请先选择一个来源再发送/)).toBeInTheDocument();
  });
});
describe("DetailModal 作品资料", () => {
  it("显示稳定属性与只读范围，点击稳定 ID 才触发本地筛选", async () => {
    const user = userEvent.setup();
    const item = {
      ...baseItem([option(1, "JavBus", true, 8 * GIB, "rev-a")]),
      work: {
        source_id: 1,
        work_key: "ABC-001",
        work_id: "ABC-001",
        title: "测试作品",
        release_date: "2026-01-02",
        release_precision: "day",
        duration_min: 123,
        cover_width: 800,
        cover_height: 538,
        cover_status: "reference_only",
        metadata_status: "detail",
        properties: [
          { role: "genre", property_id: "g1", name: "剧情" },
          { role: "series", property_id: "", name: "旧系列", legacy: true },
        ],
        tags: ["Tag A"],
        similar: ["OTHER-001"],
        version_count: 1,
        metadata_only: false,
      },
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "done" });
    const onWorkPropClick = vi.fn();
    render(
      <ToastHost>
        <DetailModal
          item={item}
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={async () => true}
          onWorkPropClick={onWorkPropClick}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("作品资料")).toBeInTheDocument();
    expect(screen.getByText(/800×538/)).toBeInTheDocument();
    expect(screen.getByText(/123 分钟/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /类型：剧情/ }));
    expect(onWorkPropClick).toHaveBeenCalledWith("genre", "g1");
    expect(screen.getByRole("button", { name: /系列：旧系列/ })).toBeDisabled();
  });
});
