let revision = 0;
export function getSessionRevision() { return revision; }

export type StoredUser = { username: string; role: "analyst" | "reviewer" | "admin" };

export function validateUser(value: unknown): StoredUser | null {
  if (!value || typeof value !== "object") return null;
  const user = value as Record<string, unknown>;
  return typeof user.username === "string" && user.username.trim().length > 0 &&
    user.username.length <= 200 && ["analyst", "reviewer", "admin"].includes(String(user.role))
    ? { username: user.username, role: user.role as StoredUser["role"] } : null;
}

export function getUserSnapshot(): string | null {
  try { return typeof window === "undefined" ? null : window.localStorage.getItem("cc_user"); }
  catch { return null; }
}

export function getStoredUser(): StoredUser | null {
  try { return validateUser(JSON.parse(getUserSnapshot() ?? "null")); }
  catch { return null; }
}

// Display hints only. Every permission must be enforced by the API.
export function setStoredUser(value: unknown): void {
  if (typeof window === "undefined") return;
  revision++;
  const user = validateUser(value);
  try {
    window.localStorage.removeItem("cc_token");
    if (user) window.localStorage.setItem("cc_user", JSON.stringify(user));
    else window.localStorage.removeItem("cc_user");
  } catch { /* Storage may be disabled; cookie authentication still works. */ }
  window.dispatchEvent(new Event("compliance-login"));
}

export function subscribeToUser(callback: () => void) {
  window.addEventListener("storage", callback);
  window.addEventListener("compliance-login", callback);
  return () => {
    window.removeEventListener("storage", callback);
    window.removeEventListener("compliance-login", callback);
  };
}
