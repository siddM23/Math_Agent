import json
import re
import logging
import datetime
from typing import Optional, List, Dict, Any, Union
from dataclasses import dataclass, field
from PySide6.QtCore import QThread, Signal

from llm_client import LLMClient, LLMResult
from llm_roles import resolve_role_config
from log_utils import configure_logging

# Configure logging once
configure_logging()
logger = logging.getLogger(__name__)
transcript_logger = logging.getLogger("transcript")

@dataclass
class TaskNode:
    """Enhanced TaskNode with tree structure and solving capabilities"""
    description: str
    is_atomic: bool = False
    answer: Optional[str] = None
    subtasks: Optional[List['TaskNode']] = None
    parent: Optional['TaskNode'] = None
    depth: int = 0
    node_id: str = ""
    current_expression: Optional[str] = None
    history: List[str] = field(default_factory=list)
    transformation_type: Optional[str] = None
    
    def __post_init__(self):
        if self.subtasks is None:
            self.subtasks = []
        if not self.node_id:
            self.node_id = ""
        try:
            if not self.current_expression and isinstance(self.description, str) and (
                '=' in self.description or any(ch in self.description for ch in '+-*/^')
            ):
                self.current_expression = self.description
        except Exception:
            pass
        if self.history is None:
            self.history = []
    
    def add_subtask(self, subtask: 'TaskNode'):
        """Add a subtask and set parent relationship"""
        if self.subtasks is None:
            self.subtasks = []
        subtask.parent = self
        subtask.depth = self.depth + 1
        parent_id = self.node_id or "root"
        subtask.node_id = f"{parent_id}.{len(self.subtasks) + 1}"
        self.subtasks.append(subtask)
    
    def is_solved(self) -> bool:
        """Check if this node has been solved"""
        return self.answer is not None
    
    def can_be_solved(self) -> bool:
        """Check if this node can be solved (all children solved or is atomic)"""
        if self.is_atomic:
            return True
        return all(child.is_solved() for child in self.subtasks)
    
    def get_unsolved_children(self) -> List['TaskNode']:
        """Get all unsolved child nodes"""
        return [child for child in self.subtasks if not child.is_solved()]
    
    def solve_from_children(self) -> str:
        """Combine answers from child nodes"""
        if self.is_atomic:
            return self.answer or "No answer provided"
        
        child_answers = [f"Step {i+1}: {child.answer}" for i, child in enumerate(self.subtasks) if child.answer]
        return f"Combined result from {len(child_answers)} subtasks: [{'; '.join(child_answers)}]"

# Prompt templates
DECOMPOSITION_PROMPT = """You are a world-class mathematician assistant who specializes in breaking down math problems into the smallest number of meaningful, non-trivial steps required to reach a solution.

Before deciding if a task is atomic, you MUST first mentally solve the ENTIRE problem from start to finish.  
- If more than ONE mathematical operation (arithmetic step, equation simplification, or formula application) is required anywhere in the solution chain, the task is NOT atomic.
- Only if the ENTIRE problem can be solved with exactly ONE operation from start to final answer may it be marked atomic.

RULES:
- One operation = adding/subtracting the same quantity on both sides, OR multiplying/dividing both sides by the same non-zero number, OR applying a single formula/substitution.  
- Operations that affect multiple terms (e.g., clearing fractions by multiplying by the LCM) still count as ONE operation only if it immediately yields the final answer.
- If clearing denominators, moving terms, or combining like terms still leaves work to do, the task is NOT atomic.
- Do not compress multiple operations into one step — each action that changes the equation's structure counts.
- Always keep both sides visible in every step.
- Do not isolate the target variable until the final atomic step in the chain.
- Never mark a problem atomic if further simplification, rearrangement, or arithmetic is still needed after the first transformation.

FORMAT:
{{
    "question": "<the problem or subtask>",
    "is_atomic": true,
    "decomposition": []
}}
OR
{{
    "question": "<the problem or subtask>",
    "is_atomic": false,
    "decomposition": [
        {{ "step": 1, "description": "<subtask description>" }},
        {{ "step": 2, "description": "<subtask description>" }}
    ]
}}

Decompose this problem: {question}"""


SOLVING_PROMPT = """You are a world-class mathematician. Solve this atomic mathematical task and respond ONLY with a JSON object (no markdown, no code fences).

Constraints:
- Solve only the single operation described in the task. Do not simplify further or solve the entire equation unless explicitly asked.
- Keep both sides of the equation visible if applicable. Do not isolate the target variable unless the task explicitly requests it.

{{
    "task": "<the task description>",
    "answer": "<equation or value>",
    "explanation": "<brief explanation of how you got the answer>"
}}

Solve this atomic task: {task}"""

COMBINING_PROMPT = """You are a world-class mathematician. Given the results from subtasks, combine them to solve the main problem.

Main task: {main_task}
Subtask results: {subtask_results}

Respond ONLY with a JSON object (no markdown, no code fences):
{{
  "task": "<the main task>",
  "answer": "<final numeric value or simplified expression>",
  "explanation": "<how you combined the subtask results>"
}}

Constraints:
- Do not re-solve from scratch. Do not introduce new operations. Use only the provided subtask answers to conclude the main task logically.
"""

# Constants
MAX_RETRIES = 3
MAX_DEPTH = 4
MAX_STEPS_PER_NODE = 6

# Model registry for OpenAI Chat Completions
AVAILABLE_MODELS: Dict[str, str] = {
    "gpt-4o-mini": "gpt-4o-mini",
    "o3-mini": "o3-mini",
}

class LLMWorker(QThread):
    """Worker thread for LLM API calls"""
    finished = Signal(str, str, object)  # task_type, question, result (LLMResult)
    error = Signal(str, str, str)  # task_type, question, error_msg

    def __init__(self, task_type: str, question: str, model_id: str, api_key: str = "", subtask_results: str = ""):
        super().__init__()
        self.task_type = task_type  # "decompose", "solve_atomic", "combine"
        self.question = question
        self.model_id = model_id
        self.api_key = api_key
        self.subtask_results = subtask_results
        self._stop_requested = False
        self._client: Optional[LLMClient] = None
        
    def run(self):
        try:
            if self._stop_requested:
                return

            # Generate appropriate prompt based on task type
            if self.task_type == "decompose":
                prompt = DECOMPOSITION_PROMPT.format(question=self.question)
            elif self.task_type == "solve_atomic":
                prompt = SOLVING_PROMPT.format(task=self.question)
            elif self.task_type == "combine":
                prompt = COMBINING_PROMPT.format(main_task=self.question, subtask_results=self.subtask_results)
            else:
                raise ValueError(f"Unknown task type: {self.task_type}")

            # Log prompt to transcript (pre-call)
            try:
                transcript_logger.info(json.dumps({
                    "ts": datetime.datetime.utcnow().isoformat() + "Z",
                    "phase": self.task_type,
                    "model": self.model_id,
                    "prompt": prompt,
                    "question": self.question,
                    "subtask_results": self.subtask_results if self.task_type == "combine" else None
                }, ensure_ascii=False))
            except Exception:
                pass

            if not self.api_key:
                raise Exception("OpenAI API key is required. Configure it in the app.")

            if not self._client:
                self._client = LLMClient(self.api_key)

            model_name = AVAILABLE_MODELS.get(self.model_id, self.model_id)
            config = resolve_role_config(self.task_type, model_name)
            messages = [{"role": "user", "content": prompt}]

            # Log the message payload as well
            try:
                transcript_logger.info(json.dumps({
                    "ts": datetime.datetime.utcnow().isoformat() + "Z",
                    "phase": f"{self.task_type}:payload",
                    "model": config.model,
                    "messages": messages
                }, ensure_ascii=False))
            except Exception:
                pass

            result = self._client.generate(messages=messages, config=config)
            response_text = result.text
            parsed_payload = result.parsed.model_dump() if result.parsed else None
            
            # Log response to transcript (post-call)
            try:
                transcript_logger.info(json.dumps({
                    "ts": datetime.datetime.utcnow().isoformat() + "Z",
                    "phase": self.task_type,
                    "model": config.model,
                    "response": response_text,
                    "parsed": parsed_payload,
                    "question": self.question
                }, ensure_ascii=False))
            except Exception:
                pass
            
            if not self._stop_requested:
                self.finished.emit(self.task_type, self.question, result)
                
        except Exception as e:
            logger.error(f"LLM Worker Error for '{self.question}': {str(e)}")
            if not self._stop_requested:
                self.error.emit(self.task_type, self.question, str(e))

    def stop(self):
        self._stop_requested = True

class MathTaskEngine:
    """Core logic for math task decomposition and solving"""
    
    def __init__(self):
        self.task_tree: Optional[TaskNode] = None
        self.workers: List[LLMWorker] = []
        self.pending_decompositions: Dict[str, LLMWorker] = {}
        
    def create_root_task(self, problem: str) -> TaskNode:
        """Create a new root task node"""
        self.task_tree = TaskNode(description=problem, node_id="root")
        return self.task_tree
    
    def parse_llm_response(self, response: Union[str, LLMResult]) -> Dict[str, Any]:
        """Parse LLM response and extract JSON"""
        try:
            if isinstance(response, LLMResult):
                if response.parsed is not None:
                    return response.parsed.model_dump()
                response_text = response.text
            else:
                response_text = response

            # Remove code blocks if present
            response_text = response_text.strip()
            if response_text.startswith('```json'):
                response_text = response_text[7:]
            if response_text.startswith('```'):
                response_text = response_text[3:]
            if response_text.endswith('```'):
                response_text = response_text[:-3]
            
            response_text = response_text.strip()
            
            # Try to extract JSON object
            if response_text.startswith('{') and response_text.endswith('}'):
                return json.loads(response_text)
            else:
                # Find JSON in text
                start = response_text.find('{')
                end = response_text.rfind('}')
                if start != -1 and end != -1:
                    json_str = response_text[start:end+1]
                    return json.loads(json_str)
        
        except Exception as e:
            logger.debug(f"JSON parsing error: {str(e)}")
            snippet = response_text if 'response_text' in locals() else str(response)
            logger.debug(f"Raw response: {snippet[:200]}...")
        
        # Fallback - mark as atomic
        return {"is_atomic": True, "decomposition": []}

    def extract_answer(self, data: Dict[str, Any], raw_response: Union[str, LLMResult, None] = "") -> str:
        """Extract an answer string from parsed JSON with fallbacks and synonyms."""
        try:
            for key in ("answer", "result", "solution", "value", "output", "equation", "resulting_equation"):
                if key in data:
                    v = data.get(key)
                    if isinstance(v, (str, int, float)):
                        s = str(v).strip()
                        if s:
                            return s
            # Fallback: try to mine an equation/value from explanation or raw text
            if isinstance(raw_response, LLMResult) and raw_response.parsed is not None:
                parsed = raw_response.parsed
                answer = getattr(parsed, "answer", None)
                if isinstance(answer, str) and answer.strip():
                    return answer.strip()
            if isinstance(raw_response, LLMResult):
                text = raw_response.text.strip()
                if text:
                    return text
            elif isinstance(raw_response, str):
                text = raw_response.strip()
                if text:
                    return text
        except Exception:
            pass
        return "No answer"

    def update_history_after_solve(self, task: TaskNode, expr: str):
        """Update current expression/history for the solved task and its ancestors."""
        if not expr or '=' not in expr:
            return
        parent = task.parent
        if parent is not None:
            try:
                parent.current_expression = expr
                parent.history = (parent.history or []) + [expr]
            except Exception:
                pass
        try:
            inherited = (parent.history if parent else [])
            task.current_expression = expr
            task.history = list(inherited)
        except Exception:
            pass

    def propagate_equation_to_next_siblings(self, task: TaskNode):
        """Propagate the latest equation context to subsequent sibling tasks."""
        parent = task.parent
        if not parent or not parent.subtasks:
            return
        try:
            siblings = parent.subtasks
            seen_task = False
            ctx = task.answer if isinstance(task.answer, str) and '=' in task.answer else parent.current_expression
            if not ctx:
                return
            for sibling in siblings:
                if sibling is task:
                    seen_task = True
                    continue
                if not seen_task:
                    continue
                sibling.current_expression = ctx
                if isinstance(sibling.description, str) and '=' not in sibling.description:
                    sibling.description = self.augment_with_context(sibling.description, parent)
        except Exception:
            logger.debug("Propagation warning", exc_info=True)

    def check_atomic_scope_violation(self, task: TaskNode, answer_expr: str) -> bool:
        """Detect if the atomic solver applied more than one operation."""
        try:
            if not isinstance(answer_expr, str) or '=' not in answer_expr:
                return False
            desc = (task.description or "").lower()
            ctx = self.get_equation_context(task)
            if re.search(r'\b(solve for|isolate|find the value of)\b', desc):
                return False
            if not re.search(r'\b(add|subtract|multiply|divide|simplify|expand|factor|combine like terms)\b', desc):
                return False
            if re.match(r'^\s*[A-Za-z][A-Za-z0-9_]*\s*=\s*.+$', answer_expr):
                if not re.match(r'^\s*[A-Za-z][A-Za-z0-9_]*\s*=\s*.+$', ctx or '') and ('=' in (ctx or '')):
                    return True
            return False
        except Exception:
            return False

    def find_next_solvable_atomic_task(self, node: TaskNode) -> Optional[TaskNode]:
        """Find the next atomic task that can be solved"""
        if node.is_atomic and not node.is_solved():
            return node
        
        for child in node.subtasks:
            result = self.find_next_solvable_atomic_task(child)
            if result:
                return result
        
        return None
    
    def find_next_solvable_compound_task(self, node: TaskNode) -> Optional[TaskNode]:
        """Find the next compound task that can be solved (all children solved)"""
        # Check children first (post-order)
        for child in node.subtasks:
            result = self.find_next_solvable_compound_task(child)
            if result:
                return result
        
        # Check this node
        if not node.is_atomic and not node.is_solved() and node.can_be_solved():
            return node
        
        return None
    
    def find_node_by_id(self, root: TaskNode, target_id: str) -> Optional[TaskNode]:
        """Find a node by its ID"""
        if root.node_id == target_id:
            return root
        
        for child in root.subtasks:
            result = self.find_node_by_id(child, target_id)
            if result:
                return result
        
        return None
    
    def collect_tree_stats(self, node: TaskNode) -> Dict[str, Any]:
        """Collect statistics about the tree"""
        stats = {
            'total_nodes': 0,
            'atomic_tasks': 0,
            'compound_tasks': 0,
            'solved_nodes': 0,
            'max_depth': node.depth
        }
        
        def traverse(n: TaskNode):
            stats['total_nodes'] += 1
            stats['max_depth'] = max(stats['max_depth'], n.depth)
            
            if n.is_atomic:
                stats['atomic_tasks'] += 1
            else:
                stats['compound_tasks'] += 1
            
            if n.is_solved():
                stats['solved_nodes'] += 1
            
            for child in n.subtasks:
                traverse(child)
        
        traverse(node)
        
        stats['completion_rate'] = (stats['solved_nodes'] / max(1, stats['total_nodes'])) * 100
        return stats
    
    def render_tree(self, node: TaskNode, indent: int = 0) -> List[str]:
        """Render the decomposition tree as indented lines with answers."""
        prefix = " " * (indent * 4)
        line = f"{prefix}- {node.description}: {node.answer or ''}"
        lines = [line]
        for child in node.subtasks:
            lines.extend(self.render_tree(child, indent + 1))
        return lines

    def format_solution_explanation(self, node: TaskNode, indent: int = 0) -> List[str]:
        """Produce an indented explanation suitable for export."""
        lines: List[str] = []
        prefix = " " * (indent * 4)
        annotation = ""
        try:
            if node.answer:
                annotation = f" -> {node.answer}"
            elif node.current_expression:
                annotation = f" -> {node.current_expression}"
        except Exception:
            pass
        lines.append(f"{prefix}{node.description}{annotation}")
        for child in getattr(node, 'subtasks', []) or []:
            lines.extend(self.format_solution_explanation(child, indent + 1))
        return lines

    # --- Decomposition filtering helpers ---
    def normalize_text(self, s: str) -> str:
        """Normalize text for comparisons (lowercase, collapse whitespace)."""
        try:
            s = s.strip().lower()
            # Remove leading numbering like "Step 1:", "1.", "(1)", "- "
            s = re.sub(r'^\s*(step\s*\d+[:.)-]?\s*)', '', s)
            s = re.sub(r'^\s*[-•]\s*', '', s)
            s = re.sub(r'\s+', ' ', s)
            return s
        except Exception:
            return s or ''

    def is_trivial_step(self, parent_desc: str, step_desc: str) -> bool:
        """Heuristic to drop trivial/meta or redundant steps."""
        p = self.normalize_text(parent_desc)
        s = self.normalize_text(step_desc)
        if not s or len(s) < 4:
            return True
        # Exact repetition of parent description
        if s == p:
            return True
        # Obvious meta/trivial prefixes
        trivial_prefixes = (
            'identify ', 'locate ', 'parse ', 'read ', 'understand ', 'restate ', 'rewrite ',
            'extract ', 'note ', 'clarify ', 'ensure ', 'check ', 'label ', 'list ', 'recognize ',
            'find the lhs', 'find the rhs', 'left-hand side', 'right-hand side', 'lhs', 'rhs',
            'state the problem', 'consider the problem', 'consider the question', 'given '
        )
        if s.startswith(trivial_prefixes):
            return True
        # Extremely generic non-actionable steps
        generic_phrases = (
            'analyze the problem', 'break down the problem', 'use logical reasoning',
            'apply the appropriate formula', 'apply relevant formulas', 'set up the equation only'
        )
        for gp in generic_phrases:
            if s == gp:
                return True
        return False

    def filter_decomposition_steps(self, parent_desc: str, raw_decomposition: Any) -> List[Dict[str, Any]]:
        """Sanitize, deduplicate, and filter decomposition steps from the LLM."""
        steps: List[Dict[str, Any]] = []

        # Coerce incoming structure to a list of step dicts
        raw_list: List[Any]
        if isinstance(raw_decomposition, list):
            raw_list = raw_decomposition
        elif isinstance(raw_decomposition, dict):
            # If dict like {"steps": [...]}
            if 'steps' in raw_decomposition and isinstance(raw_decomposition['steps'], list):
                raw_list = raw_decomposition['steps']
            else:
                # Take dict values as steps in order of key
                raw_list = list(raw_decomposition.values())
        elif isinstance(raw_decomposition, str):
            # Split lines into candidate steps
            raw_list = [x.strip() for x in raw_decomposition.splitlines() if x.strip()]
        else:
            raw_list = []

        seen: set[str] = set()
        step_no = 1
        for item in raw_list:
            # Extract description
            desc = None
            if isinstance(item, dict):
                if 'description' in item and isinstance(item['description'], str):
                    desc = item['description']
                elif 'task' in item and isinstance(item['task'], str):
                    desc = item['task']
                elif 'step' in item and isinstance(item['step'], str):
                    desc = item['step']
            elif isinstance(item, str):
                desc = item

            if not desc:
                continue
            norm = self.normalize_text(desc)
            if not norm:
                continue
            if self.is_trivial_step(parent_desc, norm):
                continue
            if norm in seen:
                continue
            seen.add(norm)
            steps.append({"step": step_no, "description": desc.strip()})
            step_no += 1

        return steps

    def get_equation_context(self, node: TaskNode) -> str:
        """Find the nearest ancestor (including root) that contains an equation, preferring answers, then descriptions."""
        curr = node
        try:
            while curr is not None:
                if isinstance(curr.current_expression, str) and '=' in curr.current_expression:
                    return curr.current_expression
                if isinstance(curr.answer, str) and '=' in curr.answer:
                    return curr.answer
                if isinstance(curr.description, str) and '=' in curr.description:
                    return curr.description
                curr = curr.parent
        except Exception:
            pass
        return ""

    def augment_with_context(self, desc: str, parent_node: TaskNode) -> str:
        """Append explicit equation context to a subtask description when missing."""
        try:
            if not isinstance(desc, str):
                return desc
            if '=' in desc:
                return desc
            lower = desc.lower()
            keywords = (
                "equation",
                "both sides",
                "lhs",
                "rhs",
                "balance",
                "maintain equality",
            )
            if not any(k in lower for k in keywords):
                return desc
            ctx = self.get_equation_context(parent_node)
            if ctx:
                # Avoid duplicating if already mentions 'of the equation'
                if 'of the equation' in desc.lower():
                    return desc
                return f"{desc} of the equation: {ctx}"
        except Exception:
            pass
        return desc
