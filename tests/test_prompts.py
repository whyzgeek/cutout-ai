"""The texts the models read are files a person can review and change (src/cutout/prompts/), with the user's
own versions per model in `<user config>/prompts/` (models.toml maps model ids to folders)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, driver
from test_delegation import SCOPE, setup, wait_done
from test_delegation import delegate as start
from test_init import everyday, fresh, init

from cutout.driver_check import read_jsonc

SHIPPED = Path(__file__).parents[1] / "src" / "cutout" / "prompts"
NOTES = re.compile(r"<!--.*?-->", re.DOTALL)


def sections(text: str) -> dict[str, str]:
    """A file of `## name` sections, as the reader sees it (independent of the code)."""
    parts = re.split(r"^## (\S+)\n", NOTES.sub("", text), flags=re.MULTILINE)[1:]
    return {name: body.strip() for name, body in zip(parts[::2], parts[1::2], strict=True)}


def shipped(name: str) -> str:
    return NOTES.sub("", (SHIPPED / name).read_text()).strip()


def mine(user_config: UserConfig, files: dict[str, str], models: str = "") -> Path:
    """Write the user's own prompts folder: files by relative path, and models.toml."""
    folder = user_config.home / "cutout" / "prompts"
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text)
    if models:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "models.toml").write_text(models)
    return folder


def cutout(hub: HubLaunch, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "cutout", *args, "--project", str(hub.project.root)],
        capture_output=True, text=True, timeout=60, env=hub.environ(), cwd=hub.project.root,
    )  # fmt: skip


# The driver fixture's OpenCode config drives with model `local/driver` (its modelID: some-local-model).
SMALL = '[[model]]\nmatch = "local/driv*"\nuse = "small"\n'


def test_every_shipped_file_is_a_text_cutout_uses_and_the_readme_explains_it(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    from typing import get_args

    from cutout.config import Prefer

    user_config.write(TWO_PROFILES)
    out = cutout(hub, "prompts", "which", "any/model")
    assert out.returncode == 0, out.stderr
    used = {line.split(":")[0] for line in out.stdout.splitlines()[1:]}
    assert {f.name for f in SHIPPED.iterdir()} == {*used, "README.md"}
    readme = (SHIPPED / "README.md").read_text()
    assert [name for name in used if f"`{name}`" not in readme] == []
    assert set(sections((SHIPPED / "preferences.md").read_text())) == set(get_args(Prefer))


async def test_the_hub_describes_each_tool_with_its_section_of_hub_tools_md(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        listed = {t.name: t.description for t in (await d.session.list_tools()).tools}
        said = d.instructions
    wanted = sections((SHIPPED / "hub-tools.md").read_text())
    assert set(listed) == set(wanted)
    assert listed["approve"] == wanted["approve"]
    assert "{max_wait}" in wanted["wait"] and "{max_wait}" not in str(listed["wait"])
    meaning = sections((SHIPPED / "preferences.md").read_text())["speed"]
    assert said == shipped("hub-instructions.md").replace("{prefer}", "speed").replace("{meaning}", meaning)


async def test_the_driver_models_folder_replaces_only_the_texts_and_sections_it_has(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    mine(
        user_config,
        {
            "small/hub-instructions.md": "<!-- for a small model -->\nDelegate. Preference: {prefer}.\n",
            "small/hub-tools.md": "## approve\nApprove what the user agreed to.\n",
            "hub-tools.md": "## deny\nSay no.\n\n## approve\nNot this one: the folder's wins.\n",
        },
        SMALL,
    )
    async with driver(hub) as d:
        listed = {t.name: t.description for t in (await d.session.list_tools()).tools}
        said = d.instructions
    assert said == "Delegate. Preference: speed."
    assert listed["approve"] == "Approve what the user agreed to."
    assert listed["deny"] == "Say no."  # the top of the user's folder, for every model
    assert listed["cancel"] == sections((SHIPPED / "hub-tools.md").read_text())["cancel"]


async def test_a_model_no_rule_matches_gets_the_shipped_texts(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    mine(
        user_config,
        {"small/hub-instructions.md": "Delegate."},
        '[[model]]\nmatch = "other/*"\nuse = "small"\n',
    )
    async with driver(hub) as d:
        assert d.instructions.startswith("Cutout hub. You are the driver")


async def test_a_rule_can_match_the_models_own_id_rather_than_its_name_in_opencode(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    rule = '[[model]]\nmatch = "some-local-*"\nuse = "small"\n'
    mine(user_config, {"small/hub-instructions.md": "Delegate."}, rule)
    async with driver(hub) as d:
        assert d.instructions == "Delegate."


def test_the_hub_refuses_to_start_on_a_prompt_it_cant_use(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    folder = mine(user_config, {"small/hub-instructions.md": "Preference: {prefered}."}, SMALL)
    assert "{prefered}" in hub.refused().stderr
    (folder / "small" / "hub-instructions.md").unlink()
    (folder / "small" / "hub-tools.md").write_text("## aprove\nTypo.\n")
    assert "aprove" in hub.refused().stderr
    (folder / "small" / "hub-tools.md").write_text("Approve what the user agreed to.\n")  # no section
    assert "no `## name` sections" in hub.refused().stderr
    (folder / "small" / "hub-tools.md").unlink()
    (folder / "models.toml").write_text('[[model]]\nmatch = "local/*"\nuse = "missing"\n')
    assert "missing" in hub.refused().stderr


async def test_a_delegate_gets_the_preamble_and_tool_descriptions_of_its_models_folder(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"list": True}, {"say": "Done."}])
    mine(
        user_config,
        {
            "fake/delegate-preamble.md": "Scope. Write: {write}. Read: {read}.",
            "fake/delegate-tools.md": "## read\nRead a file.\n",
        },
        '[[model]]\nmatch = "scripted"\nuse = "fake"\n',
    )
    async with driver(hub) as d:
        await wait_done(d, [await start(d)])
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    [tools] = [r["tools"] for r in fake.trace() if "tools" in r]
    assert prompt == "Scope. Write: src/billing/. Read: README.md, tests/.\n\nAdd a tax line to invoices."
    assert set(tools) == set(sections((SHIPPED / "delegate-tools.md").read_text()))  # one section per tool
    assert tools["read"] == "Read a file."
    assert tools["write"] == sections((SHIPPED / "delegate-tools.md").read_text())["write"]
    assert SCOPE["write"] == ["src/billing/"]


def test_init_installs_the_role_and_skill_of_the_driver_models_folder(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)
    # init picks the everyday config's local model: `local/coder` (modelID some-local-model)
    mine(
        user_config,
        {
            "small/driver-role.md": "You drive.\n",
            "small/driver-skill.md": "---\nname: Cutout\n---\nDelegate.\n",
        },
        '[[model]]\nmatch = "local/coder"\nuse = "small"\n',
    )
    assert init(hub, everyday(tmp_path)).returncode == 0
    written = read_jsonc(user_config.driver.dir / "opencode.json")
    assert written["agents"]["cutout"]["system"] == "You drive."
    skill = (user_config.driver.dir / "skills" / "cutout" / "SKILL.md").read_text()
    assert skill == "---\nname: Cutout\n---\nDelegate.\n"


def test_cutout_prompts_lists_each_models_id_and_the_folder_it_gets(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    mine(user_config, {"small/driver-role.md": "You drive."}, SMALL)
    out = cutout(hub, "prompts")
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    assert any(
        "driver" in ln and "local/driver" in ln and "some-local-model" in ln and "small" in ln for ln in lines
    )
    assert any("frontier" in ln and "claude-opus-5-5" in ln and "shipped" in ln for ln in lines)


def test_cutout_prompts_which_says_where_each_text_comes_from(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    folder = mine(
        user_config, {"small/hub-tools.md": "## approve\nShort.\n", "driver-role.md": "Mine."}, SMALL
    )
    out = cutout(hub, "prompts", "which", "local/driver")
    assert out.returncode == 0, out.stderr
    text = out.stdout
    assert f"driver-role.md: {folder / 'driver-role.md'}" in text
    assert f"hub-tools.md: {folder / 'small' / 'hub-tools.md'} (approve)" in text
    assert "delegate-tools.md: shipped" in text


def test_cutout_prompts_export_copies_the_shipped_files_without_overwriting_yours(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    folder = mine(user_config, {"small/driver-role.md": "Mine."})
    out = cutout(hub, "prompts", "export", "small")
    assert out.returncode == 0, out.stderr
    assert (folder / "small" / "driver-role.md").read_text() == "Mine."
    assert (folder / "small" / "hub-tools.md").read_text() == (SHIPPED / "hub-tools.md").read_text()
    assert "models.toml" in out.stdout  # how to make a model use it


def test_doctor_checks_the_users_prompts_and_the_installed_role(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    out = cutout(hub, "doctor")
    # the fixture's driver config was never written by `cutout init`: it has no cutout agent
    assert re.search(r"FIX\s+driver role and skill.*cutout init", out.stdout), out.stdout
    mine(user_config, {"small/hub-tools.md": "## aprove\nTypo.\n"}, SMALL)
    out = cutout(hub, "doctor")
    assert re.search(r"FIX\s+prompts.*aprove", out.stdout), out.stdout
