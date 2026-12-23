"""Drive the browser repair panel against the launcher's two disposable loopback servers."""
import sys
from urllib.parse import quote

from playwright.sync_api import expect, sync_playwright


def verify(port, target_port, project, executable, missing):
    expect.set_options(timeout=15000)
    origin = f"http://127.0.0.1:{int(port)}"
    entry = f"http://127.0.0.1:{int(target_port)}/delivery"
    with sync_playwright() as playwright:
        # The observer is a separate browser. Only the app under test has
        # the deliberately broken override. Never use a real sign-in page.
        browser = playwright.chromium.launch(executable_path=executable)
        try:
            page = browser.new_page(service_workers="block")
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.goto(f"{origin}#workspace/{quote(project, safe='')}/cycles/start")
            page.get_by_label("被测系统地址").fill(entry)
            page.get_by_label("使用统一认证登录").check()
            failure = page.locator(".cyLogin")
            expect(failure.locator("strong[data-state=failed]")).to_be_visible()
            expect(failure.locator(".cyFailure p")).to_have_count(2)
            expect(failure).not_to_contain_text("登录已失效")
            failure.get_by_role("button", name="检查浏览器环境").click()

            panel = page.locator("details.browserEnvironment")
            selection = panel.get_by_label("浏览器选择", exact=True)
            selection.select_option("custom")
            path = panel.get_by_label("浏览器路径", exact=True)
            path.fill(missing)
            save = panel.get_by_role("button", name="自检并保存")
            with page.expect_response(origin + "/local/v1/browser/check") as response:
                save.click()
            rejected = response.value.json()
            assert not rejected["ok"] and not rejected["saved"]
            assert any(not row["ok"] and row["message"] and row["suggestion"] for row in rejected["rows"])
            expect(panel.locator('.beResult[data-ok="false"]')).to_be_visible()

            # Select a detected browser, or enter the developer's explicit
            # engine manually if it lives outside all installation roots.
            if executable in selection.locator("option").evaluate_all("options => options.map(o => o.value)"):
                selection.select_option(executable)
            else:
                path.fill(executable)
            save.click()
            expect(panel.locator('.beResult[data-ok="true"]')).to_contain_text("已保存", timeout=60000)
            expect(panel.get_by_text("当前指定路径", exact=False)).to_be_visible()
            failure.get_by_role("button", name="重新打开窗口").click()
            failure.get_by_role("button", name="我已登录，确认使用").click()
            expect(failure.locator("strong[data-state=ready]")).to_be_visible(timeout=15000)
        finally:
            browser.close()


if __name__ == "__main__":
    verify(*sys.argv[1:])
