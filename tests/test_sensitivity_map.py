"""Ticket 07: the sensitivity map: `assess`, `classify` and the lowering rules (R3.9, R3.10)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from harness import TWO_PROFILES, Driver, HubLaunch, UserConfig, driver


def classes(summary: dict[str, Any]) -> dict[str, str]:
    """{path: class} from an assess summary's entries ("path: why")."""
    return {entry.split(": ")[0]: cls for cls in ("secret", "sensitive") for entry in summary[cls]}


async def assess(d: Driver, **args: Any) -> dict[str, Any]:
    result: dict[str, Any] = await d.call("assess", **args)
    return result


async def test_canaries_are_classified_and_ordinary_code_is_normal(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        summary = await assess(d)
    assert classes(summary) == {
        ".env": "secret",
        "config/settings.toml": "sensitive",
        "data/customers.csv": "sensitive",
    }
    assert summary["counts"] == {"secret": 1, "sensitive": 2, "normal": 4}
    assert summary["reviewed"] is False
    assert ".env: secret path rule .env" in summary["secret"]
    [customers] = [e for e in summary["sensitive"] if e.startswith("data/customers.csv")]
    assert "EMAIL_ADDRESS" in customers and "IBAN_CODE" in customers
    assert "PERSON x2" in customers  # both planted names (en_core_web_lg)
    [settings] = [e for e in summary["sensitive"] if e.startswith("config/settings.toml")]
    assert "SECRET" in settings
    hub.project.assert_no_canary(json.dumps(summary))
    assert (hub.project.root / ".cutout").is_dir()


async def test_a_project_default_of_sensitive_covers_unflagged_content(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    hub.project.write_config('[project]\ndefault_class = "sensitive"\n')
    async with driver(hub) as d:
        summary = await assess(d)
    assert summary["counts"] == {"secret": 2, "sensitive": 6, "normal": 0}  # + cutout.toml
    assert "src/billing/invoice.py: project default class" in summary["sensitive"]


async def test_classify_raises_and_refuses_to_lower(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        await assess(d)
        raised = await d.call("classify", paths=["src/billing/", "README.md"], to="sensitive")
        assert raised == {"src/billing/": "sensitive", "README.md": "sensitive"}
        assert await d.call("classify", paths=["README.md"], to="secret") == {"README.md": "secret"}
        error = await d.refusal("classify", paths=["README.md"], to="sensitive")
        assert "README.md is secret; only the user can lower a class" in error
        assert "[rules]" in error
        lowering = await d.call("classify", paths=["data/customers.csv"], to="normal")
        assert lowering["choices"] == ["always"]  # the user's call (ticket 08)
        summary = await assess(d)
    assert classes(summary)["src/billing/invoice.py"] == "sensitive"
    assert "README.md: raised by the driver model" in summary["secret"]


async def test_the_map_and_raises_survive_a_restart(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        await assess(d)
        await d.call("classify", paths=["tests/"], to="secret")
    async with driver(hub) as d:
        summary = await assess(d, paths=["README.md"])
        assert summary["counts"] == {"secret": 0, "sensitive": 0, "normal": 1}
        summary = await assess(d)
    assert classes(summary)["tests/test_invoice.py"] == "secret"


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ('normal = ["data/customers.csv"]', {"data/customers.csv": "normal"}),
        ('normal = [".env"]\nsensitive = [".env"]', {".env": "sensitive"}),
        ('normal = ["data/"]', {"data/customers.csv": "normal"}),
        (
            'secret = ["src/billing/*.py"]',
            {"src/billing/invoice.py": "secret", "src/billing/__init__.py": "secret"},
        ),
        ('normal = ["cutout.toml", ".cutout/"]', {"cutout.toml": "secret"}),
        ('secret = ["src/*.py"]', {"src/billing/invoice.py": "normal"}),
        ('secret = ["src/**/*.py"]', {"src/billing/invoice.py": "secret"}),
        ('secret = ["billing/"]', {"src/billing/invoice.py": "secret"}),
    ],
)
async def test_the_user_config_can_lower_and_raise(
    hub: HubLaunch, user_config: UserConfig, rules: str, expected: dict[str, str]
) -> None:
    user_config.write(TWO_PROFILES + f"\n[rules]\n{rules}\n")
    hub.project.write_config("")  # cutout.toml: always secret, the user can't lower it
    async with driver(hub) as d:
        found = classes(await assess(d))
    assert {p: found.get(p, "normal") for p in expected} == expected


async def test_the_project_config_can_raise_but_not_lower(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    hub.project.write_config('[rules]\nsecret = ["data/"]\nsensitive = ["README.md"]\n')
    async with driver(hub) as d:
        found = classes(await assess(d))
    assert found["data/customers.csv"] == "secret" and found["README.md"] == "sensitive"
    hub.project.write_config('[rules]\nnormal = ["data/"]\n')
    assert "rules.normal: a project config can only restrict" in hub.refused().stderr


async def test_the_summary_stays_short_on_a_big_project(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    for i in range(300):
        folder = hub.project.root / "data" / f"batch{i % 3}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"customer{i}.txt").write_text(f"Contact: customer{i}@example-canary.net\n")
    async with driver(hub) as d:
        summary = await assess(d)
    assert summary["counts"]["sensitive"] == 302
    assert len(json.dumps(summary)) < 2000, len(json.dumps(summary))
    assert any(e.startswith("data/batch0/: 100 files") for e in summary["sensitive"])


async def test_binary_files_are_not_scanned_and_count_as_sensitive(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    (hub.project.root / "scan.pdf").write_bytes(b"%PDF-1.7\n\x00\x01\x02binary")
    async with driver(hub) as d:
        summary = await assess(d)
    assert "scan.pdf: not scanned (binary)" in summary["sensitive"]


async def test_the_detectors_are_recorded_and_pluggable(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES + '\n[detectors]\nuse = ["detect-secrets"]\n')
    async with driver(hub) as d:
        summary = await assess(d)
    assert [name.split(" ")[0] for name in summary["detectors"]] == ["detect-secrets"]
    assert "data/customers.csv" not in classes(summary)
    user_config.write(TWO_PROFILES + '\n[detectors]\nuse = ["no-such-detector"]\n')
    assert "detectors.use" in hub.refused().stderr


async def test_the_default_detectors_are_recorded_with_versions(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        summary = await assess(d)
    names = summary["detectors"]
    assert [n.split(" ")[0] for n in names] == ["detect-secrets", "presidio"]
    assert all(any(c.isdigit() for c in n) for n in names)
    assert "en_core_web_lg" in names[1]


CODE = '''import asyncio
from typing import Any


class ResolvedScope(BaseModel):
    """Raises ConfigError when the scope is outside the project."""

    def run(self, items: dict[str, Any]) -> None:
        try:
            asyncio.run(self.start(items))
        except OSError as e:
            raise ToolError(str(e)) from None
'''


async def test_code_is_not_mistaken_for_personal_data_but_a_real_name_is_found(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    (hub.project.root / "src/billing/scope.py").write_text(CODE)
    (hub.project.root / "src/billing/owner.py").write_text("# Maintained by Sofia Martinez.\nOWNER = 1\n")
    async with driver(hub) as d:
        found = classes(await assess(d, paths=["src/"]))
    assert found == {"src/billing/owner.py": "sensitive"}


async def test_built_in_secret_rules_match_at_any_depth_and_links_follow_their_target(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    root = hub.project.root
    (root / "deploy/.aws").mkdir(parents=True)
    (root / "deploy/.aws/credentials").write_text("[default]\n")
    (root / "src/billing/settings.txt").symlink_to(root / ".env")
    async with driver(hub) as d:
        summary = await assess(d)
    found = classes(summary)
    assert found["deploy/.aws/credentials"] == "secret"
    assert found["src/billing/settings.txt"] == "secret"
    assert "src/billing/settings.txt: links to .env: secret path rule .env" in summary["secret"]


def test_a_corrupt_map_makes_the_hub_refuse_to_start(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    (hub.project.root / ".cutout").mkdir()
    (hub.project.root / ".cutout/map.json").write_text("{ not json")
    assert "the sensitivity map is unreadable" in hub.refused().stderr


async def test_without_the_spacy_model_assess_refuses_and_says_how_to_install_it(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES + '\n[detectors]\nspacy_model = "xx_no_such_model"\n')
    async with driver(hub) as d:
        error = await d.refusal("assess")
    assert "xx_no_such_model" in error and "python -m spacy download xx_no_such_model" in error
