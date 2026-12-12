import json
import subprocess


DOCKER_IMAGE = "ai-team-pytest:1"
CHECK_TIMEOUT = 10


def _run_docker(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=CHECK_TIMEOUT,
        check=False,
    )


def check_environment() -> dict:
   
    try:
        engine = _run_docker(["info", "--format", "{{.OSType}}"])
    except FileNotFoundError:
        return {
            "ready": False,
            "status": "docker_not_installed",
            "message": "Docker CLI was not found on PATH.",
        }
    except subprocess.TimeoutExpired:
        return {
            "ready": False,
            "status": "docker_timeout",
          "message": f"Docker Engine did not respond within {CHECK_TIMEOUT} seconds.",
        }
    except OSError as exc:
        return {
            "ready": False,
            "status": "docker_launch_error",
            "message": f"Unable to launch Docker CLI: {type(exc).__name__}",
        }

    if engine.returncode != 0:
        return {
            "ready": False,
            "status": "docker_unavailable",
            "message": "Docker Engine is unavailable. Open Docker Desktop and try again.",
        }

    if engine.stdout.strip().lower() != "linux":
        return {
            "ready": False,
            "status": "wrong_container_mode",
            "message": "Linux containers are required for this project's sandbox.",
        }

    try:
        image = _run_docker(["image", "inspect", DOCKER_IMAGE, "--format", "{{.Id}}"])
    except (OSError, subprocess.TimeoutExpired):
        return {
            "ready": False,
            "status": "image_check_error",
            "message": "Could not verify the Docker image; check Docker Desktop.",
        }

    if image.returncode != 0 or not image.stdout.strip():
        return {
            "ready": False,
            "status": "image_unavailable",
            "message": f"Sandbox image {DOCKER_IMAGE} is missing or inaccessible.",
        }

    return {
        "ready": True,
        "status": "ready",
        "message": "Docker Engine and sandbox image are ready.",
    }


if __name__ == "__main__":
    print(json.dumps(check_environment(), indent=2))
