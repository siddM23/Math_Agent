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
import json
import datetime
import re
import requests
import logging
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
        env_key = os.environ.get("MATHSAGENT_API_KEY", "")
        if env_key:
            self.api_key = env_key
            self.api_configured = True
            self.api_status_label.setText("✓ Configured")
            self.api_status_label.setStyleSheet("color: green;")
            self._log_debug("Loaded OpenRouter API key from environment variable")
        self._connect_signals()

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
        self.model_combo.addItems([
            "gemini-2.0-flash",
        "gpt-oss-20b",
        "mistral-3b"
    
        ])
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
        self.debug_text.setMaximumHeight(300)
        self.debug_text.setPlainText("Ready to decompose problems...")
        right_layout.addWidget(self.debug_text)
        
        right_layout.addWidget(QLabel("📝 Tree Statistics"))
        self.stats_text = QTextEdit()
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
        
        # Check if API is needed - now required for all operations
        if not self.api_configured or not self.api_key:
            reply = QMessageBox.question(self, "API Configuration Required", 
                                       "This application requires an OpenRouter API key to function.\n\n"
                                       "Do you want to configure it now?",
                                       QMessageBox.Yes | QMessageBox.No)
            if reply == QMessageBox.Yes:
                self.configure_api()
                if not self.api_configured:
                    return
            else:
                return
        
        # Reset UI
        self.tree.clear()
        self.debug_text.clear()
        self.tree_items.clear()
        self.stats_text.clear()
        
        # Create root task node
        self.task_tree = TaskNode(description=problem, node_id="root")
        self.view_graph_btn.setEnabled(True)
        
        # Update UI
        self.decompose_btn.setText("🔄 Decomposing...")
        self.decompose_btn.setEnabled(False)
        self.solve_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        
        # Add root to tree
        root_item = QTreeWidgetItem([problem, "Root", "", "Pending"])
        root_item.setBackground(0, QColor(240, 248, 255))
        self.tree.addTopLevelItem(root_item)
        self.tree_items[self.task_tree.node_id] = root_item
        
        # Start decomposition
        self._decompose_node(self.task_tree)
        
        self._log_debug(f"Started decomposition for: {problem}")
        self._log_debug(f"Using model: {model_id}")
        self._log_debug(f"API mode: Real LLM calls")
    
    def _decompose_node(self, node: TaskNode):
        """Decompose a single node"""
        if node.depth >= MAX_DEPTH:
            node.is_atomic = True
            self._update_tree_item(node, "Atomic (Max Depth)", "Ready to solve")
            self._log_debug(f"Node '{node.description}' marked atomic due to max depth")
            self._check_decomposition_complete()
            return
        
        # Create and start worker for decomposition
        worker = LLMWorker("decompose", node.description, self.model_combo.currentText(), self.api_key)
        worker.finished.connect(lambda task_type, q, resp: self._on_decomposition_finished(node, resp))
        worker.error.connect(lambda task_type, q, err: self._on_decomposition_error(node, err))
        
        self.workers.append(worker)
        self.pending_decompositions[node.node_id] = worker
        
        worker.start()
        self._log_debug(f"Started decomposition for node: {node.node_id}")
    
    def _on_decomposition_finished(self, node: TaskNode, response: str):
        """Handle completed decomposition"""
        with QMutexLocker(self.mutex):
            try:
                # Clean up worker
                if node.node_id in self.pending_decompositions:
                    worker = self.pending_decompositions.pop(node.node_id)
                    if worker in self.workers:
                        self.workers.remove(worker)
                
                # Parse response
                data = self._parse_llm_response(response)
                node.is_atomic = data.get("is_atomic", True)
                
                if node.is_atomic:
                    self._update_tree_item(node, "Atomic", "Ready to solve")
                    self._log_debug(f"Node '{node.description}' marked as atomic")
                else:
                    # Add subtasks (apply filters & limits)
                    raw_decomposition = data.get("decomposition", [])
                    filtered_steps = self._filter_decomposition_steps(node.description, raw_decomposition)

                    # Enforce max steps per node
                    if len(filtered_steps) > MAX_STEPS_PER_NODE:
                        raise ValueError(f"Decomposition too verbose ({len(filtered_steps)} > {MAX_STEPS_PER_NODE}).")

                    # If nothing meaningful remains, mark as atomic
                    if not filtered_steps:
                        node.is_atomic = True
                        self._update_tree_item(node, "Atomic", "Ready to solve")
                        self._log_debug(f"Node '{node.description}' treated as atomic (no meaningful steps)")
                    else:
                        for step_data in filtered_steps:
                            raw_desc = step_data.get("description", f"Step {step_data.get('step', '?')}")
                            desc = self._augment_with_context(raw_desc, node)
                            subtask = TaskNode(description=desc)
                            node.add_subtask(subtask)
                            
                            # Add to tree view
                            parent_item = self.tree_items[node.node_id]
                            child_item = QTreeWidgetItem([desc, "Pending", "", "Analyzing"])
                            parent_item.addChild(child_item)
                            self.tree_items[subtask.node_id] = child_item
                            
                            # Continue decomposition
                            self._decompose_node(subtask)
                        
                        self._update_tree_item(node, f"Compound ({len(filtered_steps)} steps)", "Decomposed")
                        self._log_debug(f"Node '{node.description}' decomposed into {len(filtered_steps)} subtasks (filtered)")
                
                self._check_decomposition_complete()
                
                # Refresh graph window live
                if self.graph_window and self.graph_window.isVisible():
                    self.graph_window.update_root(self.task_tree)
                
            except Exception as e:
                self._log_debug(f"Error processing decomposition: {str(e)}")
                self._on_decomposition_error(node, str(e))

    def _on_decomposition_error(self, node: TaskNode, error: str):
        """Handle decomposition error"""
        with QMutexLocker(self.mutex):
            # Clean up worker
            if node.node_id in self.pending_decompositions:
                worker = self.pending_decompositions.pop(node.node_id)
                if worker in self.workers:
                    self.workers.remove(worker)
            
            # Mark as atomic due to error
            node.is_atomic = True
            self._update_tree_item(node, "Atomic (Error)", f"Error: {error[:30]}...")
            self._log_debug(f"Node '{node.description}' error: {error}")
            
            self._check_decomposition_complete()
            
            # Refresh graph window live
            if self.graph_window and self.graph_window.isVisible():
                self.graph_window.update_root(self.task_tree)

    def _check_decomposition_complete(self):
        """Check if decomposition is complete"""
        if not self.pending_decompositions:
            self.decompose_btn.setText("🌳 Decompose")
            self.decompose_btn.setEnabled(True)
            self.solve_btn.setEnabled(True)
            self.progress_bar.setVisible(False)
            
            self.tree.expandAll()
            self._update_statistics()
            self._log_debug("✅ Decomposition complete!")
    
    def start_solving(self):
        """Start the solving process (bottom-up)"""
        if not self.task_tree:
            return
        
        self.solve_btn.setText("🔄 Solving...")
        self.solve_btn.setEnabled(False)
        
        # Use QTimer to solve one atomic task at a time without blocking UI
        self._solve_next_atomic_task()
    
    def _solve_next_atomic_task(self):
        """Solve the next available atomic task"""
        atomic_task = self._find_next_solvable_atomic_task(self.task_tree)
        
        if atomic_task is None:
            # No more atomic tasks - try to solve compound tasks
            compound_task = self._find_next_solvable_compound_task(self.task_tree)
            if compound_task:
                self._solve_compound_task(compound_task)
                # Note: _solve_compound_task now handles continuing the solving process
            else:
                # All done!
                self._finish_solving()
        else:
            # Solve atomic task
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
        # Check children first (post-order)
        for child in node.subtasks:
            result = self._find_next_solvable_compound_task(child)
            if result:
                return result
        
        # Check this node
        if not node.is_atomic and not node.is_solved() and node.can_be_solved():
            return node
        
        return None
    
    def _solve_atomic_task(self, task: TaskNode):
        """Solve an atomic task using LLM"""
        self._log_debug(f"🤖 LLM solving atomic task: {task.description}")
        
        # Build context-aware question for the model
        if isinstance(task.description, str) and '=' in task.description:
            # If the description already embeds the current equation, don't add an extra context line
            question_for_model = task.description
        else:
            ctx = self._get_equation_context(task)
            question_for_model = task.description if not ctx else f"{task.description}\n\nApply this to: {ctx}"
        
        # Create worker for solving atomic task
        worker = LLMWorker("solve_atomic", question_for_model, self.model_combo.currentText(), self.api_key)
        worker.finished.connect(lambda task_type, q, resp, w=worker: self._on_atomic_solve_finished_and_cleanup(task, resp, w))
        worker.error.connect(lambda task_type, q, err, w=worker: self._on_atomic_solve_error_and_cleanup(task, err, w))
        
        self.workers.append(worker)
        worker.start()

    def _on_atomic_solve_finished_and_cleanup(self, task: TaskNode, response: str, worker: QThread):
        self._on_atomic_solve_finished(task, response)
        self._remove_worker(worker)

    def _on_atomic_solve_error_and_cleanup(self, task: TaskNode, error: str, worker: QThread):
        self._on_atomic_solve_error(task, error)
        self._remove_worker(worker)
    
    # Handlers for atomic solve results
    def _on_atomic_solve_finished(self, task: TaskNode, response: str):
        """Handle completed atomic task solving."""
        try:
            data = self._parse_llm_response(response)
            answer = self._extract_answer(data, response)
            task.answer = str(answer)

            # Update current expression/history on both the task and its parent (propagation)
            expr = task.answer.strip() if isinstance(task.answer, str) else ""
            parent = task.parent
            if expr and '=' in expr:
                # Update parent context/history chain
                if parent is not None:
                    try:
                        parent.current_expression = expr
                        parent.history = (parent.history or []) + [expr]
                    except Exception:
                        pass
                # Update task context/history derived from parent
                try:
                    inherited = (parent.history if parent else [])
                    task.current_expression = expr
                    task.history = list(inherited)
                except Exception:
                    pass

            # Scope/atomicity validation heuristic
            status_text = "Solved"
            try:
                if self._check_atomic_scope_violation(task, expr):
                    status_text = "Solved (scope violation)"
                    self._log_debug(f"⚠️ Atomic scope violation suspected for '{task.description}' → '{expr}'")
            except Exception:
                pass

            self._update_tree_item(task, "Atomic", status_text)
            self._log_debug(f"✅ LLM solved atomic: '{task.description}' = {answer}")
        except Exception as e:
            self._on_atomic_solve_error(task, str(e))
            return

        # Dynamically rewrite subsequent sibling tasks with the updated equation
        try:
            self._propagate_equation_to_next_siblings(task)
        except Exception as e:
            self._log_debug(f"Propagation warning: {e}")

        # Refresh graph window live
        try:
            if self.graph_window and self.graph_window.isVisible():
                self.graph_window.update_root(self.task_tree)
        except Exception:
            pass

        # Continue with next task
        QTimer.singleShot(300, self._solve_next_atomic_task)

    def _on_atomic_solve_error(self, task: TaskNode, error: str):
        """Handle atomic task solving error."""
        try:
            task.answer = f"Error: {error[:30]}..."
            self._update_tree_item(task, "Atomic (Error)", f"Error: {error[:20]}...")
            self._log_debug(f"❌ Error solving atomic task '{task.description}': {error}")
        except Exception:
            pass

        # Refresh graph window live
        try:
            if self.graph_window and self.graph_window.isVisible():
                self.graph_window.update_root(self.task_tree)
        except Exception:
            pass

        # Continue with next task despite error
        QTimer.singleShot(300, self._solve_next_atomic_task)

    def _solve_compound_task(self, task: TaskNode):
        """Solve a compound task by combining child answers using LLM"""
        # Prepare subtask results for the LLM
        subtask_results = []
        for i, child in enumerate(task.subtasks):
            if child.is_solved():
                subtask_results.append(f"Subtask {i+1}: {child.description} = {child.answer}")
        
        subtask_results_str = "\n".join(subtask_results)
        
        self._log_debug(f"🤖 LLM combining compound task: {task.description}")
        
        # Create worker for combining subtask results
        worker = LLMWorker("combine", task.description, self.model_combo.currentText(), self.api_key, subtask_results_str)
        worker.finished.connect(lambda task_type, q, resp: self._on_compound_solve_finished(task, resp))
        worker.error.connect(lambda task_type, q, err: self._on_compound_solve_error(task, err))
        
        self.workers.append(worker)
        worker.start()
    
    def _on_compound_solve_finished(self, task: TaskNode, response: str):
        """Handle completed compound task solving"""
        try:
            # Parse LLM response
            data = self._parse_llm_response(response)
            answer = self._extract_answer(data, response)
            
            # Store only the pure answer (no explanation) and mark status as solved
            task.answer = str(answer)
            self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", "Solved")
            self._log_debug(f"✅ LLM solved compound: '{task.description}' = {answer}")
            
            # Clean up worker
            worker = next((w for w in self.workers if hasattr(w, 'question') and w.question == task.description), None)
            if worker and worker in self.workers:
                self.workers.remove(worker)
            
            # Continue solving after a short delay
            QTimer.singleShot(500, self._solve_next_atomic_task)
            
        except Exception as e:
            self._on_compound_solve_error(task, str(e))
    
    def _on_compound_solve_error(self, task: TaskNode, error: str):
        """Handle compound task solving error"""
        task.answer = f"Error: {error[:30]}..."
        self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", f"Error: {error[:20]}...")
        self._log_debug(f"❌ Error solving compound task '{task.description}': {error}")
        
        # Clean up worker
        worker = next((w for w in self.workers if hasattr(w, 'question') and w.question == task.description), None)
        if worker and worker in self.workers:
            self.workers.remove(worker)
        
        # Continue solving after a short delay
        QTimer.singleShot(500, self._solve_next_atomic_task)
    
    def _finish_solving(self):
        """Finish the solving process"""
        self.solve_btn.setText("🧮 Solve Tree")
        self.solve_btn.setEnabled(True)
        
        if self.task_tree and self.task_tree.is_solved():
            self._log_debug("🎉 Tree solving complete!")
            self._log_debug(f"Final answer: {self.task_tree.answer}")
            QMessageBox.information(self, "Solution Complete", 
                                  f"Problem solved!\n\nFinal Answer:\n{self.task_tree.answer}")
        else:
            self._log_debug("⚠️ Tree solving incomplete")
        
        self._update_statistics()
        # Render solved tree and final answer
        if self.task_tree:
            def render_node(n, indent=0):
                prefix = " " * (indent * 4)
                line = f"{prefix}- {n.description}: {n.answer or ''}"
                lines = [line]
                for c in n.subtasks:
                    lines.extend(render_node(c, indent+1))
                return lines

            tree_lines = render_node(self.task_tree)
            tree_lines.append(f"\nFinal Answer: {self.task_tree.answer or ''}")
            self.solved_tree_text.setPlainText("\n".join(tree_lines))

        # Persist a textual solution explanation export
        try:
            self._write_solution_explanation()
        except Exception as e:
            self._log_debug(f"Solution export failed: {e}")
    
    def _update_tree_item(self, node: TaskNode, type_text: str, status_text: str):
        """Update tree item display"""
        if node.node_id in self.tree_items:
            item = self.tree_items[node.node_id]
            item.setText(1, str(type_text))
            item.setText(2, str(node.answer) if node.answer is not None else "")
            item.setText(3, str(status_text))
            
            # Color coding
            if node.is_solved():
                item.setBackground(2, QColor(200, 255, 200))  # Light green
            elif node.is_atomic:
                item.setBackground(1, QColor(255, 255, 200))  # Light yellow
    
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

        # Update solved tree view
        if self.task_tree:
            lines = self._render_tree(self.task_tree)
            lines.append("")
            lines.append(f"Final Answer: {self.task_tree.answer or ''}")
            self.solved_tree_text.setPlainText("\n".join(lines))
        
        # Update graph window (if open)
        if self.graph_window and self.graph_window.isVisible():
            self.graph_window.update_root(self.task_tree)

    def _collect_tree_stats(self, node: TaskNode) -> Dict[str, Any]:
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
    
    def on_tree_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        """Handle double-click on tree item"""
        # Find corresponding node
        node = None
        for node_id, tree_item in self.tree_items.items():
            if tree_item == item:
                node = self._find_node_by_id(self.task_tree, node_id)
                break
        
        if node and node.is_atomic and not node.is_solved():
            self._solve_atomic_task(node)
    
    def _find_node_by_id(self, root: TaskNode, target_id: str) -> Optional[TaskNode]:
        """Find a node by its ID"""
        if root.node_id == target_id:
            return root
        
        for child in root.subtasks:
            result = self._find_node_by_id(child, target_id)
            if result:
                return result
        
        return None
    
    def _parse_llm_response(self, response: str) -> Dict[str, Any]:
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
            self._log_debug(f"JSON parsing error: {str(e)}")
            self._log_debug(f"Raw response: {response[:200]}...")
        
        # Fallback - mark as atomic
        return {"is_atomic": True, "decomposition": []}

    def _extract_answer(self, data: Dict[str, Any], raw_response: str = "") -> str:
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

    def _render_tree(self, node: TaskNode, indent: int = 0) -> List[str]:
        """Render the decomposition tree as indented lines with answers."""
        prefix = " " * (indent * 4)
        line = f"{prefix}- {node.description}: {node.answer or ''}"
        lines = [line]
        for child in node.subtasks:
            lines.extend(self._render_tree(child, indent + 1))
        return lines

    # --- Solution explanation export helpers ---
    def _format_solution_explanation(self, node: TaskNode, indent: int = 0) -> List[str]:
        """Produce an indented step list of descriptions (optionally annotate with answer/expression)."""
        lines: List[str] = []
        prefix = " " * (indent * 4)
        annotation = ""
        try:
            if getattr(node, 'answer', None):
                annotation = f" -> {node.answer}"
            elif getattr(node, 'current_expression', None):
                annotation = f" -> {node.current_expression}"
        except Exception:
            pass
        lines.append(f"{prefix}{node.description}{annotation}")
        for sub in getattr(node, 'subtasks', []) or []:
            lines.extend(self._format_solution_explanation(sub, indent + 1))
        return lines

    def _write_solution_explanation(self):
        """Persist solution explanation to logging/Solutions/<timestamp>_solution.txt."""
        if not self.task_tree:
            return
        lines = self._format_solution_explanation(self.task_tree)
        out_dir = os.path.join('logging', 'Solutions')
        os.makedirs(out_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"{ts}_solution.txt"
        path = os.path.join(out_dir, filename)
        header = [
            '=== Step-by-Step Solution ===',
            f"Timestamp: {datetime.datetime.now().isoformat()}",
            f"Root Problem: {self.task_tree.description}",
            ''
        ]
        try:
            with open(path, 'w', encoding='utf-8') as f:
                for line in header + lines:
                    f.write(line.rstrip() + '\n')
                f.write('\nFinal Answer: ' + (self.task_tree.answer or '') + '\n')
            self._log_debug(f"Solution explanation saved to: {path}")
        except Exception as e:
            self._log_debug(f"Failed to save solution explanation: {e}")

    # --- Decomposition filtering helpers ---
    def _normalize(self, s: str) -> str:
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

    def _is_trivial_step(self, parent_desc: str, step_desc: str) -> bool:
        """Heuristic to drop trivial/meta or redundant steps."""
        p = self._normalize(parent_desc)
        s = self._normalize(step_desc)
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

    def _filter_decomposition_steps(self, parent_desc: str, raw_decomposition: Any) -> List[Dict[str, Any]]:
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
            norm = self._normalize(desc)
            if not norm:
                continue
            if self._is_trivial_step(parent_desc, norm):
                continue
            if norm in seen:
                continue
            seen.add(norm)
            steps.append({"step": step_no, "description": desc.strip()})
            step_no += 1

        return steps

    def open_graph_view(self):
        """Open (or refresh) the tree graph viewer"""
        if not self.task_tree:
            QMessageBox.information(self, "No Tree", "Please decompose a problem first.")
            return
        if not self.graph_window or not self.graph_window.isVisible():
            self.graph_window = TreeGraphWindow(self.task_tree, self)
            self.graph_window.show()
        else:
            self.graph_window.update_root(self.task_tree)
            try:
                self.graph_window.raise_()
                self.graph_window.activateWindow()
            except Exception:
                pass

    def _log_debug(self, message: str):
        """Append a timestamped message to the debug panel and log file."""
        try:
            timestamp = datetime.datetime.now().strftime("%H:%M:%S")
            if hasattr(self, 'debug_text') and self.debug_text is not None:
                self.debug_text.append(f"[{timestamp}] {message}")
            logger.info(message)
        except Exception:
            # Ensure logging never crashes the app
            try:
                logger.info(message)
            except Exception:
                pass

    def _get_equation_context(self, node: TaskNode) -> str:
        """Find the nearest ancestor (including root) that contains an equation, preferring current_expression, then answers, then descriptions."""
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

    def _augment_with_context(self, desc: str, parent_node: TaskNode) -> str:
        """Append explicit equation context to a subtask description when missing."""
        try:
            if not isinstance(desc, str):
                return desc
            if '=' in desc:
                return desc
            ctx = self._get_equation_context(parent_node)
            if ctx:
                # Avoid duplicating if already mentions 'of the equation'
                if 'of the equation' in desc.lower():
                    return desc
                return f"{desc} of the equation: {ctx}"
        except Exception:
            pass
        return desc

    def _check_atomic_scope_violation(self, task: TaskNode, answer_expr: str) -> bool:
        """Heuristic to detect when the atomic solver went beyond the described single operation.
        Flags if the result isolates a variable while the step description indicates a basic operation.
        """
        try:
            if not isinstance(answer_expr, str) or '=' not in answer_expr:
                return False
            desc = (task.description or "").lower()
            ctx = self._get_equation_context(task)
            # If the description explicitly asks to solve/isolate, it's allowed
            if re.search(r'\b(solve for|isolate|find the value of)\b', desc):
                return False
            # Operation words typically used for single-step manipulations
            if not re.search(r'\b(add|subtract|multiply|divide|simplify|expand|factor|combine like terms)\b', desc):
                return False
            # If answer isolates a single variable on LHS
            if re.match(r'^\s*[A-Za-z][A-Za-z0-9_]*\s*=\s*.+$', answer_expr):
                # If context wasn't already isolated, flag as violation
                if not re.match(r'^\s*[A-Za-z][A-Za-z0-9_]*\s*=\s*.+$', ctx or '') and ('=' in (ctx or '')):
                    return True
            return False
        except Exception:
            return False
        
if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = DecomposerApp()
    window.show()
    sys.exit(app.exec())


