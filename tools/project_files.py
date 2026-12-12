from __future__ import annotations
import ast
import secrets
from pathlib import Path

from pydantic import ValidationError
from schemas.project import MultiFilePlan


DEFAULT_PROJECTS_ROOT = Path(__file__).resolve().parent.parent / "generated_projects"
MAX_MODULE_BYTES = 64 * 1024


class ProjectFileError(ValueError):
    pass


def _require_plan(plan: MultiFilePlan) -> MultiFilePlan:
    if not isinstance(plan, MultiFilePlan):
        raise TypeError("plan must be a validated MultiFilePlan instance")

    try:
        return MultiFilePlan.model_validate(plan.model_dump())
    except ValidationError as exc:
        raise ProjectFileError("Project plan is no longer valid") from exc


def _projects_root(root: str | Path) -> Path:

    root_path = Path(root)
    if root_path.is_symlink():
        raise ProjectFileError("Projects root must not be a symbolic link")
    root_path.mkdir(parents=True, exist_ok=True)
    if not root_path.is_dir():
        raise ProjectFileError("Projects root is not a directory")
    return root_path.resolve(strict=True)


def create_project_workspace(
    plan: MultiFilePlan,
    *,
    root: str | Path = DEFAULT_PROJECTS_ROOT,
) -> Path:
    plan = _require_plan(plan)
    projects_root = _projects_root(root)

    for _ in range(10):
        workspace = projects_root / f"{plan.project_name}_{secrets.token_hex(4)}"
        try:
            workspace.mkdir() 
        except FileExistsError:
            continue
        return workspace

    raise ProjectFileError("Could not allocate a unique project workspace")


def _validated_workspace(
    plan: MultiFilePlan,
    workspace: str | Path,
    root: str | Path,
) -> Path:
    plan = _require_plan(plan)
    projects_root = _projects_root(root)
    path = Path(workspace)

    prefix = plan.project_name + "_"
    suffix = path.name[len(prefix):] if path.name.startswith(prefix) else ""
    if len(suffix) != 8 or any(c not in "0123456789abcdef" for c in suffix):
        raise ProjectFileError("Workspace does not belong to this project plan")
    if path.is_symlink() or not path.is_dir():
        raise ProjectFileError("Workspace must be an existing, real directory")
    if path.resolve(strict=True).parent != projects_root:
        raise ProjectFileError("Workspace must be directly inside generated_projects")
    return path.resolve(strict=True)


def _planned_target(plan: MultiFilePlan, workspace: Path, filename: str) -> Path:
    plan = _require_plan(plan)
    if not isinstance(filename, str):
        raise ProjectFileError("Module filename must be a string")
    allowed = {module.filename for module in plan.modules}
    if filename not in allowed:
        raise ProjectFileError("Module filename is not included in the project plan")
    target = workspace / filename
    if target.is_symlink():
        raise ProjectFileError("Module target must not be a symbolic link")
    return target


def save_project_module(
    plan: MultiFilePlan,
    workspace: str | Path,
    filename: str,
    source_code: str,
    *,
    root: str | Path = DEFAULT_PROJECTS_ROOT,
) -> Path:
    project_dir = _validated_workspace(plan, workspace, root)
    target = _planned_target(plan, project_dir, filename)

    if not isinstance(source_code, str) or not source_code.strip():
        raise ProjectFileError("Source code must be a nonempty string")
    if len(source_code.encode("utf-8")) > MAX_MODULE_BYTES:
        raise ProjectFileError("Source code exceeds the 64 KiB module limit")
    try:
        ast.parse(source_code, filename=filename)
    except (SyntaxError, ValueError) as exc:
        raise ProjectFileError("Generated module contains invalid Python syntax") from exc

    try:
        with target.open("x", encoding="utf-8", newline="\n") as output:
            output.write(source_code)
    except FileExistsError as exc:
        raise ProjectFileError("Module already exists; overwriting is not allowed") from exc
    return target


def read_project_module(
    plan: MultiFilePlan,
    workspace: str | Path,
    filename: str,
    *,
    root: str | Path = DEFAULT_PROJECTS_ROOT,
) -> str:
    project_dir = _validated_workspace(plan, workspace, root)
    target = _planned_target(plan, project_dir, filename)
    if not target.is_file():
        raise ProjectFileError("Planned module has not been created")
    if target.stat().st_size > MAX_MODULE_BYTES:
        raise ProjectFileError("Module exceeds the 64 KiB read limit")
    return target.read_text(encoding="utf-8")


def list_project_modules(
    plan: MultiFilePlan,
    workspace: str | Path,
    *,
    root: str | Path = DEFAULT_PROJECTS_ROOT,
) -> list[str]: 
    project_dir = _validated_workspace(plan, workspace, root)
    saved: list[str] = []
    for module in plan.modules:
        target = _planned_target(plan, project_dir, module.filename)
        if target.is_file():
            saved.append(module.filename)
    return saved
