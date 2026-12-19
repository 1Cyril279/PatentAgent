import { test, expect } from "@playwright/test";

test("本地专利检索、确认、记录回读与发布", async ({ page }) => {
  test.skip(
    !process.env.PATENTAGENT_HUB_FIXTURE,
    "Requires the isolated trend.jsonl startup dataset",
  );
  await page.goto("/datasets");
  await page.getByRole("button", { name: /专利数据源管理/ }).click();
  await page
    .getByRole("article")
    .filter({ hasText: "本机数据 · search" })
    .getByText("使用")
    .click();
  await page.getByLabel("检索式", { exact: true }).fill("demonstration");
  await page.getByLabel(/国家或组织代码/).fill("US");
  await page.getByText("预览发送范围与费用").click();
  await page.getByText("确认执行").click();
  const row = page
    .locator(".source-hub article")
    .filter({ hasText: "本机数据 · search" })
    .first();
  await expect(row).toContainText("已完成");
  await row.getByText("查看记录").click();
  await expect(page.locator(".hub-result")).toContainText("US900000001A1");
  await row.getByText("发布数据集").click();
  await expect(row).toContainText("version_");
  await page.getByText("开启独立后台").click();
  await expect(page.getByText("切回工作台")).toBeEnabled({ timeout: 35000 });
  await page.getByText("切回工作台").click();
  await expect(page.getByText("开启独立后台")).toBeEnabled();
  await page.waitForTimeout(2500);
});
