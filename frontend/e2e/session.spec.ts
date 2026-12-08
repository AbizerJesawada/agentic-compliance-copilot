import { expect, test } from "@playwright/test";
import { API_GLOB, WEB_URL } from "./endpoints";

test("cookie login, reactive navigation, no bearer persistence, server logout", async ({ page }) => {
  let authenticated = false;
  let logoutCalls = 0;
  await page.route(API_GLOB, async route => {
    const path = new URL(route.request().url()).pathname;
    let status = 200;
    let body: unknown = {};
    if (route.request().method() === "OPTIONS") { /* Preflight is fulfilled below. */ }
    else if (path === "/documents/auth/login") {
      authenticated = true;
      body = { token: "legacy-token-must-never-be-stored", user: { username: "alice", role: "reviewer" } };
    } else if (path === "/documents/auth/logout") {
      authenticated = false;
      logoutCalls++;
      body = { ok: true };
    } else if (path === "/documents/auth/me") {
      status = authenticated ? 200 : 401;
      body = authenticated ? { user: { username: "alice", role: "reviewer" } } : { detail: "Not authenticated" };
    } else if (path === "/health") body = { status: "ok", version: "test" };
    else if (path === "/ready") body = { status: "ready", environment: "test", checked: {} };
    else if (path === "/agent/runs") body = { runs: [] };
    else body = { sessions: [], documents: [] };
    expect(route.request().headers().authorization).toBeUndefined();
    await route.fulfill({ status, json: body, headers: {
      "Access-Control-Allow-Origin": WEB_URL,
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type",
      "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
    } });
  });
  await page.goto("/login");
  await page.evaluate(() => localStorage.setItem("cc_token", "stale-bearer"));
  await page.getByLabel("Username", { exact: true }).fill("alice");
  await page.getByLabel("Password", { exact: true }).fill("password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(`${WEB_URL}/`);
  await expect(page.getByRole("button", { name: "Sign out", exact: true })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("cc_token"))).toBeNull();
  await page.goto("/agent");
  await expect(page.getByText("alice", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Evidence investigations", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(logoutCalls).toBe(1);
  expect(await page.evaluate(() => localStorage.getItem("cc_user"))).toBeNull();
});

test("queued upload shows durable failure and allows retry", async ({ page }) => {
  let retried = false;
  const result = {
    message: "Document indexed", original_filename: "evidence.txt", size_bytes: 8,
    character_count: 8, extracted_text_path: "", text_preview: "evidence", extraction_warning: null,
    recommended_strategy: { chunking_method: "recursive", reason: "test", ocr_required: false },
  };
  await page.route(API_GLOB, async route => {
    const path = new URL(route.request().url()).pathname;
    let status = 200;
    let body: unknown = {};
    const failed = { id: "job-1", status: "failed", stage: "indexing", error: "Index unavailable", result: null, attempts: 1 };
    if (route.request().method() === "OPTIONS") { /* Preflight. */ }
    else if (path === "/documents/auth/me") body = { user: { username: "alice", role: "analyst" } };
    else if (path === "/documents/upload") {
      expect(route.request().url()).toContain("defer_processing=true");
      status = 202;
      body = { job: { ...failed, status: "queued", stage: "queued", error: null } };
    } else if (path === "/documents/jobs/job-1/retry") { retried = true; body = result; }
    else if (path === "/documents/jobs/job-1") body = retried ? { ...failed, status: "completed", stage: "completed", error: null, result, attempts: 2 } : failed;
    else if (path === "/health") body = { version: "test" };
    else if (path === "/ready") body = { environment: "test" };
    await route.fulfill({ status, json: body, headers: {
      "Access-Control-Allow-Origin": WEB_URL, "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type", "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
    } });
  });
  await page.goto("/upload");
  await page.getByRole("checkbox", { name: /Queue processing/ }).check();
  await page.locator('input[type="file"]').setInputFiles({ name: "evidence.txt", mimeType: "text/plain", buffer: Buffer.from("evidence") });
  await page.getByRole("button", { name: "Upload document", exact: true }).click();
  await expect(page.getByRole("region", { name: "Document processing job" })).toContainText("Index unavailable");
  await page.getByRole("button", { name: "Retry failed job" }).click();
  await expect(page.getByText("Document indexed", { exact: true })).toBeVisible();
  expect(retried).toBe(true);
});

test("login failure is accessible and leaves no bearer", async ({ page }) => {
  await page.route(API_GLOB, async route => {
    await route.fulfill({ status: route.request().method() === "OPTIONS" ? 200 : 401, json: { detail: "Invalid credentials" }, headers: {
      "Access-Control-Allow-Origin": WEB_URL, "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Headers": "content-type", "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
    } });
  });
  await page.goto("/login");
  await page.getByLabel("Username", { exact: true }).fill("alice");
  await page.getByLabel("Password", { exact: true }).fill("wrong");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Invalid credentials" })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("cc_token"))).toBeNull();
});
