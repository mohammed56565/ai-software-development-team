from __future__ import annotations
import pytest
from schemas.project import MultiFilePlan
from tools.project_files import (
    MAX_MODULE_BYTES,
    ProjectFileError,
    create_project_workspace,
    list_project_modules,
    read_project_module,
    save_project_module,)

@pytest.fixture
def plan():
    return MultiFilePlan.model_validate({
        "project_name": "task_manager",
        "goal": "Build a small modular task manager with standard Python.",
        "requirements": ["Build and validate tasks"],
        "modules": [
            {"filename": "models.py", "responsibility": "Provide task model definitions",
             "public_symbols": ["Task"], "depends_on": []},
            {"filename": "validation.py", "responsibility": "Validate user-provided task titles",
             "public_symbols": ["validate_title"], "depends_on": []},
            {"filename": "manager.py", "responsibility": "Manage stored task instances",
             "public_symbols": ["TaskManager"], "depends_on": ["models.py", "validation.py"]},
        ],
        "integration_tests": ["Create a task and confirm its title"],
    })


@pytest.fixture
def root(tmp_path):
    return tmp_path / "generated_projects"


def test_creates_workspace_under_projects_root(plan, root):
    workspace = create_project_workspace(plan, root=root)
    assert workspace.is_dir()
    assert workspace.parent == root.resolve()
    assert workspace.name.startswith("task_manager_")
    assert list(workspace.iterdir()) == []


def test_two_runs_get_distinct_workspaces(plan, root):
    first = create_project_workspace(plan, root=root)
    second = create_project_workspace(plan, root=root)
    assert first != second


def test_saves_and_reads_three_modules(plan, root):
    workspace = create_project_workspace(plan, root=root)
    sources = {
        "models.py": "class Task:\n    pass\n",
        "validation.py": "def validate_title(title):\n    return bool(title)\n",
        "manager.py": "from models import Task\nfrom validation import validate_title\n",
    }
    for filename, code in sources.items():
        path = save_project_module(plan, workspace, filename, code, root=root)
        assert path == workspace / filename
        assert read_project_module(plan, workspace, filename, root=root) == code
    assert list_project_modules(plan, workspace, root=root) == list(sources)


def test_cannot_overwrite_existing_module(plan, root):
    workspace = create_project_workspace(plan, root=root)
    save_project_module(plan, workspace, "models.py", "x = 1\n", root=root)
    with pytest.raises(ProjectFileError, match="overwriting"):
        save_project_module(plan, workspace, "models.py", "x = 2\n", root=root)
    assert read_project_module(plan, workspace, "models.py", root=root) == "x = 1\n"


@pytest.mark.parametrize("filename", ["../escape.py", "test_models.py", "unknown.py", "subdir/models.py"])
def test_rejects_unplanned_or_traversal_files(plan, root, filename):
    workspace = create_project_workspace(plan, root=root)
    with pytest.raises(ProjectFileError, match="not included"):
        save_project_module(plan, workspace, filename, "x = 1\n", root=root)
    assert list(workspace.iterdir()) == []


def test_syntax_error_does_not_create_file(plan, root):
    workspace = create_project_workspace(plan, root=root)
    with pytest.raises(ProjectFileError, match="syntax"):
        save_project_module(plan, workspace, "models.py", "def broken(:\n", root=root)
    assert not (workspace / "models.py").exists()


def test_empty_code_is_rejected(plan, root):
    workspace = create_project_workspace(plan, root=root)
    with pytest.raises(ProjectFileError, match="nonempty"):
        save_project_module(plan, workspace, "models.py", "   \n", root=root)


def test_large_module_is_rejected(plan, root):
    workspace = create_project_workspace(plan, root=root)
    with pytest.raises(ProjectFileError, match="64 KiB"):
        save_project_module(plan, workspace, "models.py", "x = '" + "a" * MAX_MODULE_BYTES + "'", root=root)


def test_read_missing_file_is_rejected(plan, root):
    workspace = create_project_workspace(plan, root=root)
    with pytest.raises(ProjectFileError, match="not been created"):
        read_project_module(plan, workspace, "manager.py", root=root)


def test_foreign_workspace_outside_root_is_rejected(plan, root, tmp_path):
    create_project_workspace(plan, root=root)
    foreign = tmp_path / "elsewhere" / "task_manager_aaaaaaaa"
    foreign.mkdir(parents=True)
    with pytest.raises(ProjectFileError, match="directly inside"):
        save_project_module(plan, foreign, "models.py", "x = 1\n", root=root)


def test_workspace_with_another_plan_name_rejected(plan, root):
    other = root / "some_other_aaaaaaaa"
    other.mkdir(parents=True)
    with pytest.raises(ProjectFileError, match="does not belong"):
        save_project_module(plan, other, "models.py", "x = 1\n", root=root)


def test_code_is_never_executed_when_saved(plan, root, tmp_path):
    workspace = create_project_workspace(plan, root=root)
    marker = tmp_path / "should_not_exist.txt"
    source = f"from pathlib import Path\nPath({str(marker)!r}).write_text('bad')\n"
    save_project_module(plan, workspace, "models.py", source, root=root)
    assert not marker.exists()  # syntax is checked, not run


def test_list_returns_only_existing_planned_modules(plan, root):
    workspace = create_project_workspace(plan, root=root)
    save_project_module(plan, workspace, "validation.py", "x = 1\n", root=root)
    (workspace / "other.py").write_text("x = 1\n", encoding="utf-8")
    assert list_project_modules(plan, workspace, root=root) == ["validation.py"]


def test_workspace_symlink_is_rejected(plan, root, tmp_path):
    workspace = create_project_workspace(plan, root=root)
    workspace.rmdir()
    external = tmp_path / "elsewhere"
    external.mkdir()
    try:
        workspace.symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted on this system")
    with pytest.raises(ProjectFileError, match="real directory"):
        save_project_module(plan, workspace, "models.py", "x = 1\n", root=root)


def test_existing_symlink_target_is_rejected(plan, root, tmp_path):
    workspace = create_project_workspace(plan, root=root)
    external = tmp_path / "secret.txt"
    external.write_text("untouched", encoding="utf-8")
    try:
        (workspace / "models.py").symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted on this system")
    with pytest.raises(ProjectFileError, match="symbolic link"):
        save_project_module(plan, workspace, "models.py", "x = 1\n", root=root)
    assert external.read_text(encoding="utf-8") == "untouched"


def test_symlinked_projects_root_rejected(plan, root, tmp_path):
    real_root = tmp_path / "real_root"
    real_root.mkdir()
    try:
        root.symlink_to(real_root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted on this system")
    with pytest.raises(ProjectFileError, match="symbolic link"):
        create_project_workspace(plan, root=root)


def test_rejects_plan_name_mutated_after_validation(plan, root):
    plan.project_name = "../outside"
    with pytest.raises(ProjectFileError, match="no longer valid"):
        create_project_workspace(plan, root=root)
    assert not root.exists()


def test_rejects_module_name_mutated_after_validation(plan, root):
    workspace = create_project_workspace(plan, root=root)
    plan.modules[0].filename = "../outside.py"
    with pytest.raises(ProjectFileError, match="no longer valid"):
        save_project_module(plan, workspace, "../outside.py", "x = 1\n", root=root)
    assert not (root / "outside.py").exists()
