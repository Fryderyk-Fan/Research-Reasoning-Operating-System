# ResearchOS

**English | [中文](README.md)**

> A plugin that assists research agents: gives host agents (Claude Code, Cursor, …)
> **evidence, memory, and scientific gates**. The host agent reasons and talks;
> ResearchOS does the four things it cannot do well on its own.

| Capability | What it means |
|---|---|
| 📎 **Evidence binding** | Papers parsed to span level; hybrid retrieval returns an EvidenceBundle with page-level provenance; fabricated citations are stripped server-side and logged |
| 🔍 **Independent critique** | Two-phase blind-audit protocol: the pre-audit runs in a server-held blind context (**without your proposed method**) and the proposal is revealed only after the pre-audit is submitted |
| 🧪 **Experiment gates** | Protocol approval → version freeze → real sandboxed execution → 8 integrity checks (metric drift / test-set leakage / seed coverage …); unapproved = cannot run |
| 🧠 **Research memory** | Conditioned failure cases, decision history, research timeline — a similar idea three months later automatically recalls the old failure and its un-ruled-out explanations |

Not a chatbot, not a paper generator. Success means knowing when to look up evidence,
derive, challenge, experiment, admit ignorance, or recommend stopping.

---

## Quick start

```bash
# 1. Install (Python ≥ 3.11)
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"      # macOS/Linux: .venv/bin/pip

# 2. Database (either one)
docker compose up -d postgres              # Docker
bash scripts/dev_db.sh start               # or a portable PostgreSQL

# 3. Init: migrate + local workspace + generate .mcp.json
.venv/Scripts/python -m cli.main init

# 4. Verify (optional): full research loop demo with real sandboxed execution
.venv/Scripts/python -m cli.main demo
```

**Connect a host agent**: `init` writes `.mcp.json` at the project root — opening this
folder in Claude Code picks it up automatically; for other MCP hosts (Cursor, …) merge
the `mcpServers.researchos` block into their MCP config. Also copy
[integrations/claude-code/researchos/](integrations/claude-code/researchos/SKILL.md)
into `.claude/skills/` so the host learns the recommended workflow (dispatching blind
subagents, relaying approvals, citing evidence).

## Usage

Once connected, just talk to your agent, e.g.:

> "I want to add a cross-scale attention module — audit this idea first."

The agent will automatically run:

```
begin_idea_audit          Phase 1: blind context + 12-item checklist returned
                          (your proposal is withheld server-side)
  └─ a proposal-free subagent performs the independent pre-audit
submit_pre_audit          Server validates evidence refs → proposal revealed only now
submit_post_audit         Post-audit + candidate hypotheses stored (pending_review)
find_prior_failures       Before recommending anything, check your own failure history
```

Or: "Design an experiment to test this hypothesis":

```
propose_experiment_protocol   Draft (primary metric + impl hash + pre-registered
                              seeds + decision rule)
approve_protocol              You confirm; approval freezes the version
request_experiment_execution  Real sandboxed run (unapproved protocols are refused
                              server-side)
get_run_results               Metrics / logs / artifacts (all hash-addressed)
run_integrity_check           8 integrity checks; verdict=blocked forbids upgrading
                              conclusions
```

Whenever human approval is required, the agent relays risk/scope/cost to you, and your
verbatim confirmation (`user_confirmation`) is recorded with the decision.
**Negative results are never discarded** — they enter failure memory and resurface
automatically on similar future ideas.

## CLI

| Command | Purpose |
|---|---|
| `researchos init` | Initialize environment + generate MCP config |
| `researchos serve` | MCP stdio server (the host entry point) |
| `researchos worker` | Workflow daemon (resumes suspended executions) |
| `researchos status` / `doctor` | Status summary / environment self-check |
| `researchos approve [id] [--reject]` | List / decide approvals |
| `researchos import paper.pdf --doi …` | Import a paper into the evidence base |
| `researchos demo` | End-to-end demo |
| `researchos migrate` | Database migrations |

## Model configuration

Default `local_stub`: an offline deterministic rule provider for development/testing
and the "host-as-reasoner" mode (in plugin mode the scientific reasoning is done by
the host agent; the server validates and gates). Autonomous workflows (`demo`,
engine-driven audits) can use a real model — edit `.env`:

```dotenv
DEFAULT_MODEL_PROVIDER=openai_compatible
MODEL_API_BASE_URL=https://your-endpoint/v1
MODEL_API_KEY=sk-...
DEFAULT_MODEL_NAME=your-model
```

## Tests & evaluation

```bash
make test        # 156 tests: unit + integration (real PG/PDF/subprocess execution)
                 # + contracts + E2E + security
make eval-full   # Scientific-quality evals: premise audit / retrieval recall /
                 # integrity-violation detection
```

Honest boundaries: the model provider defaults to `local_stub` (see above for real
models); Docker/SSH/Slurm backends and Zotero/OpenAlex sources are contract-tested
but pending live verification; a SQLite no-Postgres mode is planned.

## Project layout

```
packages/
  appsvc/       Service facade (single business entry for MCP/CLI/tests)
                + two-phase blind-audit protocol
  mcpserver/    MCP stdio server (23 tools)
  cli/          researchos CLI
  domain/       43-table domain model · state-machine guards · risk policy
  workflows/    Event-sourced workflow engine (checkpoints/resume/idempotency)
  agents/       8 role configs · blind context builder · output validation ·
                theory tools (SymPy)
  retrieval/    Hybrid retrieval (FTS + vectors + RRF) → EvidenceBundle
  ingestion/    PDF → spans → knowledge extraction (span-alignment verified)
  experiments/  Protocol gates · execution adapters (local/docker/ssh/slurm) ·
                integrity checks
  knowledge/    Failure memory · decision history
integrations/   Host integrations (Claude Code skill)
tests/          156 tests · evals/ scientific-quality evaluation
docs/           Architecture · MCP tools · data model · research policy · ADRs ·
                requirements traceability
```

## Documentation (Chinese)

[架构](docs/architecture.md) · [MCP 工具参考](docs/mcp-tools.md) · [数据模型](docs/data-model.md) ·
[科研政策](docs/research-policy.md) · [Agent 协议](docs/agent-protocols.md) ·
[部署配置](docs/deployment.md)

## License

[MIT](LICENSE)
