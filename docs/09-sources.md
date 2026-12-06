# 09 · Sources consulted (2026-11-29)

## Projects
- opencode-claude-code-acpbridge: https://github.com/aorizondo/opencode-claude-code-acpbridge (also https://www.opendock.net/plugins/opencode-claude-code-acpbridge/)
- Dragoman: https://github.com/jfedgar/dragoman (RESEARCH.md and DECISIONS.md referenced; the blob URL 404'd on the main branch)
- opencode-warden: https://github.com/toreuyar/opencode-warden
- opencode-redact: https://github.com/afriemann/opencode-redact ; @kkchengg/opencode-redact: https://www.opendock.net/plugins/kkchengg--opencode-redact/
- rehydra: https://www.rehydra.ai/blog/stop-sending-your-.env-to-openai-a-privacy-layer-for-opencode
- opencode-privacy: https://npm.io/package/opencode-privacy
- og-local: https://github.com/outgate-ai/og-local
- PrivAiTe: https://github.com/crp4222/PrivAiTe ; llm-sanitizer: https://github.com/JunyuZhan/llm-sanitizer ; Agent Redactor: https://agentredactor.negativestarinnovators.com/
- PAL MCP (Zen): https://github.com/BeehiveInnovations/pal-mcp-server/ ; consult7: https://github.com/szeider/consult7
- OpenClaw ACP agents: https://docs.openclaw.ai/tools/acp-agents ; Octop: https://docs.octop.cloud/en/guides/acp-ide
- localagents: https://github.com/ccebelenski/localagents ; claude-code-delegate-local: https://github.com/fegone/claude-code-delegate-local
- invoke-opencode-acp: https://shyft.ai/skills/invoke-opencode-acp ; claude-to-opencode-acp: https://github.com/shafiqimtiaz/claude-to-opencode-acp
- Middleman: https://www.middleman.tools/
- Minions: https://github.com/HazyResearch/minions ; Secure Minions: https://ollama.com/blog/secureminions
- PAPILLON code: https://github.com/Columbia-NLP-Lab/PAPILLON ; Privacy-R1: https://github.com/zackhuiiiii/Privacy-R1
- AWS AgentCore MCP bridge: https://aws.amazon.com/blogs/machine-learning/how-we-built-an-mcp-bridge-to-give-our-agentcore-hosted-ai-agent-access-to-local-mcp-tools/
- Approval-aware MCP proxies: https://negiadventures.github.io/blog/approval-aware-mcp-proxy-remote-tools.html

## Papers
- Minions: https://arxiv.org/abs/2502.15964
- PAPILLON: https://arxiv.org/abs/2410.17127
- ADAPT, "Learning to Keep Secrets": https://openreview.net/forum?id=u1FQyexBpp
- Privacy-R1: https://aclanthology.org/2026.acl-long.2130.pdf
- PrivMeSA: https://arxiv.org/abs/2609.38458
- PlanTwin: https://arxiv.org/abs/2603.18377
- AWCP: https://arxiv.org/abs/2602.20493
- LLM-Redactor: https://arxiv.org/pdf/2604.12064
- Prompt-injection SoK for coding assistants: https://arxiv.org/html/2601.17548v1
- URL-based exfiltration: https://bughunters.google.com/blog/mitigating-url-based-exfiltration-in-gemini ; https://openai.com/index/ai-agent-link-safety/ ; Simon Willison's "lethal trifecta" (via https://www.oreilly.com/radar/prompt-injection-to-data-exfil-in-3-hops/)

## Platform docs
- OpenCode: https://opencode.ai/docs/mcp-servers/ · https://opencode.ai/docs/agents/ · https://opencode.ai/docs/plugins/ · https://opencode.ai/docs/config/
- OpenCode issues:
  - Subagent bypass: https://github.com/anomalyco/opencode/issues/5894 (related #3808, #4066, #4267, #2748)
  - Elicitation: https://github.com/anomalyco/opencode/issues/23066 · #8251
  - Sampling: https://github.com/anomalyco/opencode/issues/11948
  - ACP elicitation forwarding: https://github.com/anomalyco/opencode/issues/66682
- Claude Code: https://code.claude.com/docs/en/cli-reference · https://code.claude.com/docs/en/permissions · https://code.claude.com/docs/en/agent-sdk/overview · https://code.claude.com/docs/en/agent-sdk/python
- claude-agent-acp: https://github.com/agentclientprotocol/claude-agent-acp
- ACP: https://agentclientprotocol.com (session setup: /protocol/v1/session-setup)
- MCP elicitation: https://modelcontextprotocol.io/specification/draft/client/elicitation
