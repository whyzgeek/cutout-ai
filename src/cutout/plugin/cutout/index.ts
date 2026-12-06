// Cutout's thin driver plugin for OpenCode (D17, D18). It enforces nothing: the hub does. It
// - makes OpenCode ask the user on every `cutout_approve`, overriding any saved "always" (D18);
// - reports each answer to such a prompt, with the call's own arguments, so the hub can count only "once";
// - reports tool runs' real output, so a delegate's plugin-tool call gets what really ran (D17);
// - tells the hub it's loaded, with the driver's tools.
// It reports over the hub's Unix socket, $XDG_RUNTIME_DIR (or /tmp)/cutout-<project id>-<this process's id>.sock,
// where <project id> is the first 16 hex digits of the SHA-256 of the project's real path (the hub computes the
// same). The hub accepts reports only from this process, so the driver model's own commands can't forge them.
// Load it from <project>/.opencode/plugins/cutout/index.ts (Plugin.define is required).
import { createHash } from "node:crypto"
import { existsSync, realpathSync } from "node:fs"
import { join } from "node:path"
import { Plugin } from "@opencode/plugin"

const APPROVE = "cutout_approve" // the hub's tool as OpenCode names it (MCP server "cutout", codemode off)

async function report(socket: string, body: unknown): Promise<boolean> {
  try {
    const r = await fetch("http://hub/report", {
      method: "POST",
      unix: socket, // Bun: HTTP over a Unix socket
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(5000),
    } as RequestInit)
    return r.status === 204
  } catch {
    return false
  }
}

async function tools(ctx: any): Promise<unknown[]> {
  try {
    const listed = await ctx.tool.list()
    return (Array.isArray(listed) ? listed : []).map((t: any) => ({
      name: t?.id ?? t?.name,
      description: t?.description ?? "",
      input: t?.input ?? { type: "object" },
    }))
  } catch {
    return []
  }
}

function text(result: any): string {
  try {
    const parts = Array.isArray(result?.content) ? result.content : []
    const found = parts.filter((c: any) => c?.type === "text").map((c: any) => String(c.text ?? ""))
    if (found.length) return found.join("")
    return typeof result?.output === "string" ? result.output : JSON.stringify(result?.output ?? "")
  } catch {
    return ""
  }
}

export default Plugin.define({
  id: "cutout",
  async setup(ctx: any) {
    const project = realpathSync(process.cwd()) // OpenCode runs in the project
    const id = createHash("sha256").update(project).digest("hex").slice(0, 16)
    const base = process.env.XDG_RUNTIME_DIR && existsSync(process.env.XDG_RUNTIME_DIR) ? process.env.XDG_RUNTIME_DIR : "/tmp"
    const socket = join(base, `cutout-${id}-${process.pid}.sock`)
    // Say hello until the hub answers (it starts after the plugin), then once a minute: tools may be added
    // later, and a restarted hub learns the plugin is there.
    ;(async () => {
      const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))
      for (let i = 0; ; i++) {
        await report(socket, { kind: "hello", tools: await tools(ctx) })
        await sleep(i < 30 ? 2000 : 60000)
      }
    })()

    await ctx.permission.hook("evaluate", async (event: any) => {
      if (String(event?.action) === APPROVE) {
        event.effect = "ask" // every time: a saved "always" never approves a Cutout request
        event.message = 'Cutout: only "once" approves; "always" is not counted.'
      }
    })

    const asked = new Map<string, unknown>() // OpenCode permission id -> the approve call's arguments
    ;(async () => {
      const sub = ctx.event.subscribe({ types: ["permission.asked", "permission.replied"] })
      const events = sub && sub.then ? await sub : sub
      for await (const ev of events) {
        const data = ev?.data ?? {}
        if (ev?.type === "permission.asked" && data.action === APPROVE) {
          asked.set(String(data.id), data.metadata?.input ?? {})
        } else if (ev?.type === "permission.replied" && asked.has(String(data.requestID))) {
          const input = asked.get(String(data.requestID))
          asked.delete(String(data.requestID))
          await report(socket, { kind: "approval", input, reply: data.reply })
        }
      }
    })().catch((e) => report(socket, { kind: "error", error: String(e) })) // the hub can't count answers now

    await ctx.tool.hook("execute.after", async (event: any) => {
      if (event?.status !== "completed" || String(event?.tool).startsWith("cutout_")) return
      // Not awaited: the driver never waits on the hub. The hub keeps only runs it asked for.
      void report(socket, { kind: "tool_run", tool: event.tool, call: event.id, input: event.input ?? {}, output: text(event.result) })
    })
  },
})
