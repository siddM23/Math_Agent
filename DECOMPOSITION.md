# Math Task Decomposition: How It Works

This document explains how decomposition, atomicity, nodes, prompts, validation, and stopping logic work in the app.

## Overview
- Input: a single math problem.
- Output: a decomposition tree of tasks and subtasks, solved bottom-up by an LLM.
- UX: a hierarchical Tree view, a live Graph view, statistics, and logs.

## Data Model: TaskNode
Each node represents a task with optional subtasks.

Fields (see `TaskNode` in `main.py`):
- description: str – the task text.
- is_atomic: bool – whether the task can be solved in one step.
- answer: Optional[str] – LLM-derived or error string (None until solved).
- subtasks: List[TaskNode] – children tasks.
- parent: Optional[TaskNode] – back-reference to the parent.
- depth: int – 0 for root; children = parent.depth + 1.
- node_id: str – unique path ID (e.g., `root.1.2`). Root is `root`.

Recommended additional metadata (for improved propagation/UX):
- current_expression: Optional[str] – the latest expression/context for this node (used to dynamically rewrite downstream steps).
- history: List[str] – transformation history from the root to this node (e.g., ["2x + 4 = 8", "2x = 4", "x = 2"]).
- transformation_type: Optional[str] – tag for the atomic operation (e.g., "add", "subtract", "multiply", "divide", "simplify").

Key methods:
- is_solved(): answer is not None.
- can_be_solved(): is_atomic OR all children are solved.
- add_subtask(child): sets parent, depth, and hierarchical `node_id`.

## Prompts (Exact)
All model calls require JSON-only responses.

1) Decomposition prompt (strict and concise):

```
You are a world-class mathematician assistant who specializes in breaking down math problems into the smallest number of meaningful, non-trivial steps required to reach a solution.

RULES:
- Only decompose a task if it requires multiple mathematical operations.
- A task is atomic if it can be completed with a single mathematical operation (one arithmetic step, one equation simplification, or one formula application).
- Reject any step that merely interprets or restates the problem (e.g., "identify the LHS", "locate the equals sign", "parse variables", "observe that..."). Decomposition steps must transform the mathematical expression via an operation.
- Minimize the number of steps. Do not create subtasks unless absolutely necessary.
- Ensure there are at most 6 decomposition steps per problem or subtask.
- Always keep both sides of the equation visible and balanced. Do not isolate the target variable until the final atomic step. Example chain:
  2x + 4 = 8 → 2x = 4 (subtract 4 from both sides) → x = 2 (divide both sides by 2).
- When applying an operation, show it on both sides explicitly before simplifying (e.g., 2x + 4 = 8 → 2x + 4 - 4 = 8 - 4 → 2x = 4).
- One operation per decomposition step. Break multi-operation transformations into separate atomic steps (first subtract, then divide, etc.).
- Only apply algebraically equivalent transformations: add/subtract the same quantity on both sides; multiply/divide both sides by the same non-zero constant; avoid unjustified rearrangements or simplifications.
- Each decomposition step must be strictly simpler than the previous, reducing complexity and moving toward the solution target (no repeating the same form).
- Prefer transforming the left-hand side (LHS) first, unless there is a clear reason to simplify the right-hand side (e.g., obvious fraction reduction).
- Avoid verbose or redundant decompositions. If a transformation is unambiguous as one step, do not split it further without mathematical nuance.

Respond ONLY with a valid JSON object:

Format:
{
  "question": "<the problem or subtask>",
  "is_atomic": true,
  "decomposition": []
}

Or for non-atomic:
{
  "question": "<the problem or subtask>",
  "is_atomic": false,
  "decomposition": [
    { "step": 1, "description": "<subtask description>" },
    { "step": 2, "description": "<subtask description>" }
  ]
}

Decompose this problem: {question}
```

2) Atomic solving prompt:

```
You are a world-class mathematician. Solve this atomic mathematical task and respond ONLY with a JSON object:

{
  "task": "<the task description>",
  "answer": "<your numerical or mathematical answer>",
  "explanation": "<brief explanation of how you solved it>"
}

Constraints:
- Solve only the single operation described in the task. Do not simplify further or solve the entire equation unless explicitly asked.
- Keep both sides of the equation visible if applicable. Do not isolate the target variable unless the task explicitly requests it.

Solve this atomic task: {task}
```

3) Combination prompt (for compound tasks using solved children):

```
You are a world-class mathematician. Given the results from subtasks, combine them to solve the main problem.

Main task: {main_task}
Subtask results: {subtask_results}

Respond ONLY with a JSON object:
{
  "task": "<the main task>",
  "answer": "<final combined answer>",
  "explanation": "<how you combined the subtask results>"
}

Constraints:
- Do not re-solve from scratch. Do not introduce new operations. Use only the provided subtask answers to conclude the main task logically.
```

## Atomicity: What Makes a Task Atomic?
A task is atomic if:
- The LLM returns `is_atomic: true` in the decomposition response, OR
- The node hit the maximum allowed depth (see stopping rules), OR
- A decomposition error occurs (node is forced atomic to keep progress).

`can_be_solved()` returns true when:
- node.is_atomic is True (atomic tasks can be solved directly), OR
- every child has an answer.

A node is considered solved when `answer is not None`.

## Decomposition Flow
1) Start: User enters a problem and clicks “Decompose”. The app creates a root `TaskNode` with `node_id="root"` and depth 0.
2) For each node, `_decompose_node` decides:
   - If `node.depth >= MAX_DEPTH` (currently 4): mark atomic and stop decomposing this branch.
   - Else call LLM (task_type="decompose") with the Decomposition prompt.
3) Parse response (`_parse_llm_response` strips code fences and extracts JSON), then apply filters:
   - Filter out trivial/meta steps (e.g., patterns like `identify|locate|parse|observe|recognize|note that`). Steps must perform a concrete transformation.
   - Remove duplicates and steps that just restate the parent task.
   - Collapse redundant step shapes (e.g., the same operation applied twice without change).
   - Enforce `MAX_STEPS_PER_NODE = 6`; if exceeded, treat as an error (verbosity) and mark node atomic.
   - If no meaningful steps remain, mark node as atomic.
4) Optional semantic de-duplication: use embedding similarity to remove near-duplicate subtasks (> 0.95 similarity).
5) Recurse: `_decompose_node` is called on each accepted subtask via worker threads.
6) Completion: When `pending_decompositions` is empty, `_check_decomposition_complete` enables “Solve Tree”, expands the tree, updates stats, and refreshes the graph.

## Intermediate Expression Propagation (Lazy Rewriting)
- After solving a subtask, if the next sibling subtask depends on the prior result, dynamically rewrite its `description`/`current_expression` to reflect the newly obtained expression.
- Maintain `current_expression` per node and append to `history` as transformations occur.
- Downstream nodes should operate on the latest available expression, not a stale plan.

## Solving Flow (Bottom-Up)
- The app alternates between solving atomic tasks and, when none remain, solving the highest compound task whose children are all solved.
- Atomic: `_solve_atomic_task` calls LLM (task_type="solve_atomic") with the Atomic prompt.
  - Validation (recommended): ensure the atomic result performs exactly one operation and does not leap ahead (e.g., does not isolate the variable prematurely). If violated, flag a logic error and retry or mark as error per policy.
- Compound: `_solve_compound_task` calls LLM (task_type="combine") with child results formatted as lines.
  - The combination must not introduce new operations—only stitch together child results.
- On success: the node’s `answer` is set; `history` and `current_expression` are updated; the tree and graph update; then the loop continues via a short `QTimer` delay until the root is solved.

Traversal helpers:
- `_find_next_solvable_atomic_task(node)`: first unsolved atomic found depth-first.
- `_find_next_solvable_compound_task(node)`: post-order; returns the first unsolved compound where `can_be_solved()` is true.

## Stopping Logic for Decomposition
Decomposition stops on a branch when any of these occur:
1) Depth cap: `node.depth >= MAX_DEPTH` (currently 4) – node is forced atomic.
2) LLM says atomic: decomposition response includes `is_atomic: true`.
3) Verbosity: more than `MAX_STEPS_PER_NODE` surviving steps (after filtering) – branch is marked atomic.
4) Error: any decomposition error converts the node to `Atomic (Error)`.

Overall decomposition completes when there are no pending worker threads (`pending_decompositions` is empty).

## Pre-solve Validation (Optional)
- Use symbolic math (e.g., `sympy`) to validate atomic operations and simplifications before accepting them.
- Checks include:
  - The declared transformation is algebraically equivalent to the prior expression.
  - Exactly one operation was applied.
  - No premature isolation of variables unless explicitly requested by the task.

## UI & Visualization
- Tree view (left): columns [Description, Type, Answer, Status).
  - Background colors: Atomic = light yellow; Solved cells = light green. Root uses a light blue tint.
- Graph view (separate dialog): live-updated node-link diagram.
  - Colors: Solved (green), Atomic (yellow), Compound (light blue).
  - Zoom In/Out, Fit to view; tooltips show id, type, depth, subtasks, description, answer.
- Solved Tree panel: indented text of the current tree and final answer.
- Statistics: total nodes, atomic/compound counts, solved nodes, max depth, completion %.
- Consistency: when `current_expression` or `answer` updates on a node, propagate updates to dependent subtasks and refresh both Tree and Graph views via signals/events to prevent desynchronization.

## Resilience & Parsing
- `_parse_llm_response` strips ``` and ```json fences and falls back to extracting the first JSON object in the response text.
- If parsing fails, the node is treated as atomic (safe fallback).
- Post-parse filtering removes meta-steps, duplicate steps, and redundant operations; semantic de-duplication (optional) removes near-duplicates.

## API & Models
- Uses OpenAI Chat Completions via the official Python SDK (`openai` package).
- Default small-model options: `gpt-4o-mini`, `o3-mini` (see `AVAILABLE_MODELS` in code).
- Requires an API key (configure via UI). The app reads `MATHSAGENT_API_KEY` or `OPENAI_API_KEY` from the environment.

## Logging
- Console and file: `math_agent.log` via Python `logging`.
- In-app “Debug Information” panel shows timestamped messages.

## Limits & Notes
- `MAX_DEPTH` limits breadth/height and guards runaway decomposition.
- `MAX_STEPS_PER_NODE = 6` caps local branching and reduces verbosity.
- Optional: embedding-based semantic collapse for near-duplicate subtasks (similarity > 0.95).
- On any error during decomposition/solving, the app logs and continues (atomic fallback for decomposition errors).

## Optional Enhancements
- current_expression field – track evolving expressions in each node; enables dynamic solving and lazy rewriting.
- transformation_type field – annotate each atomic step (add, subtract, divide, etc.) for UI/analytics.
- Expression history trace – maintain `history` per node for debugging, UI display, and explainability.
- Live Step Preview – surface the next atomic step in a tooltip for UX.
- Toggle “eager mode” – choose between full-step solving vs lazy-solving.
- Human Explanation Mode – translate the solved tree into natural language.
