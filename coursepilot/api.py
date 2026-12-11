import asyncio
import os
import uuid
from contextlib import asynccontextmanager

from datetime import datetime, timezone

from urllib.parse import urlparse



from fastapi import FastAPI, HTTPException, Request

from fastapi.responses import HTMLResponse, Response, FileResponse, PlainTextResponse

from pydantic import BaseModel, Field, HttpUrl



from .browser import BrowserManager, inspect_page, validate_url

from .store import Store
from .exercises import detect_exercises, propose_solution
from .orchestration import JobCoordinator
from .providers import ProviderError, configured_provider, summarize_transcript
from .sandbox import run_python, run_readonly_sql
from pathlib import Path
from playwright.sync_api import sync_playwright



@asynccontextmanager
async def lifespan(app):
    store.interrupt_jobs()
    yield


app = FastAPI(title="CoursePilot AI", version="0.1.0", lifespan=lifespan)

store = Store()

browser = BrowserManager()
coordinator = JobCoordinator(store, browser)

discovery_log: list[dict] = []





class CourseRequest(BaseModel):

    url: HttpUrl

    mode: str = "observe"





class EvidenceRequest(BaseModel):

    evidence: str = Field(min_length=8, max_length=1000)





class NavigateRequest(BaseModel):

    url: HttpUrl





class ScrollRequest(BaseModel):

    pixels: int = Field(default=600, ge=-2000, le=2000)


class CodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=12000)
    timeout_seconds: float = Field(default=2, ge=0.2, le=5)


class SQLRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)


class JobRequest(BaseModel):
    mode: str = "assisted"


class ApprovalRequest(BaseModel):
    approved: bool


class PlaybackRequest(BaseModel):
    action: str





@app.middleware("http")

async def local_only(request: Request, call_next):

    host = request.client.host if request.client else ""

    if host not in {"127.0.0.1", "::1", "localhost", "testclient"}:

        return Response("CoursePilot API is restricted to localhost.", status_code=403)

    return await call_next(request)





def record(message: str):

    discovery_log.append({"at": datetime.now(timezone.utc).isoformat(), "message": message})

    del discovery_log[:-100]







def classify(title: str) -> str:

    s = title.lower()

    return "exercise" if any(x in s for x in ("quiz", "exercise", "assignment", "practice", "challenge")) else "lesson"





@app.get("/api/courses")

def courses():

    return store.list_courses()





@app.post("/api/courses")

async def add_course(req: CourseRequest):

    if req.mode not in {"observe", "assisted", "autonomous"}:

        raise HTTPException(400, "Mode must be observe, assisted, or autonomous.")

    try:

        url = validate_url(str(req.url))

    except ValueError as exc:

        raise HTTPException(400, str(exc)) from exc

    try:

        page = await inspect_page(url)

    except Exception as exc:

        raise HTTPException(422, f"Could not inspect page: {type(exc).__name__}. Check the URL or try again after signing in manually.")

    origin = f"{urlparse(url).scheme}://{urlparse(url).netloc}"

    candidates = []

    seen = set()

    for link in page["links"]:

        title, href = link["title"], link["url"]

        if href != url and href not in seen and len(title) < 180:

            candidates.append({"id": str(uuid.uuid4()), "title": title, "url": href, "kind": classify(title), "status": "pending"})

            seen.add(href)

    # Keep discovery conservative: all candidates come from same-origin visible links.

    lessons = candidates[:100]

    course = {"id": str(uuid.uuid4()), "url": url, "title": page["title"], "platform": urlparse(url).hostname,

              "status": "ready", "mode": req.mode, "created_at": datetime.now(timezone.utc).isoformat(),

              "updated_at": datetime.now(timezone.utc).isoformat(), "last_url": url, "lessons": lessons}

    store.create_course(course)

    store.add_event(course["id"], f"Inspected page and found {len(lessons)} same-site links. Review the outline before learning.")

    return store.get_course(course["id"])





@app.get("/api/courses/{course_id}")

def get_course(course_id: str):

    course = store.get_course(course_id)

    if not course:

        raise HTTPException(404, "Course not found")

    return course





@app.post("/api/browser/start")

async def start_browser(req: CourseRequest):

    try:

        result = await browser.start(str(req.url))

        record("Persistent browser opened. Waiting for user authentication confirmation.")

        return result

    except Exception as exc:

        record(f"Browser start failed: {type(exc).__name__}")

        raise HTTPException(422, f"Browser could not start: {type(exc).__name__}. Install Chromium with 'python -m playwright install chromium'.") from exc





@app.get("/api/browser/status")

def browser_status():

    return browser.status()





@app.post("/api/browser/login-confirmed")

async def login_confirmed():

    try:

        observation = await browser.confirm_login()

        record("User confirmed the browser session. Current page inspected.")

        return {"state": "course_page_ready", "page": observation}

    except (RuntimeError, ValueError) as exc:

        raise HTTPException(409, str(exc)) from exc





@app.post("/api/browser/inspect")

async def inspect_current():

    try:

        page = await browser.inspect()

        record(f"Inspected current page: {page['title'][:120]}")

        return page

    except Exception as exc:

        raise HTTPException(409, f"Page inspection failed: {type(exc).__name__}") from exc





@app.post("/api/browser/navigate")

async def navigate(req: NavigateRequest):

    try:

        return await browser.navigate(str(req.url))

    except ValueError as exc:

        raise HTTPException(400, str(exc)) from exc

    except Exception as exc:

        raise HTTPException(409, f"Navigation failed: {type(exc).__name__}") from exc





@app.post("/api/browser/scroll")

async def scroll(req: ScrollRequest):

    try:

        return await browser.scroll(req.pixels)

    except Exception as exc:

        raise HTTPException(409, str(exc)) from exc





@app.get("/api/browser/screenshot")

async def screenshot():

    try:

        image = await browser.screenshot()

        return Response(image, media_type="image/png", headers={"Cache-Control": "no-store"})

    except Exception as exc:

        raise HTTPException(409, str(exc)) from exc





@app.post("/api/browser/stop")

async def stop_browser():

    await browser.stop()

    record("Persistent browser stopped.")

    return browser.status()





@app.get("/api/activity")

def activity():

    return list(reversed(discovery_log))





@app.post("/api/discover")

async def discover_current():

    try:

        page = await browser.inspect()

    except Exception as exc:

        raise HTTPException(409, f"Start a browser session and confirm login first: {type(exc).__name__}") from exc

    origin = f"{urlparse(page['url']).scheme}://{urlparse(page['url']).netloc}"

    seen, lessons = set(), []

    module = "Course content"

    for link in page["links"]:

        href, title = link["url"], link["title"]

        if not href.startswith(origin + "/") or href in seen or href == page["url"]:

            continue

        seen.add(href)

        kind = classify(title)

        lessons.append({"id": str(uuid.uuid4()), "title": title, "url": href, "kind": kind, "status": "pending", "module_title": link.get("module_title", module)})

    course = {"id": str(uuid.uuid4()), "url": page["url"], "title": page["title"] or page["url"],

              "platform": urlparse(page["url"]).hostname, "status": "ready", "mode": "observe",

              "created_at": datetime.now(timezone.utc).isoformat(), "updated_at": datetime.now(timezone.utc).isoformat(),

              "last_url": page["url"], "lessons": lessons[:150]}

    store.create_course(course)

    store.add_event(course["id"], f"Course discovery stored {len(course['lessons'])} same-origin lesson candidates; review before use.")

    record(f"Discovered {len(course['lessons'])} same-origin links from {page['title'][:100]}.")

    return store.get_course(course["id"])





@app.post("/api/courses/{course_id}/{action}")

async def control(course_id: str, action: str, req: JobRequest | None = None):

    if action == "jobs":
        if req and req.mode not in {"observe", "assisted", "autonomous"}:
            raise HTTPException(400, "Invalid execution mode")
        try:
            return await coordinator.start(course_id, req.mode if req else "assisted")
        except KeyError as exc:
            raise HTTPException(404, "Course not found") from exc

    if not store.get_course(course_id):

        raise HTTPException(404, "Course not found")

    states = {"pause": "paused", "resume": "running", "stop": "stopped"}

    if action not in states:

        raise HTTPException(400, "Unknown action")

    store.set_status(course_id, states[action])

    return store.get_course(course_id)





@app.post("/api/courses/{course_id}/lessons/{lesson_id}/verify")

def verify_lesson(course_id: str, lesson_id: str, req: EvidenceRequest):

    course = store.get_course(course_id)

    if not course or not any(x["id"] == lesson_id for x in course["lessons"]):

        raise HTTPException(404, "Lesson not found")

    if len(req.evidence.strip()) < 8:

        raise HTTPException(400, "Provide observable platform evidence (for example, the visible completed indicator).")

    store.complete_lesson(course_id, lesson_id, req.evidence.strip())

    return store.get_course(course_id)





@app.get("/", response_class=HTMLResponse)

def home():

    return HTML


@app.get("/demo/slow", response_class=HTMLResponse)
async def demo_slow():
    await asyncio.sleep(1)
    return "<title>Slow demo page</title>"


@app.get("/demo/lesson-1", response_class=HTMLResponse)
def demo_lesson_one():
    return """<!doctype html><title>Semantic HTML</title><h1>Semantic HTML</h1><video controls><source src='/demo/clip.webm' type='video/webm'><track kind='captions' src='/demo/captions.vtt' srclang='en' label='English' default></video><section class='transcript'><h2>Lesson transcript</h2><p data-transcript>Semantic HTML gives meaning to document structure. The main element identifies the dominant content. A nav element groups navigation links. For example, use a header for introductory content and a footer for closing information.</p></section><h2>Module 1: HTML</h2><a href='/demo/quiz'>Practice quiz</a><a href='/demo/graded'>Graded assessment</a><a href='/demo/lesson-2'>Next lesson</a><div style='height:1200px'></div>"""


@app.get("/demo/lesson-2", response_class=HTMLResponse)
def demo_lesson_two():
    return """<!doctype html><title>CSS Layout</title><h1>CSS Layout</h1><h2>Module 2: CSS</h2><details open><summary>Flexbox example</summary><p class='transcript'>Flexbox arranges items along a main axis. Use justify-content to distribute space. For example, display flex creates a flex formatting context.</p></details><video controls></video><a href='/demo/broken'>Recovery test page</a>"""


@app.get("/demo/quiz", response_class=HTMLResponse)
def demo_quiz():
    return """<!doctype html><title>Practice Quiz</title><h1>Practice: Semantic HTML</h1><div data-exercise data-kind='multiple_choice' data-practice='true' data-expected-answer='main'><p>Which element identifies the dominant content of a page?</p><label><input type=radio name=q value=main> main</label><label><input type=radio name=q value=div> div</label></div>"""


@app.get("/demo/graded", response_class=HTMLResponse)
def demo_graded():
    return """<!doctype html><title>Graded Assessment</title><h1>Graded Assessment</h1><div data-exercise data-kind='short_answer' data-graded='true'><p>Explain when semantic elements should be used. This assessment counts toward your grade.</p><textarea></textarea><button>Submit assessment</button></div>"""


@app.get("/demo/broken", response_class=HTMLResponse)
def demo_broken():
    return HTMLResponse("Demo recovery fixture failed intentionally.", status_code=500)


@app.get("/demo/captions.vtt")
def demo_captions():
    return PlainTextResponse("WEBVTT\n\n00:00:00.000 --> 00:00:04.000\nSemantic HTML gives meaning to document structure.\n", media_type="text/vtt")


@app.get("/demo/clip.webm")
def demo_clip():
    return FileResponse("coursepilot/assets/demo-clip.webm", media_type="video/webm")


@app.get("/demo", response_class=HTMLResponse)
def demo():
    return DEMO





HTML = r'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CoursePilot AI</title><style>

:root{color-scheme:light;--bg:#f5f7fb;--panel:#fff;--line:#dbe2ee;--muted:#596579;--accent:#2563eb;--green:#16845b}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:#172033;font:15px/1.55 system-ui,Segoe UI,sans-serif}header{padding:16px 5vw;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;background:#fff;position:sticky;top:0;z-index:2}header strong{font-size:20px}main{max-width:1000px;margin:30px auto;padding:0 24px}.hero{margin-bottom:20px}.hero h1{font-size:30px;margin:0 0 6px;letter-spacing:-.02em}.muted{color:var(--muted)}.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:22px;margin:16px 0;box-shadow:0 2px 8px #1d35570b}form{display:grid;grid-template-columns:1fr 170px auto;gap:10px}input,select,button{padding:11px 13px;border-radius:9px;border:1px solid #cbd5e1;background:#fff;color:#172033;font:inherit}input:focus,select:focus,button:focus-visible{outline:3px solid #93c5fd;outline-offset:1px}button{background:var(--accent);color:#fff;border:0;font-weight:650;cursor:pointer}button:hover{background:#1d4ed8}button.secondary{background:#eff4fb;color:#1e3a5f;border:1px solid #d5dfec}.course{cursor:pointer}.row{display:flex;justify-content:space-between;gap:15px;align-items:center}.bar{height:8px;background:#e7edf5;border-radius:8px;margin-top:14px}.bar i{display:block;height:100%;background:var(--green);border-radius:8px}.pill{font-size:12px;background:#edf3ff;padding:5px 9px;border-radius:20px;color:#244b86}li{margin:12px 0}.tiny{font-size:12px}.notice{color:#536277}.actions{display:flex;gap:8px;flex-wrap:wrap}.step-title{display:flex;align-items:center;gap:12px;margin:0 0 6px}.step-number{display:inline-grid;place-items:center;flex:0 0 32px;height:32px;border-radius:50%;background:#e8f0ff;color:#1d4ed8;font-weight:750}.step-help{margin:0 0 16px 44px;color:var(--muted)}#message,#browser-state,#job-state{margin-top:12px;padding:10px 12px;border-radius:8px;background:#f3f6fa}#learning-output{background:#f7f9fc;border:1px solid var(--line);border-radius:10px;padding:14px;color:#172033}@media(max-width:700px){form{grid-template-columns:1fr}.row{align-items:flex-start;flex-direction:column}main{padding:0 14px}}

</style></head><body><header><strong>CoursePilot <span class="pill">LOCAL</span></strong><span class="muted">Your course study companion</span></header><main><section class="hero"><h1>Study a course, one step at a time</h1><div class="muted">Add your course, sign in in the browser, discover its lessons, then study with notes and progress tracking.</div></section><section class="panel"><h2>AI setup</h2><div id="provider-status" class="muted">Checking setup…</div></section><section class="panel"><h2 class="step-title"><span class="step-number">1</span> Add your course</h2><p class="step-help">Paste the course page address, then continue to the browser to sign in if needed.</p><form id="add"><input id="url" type="url" placeholder="Paste a course link, e.g. https://…" required><button>Continue in browser</button></form><div id="message" class="muted"></div></section><section class="panel"><h2 class="step-title"><span class="step-number">2</span> Open and sign in</h2><p class="step-help">Private courses need you to sign in manually in the browser window. CoursePilot never asks for your password.</p><div class="actions"><input id="browser-url" type="url" placeholder="Paste course link here" aria-label="Course link for browser"><button onclick="startBrowser()">Open course browser</button><button class="secondary" onclick="confirmLogin()">I’m signed in</button></div><div id="browser-state" class="muted" aria-live="polite">Checking browser…</div><details style="margin-top:12px"><summary>Advanced browser actions</summary><div class="actions" style="margin-top:10px"><button class="secondary" onclick="inspectBrowser()">Preview current page</button><button class="secondary" onclick="stopBrowser()">Close browser</button></div><img id="screenshot" style="display:none;max-width:100%;margin-top:16px;border-radius:10px"><h3>Recent activity</h3><div id="activity" class="tiny muted"></div></details></section><section class="panel"><h2 class="step-title"><span class="step-number">3</span> Find course lessons</h2><p class="step-help">With the course open and signed in, choose Discover lessons. CoursePilot saves a course outline for you.</p><button onclick="discover()">Discover lessons</button><h3>Your courses</h3><div id="courses"></div></section><section class="panel"><h2 class="step-title"><span class="step-number">4</span> Study and review</h2><p class="step-help">Choose a course, select a lesson, and create notes. The guided agent can work through discovered pages and pause at checkpoints.</p><div class="actions"><select id="lesson-select"><option value="">Select a discovered lesson</option></select><button onclick="processLesson()">Make lesson notes</button><button class="secondary" onclick="startAgent('assisted')">Start guided agent</button><button class="secondary" onclick="showReport()">View course report</button></div><div class="actions" style="margin-top:10px"><button class="secondary" onclick="jobAction('pause')">Pause agent</button><button class="secondary" onclick="jobAction('resume')">Resume agent</button><button class="secondary" onclick="jobAction('stop')">Stop agent</button><button class="secondary" onclick="draftExercise()">Draft practice help</button><button class="secondary" onclick="videoAction('play')">Play lesson video</button><button class="secondary" onclick="videoAction('pause')">Pause lesson video</button></div><div id="job-state" class="muted" aria-live="polite">Add or choose a course to see its lessons here.</div><pre id="learning-output" style="white-space:pre-wrap;max-height:420px;overflow:auto"></pre></section><section id="detail"></section></main><script>

const $=s=>document.querySelector(s);async function browserStatus(){try{let s=await fetch('/api/browser/status').then(r=>r.json());$('#browser-state').textContent=`${s.state.replaceAll('_',' ')} · ${s.url||'no active page'}`;if(s.url)$('#browser-url').value=s.url}catch(e){}}window.startBrowser=async()=>{try{let r=await fetch('/api/browser/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:$('#browser-url').value,mode:'observe'})});let d=await r.json();if(!r.ok)throw Error(d.detail);$('#browser-state').textContent=`${d.state.replaceAll('_',' ')} · Sign in manually in Chromium, then confirm here.`;browserStatus()}catch(e){$('#browser-state').textContent=e.message}};window.confirmLogin=async()=>{let r=await fetch('/api/browser/login-confirmed',{method:'POST'}),d=await r.json();$('#browser-state').textContent=r.ok?'Authentication confirmed by user; page is ready.':d.detail};window.inspectBrowser=async()=>{let r=await fetch('/api/browser/inspect',{method:'POST'}),d=await r.json();if(!r.ok){$('#browser-state').textContent=d.detail;return}$('#browser-state').textContent=`${d.title} · ${d.url} · ${d.links.length} visible links`;$('#screenshot').src='/api/browser/screenshot?ts='+Date.now();$('#screenshot').style.display='block'};window.discover=async()=>{let r=await fetch('/api/discover',{method:'POST'}),d=await r.json();if(!r.ok){$('#browser-state').textContent=d.detail;return}await load();show(d.id)};window.stopBrowser=async()=>{await fetch('/api/browser/stop',{method:'POST'});$('#screenshot').style.display='none';browserStatus()};async function loadSettings(){try{let s=await api('/api/settings');$('#provider-status').textContent=`${s.provider} · API key ${s.api_key_configured?'configured':'not configured'}${s.mock_notice?' · '+s.mock_notice:''}`}catch(e){$('#provider-status').textContent=e.message}}async function logs(){let a=await fetch('/api/activity').then(r=>r.json());$('#activity').innerHTML=a.map(x=>`${esc(x.at)} - ${esc(x.message)}`).join('<br>')||'No discovery activity yet.'}async function api(path,opts={}){let r=await fetch(path,{headers:{'Content-Type':'application/json'},...opts});let d=await r.json();if(!r.ok)throw Error(d.detail||'Request failed');return d}function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}async function load(){let cs=await api('/api/courses');$('#courses').innerHTML=cs.length?cs.map(c=>`<div class="panel course" onclick="show('${c.id}')"><div class="row"><div><b>${esc(c.title)}</b><div class="muted tiny">${esc(c.platform)} · ${c.lessons.length} discovered links</div></div><span class="pill">${esc(c.status)}</span></div><div class="bar"><i style="width:${c.progress}%"></i></div><div class="tiny muted">${c.progress}% verified</div></div>`).join(''):'<div class="panel muted">No courses yet.</div>'}window.show=async id=>{window.currentCourse=id;let c=await api('/api/courses/'+id);$('#lesson-select').innerHTML='<option value="">Select a discovered lesson</option>'+c.lessons.map(l=>`<option value="${l.id}">${esc(l.module_title)} / ${esc(l.title)}</option>`).join('');$('#detail').innerHTML=`<div class="panel"><div class="row"><div><h2>${esc(c.title)}</h2><div class="muted">${esc(c.url)} · ${esc(c.mode)} mode</div></div><div class="actions"><button class="secondary" onclick="ctl('${id}','pause')">Pause</button><button class="secondary" onclick="ctl('${id}','resume')">Resume</button><button class="secondary" onclick="ctl('${id}','stop')">Stop</button></div></div><h3>Discovered structure</h3>${c.modules.map(m=>`<h4>${esc(m.title)}</h4><ul>${m.lessons.map(l=>`<li><a target="_blank" rel="noreferrer" href="${esc(l.url)}">${esc(l.title)}</a> <span class="pill">${esc(l.kind)} · ${esc(l.status)}</span></li>`).join('')}</ul>`).join('')||'<div class="muted">No links discovered.</div>'}<h3>Discovered links (${c.lessons.length})</h3><ul>${c.lessons.map(l=>`<li><a target="_blank" rel="noreferrer" href="${esc(l.url)}">${esc(l.title)}</a> <span class="pill">${esc(l.kind)} · ${esc(l.status)}</span>${l.status==='pending'?` <button class="secondary tiny" onclick="verify('${id}','${l.id}')">Record visible completion</button>`:''}</li>`).join('')||'<li class="muted">No same-site lesson links found.</li>'}</ul><h3>Recent activity</h3><ul>${c.events.map(e=>`<li class="tiny muted">${esc(e.at)} — ${esc(e.message)}</li>`).join('')}</ul></div>`};window.ctl=async(id,a)=>{await api(`/api/courses/${id}/${a}`,{method:'POST'});await load();show(id)};window.verify=async(id,l)=>{let evidence=prompt('Describe the platform-visible completion indicator:');if(evidence){await api(`/api/courses/${id}/lessons/${l}/verify`,{method:'POST',body:JSON.stringify({evidence})});await load();show(id)}};window.currentCourse=null;window.currentJob=null;window.currentExercise=null;function selectedLesson(){if(!$('#lesson-select').value)throw Error('Select a discovered lesson first.');return $('#lesson-select').value}window.startAgent=async mode=>{if(!window.currentCourse)throw Error('Open a course card first.');let j=await api(`/api/courses/${window.currentCourse}/jobs`,{method:'POST',body:JSON.stringify({mode})});window.currentJob=j.id;$('#job-state').textContent=`Agent ${j.status} (${j.mode})`;refreshJob()};window.jobAction=async action=>{if(!window.currentJob)throw Error('Start an agent job first.');let j=await api(`/api/jobs/${window.currentJob}/${action}`,{method:'POST'});$('#job-state').textContent=`Agent ${j.status} · checkpoint ${j.checkpoint||'start'}`};async function refreshJob(){if(!window.currentJob)return;try{let j=await api(`/api/jobs/${window.currentJob}`);let pending=j.actions.find(a=>a.status==='awaiting_approval');if(pending)window.currentExercise=pending.target;$('#job-state').textContent=`Agent ${j.status} · checkpoint ${j.checkpoint||'start'}${pending?' · exercise approval needed':''}`;if(['queued','running','awaiting_approval','paused'].includes(j.status))setTimeout(refreshJob,1500)}catch(e){}}window.processLesson=async()=>{try{let d=await api(`/api/lessons/${selectedLesson()}/process`,{method:'POST'});$('#learning-output').textContent=JSON.stringify(d,null,2)}catch(e){$('#learning-output').textContent=e.message}};window.draftExercise=async()=>{try{let d=await api(`/api/lessons/${selectedLesson()}/exercises/draft`,{method:'POST'});window.currentExercise=d.exercise.id;$('#learning-output').textContent=JSON.stringify(d,null,2)}catch(e){$('#learning-output').textContent=e.message}};window.approveExercise=async()=>{try{if(!window.currentExercise)throw Error('Draft an exercise first.');let d=await api(`/api/exercises/${window.currentExercise}/approval`,{method:'POST',body:JSON.stringify({approved:true})});$('#learning-output').textContent=JSON.stringify(d,null,2)}catch(e){$('#learning-output').textContent=e.message}};window.showReport=async()=>{try{if(!window.currentCourse)throw Error('Open a course card first.');$('#learning-output').textContent=JSON.stringify(await api(`/api/courses/${window.currentCourse}/report`),null,2)}catch(e){$('#learning-output').textContent=e.message}};window.videoAction=async action=>{try{let id=selectedLesson();if(action==='play'){await api(`/api/lessons/${id}/video`);$('#learning-output').textContent=JSON.stringify(await api('/api/browser/video/playback',{method:'POST',body:JSON.stringify({action})}),null,2)}else $('#learning-output').textContent=JSON.stringify(await api('/api/browser/video/playback',{method:'POST',body:JSON.stringify({action})}),null,2)}catch(e){$('#learning-output').textContent=e.message}};$('#add').onsubmit=async e=>{e.preventDefault();$('#browser-url').value=$('#url').value;$('#message').textContent='Opening the course browser…';await startBrowser()};load();browserStatus();logs();loadSettings();setInterval(browserStatus,5000);setInterval(logs,3000);

</script></body></html>'''



@app.get("/demo/login", response_class=HTMLResponse)
def demo_login():
    return """<!doctype html><title>Demo sign in</title><h1>CoursePilot Demo Login</h1><form method="post"><label>Name <input name="username" required></label><button>Sign in</button></form>"""


@app.post("/demo/login")
def demo_login_submit():
    response = Response("<h1>Signed in</h1><a href='/demo/private'>Continue to private lesson</a>", media_type="text/html")
    response.set_cookie("coursepilot_demo_auth", "demo-session", max_age=3600, httponly=True, samesite="lax")
    return response


@app.get("/demo/private", response_class=HTMLResponse)
def demo_private(request: Request):
    if request.cookies.get("coursepilot_demo_auth") != "demo-session":
        return HTMLResponse("<h1>Sign in required</h1><a href='/demo/login'>Sign in</a>", status_code=401)
    return "<title>Private demo lesson</title><h1>Private lesson</h1><p>Authenticated demo session is active.</p>"


DEMO = """<!doctype html><html><head><title>Demo: Web Foundations</title><meta name=description content='CoursePilot local demo course'></head><body><h1>Web Foundations</h1><p>Practice course for local discovery.</p><h2>Module 1: HTML</h2><a href='/demo/lesson-1'>Lesson 1: Semantic HTML</a><a href='/demo/quiz'>Practice Quiz</a><a href='/demo/graded'>Graded Assessment</a><h2>Module 2: CSS</h2><a href='/demo/lesson-2'>Lesson 2: Layout</a><a href='https://example.com/outside'>Off-site</a><video controls></video><button>Next lesson</button><div>Mark as complete</div><div style='height:1200px'></div></body></html>"""


# Phase 3-6 APIs: processing, memory, exercises, agent jobs, and honest reporting.
def _require_lesson(lesson_id: str):
    lesson = store.get_lesson(lesson_id)
    if not lesson:
        raise HTTPException(404, "Lesson not found")
    return lesson


@app.get("/api/health")
def health():
    try:
        with store.connect() as db:
            db.execute("SELECT 1").fetchone()
        database = "ok"
    except Exception:
        database = "error"
    try:
        with sync_playwright() as playwright:
            executable = playwright.chromium.executable_path
            chromium = "available" if Path(executable).exists() else "missing"
    except Exception:
        executable, chromium = None, "error"
    return {"status": "ok" if database == "ok" else "degraded", "database": database,
            "browser_connected": bool(browser.status().get("url")), "chromium_path": executable,
            "chromium": chromium,
            "ai_provider": os.getenv("COURSEPILOT_AI_PROVIDER", "mock"),
            "ai_key_configured": bool(os.getenv("COURSEPILOT_AI_API_KEY"))}


@app.get("/api/settings")
def settings():
    provider = os.getenv("COURSEPILOT_AI_PROVIDER", "mock")
    return {"provider": provider, "model": os.getenv("COURSEPILOT_AI_MODEL", ""),
            "api_key_configured": bool(os.getenv("COURSEPILOT_AI_API_KEY")),
            "live_ai_available": provider in {"openai", "openai_compatible"} and bool(os.getenv("COURSEPILOT_AI_API_KEY")),
            "mock_notice": "Deterministic test/demo provider, not live AI." if provider == "mock" else None}


@app.post("/api/providers/test")
def provider_test():
    try:
        provider = configured_provider()
        reply = provider.generate("Reply with exactly OK.", "Health check. Reply OK.")
        return {"provider": provider.name, "ok": bool(reply), "live": provider.name != "mock"}
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/lessons/{lesson_id}/video")
async def lesson_video(lesson_id: str):
    lesson = _require_lesson(lesson_id)
    try:
        page = await browser.navigate(lesson["url"])
        try:
            await browser.page.wait_for_function("() => { const v=document.querySelector('video'); return !v || v.readyState >= 1; }", timeout=4000)
            page = await browser.inspect()
        except Exception:
            pass
    except Exception as exc:
        raise HTTPException(409, f"Open the matching authorized browser session first: {type(exc).__name__}") from exc
    return {"lesson_id": lesson_id, "players": page.get("videos", []),
            "transcript_available": bool(page.get("transcript")),
            "transcript_source": "caption tracks or visible transcript text" if page.get("transcript") else None,
            "playback": [{k: v for k, v in item.items() if k in {"duration", "current_time", "paused", "playback_rate"}} for item in page.get("videos", [])]}


@app.post("/api/lessons/{lesson_id}/process")
async def process_lesson(lesson_id: str):
    lesson = _require_lesson(lesson_id)
    try:
        page = await browser.navigate(lesson["url"])
        transcript = page.get("transcript") or page.get("text", "")
        notes = summarize_transcript(transcript)
        provider = configured_provider()
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(409, f"Lesson processing failed: {type(exc).__name__}") from exc
    store.save_notes(lesson_id, transcript, notes, provider.name)
    return {"lesson_id": lesson_id, "provider": provider.name, "notes": notes,
            "content_processed": True, "platform_completion_verified": False}


@app.get("/api/lessons/{lesson_id}/notes")
def lesson_notes(lesson_id: str):
    _require_lesson(lesson_id)
    notes = store.get_notes(lesson_id)
    if not notes:
        raise HTTPException(404, "No saved notes for this lesson")
    return notes


@app.get("/api/courses/{course_id}/knowledge")
def course_knowledge(course_id: str, q: str = ""):
    if not store.get_course(course_id):
        raise HTTPException(404, "Course not found")
    if len(q) > 300:
        raise HTTPException(400, "Search query is too long")
    return store.search_knowledge(course_id, q)


@app.post("/api/lessons/{lesson_id}/exercises/draft")
async def draft_exercises(lesson_id: str):
    lesson = _require_lesson(lesson_id)
    try:
        page = await browser.navigate(lesson["url"])
        detected = detect_exercises(page)
        if not detected:
            raise HTTPException(404, "No supported exercise controls detected")
        knowledge = store.search_knowledge(lesson["course_id"], detected[0]["prompt"])
        draft = propose_solution(detected[0], knowledge)
        exercise = store.create_exercise(lesson_id, draft["kind"], draft["classification"], draft["prompt"], draft.get("answer") or "", draft["explanation"], draft["validation"])
        return {"exercise": exercise, "submitted": False, "approval_required": draft["approval_required"]}
    except HTTPException:
        raise
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(409, f"Exercise inspection failed: {type(exc).__name__}") from exc


@app.post("/api/exercises/{exercise_id}/approval")
def exercise_approval(exercise_id: str, req: ApprovalRequest):
    exercise = store.get_exercise(exercise_id)
    if not exercise:
        raise HTTPException(404, "Exercise draft not found")
    if exercise["classification"] == "restricted":
        raise HTTPException(403, "Restricted assessments cannot be approved for automated handling")
    if exercise["classification"] not in {"graded", "unclear"}:
        raise HTTPException(400, "This practice draft does not require an approval checkpoint")
    updated = store.set_exercise_approval(exercise_id, req.approved)
    return {"exercise": updated, "submitted": False, "message": "Approval recorded; CoursePilot does not submit graded assessments."}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "Agent job not found")
    return job


@app.post("/api/jobs/{job_id}/{action}")
async def job_control(job_id: str, action: str):
    if not store.get_job(job_id):
        raise HTTPException(404, "Agent job not found")
    if action == "pause":
        coordinator.pause(job_id)
        return store.get_job(job_id)
    if action == "resume":
        return await coordinator.resume(job_id)
    if action == "stop":
        return await coordinator.stop(job_id)
    raise HTTPException(400, "Action must be pause, resume, or stop")


@app.get("/api/courses/{course_id}/report")
def course_report(course_id: str):
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "Course not found")
    lessons = course["lessons"]
    verified = [lesson for lesson in lessons if lesson["status"] == "completed"]
    processed = [lesson for lesson in lessons if lesson["status"] == "processed"]
    return {"course_id": course_id, "course": course["title"], "platform": course["platform"],
            "modules": len(course["modules"]), "lessons": len(lessons), "lessons_processed": len(processed) + len(verified),
            "lessons_platform_verified_complete": len(verified), "exercises": course["exercise_count"],
            "progress_percent": course["progress"], "complete": bool(lessons) and len(verified) == len(lessons),
            "completion_confidence": "verified" if lessons and len(verified) == len(lessons) else "incomplete_or_unverified",
            "remaining_requirements": [lesson["title"] for lesson in lessons if lesson["status"] != "completed"]}


@app.post("/api/sandbox/python")
def sandbox_python(req: CodeRequest):
    return run_python(req.code, req.timeout_seconds)


@app.post("/api/sandbox/sql")
def sandbox_sql(req: SQLRequest):
    return run_readonly_sql(req.query)


@app.post("/api/browser/video/playback")
async def browser_video_playback(req: PlaybackRequest):
    if req.action not in {"play", "pause"}:
        raise HTTPException(400, "Action must be play or pause")
    if not browser.page or browser.page.is_closed():
        raise HTTPException(409, "Browser is disconnected")
    try:
        player = browser.page.locator("video").first
        if req.action == "play":
            await player.evaluate("v => v.play()")
            result = True
        else:
            await player.evaluate("v => v.pause()")
            result = True
        page = await browser.inspect()
        return {"action": req.action, "accepted": result, "players": page.get("videos", [])}
    except Exception as exc:
        raise HTTPException(409, f"Video control failed: {type(exc).__name__}") from exc
