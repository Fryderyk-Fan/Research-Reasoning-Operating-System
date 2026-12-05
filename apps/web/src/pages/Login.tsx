import { useState } from "react";
import { api, setToken } from "../lib/api-client";

export default function Login({ onLogin }: { onLogin: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [mode, setMode] = useState<"login" | "register">("login");
  const [error, setError] = useState("");

  const submit = async () => {
    setError("");
    try {
      const resp = await api.post<{ access_token: string }>(
        `/auth/${mode}`,
        mode === "register"
          ? { email, password, display_name: email.split("@")[0] }
          : { email, password },
      );
      setToken(resp.access_token);
      onLogin();
    } catch (e: any) {
      setError(e.apiError?.message ?? e.message);
    }
  };

  return (
    <div style={{ maxWidth: 380, margin: "12vh auto" }}>
      <div className="panel">
        <h1>ResearchOS</h1>
        <p className="sub">以科学推理为核心的科研 Agent 工作台</p>
        {error && <div className="error-box" role="alert">{error}</div>}
        <label>邮箱</label>
        <input value={email} onChange={(e) => setEmail(e.target.value)} type="email" />
        <label>密码（至少 8 位）</label>
        <input
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          type="password"
        />
        <div style={{ marginTop: 16, display: "flex", gap: 8 }}>
          <button className="primary" onClick={submit}>
            {mode === "login" ? "登录" : "注册并创建工作区"}
          </button>
          <button onClick={() => setMode(mode === "login" ? "register" : "login")}>
            {mode === "login" ? "没有账户？注册" : "已有账户？登录"}
          </button>
        </div>
      </div>
    </div>
  );
}
