import { expect, test, type Page } from "@playwright/test";
import { API_GLOB, API_URL, WEB_URL } from "./endpoints";

const record = (kind: string, data: Record<string, unknown>, owner = "creator") => ({ id: "record-1", kind, owner, revision: 3, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", data });
async function mockApi(page: Page, overrides: (path: string, method: string, body: Record<string, unknown>) => unknown = () => undefined, role = "reviewer") {
  await page.route(API_GLOB, async route => {
    const method = route.request().method(), path = new URL(route.request().url()).pathname;
    let body: unknown = {};
    if (method !== "OPTIONS") {
      expect(route.request().headers().authorization).toBeUndefined();
      body = overrides(path, method, method === "POST" ? route.request().postDataJSON() : {}) ?? (
        path === "/documents/auth/me" ? { user: { username: "reviewer", role } } :
        path === "/documents" ? { documents: [{ id: "doc-1", original_filename: "evidence.csv" }] } :
        path === "/health" ? { status: "ok", version: "test" } : path === "/ready" ? { environment: "test" } : { records: [] });
    }
    await route.fulfill({ json: body, headers: { "Access-Control-Allow-Origin": WEB_URL, "Access-Control-Allow-Credentials": "true", "Access-Control-Allow-Headers": "content-type", "Access-Control-Allow-Methods": "GET,POST,OPTIONS" } });
  });
  await page.goto("/assurance");
  await expect(page.getByText("reviewer", { exact: true }).first()).toBeVisible();
}

test("live collection uses server credentials and labels imported evidence unverified", async ({ page }) => {
  await mockApi(page, (path, method, body) => {
    if (path === "/live-evidence/runs") return { records: [record("live_evidence", { source_type: "imported_unverified", checks: [{ status: "unknown" }] })] };
    if (path === "/live-evidence/collect" && method === "POST") {
      expect(body).toEqual({ repository: "org/service", branch: "main", period_start: "2026-11-01T00:00:00.000Z", period_end: "2026-12-01T00:00:00.000Z", required_approvals: 2 });
      return record("live_evidence", {});
    }
  });
  await expect(page.getByText("Demo / imported unverified — not live verification")).toBeVisible();
  await expect(page.getByLabel(/token/i)).toHaveCount(0);
  await page.getByLabel("GitHub repository (owner/name)").fill("org/service");
  await page.getByLabel("Period start (with timezone)").fill("2026-11-01T00:00:00Z");
  await page.getByLabel("Period end (with timezone)").fill("2026-12-01T00:00:00Z");
  await page.getByRole("button", { name: "Collect live evidence", exact: true }).click();
  await expect(page.getByText(/Saved. Refresh/)).toBeVisible();
});

test("exceptions display compensation and expiry and submit expected revision", async ({ page }) => {
  let decided = false;
  await mockApi(page, (path, method, body) => {
    if (path === "/exceptions") return { records: [record("exception", { status: "pending_review", expires_on: "2026-12-31", compensating_control: "Manual daily review" })] };
    if (path === "/exceptions/record-1/approve" && method === "POST") { expect(body).toEqual({ note: "Risk accepted", expected_revision: 3 }); decided = true; return record("exception", { status: "approved" }); }
  });
  await page.getByRole("tab", { name: "Exceptions", exact: true }).click();
  await expect(page.getByText(/Expiry: 2026-12-31/)).toBeVisible();
  await expect(page.getByText(/Manual daily review/)).toBeVisible();
  await page.getByLabel("Decision rationale").fill("Risk accepted");
  await page.getByRole("button", { name: "Decide revision 3" }).click();
  await expect.poll(() => decided).toBe(true);
});

test("historical replay validates timezone and shows policy timeline", async ({ page }) => {
  await mockApi(page, (path, method, body) => {
    if (path === "/compliance-replay/policies") return { records: [record("policy", { valid_from: "2026-01-01", valid_until: "2026-12-31", series_key: "security" })] };
    if (path === "/compliance-replay" && method === "POST") { expect(body).toEqual({ as_of: "2026-11-01", scope: "service", known_at: "2026-11-02T00:00:00.000Z" }); return record("replay", { status: "unknown" }); }
  });
  await page.getByRole("tab", { name: "Historical replay", exact: true }).click();
  await expect(page.getByText("2026-01-01 → 2026-12-31")).toBeVisible();
  await page.getByLabel("As-of date").fill("2026-11-01");
  await page.getByLabel("Replay scope", { exact: true }).fill("service");
  await page.getByLabel("Known-at timestamp (optional, with timezone)").fill("2026-11-02T00:00");
  await page.getByRole("button", { name: "Run historical replay" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "explicit timezone" })).toBeVisible();
  await page.getByLabel("Known-at timestamp (optional, with timezone)").fill("2026-11-02T00:00:00Z");
  await page.getByRole("button", { name: "Run historical replay" }).click();
  await expect(page.getByText(/Saved. Refresh/)).toBeVisible();
});

test("auditor preview is redacted before independent publication and secret is copy-only", async ({ page }) => {
  await mockApi(page, (path, method, body) => {
    if (path === "/auditor-room") return { records: [record("audit_room", { status: "draft", items: [{ redacted_text: "Contact [REDACTED]", original_text: "private@example.com" }] })] };
    if (path === "/auditor-room/record-1/publish" && method === "POST") { expect(body.expected_revision).toBe(3); return { record: record("audit_room", { status: "published" }), token: "one-time-secret" }; }
  });
  await page.getByRole("tab", { name: "Auditor room", exact: true }).click();
  await expect(page.getByText("Contact [REDACTED]", { exact: true })).toBeVisible();
  await expect(page.getByText("private@example.com", { exact: true })).toHaveCount(0);
  await page.getByLabel("Publication review note").fill("Redactions inspected");
  await page.getByRole("checkbox", { name: "I inspected the redacted public preview." }).check();
  await page.getByRole("button", { name: "Approve redactions and publish" }).click();
  await expect(page.getByRole("button", { name: "Copy access link intentionally" })).toBeVisible();
  expect(await page.locator("body").innerText()).not.toContain("one-time-secret");
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain("one-time-secret");
  await expect(page.locator('a[href*="one-time-secret"]')).toHaveCount(0);
});

test("vendor promise metric strips unrelated fields and evaluations are not certification", async ({ page }) => {
  let created = false;
  await mockApi(page, (path, method, body) => {
    if (path === "/vendor-promises" && method === "POST") { expect(body.threshold_hours).toBe(4); expect(body.due_at).toBeUndefined(); expect(body.contract_document_id).toBe("doc-1"); created = true; return record("vendor_promise", { status: "pending_review" }); }
    if (path === "/vendor-promises/evaluations") return { records: [record("vendor_evaluation", { provenance: "imported_unverified", totals: { passed: 1, failed: 0 } })] };
  });
  await page.getByRole("tab", { name: "Vendor promises", exact: true }).click();
  await page.getByLabel("Vendor name").fill("Acme");
  await page.getByLabel("Promise title").fill("Support response");
  await page.getByLabel("Scope", { exact: true }).fill("service");
  await page.getByLabel("Maximum hours").fill("4");
  await page.getByLabel("Contract document").selectOption("doc-1");
  await page.getByLabel("Exact contract quote (private)").fill("Respond in 4 hours");
  await page.getByRole("button", { name: "Create promise draft" }).click();
  await expect.poll(() => created).toBe(true);
  await expect(page.getByText("Imported / unverified · deterministic assessment, not certification")).toBeVisible();
});

test("creator cannot self-approve even when admin; records can fail and retry", async ({ page }) => {
  await mockApi(page, path => path === "/exceptions" ? { records: [record("exception", { status: "pending_review" }, "reviewer")] } : undefined, "admin");
  await page.getByRole("tab", { name: "Exceptions", exact: true }).click();
  await expect(page.getByText(/no self-approval/)).toBeVisible();
  await expect(page.getByRole("button", { name: /Decide revision/ })).toHaveCount(0);
  await page.route(`${API_URL}/exceptions`, route => route.fulfill({ status: 503, json: { detail: "Temporarily unavailable" }, headers: { "Access-Control-Allow-Origin": WEB_URL, "Access-Control-Allow-Credentials": "true" } }));
  await page.getByRole("button", { name: "Refresh records" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Temporarily unavailable" })).toBeVisible();
});

test("empty records are guided and in-flight loading can be cancelled", async ({ page }) => {
  await mockApi(page);
  await expect(page.getByText("No records yet. Start with the guided form above.")).toBeVisible();
  await page.route(`${API_URL}/exceptions`, async route => {
    await route.fulfill({ status: 200, json: { records: [] }, headers: { "Access-Control-Allow-Origin": WEB_URL, "Access-Control-Allow-Credentials": "true" } });
  });
  // Delay only the response using Playwright's controlled clock-free route hold.
  let release: (() => void) | undefined;
  const held = new Promise<void>(resolve => { release = resolve; });
  await page.route(`${API_URL}/exceptions`, async route => {
    await held;
    await route.fulfill({ json: { records: [] }, headers: { "Access-Control-Allow-Origin": WEB_URL, "Access-Control-Allow-Credentials": "true" } }).catch(() => {});
  });
  await page.getByRole("tab", { name: "Exceptions", exact: true }).click();
  await expect(page.getByText("Loading records…")).toBeVisible();
  await page.getByRole("button", { name: "Cancel loading" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Loading cancelled" })).toBeVisible();
  release?.();
});

test("public fragment is cleared before request, never leaks to network/storage and renders inert plain text", async ({ page, context }) => {
  const secret = "fragment-only-secret";
  await context.addCookies([{ name: "private-session", value: "must-not-be-sent", domain: "127.0.0.1", path: "/" }]);
  const networkUrls: string[] = [];
  page.on("request", request => networkUrls.push(request.url()));
  let publicCalls = 0;
  await page.route(API_GLOB, async route => {
    if (route.request().method() === "OPTIONS") { await route.fulfill({ headers: { "Access-Control-Allow-Origin": WEB_URL, "Access-Control-Allow-Headers": "authorization" } }); return; }
    expect(new URL(route.request().url()).pathname).toBe("/auditor-room/public/room-1");
    expect(await page.evaluate(() => location.hash)).toBe("");
    expect(route.request().headers().authorization).toBe(`Bearer ${secret}`);
    expect(route.request().headers().cookie).toBeUndefined();
    expect(route.request().headers().referer).toBeUndefined();
    publicCalls++;
    await route.fulfill({ json: { label: "Manual redaction approved", items: [{ title: "Evidence 1", text: '<img src=x onerror="window.pwned=1"> https://evil.example', source_sha256: "abc123" }], original_text: "PRIVATE ORIGINAL MUST NOT RENDER", token: "not-rendered" }, headers: { "Access-Control-Allow-Origin": WEB_URL } });
  });
  await page.goto(`/auditor-room/access#id=room-1&token=${secret}`);
  await expect(page.getByText("Manual redaction approved", { exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/auditor-room\/access$/);
  await expect(page.locator("img, a")).toHaveCount(0);
  await expect(page.getByText(/PRIVATE ORIGINAL/)).toHaveCount(0);
  expect(await page.evaluate(() => ({ local: JSON.stringify(localStorage), session: JSON.stringify(sessionStorage), pwned: "pwned" in window }))).toEqual({ local: "{}", session: "{}", pwned: false });
  expect(networkUrls.every(url => !url.includes(secret))).toBe(true);
  expect(publicCalls).toBe(1);
});

test("public query credentials are rejected without API calls", async ({ page }) => {
  let calls = 0;
  await page.route(API_GLOB, route => { calls++; return route.abort(); });
  await page.goto("/auditor-room/access?id=room-1&token=query-secret");
  await expect(page.getByRole("alert").filter({ hasText: "Query-string credentials are not accepted" })).toBeVisible();
  await expect(page).toHaveURL(/\/auditor-room\/access$/);
  expect(calls).toBe(0);
});
