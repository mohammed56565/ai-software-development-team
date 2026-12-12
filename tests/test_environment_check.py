from unittest.mock import patch
import subprocess
from sandbox.environment_check import check_environment


def completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["docker"], returncode=returncode, stdout=stdout, stderr=stderr)


def test_ready():
    with patch("sandbox.environment_check._run_docker", side_effect=[completed(stdout="linux\n"), completed(stdout="sha256:abc\n")]):
        assert check_environment()["status"] == "ready"


def test_docker_stopped():
    with patch("sandbox.environment_check._run_docker", return_value=completed(returncode=1, stderr="npipe error")):
        r = check_environment()
        assert r["status"] == "docker_unavailable"
        assert r["ready"] is False


def test_wrong_mode():
    with patch("sandbox.environment_check._run_docker", return_value=completed(stdout="windows\n")):
        assert check_environment()["status"] == "wrong_container_mode"


def test_missing_image():
    with patch("sandbox.environment_check._run_docker", side_effect=[completed(stdout="linux\n"), completed(returncode=1)]):
        assert check_environment()["status"] == "image_unavailable"


def test_timeout():
    with patch("sandbox.environment_check._run_docker", side_effect=subprocess.TimeoutExpired(cmd='docker', timeout=10)):
        assert check_environment()["status"] == "docker_timeout"
