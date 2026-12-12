from __future__ import annotations
import json
import os
from typing import Any
from schemas.project import MultiFilePlan
from core.llm_provider import build_openrouter_model, invoke_agent_safely

from prompts.planner import PLANNER_INSTRUCTIONS

class MultiFilePlannerError(RuntimeError):
    def __init__(self, message: str, *, error: dict[str, Any] | None = None):
        super().__init__(message)
        self.error = error


def build_multi_file_planner() -> Any:
    
    from dotenv import load_dotenv
    from langchain.agents import create_agent
    from langchain.agents.structured_output import ToolStrategy

    load_dotenv()
    model = build_openrouter_model(
        model_name=os.getenv("OPENROUTER_MODEL"),
        api_key=os.getenv("OPENROUTER_API_KEY"),
    )
    return create_agent(
        model=model,
        tools=[],
        system_prompt=PLANNER_INSTRUCTIONS,
        response_format=ToolStrategy(MultiFilePlan),
    )


def plan_multi_file_project(request: str, *, planner: Any | None = None) -> MultiFilePlan:
    if not isinstance(request, str) or not request.strip():
        raise ValueError("Request must be a non-empty string.")
    if len(request) > 2000:
        raise ValueError("Request must be 2000 characters or fewer.")

    if planner is None:
        planner = build_multi_file_planner()

    response = invoke_agent_safely(
        planner,
        {"messages": [{"role": "user", "content": request.strip()}]},
        stage="multi_file_planner",
        config={"recursion_limit": 25},
    )
    if not response["ok"]:
        error = response["error"]
        raise MultiFilePlannerError(f"{error['code']}: {error['message']}", error=error)

    raw = response["result"]
    if not isinstance(raw, dict) or "structured_response" not in raw:
        raise MultiFilePlannerError("Planner returned no structured_response.")

    try:
        return MultiFilePlan.model_validate(raw["structured_response"])
    except (ValueError, TypeError) as exc:
        raise MultiFilePlannerError("Planner returned an invalid MultiFilePlan.") from exc


def get_build_order(plan: MultiFilePlan) -> list[str]:
    graph = {module.filename: module.depends_on for module in plan.modules}
    visited: set[str] = set()
    order: list[str] = []

    def visit(filename: str) -> None:
        if filename in visited:
            return
        for dependency in graph[filename]:
            visit(dependency)
        visited.add(filename)
        order.append(filename)

    for filename in graph:
        visit(filename)
    return order



