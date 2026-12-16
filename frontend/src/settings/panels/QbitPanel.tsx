// qBittorrent 连接面板：WebUI 地址与账号、保存路径/分类/标签、限速与连接探活。
import { useState } from "react";
import { api } from "../../api";
import { bytes } from "../../format";
import type { ProbeResult } from "../../types";
import type { Form, ToastFn } from "../types";

export function QbitPanel({
  form,
  set,
  passwordSet,
  apiKeySet,
  toast,
}: {
  form: Form;
  set: <K extends keyof Form>(key: K, value: Form[K]) => void;
  passwordSet: boolean;
  apiKeySet: boolean;
  toast: ToastFn;
}) {
  const [probe, setProbe] = useState<ProbeResult | null>(null);
  const [testing, setTesting] = useState(false);

  const testQbit = async () => {
    setTesting(true);
    try {
      const result = await api.testQbit({
        url: form.url,
        username: form.username,
        ...(form.password.trim() ? { password: form.password.trim() } : {}),
      });
      setProbe(result);
      toast(result.ok ? "ok" : "err", result.ok ? "连接成功" : result.error ?? "连接失败");
    } catch (err) {
      toast("err", (err as Error).message);
    } finally {
      setTesting(false);
    }
  };

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>qBittorrent</h2>
          <p className="muted small">
            服务端代理登录，浏览器不直接访问 qBittorrent；密码加密保存在本地数据库。
          </p>
        </div>
        <button className="ghost-btn" onClick={testQbit} disabled={testing}>
          {testing ? "测试中…" : "测试连接"}
        </button>
      </header>

      <div className="form-grid">
        <label>
          <span>WebUI 地址</span>
          <input
            value={form.url}
            onChange={(event) => set("url", event.target.value)}
            placeholder="http://127.0.0.1:8080"
            spellCheck={false}
          />
          <em>包含端口，不要带 /api/v2 后缀</em>
        </label>

        <label>
          <span>用户名</span>
          <input
            value={form.username}
            onChange={(event) => set("username", event.target.value)}
            spellCheck={false}
          />
        </label>

        <label>
          <span>密码</span>
          <input
            type="password"
            value={form.password}
            onChange={(event) => set("password", event.target.value)}
            placeholder={passwordSet ? "已保存，留空则不修改" : "未设置"}
            spellCheck={false}
          />
        </label>

        <label>
          <span>API 密钥（可选）</span>
          <input
            type="password"
            value={form.apiKey}
            onChange={(event) => set("apiKey", event.target.value)}
            placeholder={apiKeySet ? "已保存，留空则不修改" : "qbt_xxx，留空则用上面的用户名密码"}
            spellCheck={false}
          />
          <em>
            qBittorrent 5.2+ 可在「选项 → Web UI → API 密钥」生成；填了就优先用它，不再走登录换 cookie
          </em>
        </label>

        <label className="span-2">
          <span>额外 tracker（可选，每行一个）</span>
          <textarea
            rows={3}
            value={form.trackers}
            onChange={(event) => set("trackers", event.target.value)}
            placeholder={"udp://tracker.example.com:6969/announce\nhttps://tracker.example.org/announce"}
            spellCheck={false}
          />
          <em>
            发送给 qBittorrent 的磁力会带上内置的 10 个公共 tracker；这里填的会追加在后面。
            慢的主因通常是做种数少，不是缺 tracker。
          </em>
        </label>

        <label>
          <span>保存路径</span>
          <input
            value={form.savepath}
            onChange={(event) => set("savepath", event.target.value)}
            placeholder="/data/downloads"
            spellCheck={false}
          />
          <em>qBittorrent 所在主机的绝对路径</em>
        </label>

        <label>
          <span>分类</span>
          <input
            value={form.category}
            onChange={(event) => set("category", event.target.value)}
            placeholder="suk"
            spellCheck={false}
          />
          <em>不存在时自动创建</em>
        </label>

        <label>
          <span>标签</span>
          <input
            value={form.tags}
            onChange={(event) => set("tags", event.target.value)}
            placeholder="suk"
            spellCheck={false}
          />
        </label>
      </div>

      <label className="check">
        <input
          type="checkbox"
          checked={form.startPaused}
          onChange={(event) => set("startPaused", event.target.checked)}
        />
        添加后暂停（stopped 状态，手动开始）
      </label>

      <div className="form-grid" style={{ marginTop: 18 }}>
        <label className="check">
          <input
            type="checkbox"
            checked={form.onlyVideo}
            onChange={(event) => set("onlyVideo", event.target.checked)}
          />
          只下载视频文件（自动过滤 jpg / nfo / url 等）
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={form.dropSmallVideos}
            onChange={(event) => set("dropSmallVideos", event.target.checked)}
          />
          过滤小体积广告视频
        </label>
        <label>
          <span>广告视频阈值（MB）</span>
          <input
            type="number"
            min={1}
            max={4096}
            value={form.smallVideoMb}
            onChange={(event) => set("smallVideoMb", Number(event.target.value))}
          />
        </label>
        <label>
          <span>最大同时下载（0 = 不改）</span>
          <input
            type="number"
            min={0}
            max={50}
            value={form.maxActive}
            onChange={(event) => set("maxActive", Number(event.target.value))}
          />
        </label>
        <label>
          <span>全局下载限速 MB/s（0 = 不限）</span>
          <input
            type="number"
            min={0}
            max={10000}
            value={form.globalLimit}
            onChange={(event) => set("globalLimit", Number(event.target.value))}
          />
        </label>
      </div>

      <div className="form-grid" style={{ marginTop: 18 }}>
        <label className="check">
          <input
            type="checkbox"
            checked={form.deferredEnabled}
            onChange={(event) => set("deferredEnabled", event.target.checked)}
          />
          死种候补自动补发
        </label>
        <label>
          <span>候补做种阈值</span>
          <input
            type="number"
            min={1}
            max={20}
            value={form.deferredMinSeeders}
            onChange={(event) => set("deferredMinSeeders", Number(event.target.value))}
          />
        </label>
        <label>
          <span>复检间隔（分钟）</span>
          <input
            type="number"
            min={1}
            max={1440}
            value={form.deferredInterval}
            onChange={(event) => set("deferredInterval", Number(event.target.value))}
          />
        </label>
        <label>
          <span>候补保留（天）</span>
          <input
            type="number"
            min={1}
            max={30}
            value={form.deferredDays}
            onChange={(event) => set("deferredDays", Number(event.target.value))}
          />
        </label>
      </div>

      {probe ? (
        <div className={`probe ${probe.ok ? "ok" : "bad"}`}>
          {probe.ok ? (
            <>
              <strong>连接正常</strong>
              <span>版本 {probe.version}</span>
              <span>Web API {probe.webapi}</span>
              <span>延迟 {probe.latency_ms} ms</span>
              <span>剩余空间 {bytes(probe.free_space ?? 0)}</span>
              <span>分类 {probe.categories?.length ?? 0} 个</span>
              <span>认证 {probe.auth === "api_key" ? "API 密钥" : "用户名密码"}</span>
            </>
          ) : (
            <>
              <strong>连接失败</strong>
              <span>{probe.error}</span>
            </>
          )}
        </div>
      ) : null}
    </section>
  );
}
