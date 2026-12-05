import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api-client";

/** Settings (§12.1): 模型/执行后端/审计。密钥永不回显。 */
export default function SettingsPage() {
  const { data: models } = useQuery({
    queryKey: ["model-profiles"],
    queryFn: () => api.get<any[]>("/settings/model-profiles"),
  });
  const { data: execs } = useQuery({
    queryKey: ["exec-profiles"],
    queryFn: () => api.get<any[]>("/settings/execution-profiles"),
  });
  const { data: me } = useQuery({
    queryKey: ["me"],
    queryFn: () => api.get<any>("/auth/me"),
  });

  return (
    <div>
      <h1>设置</h1>
      <p className="sub">配置通过环境变量 / .env 管理；秘密只进不出（不回显、不进 Prompt）。</p>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>当前身份</h2>
        <div>{me?.display_name}（{me?.email}） · 角色 {me?.role}</div>
        <div className="muted">工作区：{me?.workspace_name}</div>
      </div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>模型档案</h2>
        {models?.map((m: any) => (
          <div key={m.id} style={{ padding: "6px 0", borderBottom: "1px solid var(--line)" }}>
            <strong>{m.name}</strong> <span className="tag dim">{m.provider}</span>
            {m.is_default && <span className="tag ok">默认</span>}
            <div className="muted mono" style={{ fontSize: 12 }}>
              {m.model_name} · data_policy: {m.capabilities?.data_policy ?? "?"}
            </div>
          </div>
        ))}
        <p className="muted" style={{ marginTop: 8 }}>
          离线默认 local_stub（确定性规则提供器，仅用于开发/测试）。
          配置 DEFAULT_MODEL_PROVIDER=openai_compatible + MODEL_API_BASE_URL/MODEL_API_KEY
          后切换为真实模型。
        </p>
      </div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>执行后端</h2>
        {execs?.map((e: any) => (
          <div key={e.id} style={{ padding: "6px 0", borderBottom: "1px solid var(--line)" }}>
            <strong>{e.name}</strong>
            <span className={`tag ${e.enabled ? "ok" : "dim"}`}>{e.enabled ? "启用" : "未启用"}</span>
            <div className="muted mono" style={{ fontSize: 12 }}>{JSON.stringify(e.config)}</div>
          </div>
        ))}
      </div>
    </div>
  );
}
