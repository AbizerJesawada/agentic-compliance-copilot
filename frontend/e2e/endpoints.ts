// Dedicated fixture ports: never attach browser tests to a user's existing servers.
function fixturePort(name: string, fallback: number): number {
  const raw = process.env[name];
  const value = raw === undefined ? fallback : Number(raw);
  if (!Number.isInteger(value) || value < 1 || value > 65535) throw new Error(`${name} must be a valid TCP port.`);
  return value;
}
export const API_PORT = fixturePort("COMPLIANCE_E2E_API_PORT", 8019);
export const WEB_PORT = fixturePort("COMPLIANCE_E2E_WEB_PORT", 3019);
export const API_URL = `http://127.0.0.1:${API_PORT}`;
export const WEB_URL = `http://127.0.0.1:${WEB_PORT}`;
export const API_GLOB = `${API_URL}/**`;
