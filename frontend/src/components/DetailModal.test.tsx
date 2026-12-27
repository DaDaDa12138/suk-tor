import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import { dateMinute, dateTime } from "../format";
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

  it("详情把站点位次状态和位次采样时间单独展示，非来源视图不显示伪榜位", async () => {
    const item = {
      ...baseItem(options),
      source_view: true,
      site_rank: 0,
      site_rank_at: 1_800_000_000,
      site_rank_current: true,
      site_rank_state: "current" as const,
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "done" });
    const view = render(
      <ToastHost>
        <DetailModal item={item} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("站点位次")).toBeInTheDocument();
    expect(screen.getByText(/第 1 位 · 当前采样 · 位次采样时间/)).toBeInTheDocument();
    expect(screen.getByTitle(/当前采样/)).toBeInTheDocument();
    expect(screen.queryByText(/更新 \d{4}-/)).toBeNull();

    view.rerender(
      <ToastHost>
        <DetailModal
          item={{ ...item, site_rank_current: false, site_rank_state: "historical" }}
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={async () => true}
        />
      </ToastHost>,
    );
    expect(screen.getByText(/第 1 位 · 历史位次 · 位次采样时间/)).toBeInTheDocument();

    view.rerender(
      <ToastHost>
        <DetailModal
          item={{ ...item, site_rank_current: undefined, site_rank_state: undefined }}
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={async () => true}
        />
      </ToastHost>,
    );
    expect(screen.getByText(/第 1 位 · 采样状态未记录 · 位次采样时间/)).toBeInTheDocument();
    expect(screen.queryByText(/当前采样/)).toBeNull();

    view.rerender(
      <ToastHost>
        <DetailModal
          item={{ ...item, source_view: false }}
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={async () => true}
        />
      </ToastHost>,
    );
    expect(screen.queryByText("站点位次")).toBeNull();
  });

  it("详情沿用列表来源上下文：旧响应缺 source_view 仍显示，全局上下文不显示伪榜位", async () => {
    const legacyItem = {
      ...baseItem(options),
      site_rank: 1,
      site_rank_at: 1_800_000_000,
      site_rank_current: true,
      site_rank_state: "current" as const,
    };
    torrent.mockResolvedValue({ ...legacyItem, images: [], gallery_status: "done" });
    const view = render(
      <ToastHost>
        <DetailModal
          item={legacyItem}
          sourceView
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={async () => true}
        />
      </ToastHost>,
    );
    expect(await screen.findByText("站点位次")).toBeInTheDocument();
    expect(screen.getByText(/第 2 位 · 当前采样/)).toBeInTheDocument();

    view.rerender(
      <ToastHost>
        <DetailModal
          item={{ ...legacyItem, source_view: true }}
          sourceView={false}
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={async () => true}
        />
      </ToastHost>,
    );
    expect(screen.queryByText("站点位次")).toBeNull();
  });

  it("详情位次数值缺失时不猜第 1 位", async () => {
    const item = {
      ...baseItem(options),
      source_view: true,
      site_rank_at: 1_800_000_000,
      site_rank_current: true,
      site_rank_state: "current" as const,
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "done" });
    render(
      <ToastHost>
        <DetailModal item={item} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await screen.findByText("测试标题");
    expect(screen.queryByText("站点位次")).toBeNull();
    expect(screen.queryByText(/第 1 位/)).toBeNull();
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

  it("JavBus 来源视图分清作品发售、JavBus 分享、本源首次与全库首次，不标种子发布", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const release = ts("2026-10-01T00:00:00+08:00");
    const shareDay = ts("2026-10-06T00:00:00+08:00");
    const sourceFirst = ts("2026-10-20T12:00:00+08:00");
    const globalFirst = ts("2026-10-15T08:00:00+08:00");
    const item = {
      ...baseItem([option(1, "JavBus 正式源", true, 5 * GIB, "rev-a")]),
      source_view: true,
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
      first_seen: sourceFirst,
      source_first_seen_at: sourceFirst,
      global_first_seen_at: globalFirst,
      work: {
        work_key: "ABC-001", work_id: "ABC-001", title: "测试作品",
        release_date: "2026-10-01", release_precision: "day", properties: [], tags: [],
      },
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "done" });
    render(
      <ToastHost>
        <DetailModal item={item} sourceId={1} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("JavBus 分享")).toBeInTheDocument();
    expect(torrent).toHaveBeenCalledWith(item.infohash, false, 1);
    expect(screen.getByText("作品发售")).toBeInTheDocument();
    expect(screen.getByText("2026-10-01")).toBeInTheDocument();
    expect(screen.getByText("2026-10-06")).toBeInTheDocument();
    expect(screen.getByText("本源首次发现")).toBeInTheDocument();
    expect(screen.getByText("全库首次发现")).toBeInTheDocument();
    expect(screen.getByText(dateTime(sourceFirst))).toBeInTheDocument();
    expect(screen.getByText(dateTime(globalFirst))).toBeInTheDocument();
    expect(screen.queryByText("种子发布")).toBeNull();
    expect(screen.getByTitle(/JavBus shareDate 分享时间/)).toBeInTheDocument();
    expect(screen.getByTitle(/^本源首次发现：/)).toBeInTheDocument();
    expect(screen.getByTitle(/^全库首次发现：/)).toBeInTheDocument();
  });

  it("同一 hash 切源重新加载并隔离迟到响应，分钟/秒精度与标题来源一致", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const infohash = "a".repeat(40);
    const shareMinute = ts("2026-10-06T10:30:00+08:00");
    const upload = ts("2026-10-07T12:34:56+08:00");
    const jb = {
      ...baseItem([option(1, "JavBus 正式源", true, 5 * GIB, "rev-a")]),
      infohash,
      title: "JavBus 列表标题",
      source_kind: "javbus",
      source_view: true,
      time_source: "javbus_share_date",
      time_kind: "source_published",
      time_precision: "minute",
      torrent_posted_at: null,
      source_published_at: shareMinute,
      time_conflict: false,
      time_is_proxy: false,
    };
    const nyaa = {
      ...baseItem([option(2, "Nyaa 镜像", true, 5 * GIB, "rev-b")]),
      infohash,
      title: "Nyaa 列表标题",
      source_kind: "nyaa",
      source_view: true,
      time_source: "rss_pubdate",
      time_kind: "source_published",
      time_precision: "second",
      torrent_posted_at: upload,
      source_published_at: upload,
      time_conflict: false,
      time_is_proxy: false,
    };
    let resolveJb: (value: unknown) => void = () => undefined;
    let resolveNyaa: (value: unknown) => void = () => undefined;
    torrent
      .mockImplementationOnce(() => new Promise((resolve) => { resolveJb = resolve; }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveNyaa = resolve; }));
    const view = render(
      <ToastHost>
        <DetailModal item={jb} sourceId={11} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledWith(infohash, false, 11));
    expect(screen.getByText("JavBus 列表标题")).toBeInTheDocument();

    view.rerender(
      <ToastHost>
        <DetailModal item={nyaa} sourceId={12} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledWith(infohash, false, 12));
    await act(async () => {
      resolveNyaa({ ...nyaa, title: "Nyaa 本源详情", title_original: "Nyaa 本源详情", images: [], gallery_status: "done" });
    });
    expect(await screen.findByText("Nyaa 本源详情")).toBeInTheDocument();
    expect(screen.getByText("种子发布")).toBeInTheDocument();
    expect(screen.getByText(dateTime(upload))).toBeInTheDocument();
    expect(screen.queryByText("JavBus 分享")).toBeNull();
    expect(screen.getByTitle(/可信种子原发布时间/)).toBeInTheDocument();

    await act(async () => {
      resolveJb({ ...jb, title: "JavBus 迟到详情", title_original: "JavBus 迟到详情", images: [], gallery_status: "done" });
    });
    expect(screen.getByText("Nyaa 本源详情")).toBeInTheDocument();
    expect(screen.queryByText("JavBus 迟到详情")).toBeNull();
    expect(screen.getByText(dateTime(upload))).toBeInTheDocument();
    expect(screen.queryByText(dateMinute(shareMinute))).toBeNull();
  });

  it("详情按已提交来源 ID 请求并保持标题/时间一致；发送选源不偷偷改变详情语义", async () => {
    const user = userEvent.setup();
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const shareDay = ts("2026-10-06T00:00:00+08:00");
    const sourceFirst = ts("2026-10-20T12:00:00+08:00");
    const globalFirst = ts("2026-10-15T08:00:00+08:00");
    const listItem = {
      ...baseItem([
        option(1, "JavBus 正式源", true, 5 * GIB, "rev-a"),
        option(2, "Nyaa 镜像", true, 5 * GIB, "rev-b"),
      ]),
      title: "列表标题",
      source_view: true,
      source_kind: "javbus",
    };
    const detail = {
      ...listItem,
      title: "本源详情标题",
      title_original: "本源详情标题",
      time_source: "javbus_share_date",
      time_kind: "source_published",
      time_precision: "day",
      torrent_posted_at: null,
      source_published_at: shareDay,
      time_date: "2026-10-06",
      time_tz: "Asia/Shanghai",
      time_conflict: false,
      time_is_proxy: false,
      first_seen: sourceFirst,
      source_first_seen_at: sourceFirst,
      global_first_seen_at: globalFirst,
      images: [],
      gallery_status: "done",
    };
    torrent.mockResolvedValue(detail);
    render(
      <ToastHost>
        <DetailModal item={listItem} sourceId={1} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("本源详情标题")).toBeInTheDocument();
    expect(torrent).toHaveBeenCalledTimes(1);
    expect(torrent).toHaveBeenCalledWith(listItem.infohash, false, 1);
    expect(screen.getByText("JavBus 分享")).toBeInTheDocument();
    expect(screen.getByText("2026-10-06")).toBeInTheDocument();
    expect(screen.getByText(dateTime(sourceFirst))).toBeInTheDocument();
    expect(screen.getByText(dateTime(globalFirst))).toBeInTheDocument();

    const select = await screen.findByLabelText("发送来源");
    await user.selectOptions(select, "2");
    expect(torrent).toHaveBeenCalledTimes(1);
    expect(screen.getByText("本源详情标题")).toBeInTheDocument();
    expect(screen.getByText("JavBus 分享")).toBeInTheDocument();
    expect(screen.queryByText("种子发布")).toBeNull();
  });

  it("JavBus 分享真冲突与缺值不猜测，也不拿作品发售或收录时间代替", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const release = ts("2026-10-01T00:00:00+08:00");
    const shareDay = ts("2026-10-06T00:00:00+08:00");
    const base = {
      ...baseItem([option(1, "JavBus 正式源", true, 5 * GIB, "rev-a")]),
      source_view: true,
      source_kind: "javbus",
      time_source: "javbus_share_date",
      time_kind: "source_published",
      time_precision: "day",
      torrent_posted_at: null,
      source_published_at: shareDay,
      time_date: "2026-10-06",
      time_tz: "Asia/Shanghai",
      time_conflict: true,
      site_release_at: release,
      first_seen: ts("2026-10-20T12:00:00+08:00"),
    };
    torrent.mockResolvedValue({ ...base, images: [], gallery_status: "done" });
    const view = render(
      <ToastHost>
        <DetailModal item={base} sourceId={1} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("JavBus 分享")).toBeInTheDocument();
    expect(screen.getByText("时间证据冲突，未确认")).toBeInTheDocument();
    expect(screen.queryByText("2026-10-06")).toBeNull();
    expect(screen.queryByText("种子发布")).toBeNull();
    expect(screen.getByText("2026-10-01")).toBeInTheDocument();

    const missing = {
      ...base,
      time_conflict: false,
      source_published_at: null,
      time_date: undefined,
      time_tz: undefined,
    };
    view.unmount();
    torrent.mockResolvedValue({ ...missing, images: [], gallery_status: "done" });
    render(
      <ToastHost>
        <DetailModal item={missing} sourceId={1} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("JavBus 分享")).toBeInTheDocument();
    expect(screen.getByText("未确认")).toBeInTheDocument();
    expect(screen.queryByText("2026-10-06")).toBeNull();
    expect(screen.getByText("2026-10-01")).toBeInTheDocument();
  });

  it("混合/全局详情不传 source_id，只显示全库首次发现", async () => {
    const ts = (iso: string) => Math.floor(Date.parse(iso) / 1000);
    const globalFirst = ts("2026-10-15T08:00:00+08:00");
    const item = {
      ...baseItem([option(1, "JavBus 正式源", true, 5 * GIB, "rev-a")]),
      source_view: false,
      first_seen: globalFirst,
      global_first_seen_at: globalFirst,
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "done" });
    render(
      <ToastHost>
        <DetailModal item={item} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await screen.findByText("测试标题");
    expect(torrent).toHaveBeenCalledWith(item.infohash);
    expect(screen.getByText("全库首次发现")).toBeInTheDocument();
    expect(screen.queryByText("本源首次发现")).toBeNull();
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
