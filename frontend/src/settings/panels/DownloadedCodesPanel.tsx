// 已下载番号台账：真实分页、搜索、导出与解除；抓取跳过设置已弃用。
import { useCallback, useEffect, useState } from "react";
import { api, downloadCodesCsv } from "../../api";
import { clock, dateTime } from "../../format";
import type { DownloadedCodeList, IngestSkip } from "../../types";
import type { ToastFn } from "../types";

const PAGE_SIZE = 20;

export function DownloadedCodesPanel({
  toast,
}: {
  toast: ToastFn;
}) {
  const [list, setList] = useState<DownloadedCodeList | null>(null);
  const [skips, setSkips] = useState<IngestSkip[]>([]);
  const [query, setQuery] = useState("");
  const [draft, setDraft] = useState("");
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (q: string, p: number) => {
    try {
      setList(await api.downloadedCodes(q, p, PAGE_SIZE));
    } catch (err) {
      toast("err", (err as Error).message);
    }
  }, [toast]);

  useEffect(() => {
    void load("", 1);
    void api.downloadedSkips(10).then((r) => setSkips(r.items)).catch(() => undefined);
  }, [load]);

  const reconcile = async () => {
    setBusy(true);
    try {
      const result = await api.reconcileDownloads();
      if (!result.ok) {
        toast("err", result.error ?? "对账失败");
      } else {
        toast(
          "ok",
          `对完账：qBittorrent 里 ${result.in_qbit ?? 0} 个任务，恢复 ${result.restored ?? 0} 条，`
            + `补记移除 ${result.removed ?? 0} 条（台账跟着改了 ${result.restored_keys ?? 0} 个番号）`,
        );
      }
      await load(query, page);
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    try {
      await work();
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const add = () => run(async () => {
    const code = draft.trim();
    if (!code) return;
    const res = await api.addDownloadedCode(code);
    setDraft("");
    toast("ok", `已加入台账：${res.code}`);
    await load(query, page);
  });

  const unblock = (key: string, code: string) => {
    if (!window.confirm(`解除 ${code} 的台账拦截？` + "\n" + "历史下载记录和 qBittorrent 任务都不会被改动，解除后该番号会重新出现在种子库历史筛选中。")) return;
    void run(async () => {
      await api.removeDownloadedCode(key);
      toast("ok", `${code} 已解除（历史记录与 qB 任务未改动）`);
      await load(query, page);
    });
  };

  const unblockAll = () => {
    if (!window.confirm("解除全部番号的拦截？历史记录和 qBittorrent 任务不会被改动，此操作不能撤销。")) return;
    void run(async () => {
      const res = await api.unblockAllCodes();
      toast("ok", `已解除 ${res.unblocked} 个番号`);
      await load(query, page);
    });
  };

  const exportCsv = () => run(async () => {
    await downloadCodesCsv();
    toast("ok", "CSV 已导出");
  });

  const total = list?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const items = list?.items ?? [];

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>已下载番号</h2>
          <p className="muted small">
            记录下过的番号（如 SSIS-858）和精确 hash。它是历史筛选和同番号版本判断的依据，不再阻止新抓取入库；
            在种子库的「历史」筛选中可切换只看未下载、同番号新版本或当前 qB 中。
          </p>
        </div>
      </header>

      <div className="row-between">
        <div className="muted small">
          台账 {total} 条 · 当前拦截 {list?.blocked ?? 0} 个番号
        </div>
        <div className="row-btns">
          <button className="ghost-btn" onClick={() => void exportCsv()} disabled={busy}>导出 CSV</button>
          <button className="ghost-btn" onClick={unblockAll} disabled={busy || !list?.blocked}>全部解除</button>
          <button className="ghost-btn" onClick={() => void reconcile()} disabled={busy}>对账下载日志</button>
        </div>
      </div>

      <div className="form-grid">
        <label>
          手动加入番号
          <input value={draft} placeholder="SSIS-858 / FC2-PPV-5004007" onChange={(e) => setDraft(e.target.value)} />
        </label>
        <label>
          搜索台账
          <input
            value={query}
            placeholder="番号关键词"
            onChange={(e) => { setQuery(e.target.value); setPage(1); void load(e.target.value, 1); }}
          />
        </label>
      </div>
      <div className="row-btns">
        <button className="primary-btn" onClick={() => void add()} disabled={busy || !draft.trim()}>加入台账</button>
      </div>

      {items.length > 0 ? (
        <div className="rules">
          {items.map((row) => (
            <div className="rule" key={row.code_key}>
              <div className="rule-head">
                <strong>{row.code}</strong>
                <span className={`chip ${row.blocked ? "chip-warn" : "chip-code"}`}>
                  {row.blocked ? "拦截中" : "已解除"}
                </span>
                <span className="muted small">{row.times} 次 · {row.status}</span>
                <span className="muted small">
                  {row.last_at ? dateTime(row.last_at) : ""}
                </span>
                <button className="ghost-btn small" onClick={() => unblock(row.code_key, row.code)} disabled={busy || !row.blocked}>
                  解除
                </button>
              </div>
              {row.title ? <div className="muted small">{row.title}</div> : null}
            </div>
          ))}
        </div>
      ) : (
        <p className="muted small">{query.trim() ? "没有匹配的台账记录。" : "台账里还没有番号。下载任意种子后会自动记一条。"}</p>
      )}

      {total > PAGE_SIZE ? (
        <div className="pager" aria-label="台账分页">
          <button className="ghost-btn small" onClick={() => { const p = page - 1; setPage(p); void load(query, p); }} disabled={busy || page <= 1}>上一页</button>
          <span className="muted small">第 {page} / {pages} 页 · 每页 {PAGE_SIZE} 条 · 共 {total} 条</span>
          <button className="ghost-btn small" onClick={() => { const p = page + 1; setPage(p); void load(query, p); }} disabled={busy || page >= pages}>下一页</button>
        </div>
      ) : null}

      <h4>旧版抓取跳过记录</h4>
      <p className="muted small">
        「抓取时跳过已下载番号」设置已弃用：新的抓取不会再跳过任何番号入库，历史跳过设置不再生效。
        下面只保留旧版本留下的最近记录供核对。
      </p>
      {skips.length > 0 ? (
        <div className="hits">
          {skips.map((row, index) => (
            <div className="hit" key={`${row.code_key}-${row.infohash}-${index}`}>
              <span className="chip chip-code">{row.code || row.code_key}</span>
              <span className="hit-title">{row.title}</span>
              <span className="muted small">{row.source_name || "?"} · {clock(row.seen_at)}</span>
            </div>
          ))}
        </div>
      ) : (
        <p className="muted small">还没有跳过记录。</p>
      )}
    </section>
  );
}
