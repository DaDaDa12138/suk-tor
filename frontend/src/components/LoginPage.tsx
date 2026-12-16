import { useState } from "react";

import { api } from "../api";

/**
 * 登录页。首次启动的默认账号是 admin / adminadmin；登录后如果还没改过默认凭据，
 * 会先进入首次安全设置页强制更换用户名和密码。会话走 HttpOnly cookie，前端不保存密码。
 */
export function LoginPage({ onDone }: { onDone: (username: string) => void }) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [show, setShow] = useState(false);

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
      // 失败后清空密码：留在框里既没用，也容易被下一个人看到
      setPassword("");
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
          <div className="pw-wrap">
            <input
              type={show ? "text" : "password"}
              value={password}
              autoComplete="current-password"
              placeholder="输入密码"
              onChange={(event) => setPassword(event.target.value)}
            />
            <button
              type="button"
              className="pw-toggle"
              aria-pressed={show}
              aria-label={show ? "隐藏密码" : "显示密码"}
              onClick={() => setShow((value) => !value)}
            >
              {show ? "隐藏" : "显示"}
            </button>
          </div>
        </label>

        {error ? (
          <div className="lock-error" role="alert">
            {error}
          </div>
        ) : null}

        <button className="primary-btn" disabled={busy || !username.trim() || !password}>
          {busy ? "登录中…" : "登录"}
        </button>
        <p className="muted small lock-hint">
          会话保存在 HttpOnly Cookie 里，前端不保存密码。忘记密码需要到服务器上重置。
        </p>
      </form>
    </div>
  );
}
