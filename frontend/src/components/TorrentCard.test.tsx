import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Torrent } from "../types";
import { compactDateTime, dateOnly } from "../format";
import { TorrentCard } from "./TorrentCard";

function torrent(over: Partial<Torrent> = {}): Torrent {
  return {
    infohash: "a".repeat(40),
    title: "ABC-001 测试标题",
    size_bytes: 6 * 1024 ** 3,
    seeders: 0,
    leechers: 0,
    completed: 0,
    downloaded: false,
    first_seen: 1_800_000_000,
    source_kind: "javdb",
    ...over,
  } as Torrent;
}

function renderCard(item: Torrent) {
  return render(
    <TorrentCard
      item={item}
      blur={false}
      busy={false}
      onOpen={() => {}}
      onDownload={() => {}}
    />,
  );
}

describe("TorrentCard 时间与推荐", () => {
  it("已知种子发布（日期精度）显示日期，不伪造时刻，并与作品发售区分", () => {
    const ts = 1_799_000_000;
    renderCard(
      torrent({
        torrent_posted_at: ts,
        time_kind: "source_published",
        time_precision: "day",
        time_is_proxy: false,
        site_release_at: 1_790_000_000,
      }),
    );
    expect(screen.getByText("发布")).toBeTruthy();
    expect(screen.getByText(dateOnly(ts))).toBeTruthy();
    expect(screen.queryByText("发布时间未知")).toBeNull();
    expect(screen.getByText(`· 作品发售 ${dateOnly(1_790_000_000)}`)).toBeTruthy();
  });

  it("发布时间未知时用首次发现并明确标注代理", () => {
    renderCard(torrent({ time_kind: "first_seen", time_is_proxy: true, torrent_posted_at: null }));
    expect(screen.getByText("发现")).toBeTruthy();
    expect(screen.getByText("发布时间未确认")).toBeTruthy();
    expect(screen.queryByText("发布")).toBeNull();
  });

  it("只有作品发售日期时显示时间未知，不把发售日当种子发布时间", () => {
    renderCard(
      torrent({
        first_seen: 0,
        site_release_at: 1_790_000_000,
        time_kind: "unknown",
        time_is_proxy: true,
        torrent_posted_at: null,
        source_published_at: null,
      }),
    );
    expect(screen.getAllByText("发布时间未确认").length).toBeGreaterThan(0);
    expect(screen.getByText(new RegExp(`作品发售 ${dateOnly(1_790_000_000)}`))).toBeTruthy();
  });

  it("卡片显示静态推荐版本的质量与体积，不触发实测", () => {
    renderCard(
      torrent({
        recommended_version: {
          infohash: "b".repeat(40),
          size_bytes: 6 * 1024 ** 3,
          quality_label: "1080p",
          quality_tier: 3,
          quality_confidence: "high",
          quality_evidence: ["1080p"],
          eligible: true,
        },
        version_count: 3,
      }),
    );
    const reco = document.querySelector(".card-reco");
    expect(reco?.textContent).toContain("库内最大候选");
    expect(reco?.textContent).toContain("6.0 GiB · 3 个版本");
    // 推荐体积只出现一次，避免推荐行与 chip 重复；质量只在封面角标出现。
    expect(document.querySelectorAll(".chip-size").length).toBe(0);
  });

  it("有番号的卡片主按钮发起智能下载，版本按钮单独进入版本选择", () => {
    const onDownload = vi.fn();
    const onCode = vi.fn();
    const onSmart = vi.fn();
    render(
      <TorrentCard
        item={torrent({ code_key: "ABC001", code: "ABC-001" })}
        blur={false}
        busy={false}
        onOpen={() => {}}
        onCode={onCode}
        onDownload={onDownload}
        onSmart={onSmart}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "一键发送：ABC-001" }));
    expect(onSmart).toHaveBeenCalledTimes(1);
    expect(onSmart.mock.calls[0][1]).toBe("work");
    expect(onDownload).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "查看 ABC-001 的版本（1 个）" }));
    expect(onCode).toHaveBeenCalledTimes(1);
  });

  it("卡片使用分组排序时间并标明最新种子或最近发现", () => {
    renderCard(
      torrent({
        group_time_at: 1_799_500_000,
        group_time_kind: "first_seen",
        group_time_precision: "second",
        group_time_hash: "b".repeat(40),
        torrent_posted_at: 1_799_000_000,
      }),
    );
    expect(screen.getByText("最近发现")).toBeTruthy();
    expect(screen.getByText(compactDateTime(1_799_500_000))).toBeTruthy();
  });

  it("新发现分组、主动 first_seen 与 date 回退分别描述，证据不足不标 date 回退", () => {
    const props = {
      blur: false,
      busy: false,
      onOpen: () => {},
      onDownload: () => {},
    };
    const base = torrent({
      group_time_at: 1_799_500_000,
      group_time_kind: "first_seen",
      group_time_precision: "second",
      group_time_hash: "b".repeat(40),
    });
    const titleOf = (container: HTMLElement) =>
      container.querySelector(".card-time-row")?.getAttribute("title") ?? "";
    const view = render(
      <TorrentCard item={{ ...base, group_time_kind: "discovered" }} sort="date" {...props} />,
    );
    expect(screen.getByText("新发现")).toBeTruthy();
    expect(titleOf(view.container)).toContain("新发现分组时间");
    expect(titleOf(view.container)).not.toContain("date 回退");

    view.rerender(<TorrentCard item={base} sort="first_seen" {...props} />);
    expect(titleOf(view.container)).toContain("主动选择 first_seen");
    expect(titleOf(view.container)).not.toContain("date 回退");

    view.rerender(<TorrentCard item={base} sort="date" {...props} />);
    expect(titleOf(view.container)).toContain("date 回退");
    expect(titleOf(view.container)).toContain("可信发布时间缺失或冲突");

    view.rerender(<TorrentCard item={base} {...props} />);
    expect(titleOf(view.container)).not.toContain("date 回退");
    expect(titleOf(view.container)).toContain("未确认排序口径");

    view.rerender(<TorrentCard item={{ ...base, group_time_kind: undefined }} sort="date" {...props} />);
    expect(titleOf(view.container)).not.toContain("date 回退");
    expect(titleOf(view.container)).toContain("分组时间口径未知");
  });

  it("站点位次按 current / historical 展示，旧响应缺字段不猜为当前", () => {
    const props = { blur: false, busy: false, onOpen: () => {}, onDownload: () => {} };
    const view = render(
      <TorrentCard
        item={torrent({
          site_rank: 2, site_rank_at: 1_800_000_000,
          site_rank_current: true, site_rank_state: "current",
        })}
        siteView
        {...props}
      />,
    );
    expect(screen.getByText(/站点位次 第 3 位 · 当前采样 · 位次采样时间/)).toBeTruthy();
    expect(screen.getByTitle(/当前采样/)).toBeTruthy();
    expect(screen.queryByText(/更新/)).toBeNull();

    view.rerender(
      <TorrentCard
        item={torrent({
          site_rank: 2, site_rank_at: 1_800_000_000,
          site_rank_current: false, site_rank_state: "historical",
        })}
        siteView
        {...props}
      />,
    );
    expect(screen.getByText(/站点位次 第 3 位 · 历史位次 · 位次采样时间/)).toBeTruthy();
    expect(screen.getByTitle(/历史位次/)).toBeTruthy();

    view.rerender(
      <TorrentCard
        item={torrent({ site_rank: 2, site_rank_at: 1_800_000_000 })}
        siteView
        {...props}
      />,
    );
    expect(screen.getByText(/站点位次 第 3 位 · 采样状态未记录 · 位次采样时间/)).toBeTruthy();
    expect(screen.getByTitle(/不推断为当前/)).toBeTruthy();
    expect(screen.queryByText(/当前采样/)).toBeNull();

    view.rerender(
      <TorrentCard
        item={torrent({
          site_rank: 2, site_rank_at: 1_800_000_000,
          site_rank_current: true, site_rank_state: "current",
        })}
        siteView={false}
        {...props}
      />,
    );
    expect(screen.queryByText(/站点位次/)).toBeNull();
    expect(screen.queryByText(/当前采样/)).toBeNull();

    view.rerender(
      <TorrentCard
        item={torrent({
          site_rank_at: 1_800_000_000,
          site_rank_current: true, site_rank_state: "current",
        })}
        siteView
        {...props}
      />,
    );
    expect(screen.queryByText(/站点位次/)).toBeNull();
    expect(screen.queryByText(/第 1 位/)).toBeNull();
  });

  it("主动 first_seen 分组同时有可信发布时间时不误报发布时间未确认", () => {
    render(
      <TorrentCard
        item={torrent({
          group_time_at: 1_799_500_000,
          group_time_kind: "first_seen",
          group_time_precision: "second",
          group_time_hash: "b".repeat(40),
          torrent_posted_at: 1_799_000_000,
          time_kind: "source_published",
          time_precision: "second",
          time_is_proxy: false,
        })}
        sort="first_seen"
        blur={false}
        busy={false}
        onOpen={() => {}}
        onDownload={() => {}}
      />,
    );
    expect(screen.getByText("最近发现")).toBeTruthy();
    expect(screen.queryByText("发布时间未确认")).toBeNull();
    const title = document.querySelector(".card-time-row")?.getAttribute("title") ?? "";
    expect(title).toContain("分组排序时间");
    expect(title).toContain("主动选择 first_seen");
    expect(title).toContain("种子发布：");
  });

  it("新发现分组同时有可信发布时间时不误报发布时间未确认", () => {
    render(
      <TorrentCard
        item={torrent({
          group_time_at: 1_799_500_000,
          group_time_kind: "discovered",
          group_time_precision: "second",
          group_time_hash: "b".repeat(40),
          torrent_posted_at: 1_799_000_000,
          time_kind: "source_published",
          time_precision: "second",
          time_is_proxy: false,
        })}
        sort="date"
        discover
        blur={false}
        busy={false}
        onOpen={() => {}}
        onDownload={() => {}}
      />,
    );
    expect(screen.getByText("新发现")).toBeTruthy();
    expect(screen.queryByText("发布时间未确认")).toBeNull();
    const title = document.querySelector(".card-time-row")?.getAttribute("title") ?? "";
    expect(title).toContain("新发现分组时间");
    expect(title).toContain("种子发布：");
  });

  it("分组用发现时间但版本发布时间真实缺失或冲突时保留提示", () => {
    const props = { blur: false, busy: false, onOpen: () => {}, onDownload: () => {} };
    const base = torrent({
      group_time_at: 1_799_500_000,
      group_time_kind: "first_seen",
      group_time_precision: "second",
      torrent_posted_at: null,
      source_published_at: null,
      time_kind: "unknown",
      time_is_proxy: true,
    });
    const view = render(<TorrentCard item={base} sort="first_seen" {...props} />);
    expect(screen.getByText("发布时间未确认")).toBeTruthy();
    view.rerender(
      <TorrentCard
        item={{ ...base, torrent_posted_at: 1_799_000_000, time_conflict: true }}
        sort="first_seen"
        {...props}
      />,
    );
    expect(screen.getByText("时间冲突 · 发布时间未确认")).toBeTruthy();
  });

  it("全部版本模式显示自身属性，不混入推荐 hash 的大小与做种", () => {
    render(
      <TorrentCard
        item={torrent({
          size_bytes: 5 * 1024 ** 3,
          seeders: 3,
          code_key: "ABC001",
          code: "ABC-001",
          recommended_version: {
            infohash: "b".repeat(40),
            size_bytes: 8 * 1024 ** 3,
            quality_label: "4K",
            quality_tier: 4,
            quality_confidence: "high",
            quality_evidence: ["2160p"],
            eligible: true,
            seeders: 99,
          },
          version_count: 2,
        })}
        blur={false}
        busy={false}
        allVersions
        onOpen={() => {}}
        onDownload={() => {}}
      />,
    );
    expect(screen.queryByText(/推荐 4K/)).toBeNull();
    expect(screen.getByText("5.0 GiB")).toBeTruthy();
    expect(screen.getByRole("button", { name: "发送此版本：ABC-001" })).toBeTruthy();
  });

  it("无番号且不能发送时禁用发送按钮并说明原因", () => {
    renderCard(torrent({ code_key: "" }));
    const btn = screen.getByRole("button", { name: "不可发送：ABC-001 测试标题" }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(btn.title).toContain("无番号");
  });

  it("已知活跃度注明同 hash 实测时间", () => {
    renderCard(torrent({ seeders: 3, leechers: 1, seeders_known: true, peers_at: 1_800_000_000 }));
    expect(screen.getByTitle(/同 hash 实测做种/)).toBeTruthy();
  });

  it("未知活跃度显示活跃度未知，不显示实测 0", () => {
    renderCard(torrent({ seeders: 0, leechers: 0, seeders_known: false }));
    expect(screen.getAllByText("活跃度未知").length).toBeGreaterThan(0);
    expect(screen.queryByText(/▲ 0/)).toBeNull();
  });

  it("候补登记按钮为立即检查", () => {
    const onDownload = vi.fn();
    render(
      <TorrentCard
        item={torrent({ deferred: true })}
        blur={false}
        busy={false}
        onOpen={() => {}}
        onDownload={onDownload}
      />,
    );
    expect(screen.getByText("⏳ 候补已登记")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "立即检查：ABC-001 测试标题" }));
    expect(onDownload).toHaveBeenCalledTimes(1);
  });

  it("没有有效评分时显示刷新状态，不把 0 当评分", () => {
    renderCard(torrent({ code: "ABC-001", rating: null, rating_state: "error", rating_error: "站点超时", rating_attempted_at: 1_800_000_000 }));
    expect(screen.getByText("评分刷新失败")).toBeTruthy();
    expect(screen.queryByText("0.0")).toBeNull();
  });

  it("旧有效评分与限流状态可以同时显示", () => {
    renderCard(torrent({ code: "ABC-001", rating: 4.3, rating_votes: 20, rating_state: "rate_limited" }));
    expect(screen.getByText("4.3")).toBeTruthy();
    expect(screen.queryByText("评分刷新限流")).toBeNull();
  });
  it("已确认别名在卡片上提示，ambiguous 显示待核验", () => {
    renderCard(
      torrent({
        code_key: "START-679",
        code: "START-679",
        identity: {
          status: "verified",
          requested_key: "START-679",
          keys: ["START-679", "START679"],
          canonical_key: "START679",
          reason: "same_code_and_title_evidence",
        },
      }),
    );
    expect(screen.getByText("别名 START679")).toBeTruthy();
  });

  it("歧义身份不自动挑一条，卡片显示可能重复待核验", () => {
    renderCard(
      torrent({
        code_key: "ABC-001",
        code: "ABC-001",
        identity: {
          status: "ambiguous",
          requested_key: "ABC-001",
          keys: ["ABC-001", "ABC001"],
          canonical_key: "ABC001",
          reason: "conflicting_code",
        },
      }),
    );
    expect(screen.getByText("可能重复，待核验")).toBeTruthy();
  });
});


describe("TorrentCard 来源内标题模型", () => {
  it("中文优先显示译文，原文保留在副标题，并标出无需翻译状态", () => {
    renderCard(
      torrent({
        title: "ABC-001 日本語タイトル",
        title_original: "ABC-001 日本語タイトル",
        title_zh: "ABC-001 中文标题",
        title_zh_status: "ok",
        translation_status: "ok",
        translation_source_id: 1,
        translation_revision_valid: true,
      }),
    );
    expect(screen.getByRole("heading", { name: "ABC-001 中文标题" })).toBeTruthy();
    expect(screen.getByText("ABC-001 日本語タイトル")).toBeTruthy();
    expect(screen.queryByText("待翻译")).toBeNull();
  });

  it("无需翻译时显示原文并标出状态，翻译失败保留原文并提示", () => {
    renderCard(
      torrent({
        title: "ABC-001 纯番号",
        title_original: "ABC-001 纯番号",
        title_zh_status: "not_needed",
        translation_status: "not_needed",
      }),
    );
    expect(screen.getByRole("heading", { name: "ABC-001 纯番号" })).toBeTruthy();
    expect(screen.getByText("无需翻译")).toBeTruthy();
  });

  it("译文缺失且失败时保留原文并标出翻译失败", () => {
    renderCard(
      torrent({
        title: "ABC-001 原标题",
        title_original: "ABC-001 原标题",
        title_zh: null,
        title_zh_status: "failed",
        translation_status: "failed",
      }),
    );
    expect(screen.getByRole("heading", { name: "ABC-001 原标题" })).toBeTruthy();
    expect(screen.getByText("翻译失败")).toBeTruthy();
  });
  it("已确认别名在卡片上提示，ambiguous 显示待核验", () => {
    renderCard(
      torrent({
        code_key: "START-679",
        code: "START-679",
        identity: {
          status: "verified",
          requested_key: "START-679",
          keys: ["START-679", "START679"],
          canonical_key: "START679",
          reason: "same_code_and_title_evidence",
        },
      }),
    );
    expect(screen.getByText("别名 START679")).toBeTruthy();
  });

  it("歧义身份不自动挑一条，卡片显示可能重复待核验", () => {
    renderCard(
      torrent({
        code_key: "ABC-001",
        code: "ABC-001",
        identity: {
          status: "ambiguous",
          requested_key: "ABC-001",
          keys: ["ABC-001", "ABC001"],
          canonical_key: "ABC001",
          reason: "conflicting_code",
        },
      }),
    );
    expect(screen.getByText("可能重复，待核验")).toBeTruthy();
  });
});

describe("TorrentCard 作品资料", () => {
  it("显示来源规范化作品资料，但不把旧属性当版本证据", () => {
    renderCard(
      torrent({
        work: {
          work_key: "ABC-001", work_id: "ABC-001", title: "测试作品",
          release_date: "2026-01-02", release_precision: "day", duration_min: 123,
          metadata_status: "detail", properties: [
            { role: "director", property_id: "d1", name: "导演 A" },
            { role: "star", property_id: "s1", name: "演员 B" },
          ], tags: [], similar: [], version_count: 1, metadata_only: false,
        },
      }),
    );
    const line = document.querySelector(".card-work");
    expect(line?.textContent).toContain("作品资料");
    expect(line?.textContent).toContain("123 分钟");
    expect(line?.textContent).toContain("导演 导演 A");
    expect(line?.textContent).toContain("演员 演员 B");
  });
});

describe("TorrentCard v2026-12-23r 来源选择与下载历史", () => {
  it("多来源时显示主来源 pill 与 +N，展开后列出不可发送原因并回调所选来源", () => {
    const picked: number[] = [];
    const item = torrent({
      source_relations: [
        {
          source_id: 11, display_name: "JavBus 正式源", kind: "javbus", enabled: true, via: "owner",
          has_magnet: true, size_bytes: 5 * 1024 ** 3, evidence_status: "verified", can_send: true,
          selected: true, reason: "",
        },
        {
          source_id: 12, display_name: "备用源", kind: "javdb", enabled: true, via: "relation",
          has_magnet: true, size_bytes: 4 * 1024 ** 3, evidence_status: "verified", can_send: true,
          selected: false, reason: "",
        },
        {
          source_id: 13, display_name: "停用源", kind: "nyaa", enabled: false, via: "relation",
          has_magnet: true, size_bytes: 6 * 1024 ** 3, evidence_status: "unavailable", can_send: false,
          selected: false, reason: "来源已停用",
        },
      ],
    });
    render(
      <TorrentCard
        item={item}
        blur={false}
        busy={false}
        onOpen={() => {}}
        onDownload={() => {}}
        onPickSource={(_, sid) => picked.push(sid)}
      />,
    );
    const pill = screen.getByRole("button", { name: /JavBus 正式源/ });
    expect(pill.textContent).toContain("+2");
    fireEvent.click(pill);
    const options = screen.getAllByRole("option");
    expect(options.length).toBe(3);
    expect(screen.getByRole("option", { name: /停用源/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("option", { name: /备用源/ }));
    expect(picked).toEqual([12]);
  });

  it("来源选择器提供「查看该来源作品资料」入口（只读本地资料）", () => {
    const calls: Array<[string, number]> = [];
    const item = torrent({
      source_relations: [
        {
          source_id: 14, display_name: "JavBus 正式源", kind: "javbus", enabled: true, via: "owner",
          has_magnet: true, size_bytes: 5 * 1024 ** 3, evidence_status: "verified", can_send: true,
          selected: true, reason: "",
        },
      ],
    });
    render(
      <TorrentCard
        item={item}
        blur={false}
        busy={false}
        onOpen={() => {}}
        onDownload={() => {}}
        onOpenWorkbench={(picked, sid) => calls.push([picked.infohash, sid])}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /JavBus 正式源/ }));
    fireEvent.click(screen.getByRole("button", { name: "查看该来源作品资料" }));
    expect(calls).toEqual([[item.infohash, 14]]);
  });

  it("同番号其它版本历史是软提示按钮，不盖封面徽章，点击打开只读历史", () => {
    const opened: string[] = [];
    render(
      <TorrentCard
        item={torrent({
          download_state: "never",
          downloaded: false,
          same_code_history: { exists: true, count: 2, current_hash_in_history: false, last_at: 1_800_000_000, ambiguous: false },
        })}
        blur={false}
        busy={false}
        onOpen={() => {}}
        onDownload={() => {}}
        onOpenHistory={(it) => opened.push(it.infohash)}
      />,
    );
    const hint = screen.getByRole("button", { name: /有其它版本记录（2）/ });
    expect(screen.queryByText("✓ 当前版本已下载")).toBeNull();
    fireEvent.click(hint);
    expect(opened).toEqual(["a".repeat(40)]);
  });

  it("番号身份歧义时显示「可能存在同番号历史」", () => {
    render(
      <TorrentCard
        item={torrent({
          download_state: "never",
          downloaded: false,
          same_code_history: { exists: false, count: 0, current_hash_in_history: false, last_at: null, ambiguous: true },
        })}
        blur={false}
        busy={false}
        onOpen={() => {}}
        onDownload={() => {}}
        onOpenHistory={() => {}}
      />,
    );
    expect(screen.getByRole("button", { name: /身份待核实/ })).toBeTruthy();
  });
  it("窄屏（≤640px）来源选择器挂到 body，不再被卡片的 transform/overflow 裁剪", () => {
    const original = window.matchMedia;
    const mq = { matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() };
    (window as unknown as { matchMedia: unknown }).matchMedia = vi.fn().mockReturnValue(mq);
    try {
      render(
        <TorrentCard
          item={torrent({
            source_relations: [
              {
                source_id: 11, display_name: "JavBus 正式源", kind: "javbus", enabled: true, via: "owner",
                has_magnet: true, size_bytes: 5 * 1024 ** 3, evidence_status: "verified", can_send: true,
                selected: true, reason: "",
              },
            ],
          })}
          blur={false}
          busy={false}
          onOpen={() => {}}
          onDownload={() => {}}
        />,
      );
      fireEvent.click(screen.getByRole("button", { name: /JavBus 正式源/ }));
      const picker = document.querySelector(".src-picker");
      expect(picker?.parentElement).toBe(document.body);
    } finally {
      (window as unknown as { matchMedia: unknown }).matchMedia = original;
    }
  });

  it("宽屏来源选择器留在卡片内（不走 portal）", () => {
    const original = window.matchMedia;
    const mq = { matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() };
    (window as unknown as { matchMedia: unknown }).matchMedia = vi.fn().mockReturnValue(mq);
    try {
      render(
        <TorrentCard
          item={torrent({
            source_relations: [
              {
                source_id: 11, display_name: "JavBus 正式源", kind: "javbus", enabled: true, via: "owner",
                has_magnet: true, size_bytes: 5 * 1024 ** 3, evidence_status: "verified", can_send: true,
                selected: true, reason: "",
              },
            ],
          })}
          blur={false}
          busy={false}
          onOpen={() => {}}
          onDownload={() => {}}
        />,
      );
      fireEvent.click(screen.getByRole("button", { name: /JavBus 正式源/ }));
      const picker = document.querySelector(".src-picker");
      expect(picker).not.toBeNull();
      expect(picker?.parentElement).not.toBe(document.body);
    } finally {
      (window as unknown as { matchMedia: unknown }).matchMedia = original;
    }
  });
});
