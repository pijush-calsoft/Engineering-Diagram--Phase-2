import { readFileSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";

async function runSample(page: Page, suffix: string): Promise<string> {
  const samples: string[] = await (await page.request.get("/api/samples")).json();
  const name = samples.find((s) => s.endsWith(suffix));
  expect(name, `a ${suffix} sample`).toBeTruthy();
  await page.goto("/");
  await page.getByLabel("Sample").selectOption(name!);
  await page.getByRole("button", { name: "Run sample" }).click();
  await expect(page.getByLabel(/^8\. Insight report: Done/)).toBeVisible();
  return name!;
}

test("a DXF sample runs through the pipeline and its features trace to the drawing", async ({ page }) => {
  const name = await runSample(page, ".dxf");
  await expect(page.getByRole("button", { name: new RegExp(name.replace(".", "\\.")) })).toBeVisible();
  const sheet = page.getByRole("img", { name: /Drawing as read by the parser/ });
  await expect(sheet.locator(".ent-line").first()).toBeAttached();
  const markers = sheet.locator(".feature-mark");
  expect(await markers.count()).toBeGreaterThan(0);

  // A feature marker on the drawing selects the same feature in the panel and traces its source.
  await markers.first().click();
  await expect(page.locator(".feature.is-selected")).toHaveCount(1);
  expect(await sheet.locator(".ent.traced").count()).toBeGreaterThan(0);

  // Selecting a parameter in the panel traces its dimension on the drawing.
  await page.locator(".params .param").first().click();
  await expect(page.locator(".params .param[aria-pressed=true]")).toHaveCount(1);
  expect(await sheet.locator(".ent.traced").count()).toBeGreaterThan(0);
});

test("zoom and layer switches change the drawing view", async ({ page }) => {
  await runSample(page, ".dxf");
  const sheet = page.getByRole("img", { name: /Drawing as read by the parser/ });
  await expect(page.locator(".zoom-level")).toHaveText("100%");
  await page.getByRole("button", { name: "Zoom in" }).click();
  await expect(page.locator(".zoom-level")).toHaveText("125%");
  await page.getByRole("button", { name: "Fit" }).click();
  await expect(page.locator(".zoom-level")).toHaveText("100%");

  expect(await sheet.locator(".ent-dimension").count()).toBeGreaterThan(0);
  await page.getByRole("button", { name: /^Dimensions/ }).click();
  await expect(sheet.locator(".ent-dimension")).toHaveCount(0);
  await page.getByRole("button", { name: /^Dimensions/ }).click();
  expect(await sheet.locator(".ent-dimension").count()).toBeGreaterThan(0);

  await page.getByRole("button", { name: "Title block" }).click();
  await expect(page.getByRole("table", { name: "Title block" })).toHaveCount(0);
});

test("a STEP model opens in the 3D viewer and a hole highlights", async ({ page }) => {
  const meshReply = page.waitForResponse((r) => r.url().includes("/mesh") && r.status() === 200);
  await runSample(page, ".step");
  await meshReply;
  await expect(page.locator(".viewer3d canvas")).toBeVisible();
  await expect(page.getByText(/triangles, \d+ named faces/)).toBeVisible();
  const hole = page.locator(".hole-list .param").first();
  await hole.click();
  await expect(hole).toHaveAttribute("aria-pressed", "true");
});

test("the runs list reopens an earlier run", async ({ page }) => {
  const first = await runSample(page, ".dxf");
  await runSample(page, ".step");
  await page.getByRole("button", { name: new RegExp(first.replace(".", "\\.")) }).first().click();
  await expect(page.getByRole("img", { name: /Drawing as read by the parser/ })).toBeVisible();
  await expect(page).toHaveURL(/\?run=run-/);
});

test("chat answers list their sources and a source traces to the drawing (mocked model)", async ({ page }) => {
  await page.route("**/api/chat", (route) =>
    route.fulfill({ json: { available: true, reason: null, model: "test-model" } }),
  );
  await page.route("**/api/runs/*/chat", async (route) => {
    const run = await (await page.request.get(page.url().replace(/.*\?run=/, "/api/runs/"))).json();
    const geometry = await (
      await page.request.get(`/api/artifact?uri=${encodeURIComponent(run.artifacts.find((a: { kind: string }) => a.kind === "geometry").uri)}`)
    ).json();
    const dim = geometry.entities.find((e: { kind: string }) => e.kind === "dimension");
    await route.fulfill({
      json: {
        answer: "The first dimension is shown on the drawing.",
        from_facts: true,
        citations: [{ id: "D1", text: "linear dimension", handles: [dim.locator.handle] }],
        flags: [],
        cost_usd: 0.001,
        input_tokens: 10,
        output_tokens: 5,
        facts: 3,
      },
    });
  });
  await runSample(page, ".dxf");
  await page.getByRole("tab", { name: "Ask about it" }).click();
  await page.getByRole("button", { name: "List the holes with their diameters." }).click();
  const cite = page.locator(".cite").first();
  await expect(cite).toBeVisible();
  await cite.click();
  await expect(cite).toHaveAttribute("aria-pressed", "true");
  expect(await page.locator(".ent.traced").count()).toBeGreaterThan(0);
});

test("an unreadable upload is refused with a clear message", async ({ page }) => {
  await page.goto("/");
  // The general upload input; the masthead also has a DXF-only input for floor plans.
  await page.locator('input[type="file"][accept*=".step"]').setInputFiles({ name: "notes.dxf", mimeType: "text/plain", buffer: Buffer.from("not a drawing") });
  await expect(page.getByRole("alert")).toContainText(/not|unsupported|recognised|type/i);
});

// --- Blocks 4 to 8 views without CalculiX -------------------------------------------------------
// The e2e server runs synthetic samples with no domain pack, so blocks 4 to 8 pass them through.
// These tests take a real DXF run (its drawing and design graph) and stub, in the browser, what a
// construction run adds: a domain pack, block 4's script, block 6's margin, block 7's envelope (a
// copy of a block 7 output for the synthetic base plate) and block 8's report. Test data, not results.

const ENVELOPE = JSON.parse(readFileSync(new URL("./fixtures/b7-envelope.json", import.meta.url), "utf-8"));
const STUB = "fabric://cleaned/e2e-stub";

type StubOptions = { stopAtB7?: boolean; stopped?: boolean };

async function stubDesignRun(page: Page, opts: StubOptions = {}): Promise<{ runId: string; handle: string }> {
  await runSample(page, ".dxf");
  const runId = new URL(page.url()).searchParams.get("run")!;
  // The strip shows block 8 done a moment before the server stops calling the run running.
  const fetchView = async () => (await page.request.get(`/api/runs/${runId}`)).json();
  await expect.poll(async () => (await fetchView()).running).toBe(false);
  const view = await fetchView();
  const geometryUri = view.artifacts.find((a: { kind: string }) => a.kind === "geometry").uri;
  const geometry = await (await page.request.get(`/api/artifact?uri=${encodeURIComponent(geometryUri)}`)).json();
  const dim = geometry.entities.find((e: { kind: string }) => e.kind === "dimension");
  const loc = (handle: string | null) => ({ ...dim.locator, handle });
  const docs: Record<string, unknown> = {
    [`${STUB}/cad_script.json`]: {
      language: "cadquery",
      code: "import cadquery as cq\n\nthickness = 15.0  # plate thickness\nlength = 580.0\nresult = cq.Workplane('XY').box(length, 290.0, thickness)\n",
      parameters: [
        { name: "thickness", value: 15, unit: "mm", comment: null, source: loc(dim.locator.handle) },
        { name: "length", value: 580, unit: "mm", comment: null, source: loc(null) },
      ],
    },
    [`${STUB}/margins.json`]: {
      margins: [
        {
          load_case_id: "BP-UPLIFT-ILLUSTRATIVE",
          allowable: 355,
          computed: 1000,
          margin: 0.355,
          solver_run_id: "ccx-test",
          governing_location: loc(null),
        },
      ],
    },
    [`${STUB}/envelope.json`]: ENVELOPE,
    [`${STUB}/report.json`]: {
      run_id: runId,
      sections: [{ key: "summary", text: "Stub summary for the console test.", claim_ids: [] }],
      claims: [],
    },
  };
  const artifacts = [
    ...view.artifacts,
    { id: "s1", block: "b4_generation", kind: "cad_script", uri: `${STUB}/cad_script.json` },
    { id: "s2", block: "b6_solvers", kind: "margins", uri: `${STUB}/margins.json` },
    { id: "s3", block: "b7_surrogate", kind: "envelope", uri: `${STUB}/envelope.json` },
    ...(opts.stopAtB7
      ? []
      : [
          { id: "s4", block: "b8_report", kind: "report", uri: `${STUB}/report.json` },
          { id: "s5", block: "b8_report", kind: "pdf", uri: `${STUB}/report.pdf` },
        ]),
  ];
  type Result = { block: string; status: string; metrics: Record<string, unknown>; flags: unknown[] };
  let results: Result[] = view.status.results.map((r: Result) =>
    r.block === "b8_report"
      ? {
          ...r,
          metrics: {
            claims: 0,
            claims_verified: 0,
            narrative: { source: "model", model: "test-model", accepted: ["summary"] },
            judge: { status: "ok", model: "test-judge", faithful: true, unsupported: [], score: 0.9 },
          },
        }
      : r,
  );
  let state = view.status.state;
  if (opts.stopAtB7) {
    const at = results.findIndex((r) => r.block === "b7_surrogate");
    results = results.slice(0, at);
    results.push({
      block: "b7_surrogate",
      status: "needs_review",
      metrics: {},
      flags: [
        {
          code: "SURROGATE_ERROR_ABOVE_TARGET",
          message: "BP-UPLIFT-ILLUSTRATIVE: hold-out error 6.3% is above the AC-P5-02 target of 5%",
          target: null,
          severity: "review",
        },
      ],
    });
    state = "awaiting_review";
  }
  if (opts.stopped) state = "stopped";
  const stubbed = {
    ...view,
    domain_pack: "construction",
    artifacts,
    status: { ...view.status, state, results, error: opts.stopped ? "RuntimeError: test stop" : null },
  };
  await page.route(
    (url) => url.pathname === `/api/runs/${runId}`,
    (route) => route.fulfill({ json: stubbed }),
  );
  await page.route(
    (url) => url.pathname === "/api/artifact" && (url.searchParams.get("uri") ?? "").startsWith(STUB),
    (route) => route.fulfill({ json: docs[new URL(route.request().url()).searchParams.get("uri")!] }),
  );
  await page.goto(`/?run=${runId}`);
  return { runId, handle: dim.locator.handle };
}

test("the design check shows the script, the failure envelope and the report (stubbed blocks 4 to 8)", async ({ page }) => {
  const { runId } = await stubDesignRun(page);
  await expect(page.getByRole("tab", { name: "Design check" })).toHaveAttribute("aria-selected", "true");

  // Script: read-only, and a parameter traces to its dimension on the drawing (AC-P6-06).
  const thickness = page.locator(".script-params .param", { hasText: "thickness" });
  await thickness.click();
  await expect(thickness).toHaveAttribute("aria-pressed", "true");
  expect(await page.locator(".ent.traced").count()).toBeGreaterThan(0);
  await expect(page.locator(".script-params .param", { hasText: "length" })).toBeDisabled();
  await page.getByText(/Script \(cadquery, \d+ lines, read-only\)/).click();
  await expect(page.locator(".code-line.is-hit").first()).toContainText("thickness");

  // Envelope: curve, band, DoE points, threshold, boundary, this run, and the figures.
  const chart = page.getByRole("img", { name: /Predicted margin against thickness/ });
  await expect(chart).toBeVisible();
  await expect(chart.locator(".env-pt")).toHaveCount(ENVELOPE.envelopes[0].points.length);
  await expect(chart.locator(".env-threshold")).toHaveCount(1);
  await expect(chart.locator(".env-boundary-band")).toHaveCount(1);
  await expect(chart.locator(".env-run text")).toContainText("this run 15");
  await expect(page.locator(".env-figures")).toContainText("6.3 %");
  await expect(page.locator(".env-figures")).toContainText("above it");
  await expect(page.locator(".env-figures")).toContainText(/6 of 6 checks inside the 90 % band/);
  await expect(page.getByText("illustrative load")).toBeVisible();
  await expect(page.locator(".env-sobol")).toContainText("thickness");
  await chart.hover({ position: { x: 40, y: 20 } });
  await expect(page.locator(".env-tip")).toContainText("predicted margin");

  // Report: PDF beside the DOCX, the narrative's model and the judge's verdict.
  await expect(page.getByRole("link", { name: "Download the report (PDF)" })).toHaveAttribute(
    "href",
    `/api/runs/${runId}/report.pdf`,
  );
  await expect(page.getByRole("link", { name: "Download the report (DOCX)" })).toBeVisible();
  await expect(page.locator(".judge")).toContainText("LLM judge: faithful to the template");
  await expect(page.locator(".narrative-note")).toContainText("rewritten by test-model");
});

test("a block 7 review stop is approvable from the design check (stubbed)", async ({ page }) => {
  const { runId } = await stubDesignRun(page, { stopAtB7: true });
  let body: unknown = null;
  await page.route(`**/api/runs/${runId}/review`, (route) => {
    body = route.request().postDataJSON();
    return route.fulfill({ json: { run_id: runId, decision: "approve" } });
  });
  const review = page.locator(".results > .review");
  await expect(review).toContainText("Surrogate");
  await expect(review).toContainText("hold-out error 6.3%");
  await page.locator("#signer").fill("structural engineer");
  await page.getByRole("button", { name: "Approve and continue" }).click();
  await expect
    .poll(() => body)
    .toEqual({ decision: "approve", reviewer: "structural engineer", block: "b7_surrogate" });
});

test("the audit trail lists lineage records, filters them and traces one to the drawing", async ({ page }) => {
  await runSample(page, ".dxf");
  const runId = new URL(page.url()).searchParams.get("run")!;
  await page.getByRole("tab", { name: "Audit trail" }).click();
  const rows = page.locator(".audit-table tbody tr");
  await expect(rows.first()).toBeVisible();
  const total = await rows.count();
  await page.getByLabel("Block", { exact: true }).selectOption({ label: "Interpretation" });
  await expect(page.locator(".audit").getByText(/^\d+ of \d+ records$/)).toBeVisible();
  expect(await rows.count()).toBeLessThan(total);
  await page.getByLabel("On the drawing only").check();
  const item = page.locator(".audit-item:not([disabled])").first();
  await item.click();
  await expect(item).toHaveAttribute("aria-pressed", "true");
  expect(await page.locator(".ent.traced").count()).toBeGreaterThan(0);

  const jsonl = page.getByRole("link", { name: "Lineage (JSONL)" });
  await expect(jsonl).toHaveAttribute("href", `/api/runs/${runId}/lineage.jsonl`);
  expect((await page.request.get(`/api/runs/${runId}/lineage.jsonl`)).status()).toBe(200);
  const ol = page.getByRole("link", { name: "OpenLineage events" });
  await expect(ol).toHaveAttribute("href", `/api/runs/${runId}/openlineage.json`);
  expect((await page.request.get(`/api/runs/${runId}/openlineage.json`)).status()).toBe(200);
});

test("the review queue lists waiting runs, opens one, and resumes a stopped run (stubbed queue)", async ({ page }) => {
  const first = await runSample(page, ".dxf");
  const firstId = new URL(page.url()).searchParams.get("run")!;
  await runSample(page, ".step");
  const secondId = new URL(page.url()).searchParams.get("run")!;
  await page.route("**/api/review-queue", (route) =>
    route.fulfill({
      json: [
        {
          run_id: firstId,
          filename: first,
          block: "b6_solvers",
          flags: [
            { code: "MARGIN_BELOW_ONE", message: "margin 0.36 is below 1", severity: "review" },
            { code: "ILLUSTRATIVE_LOAD", message: "illustrative", severity: "info" },
          ],
          started: Date.now() / 1000,
          parent: null,
          overrides: {},
        },
      ],
    }),
  );
  await page.route(
    (url) => url.pathname === "/api/runs",
    async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      const runs = await (await route.fetch()).json();
      return route.fulfill({
        json: runs.map((r: { run_id: string }) => (r.run_id === secondId ? { ...r, state: "stopped" } : r)),
      });
    },
  );
  let resumed: string | null = null;
  await page.route("**/api/runs/*/resume", (route) => {
    resumed = new URL(route.request().url()).pathname.split("/")[3];
    return route.fulfill({ json: { run_id: resumed, resumed: "true" } });
  });
  await page.goto("/");
  const toggle = page.getByRole("button", { name: /^Review queue/ });
  await expect(toggle.locator(".queue-count")).toHaveText("2");
  await toggle.click();
  const queue = page.getByRole("region", { name: "Review queue" });
  await expect(queue).toContainText("MARGIN_BELOW_ONE");
  await expect(queue).toContainText("and 1 for information");
  await queue.getByRole("button", { name: "Resume" }).click();
  await expect.poll(() => resumed).toBe(secondId);
  await toggle.click();
  await queue.getByRole("button", { name: new RegExp(first.replace(".", "\\.")) }).click();
  await expect(page).toHaveURL(new RegExp(`\\?run=${firstId}`));
  await expect(queue).toHaveCount(0);
});

test("a stopped run offers Resume (stubbed)", async ({ page }) => {
  const { runId } = await stubDesignRun(page, { stopped: true });
  let resumed = false;
  await page.route(`**/api/runs/${runId}/resume`, (route) => {
    resumed = true;
    return route.fulfill({ json: { run_id: runId, resumed: "true" } });
  });
  const note = page.locator(".stopped-note");
  await expect(note).toContainText("RuntimeError: test stop");
  await note.getByRole("button", { name: "Resume" }).click();
  await expect.poll(() => resumed).toBe(true);
});

test("the new views fit a phone-width screen without sideways scrolling (stubbed)", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await stubDesignRun(page);
  await expect(page.getByRole("img", { name: /Predicted margin against thickness/ })).toBeVisible();
  const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(await overflow()).toBeLessThanOrEqual(0);
  await page.getByRole("tab", { name: "Audit trail" }).click();
  await expect(page.locator(".audit-table tbody tr").first()).toBeVisible();
  expect(await overflow()).toBeLessThanOrEqual(0);
  await page.getByRole("button", { name: /^Review queue/ }).click();
  expect(await overflow()).toBeLessThanOrEqual(0);
});
