"""Lightweight persistent course job coordinator with pause/stop checkpoints."""
from __future__ import annotations

import asyncio
import json
import uuid

from .exercises import detect_exercises, propose_solution
from .providers import configured_provider, summarize_transcript


class JobCoordinator:
    def __init__(self, store, browser):
        self.store, self.browser = store, browser
        self.tasks: dict[str, asyncio.Task] = {}
        self.resume_events: dict[str, asyncio.Event] = {}
        self.stopped: set[str] = set()

    async def start(self, course_id: str, mode: str):
        active = [j for j in self.store.list_jobs(course_id) if j["status"] in {"queued", "running", "paused", "awaiting_approval"}]
        if active:
            return active[0]
        course = self.store.get_course(course_id)
        if not course:
            raise KeyError(course_id)
        job = self.store.create_job(course_id, mode)
        self.resume_events[job["id"]] = asyncio.Event()
        self.resume_events[job["id"]].set()
        self.tasks[job["id"]] = asyncio.create_task(self._run(job["id"]))
        return job

    async def resume(self, job_id: str):
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(job_id)
        self.stopped.discard(job_id)
        event = self.resume_events.setdefault(job_id, asyncio.Event())
        event.set()
        if job_id not in self.tasks or self.tasks[job_id].done():
            self.tasks[job_id] = asyncio.create_task(self._run(job_id))
        self.store.update_job(job_id, "running")
        return self.store.get_job(job_id)

    def pause(self, job_id: str):
        event = self.resume_events.setdefault(job_id, asyncio.Event())
        event.clear()
        self.store.update_job(job_id, "paused")

    async def stop(self, job_id: str):
        self.stopped.add(job_id)
        task = self.tasks.get(job_id)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.store.update_job(job_id, "stopped")
        return self.store.get_job(job_id)

    async def _run(self, job_id: str):
        job = self.store.get_job(job_id)
        if not job:
            return
        course = self.store.get_course(job["course_id"])
        if job["mode"] == "observe":
            self.store.update_job(job_id, "completed", "roadmap_ready")
            return
        if not self.browser.status().get("url"):
            self.store.add_action(job_id, "observe", course["url"], "blocked", error="Browser session is not connected.")
            self.store.update_job(job_id, "blocked", "browser_disconnected")
            return
        start_index = int(job.get("checkpoint") or "0")
        self.store.update_job(job_id, "running")
        try:
            for index in range(start_index, len(course["lessons"])):
                if job_id in self.stopped:
                    self.store.update_job(job_id, "stopped", str(index))
                    return
                event = self.resume_events.setdefault(job_id, asyncio.Event())
                await event.wait()
                lesson = course["lessons"][index]
                if self.store.get_notes(lesson["id"]):
                    self.store.update_job(job_id, "running", str(index + 1))
                    continue
                action_id = str(uuid.uuid4())
                self.store.update_job(job_id, "running", str(index), lesson["id"])
                self.store.add_action(job_id, "navigate_and_observe", lesson["url"], "started")
                try:
                    page = await self.browser.navigate(lesson["url"])
                    text = page.get("transcript") or page.get("text", "")
                    notes = summarize_transcript(text)
                    self.store.save_notes(lesson["id"], text, notes, notes_provider_name())
                    self.store.add_action(job_id, "analyze_lesson", lesson["title"], "completed", result=f"Saved notes ({notes['segments']} segment(s)); platform completion not inferred.")
                    for detected in detect_exercises(page):
                        knowledge = self.store.search_knowledge(course["id"], detected["prompt"])
                        draft = propose_solution(detected, knowledge)
                        saved = self.store.create_exercise(lesson["id"], draft["kind"], draft["classification"], draft["prompt"], draft.get("answer") or "", draft["explanation"], draft["validation"])
                        self.store.add_action(job_id, "draft_exercise", saved["id"], "awaiting_approval" if draft["approval_required"] else "validated", result=json.dumps({"classification": draft["classification"], "submitted": False}))
                        if draft["approval_required"]:
                            self.store.update_job(job_id, "awaiting_approval", str(index), lesson["id"])
                            event.clear()
                            await event.wait()
                    self.store.update_job(job_id, "running", str(index + 1))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.store.add_action(job_id, "process_lesson", lesson["url"], "failed", error=type(exc).__name__)
                    self.store.update_job(job_id, "failed", str(index))
                    self.store.add_event(course["id"], f"Agent paused at {lesson['title']} after {type(exc).__name__}; review and resume.")
                    return
            self.store.update_job(job_id, "completed", str(len(course["lessons"])))
        except asyncio.CancelledError:
            self.store.update_job(job_id, "stopped")
            raise


def notes_provider_name():
    from .providers import configured_provider
    return configured_provider().name
