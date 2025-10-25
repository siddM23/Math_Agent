import os
import sys
import logging
import datetime
from typing import Optional, List, Dict, Any, Union
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget, 
    QTreeWidgetItem, QPushButton, QComboBox, QLineEdit, QLabel, 
    QMessageBox, QTextEdit, QSplitter, QProgressBar, QDialog,
    QDialogButtonBox, QFormLayout, QSpinBox, QCheckBox, QGraphicsView, QGraphicsScene
)
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QMutex, QMutexLocker
from PySide6.QtGui import QFont, QColor, QPen, QBrush, QPainter
from dotenv import load_dotenv

from llm_client import LLMResult
from math_engine import (
    TaskNode,
    LLMWorker,
    MathTaskEngine,
    AVAILABLE_MODELS,
    MAX_DEPTH,
    MAX_STEPS_PER_NODE,
)
from log_utils import configure_logging

try:
    load_dotenv()
except Exception as e:
    # Ignore malformed .env entries instead of crashing the app
    print(f"Warning: .env parse error: {e}")

# Configure logging once
configure_logging()
logger = logging.getLogger(__name__)
transcript_logger = logging.getLogger("transcript")

class APIKeyDialog(QDialog):
    """Dialog for entering OpenAI API key"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OpenAI API Configuration")
        self.setModal(True)
        self.resize(450, 200)
        
        layout = QVBoxLayout()
        
        # Instructions
        instructions = QLabel("""
<b>OpenAI API Key Required</b><br><br>
This application requires an OpenAI API key to function.<br>
Create one at: <a href="https://platform.openai.com/api-keys">https://platform.openai.com/api-keys</a><br><br>
All operations (decomposition and solving) use real LLM calls.
        """)
        instructions.setWordWrap(True)
        instructions.setOpenExternalLinks(True)
        layout.addWidget(instructions)
        
        # API Key input
        layout.addWidget(QLabel("OpenAI API Key:"))
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.Password)
        self.api_key_input.setPlaceholderText("sk-...")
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
        self.engine = MathTaskEngine()
        self.task_tree: Optional[TaskNode] = None
        self.tree_items: Dict[str, QTreeWidgetItem] = {}  # node_id -> QTreeWidgetItem
        self.mutex = QMutex()
        self.graph_window: Optional[TreeGraphWindow] = None
        
        # API configuration
        self.api_key = ""
        self.api_configured = False
        
        self._setup_ui()
        # Load default API key from environment
        env_key = os.environ.get("MATHSAGENT_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
        if env_key:
            self.api_key = env_key
            self.api_configured = True
            self.api_status_label.setText("✓ Configured")
            self.api_status_label.setStyleSheet("color: green;")
            self._log_debug("Loaded OpenAI API key from environment variable")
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
        self.model_combo.addItems(list(AVAILABLE_MODELS.keys()))
        self.model_combo.setCurrentText(next(iter(AVAILABLE_MODELS.keys())))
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
        """Configure OpenAI API"""
        dialog = APIKeyDialog(self)
        if dialog.exec() == QDialog.Accepted:
            api_key, save_session = dialog.get_api_key()
            
            if api_key:
                self.api_key = api_key
                self.api_configured = True
                self.api_status_label.setText("✓ Configured")
                self.api_status_label.setStyleSheet("color: green;")
                self._log_debug("OpenAI API key configured")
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
                                       "This application requires an OpenAI API key to function.\n\n"
                                       "Do you want to configure it now?",
                                       QMessageBox.Yes | QMessageBox.No)
            if reply == QMessageBox.Yes:
                self.configure_api()
                if not self.api_configured:
                    return
            else:
                return
        
        # Reset UI
        self.engine = MathTaskEngine()
        self.tree.clear()
        self.debug_text.clear()
        self.tree_items.clear()
        self.stats_text.clear()
        
        # Create root task node
        self.task_tree = self.engine.create_root_task(problem)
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
        worker.finished.connect(lambda task_type, q, result: self._on_decomposition_finished(node, result))
        worker.error.connect(lambda task_type, q, err: self._on_decomposition_error(node, err))
        
        self.engine.workers.append(worker)
        self.engine.pending_decompositions[node.node_id] = worker
        
        worker.start()
        self._log_debug(f"Started decomposition for node: {node.node_id}")
    
    def _on_decomposition_finished(self, node: TaskNode, response: LLMResult):
        """Handle completed decomposition"""
        with QMutexLocker(self.mutex):
            try:
                # Clean up worker
                if node.node_id in self.engine.pending_decompositions:
                    worker = self.engine.pending_decompositions.pop(node.node_id)
                    if worker in self.engine.workers:
                        self.engine.workers.remove(worker)
                
                # Parse response
                data = self.engine.parse_llm_response(response)
                node.is_atomic = data.get("is_atomic", True)
                
                if node.is_atomic:
                    self._update_tree_item(node, "Atomic", "Ready to solve")
                    self._log_debug(f"Node '{node.description}' marked as atomic")
                else:
                    # Add subtasks (apply filters & limits)
                    raw_decomposition = data.get("decomposition", [])
                    filtered_steps = self.engine.filter_decomposition_steps(node.description, raw_decomposition)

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
                            desc = self.engine.augment_with_context(raw_desc, node)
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
                
                self.task_tree = self.engine.task_tree

            except Exception as e:
                self._log_debug(f"Error processing decomposition: {str(e)}")
                self._on_decomposition_error(node, str(e))

    def _on_decomposition_error(self, node: TaskNode, error: str):
        """Handle decomposition error"""
        with QMutexLocker(self.mutex):
            # Clean up worker
            if node.node_id in self.engine.pending_decompositions:
                worker = self.engine.pending_decompositions.pop(node.node_id)
                if worker in self.engine.workers:
                    self.engine.workers.remove(worker)
            
            # Mark as atomic due to error
            node.is_atomic = True
            self._update_tree_item(node, "Atomic (Error)", f"Error: {error[:30]}...")
            self._log_debug(f"Node '{node.description}' error: {error}")
            
            self._check_decomposition_complete()
            
            # Refresh graph window live
            if self.graph_window and self.graph_window.isVisible():
                self.graph_window.update_root(self.task_tree)

            self.task_tree = self.engine.task_tree

    def _check_decomposition_complete(self):
        """Check if decomposition is complete"""
        if not self.engine.pending_decompositions:
            self.decompose_btn.setText("🌳 Decompose")
            self.decompose_btn.setEnabled(True)
            self.solve_btn.setEnabled(True)
            self.progress_bar.setVisible(False)
            
            self.tree.expandAll()
            self._update_statistics()
            self._log_debug("✅ Decomposition complete!")
        self.task_tree = self.engine.task_tree
    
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
        atomic_task = self.engine.find_next_solvable_atomic_task(self.task_tree)

        if atomic_task is None:
            # No more atomic tasks - try to solve compound tasks
            compound_task = self.engine.find_next_solvable_compound_task(self.task_tree)
            if compound_task:
                self._solve_compound_task(compound_task)
                # Note: _solve_compound_task now handles continuing the solving process
            else:
                # All done!
                self._finish_solving()
        else:
            # Solve atomic task
            self._solve_atomic_task(atomic_task)
    
    def _solve_atomic_task(self, task: TaskNode):
        """Solve an atomic task using LLM"""
        self._log_debug(f"🤖 LLM solving atomic task: {task.description}")
        
        # Build context-aware question for the model
        if isinstance(task.description, str) and '=' in task.description:
            # If the description already embeds the current equation, don't add an extra context line
            question_for_model = task.description
        else:
            ctx = self.engine.get_equation_context(task)
            question_for_model = task.description
            context_lines: List[str] = []
            history = getattr(task, "history", None) or []
            if history:
                context_lines.append("Relevant transformations so far:")
                context_lines.extend(f"- {expr}" for expr in history if expr)
            parent = task.parent
            if parent:
                sibling_info = []
                for idx, sibling in enumerate(parent.subtasks):
                    if sibling is task:
                        break
                    if sibling.answer:
                        sibling_info.append(f"- Step {idx+1}: {sibling.answer}")
                if sibling_info:
                    context_lines.append("Prior sibling results:")
                    context_lines.extend(sibling_info)
            if ctx:
                context_lines.append(f"Current equation context: {ctx}")
            if context_lines:
                question_for_model = f"{question_for_model}\n\nContext:\n" + "\n".join(context_lines)

        # Create worker for solving atomic task
        worker = LLMWorker("solve_atomic", question_for_model, self.model_combo.currentText(), self.api_key)
        worker.finished.connect(lambda task_type, q, result, w=worker: self._on_atomic_solve_finished_and_cleanup(task, result, w))
        worker.error.connect(lambda task_type, q, err, w=worker: self._on_atomic_solve_error_and_cleanup(task, err, w))
        
        self.engine.workers.append(worker)
        worker.start()

    def _on_atomic_solve_finished_and_cleanup(self, task: TaskNode, response: LLMResult, worker: QThread):
        self._on_atomic_solve_finished(task, response)
        self._remove_worker(worker)

    def _on_atomic_solve_error_and_cleanup(self, task: TaskNode, error: str, worker: QThread):
        self._on_atomic_solve_error(task, error)
        self._remove_worker(worker)

    def _remove_worker(self, worker: Optional[QThread]):
        if worker and worker in self.engine.workers:
            try:
                self.engine.workers.remove(worker)
            except ValueError:
                pass

    # Handlers for atomic solve results
    def _on_atomic_solve_finished(self, task: TaskNode, response: LLMResult):
        """Handle completed atomic task solving."""
        try:
            data = self.engine.parse_llm_response(response)
            answer = self.engine.extract_answer(data, response)
            task.answer = str(answer)

            # Update current expression/history on both the task and its parent (propagation)
            expr = task.answer.strip() if isinstance(task.answer, str) else ""
            parent = task.parent
            if expr and '=' in expr:
                self.engine.update_history_after_solve(task, expr)

            # Scope/atomicity validation heuristic
            status_text = "Solved"
            try:
                if self.engine.check_atomic_scope_violation(task, expr):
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
            self.engine.propagate_equation_to_next_siblings(task)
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
        worker.finished.connect(lambda task_type, q, result: self._on_compound_solve_finished(task, result))
        worker.error.connect(lambda task_type, q, err: self._on_compound_solve_error(task, err))
        
        self.engine.workers.append(worker)
        worker.start()
    
    def _on_compound_solve_finished(self, task: TaskNode, response: LLMResult):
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
            worker = next((w for w in self.engine.workers if hasattr(w, 'question') and w.question == task.description), None)
            if worker and worker in self.engine.workers:
                self.engine.workers.remove(worker)
            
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
        worker = next((w for w in self.engine.workers if hasattr(w, 'question') and w.question == task.description), None)
        if worker and worker in self.engine.workers:
            self.engine.workers.remove(worker)
        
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
            tree_lines = self.engine.render_tree(self.task_tree)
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
            dark_text = QColor(30, 30, 30)
            item.setForeground(1, dark_text)
            item.setForeground(2, dark_text)
            item.setForeground(3, dark_text)
            
            # Color coding
            if node.is_solved():
                item.setBackground(2, QColor(200, 255, 200))  # Light green
            elif node.is_atomic:
                item.setBackground(1, QColor(255, 255, 200))  # Light yellow
    
    def _update_statistics(self):
        """Update tree statistics display"""
        if not self.task_tree:
            return
        
        stats = self.engine.collect_tree_stats(self.task_tree)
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
            lines = self.engine.render_tree(self.task_tree)
            lines.append("")
            lines.append(f"Final Answer: {self.task_tree.answer or ''}")
            self.solved_tree_text.setPlainText("\n".join(lines))
        
        # Update graph window (if open)
        if self.graph_window and self.graph_window.isVisible():
            self.graph_window.update_root(self.task_tree)

    def on_tree_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        """Handle double-click on tree item"""
        # Find corresponding node
        node = None
        for node_id, tree_item in self.tree_items.items():
            if tree_item == item:
                node = self.engine.find_node_by_id(self.task_tree, node_id)
                break
        
        if node and node.is_atomic and not node.is_solved():
            self._solve_atomic_task(node)
    
    def _parse_llm_response(self, response: Union[str, LLMResult]) -> Dict[str, Any]:
        """Backwards-compatible shim that delegates to MathTaskEngine."""
        return self.engine.parse_llm_response(response)

    def _extract_answer(self, data: Dict[str, Any], raw_response: Union[str, LLMResult, None] = "") -> str:
        """Backwards-compatible shim that delegates to MathTaskEngine."""
        return self.engine.extract_answer(data, raw_response)

    def _write_solution_explanation(self):
        """Persist solution explanation to logging/Solutions/<timestamp>_solution.txt."""
        if not self.task_tree:
            return
        lines = self.engine.format_solution_explanation(self.task_tree)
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

if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = DecomposerApp()
    window.show()
    sys.exit(app.exec())
