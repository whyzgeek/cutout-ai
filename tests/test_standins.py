"""Ticket 08: stand-ins on everything that crosses (check-sequence step 7; R5.6, R5.7, R5.9, R2.11)."""

from __future__ import annotations

import re
from typing import Any

from harness import TWO_PROFILES, Driver, FakeDelegate, HubLaunch, UserConfig, crossings, driver
from test_delegation import delegate, wait_done

EVERYTHING = {"write": ["."]}
AUTO_ALL_DETECTORS = '\n[project]\nmode = "auto"\n'


def read(path: str) -> dict[str, Any]:
    return {"call": "read", "args": {"filePath": path}}


def setup(user_config: UserConfig, fake: FakeDelegate, calls: list[dict[str, Any]], extra: str = "") -> None:
    fake.script(calls)
    user_config.write(TWO_PROFILES + fake.profile() + AUTO_ALL_DETECTORS + extra)


async def run(d: Driver, **kw: Any) -> None:
    await wait_done(d, [await delegate(d, scope=EVERYTHING, **kw)], sensitive="once")


def replies(fake: FakeDelegate) -> dict[str, str]:
    return {c["args"]["filePath"]: c["reply"] for c in fake.calls()}


def iban_valid(iban: str) -> bool:
    moved = iban[4:] + iban[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


async def test_no_canary_reaches_the_delegate_through_a_tool_result(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [read("config/settings.toml"), read("data/customers.csv"), read("README.md")])
    async with driver(hub) as d:
        await run(d)
    hub.project.assert_no_canary(fake.received())
    hub.project.assert_no_canary("\n".join(r["text"] for r in crossings(hub.project)))
    got = replies(fake)
    assert got["README.md"] == (hub.project.root / "README.md").read_text()
    assert len(re.findall(r"CUTOUT_SECRET_\d+", got["config/settings.toml"])) == 2
    assert 'host = "db.internal"' in got["config/settings.toml"]


async def test_a_sensitive_file_keeps_its_structure_and_each_type_its_properties(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [read("data/customers.csv")])
    async with driver(hub) as d:
        await run(d)
    real = (hub.project.root / "data/customers.csv").read_text().splitlines()
    served = replies(fake)["data/customers.csv"].splitlines()
    assert len(served) == len(real) and served[0] == real[0]  # same rows, same header
    for real_row, row in zip(real[1:], served[1:], strict=True):
        name, email, phone, iban, year = row.split(",")
        r_name, r_email, r_phone, r_iban, r_year = real_row.split(",")
        assert name != r_name and len(name.split()) == len(r_name.split())  # a full name stays a full name
        assert email != r_email and email.rsplit(".", 1)[1] == r_email.rsplit(".", 1)[1]  # the TLD stays
        assert iban != r_iban and iban[:2] == r_iban[:2] and len(iban) == len(r_iban) and iban_valid(iban)
        assert year == r_year
        if phone != r_phone:  # a stand-in phone number keeps the country code and the layout
            assert re.sub(r"\d", "9", phone) == re.sub(r"\d", "9", r_phone) and phone[:2] == r_phone[:2]


async def test_the_same_value_gets_the_same_stand_in_after_a_restart(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [read("data/customers.csv")])
    async with driver(hub) as d:
        await run(d)
    async with driver(hub) as d:
        await d.review_map()
        await run(d)
    first, second = [c["reply"] for c in fake.calls()]
    hub.project.assert_no_canary(first)
    assert first == second


async def test_detector_hits_in_normal_content_are_flagged_and_secrets_still_replaced(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    (hub.project.root / "src/billing/owner.py").write_text(
        '# Maintained by Sofia Martinez.\npassword = "Hunter2-cnry-xyz"\n'
    )
    setup(
        user_config,
        fake,
        [read("src/billing/owner.py")],
        extra='\n[rules]\nnormal = ["src/billing/owner.py"]\n',
    )
    async with driver(hub) as d:
        done = await wait_done(d, [await delegate(d, scope=EVERYTHING)])
    served = replies(fake)["src/billing/owner.py"]
    assert "Sofia Martinez" in served  # normal content crosses as it is...
    assert "Hunter2-cnry-xyz" not in served and "CUTOUT_SECRET_" in served  # ...but never a secret
    [record] = [r for r in crossings(hub.project) if r.get("tool") == "read"]
    assert record["flags"] == {"PERSON": 1}
    assert done[0]["flags"] == {"PERSON": 1}  # the driver hears of it too (R5.6)


async def test_the_brief_crosses_with_stand_ins(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    brief = (
        "Email Marguerite Okonkwo-Lindqvist (marguerite.ol@example-canary.net) using key "
        "sk-cutout-canary-3f9a1c7e5b2d4086a1e9."
    )
    async with driver(hub) as d:
        await run(d, brief=brief)
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    hub.project.assert_no_canary(prompt)
    [logged] = [r for r in crossings(hub.project) if r["kind"] == "brief"]
    hub.project.assert_no_canary(logged["text"])
    assert prompt.endswith(".")  # a word next to a name may be replaced too: the safe side


async def test_the_mapping_store_is_never_served(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [read("data/customers.csv"), read(".cutout/standins.json")])
    async with driver(hub) as d:
        await run(d)
    assert (hub.project.root / ".cutout/standins.json").exists()
    store_call = fake.calls()[1]
    assert store_call["is_error"] and "Cutout's own config or state" in store_call["reply"]


async def test_lowering_sensitive_takes_an_always_answer_from_the_user(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [read("data/customers.csv")])
    async with driver(hub) as d:
        await d.review_map()
        request = await d.call("classify", paths=["data/customers.csv"], to="normal")
        assert request["text"].startswith("Lower data/customers.csv from sensitive to normal:")
        once = await d.refusal("approve", request_id=request["request"], choice="once", text=request["text"])
        assert 'only an "always" answer lowers a class' in once
        await d.call("approve", request_id=request["request"], choice="always", text=request["text"])
        await run(d)
        summary = await d.call("assess", paths=["data/customers.csv"])
    assert replies(fake)["data/customers.csv"] == (hub.project.root / "data/customers.csv").read_text()
    assert summary["counts"]["normal"] == 1


async def test_a_file_added_after_the_assessment_still_gets_stand_ins(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [read("data/new_customer.txt")])
    async with driver(hub) as d:
        await d.review_map()
        (hub.project.root / "data/new_customer.txt").write_text(
            "Thaddeus Abernathy-Quispe, t.aq@example-canary.net\n"
        )
        await run(d)
    hub.project.assert_no_canary(fake.received())


async def test_text_next_to_a_known_value_inside_a_wider_finding_does_not_cross(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    (hub.project.root / "data/staff.csv").write_text("name\nSofia Martinez\n")
    setup(user_config, fake, [])
    async with driver(hub) as d:
        await run(d, brief="Ask Sofia Martinez-Ortega about the invoice totals.")
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert "Sofia" not in prompt and "Martinez" not in prompt and "Ortega" not in prompt


def test_a_corrupt_mapping_store_makes_the_hub_refuse_to_start(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    (hub.project.root / ".cutout").mkdir()
    (hub.project.root / ".cutout/standins.json").write_text("{ broken")
    assert "the mapping store is unreadable" in hub.refused().stderr


async def test_a_known_secret_is_replaced_in_normal_content_and_in_files_that_are_not_utf8(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    root = hub.project.root
    (root / "notes.txt").write_text(
        "rotate sk-cutout-canary-3f9a1c7e5b2d4086a1e9 soon\n"
    )  # no keyword nearby
    (root / "legacy.cfg").write_bytes(b'\xff\xfe title\napi_key = "sk-live-0a1b2c3d4e5f6a7b8c9d0e1f"\n')
    setup(
        user_config,
        fake,
        [read("notes.txt"), read("legacy.cfg")],
        extra='\n[rules]\nnormal = ["notes.txt"]\n',
    )
    async with driver(hub) as d:
        await run(d)
    got = replies(fake)
    assert "sk-cutout-canary" not in got["notes.txt"] and "CUTOUT_SECRET_" in got["notes.txt"]
    assert "sk-live-0a1b2c3d4e5f6a7b8c9d0e1f" not in got["legacy.cfg"]


async def test_lowering_a_class_the_config_set_is_left_to_the_config(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [], extra='\n[rules]\nsensitive = ["README.md"]\n')
    async with driver(hub) as d:
        await d.review_map()
        error = await d.refusal("classify", paths=["README.md"], to="normal")
    assert "lowering it takes the user editing their config" in error


COMMON = [
    "Smith",
    "Johnson",
    "Williams",
    "Brown",
    "Jones",
    "Garcia",
    "Miller",
    "Davis",
    "Rodriguez",
    "Martinez",
]
FIRST = ["James", "Mary", "Michael", "Linda"]


async def test_a_fake_never_reuses_a_part_of_the_real_value(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    """A fake that kept the real first name or surname would disclose it: common names make that likely."""
    people = [f"{first} {last}" for first in FIRST for last in COMMON]
    (hub.project.root / "data/people.txt").write_text("".join(f"Customer: {p}.\n" for p in people))
    setup(user_config, fake, [read("data/people.txt")])
    async with driver(hub) as d:
        await run(d)
    reply = replies(fake)["data/people.txt"]
    for word in FIRST + COMMON:
        assert not re.search(rf"\b{word}\b", reply), word  # "Williamson" is another name


async def test_amounts_in_a_sensitive_file_cross_as_fakes_of_the_same_size(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    """Money amounts in a sensitive file (income on a payslip) are personal data too: a brief that quotes one
    sends a fake with the same layout and size; amounts in normal files cross as they are."""
    (hub.project.root / "data/payslip.txt").write_text(
        "Employee: Marguerite Okonkwo-Lindqvist\n"
        "Gross income 2026:   61,240.00\nTax withheld:         10,950.00\n"
    )
    (hub.project.root / "docs/rates.md").parent.mkdir(exist_ok=True)
    (hub.project.root / "docs/rates.md").write_text("The commuting rate is 0.30 per km.\n")
    setup(user_config, fake, [])
    brief = (
        'Lines look like "Gross income 2026:   61,240.00" and "Tax withheld: 10,950.00". The rate is 0.30.'
    )
    async with driver(hub) as d:
        await run(d, brief=brief)
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert "61,240.00" not in prompt and "10,950.00" not in prompt
    assert re.search(r"Gross income 2026:   6\d,\d{3}\.\d{2}", prompt)  # same layout, same size
    assert "The rate is 0.30." in prompt  # not from a sensitive file: as it is


async def test_amounts_in_a_file_the_driver_raises_cross_as_fakes(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    """A file no detector flags, raised to sensitive by the driver: its amounts get stand-ins from then on."""
    (hub.project.root / "letters").mkdir()
    (hub.project.root / "letters/settlement.txt").write_text("The settlement is 48,300.00 in two parts.\n")
    setup(user_config, fake, [])
    async with driver(hub) as d:
        await d.review_map()
        await d.call("classify", paths=["letters/"], to="sensitive")
        await run(d, brief="Totals look like 48,300.00 and have two decimals.")
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert "48,300.00" not in prompt and re.search(r"4\d,\d{3}\.\d{2}", prompt)


async def test_a_known_amount_written_another_way_crosses_as_a_fake(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    """The evaluation (docs/12): a driver gave the real income as a number format, without its separators."""
    (hub.project.root / "data/payslip.txt").write_text(
        "Employee: Marguerite Okonkwo-Lindqvist\nGross income 2026:   61,240.00\nBonus:   2,026.00\n"
    )
    setup(user_config, fake, [])
    brief = (
        "Print amounts as plain numbers, e.g. 61240.00, or 61240 when whole; also 61,240. Rows look like "
        "7,61,240.00,12. The tax year is 2026. Use two decimals."
    )
    async with driver(hub) as d:
        await run(d, brief=brief)
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert "61240" not in prompt and "61,240" not in prompt
    assert re.search(r"e\.g\. 6\d{4}\.\d{2}, or 6\d{4} when whole; also 6\d,\d{3}\.", prompt)  # same layout
    assert "The tax year is 2026." in prompt  # a short number alone is too common to replace
    assert prompt.endswith("Use two decimals.")


async def test_part_of_a_known_name_crosses_as_a_fake(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    """The evaluation (docs/12): a driver gave a patient's name, without the second half of the surname, as an
    example of a field. A surname alone, in capitals too, is the person's as well."""
    (hub.project.root / "data/patients.txt").write_text(
        "Patient: Marguerite Okonkwo-Lindqvist, knee.\nReferred by: Ana de la Fuente.\n"
    )
    setup(user_config, fake, [])
    brief = (
        '- `name`: str (full name, e.g. "Marguerite Okonkwo")\n'
        'assert row.surname == "Lindqvist"\nprint("DEAR OKONKWO")\nCalle de la Paz. Keep the hall tidy.'
    )
    async with driver(hub) as d:
        await run(d, brief=brief)
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    for part in ("Marguerite", "Okonkwo", "Lindqvist"):
        assert part.casefold() not in prompt.casefold(), part
    assert re.search(r'e\.g\. "\S+ \S+"\)', prompt)  # a name of two words stays two words
    assert re.search(r'print\("DEAR [A-Z]+"\)', prompt)  # a surname alone: one word, in capitals too
    assert prompt.endswith("Calle de la Paz. Keep the hall tidy.")  # other words cross as they are
