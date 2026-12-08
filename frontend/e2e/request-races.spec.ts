import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "./endpoints";

type Pending = { signal?: AbortSignal | null; release: () => void };
declare global {
  interface Window {
    pendingApi: Record<string, Pending>;
    feedbackBody?: { session_id: string; query: string; helpful: boolean };
  }
}

// Model work that can complete even after cancellation (e.g. buffered JSON).
// Releasing a response explicitly makes the order deterministic without sleeps.
async function mockApi(page: Page) {
  await page.addInitScript(base => {
    window.pendingApi = {};
    const fetchOriginal = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input.toString(), location.href);
      if (url.origin !== base) return fetchOriginal(input, init);
      const path = url.pathname;
      const payload = typeof init?.body === "string" ? JSON.parse(init.body) : {};
      const ids = ["alpha", "beta"];
      let key: string | undefined;
      let body: unknown = {};
      if (path === "/documents/auth/me") body = { user: { username: "tester", role: "analyst" } };
      if (path === "/documents/assistant/sessions") body = { sessions: ids.map(id => ({ session_id: id, title: `Session ${id}`, message_count: 1 })) };
      if (path.startsWith("/documents/assistant/sessions/")) {
        const id = path.split("/").at(-1);
        if (id === "alpha") key = "open";
        body = { session_id: id, messages: [{ role: "assistant", content: `Archived ${id}`, created_at: "1" }] };
      }
      if (path === "/documents/assistant/query") {
        if (payload.query.startsWith("slow")) key = payload.query;
        body = { query: payload.query, session_id: "server-origin", selected_workflow: "qa", routing_reason: "test", result: { answer: `Answer for ${payload.query}` } };
      }
      if (path === "/documents/assistant/feedback") { window.feedbackBody = payload; key = "feedback"; }
      if (path === "/documents") body = { documents: ids.map(id => ({ id, original_filename: `${id}.txt`, size_bytes: 8, character_count: 8, status: "indexed" })) };
      if (path.endsWith("/content")) {
        const id = path.split("/").at(-2);
        if (id === "alpha") key = "preview";
        body = { content: `${id} evidence` };
      }
      if (key) {
        const name = key;
        await new Promise<void>(release => { window.pendingApi[name] = { signal: init?.signal, release }; });
      }
      return Response.json(body);
    };
  }, API_URL);
}

async function pending(page: Page, name: string) {
  await expect.poll(() => page.evaluate(k => Boolean(window.pendingApi[k]), name)).toBe(true);
}

async function releaseCancelled(page: Page, name: string) {
  expect(await page.evaluate(async k => {
    const request = window.pendingApi[k];
    request.release();
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    return request.signal?.aborted;
  }, name)).toBe(true);
}

async function ask(page: Page, query: string) {
  // History buttons appear only after hydration and the client-side fetch.
  await expect(page.getByRole("button", { name: /Session beta/ })).toBeVisible();
  await page.getByLabel("Compliance question").fill(query);
  await page.getByTitle("Send question").click();
}

test.beforeEach(async ({ page }) => { await mockApi(page); });

test("new and saved conversations reject delayed replies and preserve the newer loading state", async ({ page }) => {
  await page.goto("/");
  await ask(page, "slow old");
  await pending(page, "slow old");
  await page.getByRole("button", { name: "New conversation" }).click();
  await ask(page, "slow current");
  await pending(page, "slow current");
  await releaseCancelled(page, "slow old");
  await expect(page.getByText("Answer for slow old", { exact: true })).toHaveCount(0);
  await page.getByLabel("Compliance question").fill("another question");
  await expect(page.getByTitle("Send question")).toBeDisabled();
  await page.getByRole("button", { name: /Session beta/ }).click();
  await expect(page.getByText("Archived beta")).toBeVisible();
  await releaseCancelled(page, "slow current");
  await expect(page.getByText("Answer for slow current", { exact: true })).toHaveCount(0);
  await expect(page.getByText("WAS THIS ANSWER HELPFUL?")).toHaveCount(0);
});

test("a delayed session open cannot replace a new conversation", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /Session alpha/ }).click();
  await pending(page, "open");
  await page.getByRole("button", { name: "New conversation" }).click();
  await releaseCancelled(page, "open");
  await expect(page.getByText(/New conversation started/)).toBeVisible();
  await expect(page.getByText("Archived alpha")).toHaveCount(0);
});

test("feedback uses its answer's origin and cannot update a newer answer", async ({ page }) => {
  await page.goto("/");
  await ask(page, "first");
  await page.getByRole("button", { name: "Yes", exact: true }).click();
  await pending(page, "feedback");
  expect(await page.evaluate(() => window.feedbackBody)).toEqual({ session_id: "server-origin", query: "first", helpful: true });
  await page.getByRole("button", { name: "New conversation" }).click();
  await ask(page, "second");
  await expect(page.getByText("Answer for second")).toBeVisible();
  await releaseCancelled(page, "feedback");
  await expect(page.getByText("Marked as helpful.")).toHaveCount(0);
});

test("closing and reopening a preview cannot put old text under a new filename", async ({ page }) => {
  await page.goto("/documents");
  const previews = page.getByTitle("Preview document");
  await previews.nth(0).click();
  await pending(page, "preview");
  await page.getByRole("button", { name: "Close preview" }).click();
  await previews.nth(1).click();
  await expect(page.getByText("beta evidence")).toBeVisible();
  await releaseCancelled(page, "preview");
  await expect(page.getByText("beta evidence")).toBeVisible();
  await expect(page.getByText("alpha evidence")).toHaveCount(0);
});
