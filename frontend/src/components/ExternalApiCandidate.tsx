import { useEffect, useRef, useState } from "react";
import { api, appPath } from "../api";
import { dateTime } from "../format";
import type {
  ExternalApiCandidate,
  ExternalApiCandidateInput,
  ExternalApiFormal,
} from "../types";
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
  authorization_scope: string;
  authorization_evidence: string;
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
    authorization_scope: data?.authorization_scope || "",
    authorization_evidence: data?.authorization_evidence || "",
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
  const [formalBusy, setFormalBusy] = useState("");
  const [activateOpen, setActivateOpen] = useState(false);
  const [activateConfirm, setActivateConfirm] = useState(false);
  const [maxPages, setMaxPages] = useState(1);
  const [maxDetails, setMaxDetails] = useState(12);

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
        authorization_scope: draft.authorization_scope,
        authorization_evidence: draft.authorization_evidence,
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

  const formalList: ExternalApiFormal[] = data?.formal_sources || [];

  const activateFormal = async () => {
    if (!data) return;
    setFormalBusy("activate");
    setError("");
    try {
      const result = await api.activateExternalApiFormal({
        confirm_authorization: activateConfirm,
        authorization_scope: draft.authorization_scope.trim() || data.authorization_scope,
        authorization_evidence: draft.authorization_evidence.trim() || data.authorization_evidence,
        max_pages: maxPages,
        max_details: maxDetails,
      });
      setData(result.candidate);
      setActivateOpen(false);
      setActivateConfirm(false);
      toast("ok", "正式采集源已创建并保持停用；确认连接后可显式启用");
    } catch (err) {
      const message = err instanceof Error ? err.message : "创建正式采集源失败";
      setError(message);
      toast("err", message);
    } finally {
      setFormalBusy("");
    }
  };

  const checkFormal = async (formal: ExternalApiFormal) => {
    setFormalBusy(formal.id + ":check");
    setError("");
    try {
      const result = await api.checkExternalApiFormal(formal.id);
      setData(result.candidate);
      if (result.formal.connection.result === "ok") toast("ok", "正式源连接检查通过");
      else toast("err", "正式源连接检查未通过：" + result.formal.connection.label);
    } catch (err) {
      const message = err instanceof Error ? err.message : "正式源检查失败";
      setError(message);
      toast("err", message);
    } finally {
      setFormalBusy("");
    }
  };

  const toggleFormal = async (formal: ExternalApiFormal, enabled: boolean) => {
    const prompt = enabled
      ? "确认启用该正式采集源？启用后会按调度与访问闸门抓取 JavBus API 列表、详情与磁力，并把有效磁力写入种子库。"
      : "确认停用该正式采集源？停用后不再调度，但不会删除已入库数据。";
    if (!window.confirm(prompt)) return;
    setFormalBusy(formal.id + (enabled ? ":enable" : ":disable"));
    setError("");
    try {
      const result = await api.setExternalApiFormalEnabled(formal.id, enabled);
      setData(result.candidate);
      toast("ok", enabled ? "正式源已启用" : "正式源已停用");
    } catch (err) {
      const message = err instanceof Error ? err.message : "更新正式源状态失败";
      setError(message);
      toast("err", message);
    } finally {
      setFormalBusy("");
    }
  };

  const reactivateFormal = async (formal: ExternalApiFormal) => {
    if (!window.confirm("确认重新确认该正式源的采集授权？确认后仍保持停用，需要重新检查连接并显式启用。")) return;
    setFormalBusy(formal.id + ":reactivate");
    setError("");
    try {
      const result = await api.activateExternalApiFormal({
        confirm_authorization: true,
        authorization_scope: data?.authorization_scope || formal.auth_scope,
        authorization_evidence: data?.authorization_evidence || formal.auth_evidence,
        max_pages: formal.max_pages,
        max_details: formal.max_details,
      });
      setData(result.candidate);
      toast("ok", "授权已重新确认，正式源保持停用");
    } catch (err) {
      const message = err instanceof Error ? err.message : "重新确认授权失败";
      setError(message);
      toast("err", message);
    } finally {
      setFormalBusy("");
    }
  };

  const revokeFormal = async (formal: ExternalApiFormal) => {
    if (!window.confirm("确认撤销该正式源的采集授权？该正式源会立即停用；其它正式源不受影响，重新确认授权后才能恢复。")) return;
    setFormalBusy(formal.id + ":revoke");
    setError("");
    try {
      const result = await api.revokeExternalApiFormal(formal.id, true);
      setData(result.candidate);
      toast("ok", "授权已撤销，正式采集源已停用");
    } catch (err) {
      const message = err instanceof Error ? err.message : "撤销授权失败";
      setError(message);
      toast("err", message);
    } finally {
      setFormalBusy("");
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
  const canActivate =
    data.configured &&
    data.role === "authorized_metadata" &&
    data.authorization_status === "verified" &&
    data.health_contract === "javbus_api_v1" &&
    data.last_check.result === "ok" &&
    data.credential_set &&
    Boolean(data.authorization_scope) &&
    Boolean(data.authorization_evidence);
  const activateBlocked = !data.configured
    ? "尚未配置候选连接"
    : data.role !== "authorized_metadata"
      ? "候选角色需为「授权元数据」"
      : data.authorization_status !== "verified"
        ? "授权状态需为「授权已确认」"
        : data.health_contract !== "javbus_api_v1"
          ? "连接契约需为 JavBus API v1"
          : !data.credential_set
            ? "尚未设置访问令牌"
            : data.last_check.result !== "ok"
              ? "需先通过当前配置的连接检查"
              : !data.authorization_scope || !data.authorization_evidence
                ? "需填写并保存授权范围与授权依据"
                : "";
  return (
    <section className="panel external-api-panel" id="external-api-candidate" aria-label="外部 API 候选连接">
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
          <div><span className="muted small">授权范围</span><b>{data.authorization_scope || "未填写"}</b></div>
          <div><span className="muted small">授权依据</span><b>{data.authorization_evidence || "未填写"}</b></div>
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

      {!editing ? (
        <div className="ext-formal" aria-label="正式采集源">
          <div className="ext-formal-head">
            <div>
              <b>正式采集源</b>
              <p className="muted small">
                正式源与候选连接共用同一授权与令牌；创建后默认停用，启用前必须通过当前凭据的连接检查。
              </p>
            </div>
            {formalList.length === 0 && data.health_contract === "javbus_api_v1" ? (
              <button
                className="ghost-btn"
                onClick={() => setActivateOpen((v) => !v)}
                disabled={!!formalBusy || (!canActivate && !activateOpen)}
              >
                {activateOpen ? "收起" : "创建正式采集源"}
              </button>
            ) : null}
          </div>

          {formalList.length === 0 && data.health_contract === "javbus_api_v1" ? (
            <p className="muted small">
              {canActivate
                ? "候选已满足授权与连接检查条件，可显式确认后创建正式源。"
                : "尚不能创建正式源：" + (activateBlocked || "请先完成候选配置")}
            </p>
          ) : null}

          {activateOpen && formalList.length === 0 ? (
            <div className="ext-formal-activate">
              <div className="form-grid">
                <label>
                  <span>每轮列表页数（1–3）</span>
                  <input type="number" min={1} max={3} value={maxPages} onChange={(e) => setMaxPages(Math.max(1, Math.min(3, Number(e.target.value) || 1)))} />
                </label>
                <label>
                  <span>每轮详情数（1–30）</span>
                  <input type="number" min={1} max={30} value={maxDetails} onChange={(e) => setMaxDetails(Math.max(1, Math.min(30, Number(e.target.value) || 1)))} />
                </label>
              </div>
              <p className="muted small">
                授权范围：{draft.authorization_scope || data.authorization_scope || "未填写"}；授权依据：{draft.authorization_evidence || data.authorization_evidence || "未填写"}
              </p>
              <label className="ext-formal-confirm">
                <input type="checkbox" checked={activateConfirm} onChange={(e) => setActivateConfirm(e.target.checked)} />
                <span>我确认已获得该 API 的采集授权，并同意仅按上述范围与固定路径采集。</span>
              </label>
              <div className="ext-api-actions">
                <button className="primary-btn" onClick={() => void activateFormal()} disabled={!canActivate || !activateConfirm || !!formalBusy}>
                  {formalBusy === "activate" ? "创建中…" : "确认创建（默认停用）"}
                </button>
                <button className="ghost-btn" onClick={() => { setActivateOpen(false); setActivateConfirm(false); }} disabled={!!formalBusy}>取消</button>
              </div>
            </div>
          ) : null}

          {formalList.map((formal) => (
            <div className="ext-formal-card" key={formal.id}>
              <div className="ext-formal-title">
                <b>{formal.name}</b>
                <span className={"chip " + (formal.state === "enabled" ? "ext-tone-ok" : formal.state === "disabled" ? "ext-tone-muted" : "ext-tone-warn")}>
                  {formal.state_label}
                </span>
              </div>
              <div className="ext-api-meta">
                <div><span className="muted small">源站</span><b className="ext-api-origin">{formal.origin}</b></div>
                <div><span className="muted small">授权</span><b>{formal.auth_label}{formal.auth_verified_at ? " · " + dateTime(formal.auth_verified_at) : ""}</b></div>
                <div><span className="muted small">连接</span><b>{formal.connection.label}{formal.connection.at ? " · " + dateTime(formal.connection.at) : ""}</b></div>
                <div><span className="muted small">凭据版本</span><b>{formal.credential_revision}</b></div>
                <div><span className="muted small">每轮上限</span><b>{formal.max_pages} 页 / {formal.max_details} 详情</b></div>
                <div><span className="muted small">启用时间</span><b>{formal.enabled_at ? dateTime(formal.enabled_at) : "未启用"}</b></div>
              </div>
              {formal.auth_scope || formal.auth_evidence ? (
                <p className="muted small">
                  授权范围：{formal.auth_scope || "未填写"}；授权依据：{formal.auth_evidence || "未填写"}
                </p>
              ) : null}
              {formal.connection.message ? (
                <p className="muted small">最近连接结果：{formal.connection.message}{formal.connection.http_status ? "（HTTP " + formal.connection.http_status + "）" : ""}</p>
              ) : null}
              <p className="muted small">{formal.next_step}</p>
              {formal.check_blocked_reason ? <p className="muted small">检查不可用：{formal.check_blocked_reason}</p> : null}
              <div className="ext-api-actions">
                {formal.state === "unverified" && canActivate ? (
                  <button className="primary-btn" onClick={() => void reactivateFormal(formal)} disabled={!!formalBusy}>
                    {formalBusy === formal.id + ":reactivate" ? "确认中…" : "重新确认授权"}
                  </button>
                ) : null}
                <button className="ghost-btn" onClick={() => void checkFormal(formal)} disabled={!formal.can_check || !!formalBusy}>
                  {formalBusy === formal.id + ":check" ? "检查中…" : "检查连接"}
                </button>
                {formal.enabled ? (
                  <button className="ghost-btn" onClick={() => void toggleFormal(formal, false)} disabled={!!formalBusy}>
                    {formalBusy === formal.id + ":disable" ? "停用中…" : "停用"}
                  </button>
                ) : (
                  <button className="primary-btn" onClick={() => void toggleFormal(formal, true)} disabled={!formal.can_enable || !!formalBusy}>
                    {formalBusy === formal.id + ":enable" ? "启用中…" : "启用正式源"}
                  </button>
                )}
                <button className="ghost-btn ext-danger-btn" onClick={() => void revokeFormal(formal)} disabled={!!formalBusy}>
                  {formalBusy === formal.id + ":revoke" ? "撤销中…" : "撤销授权"}
                </button>
              </div>
            </div>
          ))}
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
              <span>授权范围（正式采集前必填）</span>
              <input value={draft.authorization_scope} onChange={(e) => setField("authorization_scope", e.target.value)} placeholder="例如：JavBus API 公开列表/详情/磁力，仅用于个人元数据索引" maxLength={240} />
            </label>
            <label className="span-2">
              <span>授权依据（正式采集前必填，不含凭据）</span>
              <input value={draft.authorization_evidence} onChange={(e) => setField("authorization_evidence", e.target.value)} placeholder="例如：API 提供方授权邮件日期/编号，或公开授权条款链接" maxLength={400} />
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
export function ExternalApiCandidateBar({ refreshKey = 0 }: { refreshKey?: number }) {
  const [data, setData] = useState<ExternalApiCandidate | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const refresh = useRef<(() => void) | null>(null);

  useEffect(() => {
    let disposed = false;
    let reading: AbortController | null = null;
    let queued = false;

    // 只读缓存。慢请求也要发布结果，期间的刷新合并为一次补读。
    async function load() {
      if (disposed || document.visibilityState !== "visible") return;
      if (reading) {
        queued = true;
        return;
      }
      reading = new AbortController();
      setLoading(true);
      try {
        // 允许读取跨过一次 30 秒轮询；长期无响应时中止并释放待刷新。
        const state = await api.externalApiCandidate({ signal: reading.signal, timeoutMs: 60_000 });
        if (disposed) return;
        setData(state);
        setError("");
      } catch (err) {
        if (disposed) return;
        // 超时可能与定时轮询同刻到达，避免补读刚结束又触发一次。
        if (err instanceof Error && "code" in err && err.code === "timeout") {
          window.clearInterval(timer);
          timer = window.setInterval(load, 30_000);
        }
        setError(err instanceof Error && err.message ? err.message : "读取失败");
      } finally {
        reading = null;
        if (!disposed) {
          setLoading(false);
          if (queued) {
            queued = false;
            void load();
          }
        }
      }
    }

    // 首读覆盖挂载时的 refreshKey，跳过严格模式立即清理的那次挂载。
    void Promise.resolve().then(() => {
      if (disposed) return;
      refresh.current = load;
      if (!reading) void load();
    });
    let timer = window.setInterval(load, 30_000);
    document.addEventListener("visibilitychange", load);
    return () => {
      disposed = true;
      reading?.abort();
      refresh.current = null;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", load);
    };
  }, []);

  useEffect(() => {
    if (refreshKey) refresh.current?.();
  }, [refreshKey]);

  const openSettings = () => {
    window.location.assign(appPath("?tab=settings&group=sources"));
  };

  const retrying = loading && !!error;
  const title = data ? data.summary_line
    : retrying ? "外部 API：正在重试…"
    : error ? "外部 API：状态读取失败" : "外部 API：读取中…";
  let detail = "";
  if (retrying) {
    if (data) detail = "正在重试…";
  } else if (error) {
    detail = error;
  } else if (data?.configured === false) {
    detail = "未配置；不会发起任何外部请求";
  } else if (data?.configured) {
    detail = data.formal_sources?.length
      ? `正式源 ${data.formal_sources.length} 个，已启用 ${data.formal_sources.filter((f) => f.enabled).length} 个；候选连接本身不参与采集`
      : "候选连接不参与采集，仅管理员可见";
  }

  return (
    <div className="ext-api-bar" aria-label="外部 API 候选连接">
      <div className="ext-api-bar-text">
        <b>{title}</b>
        {detail ? <span className="muted small">{detail}</span> : null}
      </div>
      <button className="ghost-btn" onClick={openSettings}>{data?.formal_sources?.length ? "管理正式源" : "查看设置"}</button>
    </div>
  );
}
