// 磁盘占用面板：数据库、封面、图集、日志的体积统计，20 秒自动刷新。
import { useEffect, useState } from "react";
import { api } from "../../api";
import { bytes } from "../../format";
import type { MaintenanceStats } from "../../types";

export function DiskPanel() {
  const [stats, setStats] = useState<MaintenanceStats | null>(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    setBusy(true);
    try {
      setStats(await api.maintenance());
    } catch {
      /* 统计失败就保持上一次的数字 */
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 20_000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>磁盘占用</h2>
          <p className="muted small">
            本项目在主机上占的全部空间：数据库、封面、详情图集、日志。设了保留天数时，清理会连图集一起删。
          </p>
        </div>
        <button className="ghost-btn" onClick={() => void load()} disabled={busy}>
          {busy ? "统计中…" : "刷新"}
        </button>
      </header>

      <div className="disk">
        <div className="disk-total">
          <span className="muted small">合计</span>
          <strong>{stats ? bytes(stats.data_bytes) : "读取中…"}</strong>
          {stats ? <code className="muted small">{stats.data_path}</code> : null}
        </div>
        <dl className="disk-parts">
          <div>
            <dt>数据库</dt>
            <dd>{stats ? bytes(stats.db_bytes) : "—"}</dd>
            <em>{stats ? `${stats.rows} 条种子` : ""}</em>
          </div>
          <div>
            <dt>封面</dt>
            <dd>{stats ? bytes(stats.cover_bytes) : "—"}</dd>
            <em>{stats ? `${stats.cover_files} 张` : ""}</em>
          </div>
          <div>
            <dt>图集</dt>
            <dd>{stats ? bytes(stats.gallery_bytes) : "—"}</dd>
            <em>{stats ? `${stats.gallery_files} 张` : ""}</em>
          </div>
          <div>
            <dt>日志</dt>
            <dd>{stats ? bytes(stats.log_bytes) : "—"}</dd>
            <em>{stats ? `${stats.log_files} 个文件` : ""}</em>
          </div>
        </dl>
      </div>
    </section>
  );
}
