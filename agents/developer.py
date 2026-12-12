from __future__ import annotations
import ast
import json
import os
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.planner import get_build_order, plan_multi_file_project
from schemas.project import ModuleSpec, MultiFilePlan
from tools.project_files import (
    DEFAULT_PROJECTS_ROOT,
    ProjectFileError,
    create_project_workspace,
    read_project_module,
    save_project_module,
)
from core.llm_provider import build_openrouter_model, invoke_agent_safely


from prompts.developer import DEVELOPER_INSTRUCTIONS


class GeneratedModule(BaseModel):

    model_config = ConfigDict(extra="forbid")
    filename: str = Field(description="The exact requested Python filename")
    source_code: str = Field(min_length=1, description="Raw Python source text, no Markdown")


class MultiFileDeveloperError(ValueError):
    pass


def build_multi_file_developer() -> Any:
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
        system_prompt=DEVELOPER_INSTRUCTIONS,
        response_format=ToolStrategy(GeneratedModule),
    )


def validate_module_contract(plan: MultiFilePlan, spec: ModuleSpec, code: str) -> None:

    try:
        tree = ast.parse(code, filename=spec.filename)
    except (SyntaxError, ValueError, TypeError) as exc:
        raise MultiFileDeveloperError("Generated module has invalid Python syntax") from exc

    defined = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    missing_symbols = set(spec.public_symbols) - defined
    if missing_symbols:
        raise MultiFileDeveloperError(
            "Missing public functions/classes: " + ", ".join(sorted(missing_symbols))
        )

    planned_stems = {module.filename[:-3] for module in plan.modules}
    declared_stems = {name[:-3] for name in spec.depends_on}
    actual_stems: set[str] = set()

    def check_import(import_name: str) -> None:
        root = import_name.split(".", 1)[0]
        if root in planned_stems:
            if root not in declared_stems:
                raise MultiFileDeveloperError("Import from an undeclared project module")
            actual_stems.add(root)
        elif root not in sys.stdlib_module_names:
            raise MultiFileDeveloperError("External library imports are not permitted")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                check_import(item.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise MultiFileDeveloperError("Relative imports are not supported")
            if node.module is None:
                raise MultiFileDeveloperError("Import must name a module")
            check_import(node.module)

    if actual_stems != declared_stems:
        missing = sorted(declared_stems - actual_stems)
        raise MultiFileDeveloperError(
            "Missing declared module imports: " + ", ".join(missing)
        )


def _developer_prompt(
    plan: MultiFilePlan,
    spec: ModuleSpec,
    dependency_sources: dict[str, str],
) -> str:
   
    request = {
        "project_goal": plan.goal,
        "requirements": plan.requirements,
        "integration_tests": plan.integration_tests,
        "all_modules": [module.model_dump() for module in plan.modules],
        "module_to_implement": spec.model_dump(),
        "dependency_source_code": dependency_sources,
    }
    return (
        "Implement the single module specified in module_to_implement. "
        "Use only declared dependencies, and return GeneratedModule.\n"
        + json.dumps(request, ensure_ascii=False, indent=2)
    )


def generate_multi_file_project(
    plan: MultiFilePlan,
    *,
    developer: Any | None = None,
    root: str | Path = DEFAULT_PROJECTS_ROOT,
) -> dict[str, Any]:
    if not isinstance(plan, MultiFilePlan):
        raise TypeError("plan must be a MultiFilePlan instance")
    try:
        plan = MultiFilePlan.model_validate(plan.model_dump())
    except ValidationError as exc:
        raise MultiFileDeveloperError("Project plan is no longer valid") from exc

   
    if any(module.filename[:-3] in sys.stdlib_module_names for module in plan.modules):
        raise MultiFileDeveloperError("Project module name conflicts with the standard library")

    if developer is None:
        developer = build_multi_file_developer()

    workspace = create_project_workspace(plan, root=root)
    result: dict[str, Any] = {
        "project_name": plan.project_name,
        "workspace": str(workspace),
        "status": "running",
        "created_modules": [],
        "error": None,
    }
    by_name = {module.filename: module for module in plan.modules}

    for filename in get_build_order(plan):
        spec = by_name[filename]
        dependency_sources = {
            name: read_project_module(plan, workspace, name, root=root)
            for name in spec.depends_on
        }
        response = invoke_agent_safely(
            developer,
            {"messages": [{"role": "user", "content": _developer_prompt(plan, spec, dependency_sources)}]},
            stage=f"multi_file_developer:{filename}",
            config={"recursion_limit": 25},
        )
        if not response["ok"]:
            result["status"] = "failed"
            result["error"] = {"filename": filename, **response["error"]}
            return result

        try:
            raw = response["result"]
            if not isinstance(raw, dict) or "structured_response" not in raw:
                raise MultiFileDeveloperError("Developer returned no structured_response")
            generated = GeneratedModule.model_validate(raw["structured_response"])
            if generated.filename != filename:
                raise MultiFileDeveloperError("Developer returned the wrong filename")
            validate_module_contract(plan, spec, generated.source_code)
            save_project_module(plan, workspace, filename, generated.source_code, root=root)
        except (ValidationError, MultiFileDeveloperError, ProjectFileError, OSError) as exc:
            result["status"] = "failed"
            result["error"] = {
                "filename": filename,
                "code": "invalid_generated_module",
                "retryable": isinstance(
                     exc, (ValidationError, MultiFileDeveloperError)
                ),
                "message": str(exc) if isinstance(exc, MultiFileDeveloperError) else "Module validation or save failed",
            }
            return result

        result["created_modules"].append(filename)

    result["status"] = "completed"
    return result
