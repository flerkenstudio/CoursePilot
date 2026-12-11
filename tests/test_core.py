import pytest
import sqlite3
from coursepilot.browser import validate_url
from coursepilot.store import Store
from coursepilot.api import classify

def test_url_blocks_private_and_credentials():
    with pytest.raises(ValueError): validate_url("http://127.0.0.1/course")
    with pytest.raises(ValueError): validate_url("https://user:pass@example.com/course")

def test_local_fixture_opt_in():
    assert validate_url("http://localhost:8000/demo", allow_local=True)

def test_classifies_exercises():
    assert classify("Unit 2 Quiz") == "exercise"
    assert classify("Lesson: Basics") == "lesson"

def test_store_persists_modules_and_progress(tmp_path):
    db=Store(tmp_path/"test.sqlite3")
    c={"id":"c1","url":"https://example.com/course","title":"Course","platform":"example.com","status":"ready","mode":"observe","created_at":"now","updated_at":"now","lessons":[{"id":"l1","title":"Lesson","url":"https://example.com/l1","kind":"lesson","status":"pending","module_title":"Module 1"}]}
    db.create_course(c)
    loaded=db.get_course("c1")
    assert loaded["modules"][0]["title"] == "Module 1"
    assert loaded["progress"] == 0
    db.complete_lesson("c1","l1","Visible completion badge")
    assert db.get_course("c1")["progress"] == 100

def test_store_migrates_existing_phase1_schema(tmp_path):
    path=tmp_path/"legacy.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE courses(id TEXT PRIMARY KEY,url TEXT,title TEXT,platform TEXT,status TEXT,mode TEXT,created_at TEXT,updated_at TEXT,last_url TEXT);
        CREATE TABLE lessons(id TEXT PRIMARY KEY,course_id TEXT,title TEXT,url TEXT,kind TEXT,status TEXT,evidence TEXT);
        CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT,course_id TEXT,at TEXT,message TEXT);
        INSERT INTO courses VALUES('legacy','https://example.com','Legacy','example.com','ready','observe','now','now','https://example.com');
        INSERT INTO lessons VALUES('lesson','legacy','Existing lesson','https://example.com/lesson','lesson','pending',NULL);
        """)
    store=Store(path)
    migrated=store.get_course("legacy")
    assert migrated["lessons"][0]["module_title"] == "Course content"
    assert migrated["modules"][0]["lessons"][0]["title"] == "Existing lesson"
