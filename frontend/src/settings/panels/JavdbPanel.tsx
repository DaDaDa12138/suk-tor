// JavDB 账号面板：登录抓 Cookie、测试 Cookie、清除账号与封禁提示。
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import type { JavdbStatus } from "../../types";
import type { ToastFn } from "../types";

export function JavdbPanel({
  toast,
}: {
  toast: ToastFn;
}) {
  const [status, setStatus] = useState<JavdbStatus | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api.javdbStatus().then(setStatus).catch(() => undefined);
  }, []);

  useEffect(load, [load]);
  useEffect(() => {
    if (status?.username && !username) setUsername(status.username);
  }, [status, username]);

  async function signIn() {
    if (!username.trim() || !password) {
      toast("err", "请先填写 JavDB 账号和密码");
      return;
    }
    setBusy(true);
    try {
      const out = await api.javdbLogin(username.trim(), password);
      setPassword("");
      toast("ok", `登录成功，已写入 ${out.sources_updated} 个 JavDB 源（试了 ${out.attempts} 次验证码）`);
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "登录失败");
    } finally {
      setBusy(false);
    }
  }

  async function verify() {
    setBusy(true);
    try {
      const out = await api.javdbCheck();
      if (out.ok) toast("ok", `Cookie 有效（无码分类能打开，${out.boxes} 个条目）`);
      else toast("err", out.error || "Cookie 已失效");
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "检查失败");
    } finally {
      setBusy(false);
    }
  }

  async function forget() {
    setBusy(true);
    try {
      await api.javdbClear();
      toast("ok", "已清除 JavDB 账号与 Cookie");
      load();
    } catch (error) {
      toast("err", error instanceof Error ? error.message : "清除失败");
    } finally {
      setBusy(false);
    }
  }

  const age = status?.cookie_age;
  const ageText = age == null ? "还没有" : age < 3600 ? `${Math.round(age / 60)} 分钟前` : `${(age / 3600).toFixed(1)} 小时前`;

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>JavDB 账号</h2>
          <p className="muted small">
            无码、FC2、标签页这些分类要登录才看得到。填账号密码，服务端会自动过图形验证码拿 Cookie，
            之后每 6 小时检查一次、失效就重登，不用手动粘贴。
            抓取已改为串行（每跳 2.5 秒、单轮最多 60 个详情页），避免再次触发站点风控。
          </p>
        </div>
      </header>

      {status?.banned ? (
        <p className="sibling-hint">
          ⚠ 这个账号已被 JavDB 判定为「User has been baned」：抓取会暂停，24 小时内不再自动登录。
          换一个账号登录即可恢复；Cookie 也可以先用「手动粘贴」兜底。
        </p>
      ) : null}

      <div className="form-grid">
        <label>
          <span>账号（用户名或邮箱）</span>
          <input value={username} onChange={(event) => setUsername(event.target.value)} placeholder="javdb 用户名" spellCheck={false} />
        </label>
        <label>
          <span>密码</span>
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder={status?.cookie_set ? "已保存，留空则不变" : "javdb 密码"}
            autoComplete="current-password"
          />
        </label>
      </div>

      <div className="row-btns">
        <button className="primary-btn" onClick={signIn} disabled={busy}>
          {busy ? "处理中…" : status?.cookie_set ? "重新登录" : "登录并抓取 Cookie"}
        </button>
        <button className="ghost-btn" onClick={verify} disabled={busy || !status?.cookie_set}>测试 Cookie</button>
        <button className="ghost-btn" onClick={forget} disabled={busy || !status?.cookie_set}>清除</button>
      </div>

      <p className="muted small">
        Cookie：{status?.cookie_set ? `已保存 · ${ageText}更新` : "未保存"}
        {status?.last?.error ? ` · 上次失败：${status.last.error}` : ""}
        {status?.last?.ok ? ` · 上次登录成功（${status.last.attempts} 次过码）` : ""}
      </p>
    </section>
  );
}
