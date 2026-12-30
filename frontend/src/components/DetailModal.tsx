import { useCallback, useEffect, useRef, useState } from "react";
import { api, asset } from "../api";
import { bytes, dateTime, issueTimeOf, workReleaseOf } from "../format";
import { siteRankOf } from "../siteRank";
import type { GalleryImage, Torrent, TorrentDetail } from "../types";
import { sendOutcomeFromError, type SendOutcome } from "../downloadErrors";
import { Modal, Spinner, useToast } from "../ui";

export function DetailModal({
  item,
  blur,
  busy,
  onClose,
  onDownload,
  onGoSendHistory,
  onPrev,
  onNext,
  index = 0,
  total = 1,
  onViewed,
  onTagClick,
  onWorkPropClick,
  sourceView,
  sourceId,
}: {
  item: Torrent;
  blur: boolean;
  busy: boolean;
  onClose: () => void;
  onDownload: (item: Torrent, opts?: { source_id?: number; evidence_rev?: string }) => void | Promise<boolean | SendOutcome>;
  /** 504 未确认后用现有发送历史按 request_id 只读核对，不执行响应体 URL */
  onGoSendHistory?: (requestId?: string) => void;
  onPrev?: () => void;
  onNext?: () => void;
  index?: number;
  total?: number;
  onViewed?: (infohash: string) => void;
  /** 点详情里的标签：由列表页接管（关弹窗 + 应用 tag 筛选） */
  onTagClick?: (tag: string) => void;
  /** 点详情里的作品属性：仅稳定 Property ID 可筛选，旧字符串不扩权 */
  onWorkPropClick?: (role: string, propertyId: string) => void;
  /** 列表已提交结果的来源视图口径；旧响应缺 source_view 时仍沿用同一上下文 */
  sourceView?: boolean;
  /** 已成功提交的列表来源 ID；混合/全库不传，详情保持全局语义 */
  sourceId?: number;
}) {
  const toast = useToast();
  const scopedSourceId = sourceId && sourceId > 0 ? sourceId : undefined;
  const contextKey = `${item.infohash}|${scopedSourceId ?? "global"}`;
  const [detail, setDetail] = useState<TorrentDetail | null>(null);
  const [detailContext, setDetailContext] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [showCover, setShowCover] = useState(!blur);
  const [images, setImages] = useState<GalleryImage[]>([]);
  const [galleryStatus, setGalleryStatus] = useState<string>("idle");
  const [galleryTries, setGalleryTries] = useState(0);
  const [zoom, setZoom] = useState<number | null>(null);
  // 弹窗里的按钮点完要立刻变「已添加」，不必等列表重新拉一遍
  const [sent, setSent] = useState(false);
  const [outcome, setOutcome] = useState<SendOutcome | null>(null);
  const [reconcileState, setReconcileState] = useState<{ context: string; busy: boolean; text: string }>({
    context: contextKey, busy: false, text: "",
  });
  const sendSeq = useRef(0);
  const reconcileSeq = useRef(0);
  const detailReq = useRef(0);
  const contextKeyRef = useRef(contextKey);
  contextKeyRef.current = contextKey;
  const [sourceChoice, setSourceChoice] = useState<number | null>(null);
  const [translatingState, setTranslatingState] = useState<{ key: string; busy: boolean }>({ key: "", busy: false });
  // 评分：列表里可能还没抓到，这里允许现取一次，取到后本地立刻显示；状态必须绑定当前上下文。
  const [ratingState, setRatingState] = useState<{
    context: string;
    score: number | null;
    votes: number;
  }>(() => ({ context: contextKey, score: item.rating ?? null, votes: item.rating_votes ?? 0 }));
  const [takingState, setTakingState] = useState<{ context: string; busy: boolean }>({
    context: contextKey,
    busy: false,
  });
  const ratingSeq = useRef(0);
  const translateSeq = useRef(0);
  const rating = ratingState.context === contextKey ? ratingState.score : item.rating ?? null;
  const votes = ratingState.context === contextKey ? ratingState.votes : item.rating_votes ?? 0;
  const taking = takingState.context === contextKey && takingState.busy;
  const takeRating = useCallback(async () => {
    const codeKey = item.code_key;
    if (!codeKey || taking) return;
    const key = contextKeyRef.current;
    const seq = ++ratingSeq.current;
    setTakingState({ context: key, busy: true });
    try {
      const one = await api.fetchRating(codeKey);
      if (contextKeyRef.current !== key || seq !== ratingSeq.current) return;
      if (one.status === "ok" && one.score) {
        setRatingState({ context: key, score: one.score, votes: one.votes });
        toast("ok", `JavDB ${one.score.toFixed(2)} 分（${one.votes} 人评价）`);
      } else if (one.status === "missing") {
        toast("err", "JavDB 上没有给这部片打分");
      } else if (one.status === "login") {
        toast("err", "这一页要登录 JavDB 才看得到（无码 / FC2 条目）");
      } else {
        toast("err", one.error || "取分失败");
      }
    } catch (exc) {
      if (contextKeyRef.current !== key || seq !== ratingSeq.current) return;
      toast("err", exc instanceof Error ? exc.message : "取分失败");
    } finally {
      if (contextKeyRef.current === key && seq === ratingSeq.current) {
        setTakingState({ context: key, busy: false });
      }
    }
  }, [item.code_key, taking, toast]);

  useEffect(() => {
    sendSeq.current += 1;
    reconcileSeq.current += 1;
    ratingSeq.current += 1;
    translateSeq.current += 1;
    setOutcome(null);
    setSent(false);
    setReconcileState({ context: contextKey, busy: false, text: "" });
    setRatingState({ context: contextKey, score: item.rating ?? null, votes: item.rating_votes ?? 0 });
    setTakingState({ context: contextKey, busy: false });
    setTranslatingState({ key: "", busy: false });
  }, [item.infohash, sourceId, contextKey]);

  const galleryKicked = useRef<Set<string>>(new Set());
  const galleryActionSeq = useRef(0);
  const viewedCb = useRef(onViewed);
  viewedCb.current = onViewed;

  // 详情与图集状态都必须属于当前 (infohash, sourceId) 上下文；切源首帧旧内容立即隐藏。
  const activeDetail = detailContext === contextKey ? detail : null;
  const galleryContextReady = detailContext === contextKey;
  const visibleImages = galleryContextReady ? images : [];
  const visibleGalleryStatus = galleryContextReady ? galleryStatus : "idle";
  const visibleGalleryTries = galleryContextReady ? galleryTries : 0;

  const detailItem: Torrent = activeDetail
    ? {
        ...item,
        ...activeDetail,
        // 详情接口当前不附 work/release 证据时，沿用同一已提交列表来源上下文里的作品资料；
        // 时间/标题/首次发现等详情已返回的来源字段优先覆盖。
        work: activeDetail.work ?? item.work,
        site_release_at: activeDetail.site_release_at ?? item.site_release_at,
        release_date: activeDetail.release_date || item.release_date,
      }
    : item;
  const work = detailItem.work ?? null;
  const issueTime = issueTimeOf(detailItem);
  const workRelease = workReleaseOf(detailItem);
  const issueMeta = issueTime.timestamp
    ? `${issueTime.precisionLabel}，${issueTime.precision === "day" ? (issueTime.tz || "时区未记录") : "Asia/Shanghai"}，来源 ${issueTime.source || "未记录"}${detailItem.time_raw ? `，原始 ${detailItem.time_raw}` : ""}`
    : "";
  const javbusShareTitle = `JavBus shareDate 分享时间，不是种子发布时间${issueMeta ? `（${issueMeta}）` : ""}`;
  const torrentPublishedTitle = `可信种子原发布时间，不是作品发售、JavBus 分享或收录时间${issueMeta ? `（${issueMeta}）` : ""}`;
  const siteRank = siteRankOf(item, sourceView !== undefined ? sourceView : item.source_view === true);
  const titleZh = detailItem.title_zh ?? null;
  const titleSrc = detailItem.title_original ?? detailItem.title;
  const titleStatus = detailItem.translation_status ?? detailItem.title_zh_status ?? "";
  const sourceOpts = detailItem.source_options ?? [];
  const enabledSourceOpts = sourceOpts.filter((o) => o.enabled);
  const sourceScoped = Boolean((sourceId && sourceId > 0) || detailItem.source_view === true);
  const sourceFirstSeen = detailItem.source_first_seen_at ?? (sourceScoped ? detailItem.first_seen : undefined);
  const globalFirstSeen = detailItem.global_first_seen_at ?? (!sourceScoped ? detailItem.first_seen : undefined);
  // 多个启用来源时必须由用户明确选择；只有唯一启用来源时才自动选中。
  const selectedSource =
    enabledSourceOpts.find((o) => o.source_id === sourceChoice) ??
    (enabledSourceOpts.length === 1 ? enabledSourceOpts[0] : undefined);

  useEffect(() => {
    setSourceChoice((prev) => {
      if (prev && enabledSourceOpts.some((o) => o.source_id === prev)) return prev;
      return enabledSourceOpts.length === 1 ? enabledSourceOpts[0].source_id : null;
    });
    // 只在切换条目/详情来源列表变化时重选；探测结果不重置用户选择。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeDetail?.infohash, item.infohash, sourceOpts.length, enabledSourceOpts.length]);

  const translateKey = `${contextKey}|${selectedSource?.source_id ?? "none"}`;
  const selectedSourceIdRef = useRef<number | undefined>(selectedSource?.source_id);
  selectedSourceIdRef.current = selectedSource?.source_id;
  const translating = translatingState.key === translateKey && translatingState.busy;

  useEffect(() => {
    translateSeq.current += 1;
    setTranslatingState({ key: "", busy: false });
  }, [translateKey]);

  const translateTitle = async () => {
    const key = contextKeyRef.current;
    const sourceId = selectedSource?.source_id;
    const requestKey = `${key}|${sourceId ?? "none"}`;
    const seq = ++translateSeq.current;
    setTranslatingState({ key: requestKey, busy: true });
    try {
      const out = await api.translateOne(item.infohash, sourceId);
      if (
        contextKeyRef.current !== key
        || selectedSourceIdRef.current !== sourceId
        || seq !== translateSeq.current
      ) return;
      const first = (out.items ?? []).find((row) => row.title_zh) || (out.items ?? [])[0];
      if (out.ok && first?.title_zh) {
        setDetail((prev) => (prev ? { ...prev, title_zh: first.title_zh, title_zh_status: first.status || "ok" } : prev));
        toast("ok", "标题已按当前来源翻译");
      } else if (out.ok && out.not_needed_count) {
        toast("ok", "这条标题无需翻译");
      } else {
        toast("err", out.error ?? "标题暂未翻译成功，已保留原文");
      }
    } catch (err) {
      if (
        contextKeyRef.current !== key
        || selectedSourceIdRef.current !== sourceId
        || seq !== translateSeq.current
      ) return;
      toast("err", (err as Error).message);
    } finally {
      if (
        contextKeyRef.current === key
        && selectedSourceIdRef.current === sourceId
        && seq === translateSeq.current
      ) {
        setTranslatingState({ key: requestKey, busy: false });
      }
    }
  };

  // 点开即算「已浏览」，下次可以按这个隐藏
  useEffect(() => {
    api
      .markViewed(item.infohash)
      .then(() => viewedCb.current?.(item.infohash))
      .catch(() => undefined);
  }, [item.infohash]);

  useEffect(() => {
    let alive = true;
    const requestId = ++detailReq.current;
    galleryActionSeq.current += 1;
    setDetail(null);
    setDetailContext("");
    setImages([]);
    setGalleryStatus("idle");
    setGalleryTries(0);
    setZoom(null);
    setError("");
    setSourceChoice(null);
    setLoading(true);
    const request = scopedSourceId
      ? api.torrent(item.infohash, false, scopedSourceId)
      : api.torrent(item.infohash);
    request
      .then((data) => {
        if (!alive || requestId !== detailReq.current) return;
        setDetail(data);
        setDetailContext(contextKey);
        setImages(data.images ?? []);
        setGalleryStatus(data.gallery_status ?? "idle");
      })
      .catch((err: Error) => {
        if (alive && requestId === detailReq.current) setError(err.message);
      })
      .finally(() => {
        if (alive && requestId === detailReq.current) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [item.infohash, sourceId, scopedSourceId, contextKey]);

  // 详情到齐后把图集入队；worker 抓完靠下面的轮询拿结果。
  // 只给实际发过请求的来源去重；切回时原有图集可能因本源样片变化而失效。
  useEffect(() => {
    if (!activeDetail || galleryKicked.current.has(contextKey)) return;
    if ((activeDetail.images?.length ?? 0) > 0) return;
    galleryKicked.current.add(contextKey);
    const request = scopedSourceId
      ? api.buildGallery(item.infohash, false, scopedSourceId)
      : api.buildGallery(item.infohash);
    request.catch(() => undefined);
  }, [activeDetail, contextKey, item.infohash, scopedSourceId]);

  useEffect(() => {
    if (detailContext !== contextKey) return;
    if (!["idle", "pending"].includes(galleryStatus)) return;
    if (galleryStatus === "idle" && images.length > 0) return;
    if (galleryTries >= 24) return;
    let alive = true;
    const requestId = detailReq.current;
    const timer = window.setTimeout(() => {
      const request = scopedSourceId
        ? api.torrent(item.infohash, false, scopedSourceId)
        : api.torrent(item.infohash);
      request
        .then((data) => {
          if (!alive || requestId !== detailReq.current) return;
          setImages(data.images ?? []);
          setGalleryStatus(data.gallery_status ?? "idle");
          setGalleryTries((n) => n + 1);
        })
        .catch(() => {
          if (alive && requestId === detailReq.current) setGalleryTries((n) => n + 1);
        });
    }, 2500);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [galleryStatus, galleryTries, images.length, item.infohash, sourceId, detailContext, contextKey, scopedSourceId]);

  const rebuild = useCallback(async () => {
    const seq = ++galleryActionSeq.current;
    const key = contextKey;
    galleryKicked.current.add(key);
    setGalleryTries(0);
    setGalleryStatus("pending");
    try {
      if (scopedSourceId) await api.buildGallery(item.infohash, true, scopedSourceId);
      else await api.buildGallery(item.infohash, true);
    } catch {
      if (seq === galleryActionSeq.current && contextKeyRef.current === key) {
        setGalleryStatus("error");
      }
    }
  }, [item.infohash, scopedSourceId, contextKey]);

  // 弹窗里左右键切换上一条/下一条（灯箱打开时由上面那段接管）
  useEffect(() => {
    if (zoom !== null || total <= 1) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "ArrowRight" && onNext) onNext();
      else if (event.key === "ArrowLeft" && onPrev) onPrev();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [zoom, total, onPrev, onNext]);

  // 灯箱打开时拦掉 Esc，避免连弹窗一起关掉
  // 翻上/下一条后把内容滚回顶部：导航条位置不变，用户不用去找
  useEffect(() => {
    const body = document.querySelector<HTMLElement>(".modal-fixed .modal-body");
    if (body) body.scrollTop = 0;
  }, [item.infohash]);

  // 手机上左右滑动翻上一条/下一条（灯箱打开时交给灯箱处理）
  useEffect(() => {
    if (zoom !== null || total <= 1) return;
    let startX = 0;
    let startY = 0;
    let startAt = 0;
    const onStart = (event: TouchEvent) => {
      if (event.touches.length !== 1) return;
      startX = event.touches[0].clientX;
      startY = event.touches[0].clientY;
      startAt = Date.now();
    };
    const onEnd = (event: TouchEvent) => {
      if (!event.changedTouches.length) return;
      if (Date.now() - startAt > 700) return; // 慢慢拖动是在滚页面，不算滑动
      const dx = event.changedTouches[0].clientX - startX;
      const dy = event.changedTouches[0].clientY - startY;
      if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.6) return;
      if (dx < 0) onNext?.();
      else onPrev?.();
    };
    document.addEventListener("touchstart", onStart, { passive: true });
    document.addEventListener("touchend", onEnd, { passive: true });
    return () => {
      document.removeEventListener("touchstart", onStart);
      document.removeEventListener("touchend", onEnd);
    };
  }, [zoom, total, onPrev, onNext]);

  useEffect(() => {
    if (zoom === null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setZoom(null);
      } else if (event.key === "ArrowRight") {
        setZoom((i) => (i === null ? i : (i + 1) % visibleImages.length));
      } else if (event.key === "ArrowLeft") {
        setZoom((i) => (i === null ? i : (i - 1 + visibleImages.length) % visibleImages.length));
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [zoom, visibleImages.length]);

  const magnet = activeDetail?.magnet ?? null;

  const copy = async () => {
    if (!magnet) return;
    try {
      await navigator.clipboard.writeText(magnet);
      toast("ok", "磁力链接已复制");
    } catch {
      toast("err", "复制失败，请手动选择");
    }
  };

  const reconcileDownload = async () => {
    if (reconcileState.busy) return;
    const key = contextKey;
    const seq = ++reconcileSeq.current;
    setReconcileState({ context: key, busy: true, text: "" });
    try {
      const result = await api.reconcileDownloads();
      if (contextKeyRef.current !== key || seq !== reconcileSeq.current) return;
      const count = typeof result?.in_qbit === "number" ? `qB 当前 ${result.in_qbit} 个任务` : "已读取 qB 任务列表";
      const text = result?.ok
        ? `已完成下载对账：${count}。未见目标仍不代表从未提交，当前仍保持未确认保护，不会自动解锁重复发送。`
        : `下载对账失败：${result?.error || "暂时无法读取 qBittorrent"}。当前仍保持未确认保护。`;
      setReconcileState({ context: key, busy: false, text });
    } catch (err) {
      if (contextKeyRef.current !== key || seq !== reconcileSeq.current) return;
      setReconcileState({
        context: key,
        busy: false,
        text: `下载对账失败：${(err as Error)?.message || "请求失败"}。当前仍保持未确认保护。`,
      });
    }
  };

  const actions = (
    <div className="detail-actions">
      {outcome ? (
        <p className={`send-outcome outcome-${outcome.kind}`} role="status" aria-live="polite">
          {outcome.kind === "sent" ? "已发送：" : outcome.kind === "already_present" ? "已在 qBittorrent：" : outcome.kind === "blocked" ? "未发送：" : outcome.kind === "confirmed_not_sent" ? "确认未发送：" : "结果未确认："}
          {outcome.message || (outcome.kind === "sent" ? "已提交到 qBittorrent" : "请检查任务列表后再决定是否重试")}
        </p>
      ) : null}
      {outcome?.kind === "uncertain" ? (
        <div className="detail-uncertain" role="status">
          {outcome.requestId ? <span>请求编号：<code>{outcome.requestId}</code></span> : null}
          {outcome.requestId && onGoSendHistory ? (
            <button type="button" className="ghost-btn small" onClick={() => onGoSendHistory(outcome.requestId)}>
              到发送历史核对
            </button>
          ) : null}
          {(!outcome.requestId || outcome.reconciliationRequired || outcome.historyAvailable === false) ? (
            <>
              <button
                type="button"
                className="ghost-btn small"
                onClick={() => void reconcileDownload()}
                disabled={reconcileState.busy}
              >
                {reconcileState.busy ? "下载对账中…" : "执行下载对账核对"}
              </button>
              <span className="muted small">使用既有下载对账（固定内置）只读核对 qB；不执行响应体路径。</span>
            </>
          ) : null}
          {outcome.persistenceState === "insufficient" || outcome.persisted === false ? (
            <span className="deferred-reason" role="alert">
              未确认结果未持久化：本地记录写入不完整，服务重启后不会保留本机防重保护；当前页面仍禁用重复发送，请立即在 qBittorrent 核对并通过下载对账确认。
            </span>
          ) : outcome.persistenceState === "download_log_fallback" ? (
            <span className="deferred-reason">
              发送历史未写入（不可按编号查询）；下载日志回退已保存未确认记录。请使用既有下载对账核对 qBittorrent 任务列表；当前保持未确认，不会解锁发送。
            </span>
          ) : (!outcome.requestId || outcome.reconciliationRequired || outcome.historyAvailable === false) ? (
            <span className="muted small">
              当前未确认记录没有可用发送历史编号；请使用既有下载对账核对 qB；未见目标不等于未发送，未确认前不要重复提交。
            </span>
          ) : (
            <span className="muted small">
              请到发送历史使用只读「核对 qB」确认；未见目标不等于未发送，未确认前不要重复提交。
            </span>
          )}
          {outcome.persistenceWarning && (outcome.persistenceState === "insufficient" || outcome.persistenceState === "download_log_fallback") ? (
            <span className="muted small">{outcome.persistenceWarning}</span>
          ) : null}
          {reconcileState.context === contextKey && reconcileState.text ? (
            <span className="muted small" role="status">{reconcileState.text}</span>
          ) : null}
        </div>
      ) : null}
      {outcome?.kind === "confirmed_not_sent" && outcome.retryDisabled ? (
        <div className="detail-uncertain" role="status">
          <button
            type="button"
            className="ghost-btn small"
            onClick={() => void reconcileDownload()}
            disabled={reconcileState.busy}
          >
            {reconcileState.busy ? "下载对账中…" : "执行下载对账核对"}
          </button>
          <span className="muted small">
            存在未确认的历史发送记录；请先在 qBittorrent 或既有下载对账核对。未见目标不等于可安全重发，当前不会重新提交。
          </span>
          {reconcileState.context === contextKey && reconcileState.text ? (
            <span className="muted small" role="status">{reconcileState.text}</span>
          ) : null}
        </div>
      ) : null}

            {sourceOpts.length ? (
              <div className="detail-source">
                <label className="muted small">
                  发送来源{" "}
                  <select
                    value={selectedSource?.source_id ?? ""}
                    onChange={(e) => setSourceChoice(Number(e.target.value))}
                    disabled={enabledSourceOpts.length <= 1}
                    aria-label="发送来源"
                  >
                    {!selectedSource ? <option value="">请选择来源（{enabledSourceOpts.length} 个可用）</option> : null}
                    {sourceOpts.map((opt) => (
                      <option key={opt.source_id} value={opt.source_id} disabled={!opt.enabled}>
                        {opt.name}（#{opt.source_id}）{opt.enabled ? "" : " · 已禁用"}
                      </option>
                    ))}
                  </select>
                </label>
                {selectedSource ? (
                  <span className="muted small">证据版本 {selectedSource.evidence_rev || "—"}</span>
                ) : (
                  <span className="deferred-reason">此 hash 有多个启用来源，请先选择一个来源再发送。</span>
                )}
              </div>
            ) : (
              <div className="deferred-reason">没有可用来源关系，不能发送到 qB；可继续查看详情。</div>
            )}
            <div className="detail-action-row">
            <button className="ghost-btn wide detail-copy-btn" onClick={copy} disabled={!magnet}>
              复制磁力链接
            </button>
            <button
              className={`primary-btn wide detail-send-btn${item.downloaded ? " is-done" : ""}${outcome?.kind === "uncertain" ? " is-uncertain" : ""}`}
              disabled={busy || !selectedSource || !selectedSource.enabled || outcome?.kind === "uncertain" || Boolean(outcome?.retryDisabled)}
              title={outcome?.kind === "uncertain" ? "结果未确认，请先到发送历史只读核对，勿重复提交" : outcome?.retryDisabled ? "存在未确认的历史发送记录，请先核对，勿直接重发" : !selectedSource ? "请先选择启用来源" : undefined}
              onClick={async () => {
                if (!selectedSource || busy || outcome?.kind === "uncertain" || outcome?.retryDisabled) return;
                const seq = ++sendSeq.current;
                const infohash = item.infohash;
                const context = contextKey;
                reconcileSeq.current += 1;
                setReconcileState({ context, busy: false, text: "" });
                setOutcome(null);
                try {
                  const out = await Promise.resolve(onDownload(item, {
                    source_id: selectedSource.source_id,
                    evidence_rev: selectedSource.evidence_rev,
                  }));
                  if (seq !== sendSeq.current || item.infohash !== infohash || contextKeyRef.current !== context) return;
                  let next: SendOutcome;
                  if (typeof out === "boolean") {
                    next = { kind: out ? "sent" : "confirmed_not_sent" };
                  } else if (out && typeof out === "object" && "kind" in out) {
                    next = out;
                  } else {
                    next = { kind: "uncertain", message: "发送结果未确认，请先检查 qBittorrent 任务列表。" };
                  }
                  setOutcome(next);
                  if (next.kind === "sent" || next.kind === "already_present") setSent(true);
                } catch (err) {
                  if (seq !== sendSeq.current || item.infohash !== infohash || contextKeyRef.current !== context) return;
                  const error = err as { body?: unknown };
                  const body = error && typeof error.body === "object" && error.body
                    ? error.body as { infohash?: unknown }
                    : null;
                  const responseHash = body && typeof body.infohash === "string" ? body.infohash.toLowerCase() : "";
                  if (responseHash && responseHash !== infohash.toLowerCase()) return;
                  setOutcome(sendOutcomeFromError(err));
                }
              }}
            >
              {busy
                ? "添加中…（等待结果）"
                : outcome?.kind === "sent" || outcome?.kind === "already_present" || sent
                  ? "✓ 已发送到 qBittorrent"
                  : outcome?.kind === "blocked"
                    ? "未发送 · 查看原因后重试"
                    : outcome?.kind === "confirmed_not_sent"
                      ? outcome.retryDisabled
                        ? "确认未发送 · 先核对未确认记录"
                        : "确认未发送 · 重试"
                      : outcome?.kind === "uncertain"
                        ? "结果未确认 · 先检查 qB 再发"
                        : item.download_status === "completed"
                          ? "✓ 已下载（点一下再发一次）"
                          : item.download_status === "removed"
                            ? "再次发送到 qBittorrent"
                            : item.downloaded
                              ? "✓ 已在 qBittorrent 里"
                              : item.code_downloaded
                                ? "仍要发送（同番号已下过）"
                                : "发送到 qBittorrent"}
            </button>
            </div>

      <p className="muted small detail-hash">精确 infohash：<code>{item.infohash}</code></p>
    </div>
  );

  return (
    <Modal
      title={titleZh || titleSrc}
      subtitle={titleZh ? titleSrc : detailItem.category_name ?? ""}
      onClose={onClose}
      wide
      fixed
      footer={actions}
    >
      <div className="detail">
        {total > 1 ? (
          <div className="detail-nav">
            <button className="ghost-btn small" onClick={onPrev} disabled={!onPrev}>
              ‹ 上一条
            </button>
            <span className="detail-nav-count">{index + 1} / {total}</span>
            <button className="ghost-btn small" onClick={onNext} disabled={!onNext}>
              下一条 ›
            </button>
          </div>
        ) : null}
        <div className="detail-cover">
          {item.cover ? (
            <div className="detail-cover-box" onClick={() => setShowCover((v) => !v)}>
              <img
                src={asset(item.cover)}
                alt=""
                className={blur && !showCover ? "blurred" : ""}
              />
              {blur ? (
                <span className="reveal reveal-static">{showCover ? "隐藏" : "点击显示"}</span>
              ) : null}
            </div>
          ) : (
            <div className="cover-empty big">
              {item.cover_status === "pending" ? "封面抓取中…" : "无封面"}
            </div>
          )}

          {item.code_downloaded && !item.downloaded ? (
            <p className="sibling-hint">
              ⚠ 同番号 {item.code || ""} 的其它版本已经下载过，确认需要再下一份？
            </p>
          ) : null}

          <div className="detail-links">
            <a href={detailItem.view_url} target="_blank" rel="noreferrer">
              打开原页面 ↗
            </a>
            <button className="link-btn" disabled={translating} onClick={() => void translateTitle()}>
              {translating ? "翻译中…" : titleZh ? "重新翻译标题" : "翻译标题"}
            </button>
            {titleStatus ? (
              <span className={`translation-badge status-${titleStatus}`}>
                {titleStatus === "not_needed" ? "无需翻译" : titleStatus === "pending" ? "待翻译" : titleStatus === "failed" ? "翻译失败" : titleStatus === "giveup" ? "已放弃翻译" : titleStatus === "stale" ? "翻译已过期" : "已翻译"}
              </span>
            ) : null}
          </div>
        </div>

        <div className="detail-main">
          <dl className="stats">
            <div>
              <dt>大小</dt>
              <dd>{bytes(detailItem.size_bytes)}</dd>
            </div>
            <div>
              <dt>做种</dt>
              <dd className="up">{detailItem.seeders_known === false ? "未知" : detailItem.seeders}</dd>
            </div>
            <div>
              <dt>下载</dt>
              <dd className="down">{detailItem.seeders_known === false ? "未知" : detailItem.leechers}</dd>
            </div>
            <div>
              <dt>完成</dt>
              <dd>{detailItem.seeders_known === false ? "未知" : detailItem.completed}</dd>
            </div>
            <div>
              <dt>评分</dt>
              <dd title="JavDB 观众评分（0–5），不是本站的打分">
                {rating ? (
                  <>
                    <b className="rating-score">★ {rating.toFixed(2)}</b>
                    <span className="rating-votes">{votes ? `${votes} 人` : ""}</span>
                    <span className="rating-attempt">
                      {ratingAttemptText(item)}
                    </span>
                  </>
                ) : item.code_key ? (
                  <>
                    <span className="rating-attempt">{ratingAttemptText(item)}</span>
                    <button className="link-btn" disabled={taking} onClick={takeRating}>
                      {taking ? "取分中…" : "现在取分"}
                    </button>
                  </>
                ) : (
                  "—"
                )}
              </dd>
            </div>
            {workRelease ? (
              <div>
                <dt>作品发售</dt>
                <dd title="作品发售日（日期精度）；不是种子发布时间、JavBus 分享时间或本库收录时间">
                  {workRelease.date}
                </dd>
              </div>
            ) : null}
            {issueTime.conflict ? (
              <div>
                <dt>{issueTime.expectedKind === "javbus_share" ? "JavBus 分享" : "种子发布"}</dt>
                <dd title="来源时间证据冲突，按未确认处理；不使用作品发售或首次发现代理冒充">
                  时间证据冲突，未确认
                </dd>
              </div>
            ) : issueTime.kind === "javbus_share" ? (
              <div>
                <dt>JavBus 分享</dt>
                <dd title={javbusShareTitle}>
                  {issueTime.timestamp ? issueTime.display : "未确认"}
                </dd>
              </div>
            ) : issueTime.kind === "torrent_published" ? (
              <div>
                <dt>种子发布</dt>
                <dd title={torrentPublishedTitle}>{issueTime.display}</dd>
              </div>
            ) : (
              <div>
                <dt>发布时间</dt>
                <dd title="未记录可信种子发布时间；不使用作品发售或首次发现代理冒充">
                  发布时间未确认
                </dd>
              </div>
            )}
            {sourceScoped ? (
              <>
                <div>
                  <dt>本源首次发现</dt>
                  <dd title="本源首次发现：本来源第一次见到该 hash 的时间；不是作品发售、JavBus 分享或种子发布时间">
                    {sourceFirstSeen ? dateTime(sourceFirstSeen) : "未记录"}
                  </dd>
                </div>
                <div>
                  <dt>全库首次发现</dt>
                  <dd title="全库首次发现：全库第一次收录该 hash 的时间，可能早于本源首次发现">
                    {globalFirstSeen ? dateTime(globalFirstSeen) : "未记录"}
                  </dd>
                </div>
              </>
            ) : globalFirstSeen ? (
              <div>
                <dt>全库首次发现</dt>
                <dd title="全库首次发现：全库第一次收录该 hash 的时间；不是作品发售、JavBus 分享或种子发布时间；列表 date 排序在有效来源时间缺失或冲突时回退到它">
                  {dateTime(globalFirstSeen)}
                </dd>
              </div>
            ) : null}
            {siteRank ? (
              <div>
                <dt>站点位次</dt>
                <dd title={siteRank.title}>
                  第 {siteRank.rankNumber} 位 · {siteRank.label} · 位次采样时间 {dateTime(siteRank.rankAt)}
                </dd>
              </div>
            ) : null}
            <div>
              <dt>发布者</dt>
              <dd>{activeDetail?.submitter ?? "—"}</dd>
            </div>
            <div>
              <dt>分类</dt>
              <dd title={detailItem.category_id ?? ""}>{detailItem.category_name ?? "—"}</dd>
            </div>
            {detailItem.maker ? (
              <div>
                <dt>片商</dt>
                <dd title="JavDB 详情页的「賣片商」">{detailItem.maker}</dd>
              </div>
            ) : null}
          </dl>

          {work ? (
            <section className="detail-work" aria-label="作品资料">
              <h4>
                作品资料
                <span className="muted small"> · 来源规范化元数据；不是版本，也不扩大发送范围</span>
              </h4>
              <dl className="detail-meta">
                <div>
                  <dt>作品</dt>
                  <dd>
                    {work.work_id}
                    <span className="muted small"> · {work.metadata_status || "元数据状态未知"}</span>
                  </dd>
                </div>
                <div>
                  <dt>发售日</dt>
                  <dd>
                    {work.release_date || "未记录"}
                    {work.release_precision && work.release_precision !== "unknown"
                      ? ` · ${work.release_precision === "day" ? "日期精度" : work.release_precision}`
                      : ""}
                  </dd>
                </div>
                <div>
                  <dt>时长</dt>
                  <dd>{work.duration_min != null ? `${work.duration_min} 分钟` : "未记录"}</dd>
                </div>
                <div>
                  <dt>封面证据</dt>
                  <dd>
                    {work.cover_width && work.cover_height
                      ? `${work.cover_width}×${work.cover_height}`
                      : "尺寸未知"}
                    <span className="muted small"> · {work.cover_status === "reference_only" ? "仅保存不透明引用，不展示第三方图片" : work.cover_status || "状态未知"}</span>
                  </dd>
                </div>
              </dl>
              {work.properties.length ? (
                <div className="tag-list work-props">
                  {work.properties.map((prop) => (
                    <button
                      key={`${prop.role}:${prop.property_id || prop.name}`}
                      type="button"
                      className={`tag-chip${prop.property_id ? "" : " legacy"}`}
                      disabled={!prop.property_id || !onWorkPropClick}
                      title={prop.property_id
                        ? `只看同一来源中「${prop.name}」的作品（稳定 ID ${prop.property_id}）`
                        : "旧字符串属性没有稳定 ID，不提供筛选"}
                      onClick={() => prop.property_id && onWorkPropClick?.(prop.role, prop.property_id)}
                    >
                      {({ director: "导演", producer: "制作", publisher: "发行", series: "系列", genre: "类型", star: "演员" } as Record<string, string>)[prop.role] ?? prop.role}
                      ：{prop.name}
                    </button>
                  ))}
                </div>
              ) : (
                <p className="muted small">尚无已确认的稳定属性；不根据旧字符串猜测。</p>
              )}
              {work.tags.length ? (
                <p className="muted small">列表标签：{work.tags.join("、")}</p>
              ) : null}
              {work.similar?.length ? (
                <p className="muted small">有限关联：{work.similar.join("、")}（只列同一来源已存在的作品，不自动抓取）</p>
              ) : null}
            </section>
          ) : null}

          {detailItem.tags?.length ? (
            <section className="detail-tags">
              <h4>
                标签<span className="muted small"> · {detailItem.tags.length} 个，点一下按它筛</span>
              </h4>
              <div className="tag-list">
                {detailItem.tags.map((tag) => (
                  <button
                    key={tag}
                    className="tag-chip"
                    onClick={() => onTagClick?.(tag)}
                    title={`只看带「${tag}」的番号`}
                  >
                    {tag}
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          <div className="hash-row">
            <span className="hash-label">infohash</span>
            <code>{item.infohash}</code>
            <button
              className="icon-btn small"
              title="复制 infohash"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(item.infohash);
                  toast("ok", "infohash 已复制");
                } catch {
                  toast("err", "复制失败");
                }
              }}
            >
              ⧉
            </button>
          </div>

          {loading ? <Spinner label="读取详情…" /> : null}
          {error ? <p className="error">{error}</p> : null}

          {activeDetail?.files?.length ? (
            <section>
              <h4>文件列表 · {activeDetail.files.length}</h4>
              <ul className="file-list">
                {activeDetail.files.map((file, index) => (
                  <li key={`${file.name}-${index}`}>
                    <span className="file-name">{file.name}</span>
                    <span className="muted small">{file.size}</span>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          <section>
            <h4>
              图集
              {visibleImages.length ? <span className="muted small"> · {visibleImages.length} 张</span> : null}
              <button className="link-btn" onClick={rebuild} disabled={!galleryContextReady || visibleGalleryStatus === "pending"}>
                {visibleGalleryStatus === "pending" ? "抓取中…" : "重新抓取"}
              </button>
            </h4>
            {visibleImages.length ? (
              <div className="gallery">
                {visibleImages.map((img, index) => (
                  <button
                    key={img.path}
                    className="gallery-item"
                    onClick={() => setZoom(index)}
                    title={`查看第 ${index + 1} 张`}
                  >
                    <img src={asset(img.path)} alt="" loading="lazy" />
                  </button>
                ))}
              </div>
            ) : activeDetail?.samples?.length ? (
              <>
                <div className="gallery">
                  {activeDetail.samples.map((src) => (
                    <a
                      key={src}
                      className="gallery-item"
                      href={src}
                      target="_blank"
                      rel="noreferrer"
                      title="查看原图"
                    >
                      <img src={src} alt="" loading="lazy" referrerPolicy="no-referrer" />
                    </a>
                  ))}
                </div>
                <p className="muted small gallery-empty">剧照来自 JavDB，正在转存到本地…</p>
              </>
            ) : (
              <p className="muted small gallery-empty">
                {visibleGalleryTries >= 24 && (visibleGalleryStatus === "pending" || visibleGalleryStatus === "idle")
                  ? "抓取超时了，可点「重新抓取」再试一次"
                  : visibleGalleryStatus === "pending" || visibleGalleryStatus === "idle"
                    ? "正在从描述里抓图…（每张图都要先解一次看图页，稍等几秒）"
                    : visibleGalleryStatus === "disabled"
                    ? "图集已在设置里关闭"
                    : visibleGalleryStatus === "empty"
                      ? "这个种子描述里没有图片"
                      : visibleGalleryStatus === "error"
                        ? "抓取失败，可点「重新抓取」"
                        : "暂无图片"}
              </p>
            )}
          </section>

          {activeDetail?.desc_text ? (
            <section>
              <h4>简介</h4>
              <pre className="desc">{activeDetail.desc_text}</pre>
            </section>
          ) : null}
        </div>
      </div>

      {zoom !== null && visibleImages[zoom] ? (
        <div className="lightbox" onMouseDown={() => setZoom(null)}>
          <img
            src={asset(visibleImages[zoom].path)}
            alt=""
            onMouseDown={(event) => event.stopPropagation()}
          />
          <button className="lightbox-close" onClick={() => setZoom(null)} aria-label="关闭">
            ✕
          </button>
          {visibleImages.length > 1 ? (
            <>
              <button
                className="lightbox-nav prev"
                onClick={(event) => {
                  event.stopPropagation();
                  setZoom((i) => (i === null ? i : (i - 1 + visibleImages.length) % visibleImages.length));
                }}
                aria-label="上一张"
              >
                ‹
              </button>
              <button
                className="lightbox-nav next"
                onClick={(event) => {
                  event.stopPropagation();
                  setZoom((i) => (i === null ? i : (i + 1) % visibleImages.length));
                }}
                aria-label="下一张"
              >
                ›
              </button>
              <span className="lightbox-count">
                {zoom + 1} / {visibleImages.length}
              </span>
            </>
          ) : null}
        </div>
      ) : null}
    </Modal>
  );
}

function ratingAttemptText(item: Torrent): string {
  const parts: string[] = [];
  const state = item.rating_state || "";
  if (state === "rate_limited") parts.push("刷新被限流，稍后自动重试");
  else if (state === "login") parts.push("刷新需要站点登录，旧分保留");
  else if (state === "error") parts.push("最近刷新失败，旧分保留");
  else if (state === "unfetched") parts.push("尚未取分");
  else if (state === "none") parts.push("站点暂无评分");
  if (item.rating_at) parts.push(`有效分时间 ${dateTime(item.rating_at)}`);
  if (item.rating_attempted_at) parts.push(`最近尝试 ${dateTime(item.rating_attempted_at)}`);
  if (item.rating_retry_after) parts.push(`等待至 ${dateTime(item.rating_retry_after)}`);
  if (item.rating_error) parts.push(item.rating_error);
  return parts.join(" · ");
}
