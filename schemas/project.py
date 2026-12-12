from __future__ import annotations
import keyword
import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


_PROJECT_NAME = re.compile(r"[a-z][a-z0-9_]{2,39}\Z")
_PYTHON_FILE = re.compile(r"[a-z][a-z0-9_]{0,49}\.py\Z")
_SYMBOL = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*\Z")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", "clock$"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
}

class ModuleSpec(BaseModel):

    model_config = ConfigDict(extra="forbid")
    filename: str = Field(description="Flat filename, e.g. services.py; no directories")
    responsibility: str = Field(min_length=5, description="What this module implements")
    public_symbols: list[str] = Field(
        min_length=1,
        description="Public functions/classes defined by this module, e.g. create_task",
    )
    depends_on: list[str] = Field(
        default_factory=list,
        description="Other source filenames this module imports, e.g. models.py",
    )

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, value: str) -> str:
        if not _PYTHON_FILE.fullmatch(value):
            raise ValueError("Use a simple lowercase .py filename without directories")
        stem = value[:-3]
        if stem in _WINDOWS_RESERVED or keyword.iskeyword(stem) or stem.startswith("test_"):
            raise ValueError("Reserved filename or filename intended for test code")
        return value

    @field_validator("public_symbols")
    @classmethod
    def validate_public_symbols(cls, values: list[str]) -> list[str]:
        if any(not _SYMBOL.fullmatch(name) or keyword.iskeyword(name) for name in values):
            raise ValueError("Each public symbol must be a valid, non-keyword identifier")
        if len(values) != len(set(values)):
            raise ValueError("Public symbols must not repeat within a module")
        return values


class MultiFilePlan(BaseModel):

    model_config = ConfigDict(extra="forbid")
    project_name: str = Field(description="Safe folder name, e.g. task_manager")
    goal: str = Field(min_length=10)
    requirements: list[str] = Field(min_length=1)
    modules: list[ModuleSpec] = Field(min_length=1, max_length=5)
    integration_tests: list[str] = Field(
        min_length=1,
        description="Behaviors to verify within and across modules",
    )

    @field_validator("project_name")
    @classmethod
    def validate_project_name(cls, value: str) -> str:
        if not _PROJECT_NAME.fullmatch(value) or value in _WINDOWS_RESERVED:
            raise ValueError("Project name must be a safe lowercase folder name (3–40 chars)")
        return value

    @model_validator(mode="after")
    def validate_module_graph(self) -> Self:
        names = [module.filename for module in self.modules]
        if len({name.casefold() for name in names}) != len(names):
            raise ValueError("Every module must have a unique filename")

        dependencies = {module.filename: module.depends_on for module in self.modules}
        known = set(names)
        for filename, deps in dependencies.items():
            if len(deps) != len(set(deps)):
                raise ValueError(f"Repeated dependency in {filename}")
            if filename in deps:
                raise ValueError(f"Module {filename} cannot depend on itself")
            if set(deps) - known:
                raise ValueError(f"Module {filename} refers to unknown source files")

        if len(self.modules) > 1 and not any(dependencies.values()):
            raise ValueError("At least one module must depend on another module")

        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(filename: str) -> None:
            if filename in visiting:
                raise ValueError("Circular module dependency detected")
            if filename in visited:
                return
            visiting.add(filename)
            for dependency in dependencies[filename]:
                visit(dependency)
            visiting.remove(filename)
            visited.add(filename)

        for filename in names:
            visit(filename)
        return self
