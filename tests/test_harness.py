"""The shared harness itself: later tickets rely on the canaries being planted and caught."""

from __future__ import annotations

from harness import Project


def test_every_canary_is_planted_on_disk_and_caught_in_text(project: Project) -> None:
    dump = "\n".join(p.read_text() for p in project.root.rglob("*") if p.is_file())
    assert {c.value for c in project.leaked(dump)} == {c.value for c in project.canaries}
    assert project.leaked(dump, allowed=[c.value for c in project.canaries]) == []
    assert project.leaked((project.root / "src/billing/invoice.py").read_text()) == []
