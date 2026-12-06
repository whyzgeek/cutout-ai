"""The delegate images: one per harness, from the Dockerfiles next to this module, built locally.

Each image is tagged by its content (the Dockerfile and the guest bridge), `cutout-<harness>:<hash>`, so a
change in either gives a new tag and the old image is never used by mistake. Versions are pinned in the
Dockerfiles. Building needs the network (npm); running doesn't: a delegate's container gets only the hub's
bridges. A profile may name its own image instead (`image`), e.g. one with the user's own toolchain.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from cutout.delegates.container import docker_run

HERE = Path(__file__).parent
DOCKERFILES = {
    "claude-code": HERE / "images" / "claude-code.Dockerfile",
    "opencode": HERE / "images" / "opencode.Dockerfile",
}
GUEST_BRIDGE = HERE / "guest_bridge.py"
BUILD_TIMEOUT = 1500.0


def tag(harness: str) -> str:
    """The image a harness runs in, unless the profile names one."""
    digest = hashlib.sha256(DOCKERFILES[harness].read_bytes() + GUEST_BRIDGE.read_bytes()).hexdigest()[:12]
    return f"cutout-{harness}:{digest}"


def present(docker: list[str], image: str) -> bool:
    return docker_run(docker, ["image", "inspect", image]).returncode == 0


def build(docker: list[str], harness: str) -> str:
    """Build a harness's image (if it isn't there); returns its tag. Raises RuntimeError with the build's
    output on failure."""
    image = tag(harness)
    if present(docker, image):
        return image
    with tempfile.TemporaryDirectory(prefix="cutout-image-") as context:
        (Path(context) / "Dockerfile").write_bytes(DOCKERFILES[harness].read_bytes())
        (Path(context) / "guest_bridge.py").write_bytes(GUEST_BRIDGE.read_bytes())
        built = docker_run(docker, ["build", "-q", "-t", image, context], timeout=BUILD_TIMEOUT)
    if built.returncode != 0:
        raise RuntimeError(f"building {image} failed:\n{built.stderr[-3000:]}")
    return image
