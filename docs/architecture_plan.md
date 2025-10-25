# Math Agent Refactor Plan – Phase 1

## Current Behaviour Snapshot
- **Decomposition workflow**: `TaskNode` tree built recursively; filtering limits depth (`MAX_DEPTH = 4`) and per-node steps (`MAX_STEPS_PER_NODE = 6`).
- **Atomic solving**: Individual leaves solved via LLM workers, with fallbacks that attempt to extract equations/values even on malformed JSON.
- **Combination**: Compound nodes request a combine prompt once all children solved.
- **UI features**: Qt GUI offers tree view, graph visualisation, debug log, statistics panel, solved-tree text, and solution export.
- **Persistence**: JSONL transcript logging, `math_agent.log`, solution text exports under `Solutions/` and `logging/Solutions/`.
- **Configuration**: `.env` expected for API key; `environment.yml` provisions PySide6 + inference libraries; multiple entry scripts (`main.py`, `main1.py`, `GUI.py`) each reconfigure logging and reimplement engine glue.

## Interface Requirements to Preserve
- Recursive decomposition with strict atomicity rules (max depth 4, max 6 steps, trivial/meta filtering).
- Sequential solve pipeline (decompose → atomic solve → combine) with status updates and retry hooks.
- Graph view with zoom controls, solved/atomic colouring, tooltips, and live refresh.
- Debug/Stats panels showing tree completion metrics and textual solved tree.
- Transcript + log exports, plus timestamped solution files.
- Parameter knobs: model selection (still supporting small models), max depth/step constants, retry limits.
- Research alignment: cognition-inspired prompts, chunking heuristics, and overall architecture documented in existing papers/notes.

## Entry Point Decision
- Consolidate on **`main.py`** as the sole executable GUI.
- Promote reusable logic into a single `math_engine` module that both orchestrator and future scripts consume.
- Retire redundant front-ends (`main1.py`, `GUI.py`) after the refactor to prevent configuration drift.

## LLM Abstraction Goals (next phase)
- Provide a single client façade that supports:
  - Multiple named roles/configurations (decompose, solve, combine, future analysis tasks).
  - Structured output parsing via OpenAI’s `responses.parse` when schemas are supplied.
  - Plain-text fallbacks for models/prompts that do not require schemas.
- Encapsulate all request metadata (model, temperature, max tokens, system prompt) in configurable profiles to reduce duplication in callers.
- Implemented via `llm_client.py` (role-agnostic client) and `llm_roles.py` (schemas + default configs); GUI workers now receive `LLMResult` objects, keeping both raw text and parsed payloads for downstream logic.
