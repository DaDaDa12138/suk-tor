import { useState } from "react";

import { api } from "../api";

/**
 * 登录页。默认账号是 admin / adminadmin，登录后可以在设置页里改。
 * 会话走 HttpOnly cookie，前端不保存密码，也不保存令牌。
 */
export function LoginPage({ onDone }: { onDone: (username: string) => void }) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await api.login(username.trim(), password);
      onDone(result.username ?? username.trim());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="lock">
      <form className="lock-card" onSubmit={submit}>
        <span className="logo">S</span>
        <h1>登录 Suk</h1>
        <p className="muted small">种子库、下载任务和自动下载规则都在登录后才能访问。</p>

        <label className="lock-field">
          <span>用户名</span>
          <input
            value={username}
            autoComplete="username"
            autoFocus
            onChange={(event) => setUsername(event.target.value)}
          />
        </label>
        <label className="lock-field">
          <span>密码</span>
          <input
            type="password"
            value={password}
            autoComplete="current-password"
            placeholder="默认 adminadmin"
            onChange={(event) => setPassword(event.target.value)}
          />
        </label>

        {error ? <div className="lock-error">{error}</div> : null}

        <button className="primary-btn" disabled={busy || !username.trim() || !password}>
          {busy ? "登录中…" : "登录"}
        </button>
        <p className="muted small lock-hint">
          首次使用默认账号 <code>admin</code> / <code>adminadmin</code>，登录后在「设置 → 账号安全」里改掉。
        </p>
      </form>
    </div>
  );
}
