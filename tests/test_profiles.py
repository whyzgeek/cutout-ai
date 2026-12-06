"""Ticket 01: the hub starts over stdio, and `profiles()` reports the profiles allowed for this project."""

from __future__ import annotations

from harness import TWO_PROFILES, HubLaunch, UserConfig, driver


async def test_the_hub_starts_over_stdio_and_lists_profiles(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        assert "profiles" in await d.tool_names()


FRONTIER = {
    "id": "frontier",
    "harness": "claude-code",
    "model": "claude-opus-5-5",
    "tier": "frontier",
    "providers": ["anthropic"],
    "price": "subscription",
    "budget_left": None,
}
CHEAP = {
    "id": "cheap",
    "harness": "opencode",
    "model": "vendor/small-coder",
    "tier": "fast",
    "providers": ["router-co", "vendor"],
    "price": {"usd_per_mtok_in": 0.3, "usd_per_mtok_out": 1.2},
    "budget_left": None,
}


async def test_profiles_reports_every_profile_in_the_user_config(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        result = await d.call("profiles")
    assert result == {"mode": "ask", "prefer": "speed", "profiles": [FRONTIER, CHEAP]}


async def test_the_project_config_narrows_the_allowed_profiles(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    hub.project.write_config('[project]\nprofiles = ["cheap"]\n')
    async with driver(hub) as d:
        assert await d.call("profiles") == {"mode": "ask", "prefer": "speed", "profiles": [CHEAP]}


async def test_the_project_config_cannot_widen_the_user_allow_list(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES + '\n[project]\nprofiles = ["cheap"]\n')
    hub.project.write_config('[project]\nprofiles = ["frontier", "cheap"]\n')
    async with driver(hub) as d:
        assert await d.call("profiles") == {"mode": "ask", "prefer": "speed", "profiles": [CHEAP]}


async def test_the_stricter_mode_wins(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES + '\n[project]\nmode = "auto"\n')
    hub.project.write_config('[project]\nmode = "ask"\n')
    async with driver(hub) as d:
        assert (await d.call("profiles"))["mode"] == "ask"

    user_config.write(TWO_PROFILES + '\n[project]\nmode = "local-only"\n')
    hub.project.write_config('[project]\nmode = "auto"\n')
    async with driver(hub) as d:
        assert await d.call("profiles") == {"mode": "local-only", "prefer": "speed", "profiles": []}


async def test_profiles_reports_the_users_preference_speed_by_default(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        assert (await d.call("profiles"))["prefer"] == "speed"  # whichever is quicker
    user_config.write(TWO_PROFILES + '\n[project]\nprefer = "local"\n')
    async with driver(hub) as d:
        assert (await d.call("profiles"))["prefer"] == "local"


async def test_a_project_can_only_move_the_preference_toward_local(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    for mine, projects, expected in [("speed", "local", "local"), ("local", "cloud", "local"),
                                     ("speed", "cloud", "speed"), ("cloud", "speed", "speed")]:  # fmt: skip
        user_config.write(TWO_PROFILES + f'\n[project]\nprefer = "{mine}"\n')
        hub.project.write_config(f'[project]\nprefer = "{projects}"\n')
        async with driver(hub) as d:
            assert (await d.call("profiles"))["prefer"] == expected, (mine, projects)


async def test_a_local_only_project_offers_no_profiles(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    hub.project.write_config('[project]\nmode = "local-only"\n')
    async with driver(hub) as d:
        assert await d.call("profiles") == {"mode": "local-only", "prefer": "speed", "profiles": []}


async def test_profiles_reports_the_budget_left(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(
        TWO_PROFILES
        + "\n[budgets.profiles.frontier]\nturns = 40\nseconds = 3600\n\n[budgets.profiles.cheap]\nusd = 5\n"
    )
    async with driver(hub) as d:
        result = await d.call("profiles")
    assert [p["budget_left"] for p in result["profiles"]] == [{"turns": 40, "seconds": 3600}, {"usd": 5}]


async def test_the_hub_never_writes_either_config(hub: HubLaunch, user_config: UserConfig) -> None:
    """The hub's contract (R3.3). Keeping delegates away from the config is enforced in ticket 04."""
    files = [user_config.write(TWO_PROFILES), hub.project.write_config('[project]\nmode = "auto"\n')]
    for f in files:
        f.chmod(0o444)  # a write attempt would also fail loudly
    before = [(f.read_bytes(), f.stat().st_mtime_ns) for f in files]
    async with driver(hub) as d:
        await d.call("profiles")
    assert [(f.read_bytes(), f.stat().st_mtime_ns) for f in files] == before
