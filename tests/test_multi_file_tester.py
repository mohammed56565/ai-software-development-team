from __future__ import annotations
import json
from pathlib import Path
import pytest
from pydantic import ValidationError
from schemas.project import MultiFilePlan
from tools.project_files import create_project_workspace, save_project_module
from agents.tester import (
    MultiFileTestSuite,
    generate_multi_file_tests,
    validate_test_suite,)

MODELS = """from dataclasses import dataclass
from enum import Enum
class TaskStatus(Enum):
    PENDING = 'pending'
    COMPLETED = 'completed'
@dataclass
class Task:
    title: str
    status: TaskStatus = TaskStatus.PENDING
"""
VALIDATION = """class TitleValidationError(ValueError):
    pass
def validate_title(value):
    if not isinstance(value, str) or not value.strip():
        raise TitleValidationError('Invalid')
    return value.strip()
"""
MANAGER = """from models import Task, TaskStatus
from validation import validate_title
class TaskManager:
    def __init__(self):
        self.items = []
    def create(self, title):
        item = Task(validate_title(title))
        self.items.append(item)
        return item
"""
TEST_CODE = """import pytest
from models import Task, TaskStatus
from validation import validate_title, TitleValidationError
from manager import TaskManager

def test_title_valid():
    assert validate_title('hello') == 'hello'

def test_title_stripping():
    assert validate_title(' hello ') == 'hello'

def test_title_empty():
    with pytest.raises(TitleValidationError):
        validate_title('')

def test_title_none():
    with pytest.raises(TitleValidationError):
        validate_title(None)

def test_task_status():
    assert Task('abc').status == TaskStatus.PENDING

def test_task_title():
    assert Task('abc').title == 'abc'

def test_manager_create():
    assert TaskManager().create('one').title == 'one'

def test_manager_collection():
    manager = TaskManager()
    manager.create('one')
    assert len(manager.items) == 1
"""


@pytest.fixture
def plan():
    return MultiFilePlan.model_validate({
        "project_name": "task_manager",
        "goal": "Build a standard library project with task management",
        "requirements": ["Create and validate tasks"],
        "modules": [
            {"filename": "models.py", "responsibility": "Model task instances", "public_symbols": ["Task", "TaskStatus"], "depends_on": []},
            {"filename": "validation.py", "responsibility": "Validate titles", "public_symbols": ["TitleValidationError", "validate_title"], "depends_on": []},
            {"filename": "manager.py", "responsibility": "Manage task collections", "public_symbols": ["TaskManager"], "depends_on": ["models.py", "validation.py"]},
        ],
        "integration_tests": ["Manager creates a Task object with a validated title"],
    })


@pytest.fixture
def workspace(plan, tmp_path):
    directory = create_project_workspace(plan, root=tmp_path)
    for name, code in {"models.py": MODELS, "validation.py": VALIDATION, "manager.py": MANAGER}.items():
        save_project_module(plan, directory, name, code, root=tmp_path)
    return directory


def valid_suite():
    return {"project_name": "task_manager", "covered_modules": ["models.py", "validation.py", "manager.py"], "test_code": TEST_CODE}


class FakeTester:
    def __init__(self, output=None, error=None):
        self.output = valid_suite() if output is None else output
        self.error = error
        self.calls = []

    def invoke(self, payload, config=None):
        self.calls.append((payload, config))
        if self.error is not None:
            raise self.error
        return {"structured_response": self.output}


def call(plan, workspace, tmp_path, fake):
    return generate_multi_file_tests(plan, workspace, tester=fake, root=tmp_path)


def test_success_saves_generated_pytest_file(plan, workspace, tmp_path):
    fake = FakeTester()
    result = call(plan, workspace, tmp_path, fake)
    assert result["status"] == "generated"
    assert result["test_filename"] == "test_task_manager.py"
    assert result["test_count"] == 8
    assert result["error"] is None
    assert (workspace / result["test_filename"]).read_text(encoding="utf-8") == TEST_CODE
    assert len(fake.calls) == 1


def test_test_prompt_contains_all_actual_project_modules(plan, workspace, tmp_path):
    fake = FakeTester()
    call(plan, workspace, tmp_path, fake)
    prompt = fake.calls[0][0]["messages"][0]["content"]
    data = json.loads(prompt[prompt.index("{"):])
    assert data["source_code_by_filename"] == {
        "models.py": MODELS, "validation.py": VALIDATION, "manager.py": MANAGER,
    }
    assert data["plan"]["integration_tests"]
    assert fake.calls[0][1]["recursion_limit"] == 25


def test_accepts_pydantic_structured_response(plan, workspace, tmp_path):
    output = MultiFileTestSuite.model_validate(valid_suite())
    assert call(plan, workspace, tmp_path, FakeTester(output))["status"] == "generated"


def test_provider_timeout_is_reported_safely_without_retry(plan, workspace, tmp_path):
    fake = FakeTester(error=TimeoutError("secret_api_key"))
    result = call(plan, workspace, tmp_path, fake)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "model_timeout"
    assert "secret" not in str(result)
    assert len(fake.calls) == 1
    assert not (workspace / "test_task_manager.py").exists()


def test_missing_project_module_stops_before_llm(plan, tmp_path):
    directory = create_project_workspace(plan, root=tmp_path)
    save_project_module(plan, directory, "models.py", MODELS, root=tmp_path)
    fake = FakeTester()
    result = call(plan, directory, tmp_path, fake)
    assert result["error"]["code"] == "source_validation_failed"
    assert fake.calls == []


def test_invalid_source_contract_stops_before_llm(plan, tmp_path):
    directory = create_project_workspace(plan, root=tmp_path)
    for name, code in {"models.py": "class Task: pass\n", "validation.py": VALIDATION, "manager.py": MANAGER}.items():
        save_project_module(plan, directory, name, code, root=tmp_path)
    fake = FakeTester()
    assert call(plan, directory, tmp_path, fake)["status"] == "failed"
    assert fake.calls == []


def test_mutated_plan_is_rejected(plan, workspace, tmp_path):
    plan.modules[0].filename = "../escape.py"
    with pytest.raises(ValueError, match="no longer valid"):
        call(plan, workspace, tmp_path, FakeTester())


@pytest.mark.parametrize("kind", ["wrong_project", "missing_module", "extra_module", "duplicate_module", "bad_syntax", "no_tests", "third_party", "missing_import", "relative_import", "duplicate_test_names"])
def test_rejects_inconsistent_generated_suite(plan, workspace, tmp_path, kind):
    suite = valid_suite()
    if kind == "wrong_project":
        suite["project_name"] = "other_project"
    elif kind == "missing_module":
        suite["covered_modules"] = ["models.py", "manager.py"]
    elif kind == "extra_module":
        suite["covered_modules"] = ["models.py", "validation.py", "other.py"]
    elif kind == "duplicate_module":
        suite["covered_modules"] = ["models.py", "models.py", "manager.py"]
    elif kind == "bad_syntax":
        suite["test_code"] += "\ndef test_broken(:\n"
    elif kind == "no_tests":
        suite["test_code"] = TEST_CODE.split("def test_title_valid", 1)[0]
    elif kind == "third_party":
        suite["test_code"] += "\nimport requests\n"
    elif kind == "missing_import":
        suite["test_code"] = suite["test_code"].replace("from models import Task, TaskStatus", "")
    elif kind == "relative_import":
        suite["test_code"] += "\nfrom .models import Task\n"
    elif kind == "duplicate_test_names":
        suite["test_code"] += "\ndef test_manager_create():\n    assert True\n"
    result = call(plan, workspace, tmp_path, FakeTester(suite))
    assert result["status"] == "failed"
    assert result["error"]["message"] == {
        "wrong_project": "Test suite belongs to a different project",
        "missing_module": "Test suite must cover all planned modules",
        "extra_module": "Test suite must cover all planned modules",
        "duplicate_module": "Duplicate module listed in covered_modules",
        "bad_syntax": "Generated tests contain invalid Python syntax",
        "no_tests": "Expected at least one top-level test function",
        "third_party": "Third-party imports are not permitted",
        "missing_import": "Tests must import every planned source module",
        "relative_import": "Relative imports are not supported",
        "duplicate_test_names": "Test function names must be unique",
    }[kind]
    assert not (workspace / "test_task_manager.py").exists()


def test_missing_structured_response(plan, workspace, tmp_path):
    class FakeMissing(FakeTester):
        def invoke(self, payload, config=None):
            self.calls.append((payload, config))
            return {"messages": []}
    result = call(plan, workspace, tmp_path, FakeMissing())
    assert result["error"]["code"] == "invalid_test_suite"
    assert result["error"]["message"] == "Tester returned no structured_response"


def test_existing_tests_are_never_overwritten(plan, workspace, tmp_path):
    existing = workspace / "test_task_manager.py"
    existing.write_text("# original", encoding="utf-8")
    result = call(plan, workspace, tmp_path, FakeTester())
    assert result["error"]["code"] == "test_file_exists"
    assert existing.read_text(encoding="utf-8") == "# original"


def test_generated_tests_are_not_executed_on_windows(plan, workspace, tmp_path):
    marker = tmp_path / "should_not_exist.txt"
    suite = valid_suite()
    suite["test_code"] += f"\nopen({str(marker)!r}, 'w').write('oops')\n"
    result = call(plan, workspace, tmp_path, FakeTester(suite))
    assert result["status"] == "generated"  # static validation is not a sandbox
    assert not marker.exists()


def test_generated_tests_do_not_modify_source_files(plan, workspace, tmp_path):
    files = [workspace / name for name in ("models.py", "validation.py", "manager.py")]
    before = [file.read_bytes() for file in files]
    call(plan, workspace, tmp_path, FakeTester())
    assert before == [file.read_bytes() for file in files]


def test_workspace_outside_project_root_rejected(plan, workspace, tmp_path):
    fake = FakeTester()
    wrong_root = tmp_path / "wrong_root"
    result = generate_multi_file_tests(plan, workspace, tester=fake, root=wrong_root)
    assert result["status"] == "failed"
    assert fake.calls == []


def test_large_source_is_rejected_without_model_call(plan, tmp_path):
    directory = create_project_workspace(plan, root=tmp_path)
    for name, code in {
        "models.py": MODELS + "\n#" + "x" * 40000,
        "validation.py": VALIDATION,
        "manager.py": MANAGER,
    }.items():
        save_project_module(plan, directory, name, code, root=tmp_path)
    fake = FakeTester()
    result = call(plan, directory, tmp_path, fake)
    assert result["error"]["code"] == "source_too_large"
    assert fake.calls == []


def test_invalid_schema_error_is_reported_safely(plan, workspace, tmp_path):
    suite = valid_suite()
    suite["unexpected_field"] = "secret_api_key"
    result = call(plan, workspace, tmp_path, FakeTester(suite))
    assert result["error"]["code"] == "invalid_test_suite"
    assert result["error"]["message"] == "Generated test suite has an invalid response schema"
    assert "secret_api_key" not in str(result)
    assert not (workspace / "test_task_manager.py").exists()

@pytest.mark.parametrize("count", [1, 37])
def test_accepts_flexible_test_count(plan, workspace, tmp_path, count):
    suite = valid_suite()
    imports = TEST_CODE.split("def test_title_valid", 1)[0]

    suite["test_code"] = imports + "\n".join(
        f"def test_case_{i}():\n"
        "    assert TaskManager().create('task').title == 'task'\n"
        for i in range(count)
    )

    result = call(plan, workspace, tmp_path, FakeTester(suite))
    assert result["status"] == "generated"
    assert result["test_count"] == count
