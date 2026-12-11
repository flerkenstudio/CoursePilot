import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.error
import urllib.request

import pytest


def request(base, path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


@pytest.mark.integration
def test_live_http_browser_api_and_restart(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update({"COURSEPILOT_ALLOW_LOCAL_FIXTURES": "1", "COURSEPILOT_HEADLESS": "1",
                "COURSEPILOT_DATA_DIR": str(tmp_path / "data"),
                "COURSEPILOT_PROFILE_DIR": str(tmp_path / "profile"),
                "COURSEPILOT_NAV_TIMEOUT_MS": "250"})

    def start():
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "coursepilot.api:app",
                                 "--host", "127.0.0.1", "--port", str(port)],
                                cwd=os.getcwd(), env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        for _ in range(100):
            if proc.poll() is not None:
                raise AssertionError("Uvicorn exited during startup")
            try:
                status, _, _ = request(base, "/api/browser/status")
                if status == 200:
                    return proc
            except Exception:
                time.sleep(0.1)
        proc.terminate()
        raise AssertionError("Uvicorn did not become ready")

    proc = start()
    course = base + "/demo"
    try:
        assert request(base, "/")[0] == 200
        assert request(base, "/docs")[0] == 200
        health = json.loads(request(base, "/api/health")[2])
        assert health["database"] == "ok" and health["chromium"] == "available"
        assert request(base, "/demo")[0] == 200
        status, _, _ = request(base, "/api/browser/start", "POST", {"url": course, "mode": "observe"})
        assert status == 200
        assert json.loads(request(base, "/api/browser/status")[2])["state"] == "waiting_for_user_login"
        status, _, body = request(base, "/api/browser/start", "POST", {"url": course, "mode": "observe"})
        assert status == 200 and json.loads(body)["state"] == "waiting_for_user_login"
        status, _, body = request(base, "/api/browser/login-confirmed", "POST")
        assert status == 200 and json.loads(body)["state"] == "course_page_ready"
        status, _, body = request(base, "/api/browser/inspect", "POST")
        observed = json.loads(body)
        assert status == 200 and observed["title"] == "Demo: Web Foundations"
        status, _, image = request(base, "/api/browser/screenshot")
        assert status == 200 and image.startswith(b"\x89PNG\r\n\x1a\n")
        status, _, body = request(base, "/api/browser/scroll", "POST", {"pixels": 500})
        assert status == 200 and json.loads(body)["scroll_y"] >= 0
        status, _, body = request(base, "/api/discover", "POST")
        assert status == 200
        course_data = json.loads(body)
        titles = {lesson["title"] for lesson in course_data["lessons"]}
        assert "Lesson 1: Semantic HTML" in titles
        assert all("example.com" not in lesson["url"] for lesson in course_data["lessons"])
        assert {module["title"] for module in course_data["modules"]} >= {"Module 1: HTML", "Module 2: CSS"}
        lesson_one = next(item for item in course_data["lessons"] if item["title"] == "Lesson 1: Semantic HTML")
        status, _, video_body = request(base, f"/api/lessons/{lesson_one['id']}/video")
        video = json.loads(video_body)
        assert status == 200 and video["transcript_available"]
        assert video["players"] and video["players"][0]["duration"] == 2
        playback = request(base, "/api/browser/video/playback", "POST", {"action": "play"})
        assert playback[0] == 200
        time.sleep(0.25)
        playback_state = json.loads(request(base, "/api/browser/inspect", "POST")[2])["videos"][0]
        assert playback_state["paused"] is False and playback_state["current_time"] > 0
        assert request(base, "/api/browser/video/playback", "POST", {"action": "pause"})[0] == 200
        status, _, notes_body = request(base, f"/api/lessons/{lesson_one['id']}/process", "POST")
        notes = json.loads(notes_body)
        assert status == 200 and notes["provider"] == "mock" and notes["notes"]["summary"]
        assert json.loads(request(base, f"/api/lessons/{lesson_one['id']}/notes")[2])["notes"]["key_concepts"]
        quiz = next(item for item in course_data["lessons"] if item["title"] == "Practice Quiz")
        status, _, draft_body = request(base, f"/api/lessons/{quiz['id']}/exercises/draft", "POST")
        draft = json.loads(draft_body)
        assert status == 200 and draft["exercise"]["classification"] == "practice"
        assert draft["exercise"]["validation"]["passed"] and not draft["submitted"]
        graded = next(item for item in course_data["lessons"] if item["title"] == "Graded Assessment")
        status, _, graded_body = request(base, f"/api/lessons/{graded['id']}/exercises/draft", "POST")
        graded_draft = json.loads(graded_body)
        assert status == 200 and graded_draft["approval_required"]
        approval = request(base, f"/api/exercises/{graded_draft['exercise']['id']}/approval", "POST", {"approved": True})
        assert approval[0] == 200 and not json.loads(approval[2])["submitted"]
        assert request(base, f"/api/courses/{course_data['id']}/report")[0] == 200
        job = json.loads(request(base, f"/api/courses/{course_data['id']}/jobs", "POST", {"mode": "assisted"})[2])
        assert request(base, f"/api/jobs/{job['id']}/pause", "POST")[0] == 200
        assert request(base, f"/api/jobs/{job['id']}/resume", "POST")[0] == 200
        for _ in range(100):
            current = json.loads(request(base, f"/api/jobs/{job['id']}")[2])
            if current["status"] == "awaiting_approval":
                break
            if current["status"] in {"failed", "blocked", "completed"}:
                raise AssertionError(f"Agent ended before graded approval checkpoint: {current['status']}")
            time.sleep(0.1)
        else:
            raise AssertionError("Agent did not reach the graded approval checkpoint")
        approval_action = next(a for a in current["actions"] if a["action_type"] == "draft_exercise" and a["status"] == "awaiting_approval")
        approval_url = "/api/exercises/" + urllib.parse.quote(approval_action["target"], safe="") + "/approval"
        assert request(base, approval_url, "POST", {"approved": True})[0] == 200
        assert request(base, f"/api/jobs/{job['id']}/resume", "POST")[0] == 200
        for _ in range(100):
            current = json.loads(request(base, f"/api/jobs/{job['id']}")[2])
            if current["status"] in {"failed", "blocked", "completed"}:
                break
            time.sleep(0.1)
        assert current["status"] == "completed"
        report = json.loads(request(base, f"/api/courses/{course_data['id']}/report")[2])
        assert not report["complete"] and report["completion_confidence"] == "incomplete_or_unverified"
        status, _, _ = request(base, "/api/browser/navigate", "POST", {"url": "https://example.com/offsite"})
        assert status == 400
        status, _, _ = request(base, "/api/browser/navigate", "POST", {"url": base + "/demo/slow"})
        assert status == 409
        status, _, _ = request(base, "/api/browser/navigate", "POST", {"url": base + "/missing"})
        assert status == 409
        status, _, _ = request(base, "/api/browser/start", "POST", {"url": "ftp://bad.example/course"})
        assert status == 422
        request(base, "/api/browser/stop", "POST")
        request(base, "/api/browser/stop", "POST")
        assert json.loads(request(base, "/api/browser/status")[2])["state"] == "browser_disconnected"
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    proc = start()
    try:
        stored = json.loads(request(base, "/api/courses")[2])
        assert any(item["id"] == course_data["id"] for item in stored)
    finally:
        request(base, "/api/browser/stop", "POST")
        proc.terminate()
        proc.wait(timeout=10)
