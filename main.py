import argparse
import sys
from collections.abc import Callable, Sequence
from typing import Any

MAX_REQUEST_CHARS = 2000


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
          description="Generate and test a small Python project with 1 to 5 source files using AI agents."
    )
    parser.add_argument(
        "--request",
        type=str,
        help="What should the team build? Omit to enter the request interactively.",
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        choices=(1, 2, 3, 4),
        default=3,
        help="Maximum Developer attempts, including the first build (default: 3).",
    )
    return parser


def print_result(result: dict[str, Any]) -> None:
    status = result.get("status") or "unknown"
    plan = result.get("plan")
    project = getattr(plan, "project_name", None) or "not planned"
    attempts = result.get("attempts", 0)
    workspace = result.get("workspace")
    review = result.get("review_result") or {}
    tests = result.get("test_report") or {}
    error = result.get("error_report") or {}

    print("\n=== AI SOFTWARE DEVELOPMENT TEAM ===")
    print(f"Status: {status}")
    print(f"Project: {project}")
    print(f"Developer attempts: {attempts}")
    if workspace:
        print(f"Workspace: {workspace}")
    if review:
        print(f"Review: {review.get('status', 'unknown')}")
        if status == "changes_requested":
            summary = review.get("summary")
            if summary:
                print(f"Reviewer summary: {' '.join(str(summary).split())[:400]}")
            for issue in (review.get("issues") or [])[:10]:
                if not isinstance(issue, dict) or issue.get("severity") not in {"major", "critical"}:
                    continue
                severity = issue["severity"]
                filename = " ".join(str(issue.get("filename", "project")).split())[:80]
                description = " ".join(str(issue.get("description", "")).split())[:300]
                suggestion = " ".join(str(issue.get("suggestion", "")).split())[:300]
                print(f"- [{severity}] {filename}: {description}")
                if suggestion:
                    print(f"  Suggested fix: {suggestion}")
    if tests:
        print(
            "Docker pytest: "
            f"{tests.get('status', 'unknown')} "
            f"({tests.get('passed', 0)} passed, "
            f"{tests.get('failed', 0)} failed, "
            f"{tests.get('errors', 0)} errors)"
        )
    if error:
        print(
            "Error: "
            f"{error.get('stage', 'workflow')} / "
            f"{error.get('code', 'unknown_error')}"
        )
        if error.get("message"):
            print(f"Details: {str(error['message'])[:400]}")
    if status == "changes_requested":
        print("Reviewer requested changes; maximum attempts were reached.")
    elif status == "tests_failed":
        print("Tests are still failing after the allowed Developer attempts.")
    elif status == "completed":
        print("Finished: source files were reviewed and tests passed in Docker.")


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    workflow_factory: Callable[..., Any] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    request = args.request
    if request is None:
        try:
            request = input("Describe a small Python project: ")
        except EOFError:
            print("Error: no request provided.", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print("\nCancelled.", file=sys.stderr)
            return 130

    request = request.strip()
    if not request or len(request) > MAX_REQUEST_CHARS:
        print(
            f"Error: request must contain 1–{MAX_REQUEST_CHARS} characters.",
            file=sys.stderr,
)
        return 2
    try:
        if workflow_factory is None:
            from workflows.development_workflow import build_multi_file_feedback_workflow

            workflow_factory = build_multi_file_feedback_workflow
        graph = workflow_factory(max_attempts=args.max_attempts)
        print("Running Planner → Developer → Reviewer → Tester → Docker...")
        result = graph.invoke(
            {"request": request}, config={"recursion_limit": 65}
        )
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except Exception:
        print("Error: workflow could not start or finish. Check local logs.", file=sys.stderr)
        return 1

    if not isinstance(result, dict):
        print("Error: workflow returned an invalid result.", file=sys.stderr)
        return 1
    print_result(result)
    return 0 if result.get("status") == "completed" else 1

if __name__ == "__main__":
    raise SystemExit(run_cli())
