from __future__ import annotations
import subprocess
from pathlib import Path
import pytest
from sandbox.docker_runner import run_multi_file_pytest
from schemas.project import MultiFilePlan
from tools.project_files import create_project_workspace, save_project_module

MODELS = "class Task:\n    def __init__(self, title):\n        self.title = title\n"
SERVICE = "from models import Task\n\ndef create_task(title):\n    return Task(title)\n"
TESTS = (
    "import pytest\n"
    "from models import Task\n"
    "from service import create_task\n\n"
    + "\n".join(f"def test_case_{i}():\n    assert create_task('hi').title == 'hi'\n" for i in range(8))
)


@pytest.fixture
def plan():
    return MultiFilePlan.model_validate({
        "project_name": "task_manager",
        "goal": "Build a simple two-module task management example",
        "requirements": ["Create tasks with titles"],
        "modules": [
            {"filename": "models.py", "responsibility": "Implement task object", "public_symbols": ["Task"], "depends_on": []},
            {"filename": "service.py", "responsibility": "Create a task", "public_symbols": ["create_task"], "depends_on": ["models.py"]},
        ],
        "integration_tests": ["Service creates a Task"],
    })


@pytest.fixture
def workspace(plan, tmp_path):
    directory = create_project_workspace(plan, root=tmp_path)
    save_project_module(plan, directory, "models.py", MODELS, root=tmp_path)
    save_project_module(plan, directory, "service.py", SERVICE, root=tmp_path)
    (directory / "test_task_manager.py").write_text(TESTS, encoding="utf-8")
    return directory


class FakeRunner:
    def __init__(self, exit_code=0, stdout="8 passed in 0.04s\n", stderr="", exception=None):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.exception = exception
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.exception is not None and command[:2] == ["docker", "run"]:
            raise self.exception
        return subprocess.CompletedProcess(command, self.exit_code, self.stdout, self.stderr)


def call(plan, workspace, root, runner, preflight=None):
    return run_multi_file_pytest(
        plan, workspace, root=root, runner=runner,
        preflight=preflight or (lambda: {"ready": True}),
    )


def test_success_returns_counts_and_uses_restricted_docker(plan, workspace, tmp_path):
    runner = FakeRunner()
    result = call(plan, workspace, tmp_path, runner)
    assert result["status"] == "passed"
    assert (result["passed"], result["failed"], result["errors"]) == (8, 0, 0)
    assert result["error"] is None
    assert len(runner.calls) == 1
    cmd, kw = runner.calls[0]
    assert cmd[:2] == ["docker", "run"]
    assert cmd[-7:] == ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_task_manager.py"]
    for item in ("--network", "none", "--read-only", "--cap-drop", "ALL",
                 "--security-opt", "no-new-privileges", "--pids-limit", "64", "--user", "65534:65534"):
        assert item in cmd
    assert "type=bind,source=" + str(workspace.resolve()) + ",target=/work,readonly" in cmd
    assert "--tmpfs" in cmd
    assert "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1" in cmd
    assert "ai-team-pytest:1" in cmd
    assert kw["capture_output"] is True and kw["check"] is False
    assert "shell" not in kw


def test_pytest_failure_is_not_docker_error(plan, workspace, tmp_path):
    result = call(plan, workspace, tmp_path, FakeRunner(
        exit_code=1, stdout="1 failed, 7 passed in 0.12s\n"))
    assert result["status"] == "failed"
    assert result["passed"] == 7 and result["failed"] == 1
    assert result["exit_code"] == 1


def test_pytest_collection_error_is_error(plan, workspace, tmp_path):
    report = call(plan, workspace, tmp_path, FakeRunner(exit_code=5, stdout="no tests ran"))
    assert report["status"] == "error" and report["error"]["code"] == "pytest_or_docker_error"


def test_docker_daemon_error_is_error(plan, workspace, tmp_path):
    report = call(plan, workspace, tmp_path, FakeRunner(exit_code=125, stderr="docker daemon offline"))
    assert report["status"] == "error" and report["exit_code"] == 125


def test_timeout_removes_named_container(plan, workspace, tmp_path):
    runner = FakeRunner(exception=subprocess.TimeoutExpired(["docker", "run"], 45))
    result = call(plan, workspace, tmp_path, runner)
    assert result["error"]["code"] == "docker_timeout"
    assert len(runner.calls) == 2
    docker_run_name = runner.calls[0][0][4]
    assert runner.calls[1][0] == ["docker", "rm", "-f", docker_run_name]


def test_missing_docker_binary_is_reported(plan, workspace, tmp_path):
    result = call(plan, workspace, tmp_path, FakeRunner(exception=FileNotFoundError()))
    assert result["error"]["code"] == "docker_not_found"


def test_preflight_unavailable_skips_runner(plan, workspace, tmp_path):
    runner = FakeRunner()
    report = call(plan, workspace, tmp_path, runner, preflight=lambda: {"ready": False})
    assert report["error"]["code"] == "docker_unavailable"
    assert runner.calls == []


def test_preflight_failure_does_not_start_docker(plan, workspace, tmp_path):
    runner = FakeRunner()
    def broken():
        raise RuntimeError("test preflight error")
    report = call(plan, workspace, tmp_path, runner, preflight=broken)
    assert report["status"] == "error" and runner.calls == []


def test_missing_test_suite_does_not_start_docker(plan, workspace, tmp_path):
    (workspace / "test_task_manager.py").unlink()
    runner = FakeRunner()
    report = call(plan, workspace, tmp_path, runner)
    assert report["error"]["code"] == "invalid_project" and runner.calls == []


def test_missing_source_prevents_docker(plan, workspace, tmp_path):
    (workspace / "models.py").unlink()
    runner = FakeRunner()
    assert call(plan, workspace, tmp_path, runner)["status"] == "error"
    assert runner.calls == []


def test_tampered_module_prevents_docker(plan, workspace, tmp_path):
    (workspace / "service.py").write_text("def wrong_name():\n    pass\n", encoding="utf-8")
    runner = FakeRunner()
    assert call(plan, workspace, tmp_path, runner)["error"]["code"] == "invalid_project"
    assert runner.calls == []


def test_extra_conftest_prevents_docker(plan, workspace, tmp_path):
    (workspace / "conftest.py").write_text("raise AssertionError('never import me')", encoding="utf-8")
    runner = FakeRunner()
    assert call(plan, workspace, tmp_path, runner)["status"] == "error"
    assert runner.calls == []


def test_extra_pytest_configuration_prevents_docker(plan, workspace, tmp_path):
    (workspace / "pytest.ini").write_text("[pytest]\naddopts = -s", encoding="utf-8")
    runner = FakeRunner()
    assert call(plan, workspace, tmp_path, runner)["status"] == "error"
    assert runner.calls == []


def test_bad_test_syntax_prevents_docker(plan, workspace, tmp_path):
    (workspace / "test_task_manager.py").write_text("def test_broken(:\n", encoding="utf-8")
    runner = FakeRunner()
    assert call(plan, workspace, tmp_path, runner)["status"] == "error"
    assert runner.calls == []


def test_empty_test_suite_prevents_docker(plan, workspace, tmp_path):
    (workspace / "test_task_manager.py").write_text(TESTS.replace("def test_case_", "def helper_case_"), encoding="utf-8")
    runner = FakeRunner()
    assert call(plan, workspace, tmp_path, runner)["status"] == "error"
    assert runner.calls == []


def test_wrong_workspace_prevents_docker(plan, workspace, tmp_path):
    runner = FakeRunner()
    report = call(plan, tmp_path, tmp_path, runner)
    assert report["status"] == "error" and runner.calls == []


def test_mutated_plan_rejected(plan, workspace, tmp_path):
    plan.modules[0].filename = "../escape.py"
    with pytest.raises(ValueError, match="no longer valid"):
        call(plan, workspace, tmp_path, FakeRunner())


def test_success_without_pytest_summary_is_not_success(plan, workspace, tmp_path):
    report = call(plan, workspace, tmp_path, FakeRunner(stdout="Docker returned an empty report"))
    assert report["status"] == "error"
    assert report["error"]["code"] == "missing_test_results"


def test_error_output_is_truncated(plan, workspace, tmp_path):
    report = call(plan, workspace, tmp_path, FakeRunner(exit_code=1, stdout="x" * 20_000))
    assert len(report["stdout"]) == 12_000


def test_runner_oserror_does_not_crash(plan, workspace, tmp_path):
    report = call(plan, workspace, tmp_path, FakeRunner(exception=OSError("cannot spawn")))
    assert report["error"]["code"] == "docker_launch_error"
