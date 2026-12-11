import os
import sqlite3
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path | None = None):
        base = Path(os.getenv("COURSEPILOT_DATA_DIR", "./data"))
        self.path = Path(path) if path else base / "coursepilot.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS courses (
                    id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL,
                    platform TEXT NOT NULL, status TEXT NOT NULL, mode TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_url TEXT
                );
                CREATE TABLE IF NOT EXISTS lessons (
                    id TEXT PRIMARY KEY, course_id TEXT NOT NULL, title TEXT NOT NULL,
                    url TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
                    evidence TEXT, module_title TEXT NOT NULL DEFAULT 'Course content',
                    position INTEGER NOT NULL DEFAULT 0, FOREIGN KEY(course_id) REFERENCES courses(id)
                );
                CREATE TABLE IF NOT EXISTS activities (
                    id TEXT PRIMARY KEY, lesson_id TEXT NOT NULL, activity_type TEXT NOT NULL,
                    status TEXT NOT NULL, evidence TEXT, FOREIGN KEY(lesson_id) REFERENCES lessons(id)
                );
                CREATE TABLE IF NOT EXISTS lesson_notes (
                    id TEXT PRIMARY KEY, lesson_id TEXT NOT NULL UNIQUE,
                    transcript TEXT NOT NULL, notes_json TEXT NOT NULL,
                    provider TEXT NOT NULL, created_at TEXT NOT NULL,
                    FOREIGN KEY(lesson_id) REFERENCES lessons(id)
                );
                CREATE TABLE IF NOT EXISTS knowledge (
                    id TEXT PRIMARY KEY, course_id TEXT NOT NULL, lesson_id TEXT,
                    kind TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
                    created_at TEXT NOT NULL, FOREIGN KEY(course_id) REFERENCES courses(id),
                    FOREIGN KEY(lesson_id) REFERENCES lessons(id)
                );
                CREATE TABLE IF NOT EXISTS exercises (
                    id TEXT PRIMARY KEY, lesson_id TEXT NOT NULL, kind TEXT NOT NULL,
                    classification TEXT NOT NULL, prompt TEXT NOT NULL,
                    proposed_answer TEXT, explanation TEXT, validation_json TEXT,
                    approval_status TEXT NOT NULL, status TEXT NOT NULL,
                    evidence TEXT, created_at TEXT NOT NULL,
                    FOREIGN KEY(lesson_id) REFERENCES lessons(id)
                );
                CREATE TABLE IF NOT EXISTS agent_jobs (
                    id TEXT PRIMARY KEY, course_id TEXT NOT NULL, mode TEXT NOT NULL,
                    status TEXT NOT NULL, checkpoint TEXT, current_lesson_id TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    FOREIGN KEY(course_id) REFERENCES courses(id)
                );
                CREATE TABLE IF NOT EXISTS agent_actions (
                    id TEXT PRIMARY KEY, job_id TEXT NOT NULL, action_type TEXT NOT NULL,
                    target TEXT NOT NULL, status TEXT NOT NULL, at TEXT NOT NULL,
                    result TEXT, error TEXT,
                    FOREIGN KEY(job_id) REFERENCES agent_jobs(id)
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, course_id TEXT NOT NULL,
                    at TEXT NOT NULL, message TEXT NOT NULL
                );
            """)
            columns = {r[1] for r in db.execute("PRAGMA table_info(lessons)")}
            if "module_title" not in columns:
                db.execute("ALTER TABLE lessons ADD COLUMN module_title TEXT NOT NULL DEFAULT 'Course content'")
            if "position" not in columns:
                db.execute("ALTER TABLE lessons ADD COLUMN position INTEGER NOT NULL DEFAULT 0")

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def create_course(self, course: dict[str, Any]) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO courses VALUES(?,?,?,?,?,?,?,?,?)", (
                course["id"], course["url"], course["title"], course["platform"],
                course["status"], course["mode"], course["created_at"],
                course["updated_at"], course.get("last_url")))
            for position, lesson in enumerate(course.get("lessons", [])):
                db.execute("INSERT INTO lessons(id,course_id,title,url,kind,status,evidence,module_title,position) VALUES(?,?,?,?,?,?,?,?,?)", (
                    lesson["id"], course["id"], lesson["title"], lesson["url"],
                    lesson["kind"], lesson["status"], lesson.get("evidence"), lesson.get("module_title", "Course content"), position))
            self.event(db, course["id"], "Course added. Ready for review.")

    @staticmethod
    def event(db, course_id: str, message: str) -> None:
        db.execute("INSERT INTO events(course_id,at,message) VALUES(?,?,?)", (course_id, now(), message))

    def list_courses(self):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM courses ORDER BY updated_at DESC").fetchall()
            return [self._course(db, row) for row in rows]

    def get_course(self, course_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
            return self._course(db, row) if row else None

    def get_lesson(self, lesson_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
            if not row:
                return None
            lesson = dict(row)
            lesson["course"] = db.execute("SELECT * FROM courses WHERE id=?", (lesson["course_id"],)).fetchone()
            return lesson

    def _course(self, db, row):
        course = dict(row)
        course["lessons"] = [dict(r) for r in db.execute("SELECT id,title,url,kind,status,evidence,module_title,position FROM lessons WHERE course_id=? ORDER BY position", (course["id"],))]
        grouped = {}
        for lesson in course["lessons"]:
            grouped.setdefault(lesson["module_title"], []).append(lesson)
        course["modules"] = [{"title": name, "lessons": lessons} for name, lessons in grouped.items()]
        course["events"] = [dict(r) for r in db.execute("SELECT at,message FROM events WHERE course_id=? ORDER BY id DESC LIMIT 50", (course["id"],))]
        course["processed_lessons"] = db.execute("SELECT COUNT(*) FROM lesson_notes n JOIN lessons l ON l.id=n.lesson_id WHERE l.course_id=?", (course["id"],)).fetchone()[0]
        course["exercise_count"] = db.execute("SELECT COUNT(*) FROM exercises e JOIN lessons l ON l.id=e.lesson_id WHERE l.course_id=?", (course["id"],)).fetchone()[0]
        course["progress"] = round(100 * sum(x["status"] == "completed" for x in course["lessons"]) / len(course["lessons"])) if course["lessons"] else 0
        return course

    def save_notes(self, lesson_id: str, transcript: str, notes: dict[str, Any], provider: str):
        with self.connect() as db:
            lesson = db.execute("SELECT course_id,title FROM lessons WHERE id=?", (lesson_id,)).fetchone()
            if not lesson:
                raise KeyError(lesson_id)
            stamp = now()
            db.execute("INSERT INTO lesson_notes VALUES(?,?,?,?,?,?) ON CONFLICT(lesson_id) DO UPDATE SET transcript=excluded.transcript,notes_json=excluded.notes_json,provider=excluded.provider,created_at=excluded.created_at",
                       (str(uuid.uuid4()), lesson_id, transcript, json.dumps(notes, ensure_ascii=False), provider, stamp))
            db.execute("DELETE FROM knowledge WHERE lesson_id=?", (lesson_id,))
            knowledge_items = [("summary", "Lesson summary", notes.get("summary", ""))]
            knowledge_items += [("concept", "Key concept", item) for item in notes.get("key_concepts", [])]
            knowledge_items += [("definition", "Definition", item) for item in notes.get("definitions", [])]
            for kind, title, content in knowledge_items:
                if content:
                    db.execute("INSERT INTO knowledge VALUES(?,?,?,?,?,?,?)", (str(uuid.uuid4()), lesson["course_id"], lesson_id, kind, title, str(content), stamp))
            db.execute("UPDATE lessons SET status=CASE WHEN status='pending' THEN 'processed' ELSE status END WHERE id=?", (lesson_id,))
            self.event(db, lesson["course_id"], f"Lesson notes saved for {lesson['title']}; platform completion remains unverified.")

    def get_notes(self, lesson_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM lesson_notes WHERE lesson_id=?", (lesson_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["notes"] = json.loads(result.pop("notes_json"))
            return result

    def search_knowledge(self, course_id: str, query: str, limit: int = 8):
        words = [word for word in query.lower().split() if len(word) > 2][:8]
        if not words:
            return []
        where = " OR ".join("lower(title || ' ' || content) LIKE ?" for _ in words)
        args = [course_id, *[f"%{word}%" for word in words], limit]
        with self.connect() as db:
            rows = db.execute(f"SELECT lesson_id,kind,title,content FROM knowledge WHERE course_id=? AND ({where}) ORDER BY created_at DESC LIMIT ?", args).fetchall()
            return [dict(row) for row in rows]

    def create_exercise(self, lesson_id: str, kind: str, classification: str, prompt: str, answer: str, explanation: str, validation: dict):
        exercise_id = str(uuid.uuid4())
        with self.connect() as db:
            db.execute("INSERT INTO exercises VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (exercise_id, lesson_id, kind, classification, prompt, answer, explanation, json.dumps(validation), "pending" if classification == "graded" else "not_required", "validated" if validation.get("passed") else "draft", None, now()))
        return self.get_exercise(exercise_id)

    def get_exercise(self, exercise_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM exercises WHERE id=?", (exercise_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["validation"] = json.loads(item.pop("validation_json") or "{}")
            return item

    def set_exercise_approval(self, exercise_id: str, approved: bool):
        with self.connect() as db:
            db.execute("UPDATE exercises SET approval_status=? WHERE id=? AND classification='graded'", ("approved" if approved else "rejected", exercise_id))
        return self.get_exercise(exercise_id)

    def create_job(self, course_id: str, mode: str):
        job_id, stamp = str(uuid.uuid4()), now()
        with self.connect() as db:
            db.execute("INSERT INTO agent_jobs VALUES(?,?,?,?,?,?,?,?)", (job_id, course_id, mode, "queued", None, None, stamp, stamp))
        return self.get_job(job_id)

    def get_job(self, job_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM agent_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return None
            job = dict(row)
            job["actions"] = [dict(r) for r in db.execute("SELECT * FROM agent_actions WHERE job_id=? ORDER BY at", (job_id,))]
            return job

    def list_jobs(self, course_id: str):
        with self.connect() as db:
            rows = db.execute("SELECT id FROM agent_jobs WHERE course_id=? ORDER BY created_at DESC", (course_id,)).fetchall()
            return [self.get_job(row["id"]) for row in rows]

    def interrupt_jobs(self):
        with self.connect() as db:
            db.execute("UPDATE agent_jobs SET status='paused',updated_at=? WHERE status IN ('running','queued')", (now(),))

    def update_job(self, job_id: str, status: str, checkpoint: str | None = None, lesson_id: str | None = None):
        with self.connect() as db:
            db.execute("UPDATE agent_jobs SET status=?,checkpoint=COALESCE(?,checkpoint),current_lesson_id=COALESCE(?,current_lesson_id),updated_at=? WHERE id=?", (status, checkpoint, lesson_id, now(), job_id))

    def add_action(self, job_id: str, action_type: str, target: str, status: str, result: str | None = None, error: str | None = None):
        with self.connect() as db:
            db.execute("INSERT INTO agent_actions VALUES(?,?,?,?,?,?,?,?)", (str(uuid.uuid4()), job_id, action_type, target, status, now(), result, error))

    def list_notes(self, course_id: str):
        with self.connect() as db:
            return [dict(r) | {"notes": json.loads(r["notes_json"])} for r in db.execute("SELECT n.* FROM lesson_notes n JOIN lessons l ON l.id=n.lesson_id WHERE l.course_id=? ORDER BY n.created_at", (course_id,))]

    def set_status(self, course_id: str, status: str):
        with self.connect() as db:
            db.execute("UPDATE courses SET status=?,updated_at=? WHERE id=?", (status, now(), course_id))
            self.event(db, course_id, f"Agent {status}.")

    def add_event(self, course_id: str, message: str):
        with self.connect() as db:
            self.event(db, course_id, message)

    def complete_lesson(self, course_id: str, lesson_id: str, evidence: str):
        with self.connect() as db:
            db.execute("UPDATE lessons SET status='completed',evidence=? WHERE id=? AND course_id=?", (evidence, lesson_id, course_id))
            self.event(db, course_id, f"Lesson completion recorded from user-confirmed evidence: {evidence[:160]}")
