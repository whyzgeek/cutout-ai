"""The hub's driver tools: the MCP server (stdio) that the driver harness starts."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from cutout import config, driver_check, prompts
from cutout.checkpoint import CheckpointError
from cutout.classes import Class, MapError, SensitivityMap
from cutout.config import Config, Profile
from cutout.delegation import MAX_WAIT, DelegationError, Delegations
from cutout.executors.sandbox import SandboxError
from cutout.permissions import Permissions
from cutout.prompts import Prompts
from cutout.requests import Choice, RequestError, text_mismatch
from cutout.scope import Scope, ScopeError
from cutout.tools import ToolError as CutoutToolError


def build(cfg: Config, delegations: Delegations, smap: SensitivityMap, texts: Prompts) -> MCPServer:
    """The driver tools. Their descriptions and the hub's instructions (in the driver's system prompt on every
    turn, so the preference holds even when the model doesn't load the skill) come from the prompt files."""
    descriptions = texts.sections("hub-tools.md", max_wait=f"{MAX_WAIT:.0f}")
    meaning = texts.sections("preferences.md")[cfg.project.prefer]
    shares: dict[str, tuple[str, str]] = {}  # pending requests to share a tool: id -> (name, text)
    approving: list[str] = []  # the approval waiting for the user's answer, if any (D18: one at a time)
    mcp = MCPServer(
        name="cutout",
        instructions=texts.text("hub-instructions.md", prefer=cfg.project.prefer, meaning=meaning),
    )

    @mcp.tool(name="profiles", description=descriptions["profiles"])
    def profiles() -> dict[str, Any]:
        return {
            "mode": cfg.project.mode,
            "prefer": cfg.project.prefer,
            "profiles": [_describe(pid, p, delegations) for pid, p in cfg.allowed_profiles().items()],
        }

    @mcp.tool(name="assess", description=descriptions["assess"])
    async def assess(paths: list[str] | None = None) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(smap.assess, paths or ["."])
        except MapError as e:
            raise ToolError(str(e)) from None

    @mcp.tool(name="classify", description=descriptions["classify"])
    def classify(paths: list[str], to: Class) -> dict[str, Any]:
        try:
            return dict(smap.classify(paths, to))
        except MapError as e:
            raise ToolError(str(e)) from None

    @mcp.tool(name="approve", description=descriptions["approve"])
    async def approve(
        request_id: str, choice: Choice, text: str, driver_model: str | None = None
    ) -> dict[str, Any]:  # on the hub's loop
        arguments = {"request_id": request_id, "choice": choice, "text": text}
        if driver_model is not None:
            arguments["driver_model"] = driver_model
        if approving:
            delegations.discard_answer(arguments)  # its answer is used up, never counted later
            raise ToolError("another approval is waiting for the user's answer: one at a time (D18)")
        if not delegations.known_request(request_id):
            delegations.discard_answer(arguments)
            raise ToolError(f"there is no pending request {request_id!r}")
        delegations.driver_model_now(driver_model)
        approving.append(request_id)
        try:
            answer = await delegations.user_answer(arguments)
        finally:
            approving.clear()
        if answer != "once":
            raise ToolError(answer)
        try:
            if request_id in shares:
                name, wanted = shares[request_id]
                if why := text_mismatch(request_id, text, wanted):
                    raise RequestError(why)
                delegations.tools.share(name)
                del shares[request_id]
            elif request_id.startswith("m"):
                smap.approve_review(request_id, text)
            elif request_id.startswith("l"):
                smap.approve_lowering(request_id, choice, text)
            else:
                delegations.requests.approve(request_id, choice, text)
        except (MapError, RequestError) as e:
            raise ToolError(str(e)) from None
        return {"approved": request_id, "choice": choice}

    @mcp.tool(name="deny", description=descriptions["deny"])
    async def deny(request_id: str, reason: str, driver_model: str | None = None) -> dict[str, Any]:
        delegations.driver_model_now(driver_model)
        reason, _, sent = await asyncio.to_thread(delegations.standins.outgoing, reason, "sensitive")
        try:
            if delegations.deny_run(request_id, reason):  # a plugin tool run the driver won't do
                return {"denied": request_id}
            delegations.requests.deny(request_id, reason, sent)
        except RequestError as e:
            raise ToolError(str(e)) from None
        return {"denied": request_id}

    @mcp.tool(name="delegate", description=descriptions["delegate"])
    async def delegate(
        task: str, profile: str, brief: str, scope: Scope, driver_model: str, group: str | None = None
    ) -> dict[str, Any]:
        delegations.driver_model_now(driver_model)
        try:
            delegations.precheck(profile, scope)  # before any MCP server starts
            await delegations.check_isolation(profile)
            await delegations.prepare(scope)
            return {"id": delegations.start(task, profile, brief, scope, driver_model, group)}
        except (DelegationError, ScopeError) as e:
            raise ToolError(str(e)) from None

    @mcp.tool(name="consult", description=descriptions["consult"])
    async def consult(
        task: str,
        profile: str,
        question: str,
        driver_model: str,
        files: list[str] | None = None,
        group: str | None = None,
    ) -> dict[str, Any]:
        delegations.driver_model_now(driver_model)
        try:
            return await delegations.consult(task, profile, question, files or [], driver_model, group)
        except DelegationError as e:
            raise ToolError(str(e)) from None

    @mcp.tool(name="restore", description=descriptions["restore"])
    def restore(path: str) -> dict[str, Any]:
        try:
            return delegations.restore(path)
        except DelegationError as e:
            raise ToolError(str(e)) from None

    @mcp.tool(name="run_offline", description=descriptions["run_offline"])
    async def run_offline(tool: str, args: list[str], read: list[str]) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(delegations.run_offline, tool, args, read)
        except (DelegationError, SandboxError) as e:
            raise ToolError(str(e)) from None

    @mcp.tool(name="share_tool", description=descriptions["share_tool"])
    def share_tool(tool: str) -> dict[str, Any]:
        try:
            text = delegations.tools.share_text(tool)
        except CutoutToolError as e:
            raise ToolError(str(e)) from None
        request_id = f"t{tool}"
        shares[request_id] = (tool, text)
        return {"request": request_id, "text": text, "choices": ["once"]}

    @mcp.tool(name="disclosed", description=descriptions["disclosed"])
    def disclosed(task: str) -> dict[str, Any]:
        return delegations.ledgers.disclosed(task)

    @mcp.tool(name="reply", description=descriptions["reply"])
    async def reply(id: str, text: str, driver_model: str) -> dict[str, Any]:
        delegations.driver_model_now(driver_model)
        try:
            await delegations.reply(id, text)
        except DelegationError as e:
            raise ToolError(str(e)) from None
        return {"id": id}

    @mcp.tool(name="cancel", description=descriptions["cancel"])
    async def cancel(id: str) -> dict[str, Any]:
        try:
            await delegations.cancel(id)
        except DelegationError as e:
            raise ToolError(str(e)) from None
        return {"cancelled": id}

    @mcp.tool(name="undo", description=descriptions["undo"])
    async def undo(id: str, force: bool = False) -> dict[str, Any]:
        try:
            return await delegations.undo(id, force)
        except (DelegationError, CheckpointError) as e:
            raise ToolError(str(e)) from None

    @mcp.tool(name="wait", description=descriptions["wait"])
    async def wait(ids: list[str], timeout: float = 300, driver_model: str | None = None) -> dict[str, Any]:
        delegations.driver_model_now(driver_model)
        return await delegations.wait(ids, timeout)

    return mcp


def _describe(pid: str, p: Profile, delegations: Delegations) -> dict[str, Any]:
    return {
        "id": pid,
        "harness": p.harness,
        "model": p.model,
        "tier": p.tier,
        "providers": p.providers,
        "price": "subscription"
        if p.subscription
        else {"usd_per_mtok_in": p.price_in, "usd_per_mtok_out": p.price_out},
        "budget_left": delegations.budgets.left(pid),  # today's, of the profile's own budget
    }


async def _serve(cfg: Config, smap: SensitivityMap, delegations: Delegations, texts: Prompts) -> None:
    await delegations.open()
    try:
        await build(cfg, delegations, smap, texts).run_stdio_async()
    finally:
        await delegations.close()


def serve(project: Path) -> int:
    """Load and check the config, then serve the driver tools over stdio. Any problem: refuse to start."""
    try:
        cfg = config.load(project)
        driver_check.check(cfg.driver, os.environ)
        texts = prompts.for_driver(cfg)
        config.ensure_state(project)
        smap = SensitivityMap(cfg, project)
        delegations = Delegations(cfg, project, smap, Permissions.of(cfg.driver))
    except config.ConfigError as e:  # a prompt file it can't use, too
        print(f"cutout hub: refusing to start: {e}", file=sys.stderr)
        return 2
    asyncio.run(_serve(cfg, smap, delegations, texts))
    return 0
