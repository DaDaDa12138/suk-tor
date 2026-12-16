import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../api";

const DEFAULT_USERNAME = "admin";
const DEFAULT_PASSWORD = "adminadmin";

/** 与后端 /api/auth/setup 保持同一套校验，先在本地拦住明显错误。 */
export function validateSetup(username: string, password: string, confirm: string): string | null {
  if (!username) return "请填写新用户名";
  if (username.length > 64) return "用户名最多 64 个字符";
  if (username === DEFAULT_USERNAME) return "新用户名不能继续使用默认的 admin";
  if (password.length < 6) return "新密码至少 6 位";
  if (password === DEFAULT_PASSWORD) return "新密码不能继续使用默认密码";
  if (password === username) return "新密码不能和用户名相同";
  if (password !== confirm) return "两次输入的新密码不一致";
  return null;
}

/**
 * 首次登录强制设置页：默认账号登录后，必须先换掉用户名和密码才能进入业务页面。
 * 后端同样会拦截未完成设置的请求，这里只是把流程和提示做清楚。
 */
export function FirstRunSetupPage({ onDone }: { onDone: (username: string) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const doneRef = useRef(false);
  const onDoneRef = useRef(onDone);
  onDoneRef.current = onDone;

  const finish = useCallback(() => {
    if (doneRef.current) return;
    doneRef.current = true;
    onDoneRef.current(username.trim());
  }, [username]);

  // 保存成功后稍作停留，让用户看到结果；也可以直接点按钮进入
  useEffect(() => {
    if (!done) return;
    const timer = window.setTimeout(finish, 1200);
    return () => window.clearTimeout(timer);
  }, [done, finish]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy || done) return;
    const name = username.trim();
    const nextPassword = password.trim();
    const nextConfirm = confirm.trim();
    const message = validateSetup(name, nextPassword, nextConfirm);
    if (message) {
      setError(message);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.firstRunSetup(name, nextPassword);
      setPassword("");
      setConfirm("");
      setDone(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (done) {
    return (
      <div className="lock">
        <div className="lock-card">
          <span className="logo">S</span>
          <h1>安全设置完成</h1>
          <p className="muted small">新用户名和密码已保存，旧会话已全部失效。</p>
          <div className="lock-success" role="status">
            正在进入 Suk…
          </div>
          <button type="button" className="primary-btn" onClick={finish}>
            进入 Suk
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="lock">
      <form className="lock-card" onSubmit={submit}>
        <span className="logo">S</span>
        <h1>首次安全设置</h1>
        <p className="muted small">
          这是首次登录，请先更换默认用户名和密码。完成后才能进入种子库、下载任务和设置。
        </p>

        <label className="lock-field">
          <span>新用户名</span>
          <input
            value={username}
            autoComplete="username"
            autoFocus
            placeholder="不能继续使用 admin"
            onChange={(event) => setUsername(event.target.value)}
          />
        </label>

        <label className="lock-field">
          <span>新密码</span>
          <div className="pw-wrap">
            <input
              type={showPassword ? "text" : "password"}
              value={password}
              autoComplete="new-password"
              placeholder="至少 6 位，不能沿用默认密码"
              onChange={(event) => setPassword(event.target.value)}
            />
            <button
              type="button"
              className="pw-toggle"
              aria-pressed={showPassword}
              aria-label={showPassword ? "隐藏新密码" : "显示新密码"}
              onClick={() => setShowPassword((value) => !value)}
            >
              {showPassword ? "隐藏" : "显示"}
            </button>
          </div>
        </label>

        <label className="lock-field">
          <span>确认新密码</span>
          <div className="pw-wrap">
            <input
              type={showConfirm ? "text" : "password"}
              value={confirm}
              autoComplete="new-password"
              placeholder="再输入一次新密码"
              onChange={(event) => setConfirm(event.target.value)}
            />
            <button
              type="button"
              className="pw-toggle"
              aria-pressed={showConfirm}
              aria-label={showConfirm ? "隐藏确认密码" : "显示确认密码"}
              onClick={() => setShowConfirm((value) => !value)}
            >
              {showConfirm ? "隐藏" : "显示"}
            </button>
          </div>
        </label>

        {error ? (
          <div className="lock-error" role="alert">
            {error}
          </div>
        ) : null}

        <button
          className="primary-btn"
          disabled={busy || !username.trim() || !password || !confirm}
        >
          {busy ? "保存中…" : "保存并进入"}
        </button>
        <p className="muted small lock-hint">
          密码不会写进日志或页面数据。保存后旧会话立即失效，下次请用新账号登录。
        </p>
      </form>
    </div>
  );
}
