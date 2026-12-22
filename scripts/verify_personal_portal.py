"""Smoke-test the actual local application with the installed Chromium engine."""
import asyncio
import os
import sys
from urllib.parse import quote

from playwright.async_api import Error, async_playwright, expect


async def launch(playwright):
    executable = os.getenv("NASUS_PERSONAL_CHROMIUM")
    choices = [{"executable_path": executable}] if executable else [{}, {"channel": "chrome"}, {"channel": "msedge"}]
    for choice in choices:
        try:
            return await playwright.chromium.launch(**choice, timeout=8000, args=["--no-proxy-server"])
        except Error:
            if choice == choices[-1]:
                raise


async def verify_graph(page, url: str, project: str, cycle: str):
    """Read both runs of the signed exploration fixture without starting another test."""
    await page.goto(f"{url}#workspace/{quote(project, safe='')}/cycles/{quote(cycle, safe='')}")
    await page.get_by_role("button", name="查看全流程图", exact=True).click()
    dialog = page.get_by_role("dialog", name="节点实时输出")
    overview = dialog.get_by_label("测试全流程图", exact=True)
    detail = dialog.get_by_label("阶段详情", exact=True)
    path = detail.get_by_label("浏览器探索路径图", exact=True)
    log = detail.get_by_label("节点实时记录", exact=True)
    back = dialog.get_by_role("button", name="返回全流程", exact=True)
    await expect(dialog.get_by_role("button", name="依赖图", exact=True)).to_have_attribute("aria-pressed", "true")
    # The signed event arrives after the first 200-event stream page.
    signed = overview.get_by_role("button", name="人工准出 · 已签署", exact=True)
    await expect(signed).to_be_in_viewport(timeout=15000)
    await overview.get_by_role("button", name="需求分析").click()
    await expect(detail.get_by_role("button", name="协作图", exact=True)).to_be_visible()
    await expect(detail.locator(".dgCard").filter(has_text="历史用例覆盖")).to_be_visible()
    await expect(detail.locator(".dgCard").filter(has_text="验收语义一致性复核")).to_be_visible()
    await detail.locator(".dgCard").filter(has_text="需求质量与风险评估").click()
    await expect(log).to_contain_text("已定位 1 项验收条件")
    await back.click()
    await overview.get_by_role("button", name="质量复核").click()
    await expect(detail.locator(".dgCard").filter(has_text="自主纠错 · 第 2 轮")).to_be_visible()
    await back.click()

    # The first route hit a dead end. The replacement menu belongs only to the regression.
    await overview.get_by_role("button", name="测试执行").click()
    await detail.get_by_role("button", name="探索路径", exact=True).click()
    await expect(path).to_contain_text("商品配送")
    await expect(path).not_to_contain_text("物流配送")
    await path.locator(".epPoint[data-phase=recover]").first.get_by_role("button", name="节点输出").click()
    await expect(log).to_contain_text("回到入口尝试另一条")
    await log.get_by_role("button", name="查看完整输出").click()
    await expect(dialog.get_by_role("log", name="路径调整")).to_contain_text("回到入口尝试另一条")
    await dialog.get_by_role("button", name="依赖图", exact=True).click()
    await expect(overview.get_by_role("button", name="回归验证 · 按需执行", exact=True)).to_be_visible()
    await expect(signed).not_to_be_visible()
    await dialog.get_by_role("button", name="返回实时", exact=True).click()
    await expect(signed).to_be_visible()
    await overview.get_by_role("button", name="回归验证").click()
    await detail.get_by_role("button", name="探索路径", exact=True).click()
    await expect(path.locator(".epPoint[data-phase=navigate]")).to_have_count(2)
    await expect(path).to_contain_text("物流配送")
    await expect(path).not_to_contain_text("商品配送")
    await path.locator(".epPoint[data-phase=after]").last.get_by_role("button", name="查看画面").click()
    browser = dialog.get_by_label("浏览器操作过程", exact=True)
    await expect(browser).to_contain_text("物流配送 / 配送查询")
    await expect(browser.get_by_role("img")).to_be_visible()


async def verify_conflict(page, url: str, project: str, cycle: str):
    """A disputed requirement must show the draft and both sources before the user answers."""
    await page.goto(f"{url}#workspace/{quote(project, safe='')}/cycles/{quote(cycle, safe='')}")
    issue = page.get_by_role("article", name="AC-001 验收条件对照", exact=True)
    await expect(issue).to_be_visible()
    await expect(issue.get_by_text("具体冲突", exact=True)).to_be_visible()
    await expect(issue).to_contain_text("上海配送范围查询后应显示“可配送”")
    await expect(issue.locator("blockquote p")).to_have_text([
        "查询上海的配送范围，页面显示“可配送”。", "查询上海的配送范围，页面显示“不可配送”。"])
    await expect(issue.locator(".dgReason")).to_contain_text("同一上海查询要求显示相反的配送状态")
    await expect(page.get_by_label("补充说明", exact=True)).to_be_visible()
    await expect(page.get_by_role("button", name="提交并继续", exact=True)).to_be_disabled()


async def verify(port: int, *route: str):
    async with async_playwright() as playwright:
        browser = await launch(playwright)
        try:
            url = f"http://127.0.0.1:{port}/"
            page = await browser.new_page()
            page.set_default_timeout(15000)
            await page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(url) else r.abort())
            if len(route) == 3 and route[-1] == "conflict":
                await verify_conflict(page, url, *route[:2])
                return
            if route:
                await verify_graph(page, url, *route)
                return
            await page.goto(url)
            await page.wait_for_url("**#workspace/*/task")
            await page.get_by_role("button", name="测试周期", exact=True).click()
            await page.get_by_role("button", name="交给 nasus 全程测试").click()
            await expect(page.get_by_label("被测系统地址")).to_be_visible()
            explore = page.get_by_role("checkbox", name="自主探索页面")
            visual = page.get_by_role("checkbox", name="允许分析模型辅助选路")
            await expect(explore).to_be_checked()
            await expect(visual).to_be_visible()
            await expect(visual).not_to_be_checked()
            await explore.uncheck()
            await expect(visual).to_be_hidden()
            await explore.check()
            await expect(visual).not_to_be_checked()
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(verify(int(sys.argv[1]), *sys.argv[2:]))
