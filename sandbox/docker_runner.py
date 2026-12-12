from __future__ import annotations
import re
import secrets
import subprocess
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from sandbox.environment_check import DOCKER_IMAGE, check_environment
from agents.developer import MultiFileDeveloperError, validate_module_contract
from schemas.project import MultiFilePlan
from agents.tester import MAX_TEST_BYTES, MultiFileTestSuite, MultiFileTesterError, validate_test_suite
from tools.project_files import DEFAULT_PROJECTS_ROOT, ProjectFileError, _validated_workspace, read_project_module

DOCKER_TIMEOUT_SECONDS = 45
MAX_OUTPUT_CHARACTERS = 12_000


def _report(
    plan: MultiFilePlan,
    workspace: str | Path,
    *,
    status: str,
    code: str | None = None,
    message: str | None = None,
    exit_code: int | None = None,
    stdout: str = "",
    stderr: str = "",
) -> dict[str, Any]:
    return {
        "project_name": plan.project_name,
        "workspace": str(workspace),
        "test_filename": f"test_{plan.project_name}.py",
        "status": status,  
        "passed": _count(stdout, "passed"),
        "failed": _count(stdout, "failed"),
        "errors": _count(stdout, "error"),
        "exit_code": exit_code,
        "stdout": stdout[-MAX_OUTPUT_CHARACTERS:],
        "stderr": stderr[-MAX_OUTPUT_CHARACTERS:],
        "error": {"code": code, "message": message} if code else None,
    }


def _count(output: str, kind: str) -> int:
    matches = re.findall(rf"(?<!\w)(\d+)\s+{kind}s?\b", output)
    return int(matches[-1]) if matches else 0


def _validate_inputs(plan: MultiFilePlan, workspace: str | Path, root: str | Path) -> Path:
    project_dir = _validated_workspace(plan, workspace, root)
    allowed = {module.filename for module in plan.modules}
    test_filename = f"test_{plan.project_name}.py"
    allowed.add(test_filename)


    if any(path.name not in allowed or not path.is_file() or path.is_symlink()
           for path in project_dir.iterdir()):
        raise ProjectFileError("Workspace contains unexpected files or links")

    for spec in plan.modules:
        code = read_project_module(plan, project_dir, spec.filename, root=root)
        validate_module_contract(plan, spec, code)

    target = project_dir / test_filename
    if target.is_symlink() or not target.is_file():
        raise ProjectFileError("Generated pytest file is missing or not a regular file")
    if not 0 < target.stat().st_size <= MAX_TEST_BYTES:
        raise ProjectFileError("Generated pytest file has an invalid size")
    test_code = target.read_text(encoding="utf-8")
    suite = MultiFileTestSuite(
        project_name=plan.project_name,
        covered_modules=[module.filename for module in plan.modules],
        test_code=test_code,
    )
    validate_test_suite(plan, suite)
    return project_dir


def _docker_command(project_dir: Path, test_filename: str, container_name: str) -> list[str]:
    return [
        "docker", "run", "--rm", "--name", container_name,
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pids-limit", "64", "--memory", "256m", "--memory-swap", "256m",
        "--cpus", "1", "--user", "65534:65534",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m",
        "--mount", f"type=bind,source={project_dir},target=/work,readonly",
        "--workdir", "/work",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        DOCKER_IMAGE,
        "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", test_filename,
    ]


def run_multi_file_pytest(
    plan: MultiFilePlan,
    workspace: str | Path,
    *,
    root: str | Path = DEFAULT_PROJECTS_ROOT,
    preflight: Callable[[], dict[str, Any]] = check_environment,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
 
    if not isinstance(plan, MultiFilePlan):
        raise TypeError("plan must be a MultiFilePlan instance")
    try:
        plan = MultiFilePlan.model_validate(plan.model_dump())
    except ValidationError as exc:
        raise ValueError("Project plan is no longer valid") from exc

    try:
        project_dir = _validate_inputs(plan, workspace, root)
    except (ProjectFileError, MultiFileDeveloperError, MultiFileTesterError,
            ValidationError, UnicodeError, OSError, ValueError):
        return _report(plan, workspace, status="error", code="invalid_project",
                       message="Project files or generated tests failed validation")

    try:
        readiness = preflight()
    except (OSError, ValueError, RuntimeError):
        return _report(plan, project_dir, status="error", code="docker_unavailable",
                       message="Docker readiness check failed")
    if not isinstance(readiness, dict) or readiness.get("ready") is not True:
        return _report(plan, project_dir, status="error", code="docker_unavailable",
                       message="Docker is not ready; run python -m sandbox.environment_check")

    run = runner if runner is not None else subprocess.run
    name = "ai-team-mf-" + secrets.token_hex(6)
    command = _docker_command(project_dir, f"test_{plan.project_name}.py", name)
    try:
        result = run(command, capture_output=True, text=True,
                     timeout=DOCKER_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        try:
            run(["docker", "rm", "-f", name], capture_output=True, text=True,
                timeout=8, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return _report(plan, project_dir, status="error", code="docker_timeout",
                      message=f"Docker test execution exceeded {DOCKER_TIMEOUT_SECONDS} seconds")
    except FileNotFoundError:
        return _report(plan, project_dir, status="error", code="docker_not_found",
                       message="Docker command is unavailable")
    except OSError:
        return _report(plan, project_dir, status="error", code="docker_launch_error",
                       message="Docker could not be launched")

    output = result.stdout or ""
    errors = result.stderr or ""
    if result.returncode == 0:
        if _count(output, "passed") < 1:
            return _report(plan, project_dir, status="error", code="missing_test_results",
                           message="Pytest reported success without a passing test summary",
                           exit_code=0, stdout=output, stderr=errors)
        return _report(plan, project_dir, status="passed", exit_code=0, stdout=output, stderr=errors)
    if result.returncode == 1:
        return _report(plan, project_dir, status="failed", exit_code=1,
                       stdout=output, stderr=errors)
    return _report(plan, project_dir, status="error", code="pytest_or_docker_error",
                   message="Docker or pytest could not complete test execution",
                   exit_code=result.returncode, stdout=output, stderr=errors)

