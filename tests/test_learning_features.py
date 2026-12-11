import json

from coursepilot.exercises import classify_activity, propose_solution
from coursepilot.providers import MockProvider, segment_text, summarize_transcript
from coursepilot.providers import ProviderError, configured_provider
from coursepilot.sandbox import run_python, run_readonly_sql
from coursepilot.store import Store


def test_mock_notes_chunk_and_persist_knowledge(tmp_path):
    transcript = "Semantic HTML gives meaning to page structure. The main element identifies dominant content. " * 100
    chunks = segment_text(transcript, 800)
    assert len(chunks) > 1
    notes = summarize_transcript(transcript, MockProvider())
    assert notes["summary"] and notes["segments"] == len(segment_text(transcript))
    store = Store(tmp_path / "memory.sqlite3")
    course = {"id":"c","url":"https://example.com","title":"Course","platform":"example.com","status":"ready","mode":"observe","created_at":"t","updated_at":"t","lessons":[{"id":"l","title":"Lesson","url":"https://example.com/l","kind":"lesson","status":"pending"}]}
    store.create_course(course)
    store.save_notes("l", transcript, notes, "mock")
    assert store.get_notes("l")["notes"]["summary"]
    assert store.search_knowledge("c", "semantic structure")
    assert store.get_course("c")["processed_lessons"] == 1
    assert store.get_course("c")["progress"] == 0


def test_exercise_classification_and_approval(tmp_path):
    assert classify_activity({"practice_explicit": True, "prompt": "Question"}) == "practice"
    assert classify_activity({"prompt": "Counts toward your grade"}) == "graded"
    assert classify_activity({"prompt": "Question"}) == "unclear"
    draft = propose_solution({"practice_explicit": True, "kind": "multiple_choice", "prompt": "Which tag?", "expected_answer": "main"}, [], MockProvider())
    assert draft["validation"]["passed"] and not draft["approval_required"]
    graded = propose_solution({"graded_explicit": True, "prompt": "Explain the topic"}, [], MockProvider())
    assert graded["approval_required"] and not graded["validation"]["passed"]


def test_restricted_subprocess_and_read_only_sql():
    assert run_python("print(1 + 2)")["output"] == "3"
    assert not run_python("import os")["passed"]
    timed = run_python("for i in range(10000):\n for j in range(10000):\n  x = i * j", timeout_seconds=0.2)
    assert not timed["passed"] and timed["error"] == "Execution timed out."
    assert run_readonly_sql("SELECT value FROM demo ORDER BY number")["rows"] == [("alpha",), ("beta",)]
    assert not run_readonly_sql("DELETE FROM demo")["passed"]


def test_live_provider_fails_closed_without_key(monkeypatch):
    monkeypatch.setenv("COURSEPILOT_AI_PROVIDER", "openai_compatible")
    monkeypatch.delenv("COURSEPILOT_AI_API_KEY", raising=False)
    try:
        configured_provider()
    except ProviderError as exc:
        assert "not configured" in str(exc)
    else:
        raise AssertionError("Live provider must require a user-supplied API key")
