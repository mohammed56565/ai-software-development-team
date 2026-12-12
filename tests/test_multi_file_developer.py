from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.developer import (
    MultiFileDeveloperError,
    generate_multi_file_project,
    validate_module_contract,
)
from schemas.project import MultiFilePlan


MODELS_CODE = '''from dataclasses import dataclass
from enum import Enum

class TaskStatus(Enum):
    PENDING = "pending"
    COMPLETED = "completed"

@dataclass
class Task:
    title: str
    status: TaskStatus = TaskStatus.PENDING
'''

VALIDATION_CODE = '''class TitleValidationError(ValueError):
    pass

def validate_title(title: str) -> str:
    if not isinstance(title, str) or not title.strip():
        raise TitleValidationError("Invalid title")
    return title.strip()
'''

MANAGER_CODE = '''from models import Task, TaskStatus
from validation import validate_title

class TaskManager:
    def __init__(self):
        self._tasks = []

    def create(self, title):
        task = Task(validate_title(title))
        self._tasks.append(task)
        return task

    def list_tasks(self):
        return list(self._tasks)

    def complete(self, index):
        self._tasks[index].status = TaskStatus.COMPLETED
'''


@pytest.fixture
def plan():
    return MultiFilePlan.model_validate({
        "project_name": "task_manager",
        "goal": "Create a small task manager with validation and status operations",
        "requirements": ["Create, list, and complete tasks", "Standard library only"],
        "modules": [
            {"filename": "manager.py", "responsibility": "Manage and update a list of tasks",
             "public_symbols": ["TaskManager"], "depends_on": ["models.py", "validation.py"]},
            {"filename": "models.py", "responsibility": "Define the task model and status",
             "public_symbols": ["Task", "TaskStatus"], "depends_on": []},
            {"filename": "validation.py", "responsibility": "Validate task titles and input",
             "public_symbols": ["validate_title", "TitleValidationError"], "depends_on": []},
        ],
        "integration_tests": ["Creating a valid task is reflected in the list"],
    })


class FakeDeveloper:
    def __init__(self, sources, fail_at=None):
        self.sources = sources
        self.fail_at = fail_at
        self.calls = []

    def invoke(self, payload, config=None):
        prompt = payload["messages"][0]["content"]
        request = json.loads(prompt[prompt.index("{", prompt.index("\n")):])
        filename = request["module_to_implement"]["filename"]
        self.calls.append((filename, request))
        if self.fail_at == filename:
            raise TimeoutError("Provider timeout with potentially sensitive details")
        return {"structured_response": {
            "filename": filename,
            "source_code": self.sources[filename],
        }}


@pytest.fixture
def sources():
    return {"models.py": MODELS_CODE, "validation.py": VALIDATION_CODE, "manager.py": MANAGER_CODE}


def test_generates_three_modules_in_dependency_order(plan, sources, tmp_path):
    developer = FakeDeveloper(sources)
    result = generate_multi_file_project(plan, developer=developer, root=tmp_path)
    assert result["status"] == "completed"
    assert result["error"] is None
    assert result["created_modules"] == ["models.py", "validation.py", "manager.py"]
    assert [name for name, _ in developer.calls] == result["created_modules"]
    workspace = Path(result["workspace"])
    assert workspace.parent == tmp_path
    assert set(p.name for p in workspace.iterdir()) == set(sources)
    assert (workspace / "manager.py").read_text(encoding="utf-8") == MANAGER_CODE


def test_dependent_module_receives_real_source_code(plan, sources, tmp_path):
    developer = FakeDeveloper(sources)
    generate_multi_file_project(plan, developer=developer, root=tmp_path)
    manager_prompt = developer.calls[2][1]
    assert manager_prompt["dependency_source_code"]["models.py"] == MODELS_CODE
    assert manager_prompt["dependency_source_code"]["validation.py"] == VALIDATION_CODE
    assert developer.calls[0][1]["dependency_source_code"] == {}


def test_does_not_execute_generated_python(plan, sources, tmp_path):
    marker = tmp_path / "should_not_exist.txt"
    sources["models.py"] += f'\nopen({str(marker)!r}, "w").write("executed")\n'
    result = generate_multi_file_project(plan, developer=FakeDeveloper(sources), root=tmp_path)
    assert result["status"] == "completed"
    assert not marker.exists()


def test_provider_failure_reports_partial_progress_without_retry(plan, sources, tmp_path):
    developer = FakeDeveloper(sources, fail_at="validation.py")
    result = generate_multi_file_project(plan, developer=developer, root=tmp_path)
    assert result["status"] == "failed"
    assert result["created_modules"] == ["models.py"]
    assert result["error"]["filename"] == "validation.py"
    assert result["error"]["code"] == "model_timeout"
    assert "sensitive" not in str(result["error"])
    assert len(developer.calls) == 2
    assert (Path(result["workspace"]) / "models.py").exists()
    assert not (Path(result["workspace"]) / "manager.py").exists()


def test_mismatched_filename_is_rejected(plan, sources, tmp_path):
    class WrongDeveloper(FakeDeveloper):
        def invoke(self, payload, config=None):
            result = super().invoke(payload, config)
            result["structured_response"]["filename"] = "other.py"
            return result

    result = generate_multi_file_project(plan, developer=WrongDeveloper(sources), root=tmp_path)
    assert result["status"] == "failed"
    assert result["created_modules"] == []
    assert not list(Path(result["workspace"]).iterdir())


def test_rejects_missing_public_symbol(plan, sources, tmp_path):
    sources["models.py"] = "class Task: pass\n"
    result = generate_multi_file_project(plan, developer=FakeDeveloper(sources), root=tmp_path)
    assert result["status"] == "failed"
    assert "TaskStatus" in result["error"]["message"]


def test_rejects_unexpected_project_import(plan, sources):
    spec = next(m for m in plan.modules if m.filename == "models.py")
    with pytest.raises(MultiFileDeveloperError, match="undeclared"):
        validate_module_contract(plan, spec, MODELS_CODE + "\nfrom validation import validate_title\n")


def test_rejects_missing_dependency_import(plan, sources):
    spec = next(m for m in plan.modules if m.filename == "manager.py")
    with pytest.raises(
    MultiFileDeveloperError,
    match="Missing declared module imports: validation",
):
        validate_module_contract(plan, spec, "from models import Task\nclass TaskManager: pass\n")


def test_rejects_third_party_import(plan):
    spec = next(m for m in plan.modules if m.filename == "models.py")
    with pytest.raises(MultiFileDeveloperError, match="External"):
        validate_module_contract(plan, spec, MODELS_CODE + "\nimport requests\n")


def test_rejects_relative_import(plan):
    spec = next(m for m in plan.modules if m.filename == "manager.py")
    with pytest.raises(MultiFileDeveloperError, match="Relative"):
        validate_module_contract(plan, spec, "from .models import Task\nclass TaskManager: pass\n")


def test_rejects_invalid_syntax_without_saving(plan, sources, tmp_path):
    sources["models.py"] = "class Task(:\n    pass\n"
    result = generate_multi_file_project(plan, developer=FakeDeveloper(sources), root=tmp_path)
    assert result["status"] == "failed"
    assert not list(Path(result["workspace"]).iterdir())


def test_rejects_invalidated_plan_before_creating_files(plan, sources, tmp_path):
    plan.modules[0].filename = "../escape.py"
    with pytest.raises(MultiFileDeveloperError, match="no longer valid"):
        generate_multi_file_project(plan, developer=FakeDeveloper(sources), root=tmp_path)
    assert not list(tmp_path.iterdir())


def test_cannot_shadow_standard_library(plan, sources, tmp_path):
    plan.modules[1].filename = "json.py"
    plan.modules[0].depends_on = ["json.py", "validation.py"]
    with pytest.raises(MultiFileDeveloperError, match="standard library"):
        generate_multi_file_project(plan, developer=FakeDeveloper(sources), root=tmp_path)
    assert not list(tmp_path.iterdir())


def test_missing_structured_response_fails_safely(plan, sources, tmp_path):
    class NoResponse:
        def invoke(self, payload, config=None):
            return {"messages": []}

    result = generate_multi_file_project(plan, developer=NoResponse(), root=tmp_path)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_generated_module"
    assert result["created_modules"] == []


def test_repeated_runs_do_not_overwrite_previous_workspace(plan, sources, tmp_path):
    a = generate_multi_file_project(plan, developer=FakeDeveloper(sources), root=tmp_path)
    b = generate_multi_file_project(plan, developer=FakeDeveloper(sources), root=tmp_path)
    assert a["status"] == b["status"] == "completed"
    assert a["workspace"] != b["workspace"]
    assert (Path(a["workspace"]) / "models.py").exists()
    assert (Path(b["workspace"]) / "models.py").exists()


def test_invalid_module_is_retryable(plan, sources, tmp_path):
    sources["manager.py"] = (
        "from models import Task\n"
        "class TaskManager: pass\n"
    )

    result = generate_multi_file_project(
        plan, developer=FakeDeveloper(sources), root=tmp_path
    )

    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_generated_module"
    assert result["error"]["retryable"] is True
    assert result["error"]["filename"] == "manager.py"
    assert "validation" in result["error"]["message"]


def test_save_failure_is_not_retryable(
    plan, sources, tmp_path, monkeypatch
):
    def fail_save(*args, **kwargs):
        raise OSError("Write failed")

    monkeypatch.setattr(
        "agents.developer.save_project_module", fail_save
    )

    result = generate_multi_file_project(
        plan, developer=FakeDeveloper(sources), root=tmp_path
    )

    assert result["status"] == "failed"
    assert result["error"]["retryable"] is False