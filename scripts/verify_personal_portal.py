"""Smoke-test the actual local application with the installed Chromium engine."""
import asyncio
import os
import sys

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


async def verify(port: int):
    async with async_playwright() as playwright:
        browser = await launch(playwright)
        try:
            url = f"http://127.0.0.1:{port}/"
            page = await browser.new_page()
            page.set_default_timeout(15000)
            await page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(url) else r.abort())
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
    asyncio.run(verify(int(sys.argv[1])))
