// 设置页分组导航：只挂载当前分组的表单面板，避免整页同时发起所有探活请求。
export type SettingsGroupId = "download" | "sources" | "intelligence" | "maintenance" | "security";

export const SETTINGS_GROUPS: { id: SettingsGroupId; label: string; hint: string }[] = [
  { id: "download", label: "下载与网络", hint: "qBittorrent、待发送与代理网络" },
  { id: "sources", label: "采集与筛选", hint: "来源抓取、JavDB、下载记录与查重" },
  { id: "intelligence", label: "评分与信息", hint: "评分、翻译与种子库显示" },
  { id: "maintenance", label: "数据与维护", hint: "数据用量、备份恢复点、完整性、翻译覆盖与候补" },
  { id: "security", label: "账号与安全", hint: "登录账号与访问控制" },
];

export function SettingsNav({
  active,
  onChange,
  dirty,
}: {
  active: SettingsGroupId;
  onChange: (id: SettingsGroupId) => void;
  dirty: Record<SettingsGroupId, boolean>;
}) {
  return (
    <nav className="settings-nav" aria-label="设置分组">
      {SETTINGS_GROUPS.map((group) => (
        <button
          key={group.id}
          type="button"
          className={`cat-chip${active === group.id ? " active" : ""}`}
          aria-current={active === group.id ? "page" : undefined}
          title={group.hint}
          onClick={() => onChange(group.id)}
        >
          <span>{group.label}</span>
          {dirty[group.id] ? <span className="settings-dirty-dot" aria-label="有未保存修改" /> : null}
        </button>
      ))}
    </nav>
  );
}
