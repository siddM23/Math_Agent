Perfect. You’re describing a recursive task decomposition agent for mathematics, where:
	•	A complex math problem (q) is broken into subtasks.
	•	Each subtask (q1, q2, etc.) is recursively examined for further decomposition.
	•	The recursion stops when tasks are atomic (can’t be decomposed further — only solved).

This mirrors how a human mathematician would break problems down layer-by-layer until only calculations or trivial steps remain.

⸻

✅ Prompt Template for Recursive Mathematical Task Decomposition

You are a world-class mathematician assistant who specializes in **breaking down complex mathematical problems into minimal, atomic steps**.

Given a math problem, your task is to decompose it into a small number (around 3–4) of clear subtasks. If a subtask is still complex, it should be further decomposed using the **same format and logic**, recursively.

Your goal is to reach **atomic tasks** — ones that involve basic operations or steps and **cannot be decomposed further**.

Use this structured JSON format:

{
  "question": "<the problem or subtask>",
  "is_atomic": true | false,
  "decomposition": [
    {
      "step": <step_number>,
      "description": "<subtask description>"
    },
    ...
  ]
}

If the task is already atomic (like calculating `3^2` or `6 - 2`), set `is_atomic` to `true` and leave `decomposition` as an empty list.

Here is the problem to decompose:


⸻

🧪 Example Input

\left( \frac{(3^2 + 4) \cdot (6 - 2)}{2} \right)^2 - \left( \frac{8}{(1 + 1)^2} + 3 \right)


⸻

✅ Expected Output

{
  "question": "( (3^2 + 4) * (6 - 2) / 2 )^2 - ( 8 / (1 + 1)^2 + 3 )",
  "is_atomic": false,
  "decomposition": [
    {
      "step": 1,
      "description": "Evaluate the first term: ((3^2 + 4) * (6 - 2) / 2)^2"
    },
    {
      "step": 2,
      "description": "Evaluate the second term: (8 / (1 + 1)^2 + 3)"
    },
    {
      "step": 3,
      "description": "Subtract the two evaluated terms from Step 1 and Step 2"
    }
  ]
}


⸻

🔁 Recursive Call for Step 1

Input:

{
  "question": "Evaluate the first term: ((3^2 + 4) * (6 - 2) / 2)^2"
}

LLM Output:

{
  "question": "((3^2 + 4) * (6 - 2) / 2)^2",
  "is_atomic": false,
  "decomposition": [
    { "step": 1, "description": "Evaluate 3^2" },
    { "step": 2, "description": "Add 3^2 + 4" },
    { "step": 3, "description": "Evaluate 6 - 2" },
    { "step": 4, "description": "Multiply the results from Step 2 and Step 3" },
    { "step": 5, "description": "Divide the result by 2" },
    { "step": 6, "description": "Square the final value" }
  ]
}


⸻

🔁 Recursive Call for Step 1.1: Evaluate 3^2

Input:

{
  "question": "Evaluate 3^2"
}

LLM Output:

{
  "question": "Evaluate 3^2",
  "is_atomic": true,
  "decomposition": []
}


⸻

🛠 Code Structure (Conceptual)

You’d use:
	•	A recursive function that sends each task to the LLM.
	•	If is_atomic is false, recurse on each description in decomposition.

⸻

🧱 JSON Schema for Each Node

{
  "question": "string",
  "is_atomic": true | false,
  "decomposition": [ { "step": int, "description": "string" }, ... ]
}


⸻

❓Why This Works

Because this creates a tree structure of tasks:
	•	Root: original question.
	•	Each node: decomposable subtask.
	•	Leaves: atomic steps.

You can:
	•	Display it in a UI
	•	Feed it to solvers
	•	Annotate confidence or difficulty
	•	Track progress on solving

⸻

Want a Python implementation of the recursive wrapper that sends each node to GPT and builds this tree?