from __future__ import annotations
import json
from pathlib import Path
import pytest
from pydantic import ValidationError
from agents.reviewer import MultiFileReview, review_multi_file_project
from schemas.project import MultiFilePlan
from tools.project_files import create_project_workspace, save_project_module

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


@pytest.fixture
def plan():
    return MultiFilePlan.model_validate({
        "project_name": "task_manager",
        "goal": "Build a small standard library task manager project",
        "requirements": ["Allow tasks to be created and listed"],
        "modules": [
            {"filename": "manager.py", "responsibility": "Manage task collections and operations",
             "public_symbols": ["TaskManager"], "depends_on": ["models.py", "validation.py"]},
            {"filename": "models.py", "responsibility": "Declare task objects and statuses",
             "public_symbols": ["Task", "TaskStatus"], "depends_on": []},
            {"filename": "validation.py", "responsibility": "Validate user-supplied task titles",
             "public_symbols": ["TitleValidationError", "validate_title"], "depends_on": []},
        ],
        "integration_tests": ["Creating a task stores a Task model"],
    })


@pytest.fixture
def workspace(plan, tmp_path):
    target = create_project_workspace(plan, root=tmp_path)
    for filename, code in {"models.py": MODELS, "validation.py": VALIDATION, "manager.py": MANAGER}.items():
        save_project_module(plan, target, filename, code, root=tmp_path)
    return target


def valid_review():
    return {
        "project_name": "task_manager",
        "reviewed_modules": ["models.py", "validation.py", "manager.py"],
        "approved": True,
        "summary": "All planned modules appear consistent with the specification.",
        "issues": [],
    }


class FakeReviewer:
    def __init__(self, result=None, error=None):
        self.result = valid_review() if result is None else result
        self.error = error
        self.calls = []

    def invoke(self, payload, config=None):
        self.calls.append((payload, config))
        if self.error:
            raise self.error
        return {"structured_response": self.result}


def run_review(plan, workspace, root, fake):
    return review_multi_file_project(plan, workspace, reviewer=fake, root=root)


def test_approved_review_checks_all_modules(plan, workspace, tmp_path):
    fake = FakeReviewer()
    result = run_review(plan, workspace, tmp_path, fake)
    assert result["status"] == "approved"
    assert result["approved"] is True
    assert result["error"] is None
    assert set(result["reviewed_modules"]) == {"models.py", "validation.py", "manager.py"}
    assert len(fake.calls) == 1
    assert fake.calls[0][1]["recursion_limit"] == 25


def test_reviewer_receives_all_real_source(plan, workspace, tmp_path):
    fake = FakeReviewer()
    run_review(plan, workspace, tmp_path, fake)
    prompt = fake.calls[0][0]["messages"][0]["content"]
    data = json.loads(prompt[prompt.index("{"):])
    assert data["source_code_by_filename"]["models.py"] == MODELS
    assert data["source_code_by_filename"]["validation.py"] == VALIDATION
    assert data["source_code_by_filename"]["manager.py"] == MANAGER
    assert data["plan"]["project_name"] == "task_manager"


def test_major_issue_requests_changes(plan, workspace, tmp_path):
    review = valid_review()
    review["approved"] = False
    review["issues"] = [{"filename": "manager.py", "severity": "major",
                         "description": "Missing a required method",
                         "suggestion": "Add the method with defined behavior"}]
    result = run_review(plan, workspace, tmp_path, FakeReviewer(review))
    assert result["status"] == "changes_requested"
    assert result["issues"][0]["filename"] == "manager.py"


def test_approved_minor_issue_is_allowed(plan, workspace, tmp_path):
    review = valid_review()
    review["issues"] = [{"filename": "project", "severity": "minor",
                         "description": "The docstrings could be clearer",
                         "suggestion": "Document the return values"}]
    result = run_review(plan, workspace, tmp_path, FakeReviewer(review))
    assert result["status"] == "approved"
    assert len(result["issues"]) == 1


def test_accepts_pydantic_structured_response(plan, workspace, tmp_path):
    model = MultiFileReview.model_validate(valid_review())
    assert run_review(plan, workspace, tmp_path, FakeReviewer(model))["approved"]


def test_approved_cannot_have_major_issue():
    review = valid_review()
    review["issues"] = [{"filename": "models.py", "severity": "major",
                         "description": "Task is broken", "suggestion": "Fix Task implementation"}]
    with pytest.raises(ValidationError, match="blocking issues"):
        MultiFileReview.model_validate(review)


def test_rejected_review_must_explain_issues():
    review = valid_review()
    review["approved"] = False
    with pytest.raises(ValidationError, match="explain"):
        MultiFileReview.model_validate(review)


@pytest.mark.parametrize("change", ["wrong_project", "missing_file", "extra_file", "unknown_issue"])
def test_rejects_inconsistent_model_output(plan, workspace, tmp_path, change):
    review = valid_review()
    if change == "wrong_project":
        review["project_name"] = "other_project"
    elif change == "missing_file":
        review["reviewed_modules"] = ["models.py", "validation.py"]
    elif change == "extra_file":
        review["reviewed_modules"] = ["models.py", "validation.py", "new.py"]
    else:
        review["issues"] = [{"filename": "outside.py", "severity": "minor",
                             "description": "Some issue here", "suggestion": "Review affected file"}]
    result = run_review(plan, workspace, tmp_path, FakeReviewer(review))
    assert result["status"] == "failed"
    assert result["error"]["code"] == "invalid_review"


def test_missing_source_rejected_before_model_call(plan, tmp_path):
    workspace = create_project_workspace(plan, root=tmp_path)
    save_project_module(plan, workspace, "models.py", MODELS, root=tmp_path)
    fake = FakeReviewer()
    result = run_review(plan, workspace, tmp_path, fake)
    assert result["error"]["code"] == "source_validation_failed"
    assert fake.calls == []


def test_invalid_source_contract_rejected_before_model(plan, tmp_path):
    workspace = create_project_workspace(plan, root=tmp_path)
    save_project_module(plan, workspace, "models.py", "class Task: pass\n", root=tmp_path)
    fake = FakeReviewer()
    result = run_review(plan, workspace, tmp_path, fake)
    assert result["status"] == "failed"
    assert fake.calls == []


def test_provider_timeout_is_safe_without_whole_agent_retry(plan, workspace, tmp_path):
    fake = FakeReviewer(error=TimeoutError("secret-api-key-information"))
    result = run_review(plan, workspace, tmp_path, fake)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "model_timeout"
    assert "secret" not in str(result)
    assert len(fake.calls) == 1


def test_bad_provider_structure_rejected(plan, workspace, tmp_path):
    class NoStructure(FakeReviewer):
        def invoke(self, payload, config=None):
            self.calls.append((payload, config))
            return {"messages": []}
    result = run_review(plan, workspace, tmp_path, NoStructure())
    assert result["error"]["code"] == "invalid_review"


def test_source_code_is_not_executed_during_review(plan, tmp_path):
    marker = tmp_path / "should_never_exist.txt"
    workspace = create_project_workspace(plan, root=tmp_path)
    save_project_module(plan, workspace, "models.py", MODELS + f"\nopen({str(marker)!r}, 'w').write('bad')\n", root=tmp_path)
    save_project_module(plan, workspace, "validation.py", VALIDATION, root=tmp_path)
    save_project_module(plan, workspace, "manager.py", MANAGER, root=tmp_path)
    result = run_review(plan, workspace, tmp_path, FakeReviewer())
    assert result["status"] == "approved"  # Fake model, not a security approval!
    assert not marker.exists()


def test_review_does_not_modify_generated_files(plan, workspace, tmp_path):
    before = {f.name: f.read_bytes() for f in workspace.iterdir()}
    run_review(plan, workspace, tmp_path, FakeReviewer())
    after = {f.name: f.read_bytes() for f in workspace.iterdir()}
    assert before == after


def test_mutated_plan_is_rejected(plan, workspace, tmp_path):
    plan.modules[0].filename = "../outside.py"
    with pytest.raises(ValueError, match="no longer valid"):
        run_review(plan, workspace, tmp_path, FakeReviewer())


def test_duplicate_reviewed_names_invalid():
    review = valid_review()
    review["reviewed_modules"] = ["models.py", "models.py", "manager.py"]
    with pytest.raises(ValidationError, match="duplicates"):
        MultiFileReview.model_validate(review)


def test_review_input_too_large_without_model_call(plan, tmp_path):
    workspace = create_project_workspace(plan, root=tmp_path)
    save_project_module(plan, workspace, "models.py", MODELS + "\n# " + "a" * 41000 + "\n", root=tmp_path)
    save_project_module(plan, workspace, "validation.py", VALIDATION, root=tmp_path)
    save_project_module(plan, workspace, "manager.py", MANAGER, root=tmp_path)
    fake = FakeReviewer()
    result = run_review(plan, workspace, tmp_path, fake)
    assert result["error"]["code"] == "review_input_too_large"
    assert fake.calls == []



def test_rejected_review_cannot_have_only_minor_issues():
    review = valid_review()
    review["approved"] = False
    review["issues"] = [{"filename": "models.py", "severity": "minor",
                         "description": "Naming could improve", "suggestion": "Improve naming"}]
    with pytest.raises(ValidationError, match="explain"):
        MultiFileReview.model_validate(review)