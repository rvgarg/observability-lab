import pytest

from tests import dockerlab


@pytest.fixture(scope="session", autouse=True)
def docker_ready():
    """Skip everything when the daemon is not up, and clean up what we created afterwards."""
    if dockerlab.docker("info").returncode != 0:
        pytest.skip("docker daemon is not running", allow_module_level=True)
    yield
    dockerlab.remove_everything_labelled()


@pytest.fixture(scope="session")
def stack(docker_ready):
    """Bring the compose stack up and wait for every service to be healthy."""
    dockerlab.remove_everything_labelled()  # leftovers from an aborted earlier run
    result = dockerlab.compose("up", "-d", "--build", "--wait", "--wait-timeout", "240", timeout=420)
    assert result.returncode == 0, f"compose up failed:\n{result.stdout}\n{result.stderr}"
    yield dockerlab.PROJECT
