import asyncio
import http.server
import socket
import threading
import time
from pathlib import Path

import pytest

from coursepilot.browser import BrowserManager, validate_url


HTML = """<!doctype html><title>Demo Course</title><h1>Foundations</h1><div style='height:1600px'></div><h2>Module Alpha</h2><a href='/lesson-a'>Lesson A</a><h2>Module Beta</h2><a href='/lesson-b'>Lesson B</a><a href='https://example.com/offsite'>External</a>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(1)
            self.send_response(200)
            self.end_headers()
            return
        if self.path == "/private" and "coursepilot_demo_auth=demo-session" not in self.headers.get("Cookie", ""):
            self.send_response(401)
            body = b"Sign in required"
        elif self.path == "/private":
            self.send_response(200)
            body = b"Authenticated demo lesson"
        elif self.path == "/login":
            self.send_response(200)
            body = b"<title>Demo login</title><form method='post'><input name='username'><button>Sign in</button></form>"
        else:
            self.send_response(200)
            body = HTML.encode()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.send_response(303)
        self.send_header("Set-Cookie", "coursepilot_demo_auth=demo-session; Max-Age=3600; HttpOnly; SameSite=Lax; Path=/")
        self.send_header("Location", "/private")
        self.end_headers()

    def log_message(self, *_):
        pass


@pytest.fixture
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join(timeout=2)


def test_persistent_browser_observation_and_navigation(site, tmp_path, monkeypatch):
    monkeypatch.setenv("COURSEPILOT_ALLOW_LOCAL_FIXTURES", "1")
    async def run():
        manager = BrowserManager(tmp_path / "profile", headless=True)
        try:
            state = await manager.start(site)
            assert state["state"] == "waiting_for_user_login"
            observed = await manager.inspect()
            assert observed["title"] == "Demo Course"
            assert observed["url"] == site + "/"
            assert any(x["title"] == "Lesson A" for x in observed["links"])
            before = await manager.scroll(500)
            assert before["scroll_y"] > 0
            image = await manager.screenshot()
            assert image.startswith(b"\x89PNG\r\n\x1a\n")
            next_page = await manager.navigate(site + "/lesson-a")
            assert next_page["url"] == site + "/lesson-a"
            with pytest.raises(ValueError):
                await manager.navigate("https://example.com/outside")
        finally:
            await manager.stop()
    asyncio.run(run())


def test_login_cookie_survives_browser_restart(site, tmp_path, monkeypatch):
    monkeypatch.setenv("COURSEPILOT_ALLOW_LOCAL_FIXTURES", "1")
    async def run():
        profile = tmp_path / "persistent-profile"
        first = BrowserManager(profile, headless=True)
        await first.start(site + "/login")
        await first.page.locator("input[name=username]").fill("demo-user")
        await first.page.locator("button").click()
        await first.page.wait_for_url("**/private")
        assert "Authenticated" in await first.page.locator("body").inner_text()
        assert (await first.confirm_login())["title"] == ""
        assert first.status()["state"] == "course_page_ready"
        await first.stop()
        second = BrowserManager(profile, headless=True)
        try:
            await second.start(site + "/private")
            assert "Authenticated" in await second.page.locator("body").inner_text()
        finally:
            await second.stop()
    asyncio.run(run())


def test_private_addresses_are_blocked_by_default(monkeypatch):
    monkeypatch.delenv("COURSEPILOT_ALLOW_LOCAL_FIXTURES", raising=False)
    with pytest.raises(ValueError, match="private network"):
        validate_url("http://127.0.0.1/course")


def test_launch_failure_and_closed_browser_are_reported(site, tmp_path, monkeypatch):
    monkeypatch.setenv("COURSEPILOT_ALLOW_LOCAL_FIXTURES", "1")
    monkeypatch.setenv("COURSEPILOT_CHROMIUM_EXECUTABLE", str(tmp_path / "missing-chromium.exe"))
    async def run():
        manager = BrowserManager(tmp_path / "bad-profile", headless=True)
        with pytest.raises(Exception):
            await manager.start(site)
        assert manager.status()["state"] == "browser_disconnected"
        monkeypatch.delenv("COURSEPILOT_CHROMIUM_EXECUTABLE")
        good = BrowserManager(tmp_path / "good-profile", headless=True)
        await good.start(site)
        await good.page.close()
        assert good.status()["state"] == "browser_disconnected"
        with pytest.raises(RuntimeError, match="No browser session"):
            await good.inspect()
        await good.stop()
    asyncio.run(run())
