"""Private Chromium controller. Only pixels and explicit human inputs cross its API.

This service never reads cookies, page source, tokens, links or storage state.
Chromium is launched in a new non-persistent context for each lease.
"""

from __future__ import annotations

import asyncio
import hmac
import importlib
import logging
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ddl_bridge.manual_browser.egress import secret
from ddl_bridge.manual_browser.protocol import (
    HEIGHT,
    MAX_FRAME,
    WIDTH,
    Input,
    Start,
    allowed_url,
    grant,
)

IDLE = 120
LIMIT = 2
log = logging.getLogger("ddl_bridge.manual_browser")


@dataclass
class Session:
    spec: Start
    browser: object
    context: object
    page: object
    driver: object
    last: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class Chromium:
    def __init__(self, proxy_key: str = ""):
        self.proxy_key = proxy_key

    async def open(self, spec: Start) -> Session:
        if not spec.grant and not self.proxy_key:
            raise ValueError("laissez-passer absent")
        # Optional dependency belongs only to the browser image.
        pw = importlib.import_module("playwright.async_api")
        driver = await pw.async_playwright().start()
        browser = None
        try:
            browser = await driver.chromium.launch(
                headless=True,
                chromium_sandbox=True,
                timeout=15000,
                proxy={
                    "server": "http://manual-egress:3129",
                    "username": spec.id,
                    # Fourni par le bridge : le processus qui affiche des pages
                    # étrangères n'a pas la clé qui ouvre le proxy.
                    "password": spec.grant or grant(self.proxy_key, spec),
                },
                args=[
                    "--proxy-bypass-list=<-loopback>",
                    "--disable-quic",
                    "--dns-prefetch-disable",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE manual-egress",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ],
            )
            context = await browser.new_context(
                viewport={"width": WIDTH, "height": HEIGHT},
                device_scale_factor=1,
                accept_downloads=False,
                service_workers="block",
                permissions=[],
            )

            async def restrict(route):
                request = route.request
                if not allowed_url(request.url, spec.hosts) or request.resource_type == "media":
                    await route.abort()
                else:
                    await route.continue_()

            await context.route("**/*", restrict)

            async def block_ws(ws):
                await ws.close()

            await context.route_web_socket("**/*", block_ws)
            page = await context.new_page()
            # Do not let hidden pages remain alive. The single managed page is the UI.
            context.on(
                "page", lambda new: asyncio.create_task(new.close()) if new != page else None
            )
            await page.goto(spec.url, wait_until="domcontentloaded", timeout=15000)
            return Session(spec, browser, context, page, driver)
        except BaseException:
            try:
                if browser:
                    await browser.close()
            finally:
                await driver.stop()
            raise

    async def frame(self, session: Session) -> bytes:
        return await session.page.screenshot(  # type: ignore[attr-defined]
            type="jpeg", quality=65, timeout=8000, animations="allow"
        )

    async def input(self, session: Session, event: Input) -> None:
        page = session.page
        if event.kind == "click":
            await page.mouse.click(event.x, event.y)  # type: ignore[attr-defined]
        elif event.kind in {"down", "move", "up"}:
            await page.mouse.move(event.x, event.y)  # type: ignore[attr-defined]
            if event.kind == "down":
                await page.mouse.down()  # type: ignore[attr-defined]
            elif event.kind == "up":
                await page.mouse.up()  # type: ignore[attr-defined]
        elif event.kind == "scroll":
            await page.mouse.move(event.x, event.y)  # type: ignore[attr-defined]
            await page.mouse.wheel(0, event.delta)  # type: ignore[attr-defined]
        elif event.kind == "key":
            await page.keyboard.press(event.key)  # type: ignore[attr-defined]
        elif event.kind == "text":
            await page.keyboard.insert_text(event.text)  # type: ignore[attr-defined]
        elif event.kind == "reload":
            await page.reload(wait_until="domcontentloaded", timeout=10000)  # type: ignore[attr-defined]
        elif event.kind == "back":
            await page.go_back(wait_until="domcontentloaded", timeout=10000)  # type: ignore[attr-defined]

    async def close(self, session: Session) -> None:
        # No persistent profiles, storage export, screenshots on disk or tracing.
        try:
            await session.browser.close()  # type: ignore[attr-defined]
        finally:
            await session.driver.stop()  # type: ignore[attr-defined]


class Manager:
    def __init__(self, driver: Chromium):
        self.driver = driver
        self.sessions: dict[str, Session] = {}
        self.opening: set[str] = set()
        self.lock = asyncio.Lock()
        self.failed = False

    def expired(self, session: Session) -> bool:
        return session.spec.expires_at <= time.time() or time.monotonic() - session.last >= IDLE

    async def start(self, spec: Start):
        async with self.lock:
            if self.failed:
                raise HTTPException(503, "chromium_unavailable")
            if spec.id in self.sessions or spec.id in self.opening:
                raise HTTPException(409, "session_exists")
            if len(self.sessions) + len(self.opening) >= LIMIT:
                raise HTTPException(429, "browser_capacity")
            self.opening.add(spec.id)
        session = None
        try:
            async with asyncio.timeout(35):
                session = await self.driver.open(spec)
            async with self.lock:
                # A concurrent close can invalidate an opening lease.
                if spec.id not in self.opening or self.expired(session):
                    raise HTTPException(409, "session_expired")
                self.sessions[spec.id] = session
                session = None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "chromium_unavailable") from None
        finally:
            async with self.lock:
                self.opening.discard(spec.id)
            if session:
                await self._dispose(session)

    async def _dispose(self, session: Session):
        async with session.lock:
            try:
                async with asyncio.timeout(10):
                    await self.driver.close(session)
            except Exception:
                # Refuse future leases after a failed shutdown. Grant expires
                # independently of the controller; operator restarts the sidecar.
                self.failed = True
                log.error("browser_close_failed")

    async def close(self, ident: str):
        async with self.lock:
            self.opening.discard(ident)
            session = self.sessions.pop(ident, None)
        if session:
            await self._dispose(session)

    async def action(self, ident: str, event: Input | None):
        session = self.sessions.get(ident)
        if not session:
            raise HTTPException(404, "session_absent")
        async with session.lock:
            if self.sessions.get(ident) is not session or self.expired(session):
                raise HTTPException(410, "session_expired")
            try:
                async with asyncio.timeout(12):
                    if event is not None:
                        await self.driver.input(session, event)
                        session.last = time.monotonic()
                        result = None
                    else:
                        result = await self.driver.frame(session)
                if self.sessions.get(ident) is not session or self.expired(session):
                    raise HTTPException(410, "session_expired")
                if result and (len(result) > MAX_FRAME or not result.startswith(b"\xff\xd8")):
                    raise HTTPException(502, "invalid_frame")
                return result
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(503, "browser_operation_failed") from None

    async def reap(self):
        for ident, session in list(self.sessions.items()):
            if self.expired(session):
                await self.close(ident)


def create_app(key: str, manager: Manager) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        async def loop():
            while True:
                await asyncio.sleep(2)
                await manager.reap()

        worker = asyncio.create_task(loop())
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            for ident in list(manager.sessions):
                await manager.close(ident)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if not hmac.compare_digest(
            request.headers.get("authorization", "").encode(), ("Bearer " + key).encode()
        ):
            return Response(status_code=401)
        if request.method == "POST":
            try:
                length = int(request.headers.get("content-length", "-1"))
            except ValueError:
                return Response(status_code=400)
            if not 0 <= length <= 16384:
                return Response(status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def bad_input(request, exc):
        return JSONResponse({"detail": "invalid_input"}, status_code=400)

    @app.get("/health")
    async def health():
        if manager.failed:
            raise HTTPException(503, "chromium_unavailable")
        return {"status": "ready", "active": len(manager.sessions)}

    @app.post("/sessions")
    async def start(spec: Start):
        await manager.start(spec)
        return {"status": "ready"}

    @app.get("/sessions/{ident}/frame")
    async def frame(ident: str):
        data = await manager.action(ident, None)
        return Response(data, media_type="image/jpeg")

    @app.post("/sessions/{ident}/input")
    async def send_input(ident: str, event: Input):
        await manager.action(ident, event)
        return {"status": "ok"}

    @app.delete("/sessions/{ident}")
    async def close(ident: str):
        await manager.close(ident)
        return {"status": "closed"}

    return app


if __name__ == "__main__":
    import uvicorn

    # Ancien montage : le navigateur signait lui-même s'il recevait la clé.
    named = os.getenv("MANUAL_EGRESS_KEY") or os.getenv("MANUAL_EGRESS_KEY_FILE")
    own = secret("MANUAL_EGRESS_KEY") if named else ""

    uvicorn.run(
        create_app(secret("MANUAL_BROWSER_KEY"), Manager(Chromium(own))),
        host="0.0.0.0",  # noqa: S104 - internal network, no published port
        port=int(os.getenv("MANUAL_BROWSER_PORT", "8790")),
        access_log=False,
        server_header=False,
    )
