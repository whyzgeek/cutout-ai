"""M4 ticket 04: the delegate's own transcript, kept for audits and the evaluation
(`[delegates] keep_transcripts`)."""

from __future__ import annotations

import json
from typing import Any

from harness import FakeDelegate, HubLaunch, UserConfig, driver
from test_delegation import AUTO, delegate, setup, wait_done

KEEP = "\n[delegates]\nkeep_transcripts = true\n"
TOOL_RESULT: dict[str, Any] = {
    "type": "user",
    "message": {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "def total(): ..."}],
    },
}


def kept(hub: HubLaunch) -> list[Any]:
    return sorted((hub.project.root / ".cutout" / "log" / "delegates").glob("*.transcript.jsonl"))


async def test_a_kept_transcript_holds_each_prompt_and_every_raw_message(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"sdk": TOOL_RESULT}, {"say": "Added the tax line."}], mode=AUTO + KEEP)
    async with driver(hub) as d:
        did = await delegate(d)
        await wait_done(d, [did])
    [path] = kept(hub)
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines[0]["type"] == "cutout_prompt"
    assert lines[0]["text"].endswith("Add a tax line to invoices.")
    assert TOOL_RESULT in lines
    assert path.stat().st_mode & 0o777 == 0o600


async def test_no_transcript_is_kept_by_default(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"sdk": TOOL_RESULT}, {"say": "Added the tax line."}])
    async with driver(hub) as d:
        did = await delegate(d)
        await wait_done(d, [did])
    assert kept(hub) == []
