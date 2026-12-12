from __future__ import annotations
from types import SimpleNamespace
import pytest
from main import run_cli

class FakeGraph:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    def invoke(self, payload, config):
        self.calls.append((payload, config))
        if self.exc:
            raise self.exc
        return self.result


def factory_for(graph, recorded):
    def factory(*, max_attempts):
        recorded.append(max_attempts)
        return graph
    return factory


def completed():
    return {
        "status": "completed",
        "plan": SimpleNamespace(project_name="task_manager"),
        "attempts": 1,
        "workspace": "generated_projects/task_manager_1234",
        "review_result": {"status": "approved"},
        "test_report": {"status": "passed", "passed": 12, "failed": 0, "errors": 0},
        "error_report": {},
    }


def test_cli_success_prints_summary_and_exits_zero(capsys):
    graph = FakeGraph(completed())
    factory_calls = []
    exit_code = run_cli(["--request", "Build task manager"],
                        workflow_factory=factory_for(graph, factory_calls))
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Status: completed" in output
    assert "Project: task_manager" in output
    assert "12 passed" in output
    assert "Workspace: generated_projects/task_manager_1234" in output
    assert graph.calls == [({"request": "Build task manager"}, {"recursion_limit": 65})]
    assert factory_calls == [3]


def test_cli_interactive_input_when_request_missing(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "  Build a validator  ")
    graph = FakeGraph(completed())
    assert run_cli([], workflow_factory=lambda **kwargs: graph) == 0
    assert graph.calls[0][0] == {"request": "Build a validator"}


@pytest.mark.parametrize("value", ["", "   ", "a" * 2001])
def test_cli_invalid_request_stops_before_workflow(value, capsys):
    calls = []
    assert run_cli(["--request", value], workflow_factory=lambda **kwargs: calls.append(1)) == 2
    assert calls == []
    assert "request must contain" in capsys.readouterr().err


def test_cli_max_attempts_passed_to_workflow():
    graph = FakeGraph(completed())
    calls = []
    assert run_cli(["--request", "Build a project", "--max-attempts", "2"],
                   workflow_factory=factory_for(graph, calls)) == 0
    assert calls == [2]


@pytest.mark.parametrize("invalid", ["0", "5", "abc"])
def test_cli_rejects_invalid_max_attempts(invalid):
    with pytest.raises(SystemExit) as raised:
        run_cli(["--request", "Task manager", "--max-attempts", invalid])
    assert raised.value.code == 2


def test_cli_review_rejection_exits_one(capsys):
    graph = FakeGraph({"status": "changes_requested", "attempts": 3,
                       "review_result": {"status": "changes_requested"}})
    assert run_cli(["--request", "Build a project"], workflow_factory=lambda **kwargs: graph) == 1
    assert "maximum attempts" in capsys.readouterr().out


def test_cli_test_failures_exits_one(capsys):
    graph = FakeGraph({"status": "tests_failed", "attempts": 3,
                       "test_report": {"status": "failed", "passed": 6, "failed": 3, "errors": 0}})
    assert run_cli(["--request", "Build a project"], workflow_factory=lambda **kwargs: graph) == 1
    out = capsys.readouterr().out
    assert "6 passed, 3 failed" in out
    assert "allowed Developer attempts" in out


def test_cli_structured_error_report(capsys):
    graph = FakeGraph({"status": "environment_error", "error_report": {
        "stage": "preflight", "code": "environment_unavailable",
        "message": "Docker sandbox is not ready"}})
    assert run_cli(["--request", "Build a project"], workflow_factory=lambda **kwargs: graph) == 1
    output = capsys.readouterr().out
    assert "preflight / environment_unavailable" in output
    assert "Docker sandbox is not ready" in output


def test_cli_does_not_leak_unhandled_exception(capsys):
    secret = "OPENROUTER_API_KEY=DO_NOT_EXPOSE"
    graph = FakeGraph(exc=RuntimeError(secret))
    assert run_cli(["--request", "Build a project"], workflow_factory=lambda **kwargs: graph) == 1
    output = capsys.readouterr()
    assert secret not in output.err + output.out
    assert "workflow could not start or finish" in output.err


def test_cli_handles_non_dictionary_graph_result(capsys):
    graph = FakeGraph(result=None)
    assert run_cli(["--request", "Build a project"], workflow_factory=lambda **kwargs: graph) == 1
    assert "invalid result" in capsys.readouterr().err


def test_cli_eof_without_interactive_input(monkeypatch, capsys):
    def raise_eof(prompt):
        raise EOFError()
    monkeypatch.setattr("builtins.input", raise_eof)
    assert run_cli([], workflow_factory=lambda **kwargs: None) == 2
    assert "no request provided" in capsys.readouterr().err


def test_cli_cancelled_during_workflow(capsys):
    graph = FakeGraph(exc=KeyboardInterrupt())
    assert run_cli(["--request", "Build a project"], workflow_factory=lambda **kwargs: graph) == 130
    assert "Cancelled" in capsys.readouterr().err


def test_cli_help_exits_without_loading_workflow(capsys):
    with pytest.raises(SystemExit) as raised:
        run_cli(["--help"])
    assert raised.value.code == 0
    assert "--max-attempts" in capsys.readouterr().out


def test_cli_prints_blocking_reviewer_issues(capsys):
    graph = FakeGraph({
        "status": "changes_requested",
        "plan": SimpleNamespace(project_name="library_management"),
        "attempts": 3,
        "review_result": {
            "status": "changes_requested",
            "summary": "  An operation is missing.  ",
            "issues": [
                {"filename": "library.py", "severity": "major",
                 "description": "Borrowing books lacks validation.",
                 "suggestion": "Check availability before borrowing."},
                {"filename": "models.py", "severity": "minor",
                 "description": "Prefer a shorter annotation.",
                 "suggestion": "Use list instead of List."},
            ],
        },
    })
    assert run_cli(["--request", "Build a library"],
                   workflow_factory=lambda **kwargs: graph) == 1
    output = capsys.readouterr().out
    assert "Reviewer summary: An operation is missing." in output
    assert "[major] library.py: Borrowing books lacks validation." in output
    assert "Suggested fix: Check availability before borrowing." in output
    assert "Prefer a shorter annotation" not in output
