import sys
import json
import re
import logging
import datetime
import time
import requests
from typing import Optional, List, Dict, Any
from dataclasses import dataclass, field
import os
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget,
    QTreeWidgetItem, QPushButton, QComboBox, QLineEdit, QLabel,
    QMessageBox, QTextEdit, QSplitter, QProgressBar, QDialog,
    QDialogButtonBox, QFormLayout, QSpinBox, QCheckBox, QGraphicsView, QGraphicsScene
)
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QMutex, QMutexLocker
from PySide6.QtGui import QFont, QColor, QPen, QBrush, QPainter
from dotenv import load_dotenv

# Missing stdlib and third-party imports
import os
import sys
import re
import json
import datetime
import logging
import requests

try:
    load_dotenv()
except Exception as e:
    # Ignore malformed .env entries instead of crashing the app
    print(f"Warning: .env parse error: {e}")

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
    # --- Added metadata for propagation/UX ---
    current_expression: Optional[str] = None
    history: List[str] = field(default_factory=list)
    transformation_type: Optional[str] = None

    def __post_init__(self):
        if self.subtasks is None:
            self.subtasks = []
        # Ensure node_id for root
        if not self.node_id:
            self.node_id = ""
        # Initialize current_expression from description if it looks like an equation
        try:
            if not self.current_expression and isinstance(self.description, str) and ('=' in self.description or any(ch in self.description for ch in '+-*/^')):
                self.current_expression = self.description
        except Exception:
            pass
        # Ensure history is a list
        if self.history is None:
            self.history = []

    def add_subtask(self, subtask: 'TaskNode'):
        if self.subtasks is None:
            self.subtasks = []
        subtask.parent = self
        subtask.depth = self.depth + 1
        self.subtasks.append(subtask)
        # Assign hierarchical node_id based on order
        parent_id = self.node_id or "root"
        subtask.node_id = f"{parent_id}.{len(self.subtasks)}"

    def is_solved(self) -> bool:
        return self.answer is not None

    def can_be_solved(self) -> bool:
        if self.is_atomic:
            return True
        return bool(self.subtasks) and all(child.is_solved() for child in self.subtasks)

    def get_unsolved_children(self) -> List['TaskNode']:
        """Get all unsolved child nodes"""
        return [child for child in self.subtasks if not child.is_solved()]

    def solve_from_children(self) -> str:
        """Combine answers from child nodes (fallback summarization)"""
        if self.is_atomic:
            return self.answer or ""
        child_answers = [f"Step {i+1}: {child.answer}" for i, child in enumerate(self.subtasks) if child.answer]
        return f"Combined result from {len(child_answers)} subtasks: [{'; '.join(child_answers)}]"

# Enhanced prompt template for better JSON extraction
DECOMPOSITION_PROMPT = """You are a world-class mathematician assistant who specializes in breaking down math problems into the smallest number of meaningful, non-trivial steps required to reach a solution.

Before deciding if a task is atomic, you MUST first mentally solve the ENTIRE problem from start to finish.  
- If more than ONE mathematical operation (arithmetic step, equation simplification, or formula application) is required anywhere in the solution chain, the task is NOT atomic.
- Only if the ENTIRE problem can be solved with exactly ONE operation from start to final answer may it be marked atomic.

RULES:
- Always Follow PEDMAS Rules
- One operation = adding/subtracting the same quantity on both sides, OR multiplying/dividing both sides by the same non-zero number, OR applying a single formula/substitution.  
- Operations that affect multiple terms (e.g., clearing fractions by multiplying by the LCM) still count as ONE operation only if it immediately yields the final answer.
- If clearing denominators, moving terms, or combining like terms still leaves work to do, the task is NOT atomic.
- Do not compress multiple operations into one step — each action that changes the equation's structure counts.
- Always keep both sides visible in every step.
- Do not isolate the target variable until the final atomic step in the chain.
- Never mark a problem atomic if further simplification, rearrangement, or arithmetic is still needed after the first transformation.

EXAMPLES OF TRICKY CASES THAT SHOULD *NOT* BE MARKED ATOMIC:
Example 1:
{{
    "question": "2x − 3/4 + 5 = x + 7/3^2 − 5",
    "is_atomic": false,
    "decomposition": [
        {{ "step": 1, "description": "Evaluate 3^2 and simplify the fraction 7/9" }},
        {{ "step": 2, "description": "Combine like terms on each side" }},
        {{ "step": 3, "description": "Move all x terms to one side" }},
        {{ "step": 4, "description": "Isolate x and solve" }}
    ]
}}

Example 2:
{{
    "question": "(x + 1)^2 = 2(x − 3)",
    "is_atomic": false,
    "decomposition": [
        {{ "step": 1, "description": "Expand (x + 1)^2 using the binomial formula" }},
        {{ "step": 2, "description": "Expand 2(x − 3)" }},
        {{ "step": 3, "description": "Move all terms to one side" }},
        {{ "step": 4, "description": "Solve the quadratic equation" }}
    ]
}}

Example 3:
{{
    "question": "5(2x − 1) + 3 = 18",
    "is_atomic": false,
    "decomposition": [
        {{ "step": 1, "description": "Distribute 5 across (2x − 1)" }},
        {{ "step": 2, "description": "Add like terms" }},
        {{ "step": 3, "description": "Isolate x" }}
    ]
}}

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




SOLVING_PROMPT = """You are a world-class mathematician.
Given the mathematical expression or equation below, perform the specific atomic step requested.

Expression/Equation: {task}

Return your response as a JSON object with these exact fields:
- "task": the original expression/equation
- "answer": the result after performing this one step  
- "explanation": brief explanation of what was done

Constraints:
- Operate only on the given expression/equation.
- Do NOT simplify or solve beyond what is explicitly required.
- Preserve all variables and both sides of the equation if present.
- Output intermediate results exactly in their mathematical form.

Respond ONLY with a valid JSON object, no markdown, no code fences, no explanation outside the JSON."""


SOLVING_RETRY_PROMPT = """The previous output was not valid JSON. Output ONLY valid JSON now:

Expression/Equation: {task}

Return your response as a JSON object with these exact fields:
- "task": the original expression/equation
- "answer": the result after performing this one step  
- "explanation": brief explanation of what was done

Respond ONLY with a valid JSON object, no markdown, no code fences, no explanation outside the JSON."""


COMBINING_PROMPT = """You are a world-class mathematician.
Given the sequential results from subtasks, produce the final answer.

Respond ONLY with a JSON object. Do not include markdown, code fences, or any text before or after the JSON.

Main task: {main_task}
Subtask results: {subtask_results}

Respond ONLY with a JSON object:
{{
  "task": "<the main task>",
  "answer": "<final numeric value or simplified expression>",
  "explanation": "<how you combined the subtask answers>"
}}

Constraints:
- Do not re-solve from scratch.
- Follow the equations exactly as updated in each subtask.
Always produce valid JSON.
"""


MAX_RETRIES = 3
MAX_DEPTH = 4
MAX_STEPS_PER_NODE = 6

# OpenRouter API Configuration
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
            # Extract content from choices
            if 'choices' in data and isinstance(data['choices'], list) and len(data['choices']) > 0:
                choice = data['choices'][0]
                # OpenRouter usually returns { message: { content } }
                content = (
                    (choice.get('message') or {}).get('content')
                    or choice.get('text')
                    or ""
                )
                if isinstance(content, list):
                    # Some models can return array of parts; concatenate text parts
                    content = "".join(part.get('text', '') if isinstance(part, dict) else str(part) for part in content)
                if not isinstance(content, str):
                    content = str(content)
                return content
            raise Exception("No choices returned from OpenRouter")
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

    def __init__(self, task_type: str, question: str, model_id: str, api_key: str = "", subtask_results: str = "", is_retry: bool = False):
        super().__init__()
        self.task_type = task_type  # "decompose", "solve_atomic", "combine"
        self.question = question
        self.model_id = model_id
        self.api_key = api_key
        self.subtask_results = subtask_results
        self.is_retry = is_retry
        self._stop_requested = False
        
    def run(self):
        try:
            if self._stop_requested:
                return

            # Generate appropriate prompt based on task type
            if self.task_type == "decompose":
                prompt = DECOMPOSITION_PROMPT.format(question=self.question)
            elif self.task_type == "solve_atomic":
                if self.is_retry:
                    prompt = SOLVING_RETRY_PROMPT.format(task=self.question)
                else:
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

            # Require API key (no mock path here)
            if not self.api_key:
                raise Exception("OpenRouter API key is required. Configure it in the app.")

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

    def _log_transcript(self, prompt: str, response: str):
        """Log the prompt and response to the JSONL transcript file."""
        try:
            # Prepare log entry
            entry = {
                "prompt": prompt,
                "response": response
            }
            # Log as JSON
            transcript_logger.info(json.dumps(entry, ensure_ascii=False))
        except Exception as e:
            logger.error(f"Failed to log transcript: {str(e)}")

    def stop(self):
        self._stop_requested = True

class APIKeyDialog(QDialog):
    """Dialog for entering OpenRouter API key"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OpenRouter API Configuration")
        self.setModal(True)
        self.resize(450, 200)
        
        layout = QVBoxLayout()
        
        # Instructions
        instructions = QLabel("""
<b>OpenRouter API Key Required</b><br><br>
This application requires an OpenRouter API key to function.<br>
Get one at: <a href="https://openrouter.ai/keys">https://openrouter.ai/keys</a><br><br>
All operations (decomposition and solving) use real LLM calls.
        """)
        instructions.setWordWrap(True)
        instructions.setOpenExternalLinks(True)
        layout.addWidget(instructions)
        
        # API Key input
        layout.addWidget(QLabel("OpenRouter API Key:"))
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.Password)
        self.api_key_input.setPlaceholderText("sk-or-...")
        layout.addWidget(self.api_key_input)
        
        # Save checkbox
        self.save_checkbox = QCheckBox("Save API key for this session")
        self.save_checkbox.setChecked(True)
        layout.addWidget(self.save_checkbox)
        
        # Buttons
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        
        self.setLayout(layout)
        self.api_key_input.setFocus()
    
    def get_api_key(self) -> tuple[str, bool]:
        return self.api_key_input.text().strip(), self.save_checkbox.isChecked()

class SolveDialog(QDialog):
    """Dialog for inputting atomic task solutions"""
    def __init__(self, task_description: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Solve Atomic Task")
        self.setModal(True)
        self.resize(400, 200)
        
        layout = QVBoxLayout()
        
        # Task description
        task_label = QLabel(f"Task: {task_description}")
        task_label.setWordWrap(True)
        task_label.setFont(QFont("Arial", 10, QFont.Bold))
        layout.addWidget(task_label)
        
        # Answer input
        layout.addWidget(QLabel("Enter your answer:"))
        self.answer_input = QLineEdit()
        layout.addWidget(self.answer_input)
        
        # Buttons
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        
        self.setLayout(layout)
        self.answer_input.setFocus()
    
    def get_answer(self) -> str:
        return self.answer_input.text().strip()

class TreeGraphWindow(QDialog):
    """A dialog that visualizes the task tree as a graph"""
    def __init__(self, root: Optional[TaskNode], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tree Graph Viewer")
        self.resize(900, 600)
        self.root = root
        
        layout = QVBoxLayout()
        controls = QHBoxLayout()
        self.zoom_in_btn = QPushButton("＋ Zoom In")
        self.zoom_out_btn = QPushButton("－ Zoom Out")
        self.fit_btn = QPushButton("Fit")
        controls.addWidget(self.zoom_in_btn)
        controls.addWidget(self.zoom_out_btn)
        controls.addWidget(self.fit_btn)
        controls.addStretch()
        layout.addLayout(controls)
        
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setRenderHint(QPainter.Antialiasing, True)
        self.view.setDragMode(QGraphicsView.ScrollHandDrag)
        layout.addWidget(self.view)
        
        self.setLayout(layout)
        
        self.zoom_in_btn.clicked.connect(lambda: self.view.scale(1.2, 1.2))
        self.zoom_out_btn.clicked.connect(lambda: self.view.scale(1/1.2, 1/1.2))
        self.fit_btn.clicked.connect(self.fit_in_view)
        
        if self.root:
            self.rebuild_scene()

    def update_root(self, root: Optional[TaskNode]):
        self.root = root
        self.rebuild_scene()

    def fit_in_view(self):
        items_rect = self.scene.itemsBoundingRect()
        if not items_rect.isNull():
            self.view.fitInView(items_rect.adjusted(-40, -40, 40, 40), Qt.KeepAspectRatio)

    def rebuild_scene(self):
        self.scene.clear()
        if not self.root:
            return
        
        # Compute layout positions
        positions: Dict[str, tuple[float, float]] = {}
        nodes_by_id: Dict[str, TaskNode] = {}
        next_y = {"val": 0.0}
        v_gap = 80.0
        h_gap = 240.0
        node_w, node_h = 220.0, 60.0
        
        def place(node: TaskNode, depth: int) -> float:
            nodes_by_id[node.node_id] = node
            if not node.subtasks:
                y = next_y["val"]
                next_y["val"] += 1.0
            else:
                child_ys = [place(c, depth + 1) for c in node.subtasks]
                y = sum(child_ys) / max(1.0, float(len(child_ys)))
            positions[node.node_id] = (depth * h_gap, y * v_gap)
            return y
        
        place(self.root, 0)
        
        # Draw edges first
        edge_pen = QPen(QColor(150, 150, 150))
        edge_pen.setWidth(2)
        for pid, parent in nodes_by_id.items():
            for child in parent.subtasks:
                if child.node_id in positions:
                    x1, y1 = positions.get(pid, (0.0, 0.0))
                    x2, y2 = positions.get(child.node_id, (0.0, 0.0))
                    self.scene.addLine(x1 + node_w/2, y1 + node_h/2, x2 + node_w/2, y2 + node_h/2, edge_pen)
        
        # Draw nodes
        for nid, (x, y) in positions.items():
            node = nodes_by_id[nid]
            # Color by status
            if node.is_solved():
                fill = QColor(200, 255, 200)  # green
            elif node.is_atomic:
                fill = QColor(255, 255, 200)  # yellow
            else:
                fill = QColor(220, 235, 255)  # light blue
            
            rect = self.scene.addRect(x, y, node_w, node_h, QPen(Qt.black), QBrush(fill))
            
            # Text (wrap to width)
            text = self.scene.addText(self._short_text(node.description))
            text.setDefaultTextColor(Qt.black)
            text.setTextWidth(node_w - 12)
            text.setPos(x + 6, y + 6)
            
            # Subtitle/status
            status = ("Solved" if node.is_solved() else ("Atomic" if node.is_atomic else f"Compound ({len(node.subtasks)})"))
            ans = node.answer or ""
            sub = self.scene.addText(status + (f" — {str(ans)[:30]}..." if ans and len(str(ans)) > 30 else (f" — {ans}" if ans else "")))
            sub.setDefaultTextColor(QColor(80, 80, 80))
            sub.setTextWidth(node_w - 12)
            sub.setPos(x + 6, y + node_h/2)
            
            # Tooltip with details
            tip = self._tooltip_for(node)
            rect.setToolTip(tip)
            text.setToolTip(tip)
            sub.setToolTip(tip)
        
        self.fit_in_view()

    def _short_text(self, s: str, max_len: int = 120) -> str:
        return s if len(s) <= max_len else s[:max_len - 1] + "…"

    def _tooltip_for(self, node: TaskNode) -> str:
        st = "Solved" if node.is_solved() else ("Atomic" if node.is_atomic else "Compound")
        parts = [
            f"ID: {node.node_id}",
            f"Type: {st}",
            f"Depth: {node.depth}",
            f"Subtasks: {len(node.subtasks)}",
            f"Description: {node.description}",
        ]
        if node.answer:
            parts.append(f"Answer: {node.answer}")
        if node.current_expression and node.current_expression != node.answer:
            parts.append(f"Current expr: {node.current_expression}")
        if node.history:
            parts.append(f"History len: {len(node.history)}")
        return "\n".join(parts)

class DecomposerApp(QWidget):
    """Main application for recursive task decomposition"""
    
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Recursive Math Task Decomposer - Tree Structure")
        self.setMinimumSize(1000, 700)
        
        # Core data structures
        self.task_tree: Optional[TaskNode] = None
        self.workers: List[LLMWorker] = []
        self.pending_decompositions: Dict[str, LLMWorker] = {}
        self.tree_items: Dict[str, QTreeWidgetItem] = {}  # node_id -> QTreeWidgetItem
        self.mutex = QMutex()
        self.graph_window: Optional[TreeGraphWindow] = None
        
        # API configuration
        self.api_key = ""
        self.api_configured = False
        
        self._setup_ui()
        # Load default API key from environment
        env_key = os.environ.get("MATHSAGENT_API_KEY", "") or os.environ.get("OPENROUTER_API_KEY", "")
        if env_key:
            self.api_key = env_key
            self.api_configured = True
            self.api_status_label.setText("✓ Configured")
            self.api_status_label.setStyleSheet("color: green;")
            self._log_debug("Loaded OpenRouter API key from environment variable")
        self._connect_signals()

    def closeEvent(self, event):
        """
        Handles the window closing event to gracefully shut down worker threads.
        """
        active_workers = []
        with QMutexLocker(self.mutex):
            active_workers = list(self.workers) # Make a copy

        if active_workers:
            self._log_debug(f"Window closing. Attempting to stop {len(active_workers)} worker(s)...")
            for worker in active_workers:
                worker.stop()  # Signal the thread to stop
                worker.wait(5000) # Wait for the thread to finish (e.g., max 5 seconds)
            self._log_debug("All workers stopped.")

        event.accept() # Allow the window to close

    def _setup_ui(self):
        """Setup the user interface"""
        main_layout = QVBoxLayout()
        
        # API Configuration panel
        api_layout = QHBoxLayout()
        api_layout.addWidget(QLabel("🔑 API:"))
        
        self.api_status_label = QLabel("Not configured")
        self.api_status_label.setStyleSheet("color: red;")
        api_layout.addWidget(self.api_status_label)
        
        self.configure_api_btn = QPushButton("Configure API")
        self.configure_api_btn.clicked.connect(self.configure_api)
        api_layout.addWidget(self.configure_api_btn)
        
        api_layout.addStretch()
        main_layout.addLayout(api_layout)
        
        # Control panel
        control_layout = QHBoxLayout()
        
        control_layout.addWidget(QLabel("Model:"))
        self.model_combo = QComboBox()
        self.model_combo.addItems(list(OPENROUTER_MODELS.keys()))
        self.model_combo.setCurrentText("gemini-2.0-flash")
        control_layout.addWidget(self.model_combo)
        
        control_layout.addWidget(QLabel("Problem:"))
        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText("Enter math problem (e.g., (3^2 + 4) * (6 - 2) / 2)")
        control_layout.addWidget(self.input_edit)
        
        self.decompose_btn = QPushButton("🌳 Decompose")
        self.solve_btn = QPushButton("🧮 Solve Tree")
        self.solve_btn.setEnabled(False)
        self.view_graph_btn = QPushButton("🗺️ View Graph")
        self.view_graph_btn.setEnabled(False)
        self.view_graph_btn.clicked.connect(self.open_graph_view)
        control_layout.addWidget(self.decompose_btn)
        control_layout.addWidget(self.solve_btn)
        control_layout.addWidget(self.view_graph_btn)
        
        main_layout.addLayout(control_layout)
        
        # Progress bar
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setRange(0, 0)  # Indeterminate
        main_layout.addWidget(self.progress_bar)
        
        # Main content area
        splitter = QSplitter(Qt.Horizontal)
        
        # Left side - Tree view
        left_widget = QWidget()
        left_layout = QVBoxLayout()
        left_layout.addWidget(QLabel("📊 Task Decomposition Tree"))
        
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Task Description", "Type", "Answer", "Status"])
        self.tree.setAlternatingRowColors(True)
        left_layout.addWidget(self.tree)
        
        left_widget.setLayout(left_layout)
        splitter.addWidget(left_widget)
        
        # Right side - Debug and info
        right_widget = QWidget()
        right_layout = QVBoxLayout()
        right_layout.addWidget(QLabel("🔍 Debug Information"))
        
        self.debug_text = QTextEdit()
        self.debug_text.setReadOnly(True)
        self.debug_text.setMaximumHeight(300)
        self.debug_text.setPlainText("Ready to decompose problems...")
        right_layout.addWidget(self.debug_text)
        
        right_layout.addWidget(QLabel("📝 Tree Statistics"))
        self.stats_text = QTextEdit()
        self.stats_text.setReadOnly(True)
        self.stats_text.setMaximumHeight(200)
        right_layout.addWidget(self.stats_text)

        # Solved tree view panel
        right_layout.addWidget(QLabel("🗺️ Solved Tree"))
        self.solved_tree_text = QTextEdit()
        self.solved_tree_text.setReadOnly(True)
        self.solved_tree_text.setMaximumHeight(300)
        right_layout.addWidget(self.solved_tree_text)
        
        right_widget.setLayout(right_layout)
        splitter.addWidget(right_widget)
        
        splitter.setSizes([700, 300])
        main_layout.addWidget(splitter)
        
        self.setLayout(main_layout)
    
    def configure_api(self):
        """Configure OpenRouter API"""
        dialog = APIKeyDialog(self)
        if dialog.exec() == QDialog.Accepted:
            api_key, save_session = dialog.get_api_key()
            
            if api_key:
                self.api_key = api_key
                self.api_configured = True
                self.api_status_label.setText("✓ Configured")
                self.api_status_label.setStyleSheet("color: green;")
                self._log_debug("OpenRouter API key configured")
            else:
                self.api_key = ""
                self.api_configured = False
                self.api_status_label.setText("Not configured")
                self.api_status_label.setStyleSheet("color: red;")
                self._log_debug("API key cleared")
    
    def _connect_signals(self):
        """Connect UI signals"""
        self.decompose_btn.clicked.connect(self.start_decomposition)
        self.solve_btn.clicked.connect(self.start_solving)
        self.tree.itemDoubleClicked.connect(self.on_tree_item_double_clicked)
    
    def start_decomposition(self):
        """Start the decomposition process"""
        problem = self.input_edit.text().strip()
        if not problem:
            QMessageBox.warning(self, "Input Required", "Please enter a math problem to decompose.")
            return
        
        model_id = self.model_combo.currentText()
        
        if not self.api_configured or not self.api_key:
            self.configure_api()
            if not self.api_configured:
                return
        
        # Reset UI
        self.tree.clear()
        self.debug_text.clear()
        self.tree_items.clear()
        self.stats_text.clear()
        self.solved_tree_text.clear()
        self.pending_decompositions.clear()
        
        self.task_tree = TaskNode(description=problem, node_id="root")
        self.view_graph_btn.setEnabled(True)
        
        self.decompose_btn.setText("🔄 Decomposing...")
        self.decompose_btn.setEnabled(False)
        self.solve_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        
        root_item = QTreeWidgetItem([problem, "Root", "", "Pending"])
        root_item.setBackground(0, QColor(240, 248, 255))
        self.tree.addTopLevelItem(root_item)
        self.tree_items[self.task_tree.node_id] = root_item
        
        self._decompose_node(self.task_tree)
        
        self._log_debug(f"Started sequential decomposition for: {problem}")
        self._log_debug(f"Using model: {model_id}")

    def _decompose_node(self, node: TaskNode):
        """Decompose a single node sequentially."""
        if node.depth >= MAX_DEPTH:
            node.is_atomic = True
            self._update_tree_item(node, "Atomic (Max Depth)", "Ready to solve")
            self._log_debug(f"Node '{node.description}' marked atomic due to max depth")
            self._check_decomposition_complete()
            return

        with QMutexLocker(self.mutex):
            if node.node_id in self.pending_decompositions:
                return

            worker = LLMWorker("decompose", node.description, self.model_combo.currentText(), self.api_key)
            worker.finished.connect(lambda tt, q, resp, n=node: self._on_decomposition_finished(n, resp))
            worker.error.connect(lambda tt, q, err, n=node: self._on_decomposition_error(n, err))

            self.pending_decompositions[node.node_id] = worker
            worker.start()
            self._log_debug(f"Decomposition worker started for node: {node.node_id}")

    def _on_decomposition_finished(self, node: TaskNode, response: str):
        """Handle completed decomposition with single-level decomposition only."""
        with QMutexLocker(self.mutex):
            if node.node_id in self.pending_decompositions:
                self.pending_decompositions.pop(node.node_id)
        
        try:
            data = self._parse_llm_response(response)
            
            # We only decompose the root node. All of its children are treated as atomic.
            if node.node_id == "root":
                raw_decomposition = data.get("decomposition", [])
                filtered_steps = self._filter_decomposition_steps(node.description, raw_decomposition)

                if not filtered_steps or data.get("is_atomic", False):
                    node.is_atomic = True
                    self._update_tree_item(node, "Atomic", "Ready to solve")
                    self._log_debug("Problem is atomic. No decomposition needed.")
                else:
                    parent_item = self.tree_items[node.node_id]
                    for step_data in filtered_steps:
                        desc = step_data.get("description", "Unknown Step")
                        # **CRITICAL CHANGE**: All sub-tasks are now considered atomic.
                        subtask = TaskNode(description=desc, is_atomic=True) 
                        node.add_subtask(subtask)
                        
                        child_item = QTreeWidgetItem([desc, "Atomic", "", "Ready to solve"])
                        parent_item.addChild(child_item)
                        self.tree_items[subtask.node_id] = child_item

                    self._update_tree_item(node, f"Compound ({len(filtered_steps)} steps)", "Decomposed")
                    self._log_debug(f"Node '{node.description}' decomposed into {len(filtered_steps)} atomic subtasks.")
            
            # Since we are no longer doing recursive decomposition, we can now mark the process as complete.
            self._check_decomposition_complete()

            # Refresh graph window live
            if self.graph_window and self.graph_window.isVisible():
                self.graph_window.update_root(self.task_tree)
                
        except Exception as e:
            self._log_debug(f"Error processing decomposition for '{node.node_id}': {str(e)}")
            self._on_decomposition_error(node, str(e))
        finally:
            # Clean up the worker that called this handler
            with QMutexLocker(self.mutex):
                self.workers = [w for w in self.workers if not w.isFinished()]

    def _on_decomposition_error(self, node: TaskNode, error: str):
        """Handle decomposition error and continue the sequence."""
        with QMutexLocker(self.mutex):
            if node.node_id in self.pending_decompositions:
                self.pending_decompositions.pop(node.node_id)
        
        node.is_atomic = True
        self._update_tree_item(node, "Atomic (Error)", f"Error: {error[:30]}...")
        self._log_debug(f"Node '{node.description}' error: {error}")
        
        self._check_decomposition_complete()
        
        if self.graph_window and self.graph_window.isVisible():
            self.graph_window.update_root(self.task_tree)
        
        # Clean up finished workers
        with QMutexLocker(self.mutex):
            self.workers = [w for w in self.workers if not w.isFinished()]

    def _continue_sequential_decomposition(self, finished_node: TaskNode):
        """Find and start the next node in the depth-first sequence."""
        parent = finished_node.parent
        
        if not parent:
            self._check_decomposition_complete()
            return
            
        try:
            current_index = parent.subtasks.index(finished_node)
            if current_index + 1 < len(parent.subtasks):
                next_sibling = parent.subtasks[current_index + 1]
                self._decompose_node(next_sibling)
            else:
                self._continue_sequential_decomposition(parent)
        except ValueError:
            self._log_debug(f"Error: Could not find node {finished_node.node_id} in parent's subtasks.")
            self._check_decomposition_complete()

    def _check_decomposition_complete(self):
        """Check if all pending decomposition workers are finished."""
        if not self.pending_decompositions:
            self.decompose_btn.setText("🌳 Decompose")
            self.decompose_btn.setEnabled(True)
            self.solve_btn.setEnabled(True)
            self.progress_bar.setVisible(False)
            
            self.tree.expandAll()
            self._update_statistics()
            self._log_debug("✅ Sequential decomposition complete!")

    def start_solving(self):
        """Start the solving process (bottom-up)"""
        if not self.task_tree:
            return
        
        self.solve_btn.setText("🔄 Solving...")
        self.solve_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        
        self._solve_next_atomic_task()
    
    def _solve_next_atomic_task(self):
        """Solve the next available atomic task"""
        atomic_task = self._find_next_solvable_atomic_task(self.task_tree)
        
        if atomic_task is None:
            compound_task = self._find_next_solvable_compound_task(self.task_tree)
            if compound_task:
                self._solve_compound_task(compound_task)
            else:
                self._finish_solving()
        else:
            self._solve_atomic_task(atomic_task)
    
    def _find_next_solvable_atomic_task(self, node: TaskNode) -> Optional[TaskNode]:
        """Find the next atomic task that can be solved"""
        if node.is_atomic and not node.is_solved():
            return node
        for child in node.subtasks:
            result = self._find_next_solvable_atomic_task(child)
            if result:
                return result
        return None
    
    def _find_next_solvable_compound_task(self, node: TaskNode) -> Optional[TaskNode]:
        """Find the next compound task that can be solved (all children solved)"""
        for child in node.subtasks:
            result = self._find_next_solvable_compound_task(child)
            if result:
                return result
        if not node.is_atomic and not node.is_solved() and node.can_be_solved():
            return node
        return None
    
    def _solve_atomic_task(self, task: TaskNode):
        """Solve an atomic task using LLM, preventing prompt contamination."""
        self._log_debug(f"🤖 LLM solving atomic task: {task.description}")
        self._update_tree_item(task, "Atomic", "Solving...")

        # **FIX:** Extract the full mathematical expression from the description
        # Updated regex to include variables and more complex expressions
        math_expression_match = re.search(r'([a-zA-Z0-9\s\.\+\-\*\/\^\(\)]+\s*=\s*[a-zA-Z0-9\s\.\+\-\*\/\^\(\)]+)', task.description)
        if math_expression_match:
            question_for_model = math_expression_match.group(1).strip()
            self._log_debug(f"Extracted math expression for solver: '{question_for_model}'")
        else:
            # If no equation found, use the full description but clean it up
            question_for_model = task.description
            self._log_debug(f"No equation pattern found, using full description: '{question_for_model}'")
        
        worker = LLMWorker("solve_atomic", question_for_model, self.model_combo.currentText(), self.api_key)
        worker.finished.connect(lambda tt, q, resp, t=task, w=worker: self._on_atomic_solve_finished(t, resp, w))
        worker.error.connect(lambda tt, q, err, t=task, w=worker: self._on_atomic_solve_error(t, err, w))
        
        with QMutexLocker(self.mutex):
            self.workers.append(worker)
        worker.start()

    def _retry_atomic_task_with_reprompt(self, task: TaskNode):
        """Retry an atomic task using the special reprompt for JSON parsing failures."""
        self._log_debug(f"🔄 Retrying atomic task with reprompt: {task.description}")
        self._update_tree_item(task, "Atomic", "Retrying...")

        # Extract the mathematical expression like in the original solve method
        math_expression_match = re.search(r'([\d\s\.\+\-\*\/^\(\)]+\s*=\s*[\d\s\.\+\-\*\/^\(\)]+)', task.description)
        if math_expression_match:
            question_for_model = math_expression_match.group(1).strip()
        else:
            ctx = self._get_equation_context(task)
            question_for_model = task.description if not ctx or '=' in task.description else f"{task.description}\n\nApply this to: {ctx}"
        
        # Use the retry-specific worker
        worker = LLMWorker("solve_atomic", question_for_model, self.model_combo.currentText(), self.api_key, "", is_retry=True)
        worker.finished.connect(lambda tt, q, resp, t=task, w=worker: self._on_atomic_solve_finished(t, resp, w))
        worker.error.connect(lambda tt, q, err, t=task, w=worker: self._on_atomic_solve_error(t, err, w))
        
        with QMutexLocker(self.mutex):
            self.workers.append(worker)
        worker.start()

    def _on_atomic_solve_finished(self, task: TaskNode, response: str, worker: LLMWorker):
        """Handle completed atomic task solving and cleanup."""
        try:
            data = self._parse_llm_response(response)
            
            # Check if parsing failed and we got an error response
            if "error" in data and "JSON" in str(data.get("error", "")):
                self._log_debug(f"⚠️ JSON parsing failed for '{task.description}', will retry if possible...")
                # Check retry count
                retry_count = getattr(task, '_retry_count', 0)
                if retry_count < MAX_RETRIES:
                    task._retry_count = retry_count + 1
                    self._log_debug(f"🔄 Retrying atomic task '{task.description}' with reprompt (attempt {task._retry_count + 1}/{MAX_RETRIES + 1})")
                    self._remove_worker(worker)
                    QTimer.singleShot(1000, lambda: self._retry_atomic_task_with_reprompt(task))  # Retry with special prompt
                    return
                else:
                    self._log_debug(f"❌ Max retries exceeded for '{task.description}'")
                    raise ValueError(f"JSON parsing failed after {MAX_RETRIES} retries: {data.get('error', 'Unknown error')}")
            
            answer = self._extract_answer(data, response)
            task.answer = str(answer)

            expr = task.answer.strip() if isinstance(task.answer, str) else ""
            parent = task.parent
            if expr and '=' in expr:
                if parent is not None:
                    parent.current_expression = expr
                    parent.history = (parent.history or []) + [expr]
                task.current_expression = expr
                task.history = list(parent.history if parent else [])

            status_text = "Solved"
            if self._check_atomic_scope_violation(task, expr):
                status_text = "Solved (scope violation)"
                self._log_debug(f"⚠️ Atomic scope violation suspected for '{task.description}' → '{expr}'")

            self._update_tree_item(task, "Atomic", status_text)
            self._log_debug(f"✅ LLM solved atomic: '{task.description}' = {answer}")
            
            self._propagate_equation_to_next_siblings(task)

        except Exception as e:
            self._on_atomic_solve_error(task, str(e), worker)
            return
        finally:
            self._remove_worker(worker)

        if self.graph_window and self.graph_window.isVisible():
            self.graph_window.update_root(self.task_tree)

        QTimer.singleShot(100, self._solve_next_atomic_task)

    def _on_atomic_solve_error(self, task: TaskNode, error: str, worker: LLMWorker):
        """Handle atomic task solving error with retry logic."""
        try:
            # Check if we should retry
            retry_count = getattr(task, '_retry_count', 0)
            if retry_count < MAX_RETRIES and "401" not in error:  # Don't retry auth errors
                task._retry_count = retry_count + 1
                self._log_debug(f"🔄 Retrying atomic task '{task.description}' with reprompt after error (attempt {task._retry_count + 1}/{MAX_RETRIES + 1}): {error[:50]}...")
                self._remove_worker(worker)
                QTimer.singleShot(2000, lambda: self._retry_atomic_task_with_reprompt(task))  # Retry with reprompt
                return
            else:
                # Max retries exceeded or auth error
                task.answer = f"Error: {error[:50]}..."
                self._update_tree_item(task, "Atomic (Error)", f"Error: {error[:30]}...")
                self._log_debug(f"❌ Error solving atomic task '{task.description}' (max retries exceeded): {error}")
        finally:
            self._remove_worker(worker)
        
        if self.graph_window and self.graph_window.isVisible():
            self.graph_window.update_root(self.task_tree)
            
        QTimer.singleShot(100, self._solve_next_atomic_task)

    def _solve_compound_task(self, task: TaskNode):
        """Solve a compound task by combining child answers using LLM"""
        # Check if any subtasks have errors
        failed_subtasks = [child for child in task.subtasks if child.answer and "Error:" in str(child.answer)]
        if failed_subtasks:
            error_msg = f"Cannot combine - {len(failed_subtasks)} subtask(s) failed"
            task.answer = f"Error: {error_msg}"
            self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", f"Error: Failed subtasks")
            self._log_debug(f"❌ {error_msg} for compound task '{task.description}'")
            QTimer.singleShot(100, self._solve_next_atomic_task)
            return

        # Only include successfully solved subtasks
        subtask_results = "\n".join([
            f"Subtask {i+1}: {child.description} = {child.answer}"
            for i, child in enumerate(task.subtasks) 
            if child.is_solved() and not ("Error:" in str(child.answer))
        ])
        
        if not subtask_results:
            task.answer = "Error: No valid subtask results to combine"
            self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", "Error: No valid results")
            self._log_debug(f"❌ No valid subtask results for compound task '{task.description}'")
            QTimer.singleShot(100, self._solve_next_atomic_task)
            return
        
        self._log_debug(f"🤖 LLM combining compound task: {task.description}")
        self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", "Combining...")
        
        worker = LLMWorker("combine", task.description, self.model_combo.currentText(), self.api_key, subtask_results)
        worker.finished.connect(lambda tt, q, resp, t=task, w=worker: self._on_compound_solve_finished(t, resp, w))
        worker.error.connect(lambda tt, q, err, t=task, w=worker: self._on_compound_solve_error(t, err, w))
        
        with QMutexLocker(self.mutex):
            self.workers.append(worker)
        worker.start()
    
    def _on_compound_solve_finished(self, task: TaskNode, response: str, worker: LLMWorker):
        """Handle completed compound task solving"""
        try:
            data = self._parse_llm_response(response)
            answer = self._extract_answer(data, response)
            
            task.answer = str(answer)
            self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", "Solved")
            self._log_debug(f"✅ LLM solved compound: '{task.description}' = {answer}")
        except Exception as e:
            self._on_compound_solve_error(task, str(e), worker)
            return
        finally:
            self._remove_worker(worker)

        QTimer.singleShot(100, self._solve_next_atomic_task)
    
    def _on_compound_solve_error(self, task: TaskNode, error: str, worker: LLMWorker):
        """Handle compound task solving error"""
        task.answer = f"Error: {error[:50]}..."
        self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", f"Error: {error[:30]}...")
        self._log_debug(f"❌ Error solving compound task '{task.description}': {error}")
        
        self._remove_worker(worker)
        QTimer.singleShot(100, self._solve_next_atomic_task)
    
    def _finish_solving(self):
        """Finish the solving process"""
        self.solve_btn.setText("🧮 Solve Tree")
        self.solve_btn.setEnabled(True)
        self.progress_bar.setVisible(False)
        
        if self.task_tree and self.task_tree.is_solved():
            self._log_debug("🎉 Tree solving complete!")
            self._log_debug(f" {self.task_tree.answer}")
            QMessageBox.information(self, "Solution Complete", 
                                  f"Problem solved!\n\nFinal Answer:\n{self.task_tree.answer}")
        else:
            self._log_debug("⚠️ Tree solving incomplete")
            QMessageBox.warning(self, "Solution Incomplete", "Could not fully solve the problem tree.")
        
        self._update_statistics()
        self._write_solution_explanation()
    
    # --- Helper and Utility Methods ---

    def _remove_worker(self, worker_to_remove: QThread):
        """Safely remove a worker from the active list."""
        with QMutexLocker(self.mutex):
            if worker_to_remove in self.workers:
                self.workers.remove(worker_to_remove)

    def _propagate_equation_to_next_siblings(self, solved_node: TaskNode):
        """After solving a step, update the description of subsequent sibling tasks."""
        parent = solved_node.parent
        if not parent or not parent.subtasks:
            return

        try:
            current_index = parent.subtasks.index(solved_node)
        except ValueError:
            self._log_debug(f"Warning: Could not find node {solved_node.node_id} to propagate from.")
            return

        new_context_equation = self._get_equation_context(solved_node)
        if not new_context_equation:
            return

        for i in range(current_index + 1, len(parent.subtasks)):
            sibling_node = parent.subtasks[i]
            if not sibling_node.is_solved():
                if '=' in sibling_node.description:
                    continue

                old_desc_base = re.sub(r'\s+of the equation:.*$', '', sibling_node.description)
                new_desc = f"{old_desc_base} of the equation: {new_context_equation}"
                
                sibling_node.description = new_desc
                if sibling_node.node_id in self.tree_items:
                    self.tree_items[sibling_node.node_id].setText(0, new_desc)
        self._log_debug(f"Propagated context '{new_context_equation}' from node {solved_node.node_id}")

    def _update_tree_item(self, node: TaskNode, type_text: str, status_text: str):
        """Update tree item display"""
        if node.node_id in self.tree_items:
            item = self.tree_items[node.node_id]
            item.setText(1, str(type_text))
            item.setText(2, str(node.answer) if node.answer is not None else "")
            item.setText(3, str(status_text))
            
            if "Error" in status_text:
                item.setForeground(3, QColor("red"))
            elif node.is_solved():
                item.setBackground(2, QColor(200, 255, 200))
            elif node.is_atomic:
                item.setBackground(1, QColor(255, 255, 200))

    def _update_statistics(self):
        """Update tree statistics display"""
        if not self.task_tree:
            return
        
        stats = self._collect_tree_stats(self.task_tree)
        stats_text = f"""📊 Tree Statistics:
• Total nodes: {stats['total_nodes']}
• Atomic tasks: {stats['atomic_tasks']}
• Compound tasks: {stats['compound_tasks']}
• Solved nodes: {stats['solved_nodes']}
• Max depth: {stats['max_depth']}
• Completion: {stats['completion_rate']:.1f}%
        """
        self.stats_text.setPlainText(stats_text)

        lines = self._render_tree(self.task_tree)
        lines.append(f"\nFinal Answer: {self.task_tree.answer or ''}")
        self.solved_tree_text.setPlainText("\n".join(lines))
        
        if self.graph_window and self.graph_window.isVisible():
            self.graph_window.update_root(self.task_tree)

    def _collect_tree_stats(self, node: TaskNode) -> Dict[str, Any]:
        """Collect statistics about the tree"""
        stats = {'total_nodes': 0, 'atomic_tasks': 0, 'compound_tasks': 0, 'solved_nodes': 0, 'max_depth': node.depth}
        
        def traverse(n: TaskNode):
            stats['total_nodes'] += 1
            stats['max_depth'] = max(stats['max_depth'], n.depth)
            if n.is_atomic: stats['atomic_tasks'] += 1
            else: stats['compound_tasks'] += 1
            if n.is_solved(): stats['solved_nodes'] += 1
            for child in n.subtasks: traverse(child)
        
        traverse(node)
        stats['completion_rate'] = (stats['solved_nodes'] / max(1, stats['total_nodes'])) * 100
        return stats
    
    def on_tree_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        """Handle double-click on tree item to solve it if it's atomic."""
        node = self._find_node_by_id(self.task_tree, next((nid for nid, i in self.tree_items.items() if i == item), None))
        if node and node.is_atomic and not node.is_solved():
            self._solve_atomic_task(node)
    
    def _find_node_by_id(self, root: Optional[TaskNode], target_id: Optional[str]) -> Optional[TaskNode]:
        """Find a node by its ID"""
        if not root or not target_id: return None
        if root.node_id == target_id: return root
        for child in root.subtasks:
            result = self._find_node_by_id(child, target_id)
            if result: return result
        return None
    
    def _parse_llm_response(self, response: str) -> Dict[str, Any]:
        """Parse LLM response and extract JSON with robust handling"""
        def extract_json(text):
            text = text.strip()
            if text.startswith("```"):
                text = text.split("```", 2)[1] if len(text.split("```", 2)) > 1 else text  # strip opening fence and language
            return text.strip()
        
        try:
            # Force-trim and fence-strip before parsing
            resp_text = extract_json(response)
            
            # Try to parse as JSON directly first
            try:
                return json.loads(resp_text)
            except json.JSONDecodeError:
                # If that fails, try to extract JSON object using regex
                match = re.search(r'\{[\s\S]*\}', resp_text)
                if not match:
                    raise ValueError(f"No JSON found in: {resp_text[:200]}...")
                return json.loads(match.group(0))
            
        except json.JSONDecodeError as e:
            self._log_debug(f"JSON decode error: {str(e)}. Raw response: {response[:200]}...")
            return {"is_atomic": True, "decomposition": [], "answer": f"Error: {str(e)[:50]}...", "error": str(e)}
        except Exception as e:
            self._log_debug(f"JSON parsing error: {str(e)}. Raw response: {response[:200]}...")
            return {"is_atomic": True, "decomposition": [], "answer": f"Error: {str(e)[:50]}...", "error": str(e)}

    def _extract_answer(self, data: Dict[str, Any], raw_response: str = "") -> str:
        """Extract an answer string from parsed JSON with fallbacks and synonyms."""
        for key in ("answer", "result", "solution", "value", "output", "equation", "resulting_equation"):
            if key in data and isinstance(data[key], (str, int, float)) and str(data[key]).strip():
                return str(data[key])
        
        text = str(data.get("explanation", "")) + "\n" + raw_response
        m = re.search(r'^[^\n]*\b=\b[^\n]*', text, re.MULTILINE)
        if m: return m.group(0).strip()
        m = re.search(r'\b([A-Za-z]\w*)\s*=\s*(-?\d+(?:\.\d+)?)\b', text)
        if m: return f"{m.group(1)} = {m.group(2)}"
        m = re.search(r'(?<![\w.])-?\d+(?:\.\d+)?', text)
        if m: return m.group(0)
        return "No answer found"

    def _render_tree(self, node: TaskNode, indent: int = 0) -> List[str]:
        """Render the decomposition tree as indented lines with answers."""
        prefix = " " * (indent * 4)
        line = f"{prefix}- {node.description}: {node.answer or ''}"
        lines = [line]
        for child in node.subtasks:
            lines.extend(self._render_tree(child, indent + 1))
        return lines

    def _format_solution_explanation(self, node: TaskNode, indent: int = 0) -> List[str]:
        """Produce an indented step list of descriptions with answers."""
        lines: List[str] = []
        prefix = " " * (indent * 4)
        annotation = f" -> {node.answer}" if node.answer else ""
        lines.append(f"{prefix}- {node.description}{annotation}")
        for sub in getattr(node, 'subtasks', []) or []:
            lines.extend(self._format_solution_explanation(sub, indent + 1))
        return lines

    def _write_solution_explanation(self):
        """Persist solution explanation to a text file."""
        if not self.task_tree: return
        out_dir = os.path.join(os.getcwd(), 'Solutions')
        os.makedirs(out_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        safe_problem = re.sub(r'[\s\\/*?:"<>|]', '_', self.task_tree.description)[:50]
        filename = f"{ts}_{safe_problem}_solution.txt"
        path = os.path.join(out_dir, filename)
        
        header = [f"Problem: {self.task_tree.description}", f"Solved on: {datetime.datetime.now().isoformat()}", "---"]
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(header))
                f.write('\n\n')
                f.write('\n'.join(self._format_solution_explanation(self.task_tree)))
                f.write(f"\n\n---\nFinal Answer: {self.task_tree.answer or 'N/A'}\n")
            self._log_debug(f"Solution explanation saved to: {path}")
        except Exception as e:
            self._log_debug(f"Failed to save solution explanation: {e}")

    def _normalize(self, s: str) -> str:
        """Normalize text for comparisons."""
        s = s.strip().lower()
        s = re.sub(r'^\s*(step\s*\d+[:.)-]?\s*|[-•*]\s*)', '', s)
        return re.sub(r'\s+', ' ', s)

    def _is_trivial_step(self, parent_desc: str, step_desc: str) -> bool:
        """Heuristic to drop trivial/meta or redundant steps."""
        p, s = self._normalize(parent_desc), self._normalize(step_desc)
        if not s or len(s) < 4 or s == p: return True
        trivial_prefixes = ('identify', 'locate', 'parse', 'read', 'understand', 'restate', 'rewrite', 'note', 'clarify', 'check', 'label', 'list', 'recognize', 'find the', 'state the', 'consider the')
        if s.startswith(trivial_prefixes): return True
        generic_phrases = ('analyze the problem', 'break down the problem', 'use logical reasoning', 'apply the appropriate formula', 'set up the equation')
        return s in generic_phrases

    def _filter_decomposition_steps(self, parent_desc: str, raw_decomposition: Any) -> List[Dict[str, Any]]:
        """Sanitize, deduplicate, and filter decomposition steps from the LLM."""
        steps, seen = [], set()
        raw_list = raw_decomposition if isinstance(raw_decomposition, list) else []
        for i, item in enumerate(raw_list):
            desc = item.get('description', item.get('task', item.get('step'))) if isinstance(item, dict) else (item if isinstance(item, str) else None)
            if not desc or self._is_trivial_step(parent_desc, desc): continue
            norm = self._normalize(desc)
            if norm in seen: continue
            seen.add(norm)
            steps.append({"step": i + 1, "description": desc.strip()})
        return steps

    def open_graph_view(self):
        """Open (or refresh) the tree graph viewer"""
        if not self.task_tree:
            QMessageBox.information(self, "No Tree", "Please decompose a problem first.")
            return
        if not self.graph_window or not self.graph_window.isVisible():
            self.graph_window = TreeGraphWindow(self.task_tree, self)
        self.graph_window.update_root(self.task_tree)
        self.graph_window.show()
        self.graph_window.raise_()
        self.graph_window.activateWindow()

    def _log_debug(self, message: str):
        """Append a timestamped message to the debug panel and log file."""
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.debug_text.append(f"[{timestamp}] {message}")
        logger.info(message)

    def _get_equation_context(self, node: TaskNode) -> str:
        """Find the most recent equation in the node's ancestry."""
        curr = node
        while curr:
            if isinstance(curr.current_expression, str) and '=' in curr.current_expression: return curr.current_expression
            if isinstance(curr.answer, str) and '=' in curr.answer: return curr.answer
            if isinstance(curr.description, str) and '=' in curr.description: return curr.description
            curr = curr.parent
        return ""

    def _augment_with_context(self, desc: str, parent_node: TaskNode) -> str:
        """Append explicit equation context to a subtask description if missing."""
        if '=' in desc: return desc
        ctx = self._get_equation_context(parent_node)
        return f"{desc} of the equation: {ctx}" if ctx and 'of the equation' not in desc.lower() else desc

    def _check_atomic_scope_violation(self, task: TaskNode, answer_expr: str) -> bool:
        """Heuristic to detect if the atomic solver did more than one operation."""
        if '=' not in answer_expr: return False
        desc = (task.description or "").lower()
        if re.search(r'\b(solve for|isolate|find the value of)\b', desc): return False
        if not re.search(r'\b(add|subtract|multiply|divide|simplify|expand|factor|combine)\b', desc): return False
        if re.match(r'^\s*[a-zA-Z]\w*\s*=\s*.+$', answer_expr):
            ctx = self._get_equation_context(task)
            if ctx and '=' in ctx and not re.match(r'^\s*[a-zA-Z]\w*\s*=\s*.+$', ctx):
                return True
        return False
        
if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = DecomposerApp()
    window.show()
    sys.exit(app.exec())
