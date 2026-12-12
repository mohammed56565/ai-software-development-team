import pytest
from agents.planner import (
    MultiFilePlannerError,
    get_build_order,
    plan_multi_file_project,)
from schemas.project import MultiFilePlan


@pytest.fixture
def example_plan():
    return {
        "project_name": "task_manager",
        "goal": "Create small task utilities with standard Python only.",
        "requirements": ["Allow tasks to be created and marked complete"],
        "modules": [
            {"filename": "services.py", "responsibility": "Implement create and complete actions",
             "public_symbols": ["create_task", "complete_task"],
             "depends_on": ["models.py", "validators.py"]},
            {"filename": "models.py", "responsibility": "Describe task data structures",
             "public_symbols": ["Task"], "depends_on": []},
            {"filename": "validators.py", "responsibility": "Validate titles before task creation",
             "public_symbols": ["validate_title"], "depends_on": []},
        ],
        "integration_tests": ["Create a task through services and confirm model state"],
    }


class FakePlanner:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def invoke(self, payload, config=None):
        self.calls.append((payload, config))
        if self.error is not None:
            raise self.error
        return self.result


def test_structured_plan_success(example_plan):
    fake = FakePlanner({"structured_response": example_plan})
    plan = plan_multi_file_project("Build a task manager", planner=fake)
    assert isinstance(plan, MultiFilePlan)
    assert plan.project_name == "task_manager"
    assert fake.calls[0][0]["messages"][0]["content"] == "Build a task manager"
    assert fake.calls[0][1]["recursion_limit"] == 25


def test_accepts_pydantic_structured_response(example_plan):
    model = MultiFilePlan.model_validate(example_plan)
    assert plan_multi_file_project("build it", planner=FakePlanner({"structured_response": model})) == model


@pytest.mark.parametrize("task_request", ["", "  ", None, 123])
def test_invalid_request_rejected_before_agent_call(task_request):
    fake = FakePlanner({"structured_response": {}})
    with pytest.raises(ValueError, match="non-empty"):
        plan_multi_file_project(task_request, planner=fake)
    assert fake.calls == []


def test_excessively_long_request_rejected():
    fake = FakePlanner()
    with pytest.raises(ValueError, match="2000"):
        plan_multi_file_project("x" * 2001, planner=fake)
    assert fake.calls == []


def test_missing_structured_response_rejected():
    with pytest.raises(MultiFilePlannerError, match="structured_response"):
        plan_multi_file_project("build it", planner=FakePlanner({"messages": []}))


def test_invalid_plan_rejected(example_plan):
    example_plan["modules"] = []
    with pytest.raises(MultiFilePlannerError, match="invalid MultiFilePlan"):
        plan_multi_file_project("build it", planner=FakePlanner({"structured_response": example_plan}))


        
def test_accepts_single_file_plan(example_plan):
    example_plan["modules"] = example_plan["modules"][1:2]
    example_plan["integration_tests"] = ["Create a Task instance"]
    fake = FakePlanner({"structured_response": example_plan})
    plan = plan_multi_file_project("Build a task model", planner=fake)
    assert get_build_order(plan) == ["models.py"]

def test_provider_failure_is_safe():
    fake = FakePlanner(error=TimeoutError("secret-token-never-display"))
    with pytest.raises(MultiFilePlannerError, match="model_timeout") as error:
        plan_multi_file_project("build it", planner=fake)
    assert "secret-token-never-display" not in str(error.value)
    assert len(fake.calls) == 1  # no whole-agent retries


def test_dependencies_come_first(example_plan):
    plan = MultiFilePlan.model_validate(example_plan)
    order = get_build_order(plan)
    assert set(order) == {"models.py", "validators.py", "services.py"}
    assert order.index("models.py") < order.index("services.py")
    assert order.index("validators.py") < order.index("services.py")
