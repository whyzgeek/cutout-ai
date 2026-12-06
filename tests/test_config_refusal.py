"""Ticket 01: a missing or malformed config makes the hub refuse to start, naming the problem.

Fail closed (R9.6).
"""

from __future__ import annotations

import pytest
from harness import TWO_PROFILES, HubLaunch, UserConfig

NO_PRICE = """
[profiles.cheap]
harness = "opencode"
model = "vendor/small-coder"
tier = "fast"
providers = ["vendor"]
auth_env = "ROUTER_API_KEY"
base_url = "https://router.example/api/v1"
"""
AS_COMMAND = NO_PRICE.replace('"opencode"', '"command"').replace(
    'base_url = "https://router.example/api/v1"\n', ""
)


def test_no_user_config(hub: HubLaunch, user_config: UserConfig) -> None:
    err = hub.refused().stderr
    assert "refusing to start" in err and f"no user config at {user_config.path}" in err


@pytest.mark.parametrize(
    ("user_text", "project_text", "blamed", "expected"),
    [
        ("[profiles.cheap\nharness = 1\n", None, "user", "not valid TOML"),
        (TWO_PROFILES + "\n[profils.typo]\nmodel = 'x'\n", None, "user", "profils: Extra inputs"),
        (NO_PRICE, None, "user", "needs `price_in` and `price_out`, or `subscription = true`"),
        (TWO_PROFILES, '[project]\nmode = "yolo"\n', "project", "project.mode: Input should be"),
        (TWO_PROFILES + '[project]\nprofiles = ["ghost"]\n', None, "user", "names 'ghost', which is not"),
        (TWO_PROFILES, '[project]\nprofiles = ["ghost"]\n', "project", "names ['ghost'], not profiles"),
        (TWO_PROFILES, '[profiles.cheap]\nmodel = "x"\n', "project", "profiles: a project config can only"),
        (
            TWO_PROFILES,
            "[budgets.profiles.cheap]\nusd = 1\n",
            "project",
            "budgets: a project config can only",
        ),
        (TWO_PROFILES, '[driver]\nlocal_providers = ["x"]\n', "project", "driver: a project config can"),
        (AS_COMMAND, None, "user", "`command` is set for, and only for"),
        (
            AS_COMMAND + 'command = ["agent"]\nsubscription = true\n',
            None,
            "user",
            "a `command` profile in a container needs its `image`",
        ),
        (
            TWO_PROFILES + "[profiles.extra]\ntier = 'x'\n",
            None,
            "user",
            "profiles.extra.harness: Field required",
        ),
        (
            TWO_PROFILES + "\n[budgets.profiles.frontier]\nusd = 10\n",
            None,
            "user",
            "a subscription profile has turns and seconds, not usd",
        ),
        (TWO_PROFILES, "[project]\nmode = ", "project", "not valid TOML"),
    ],
)
def test_a_malformed_config_is_refused_naming_the_file_and_the_problem(
    hub: HubLaunch,
    user_config: UserConfig,
    user_text: str,
    project_text: str | None,
    blamed: str,
    expected: str,
) -> None:
    user_config.write(user_text)
    if project_text is not None:
        hub.project.write_config(project_text)
    err = hub.refused().stderr
    assert "refusing to start" in err and expected in err, err
    project_path = str(hub.project.root / "cutout.toml")
    assert (str(user_config.path) in err) == (blamed in ("user", "both")), err
    assert (project_path in err) == (blamed in ("project", "both")), err
