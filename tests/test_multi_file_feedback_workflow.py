
from __future__ import annotations
from pathlib import Path
import pytest
from workflows.development_workflow import (
    _review_feedback, _revision_plan, _test_feedback,
    build_multi_file_feedback_workflow,
)
from agents.planner import plan_multi_file_project
from schemas.project import MultiFilePlan
from tools.project_files import create_project_workspace, save_project_module


@pytest.fixture
def plan() -> MultiFilePlan:
    return MultiFilePlan.model_validate({
        "project_name": "task_manager",
        "goal": "Build a small in-memory task manager",
        "requirements": ["Store tasks", "Complete tasks"],
        "modules": [
            {"filename": "models.py", "responsibility": "Define the task model",
             "public_symbols": ["Task"], "depends_on": []},
            {"filename": "manager.py", "responsibility": "Manage task lifecycle",
             "public_symbols": ["TaskManager"], "depends_on": ["models.py"]},
        ],
        "integration_tests": ["Create and complete tasks"],
    })


TEST_CODE = (
    "import models\nimport manager\n\n"
    + "\n\n".join(f"def test_case_{i}():\n    assert True" for i in range(8))
    + "\n"
)


def build_team(
    tmp_path,
    plan,
    *,
    review_sequence=None,
    docker_sequence=None,
    fail_stage=None,
    max_attempts=3,
    recorded_plans=None,
    developer_errors=None,
):
    """Use REAL workspace files, but mock all AI and Docker calls."""
    calls = []
    review_sequence = review_sequence or ["approved"]
    docker_sequence = docker_sequence or ["passed"]
    review_count = 0
    docker_count = 0

    def mark(stage):
        calls.append(stage)
        if fail_stage == stage:
            raise TimeoutError("private OPENROUTER_API_KEY hidden")

    def preflight():
        mark("preflight")
        return {"ready": fail_stage != "unavailable"}

    def planner(request):
        mark("planner")
        assert request == "Build task manager"
        return plan

    def developer(p):
        mark("developer")
        if recorded_plans is not None:
            recorded_plans.append(p)
        workspace = create_project_workspace(p, root=tmp_path)
        if developer_errors:
            index = min(
                calls.count("developer") - 1,
                len(developer_errors) - 1,
            )
            error = developer_errors[index]

            if error is not None:
                return {
                    "status": "failed",
                    "workspace": str(workspace),
                    "error": error,
                }
        save_project_module(p, workspace, "models.py", "class Task:\n    pass\n", root=tmp_path)
        save_project_module(p, workspace, "manager.py", "from models import Task\nclass TaskManager:\n    pass\n", root=tmp_path)

        if fail_stage == "developer_result":
            return {
                "status": "failed",
                "workspace": str(workspace),
                "error": {
                    "code": "write_failed",
                    "message": "Could not write module",
                },
            }

        return {"status": "completed", "workspace": str(workspace), "created_modules": ["models.py", "manager.py"]}

    def reviewer(p, workspace):
        nonlocal review_count
        mark("reviewer")
        status = review_sequence[min(review_count, len(review_sequence) - 1)]
        review_count += 1
        return {"status": status, "approved": status == "approved",
                "issues": ([{"filename": "manager.py", "severity": "major", "description": "TaskManager has no operations",
                             "suggestion": "Implement create and complete"}] if status == "changes_requested" else []),
                "error": {"code": "review_failure", "message": "Review unavailable"}}

    def tester(p, workspace):
        mark("tester")

        if fail_stage == "tester_result":
            return {
                "status": "failed",
                "error": {
                    "code": "generation_failure",
                    "message": "Generation failed",
                },
            }

        if fail_stage == "tester_missing_file":
            return {"status": "generated", "test_count": 8}

        path = Path(workspace) / f"test_{p.project_name}.py"
        path.write_text(TEST_CODE, encoding="utf-8")
        return {"status": "generated", "test_count": 8, "test_filename": path.name}

    def docker(p, workspace):
        nonlocal docker_count
        mark("docker")
        status = docker_sequence[min(docker_count, len(docker_sequence) - 1)]
        docker_count += 1
        path = Path(workspace) / "test_task_manager.py"
        assert path.read_text(encoding="utf-8") == TEST_CODE
        return {"status": status, "passed": 8 if status == "passed" else 3,
                "failed": 0 if status == "passed" else 5,
                "stdout": "5 failed, 3 passed\nE AssertionError in manager.py",
                "error": {"code": "docker_unavailable", "message": "Docker cannot run"}}

    graph = build_multi_file_feedback_workflow(
        preflight=preflight, planner=planner, developer=developer,
        reviewer=reviewer, tester=tester, docker=docker,
        projects_root=tmp_path, max_attempts=max_attempts,
    )
    return graph, calls


def run(graph):
    return graph.invoke(
        {"request": "Build task manager"},
        config={"recursion_limit": 65},
    )


def test_success_first_attempt(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan)
    result = run(graph)
    assert result["status"] == "completed"
    assert result["attempts"] == 1
    assert len(result["attempt_workspaces"]) == 1
    assert calls == ["preflight", "planner", "developer", "reviewer", "tester", "docker"]
    assert result["plan"] == plan
    assert result["test_report"]["passed"] == 8


def test_review_rejection_repairs_in_new_workspace(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, review_sequence=["changes_requested", "approved"])
    result = run(graph)
    assert result["status"] == "completed"
    assert result["attempts"] == 2
    assert calls.count("planner") == 1
    assert calls.count("developer") == 2
    assert calls.count("tester") == 1
    assert len(set(result["attempt_workspaces"])) == 2
    assert all(Path(folder).is_dir() for folder in result["attempt_workspaces"])


def test_feedback_is_supplied_to_developer_without_mutating_plan(tmp_path, plan):
    received = []
    graph, calls = build_team(tmp_path, plan, review_sequence=["changes_requested", "approved"],
                              recorded_plans=received)
    revised = _revision_plan(plan, "manager.py: Missing create_task")
    assert "Missing create_task" in revised.requirements[-1]
    assert plan.requirements == ["Store tasks", "Complete tasks"]
    assert revised.modules == plan.modules
    assert revised.project_name == plan.project_name
    assert run(graph)["status"] == "completed"
    assert len(received) == 2
    assert received[0].requirements == plan.requirements
    assert "TaskManager has no operations" in received[1].requirements[-1]
    assert received[1].modules == plan.modules


def test_pytest_failure_retries_with_same_frozen_suite(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, docker_sequence=["failed", "passed"])
    result = run(graph)
    assert result["status"] == "completed"
    assert result["attempts"] == 2
    assert calls.count("developer") == 2
    assert calls.count("reviewer") == 2
    assert calls.count("tester") == 1
    assert calls.count("docker") == 2
    assert result["tester_result"]["reused"] is True
    assert len(result["attempt_workspaces"]) == 2
    assert all((Path(folder) / "test_task_manager.py").read_text(encoding="utf-8") == TEST_CODE
               for folder in result["attempt_workspaces"])


def test_review_attempt_limit_is_honored(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, review_sequence=["changes_requested"], max_attempts=3)
    result = run(graph)
    assert result["status"] == "changes_requested"
    assert result["attempts"] == 3
    assert calls.count("developer") == 3
    assert calls.count("tester") == 0
    assert calls.count("planner") == 1


def test_pytest_attempt_limit_is_honored(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, docker_sequence=["failed"], max_attempts=3)
    result = run(graph)
    assert result["status"] == "tests_failed"
    assert result["attempts"] == 3
    assert calls.count("tester") == 1
    assert calls.count("docker") == 3


def test_max_attempts_one_disables_repair(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, docker_sequence=["failed"], max_attempts=1)
    result = run(graph)
    assert result["status"] == "tests_failed"
    assert result["attempts"] == 1
    assert calls.count("developer") == 1


def test_docker_infrastructure_error_is_not_retried(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, docker_sequence=["error"])
    result = run(graph)
    assert result["status"] == "docker_error"
    assert result["attempts"] == 1
    assert calls.count("developer") == 1
    assert result["error_report"]["code"] == "docker_unavailable"


def test_provider_timeout_is_not_retried_as_whole_agent(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, fail_stage="developer")
    result = run(graph)
    assert result["status"] == "developer_error"
    assert result["attempts"] == 1
    assert "private" not in str(result)
    assert calls.count("developer") == 1


def test_preflight_blocks_planner(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, fail_stage="unavailable")
    assert run(graph)["status"] == "environment_error"
    assert calls == ["preflight"]


def test_tester_error_does_not_start_docker(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, fail_stage="tester_missing_file")
    result = run(graph)
    assert result["status"] == "tester_error"
    assert calls == ["preflight", "planner", "developer", "reviewer", "tester"]


def test_planner_error_does_not_start_developer(tmp_path, plan):
    graph, calls = build_team(tmp_path, plan, fail_stage="planner")
    result = run(graph)
    assert result["status"] == "planning_error"
    assert calls == ["preflight", "planner"]
    assert "OPENROUTER_API_KEY" not in str(result)
    assert result["error_report"]["code"] == "model_timeout"


@pytest.mark.parametrize("value", [0, 5, True, "3", None])
def test_invalid_attempt_limits_rejected(tmp_path, plan, value):
    with pytest.raises(ValueError):
        build_multi_file_feedback_workflow(projects_root=tmp_path, max_attempts=value)


def test_feedback_helpers_are_bounded_and_actionable():
    result = {"issues": [{"filename": "models.py", "severity": "minor", "description": "Minor", "suggestion": "Ignore"},
                         {"filename": "manager.py", "severity": "major", "description": "Broken operation", "suggestion": "Fix return"}]}
    review = _review_feedback(result)
    assert "Broken operation" in review and "Minor" not in review
    assert len(review) <= 4000
    assert len(_test_feedback({"stdout": "X" * 6000})) <= 4000

    with pytest.raises(ValueError):
        _revision_plan(MultiFilePlan.model_validate({
            "project_name": "abc", "goal": "Create simple app", "requirements": ["One"],
            "modules": [{"filename": "a.py", "responsibility": "First model", "public_symbols": ["A"], "depends_on": []},
                        {"filename": "b.py", "responsibility": "Second model", "public_symbols": ["B"], "depends_on": ["a.py"]}],
            "integration_tests": ["Working"],
        }), "")


@pytest.mark.parametrize("stage,code", [
    ("developer", "write_failed"),
    ("reviewer", "review_failure"),
    ("tester", "generation_failure"),
])
def test_failed_stage_result_stops_workflow(tmp_path, plan, stage, code):
    graph, calls = build_team(
        tmp_path, plan,
        fail_stage=f"{stage}_result",
        review_sequence=["failed"] if stage == "reviewer" else None,
    )
    result = run(graph)

    expected_status = "review_error" if stage == "reviewer" else f"{stage}_error"
    assert result["status"] == expected_status
    assert result["error_report"]["stage"] == stage
    assert result["error_report"]["code"] == code
    assert result["attempts"] == 1
    assert calls[-1] == stage

    if stage == "developer":
        assert Path(result["workspace"]).is_dir()


@pytest.mark.parametrize("stage", ["tester", "docker"])
def test_stage_exception_is_handled_safely(tmp_path, plan, stage):
    graph, calls = build_team(tmp_path, plan, fail_stage=stage)
    result = run(graph)

    assert result["status"] == f"{stage}_error"
    assert result["error_report"]["code"] == "model_timeout"
    assert result["attempts"] == 1
    assert "OPENROUTER_API_KEY" not in str(result)
    assert calls[-1] == stage


def test_planner_provider_error_is_preserved():
    class AuthenticationError(Exception):
        pass

    class FakePlanner:
        def invoke(self, payload, config=None):
            raise AuthenticationError("secret-api-key")

    graph = build_multi_file_feedback_workflow(
        preflight=lambda: {"ready": True},
        planner=lambda request: plan_multi_file_project(request, planner=FakePlanner()),
        developer=lambda plan: pytest.fail("Developer must not run"),
    )

    result = run(graph)
    assert result["status"] == "planning_error"
    assert result["error_report"]["stage"] == "planner"
    assert result["error_report"]["code"] == "authentication_error"
    assert result["error_report"]["retryable"] is False
    assert "secret-api-key" not in str(result)



def test_invalid_module_triggers_repair(tmp_path, plan):
    received = []

    error = {
        "filename": "manager.py",
        "code": "invalid_generated_module",
        "message": "Missing declared module imports: models",
        "retryable": True,
    }

    graph, calls = build_team(
        tmp_path,
        plan,
        developer_errors=[error, None],
        recorded_plans=received,
    )

    result = run(graph)

    assert result["status"] == "completed"
    assert result["attempts"] == 2
    assert calls.count("planner") == 1
    assert calls.count("developer") == 2
    assert calls.count("reviewer") == 1
    assert calls.count("tester") == 1
    assert len(set(result["attempt_workspaces"])) == 2
    assert "manager.py" in received[1].requirements[-1]
    assert "Missing declared module imports: models" in received[1].requirements[-1]
    assert received[1].modules == plan.modules


@pytest.mark.parametrize("limit", [1, 3])
def test_invalid_module_respects_attempt_limit(
    tmp_path, plan, limit
):
    error = {
        "filename": "manager.py",
        "code": "invalid_generated_module",
        "message": "Missing declared module imports: models",
        "retryable": True,
    }

    graph, calls = build_team(
        tmp_path,
        plan,
        developer_errors=[error],
        max_attempts=limit,
    )

    result = run(graph)

    assert result["status"] == "developer_error"
    assert result["attempts"] == limit
    assert calls.count("developer") == limit
    assert calls.count("reviewer") == 0
    assert calls.count("tester") == 0
    assert calls.count("docker") == 0


def test_non_retryable_module_error_stops_workflow(
    tmp_path, plan
):
    error = {
        "filename": "manager.py",
        "code": "invalid_generated_module",
        "message": "Module validation or save failed",
        "retryable": False,
    }

    graph, calls = build_team(
        tmp_path,
        plan,
        developer_errors=[error],
    )

    result = run(graph)

    assert result["status"] == "developer_error"
    assert result["attempts"] == 1
    assert calls.count("developer") == 1
    assert calls.count("reviewer") == 0

    