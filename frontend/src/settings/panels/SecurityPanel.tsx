// 账号安全面板：登录用户名与密码修改、退出登录。
import { useEffect, useState } from "react";
import { api } from "../../api";
import type { ToastFn } from "../types";

export function SecurityPanel({
  toast,
  username,
}: {
  toast: ToastFn;
  username: string;
}) {
  const [user, setUser] = useState(username);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => setUser(username), [username]);

  const submit = async () => {
    if (next.length < 6) {
      toast("err", "新密码至少 6 位");
      return;
    }
    if (next !== confirm) {
      toast("err", "两次输入的新密码不一致");
      return;
    }
    setBusy(true);
    try {
      const result = await api.changePassword(current, next, user.trim());
      toast("ok", result.relogin ? "账号已更新，请重新登录" : "账号已更新");
      setCurrent("");
      setNext("");
      setConfirm("");
      if (result.relogin) {
        // 改了密码或用户名，旧会话立刻失效，直接回登录页最省事
        await api.logout().catch(() => undefined);
        window.setTimeout(() => window.location.reload(), 600);
      }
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
          <h2>账号安全</h2>
          <p className="muted small">
            登录用的用户名和密码。默认是 admin / adminadmin，第一次部署后建议立刻改掉。
          </p>
        </div>
        <button
          className="ghost-btn"
          onClick={async () => {
            await api.logout().catch(() => undefined);
            window.location.reload();
          }}
        >
          退出登录
        </button>
      </header>

      <div className="form-grid">
        <label>
          <span>用户名</span>
          <input value={user} onChange={(event) => setUser(event.target.value)} spellCheck={false} />
          <em>改用户名也要填当前密码</em>
        </label>
        <label>
          <span>当前密码</span>
          <input
            type="password"
            value={current}
            autoComplete="current-password"
            onChange={(event) => setCurrent(event.target.value)}
          />
        </label>
        <label>
          <span>新密码</span>
          <input
            type="password"
            value={next}
            autoComplete="new-password"
            placeholder="至少 6 位"
            onChange={(event) => setNext(event.target.value)}
          />
        </label>
        <label>
          <span>确认新密码</span>
          <input
            type="password"
            value={confirm}
            autoComplete="new-password"
            onChange={(event) => setConfirm(event.target.value)}
          />
        </label>
      </div>

      <div className="row-btns">
        <button
          className="primary-btn"
          disabled={busy || !current || !next}
          onClick={submit}
        >
          {busy ? "保存中…" : "保存账号"}
        </button>
      </div>
    </section>
  );
}
