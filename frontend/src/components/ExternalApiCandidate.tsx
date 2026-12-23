import { useEffect, useState } from "react";
import { api } from "../api";
import { dateTime } from "../format";
import type { ExternalApiCandidate, ExternalApiCandidateInput } from "../types";
import { useToast } from "../ui";

const ROLE_OPTIONS = [
  { value: "candidate_only", label: "候选（不参与采集）" },
  { value: "authorized_metadata", label: "授权元数据（仅元数据）" },
];
const AUTH_OPTIONS = [
  { value: "unknown", label: "授权待确认" },
  { value: "verified", label: "授权已确认" },
  { value: "revoked", label: "授权已撤销" },
];
const CONTRACT_OPTIONS = [
  { value: "none", label: "未提供受保护的健康检查" },
  { value: "metadata_health_v1", label: "元数据健康检查 v1（仅固定 /healthz）" },
  { value: "javbus_api_v1", label: "JavBus API 列表检查 v1（仅固定 /api/movies）" },
];

type Draft = {
  name: string;
  service_type: string;
  service_version: string;
  origin: string;
  role: string;
  authorization_status: string;
  health_contract: string;
  token: string;
};

function draftFrom(data: ExternalApiCandidate | null): Draft {
  return {
    name: data?.name || "",
    service_type: data?.service_type || "javbus_api",
    service_version: data?.service_version || "",
    origin: data?.origin || "",
    role: data?.role || "candidate_only",
    authorization_status: data?.authorization_status || "unknown",
    health_contract: data?.health_contract || "none",
    token: "",
  };
}

function statusTone(data: ExternalApiCandidate): string {
  if (!data.configured) return "ext-tone-muted";
  if (data.last_check.result === "ok") return "ext-tone-ok";
  if (data.last_check.result === "not_checked") return "ext-tone-muted";
  return "ext-tone-warn";
}

export function ExternalApiCandidatePanel({ initialOpen = false }: { initialOpen?: boolean }) {
  const toast = useToast();
  const [data, setData] = useState<ExternalApiCandidate | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(initialOpen);
  const [draft, setDraft] = useState<Draft>(draftFrom(null));
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [clearing, setClearing] = useState(false);

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const state = await api.externalApiCandidate();
      setData(state);
      if (!editing) setDraft(draftFrom(state));
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取外部 API 候选状态失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // 只读缓存；不轮询、不触发外部请求
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openEditor = () => {
    setDraft(draftFrom(data));
    setEditing(true);
  };

  const setField = (key: keyof Draft, value: string) => {
    setDraft((prev) => ({ ...prev, [key]: value }));
  };

  const save = async () => {
    setSaving(true);
    setError("");
    try {
      const payload: ExternalApiCandidateInput = {
        name: draft.name,
        service_type: draft.service_type,
        service_version: draft.service_version,
        origin: draft.origin,
        role: draft.role,
        authorization_status: draft.authorization_status,
        health_contract: draft.health_contract,
      };
      if (draft.token.trim()) payload.token = draft.token.trim();
      const state = await api.saveExternalApiCandidate(payload);
      setData(state);
      setDraft(draftFrom(state));
      setEditing(false);
      toast("ok", "候选连接已保存；不会自动抓取或写入种子库");
    } catch (err) {
      const message = err instanceof Error ? err.message : "保存候选连接失败";
      setError(message);
      toast("err", message);
    } finally {
      setSaving(false);
    }
  };

  const check = async () => {
    setChecking(true);
    setError("");
    try {
      const state = await api.checkExternalApiCandidate();
      setData(state);
      if (state.last_check.result === "ok") toast("ok", state.health_contract === "javbus_api_v1" ? "JavBus API 连接检查通过；未抓取资源" : "健康检查通过；仅验证非内容健康状态");
      else toast("err", "健康检查未通过：" + state.last_check.result_label);
    } catch (err) {
      const message = err instanceof Error ? err.message : "健康检查失败";
      setError(message);
      toast("err", message);
    } finally {
      setChecking(false);
    }
  };

  const clearCredential = async () => {
    if (!window.confirm("确认清除已保存的访问令牌？清除后需要重新设置，旧检查结果也会失效。")) return;
    setClearing(true);
    try {
      const state = await api.clearExternalApiCredential(true);
      setData(state);
      setDraft(draftFrom(state));
      toast("ok", "访问令牌已清除");
    } catch (err) {
      toast("err", err instanceof Error ? err.message : "清除凭据失败");
    } finally {
      setClearing(false);
    }
  };

  const clearCandidate = async () => {
    if (!window.confirm("确认清除整个外部 API 候选连接？这会删除元数据与访问令牌，但不会影响现有采集源。")) return;
    setClearing(true);
    try {
      const state = await api.clearExternalApiCandidate(true);
      setData(state);
      setDraft(draftFrom(state));
      setEditing(false);
      toast("ok", "候选连接已清除");
    } catch (err) {
      toast("err", err instanceof Error ? err.message : "清除候选连接失败");
    } finally {
      setClearing(false);
    }
  };

  if (loading && !data) {
    return (
      <section className="panel external-api-panel" aria-label="外部 API 候选连接">
        <p className="muted small">正在读取外部 API 候选状态…</p>
      </section>
    );
  }
  if (!data) {
    return (
      <section className="panel external-api-panel" aria-label="外部 API 候选连接">
        <div className="ext-api-line">外部 API：状态读取失败</div>
        {error ? <p className="error">{error}</p> : null}
        <button className="ghost-btn" onClick={() => void load()}>重试</button>
      </section>
    );
  }

  const last = data.last_check;
  return (
    <section className="panel external-api-panel" aria-label="外部 API 候选连接">
      <div className="ext-api-head">
        <div>
          <div className="ext-api-line">
            {data.summary_line}
            {data.configured ? <span className={"chip " + statusTone(data)}>{last.result_label}</span> : null}
          </div>
          <p className="muted small">
            {data.configured
              ? "候选连接与采集源隔离：不参与调度、不计入可用来源、不会写入种子库。"
              : "尚未配置外部 API 候选连接。未配置时不会发起任何外部请求；候选也不会参与采集。"}
          </p>
        </div>
        <div className="ext-api-actions">
          {!editing ? (
            <button className="ghost-btn" onClick={openEditor}>{data.configured ? "编辑候选" : "配置候选连接"}</button>
          ) : null}
          {data.configured ? (
            <button
              className="primary-btn"
              onClick={() => void check()}
              disabled={!data.can_check || checking}
              title={data.check_blocked_reason || (data.health_contract === "javbus_api_v1" ? "仅检查 JavBus API 列表连接与令牌，不访问详情或磁力接口" : "仅检查非内容健康状态，不访问资源接口")}
            >
              {checking ? "检查中…" : data.health_contract === "javbus_api_v1" ? "检查连接" : "检查健康状态"}
            </button>
          ) : null}
        </div>
      </div>

      {error ? <div className="ext-api-error" role="alert">{error}</div> : null}
      {data.check_blocked_reason && data.configured && !checking ? (
        <p className="muted small">检查不可用：{data.check_blocked_reason}</p>
      ) : null}

      {data.configured && !editing ? (
        <div className="ext-api-meta">
          <div><span className="muted small">名称</span><b>{data.name || "未命名候选"}</b></div>
          <div><span className="muted small">服务类型</span><b>{data.service_type_label}{data.service_version ? " v" + data.service_version : ""}</b></div>
          <div><span className="muted small">源站</span><b className="ext-api-origin">{data.origin}</b></div>
          <div><span className="muted small">角色</span><b>{data.role_label}</b></div>
          <div><span className="muted small">授权状态</span><b>{data.authorization_label}{data.authorization_verified_at ? " · " + dateTime(data.authorization_verified_at) : ""}</b></div>
          <div><span className="muted small">访问令牌</span><b>{data.credential_set ? "已设置（版本 " + data.credential_revision + "）" : "未设置"}</b></div>
          <div><span className="muted small">健康契约</span><b>{data.health_contract_label}</b></div>
          <div><span className="muted small">生产启用</span><b>否（候选不启用）</b></div>
          <div><span className="muted small">证据版本</span><b>{data.evidence_version}</b></div>
          <div><span className="muted small">最近检查</span><b>{last.result_label}{last.at ? " · " + dateTime(last.at) : ""}</b></div>
        </div>
      ) : null}

      {data.configured && !editing ? (
        <div className="ext-api-detail">
          <div><span className="muted small">连接状态</span> {last.transport_label}</div>
          <div><span className="muted small">鉴权状态</span> {last.auth_label}</div>
          <div><span className="muted small">授权范围</span> {last.scope_label}</div>
          {last.message ? <div><span className="muted small">最近结果</span> {last.message}{last.http_status ? "（HTTP " + last.http_status + "）" : ""}</div> : null}
          {last.advice ? <div className="ext-api-advice"><span className="muted small">建议</span> {last.advice}</div> : null}
          <div><span className="muted small">下一步</span> {data.next_step}</div>
          <p className="muted small">{data.limits}</p>
        </div>
      ) : null}

      {editing ? (
        <div className="ext-api-editor">
          <div className="form-grid">
            <label>
              <span>显示名称</span>
              <input value={draft.name} onChange={(e) => setField("name", e.target.value)} placeholder="例如：JavBus API（候选）" maxLength={80} />
            </label>
            <label>
              <span>服务类型</span>
              <input value={draft.service_type} onChange={(e) => setField("service_type", e.target.value)} placeholder="javbus_api" maxLength={60} />
            </label>
            <label>
              <span>服务版本（可选）</span>
              <input value={draft.service_version} onChange={(e) => setField("service_version", e.target.value)} placeholder="未提供" maxLength={40} />
            </label>
            <label className="span-2">
              <span>API 源站（仅 HTTPS 源站，不含路径/参数）</span>
              <input value={draft.origin} onChange={(e) => setField("origin", e.target.value)} placeholder="https://api.example.com" autoComplete="off" spellCheck={false} />
            </label>
            <label>
              <span>角色</span>
              <select value={draft.role} onChange={(e) => setField("role", e.target.value)}>
                {ROLE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </label>
            <label>
              <span>授权范围状态</span>
              <select value={draft.authorization_status} onChange={(e) => setField("authorization_status", e.target.value)}>
                {AUTH_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </label>
            <label className="span-2">
              <span>连接检查契约</span>
              <select value={draft.health_contract} onChange={(e) => setField("health_contract", e.target.value)}>
                {CONTRACT_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </label>
            <label className="span-2">
              <span>访问令牌（留空保持{data.credential_set ? "已设置凭据" : "未设置"}；不会回显）</span>
              <input
                type="password"
                value={draft.token}
                onChange={(e) => setField("token", e.target.value)}
                placeholder={data.credential_set ? "已设置，留空保持不变" : "输入访问令牌"}
                autoComplete="new-password"
                spellCheck={false}
              />
            </label>
          </div>
          <p className="muted small">
            保存只更新候选连接元数据；不会启动采集、不会写入种子库。轮换令牌后旧检查结果会失效。
          </p>
          <div className="ext-api-actions">
            <button className="primary-btn" onClick={() => void save()} disabled={saving}>{saving ? "保存中…" : "保存候选"}</button>
            <button className="ghost-btn" onClick={() => { setEditing(false); setDraft(draftFrom(data)); setError(""); }} disabled={saving}>取消</button>
            {data.credential_set ? (
              <button className="ghost-btn" onClick={() => void clearCredential()} disabled={clearing}>清除访问令牌</button>
            ) : null}
            {data.configured ? (
              <button className="ghost-btn" onClick={() => void clearCandidate()} disabled={clearing}>清除候选连接</button>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}

/** 采集源状态工作台里的紧凑入口；只读缓存，不发起外部请求。 */
export function ExternalApiCandidateBar() {
  const [data, setData] = useState<ExternalApiCandidate | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    api.externalApiCandidate()
      .then((state) => { if (alive) setData(state); })
      .catch((err) => { if (alive) setError(err instanceof Error ? err.message : "读取失败"); });
    return () => { alive = false; };
  }, []);

  const openSettings = () => {
    window.location.assign("/?tab=settings&group=sources");
  };

  return (
    <div className="ext-api-bar" aria-label="外部 API 候选连接">
      <div className="ext-api-bar-text">
        <b>{data ? data.summary_line : error ? "外部 API：状态读取失败" : "外部 API：读取中…"}</b>
        <span className="muted small">
          {error ? error : data?.configured ? "候选连接不参与采集，仅管理员可见" : "未配置；不会发起任何外部请求"}
        </span>
      </div>
      <button className="ghost-btn" onClick={openSettings}>查看设置</button>
    </div>
  );
}
