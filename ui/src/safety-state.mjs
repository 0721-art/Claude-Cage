export function isSafetyCheckMessage(message) {
  return typeof message === "string" && /关键(?:检查|检测)(?:尚未|未|失败|证据不完整)|完成关键检查|外网(?:未放行|保持关闭)|浏览器配置检查未通过/.test(message);
}

// Short status-bar label while egress is closed. Exit confirmation stays the
// label only when the failure is not a browser check or a memory wait.
export function exitStatusLabel(status) {
  const gate = status?.safety?.gate;
  if (!status?.network_error && gate?.mode !== "closed") return "";
  const text = [
    status?.network_interruption?.recovery_status,
    status?.network_error,
    status?.network_interruption?.reason,
    status?.safety?.error,
    gate?.reason,
  ].filter(Boolean).join("\n");
  if (text.includes("客机和主机内存")) return "等待客机和主机内存缓解";
  if (text.includes("客机内存")) return "等待客机内存缓解";
  if (text.includes("主机内存")) return "等待主机内存缓解";
  if (text.includes("内存压力")) return "等待内存缓解";
  if (text.includes("浏览器时区") || text.includes("浏览器检查失败") || text.includes("浏览器配置"))
    return "浏览器检查未通过";
  return "";
}

export function networkState(status, now = Date.now()) {
  if (!status?.vm_running) return { mode: "stopped", label: "环境已停止" };
  const gate = status.safety?.gate;
  if (!gate) return { mode: "unknown", label: "外网状态待确认" };
  const until = Date.parse(gate.until);
  if (gate.mode === "open" && Number.isFinite(until) && until > now)
    return { mode: "open", label: "外网已放行" };
  if (gate.mode === "checking" && Number.isFinite(until) && until > now)
    return { mode: "checking", label: "正在检查" };
  if (gate.mode === "closed" || (Number.isFinite(until) && until <= now))
    return { mode: "closed", label: "外网已关闭" };
  return { mode: "unknown", label: "外网状态待确认" };
}

export function canonicalExitPolicy(value = {}) {
  return {
    mode: value.mode || "dynamic",
    scope: value.scope || "country",
    ip: (value.ip || "").trim(),
    country_code: (value.country_code || "").trim().toUpperCase(),
    region: (value.region || "").trim().replace(/\s+/g, " "),
    city: (value.city || "").trim().replace(/\s+/g, " "),
  };
}

export function reportForSharing(report) {
  return {
    policy: report.policy,
    created_at: report.created_at,
    checks: report.checks,
    scope: "采样与运行时策略检查；不代表平台账号资格或完整虚拟化审计",
  };
}

export function isGuestLocalURL(value) {
  if (value === "about:blank") return true;
  try {
    const url = new URL(value);
    return (
      ["http:", "https:"].includes(url.protocol) &&
      ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)
    );
  } catch {
    return false;
  }
}
