from app import __main__ as cli
from app.agent import Answer


def test_demo_builds_then_asks_each_question(monkeypatch, capsys):  # T7: single demo command
    asked = []
    monkeypatch.setattr("app.build.build", lambda: "DQ summary")
    monkeypatch.setattr("app.agent.ask", lambda q: asked.append(q) or Answer(q, "SELECT 1", [{"n": 1}], "ok", "ok"))
    assert cli.main(["demo"]) == 0
    out = capsys.readouterr().out
    assert asked == cli.DEMO_QUESTIONS and out.startswith("DQ summary") and out.count("SQL:") == 3


def test_demo_exit_code_on_error(monkeypatch):
    monkeypatch.setattr("app.build.build", lambda: "DQ summary")
    monkeypatch.setattr("app.agent.ask", lambda q: Answer(q, None, [], "x", "error", "LLMError: down"))
    assert cli.main(["demo"]) == 1
