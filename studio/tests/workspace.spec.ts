import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

const issue = "https://github.com/jhehuang/jcode/issues/2417";
const otherIssue = "https://github.com/jhehuang/jcode/issues/2430";
const emptyEvidence = "No repair session exists for this issue yet.";
const api = "/api/v1";

function evidence(page: Page) {
  return page.getByRole("region", { name: "Repair evidence" });
}

async function preview(page: Page, url: string) {
  await page.getByRole("textbox", { name: "GitHub issue URL" }).fill(url);
  await page.getByRole("button", { name: "Preview issue", exact: true }).click();
  await expect(page.getByRole("region", { name: "Issue preflight" }).getByText("Execution unavailable")).toBeVisible();
  await expect(evidence(page).getByText(emptyEvidence)).toBeVisible();
}

function fixtureLink(page: Page) {
  return page.getByRole("region", { name: "Session history" }).getByRole("link", { name: /bundled\/cartons/ });
}

async function expectNoFixtureEvidence(page: Page) {
  await expect(evidence(page)).not.toContainText(/completed|verified|cartons\.py/i);
  await expect(evidence(page).getByRole("link", { name: "Download exact patch" })).toHaveCount(0);
}

test("preflight input waits for workspace configuration", async ({ page }) => {
  let release!: () => void;
  const ready = new Promise<void>((resolve) => { release = resolve; });
  await page.route(`**${api}/configuration`, async (route) => {
    await ready;
    await route.continue();
  });
  await page.goto("/");
  try {
    await expect(page.getByRole("textbox", { name: "GitHub issue URL" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Preview issue", exact: true })).toBeDisabled();
  } finally {
    release();
  }
  await preview(page, issue);
});

test("a completed fixture stays in history when issue 2417 is previewed", async ({ page }) => {
  await page.goto("/");
  await fixtureLink(page).click();
  await expect(evidence(page)).toContainText("verified");
  await expect(evidence(page)).toContainText("cartons.py");
  await preview(page, issue);
  await expect(page.getByRole("heading", { name: /TypeScript SDK corrupts UTF-8/ })).toBeVisible();
  await expectNoFixtureEvidence(page);
  await expect(fixtureLink(page)).toBeVisible();
});

test("switching GitHub issues switches the selected target", async ({ page }) => {
  await page.goto("/");
  await preview(page, issue);
  await preview(page, otherIssue);
  await expect(evidence(page)).toContainText("#2430");
  await expect(evidence(page)).not.toContainText("#2417");
  await expectNoFixtureEvidence(page);
});

test("refresh restores the selected issue with empty evidence", async ({ page }) => {
  await page.goto("/");
  await fixtureLink(page).click();
  await expect(evidence(page)).toContainText("verified");
  await preview(page, issue);
  await page.reload();
  await expect(evidence(page)).toContainText("#2417");
  await expect(evidence(page).getByText(emptyEvidence)).toBeVisible();
  await expectNoFixtureEvidence(page);
});

test("opening a prior session selects its own repository, verdict and patch", async ({ page }) => {
  await page.goto("/");
  await preview(page, issue);
  const history = page.getByRole("region", { name: "Session history" });
  await expect(history.getByText("completed")).toBeVisible();
  await fixtureLink(page).click();
  await expect(evidence(page)).toContainText("bundled/cartons");
  await expect(evidence(page)).toContainText("verified");
  await expect(evidence(page).getByRole("link", { name: "Download exact patch" })).toBeVisible();
  await expect(page.getByRole("heading", { name: /TypeScript SDK corrupts UTF-8/ })).toHaveCount(0);
  await page.goBack();
  await expect(evidence(page)).toContainText("#2417");
  await expectNoFixtureEvidence(page);
  await page.goForward();
  await expect(evidence(page)).toContainText("bundled/cartons");
  await expect(evidence(page).getByRole("link", { name: "View verification manifest and test output" })).toBeVisible();
});

test("the API rejects evidence requested with another issue or unknown session", async ({ request }) => {
  const history = await (await request.get(`${api}/repairs`)).json();
  const fixture = history.sessions.find((entry: { target: { repository: string } }) => entry.target.repository === "bundled/cartons");
  expect(fixture).toBeDefined();
  const other = await (await request.post(`${api}/issue-preflights`, { data: { issue_url: issue } })).json();
  const path = `${api}/repairs/${fixture.session_id}`;
  const matched = await request.get(`${path}?target_id=${fixture.target.target_id}`);
  expect((await matched.json()).verdict).toBe("VERIFIED");
  const artifact = (await matched.json()).report.attempt.id;
  const scope = `?target_id=${fixture.target.target_id}`;
  const { verification } = await (await request.get(`${path}/tests${scope}`)).json();
  const download = await request.get(`${path}/artifacts/${artifact}${scope}`);
  expect(verification.patch_attempt_id).toBe(artifact);
  expect(verification.target_id).toBe(fixture.target.target_id);
  expect(download.headers()["x-patchpilot-verification-id"]).toBe(verification.verification_record_id);
  expect(download.headers()["x-patchpilot-diff-sha256"]).toBe(verification.candidate_diff_sha256);
  for (const suffix of ["", "/tests", "/diff", `/artifacts/${artifact}`, "/events"]) {
    const mismatch = await request.get(`${path}${suffix}?target_id=${other.target_id}`);
    expect(mismatch.status()).toBe(404);
    expect((await mismatch.json()).error.code).toBe("REPAIR_TARGET_MISMATCH");
  }
  const unknown = await request.get(`${api}/repairs/00000000-0000-0000-0000-000000000000/diff?target_id=${fixture.target.target_id}`);
  expect(unknown.status()).toBe(404);
  expect((await unknown.json()).error.code).toBe("REPAIR_NOT_FOUND");
});
