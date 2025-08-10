import json
import re
import logging
import datetime
import time
import requests
from typing import Optional, List, Dict, Any
from dataclasses import dataclass
from PySide6.QtCore import QThread, Signal
import os

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('math_agent.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Dedicated transcript logger (JSONL)
transcript_logger = logging.getLogger("transcript")
transcript_logger.setLevel(logging.INFO)
_transcript_handler = logging.FileHandler('llm_transcripts.jsonl', encoding='utf-8')
_transcript_handler.setFormatter(logging.Formatter('%(message)s'))
transcript_logger.addHandler(_transcript_handler)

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
    
    def __post_init__(self):
        if self.subtasks is None:
            self.subtasks = []
    
    def add_subtask(self, subtask: 'TaskNode'):
        """Add a subtask and set parent relationship"""
        subtask.parent = self
        subtask.depth = self.depth + 1
        subtask.node_id = f"{self.node_id}.{len(self.subtasks) + 1}" if self.node_id else str(len(self.subtasks) + 1)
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

RULES:
- Only decompose a task if it requires multiple mathematical operations.
- A task is atomic if it can be completed with a single mathematical operation, such as one arithmetic step, one equation simplification, or one formula application.
- DO NOT create steps about parsing the question (e.g., "identify the LHS", "locate the equals sign", "extract variables").
- Minimize the number of steps. Do not create subtasks unless absolutely necessary.
- Ensure there are at most 6 decomposition steps per problem or subtask.
- Preserve the full equation form at every step (retain both LHS and RHS). Do not isolate x (or the target variable) until the final step. Example: 2x + 4 = 8 → 2x = 4 is OK; x = 2 should only appear at the end.
- When applying an operation, show it on both sides explicitly before simplifying (e.g., 2x + 4 = 8 → 2x + 4 - 4 = 8 - 4 → 2x = 4).
- One operation per decomposition step. Break multi-operation transformations into separate atomic steps (first subtract, then divide, etc.).
- Only apply algebraically equivalent transformations: add/subtract the same quantity on both sides; multiply/divide both sides by the same non-zero constant; avoid unjustified rearrangements or simplifications.
- Each decomposition step must be strictly simpler than the previous, reducing complexity and moving toward solving for the variable (no repeating the same form).
- Prefer transforming the left-hand side (LHS) first, unless there is a clear reason to simplify the right-hand side (e.g., obvious fraction reduction).

Respond ONLY with a valid JSON object:

Format:
{{
  "question": "<the problem or subtask>",
  "is_atomic": true,
  "decomposition": []
}}

Or for non-atomic:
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

Rules for the \"answer\" field:
- If this is an algebraic manipulation step, set \"answer\" to the resulting equation/expression (e.g., \"2x = 4\" or \"x = 2\").
- If it's a numeric computation, set \"answer\" to the computed value (e.g., \"15\").
- Do not include words like \"Answer:\" or prose. Only the equation or value.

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
}}"""

# Constants
MAX_RETRIES = 3
MAX_DEPTH = 4
MAX_STEPS_PER_NODE = 6
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1/chat/completions"

# Model mapping for OpenRouter
OPENROUTER_MODELS = {
    "gemini-2.0-flash": "google/gemini-2.0-flash-001",
    "gpt-oss-20b": "openai/gpt-oss-20b",
    "mistral-3b": "mistralai/ministral-3b",
}

class OpenRouterClient:
    """Client for OpenRouter API calls"""
    
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/your-repo",  # Replace with your app URL
            "X-Title": "Math Task Decomposer"
        })
    
    def create_completion(self, model: str, messages: List[Dict], max_tokens: int = 1000, temperature: float = 0.1) -> str:
        """Create a completion using OpenRouter API"""
        
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False
        }
        
        try:
            response = self.session.post(OPENROUTER_BASE_URL, json=payload, timeout=30)
            response.raise_for_status()
            
            data = response.json()
            
            if 'choices' in data and len(data['choices']) > 0:
                return data['choices'][0]['message']['content'].strip()
            else:
                raise Exception(f"No choices in response: {data}")
                
        except requests.exceptions.RequestException as e:
            raise Exception(f"OpenRouter API request failed: {str(e)}")
        except json.JSONDecodeError as e:
            raise Exception(f"Failed to parse OpenRouter response: {str(e)}")
        except Exception as e:
            raise Exception(f"OpenRouter API error: {str(e)}")

class LLMWorker(QThread):
    """Worker thread for LLM API calls"""
    finished = Signal(str, str, str)  # task_type, question, response
    error = Signal(str, str, str)  # task_type, question, error_msg

    def __init__(self, task_type: str, question: str, model_id: str, api_key: str = "", subtask_results: str = ""):
        super().__init__()
        self.task_type = task_type  # "decompose", "solve_atomic", "combine"
        self.question = question
        self.model_id = model_id
        self.api_key = api_key
        self.subtask_results = subtask_results
        self._stop_requested = False
        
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

            # Check if using mock model (no API key required)
            if self.model_id == "mock-model" or not self.api_key:
                raise Exception("Mock model selected but real LLM API calls are required. Please configure OpenRouter API key and select a real model.")
            else:
                # Use real OpenRouter API
                response = self._call_openrouter_api(prompt)
            
            # Log response to transcript (post-call)
            try:
                transcript_logger.info(json.dumps({
                    "ts": datetime.datetime.utcnow().isoformat() + "Z",
                    "phase": self.task_type,
                    "model": self.model_id,
                    "response": response,
                    "question": self.question
                }, ensure_ascii=False))
            except Exception:
                pass
            
            if not self._stop_requested:
                self.finished.emit(self.task_type, self.question, response)
                
        except Exception as e:
            logger.error(f"LLM Worker Error for '{self.question}': {str(e)}")
            if not self._stop_requested:
                self.error.emit(self.task_type, self.question, str(e))

    def _call_openrouter_api(self, prompt: str) -> str:
        """Make actual API call to OpenRouter"""
        try:
            # Get OpenRouter model name
            openrouter_model = OPENROUTER_MODELS.get(self.model_id, self.model_id)
            
            # Create OpenRouter client
            client = OpenRouterClient(self.api_key)
            
            # Prepare messages
            messages = [
                {"role": "user", "content": prompt}
            ]
            
            # Log the message payload as well
            try:
                transcript_logger.info(json.dumps({
                    "ts": datetime.datetime.utcnow().isoformat() + "Z",
                    "phase": f"{self.task_type}:payload",
                    "model": openrouter_model,
                    "messages": messages
                }, ensure_ascii=False))
            except Exception:
                pass
            
            # Make API call
            response = client.create_completion(
                model=openrouter_model,
                messages=messages,
                max_tokens=1000,
                temperature=0.1
            )
            
            return response
            
        except Exception as e:
            logger.error(f"OpenRouter API call failed: {str(e)}")
            raise e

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
    
    def parse_llm_response(self, response: str) -> Dict[str, Any]:
        """Parse LLM response and extract JSON"""
        try:
            # Remove code blocks if present
            response = response.strip()
            if response.startswith('```json'):
                response = response[7:]
            if response.startswith('```'):
                response = response[3:]
            if response.endswith('```'):
                response = response[:-3]
            
            response = response.strip()
            
            # Try to extract JSON object
            if response.startswith('{') and response.endswith('}'):
                return json.loads(response)
            else:
                # Find JSON in text
                start = response.find('{')
                end = response.rfind('}')
                if start != -1 and end != -1:
                    json_str = response[start:end+1]
                    return json.loads(json_str)
        
        except Exception as e:
            logger.debug(f"JSON parsing error: {str(e)}")
            logger.debug(f"Raw response: {response[:200]}...")
        
        # Fallback - mark as atomic
        return {"is_atomic": True, "decomposition": []}

    def extract_answer(self, data: Dict[str, Any], raw_response: str = "") -> str:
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
            text = ""
            expl = data.get("explanation")
            if isinstance(expl, str):
                text += expl + "\n"
            if isinstance(raw_response, str):
                text += raw_response
            text = text.strip()
            if text:
                # Prefer an equation line containing '='
                m = re.search(r'^[^\n]*\b=\b[^\n]*', text, re.MULTILINE)
                if m:
                    return m.group(0).strip()
                # Pattern like x = 2
                m = re.search(r'\b([A-Za-z][A-Za-z0-9_]*)\s*=\s*(-?\d+(?:\.\d+)?)\b', text)
                if m:
                    return f"{m.group(1)} = {m.group(2)}"
                # Standalone numeric fallback
                m = re.search(r'(?<![\w.])-?\d+(?:\.\d+)?', text)
                if m:
                    return m.group(0)
        except Exception:
            pass
        return "No answer"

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
            ctx = self.get_equation_context(parent_node)
            if ctx:
                # Avoid duplicating if already mentions 'of the equation'
                if 'of the equation' in desc.lower():
                    return desc
                return f"{desc} of the equation: {ctx}"
        except Exception:
            pass
        return desc