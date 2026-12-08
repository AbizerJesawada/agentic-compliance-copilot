import { expect, test } from "@playwright/test";
import { API_URL, WEB_URL } from "./endpoints";

// Unlike session.spec.ts, this test uses a disposable real FastAPI server.
test("real browser sends HttpOnly session cookie and logout revokes it", async ({ page, context }) => {
  test.skip(process.env.COMPLIANCE_REAL_BROWSER_TESTS !== "1", "Enable the disposable real backend fixture");
  await page.goto("/login");
  await page.getByLabel("Username", { exact: true }).fill("browser-reviewer");
  await page.getByLabel("Password", { exact: true }).fill("browser-only-synthetic-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(`${WEB_URL}/`);
  await expect(page.getByRole("button", { name: "Sign out", exact: true })).toBeVisible();

  const cookie = (await context.cookies(API_URL)).find(item => item.name === "compliance_session");
  expect(cookie).toBeDefined();
  expect(cookie!.httpOnly).toBe(true);
  expect(cookie!.sameSite).toBe("Lax");
  expect(await page.evaluate(() => document.cookie)).not.toContain("compliance_session");
  expect(await page.evaluate(() => localStorage.getItem("cc_token"))).toBeNull();
  const me = await page.evaluate(async apiUrl => {
    const response = await fetch(`${apiUrl}/documents/auth/me`, { credentials: "include" });
    return { status: response.status, body: await response.json() };
  }, API_URL);
  expect(me.status).toBe(200);
  expect(me.body.user.username).toBe("browser-reviewer");

  const csrf = await context.request.post(`${API_URL}/documents/assistant/feedback`, {
    headers: { Origin: "http://untrusted.invalid" }, data: { query: "A synthetic question", helpful: true },
  });
  expect(csrf.status()).toBe(403);
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
  const replay = await context.request.get(`${API_URL}/documents/auth/me`, {
    headers: { Authorization: `Bearer ${cookie!.value}` },
  });
  expect(replay.status()).toBe(401);
});
