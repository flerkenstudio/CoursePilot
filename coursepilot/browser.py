"""Persistent, user-controlled Playwright session and bounded DOM inspection."""
import asyncio
import ipaddress
import os
import socket
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import async_playwright


def validate_url(url: str, *, allow_local: bool | None = None) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Enter a valid http or https course URL.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing credentials are not accepted.")
    if allow_local is None:
        allow_local = os.getenv("COURSEPILOT_ALLOW_LOCAL_FIXTURES") == "1"
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        if allow_local:
            return url
        raise ValueError("Local and private network URLs are blocked.")
    try:
        addresses = {x[4][0] for x in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except socket.gaierror as exc:
        raise ValueError("Course host could not be resolved.") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if not ip.is_global and not allow_local:
            raise ValueError("Local and private network URLs are blocked.")
    return url


async def inspect_page(url: str) -> dict:
    """Compatibility one-shot inspection; persistent sessions live in BrowserManager."""
    validate_url(url)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, timeout=12000)
        page = await browser.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=15000)
            return await observe(page)
        finally:
            await browser.close()


async def observe(page) -> dict:
    return await page.evaluate("""() => {
      const clean=s=>(s||'').replace(/\\s+/g,' ').trim();
      const links=[...document.querySelectorAll('a[href]')].map(a=>{let prior=[...document.querySelectorAll('h1,h2,h3,[role=heading]')].filter(h=>h.compareDocumentPosition(a)&Node.DOCUMENT_POSITION_FOLLOWING).filter(h=>h.tagName==='H2'||h.tagName==='H3').pop();return {title:clean(a.innerText||a.getAttribute('aria-label')),url:a.href,rel:a.rel||'',module_title:clean(prior?.innerText)||'Course content'}}).filter(x=>x.title).slice(0,300);
      const headings=[...document.querySelectorAll('h1,h2,h3,[role=heading]')].map(e=>({level:e.tagName.toLowerCase(),title:clean(e.innerText)})).filter(x=>x.title).slice(0,150);
      const videos=[...document.querySelectorAll('video,iframe')].slice(0,30).map(v=>({tag:v.tagName.toLowerCase(),title:clean(v.title||v.getAttribute('aria-label')),src:v.tagName==='VIDEO'?(v.currentSrc||v.src):v.src,duration:Number.isFinite(v.duration)?v.duration:null,current_time:v.currentTime??null,paused:v.paused??null,playback_rate:v.playbackRate??null,tracks:v.tagName==='VIDEO'?[...v.textTracks].map(t=>({kind:t.kind,label:t.label,language:t.language,mode:t.mode,cues:t.cues?[...t.cues].slice(0,200).map(c=>c.text):[]})):[]}));
      const controls=[...document.querySelectorAll('button,[role=button],a')].map(e=>({title:clean(e.innerText||e.getAttribute('aria-label')),role:e.getAttribute('role')||e.tagName.toLowerCase()})).filter(x=>/next|previous|complete|continue|expand|show more/i.test(x.title)).slice(0,60);
      const body=clean(document.body?.innerText).slice(0,20000);
      const activities=[...document.querySelectorAll('input,textarea,[contenteditable=true]')].slice(0,40).map(e=>({tag:e.tagName,type:e.type||null,label:clean(e.getAttribute('aria-label')||e.labels?.[0]?.innerText||e.placeholder)}));
      const exercises=[...document.querySelectorAll('[data-exercise],form[data-practice],form[data-graded]')].slice(0,20).map(e=>({kind:e.dataset.kind||'short_answer',prompt:clean(e.innerText||e.textContent).slice(0,4000),practice_explicit:e.dataset.practice==='true',graded_explicit:e.dataset.graded==='true',restricted:e.dataset.proctored==='true',expected_answer:e.dataset.expectedAnswer||null}));
      const transcriptNodes=[...document.querySelectorAll('[data-transcript],.transcript,[class*=transcript i],[id*=transcript i]')].slice(0,30).map(e=>clean(e.innerText||e.textContent)).filter(Boolean);
      const trackText=videos.flatMap(v=>v.tracks||[]).flatMap(t=>t.cues||[]);
      return {url:location.href,title:document.title,description:clean(document.querySelector('meta[name="description"]')?.content),text:body,transcript:[...transcriptNodes,...trackText].join(String.fromCharCode(10)).slice(0,100000),links,headings,videos,controls,activities,exercises,completionText:(body.match(/.{0,45}(completed|completion|progress|mark as done).{0,45}/ig)||[]).slice(0,20)};
    }""")


class BrowserManager:
    def __init__(self, profile: str | Path | None = None, *, headless: bool | None = None):
        self.profile = Path(profile or os.getenv("COURSEPILOT_PROFILE_DIR", "./playwright-profile")).resolve()
        self.profile.mkdir(parents=True, exist_ok=True)
        self.playwright = self.context = self.page = None
        self.target_origin = None
        self.state = "browser_disconnected"
        self.history: list[str] = []
        self.lock = asyncio.Lock()
        self.last_http_status = None
        self.headless = headless if headless is not None else os.getenv("COURSEPILOT_HEADLESS") == "1"

    def status(self):
        page_open = bool(self.page and not self.page.is_closed())
        return {"state": self.state if page_open else "browser_disconnected", "url": self.page.url if page_open else None,
                "title": self._title if page_open else None, "profile_persistent": True,
                "history": self.history[-30:], "note": "Authentication is user-confirmed; page loading alone is not treated as proof."}

    @property
    def _title(self):
        return getattr(self, "last_title", None)

    async def start(self, url: str):
        url = validate_url(url)
        async with self.lock:
            if self.context:
                await self.stop()
            self.target_origin = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
            self.playwright = await async_playwright().start()
            try:
                self.context = await self.playwright.chromium.launch_persistent_context(
                    str(self.profile), headless=self.headless, viewport={"width": 1400, "height": 900}, timeout=15000,
                    accept_downloads=False,
                    **({"executable_path": os.environ["COURSEPILOT_CHROMIUM_EXECUTABLE"]}
                       if os.getenv("COURSEPILOT_CHROMIUM_EXECUTABLE") else {}))
                async def guard_route(route):
                    request_url = route.request.url
                    if urlparse(request_url).scheme not in ("http", "https"):
                        await route.continue_()
                        return
                    try:
                        validate_url(request_url)
                    except ValueError:
                        await route.abort("blockedbyclient")
                        return
                    await route.continue_()
                await self.context.route("**/*", guard_route)
                self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
                self.page.on("framenavigated", lambda frame: self.history.append(frame.url) if frame == self.page.main_frame else None)
                response = await self.page.goto(url, wait_until="domcontentloaded", timeout=20000)
                self.last_http_status = response.status if response else None
                if self.last_http_status == 404:
                    raise ValueError("Course page was not found (HTTP 404).")
                self.last_title = await self.page.title()
                self.state = "waiting_for_user_login"
                return self.status()
            except Exception:
                await self.stop()
                raise

    async def confirm_login(self):
        if not self.page or self.page.is_closed():
            raise RuntimeError("No browser session is open.")
        current = urlparse(self.page.url)
        if f"{current.scheme}://{current.netloc}" != self.target_origin:
            raise ValueError("Return to the course domain before confirming authentication.")
        observation = await observe(self.page)
        # This state means the user explicitly confirmed, not that login was inferred.
        self.state = "course_page_ready"
        self.last_title = observation["title"]
        return observation

    async def inspect(self):
        if not self.page or self.page.is_closed():
            raise RuntimeError("No browser session is open.")
        data = await observe(self.page)
        self.last_title = data["title"]
        return data

    async def navigate(self, url: str):
        if not self.target_origin or f"{urlparse(url).scheme}://{urlparse(url).netloc}" != self.target_origin:
            raise ValueError("Navigation is limited to the authorized course origin.")
        url = validate_url(url)
        if not self.page or self.page.is_closed():
            raise RuntimeError("No browser session is open.")
        response = await self.page.goto(url, wait_until="domcontentloaded", timeout=int(os.getenv("COURSEPILOT_NAV_TIMEOUT_MS", "20000")))
        self.last_http_status = response.status if response else None
        if self.last_http_status == 404:
            raise RuntimeError("Page was not found (HTTP 404).")
        self.last_title = await self.page.title()
        return await self.inspect()

    async def scroll(self, pixels: int = 600):
        if not self.page or self.page.is_closed():
            raise RuntimeError("No browser session is open.")
        pixels = max(-2000, min(2000, int(pixels)))
        await self.page.evaluate("n => window.scrollBy({top:n,behavior:'instant'})", pixels)
        return {"url": self.page.url, "scroll_y": await self.page.evaluate("window.scrollY")}

    async def screenshot(self):
        if not self.page or self.page.is_closed():
            raise RuntimeError("No browser session is open.")
        return await self.page.screenshot(type="png", full_page=False, timeout=10000)

    async def stop(self):
        context, playwright = self.context, self.playwright
        self.context = self.page = self.playwright = None
        self.state = "browser_disconnected"
        if context:
            try:
                await context.close()
            except Exception:
                pass
        if playwright:
            try:
                await playwright.stop()
            except Exception:
                pass
