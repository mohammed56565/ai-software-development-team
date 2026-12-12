import pytest
from pydantic import ValidationError

from schemas.project import MultiFilePlan


def valid_plan():
    return {
        "project_name": "task_manager",
        "goal": "Build reusable task management utilities using standard Python.",
        "requirements": ["Create, validate, and retrieve tasks"],
        "modules": [
            {
                "filename": "models.py",
                "responsibility": "Represent a task as a dataclass",
                "public_symbols": ["Task"],
                "depends_on": [],
            },
            {
                "filename": "validators.py",
                "responsibility": "Validate new task titles",
                "public_symbols": ["validate_title"],
                "depends_on": [],
            },
            {
                "filename": "services.py",
                "responsibility": "Create and retrieve tasks",
                "public_symbols": ["create_task", "get_task"],
                "depends_on": ["models.py", "validators.py"],
            },
        ],
        "integration_tests": ["Create a task through services and inspect the Task model"],
    }


def test_valid_multi_file_plan():
    plan = MultiFilePlan.model_validate(valid_plan())
    assert plan.project_name == "task_manager"
    assert len(plan.modules) == 3
    assert plan.modules[2].depends_on == ["models.py", "validators.py"]


def test_requires_at_least_one_source_file():
    data = valid_plan()
    data["modules"] = []
    with pytest.raises(ValidationError):
        MultiFilePlan.model_validate(data)  

         
def test_accepts_single_source_file():
    data = valid_plan()
    data["modules"] = data["modules"][:1]
    data["integration_tests"] = ["Create a Task instance"]
    plan = MultiFilePlan.model_validate(data)
    assert len(plan.modules) == 1
    assert plan.modules[0].depends_on == []

def test_rejects_more_than_five_source_files():
    data = valid_plan()
    for index in range(3):
        data["modules"].append({
            "filename": f"helper{index}.py",
            "responsibility": "Provide a small helper function",
            "public_symbols": [f"helper{index}"],
            "depends_on": [],
        })
    with pytest.raises(ValidationError):
        MultiFilePlan.model_validate(data)


@pytest.mark.parametrize("unsafe_name", ["../outside.py", "subdir/module.py", "C:\\evil.py", "CON.py", "con.py", "test_models.py", "models.txt"])
def test_rejects_unsafe_source_filenames(unsafe_name):
    data = valid_plan()
    data["modules"][0]["filename"] = unsafe_name
    with pytest.raises(ValidationError):
        MultiFilePlan.model_validate(data)


def test_rejects_duplicate_file_names():
    data = valid_plan()
    data["modules"][1]["filename"] = "models.py"
    with pytest.raises(ValidationError):
        MultiFilePlan.model_validate(data)


def test_rejects_unknown_dependencies():
    data = valid_plan()
    data["modules"][2]["depends_on"] = ["nonexistent.py"]
    with pytest.raises(ValidationError):
        MultiFilePlan.model_validate(data)


def test_rejects_circular_dependencies():
    data = valid_plan()
    data["modules"][0]["depends_on"] = ["services.py"]
    with pytest.raises(ValidationError, match="Circular"):
        MultiFilePlan.model_validate(data)


def test_rejects_plan_with_no_module_dependencies():
    data = valid_plan()
    data["modules"][2]["depends_on"] = []
    with pytest.raises(ValidationError, match="depend on another"):
        MultiFilePlan.model_validate(data)


def test_rejects_invalid_public_symbol():
    data = valid_plan()
    data["modules"][1]["public_symbols"] = ["class"]
    with pytest.raises(ValidationError):
        MultiFilePlan.model_validate(data)


def test_rejects_unsafe_project_name():
    data = valid_plan()
    data["project_name"] = "../../private"
    with pytest.raises(ValidationError):
        MultiFilePlan.model_validate(data)
