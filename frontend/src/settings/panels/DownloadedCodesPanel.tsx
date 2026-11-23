// 已下载番号面板：台账增删/搜索/导出 CSV，最近跳过的抓取，以及跳过设置。
import { useCallback, useEffect, useState } from "react";
import { api, downloadCodesCsv } from "../../api";
import { clock, dateTime } from "../../format";
import type { DownloadedCodeList, IngestSkip } from "../../types";
import type { ToastFn } from "../types";

export function DownloadedCodesPanel({
  toast,
}: {
  toast: ToastFn;
}) {
  const [list, setList] = useState<DownloadedCodeList | null>(null);
  const [skips, setSkips] = useState<IngestSkip[]>([]);
  const [query, setQuery] = useState("");
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [skipOn, setSkipOn] = useState(true);
  const [skipDays, setSkipDays] = useState(30);

  const load = useCallback(async (q: string) => {
    try {
      setList(await api.downloadedCodes(q));
    } catch (err) {
      toast("err", (err as Error).message);
    }
  }, [toast]);

  useEffect(() => {
    void load("");
    void api.downloadedSkips(10).then((r) => setSkips(r.items)).catch(() => undefined);
    void api.settings().then((r) => {
      setSkipOn(r.settings["feed.skip_downloaded"] !== false);
      setSkipDays(Number(r.settings["feed.skip_log_days"] ?? 30));
    }).catch(() => undefined);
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
      await load(draft);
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
    await load(query);
  });

  const unblock = (key: string, code: string) => run(async () => {
    await api.removeDownloadedCode(key);
    toast("ok", `${code} 已解除，下次抓取会重新收录`);
    await load(query);
  });

  const unblockAll = () => run(async () => {
    const res = await api.unblockAllCodes();
    toast("ok", `已解除 ${res.unblocked} 个番号`);
    await load(query);
  });

  const exportCsv = () => run(async () => {
    await downloadCodesCsv();
    toast("ok", "CSV 已导出");
  });

  const saveSkip = () => run(async () => {
    await api.saveSettings({ "feed.skip_downloaded": skipOn, "feed.skip_log_days": skipDays });
    toast("ok", "已保存");
  });

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>已下载番号</h2>
          <p className="muted small">
            只记番号（如 SSIS-858）。抓取时遇到台账里的番号，连详情页都不请求，也不会入库、不会显示。
          </p>
        </div>
      </header>

      <div className="row-between">
        <div className="muted small">
          台账 {list?.total ?? 0} 条 · 正在挡 {list?.blocked ?? 0} 个番号
        </div>
        <div className="row-btns">
          <button className="ghost-btn" onClick={() => void exportCsv()} disabled={busy}>导出 CSV</button>
          <button className="ghost-btn" onClick={() => void unblockAll()} disabled={busy || !list?.blocked}>全部解除</button>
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
            onChange={(e) => { setQuery(e.target.value); void load(e.target.value); }}
          />
        </label>
      </div>
      <div className="row-btns">
        <button className="primary-btn" onClick={() => void add()} disabled={busy || !draft.trim()}>加入台账</button>
      </div>

      {list && list.items.length > 0 ? (
        <div className="rules">
          {list.items.slice(0, 12).map((row) => (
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
                <button className="ghost-btn small" onClick={() => void unblock(row.code_key, row.code)} disabled={busy || !row.blocked}>
                  解除
                </button>
              </div>
              {row.title ? <div className="muted small">{row.title}</div> : null}
            </div>
          ))}
        </div>
      ) : (
        <p className="muted small">台账里还没有番号。下载任意种子后会自动记一条。</p>
      )}
      {list && list.items.length > 12 ? (
        <p className="muted small">只显示前 12 条（共 {list.total} 条）——用上面的搜索框筛选，或导出 CSV 看全部。</p>
      ) : null}

      <h4>最近跳过的抓取</h4>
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

      <div className="form-grid">
        <label className="span-2">
          抓取时跳过已下载番号
          <span className="check tight">
            <input type="checkbox" checked={skipOn} onChange={(e) => setSkipOn(e.target.checked)} />
            开启（关掉后会把下过的番号重新抓回来）
          </span>
        </label>
        <label>
          跳过记录保留天数
          <input
            type="number"
            min={0}
            max={3650}
            value={skipDays}
            onChange={(e) => setSkipDays(Number(e.target.value))}
          />
        </label>
      </div>
      <div className="row-btns">
        <button className="ghost-btn" onClick={() => void saveSkip()} disabled={busy}>保存跳过设置</button>
      </div>
    </section>
  );
}
