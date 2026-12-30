import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastHost } from "../ui";
import { dateMinute, dateTime } from "../format";
import type { SourceOption, Torrent } from "../types";

const torrent = vi.fn();
const markViewed = vi.fn();
const buildGallery = vi.fn();

const fetchRating = vi.fn();
const translateOne = vi.fn();
const reconcileDownloads = vi.fn();

vi.mock("../api", () => ({
  ApiError: class ApiError extends Error {
    status: number;
    code?: string;
    body?: unknown;
    constructor(message: string, status = 0, code?: string, body?: unknown) {
      super(message);
      this.status = status;
      this.code = code;
      this.body = body;
    }
  },
  api: {
    torrent: (...args: unknown[]) => torrent(...args),
    markViewed: (...args: unknown[]) => markViewed(...args),
    buildGallery: (...args: unknown[]) => buildGallery(...args),
    fetchRating: (...args: unknown[]) => fetchRating(...args),
    translateOne: (...args: unknown[]) => translateOne(...args),
    reconcileDownloads: (...args: unknown[]) => reconcileDownloads(...args),
  },
  asset: (path: string) => path,
}));

import { ApiError } from "../api";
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

const defaultOptions = [option(1, "JavDB 主源", true, 5 * GIB, "rev-a")];

describe("DetailModal 来源选择", () => {
  beforeEach(() => {
    torrent.mockReset().mockImplementation(async () => ({
      ...baseItem(options),
      images: [],
      gallery_status: "done",
    }));
    markViewed.mockReset().mockResolvedValue({ ok: true });
    buildGallery.mockReset().mockResolvedValue({ ok: true });
    fetchRating.mockReset();
    translateOne.mockReset();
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
    await user.click(screen.getByRole("button", { name: "重新抓取" }));
    expect(buildGallery.mock.calls).toEqual([
      [listItem.infohash, false, 1],
      [listItem.infohash, true, 1],
    ]);
    expect(select).toHaveValue("2");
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

describe("DetailModal 图集来源", () => {
  const infohash = "a".repeat(40);

  beforeEach(() => {
    torrent.mockReset();
    markViewed.mockReset().mockResolvedValue({ ok: true });
    buildGallery.mockReset().mockResolvedValue({ ok: true, status: "pending" });
    window.scrollTo = vi.fn();
  });

  it("来源视图普通生成与重新抓取都携带当前 sourceId", async () => {
    const user = userEvent.setup();
    const item = {
      ...baseItem([option(1, "JavBus 来源", true, 5 * GIB, "rev-a")]),
      source_view: true,
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "idle" });
    render(
      <ToastHost>
        <DetailModal item={item} sourceId={1} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, false, 1));
    expect(buildGallery).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "重新抓取" }));
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, true, 1));
    expect(buildGallery).toHaveBeenCalledTimes(2);
  });

  it("全局/无来源保持原调用语义，不额外传 sourceId", async () => {
    const user = userEvent.setup();
    const item = {
      ...baseItem([option(1, "JavBus 来源", true, 5 * GIB, "rev-a")]),
      source_view: false,
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "idle" });
    render(
      <ToastHost>
        <DetailModal item={item} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash));
    expect(buildGallery.mock.calls[0]).toHaveLength(1);

    await user.click(screen.getByRole("button", { name: "重新抓取" }));
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, true));
    expect(buildGallery.mock.calls[1]).toHaveLength(2);
  });

  it("sourceId=0 按全局处理，不发送 source_id", async () => {
    const item = {
      ...baseItem([option(1, "JavBus 来源", true, 5 * GIB, "rev-a")]),
      source_view: false,
    };
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "idle" });
    render(
      <ToastHost>
        <DetailModal item={item} sourceId={0} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash));
    expect(buildGallery.mock.calls[0]).toHaveLength(1);
  });

  it("同 hash 切源时迟到旧详情不冒充新来源，也不触发额外生成", async () => {
    const itemA = {
      ...baseItem([option(11, "来源 A", true, 5 * GIB, "rev-a")]),
      title: "A 列表",
      source_view: true,
    };
    const itemB = {
      ...baseItem([option(12, "来源 B", true, 6 * GIB, "rev-b")]),
      title: "B 列表",
      source_view: true,
    };
    let resolveA: (value: unknown) => void = () => undefined;
    let resolveB: (value: unknown) => void = () => undefined;
    torrent
      .mockImplementationOnce(() => new Promise((resolve) => { resolveA = resolve; }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveB = resolve; }));
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} sourceId={11} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledWith(infohash, false, 11));

    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} sourceId={12} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledWith(infohash, false, 12));

    await act(async () => {
      resolveA({
        ...itemA,
        title: "A 迟到详情",
        images: [{ path: `gallery/${infohash}/source-11/0.webp`, w: 40, h: 60 }],
        gallery_status: "ok",
      });
    });
    expect(screen.queryByText("A 迟到详情")).toBeNull();
    expect(screen.queryByTitle("查看第 1 张")).toBeNull();
    expect(buildGallery).not.toHaveBeenCalled();

    await act(async () => {
      resolveB({ ...itemB, title: "B 当前详情", images: [], gallery_status: "idle" });
    });
    expect(await screen.findByText("B 当前详情")).toBeInTheDocument();
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, false, 12));
    expect(buildGallery).toHaveBeenCalledTimes(1);
  });

  it("同 hash A→B→A 切源不为已入队来源重复生成", async () => {
    const itemA = {
      ...baseItem([option(11, "来源 A", true, 5 * GIB, "rev-a")]),
      source_view: true,
    };
    const itemB = {
      ...baseItem([option(12, "来源 B", true, 6 * GIB, "rev-b")]),
      source_view: true,
    };
    torrent
      .mockResolvedValueOnce({ ...itemA, images: [], gallery_status: "idle" })
      .mockResolvedValueOnce({ ...itemB, images: [], gallery_status: "idle" })
      .mockResolvedValueOnce({ ...itemA, images: [], gallery_status: "idle" });
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} sourceId={11} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, false, 11));

    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} sourceId={12} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, false, 12));

    view.rerender(
      <ToastHost>
        <DetailModal item={itemA} sourceId={11} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(3));
    await act(async () => { await Promise.resolve(); });
    expect(buildGallery.mock.calls).toEqual([
      [infohash, false, 11],
      [infohash, false, 12],
    ]);
  });

  it("已缓存图集在切回本源时失效：仅在首次需要生成时入队", async () => {
    const item = baseItem([]);
    const modal = (sourceId: number) => (
      <ToastHost>
        <DetailModal item={item} sourceId={sourceId} blur={false} busy={false} onClose={() => {}} onDownload={vi.fn()} />
      </ToastHost>
    );
    const cached = (sid: number) => ({
      ...item, title: `缓存 ${sid}`, gallery_status: "ok",
      images: [{ path: `gallery/${infohash}/source-${sid}/0.webp`, w: 40, h: 60 }],
    });
    torrent.mockResolvedValueOnce(cached(11)).mockResolvedValueOnce(cached(12))
      .mockResolvedValueOnce({ ...item, title: "本源新样片", gallery_status: "idle", images: [] });
    const view = render(modal(11));
    await screen.findByText("缓存 11");
    view.rerender(modal(12));
    await screen.findByText("缓存 12");
    expect(buildGallery).not.toHaveBeenCalled();
    view.rerender(modal(11));
    await screen.findByText("本源新样片");
    expect(screen.queryByTitle("查看第 1 张")).toBeNull();
    expect(buildGallery.mock.calls).toEqual([[infohash, false, 11]]);
  });

  it("切源立即清除旧图集，旧重新抓取错误不污染新来源，下载仍可用", async () => {
    const user = userEvent.setup();
    const itemA = {
      ...baseItem([option(11, "来源 A", true, 5 * GIB, "rev-a")]),
      title: "A 列表",
      source_view: true,
    };
    const itemB = {
      ...baseItem([option(12, "来源 B", true, 6 * GIB, "rev-b")]),
      title: "B 列表",
      source_view: true,
    };
    let rejectARebuild: (err: Error) => void = () => undefined;
    let resolveB: (value: unknown) => void = () => undefined;
    buildGallery
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectARebuild = reject; }))
      .mockResolvedValueOnce({ ok: true, status: "pending" });
    torrent
      .mockResolvedValueOnce({
        ...itemA,
        title: "A 详情",
        images: [{ path: `gallery/${infohash}/source-11/0.webp`, w: 40, h: 60 }],
        gallery_status: "ok",
      })
      .mockImplementationOnce(() => new Promise((resolve) => { resolveB = resolve; }));
    const onDownload = vi.fn(async () => true);
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} sourceId={11} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    expect(await screen.findByText("A 详情")).toBeInTheDocument();
    expect(screen.getByTitle("查看第 1 张")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "重新抓取" }));
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, true, 11));

    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} sourceId={12} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledWith(infohash, false, 12));
    expect(screen.queryByText("A 详情")).toBeNull();
    expect(screen.queryByTitle("查看第 1 张")).toBeNull();
    expect(screen.getByRole("button", { name: "重新抓取" })).toBeDisabled();
    expect(buildGallery.mock.calls).toEqual([[infohash, true, 11]]);

    await act(async () => {
      resolveB({
        ...itemB,
        title: "B 当前详情",
        images: [],
        gallery_status: "idle",
      });
    });
    expect(await screen.findByText("B 当前详情")).toBeInTheDocument();
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, false, 12));

    await act(async () => {
      rejectARebuild(new Error("A 旧图集请求失败"));
    });
    expect(screen.queryByText("抓取失败，可点「重新抓取」")).toBeNull();
    expect(screen.getByText("B 当前详情")).toBeInTheDocument();

    const send = screen.getByRole("button", { name: /发送到 qBittorrent/ });
    expect(send).not.toBeDisabled();
    await user.click(send);
    await waitFor(() => expect(onDownload).toHaveBeenCalledWith(
      expect.objectContaining({ infohash }),
      { source_id: 12, evidence_rev: "rev-b" },
    ));
  });

  it("重新抓取已有图集时重读当前来源详情，迟到旧轮询不覆盖新来源", async () => {
    const user = userEvent.setup();
    const itemA = {
      ...baseItem([option(11, "来源 A", true, 5 * GIB, "rev-a")]),
      title: "A 列表",
      source_view: true,
    };
    const itemB = {
      ...baseItem([option(12, "来源 B", true, 6 * GIB, "rev-b")]),
      title: "B 列表",
      source_view: true,
    };
    let resolveOldPoll: (value: unknown) => void = () => undefined;
    torrent
      .mockResolvedValueOnce({
        ...itemA,
        title: "A 详情",
        images: [{ path: `gallery/${infohash}/source-11/0.webp`, w: 40, h: 60 }],
        gallery_status: "ok",
      })
      .mockImplementationOnce(() => new Promise((resolve) => { resolveOldPoll = resolve; }))
      .mockResolvedValueOnce({
        ...itemB,
        title: "B 详情",
        images: [{ path: `gallery/${infohash}/source-12/0.webp`, w: 40, h: 60 }],
        gallery_status: "ok",
      });
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} sourceId={11} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("A 详情")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "重新抓取" }));
    await waitFor(() => expect(buildGallery).toHaveBeenCalledWith(infohash, true, 11));
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(2), { timeout: 4000 });
    expect(torrent).toHaveBeenLastCalledWith(infohash, false, 11);

    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} sourceId={12} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("B 详情")).toBeInTheDocument();
    expect(document.querySelector(".gallery-item img")?.getAttribute("src")).toContain("source-12/0.webp");

    await act(async () => {
      resolveOldPoll({
        ...itemA,
        title: "A 迟到轮询详情",
        images: [{ path: `gallery/${infohash}/source-11/9.webp`, w: 40, h: 60 }],
        gallery_status: "ok",
      });
    });
    expect(screen.getByText("B 详情")).toBeInTheDocument();
    expect(screen.queryByText("A 迟到轮询详情")).toBeNull();
    expect(document.querySelector(".gallery-item img")?.getAttribute("src")).toContain("source-12/0.webp");
    expect(document.querySelector(".gallery-item img")?.getAttribute("src")).not.toContain("source-11/9.webp");
    expect(buildGallery.mock.calls).toEqual([[infohash, true, 11]]);
  });

  it("切到另一 infohash 时不沿用上一条的评分和票数", async () => {
    const itemA = { ...baseItem(defaultOptions), rating: 4.5, rating_votes: 100 };
    const itemB = {
      ...baseItem(defaultOptions),
      infohash: "b".repeat(40),
      code: "XYZ-002",
      code_key: "XYZ002",
      title: "B 条目",
      rating: null,
      rating_votes: 0,
    };
    torrent.mockImplementation(async (hash: string) => ({
      ...(hash === itemB.infohash ? itemB : itemA),
      images: [],
      gallery_status: "done",
    }));
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    expect(await screen.findByText("★ 4.50")).toBeInTheDocument();
    expect(screen.getByText("100 人")).toBeInTheDocument();
    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("★ 4.50")).toBeNull();
    expect(screen.queryByText("100 人")).toBeNull();
  });

  it("旧条目的迟到翻译结果不覆盖新条目", async () => {
    const user = userEvent.setup();
    const itemA = { ...baseItem(defaultOptions), title: "A 条目" };
    const itemB = {
      ...baseItem(defaultOptions),
      infohash: "b".repeat(40),
      code: "XYZ-002",
      code_key: "XYZ002",
      title: "B 条目",
    };
    let resolveTranslate: (value: unknown) => void = () => undefined;
    translateOne.mockImplementation(() => new Promise((resolve) => { resolveTranslate = resolve; }));
    torrent.mockImplementation(async (hash: string) => ({
      ...(hash === itemB.infohash ? itemB : itemA),
      images: [],
      gallery_status: "done",
    }));
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: "翻译标题" }));
    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(2));
    await act(async () => {
      resolveTranslate({ ok: true, items: [{ source_id: 1, status: "ok", title_zh: "A 的迟到译文" }] });
      await Promise.resolve();
    });
    expect(screen.queryByText("A 的迟到译文")).toBeNull();
  });

  it("旧条目的迟到手动取分不写入新条目", async () => {
    const user = userEvent.setup();
    const itemA = { ...baseItem(defaultOptions), title: "A 条目", rating: null, rating_votes: 0 };
    const itemB = {
      ...baseItem(defaultOptions),
      infohash: "b".repeat(40),
      code: "XYZ-002",
      code_key: "XYZ002",
      title: "B 条目",
      rating: null,
      rating_votes: 0,
    };
    let resolveRating: (value: unknown) => void = () => undefined;
    fetchRating.mockImplementation(() => new Promise((resolve) => { resolveRating = resolve; }));
    torrent.mockImplementation(async (hash: string) => ({
      ...(hash === itemB.infohash ? itemB : itemA),
      images: [],
      gallery_status: "done",
    }));
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: "现在取分" }));
    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(2));
    await act(async () => {
      resolveRating({ status: "ok", score: 5, votes: 42 });
      await Promise.resolve();
    });
    expect(screen.queryByText("★ 5.00")).toBeNull();
    expect(screen.queryByText("42 人")).toBeNull();
  });

  it("同一 hash 切换实际发送来源后，旧来源的迟到翻译不覆盖当前来源", async () => {
    const user = userEvent.setup();
    const sourceOptions = [
      option(1, "来源一", true, 5 * GIB, "rev-1"),
      option(2, "来源二", true, 6 * GIB, "rev-2"),
    ];
    const item = { ...baseItem(sourceOptions), title: "多来源条目" };
    let resolveTranslate: (value: unknown) => void = () => undefined;
    translateOne.mockImplementation(() => new Promise((resolve) => { resolveTranslate = resolve; }));
    torrent.mockResolvedValue({ ...item, images: [], gallery_status: "done" });
    render(
      <ToastHost>
        <DetailModal item={item} blur={false} busy={false} onClose={() => {}} onDownload={async () => true} />
      </ToastHost>,
    );
    const sourceSelect = await screen.findByLabelText("发送来源");
    await user.selectOptions(sourceSelect, "1");
    await user.click(screen.getByRole("button", { name: "翻译标题" }));
    await user.selectOptions(sourceSelect, "2");
    await act(async () => {
      resolveTranslate({ ok: true, items: [{ source_id: 1, status: "ok", title_zh: "来源一的迟到译文" }] });
      await Promise.resolve();
    });
    expect(screen.queryByText("来源一的迟到译文")).toBeNull();
    expect(translateOne).toHaveBeenCalledWith(item.infohash, 1);
  });
});

describe("DetailModal 手动发送 504 未确认保护", () => {
  const MANUAL_ID = "manual-abc1234567890";

  beforeEach(() => {
    torrent.mockReset().mockResolvedValue({
      ...baseItem(defaultOptions),
      images: [],
      gallery_status: "done",
    });
    markViewed.mockReset().mockResolvedValue({ ok: true });
    buildGallery.mockReset().mockResolvedValue({ ok: true });
    fetchRating.mockReset();
    translateOne.mockReset();
    reconcileDownloads.mockReset().mockResolvedValue({ ok: true, in_qbit: 2, checked: 2 });
    window.scrollTo = vi.fn();
  });

  it("504 submit_uncertain 显示未确认、禁用重复发送、按 request_id 进发送历史核对且不执行任意 URL", async () => {
    const user = userEvent.setup();
    const body = {
      ok: false, code: "submit_uncertain", detail: "发送结果未确认，请先在 qB 中检查，勿盲目重复提交",
      request_id: MANUAL_ID, infohash: "a".repeat(40), status: "uncertain",
      reconcile_required: true, retryable: false,
      verify_endpoint: `https://attacker.invalid/api/downloads/smart/operations/${MANUAL_ID}/verify`,
    };
    const onDownload = vi.fn().mockRejectedValueOnce(
      new ApiError(body.detail, 504, "submit_uncertain", body),
    );
    const onGoSendHistory = vi.fn();
    render(
      <ToastHost>
        <DetailModal
          item={baseItem(defaultOptions)}
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={onDownload}
          onGoSendHistory={onGoSendHistory}
        />
      </ToastHost>,
    );
    expect(await screen.findByRole("button", { name: /发送到 qBittorrent/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /发送到 qBittorrent/ }));
    expect(await screen.findByText(/结果未确认：发送结果未确认/)).toBeInTheDocument();
    expect(screen.queryByText(/^已发送：/)).toBeNull();
    const btn = screen.getByRole("button", { name: "结果未确认 · 先检查 qB 再发" });
    expect(btn).toBeDisabled();
    expect(screen.getByText(MANUAL_ID)).toBeInTheDocument();
    await user.click(btn);
    await waitFor(() => expect(onDownload).toHaveBeenCalledTimes(1));
    expect(onGoSendHistory).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "执行下载对账核对" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "到发送历史核对" }));
    expect(onGoSendHistory).toHaveBeenCalledTimes(1);
    expect(onGoSendHistory).toHaveBeenCalledWith(MANUAL_ID);
    expect(JSON.stringify(onGoSendHistory.mock.calls)).not.toContain("attacker.invalid");
  });

  it("504 download_log_fallback 无编号时保持未确认并提供既有下载对账界面", async () => {
    const user = userEvent.setup();
    const body = {
      ok: false, code: "submit_uncertain", detail: "发送结果未确认，请先在 qB 中检查，勿盲目重复提交",
      request_id: null, infohash: "a".repeat(40), status: "uncertain", reconcile_required: true, retryable: false,
      verify_endpoint: "/api/downloads/reconcile", verify_mode: "reconcile",
      persistence_state: "download_log_fallback", persisted: true, history_available: false,
      persistence_warning: "发送历史未写入；请使用既有下载对账核对 qBittorrent 任务列表",
    };
    const onDownload = vi.fn().mockRejectedValueOnce(new ApiError(body.detail, 504, "submit_uncertain", body));
    const onGoSendHistory = vi.fn();
    render(
      <ToastHost>
        <DetailModal
          item={baseItem(defaultOptions)}
          blur={false}
          busy={false}
          onClose={() => {}}
          onDownload={onDownload}
          onGoSendHistory={onGoSendHistory}
        />
      </ToastHost>,
    );
    await user.click(await screen.findByRole("button", { name: /发送到 qBittorrent/ }));
    expect(await screen.findByText(/结果未确认：发送结果未确认/)).toBeInTheDocument();
    const btn = screen.getByRole("button", { name: "结果未确认 · 先检查 qB 再发" });
    expect(btn).toBeDisabled();
    expect(screen.queryByRole("button", { name: "到发送历史核对" })).toBeNull();
    expect(screen.queryByText(MANUAL_ID)).toBeNull();
    expect(screen.getByText(/发送历史未写入（不可按编号查询）/)).toBeInTheDocument();
    expect(onGoSendHistory).not.toHaveBeenCalled();
    const reconcile = screen.getByRole("button", { name: "执行下载对账核对" });
    await user.click(reconcile);
    await waitFor(() => expect(reconcileDownloads).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/已完成下载对账：qB 当前 2 个任务/)).toBeInTheDocument();
    expect(screen.getByText(/不会自动解锁重复发送/)).toBeInTheDocument();
    expect(btn).toBeDisabled();
    expect(onDownload).toHaveBeenCalledTimes(1);
  });

  it("504 insufficient 无编号未持久化时明确提示重启不保留防重并保持禁用", async () => {
    const user = userEvent.setup();
    const body = {
      ok: false, code: "submit_uncertain", detail: "发送结果未确认，请先在 qB 中检查，勿盲目重复提交",
      request_id: null, infohash: "a".repeat(40), status: "uncertain", reconcile_required: true, retryable: false,
      verify_endpoint: "/api/downloads/reconcile", verify_mode: "reconcile",
      persistence_state: "insufficient", persisted: false, history_available: false,
      persistence_warning: "本地发送记录写入不完整；重启后无法自动恢复该未确认保护，请先在 qBittorrent 核对",
    };
    reconcileDownloads.mockRejectedValueOnce(new Error("synthetic reconcile unavailable"));
    const onDownload = vi.fn().mockRejectedValueOnce(new ApiError(body.detail, 504, "submit_uncertain", body));
    render(
      <ToastHost>
        <DetailModal item={baseItem(defaultOptions)} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    await user.click(await screen.findByRole("button", { name: /发送到 qBittorrent/ }));
    expect(await screen.findByText(/结果未确认：发送结果未确认/)).toBeInTheDocument();
    const btn = screen.getByRole("button", { name: "结果未确认 · 先检查 qB 再发" });
    expect(btn).toBeDisabled();
    expect(screen.getByText(/未确认结果未持久化/)).toBeInTheDocument();
    expect(screen.getByText(/服务重启后不会保留本机防重保护/)).toBeInTheDocument();
    expect(screen.getByText(/重启后无法自动恢复该未确认保护/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "到发送历史核对" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "执行下载对账核对" }));
    expect(await screen.findByText(/下载对账失败：synthetic reconcile unavailable/)).toBeInTheDocument();
    expect(btn).toBeDisabled();
    expect(onDownload).toHaveBeenCalledTimes(1);
  });

  it("409 unresolved_operation 保持可见确认未发送，但不提供可重试安全重发入口，改为显式下载对账", async () => {
    const user = userEvent.setup();
    const message = "存在未确认的发送记录，请先在 qBittorrent 或下载对账中核对，未提交种子";
    const onDownload = vi.fn().mockRejectedValueOnce(
      new ApiError(message, 409, "unresolved_operation", { ok: false, code: "unresolved_operation", error: message }),
    );
    render(
      <ToastHost>
        <DetailModal item={baseItem(defaultOptions)} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    await user.click(await screen.findByRole("button", { name: /发送到 qBittorrent/ }));
    expect(await screen.findByText(new RegExp(`确认未发送：${message}`))).toBeInTheDocument();
    const guarded = screen.getByRole("button", { name: "确认未发送 · 先核对未确认记录" });
    expect(guarded).toBeDisabled();
    expect(screen.queryByRole("button", { name: "确认未发送 · 重试" })).toBeNull();
    expect(screen.queryByText(/^已发送：/)).toBeNull();
    expect(screen.getByText(/未见目标不等于可安全重发/)).toBeInTheDocument();
    await user.click(guarded);
    expect(onDownload).toHaveBeenCalledTimes(1);
    expect(reconcileDownloads).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "执行下载对账核对" }));
    await waitFor(() => expect(reconcileDownloads).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/已完成下载对账：qB 当前 2 个任务/)).toBeInTheDocument();
    expect(guarded).toBeDisabled();
    expect(onDownload).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/^已发送：/)).toBeNull();
  });

  it("409 pre_submit_failed 仍显示确认未发送并可显式重试", async () => {
    const user = userEvent.setup();
    const onDownload = vi.fn().mockRejectedValueOnce(
      new ApiError("发送前检查失败，未提交种子：分类不存在", 409, "pre_submit_failed", {
        ok: false, code: "pre_submit_failed", error: "发送前检查失败，未提交种子：分类不存在",
      }),
    );
    render(
      <ToastHost>
        <DetailModal item={baseItem(defaultOptions)} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    await user.click(await screen.findByRole("button", { name: /发送到 qBittorrent/ }));
    expect(await screen.findByText(/确认未发送：发送前检查失败/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "确认未发送 · 重试" })).toBeEnabled();
  });

  it("旧条目的迟到 504 未确认不污染新条目的发送入口", async () => {
    const user = userEvent.setup();
    let rejectOld: (err: Error) => void = () => undefined;
    const onDownload = vi.fn().mockImplementationOnce(
      () => new Promise<never>((_resolve, reject) => { rejectOld = reject; }),
    );
    const itemA = baseItem(defaultOptions);
    const itemB = { ...baseItem(defaultOptions), infohash: "b".repeat(40), code: "XYZ-002", code_key: "XYZ002", title: "B 条目" };
    torrent.mockImplementation(async (hash: string) => ({
      ...(hash === itemB.infohash ? itemB : itemA),
      images: [],
      gallery_status: "done",
    }));
    const view = render(
      <ToastHost>
        <DetailModal item={itemA} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    await screen.findByRole("button", { name: /发送到 qBittorrent/ });
    await user.click(screen.getByRole("button", { name: /发送到 qBittorrent/ }));
    await waitFor(() => expect(onDownload).toHaveBeenCalledTimes(1));
    view.rerender(
      <ToastHost>
        <DetailModal item={itemB} blur={false} busy={false} onClose={() => {}} onDownload={onDownload} />
      </ToastHost>,
    );
    await waitFor(() => expect(torrent).toHaveBeenCalledTimes(2));
    await act(async () => {
      rejectOld(new ApiError("发送结果未确认，请先在 qB 中检查", 504, "submit_uncertain", {
        request_id: MANUAL_ID, infohash: itemA.infohash, status: "uncertain",
      }));
      await Promise.resolve();
    });
    expect(screen.queryByText(/结果未确认：/)).toBeNull();
    expect(screen.getByRole("button", { name: /发送到 qBittorrent/ })).toBeEnabled();
  });
});
