from __future__ import annotations

from pathlib import Path

import pytest
from harness import (
    LOCAL_DRIVER_CONFIG,
    DriverConfig,
    FakeDelegate,
    HubLaunch,
    Project,
    UserConfig,
    build_fake_image,
    docker_prefix,
    plant_project,
)


@pytest.fixture
def project(tmp_path: Path) -> Project:
    root = tmp_path / "project"
    root.mkdir()
    return plant_project(root)


@pytest.fixture
def driver_config(tmp_path: Path) -> DriverConfig:
    config = DriverConfig(tmp_path / "driver-opencode")
    config.write(LOCAL_DRIVER_CONFIG)
    return config


@pytest.fixture
def user_config(tmp_path: Path, driver_config: DriverConfig) -> UserConfig:
    return UserConfig(tmp_path / "xdg-config", driver_config)


@pytest.fixture
def hub(project: Project, user_config: UserConfig) -> HubLaunch:
    return HubLaunch(project, user_config)


@pytest.fixture
def mcp_log(tmp_path: Path) -> Path:
    """Where the fake MCP server (tests/fake_mcp.py) logs the calls it received."""
    return tmp_path / "mcp-calls.jsonl"


@pytest.fixture
def fake(tmp_path: Path) -> FakeDelegate:
    return FakeDelegate(tmp_path / "fake-delegate")


@pytest.fixture(scope="session")
def docker_cmd() -> list[str]:
    """The docker CLI prefix on this machine; the test is skipped without a working Docker."""
    prefix = docker_prefix()
    if prefix is None:
        pytest.skip("needs Docker")
    return prefix


@pytest.fixture(scope="session")
def fake_image(docker_cmd: list[str], tmp_path_factory: pytest.TempPathFactory) -> str:
    return build_fake_image(docker_cmd, tmp_path_factory.mktemp("fake-image"))
