"""Real, sandboxed Chromium smoke test. All pages are synthetic, no Internet."""

import asyncio
import time

from playwright.async_api import async_playwright

from ddl_bridge.manual_browser.protocol import HEIGHT, WIDTH, Input, Start
from ddl_bridge.manual_browser.server import Chromium, Session

HTML = """<!doctype html><meta charset="utf-8">
<body style="margin:0"><input id="field" style="position:absolute;left:40px;top:40px">
<button id="button" style="position:absolute;left:40px;top:90px"
onclick="document.title=document.getElementById('field').value">OK</button></body>"""


async def main():
    controller = Chromium("unused-synthetic-key")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            chromium_sandbox=True,
            timeout=15000,
            args=[
                "--proxy-bypass-list=<-loopback>",
                "--disable-quic",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        )
        try:

            async def visit(ident):
                context = await browser.new_context(
                    viewport={"width": WIDTH, "height": HEIGHT},
                    accept_downloads=False,
                    service_workers="block",
                    permissions=[],
                )

                async def synthetic(route):
                    await route.fulfill(status=200, content_type="text/html", body=HTML)

                await context.route("**/*", synthetic)
                page = await context.new_page()
                spec = Start(
                    id=ident,
                    url="https://example.test/account",
                    hosts=("example.test",),
                    expires_at=time.time() + 120,
                )
                await page.goto(spec.url)
                return Session(spec, browser, context, page, pw)

            first = await visit("a" * 32)
            second = await visit("b" * 32)
            await controller.input(first, Input(kind="click", x=75, y=50))
            await controller.input(first, Input(kind="text", text="recette-browser"))
            await controller.input(first, Input(kind="down", x=55, y=100))
            await controller.input(first, Input(kind="up", x=55, y=100))
            assert await first.page.title() == "recette-browser"
            assert await second.page.locator("#field").input_value() == ""
            assert (await controller.frame(first)).startswith(b"\xff\xd8")
            await first.context.close()
            await second.context.close()
        finally:
            await browser.close()
    print("PASS Chromium sandbox, saisie, clic, JPEG, contextes séparés")


if __name__ == "__main__":
    asyncio.run(main())
