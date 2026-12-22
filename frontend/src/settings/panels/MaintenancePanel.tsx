// 数据维护面板：按保留期清理老种子、重抓封面、预览与立即清理。
import { useState } from "react";
import { api } from "../../api";
import { bytes } from "../../format";
import type { MaintenanceResult } from "../../types";
import type { ToastFn } from "../types";

export function MaintenancePanel({
  toast,
  retainDays,
  onRetainDays,
  galleryOn,
  galleryMax,
  onGalleryOn,
  onGalleryMax,
}: {
  toast: ToastFn;
  retainDays: number;
  onRetainDays: (value: number) => void;
  galleryOn: boolean;
  galleryMax: number;
  onGalleryOn: (value: boolean) => void;
  onGalleryMax: (value: number) => void;
}) {
  const [result, setResult] = useState<MaintenanceResult | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (dryRun: boolean) => {
    setBusy(true);
    try {
      const data = await api.runMaintenance({
        retain_days: retainDays,
        dry_run: dryRun,
        vacuum: !dryRun,
      });
      setResult(data);
      toast("ok", data.skipped ?? (dryRun ? "预览完成" : "清理完成"));
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>清理与保留</h2>
          <p className="muted small">
            按保留期清理老种子，同时删掉对应封面并压缩数据库。下过的种子永不自动删。
          </p>
        </div>
        <div className="row-btns">
          <button
            className="ghost-btn"
            title="把标记为「抓取失败 / 无封面」的种子重新排进封面队列"
            onClick={async () => {
              try {
                const data = await api.retryCovers();
                toast(
                  data.requeued ? "ok" : "err",
                  data.requeued ? `已重新排队 ${data.requeued} 张封面` : "没有需要重抓的封面",
                );
              } catch (err) {
                toast("err", (err as Error).message);
              }
            }}
          >
            重抓封面
          </button>
          <button className="ghost-btn" disabled={busy} onClick={() => void run(true)}>
            预览
          </button>
          <button className="primary-btn" disabled={busy} onClick={() => void run(false)}>
            {busy ? "处理中…" : "立即清理"}
          </button>
        </div>
      </header>

      <div className="form-grid">
        <label>
          <span>保留天数</span>
          <input
            type="number"
            min={0}
            max={3650}
            value={retainDays}
            onChange={(event) => onRetainDays(Number(event.target.value))}
          />
          <em>0 = 永久保留（默认）；修改后点底部「保存设置」生效</em>
        </label>

        <label>
          <span>详情图集张数</span>
          <input
            type="number"
            min={1}
            max={30}
            value={galleryMax}
            disabled={!galleryOn}
            onChange={(event) => onGalleryMax(Number(event.target.value))}
          />
          <em>每个种子最多抓几张（1..30）；图集按需抓，只在打开详情时下载</em>
        </label>
      </div>

      <label className="check">
        <input
          type="checkbox"
          checked={galleryOn}
          onChange={(event) => onGalleryOn(event.target.checked)}
        />
        抓取详情图集（会占用额外磁盘，关闭后不再抓新的）
      </label>

      {result ? (
        <div className={`probe ${result.ok ? "ok" : "bad"}`}>
          {result.skipped ? (
            <span>{result.skipped}</span>
          ) : (
            <>
              <strong>{result.dry_run ? "预览" : "已清理"}</strong>
              <span>命中 {result.candidates} 条</span>
              <span>删除 {result.deleted} 条</span>
              <span>封面 {result.removed_files} 张</span>
              <span>释放 {bytes(result.freed_bytes)}</span>
              <span>{result.vacuumed ? "已压缩" : "未压缩"}</span>
            </>
          )}
        </div>
      ) : null}
    </section>
  );
}
