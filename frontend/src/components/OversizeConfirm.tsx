import { Modal } from "../ui";
import { bytes, dateTime } from "../format";

export type OversizeConfirmData = {
  /** 来自 smart 或手动发送；只用于文案，不改变校验 */
  from: "smart" | "manual";
  infohash: string;
  code?: string;
  title?: string;
  source_id?: number | null;
  source_name?: string;
  size_bytes: number;
  evidence_rev?: string;
  confirmation_token: string;
  expires_at?: number;
  target?: { savepath?: string; category?: string };
  /** 做种核验时间（秒）：smart 来自 selected.checked_at；手动发送用当前确认时间 */
  checked_at?: number | null;
  seeders?: number | null;
};

/**
 * v2026-12-23r：>10 GiB 二次确认。
 *
 * 超过默认 10 GiB 只是额外确认，不代表大小证据缺失；token 一次性绑定
 * user/infohash/source/size/evidence_rev/scope/target，服务端会在确认时重核。
 */
export function OversizeConfirm({
  data,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  data: OversizeConfirmData;
  busy?: boolean;
  error?: string;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const size = data.size_bytes || 0;
  const gib = size / 1024 ** 3;
  const checked = data.checked_at ? dateTime(data.checked_at) : "未记录";
  const savepath = data.target?.savepath || "（未设置保存路径）";
  const category = data.target?.category || "（未设置分类）";
  const expires = data.expires_at ? dateTime(data.expires_at) : "";
  return (
    <Modal
      title="超过默认 10 GiB，需要再次确认"
      subtitle="本次尚未提交种子；确认后才会重新核验并送入 qBittorrent"
      onClose={onCancel}
      fixed
      footer={
        <>
          <button className="ghost-btn" onClick={onCancel}>
            取消
          </button>
          <button className="primary-btn" onClick={onConfirm} disabled={busy}>
            {busy ? "正在核验并发送…" : "确认发送"}
          </button>
        </>
      }
    >
      <div className="oversize-confirm">
        <p className="oversize-note">
          超过默认 10GB 只是额外确认，不代表大小证据缺失。
        </p>
        <dl className="oversize-facts">
          <div>
            <dt>实际大小</dt>
            <dd>
              <strong>{bytes(size)}</strong>
              <span className="muted small">（{gib.toFixed(2)} GiB）</span>
            </dd>
          </div>
          <div>
            <dt>来源</dt>
            <dd>
              {data.source_name || (data.source_id ? `来源 #${data.source_id}` : "未知来源")}
              {data.source_id ? <span className="muted small"> #{data.source_id}</span> : null}
            </dd>
          </div>
          <div>
            <dt>版本 / hash</dt>
            <dd>
              <code title={data.infohash}>{data.infohash.slice(0, 12)}…</code>
              {data.code ? <span className="muted small"> · {data.code}</span> : null}
              {data.title ? <div className="muted small oversize-title">{data.title}</div> : null}
            </dd>
          </div>
          <div>
            <dt>做种核验时间</dt>
            <dd>
              {checked}
              {typeof data.seeders === "number" ? <span className="muted small"> · 实测 {data.seeders} 做种</span> : null}
            </dd>
          </div>
          <div>
            <dt>保存到 qBittorrent</dt>
            <dd>
              <div>{savepath}</div>
              <div className="muted small">分类：{category}</div>
            </dd>
          </div>
        </dl>
        <p className="muted small">
          确认时服务端会重核来源仍存在、磁链/大小/证据未变、做种仍达阈值、qB 目标可读与历史保护。
          {expires ? `本次确认有效期至 ${expires}，过期需重新选择该版本。` : ""}
        </p>
        {error ? (
          <p className="error oversize-error" role="alert">
            {error}
          </p>
        ) : null}
      </div>
    </Modal>
  );
}
