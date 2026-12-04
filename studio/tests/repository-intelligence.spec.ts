import { expect, test } from "@playwright/test";

test("Studio displays persisted graph, test and document evidence for the selected session", async ({ page }, info) => {
  await page.goto("/");
  const history = page.getByRole("region", { name: "Session history" });
  const contextSession = history.getByRole("link", { name: /test\/ri4-studio/ });
  const snapshotResponse = page.waitForResponse((response) => /\/api\/v1\/repairs\/[a-f\d-]{36}\?target_id=/.test(response.url()) && response.ok());
  await contextSession.click();
  const snapshot = await (await snapshotResponse).json();
  expect(snapshot.analysis.result.provenance.session_id).toBe(snapshot.session_id);
  expect(snapshot.analysis.result.provenance.target_id).toBe(snapshot.target.target_id);
  expect(snapshot.analysis.result.repository_context.test_discovery.status).toBe("partial");

  const panel = page.getByRole("region", { name: "Repository intelligence" });
  const open = (name: string) => panel.locator("summary").filter({ hasText: name }).click();
  await expect(panel.getByLabel("Analysis coverage")).toContainText("complete");
  await open("Project structure");
  await expect(panel.getByRole("list", { name: "Detected projects" })).toContainText("TypeScript");
  await expect(panel.getByRole("list", { name: "Detected projects" })).toContainText("react");
  await expect(panel.getByRole("list", { name: "Monorepo workspaces" })).toContainText("apps/web");
  await expect(panel.getByRole("list", { name: "AST file coverage" })).toContainText("outside AST scope");
  await open("Symbols");
  await panel.getByRole("textbox", { name: "Find a symbol or file" }).fill("studioRate");
  await expect(panel.getByRole("list", { name: "Symbols", exact: true })).toContainText("studioRate");
  await open("Module dependencies");
  await expect(panel.locator("summary").filter({ hasText: "Module dependencies" })).toContainText("collection complete");
  await expect(panel.getByRole("list", { name: "Module dependencies" })).toContainText("unresolved relative");
  await open("Function calls");
  await expect(panel.getByRole("list", { name: "Function calls" })).toContainText("studioRate");
  await open("Tests and source mappings");
  await panel.getByRole("textbox", { name: "Find mapped tests by source file" }).fill("studio.ts");
  await expect(panel.getByRole("list", { name: "Source-to-test lookup" })).toContainText("apps/web/studio.spec.ts");
  await expect(panel.getByRole("list", { name: "Sources mapped from apps/web/studio.spec.ts" })).toContainText("Call trace");
  await expect(panel.getByRole("list", { name: "Discovered tests" })).toContainText("unmapped");
  await open("Documentation");
  const links = panel.getByRole("list", { name: "Documentation sources" });
  await expect(links.getByRole("link", { name: "docs/ARCHITECTURE.md:1", exact: true })).toHaveAttribute("href",
    `https://github.com/test/ri4-studio/blob/${snapshot.target.base_commit_sha}/docs/ARCHITECTURE.md#L1`);
  await expect(panel).not.toContainText("marker_canary");
  const screenshot = info.outputPath("persisted-intelligence.png");
  await panel.screenshot({ path: screenshot });
  await info.attach("persisted-intelligence", { path: screenshot, contentType: "image/png" });

  await history.getByRole("link", { name: /bundled\/cartons/ }).click();
  await expect(panel).toContainText("No repository analysis was recorded");
  await expect(panel).not.toContainText("studioRate");
  await contextSession.click();
  await page.reload();
  await expect(panel.getByLabel("Analysis coverage")).toContainText("complete");
});
