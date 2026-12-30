// 数据与维护工作台：只读聚合数据目录用量、备份、完整性、翻译覆盖与候补状态。
// 所有数值来自后端有界缓存；不展示主机路径、文件名、密钥或 URL。
import { useEffect, useRef, useState } from "react";
import { api, appPath } from "../../api";
import { bytes, dateTime } from "../../format";
import type { MaintenanceOverview } from "../../types";

const INTEGRITY_LABELS: Record<string, string> = {
  ok: "已验证通过",
  failed: "验证失败",
  error: "验证失败",
  unknown: "未验证",
};

export function DataMaintenancePanel({ onOpenTranslation }: { onOpenTranslation?: () => void }) {
  const [data, setData] = useState<MaintenanceOverview | null>(null);
  const [error, setError] = useState("");
  const [lastGoodAt, setLastGoodAt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const aliveRef = useRef(true);
  const requestSeq = useRef(0);
  const manualPending = useRef(0);

  const load = async (manual = false) => {
    const seq = ++requestSeq.current;
    if (manual) {
      manualPending.current += 1;
      setBusy(true);
    }
    try {
      const next = await api.maintenanceOverview(manual);
      if (!aliveRef.current || seq !== requestSeq.current) return;
      setData(next);
      setLastGoodAt(next.generated_at * 1000);
      setError("");
      if (manual) {
        setNotice(next.cache.refresh_blocked
          ? `缓存仍在 ${Math.round(next.cache.ttl_remaining_sec)} 秒有效期内，未重新扫描；调度与状态字段已实时重算。`
          : "已刷新只读总览（未执行任何清理或写入）。");
      }
    } catch (err) {
      if (!aliveRef.current || seq !== requestSeq.current) return;
      setError((err as Error).message || "读取数据与维护总览失败");
    } finally {
      if (manual) {
        manualPending.current = Math.max(0, manualPending.current - 1);
        if (aliveRef.current && manualPending.current === 0) setBusy(false);
      }
    }
  };

  useEffect(() => {
    aliveRef.current = true;
    void load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible" && manualPending.current === 0) void load();
    }, 30_000);
    return () => {
      aliveRef.current = false;
      window.clearInterval(timer);
    };
  }, []);

  const usage = data?.usage;
  const backups = data?.backups;
  const integrity = data?.integrity;
  const translation = data?.translation;
  const deferred = data?.deferred;
  const categories = (usage?.categories ?? []).filter((c) => c.bytes > 0 || c.files > 0);

  return (
    <section className="panel data-maintenance" aria-label="数据与维护工作台">
      <header className="panel-head">
        <div>
          <p className="muted small">
            只读总览：数据目录分类用量、最近备份、完整性验证、翻译覆盖与待确认候补。
            不跟随符号链接、不跨挂载点，不显示主机路径或文件名。
          </p>
        </div>
        <button className="ghost-btn" onClick={() => void load(true)} disabled={busy}>
          {busy ? "读取中…" : "刷新总览"}
        </button>
      </header>

      {notice ? (
        <div className="dm-notice" role="status">
          <span>{notice}</span>
          <button className="ghost-btn" onClick={() => setNotice(null)}>知道了</button>
        </div>
      ) : null}
      {error ? (
        <div className="dm-error" role="alert">
          读取总览失败：{error}
          {data ? `；当前显示 ${dateTime(Math.floor(lastGoodAt / 1000))} 的上次成功数据` : ""}
        </div>
      ) : null}

      {!data && !error ? <p className="muted small">正在读取数据与维护总览…</p> : null}

      {data ? (
        <>
          <div className="dm-grid">
            <article className="dm-card">
              <h3>数据目录用量</h3>
              {usage?.available ? (
                <>
                  <p className="dm-total">
                    <strong>{bytes(usage.total_bytes)}</strong>
                    <span className="muted small">{usage.total_files} 个文件</span>
                  </p>
                  <ul className="dm-list">
                    {categories.map((cat) => (
                      <li key={cat.key}>
                        <span>{cat.label}</span>
                        <span className="muted small">{cat.files} 个文件</span>
                        <strong>{bytes(cat.bytes)}</strong>
                      </li>
                    ))}
                    {categories.length === 0 ? <li className="muted small">尚无数据文件</li> : null}
                  </ul>
                  {!usage.complete || usage.truncated || usage.skipped_links > 0 || usage.skipped_mounts > 0 ? (
                    <p className="muted small">
                      {usage.truncated ? "扫描达到条目或深度上限，统计可能不完整。" : "部分目录不可读。"}
                      {usage.skipped_links > 0 ? ` 跳过 ${usage.skipped_links} 个符号链接。` : ""}
                      {usage.skipped_mounts > 0 ? ` 跳过 ${usage.skipped_mounts} 个跨挂载点目录。` : ""}
                    </p>
                  ) : null}
                  <p className="muted small">{usage.note}</p>
                </>
              ) : (
                <p className="muted small">数据目录当前不可读；未显示数字，也不编造 0。</p>
              )}
            </article>

            <article className="dm-card">
              <h3>备份与恢复点</h3>
              {backups?.available ? (
                <>
                  <p className="dm-total">
                    <strong>{backups.count} 份备份</strong>
                    <span className="muted small">合计 {bytes(backups.total_bytes)}</span>
                  </p>
                  {backups.latest ? (
                    <dl className="dm-kv">
                      <div><dt>最近备份</dt><dd>{dateTime(backups.latest.at)}</dd></div>
                      <div><dt>体积</dt><dd>{bytes(backups.latest.bytes)}</dd></div>
                      <div><dt>含媒体</dt><dd>{backups.latest.media ? "是" : "否"}</dd></div>
                    </dl>
                  ) : (
                    <p className="muted small">尚无成功备份记录。</p>
                  )}
                  <p className="muted small">保留策略：最多 {backups.keep} 份，间隔 {backups.hours} 小时。</p>
                </>
              ) : (
                <p className="muted small">备份目录当前不可读。</p>
              )}
              <div className="dm-sub">
                <h4>恢复点</h4>
                <p className="muted small">
                  {data.restore_points.note}
                </p>
              </div>
            </article>

            <article className="dm-card">
              <h3>完整性验证</h3>
              <p className="dm-total">
                <span className={`dm-badge ${integrity?.status === "ok" ? "is-ok" : integrity?.status === "unknown" ? "" : "is-bad"}`}>
                  {INTEGRITY_LABELS[integrity?.status ?? "unknown"] ?? integrity?.status ?? "未验证"}
                </span>
              </p>
              {integrity?.checked_at ? (
                <dl className="dm-kv">
                  <div><dt>最近验证</dt><dd>{dateTime(integrity.checked_at)}</dd></div>
                  {integrity.source ? <div><dt>来源</dt><dd>{integrity.source === "manual" ? "手动验证" : integrity.source}</dd></div> : null}
                </dl>
              ) : null}
              <p className="muted small">{integrity?.note}</p>
            </article>

            <article className="dm-card">
              <h3>翻译覆盖</h3>
              {translation?.available ? (
                <>
                  <p className="dm-total">
                    <strong>{translation.coverage_pct.toFixed(1)}%</strong>
                    <span className="muted small">{translation.complete} / {translation.total} 条已翻译</span>
                  </p>
                  <dl className="dm-kv">
                    <div><dt>成功 / 无需翻译</dt><dd>{translation.ok} / {translation.not_needed}</dd></div>
                    <div><dt>剩余 / 待翻译</dt><dd>{translation.remaining} / {translation.pending}</dd></div>
                    <div><dt>过期 / 失败 / 放弃</dt><dd>{translation.stale} / {translation.failed} / {translation.giveup}</dd></div>
                    <div><dt>后台队列</dt><dd>{translation.worker_alive ? "运行中，排队 " + translation.queued : "未运行，排队 " + translation.queued}</dd></div>
                    <div><dt>供应商</dt><dd>{translation.provider_label ?? translation.provider ?? "未配置"} · {translation.provider_state ?? "未知"}</dd></div>
                    <div><dt>最近尝试</dt><dd>{translation.last_attempt_at ? dateTime(translation.last_attempt_at) : "尚无记录"}</dd></div>
                  </dl>
                  {translation.paused ? (
                    <p className="muted small">
                      翻译队列已暂停{translation.paused_until ? "至 " + dateTime(translation.paused_until) : ""}：{translation.pause_reason ?? "原因未记录"}。
                    </p>
                  ) : null}
                  <p className="muted small">统计截至 {dateTime(data.generated_at)}。</p>
                  {onOpenTranslation ? (
                    <button className="ghost-btn" onClick={onOpenTranslation}>打开翻译设置</button>
                  ) : null}
                </>
              ) : (
                <p className="muted small">翻译统计当前不可读。</p>
              )}
            </article>

            <article className="dm-card">
              <h3>待确认候补</h3>
              {deferred?.available ? (
                <>
                  <p className="dm-total">
                    <strong>{deferred.review_required}</strong>
                    <span className="muted small">条需要确认</span>
                  </p>
                  <dl className="dm-kv">
                    <div><dt>已授权等待</dt><dd>{deferred.authorized_waiting}</dd></div>
                    <div><dt>到期待复检</dt><dd>{deferred.due}</dd></div>
                    <div><dt>已发送 / 已过期 / 已取消</dt><dd>{deferred.sent} / {deferred.expired} / {deferred.cancelled}</dd></div>
                    <div><dt>后台轮询</dt><dd>{deferred.worker_alive ? "运行中" : "未运行"}</dd></div>
                  </dl>
                  <a className="ghost-btn" href={appPath("?tab=downloads")}>打开下载任务（Suk 待发送）</a>
                </>
              ) : (
                <p className="muted small">候补统计当前不可读。</p>
              )}
            </article>
          </div>
          <p className="muted small dm-foot">
            聚合于 {dateTime(data.generated_at)} · 缓存 {Math.round(data.cache.age_sec)} 秒 / TTL {Math.round(data.cache.ttl_sec)} 秒
            {" · "}只读，不触发清理或备份写入
          </p>
        </>
      ) : null}
    </section>
  );
}
