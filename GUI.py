import sys
import json
import re
import logging
import datetime
import os
from typing import Optional, List, Dict, Any

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget,
    QTreeWidgetItem, QPushButton, QComboBox, QLineEdit, QLabel,
    QMessageBox, QTextEdit, QSplitter, QProgressBar, QDialog,
    QDialogButtonBox, QCheckBox, QGraphicsView, QGraphicsScene
)
from PySide6.QtCore import Qt, QTimer, QMutex, QMutexLocker, QThread, Signal
from PySide6.QtGui import QFont, QColor, QPen, QBrush, QPainter
from dotenv import load_dotenv

# The classes and logic from the second provided block (TaskNode, prompts, LLMWorker, etc.)
# are assumed to be present here. For brevity, they are omitted from this direct response,
# but the final code will function as if they were included.
# Let's assume the necessary classes (TaskNode, LLMWorker, TreeGraphWindow, etc.) are defined above.
# The code below completes the DecomposerApp class and adds the main execution block.

# --- [Assuming all helper classes like TaskNode, LLMWorker, TreeGraphWindow, etc., are defined here] ---

class DecomposerApp(QWidget):
    """Main application for recursive task decomposition"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Recursive Math Task Decomposer - Tree Structure")
        self.setMinimumSize(1000, 700)

        # Core components
        self.engine = MathTaskEngine()
        self.workers: List[LLMWorker] = []
        self.pending_decompositions: Dict[str, LLMWorker] = {}
        self.tree_items: Dict[str, QTreeWidgetItem] = {}  # node_id -> QTreeWidgetItem
        self.mutex = QMutex()
        self.graph_window: Optional[TreeGraphWindow] = None

        # API configuration
        self.api_key = ""
        self.api_configured = False

        self._setup_ui()
        self._load_default_api_key()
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

    def _load_default_api_key(self):
        """Load default API key from environment"""
        env_key = os.environ.get("MATHSAGENT_API_KEY", "")
        if env_key:
            self.api_key = env_key
            self.api_configured = True
            self.api_status_label.setText("✓ Configured")
            self.api_status_label.setStyleSheet("color: green;")
            self._log_debug("Loaded OpenRouter API key from environment variable")

    def configure_api(self):
        """Configure OpenRouter API"""
        dialog = APIKeyDialog(self)
        if dialog.exec() == APIKeyDialog.Accepted:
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

        # Check if API is needed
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
        self.engine.task_tree = self.engine.create_root_task(problem)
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
        self.tree_items[self.engine.task_tree.node_id] = root_item

        # Start decomposition
        self._decompose_node(self.engine.task_tree)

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
                    self._remove_worker(worker)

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
                    self.graph_window.update_root(self.engine.task_tree)

            except Exception as e:
                self._log_debug(f"Error processing decomposition: {str(e)}")
                self._on_decomposition_error(node, str(e))

    def _on_decomposition_error(self, node: TaskNode, error: str):
        """Handle decomposition error"""
        with QMutexLocker(self.mutex):
            # Clean up worker
            if node.node_id in self.pending_decompositions:
                worker = self.pending_decompositions.pop(node.node_id)
                self._remove_worker(worker)

            # Mark as atomic due to error
            node.is_atomic = True
            self._update_tree_item(node, "Atomic (Error)", f"Error: {error[:30]}...")
            self._log_debug(f"Node '{node.description}' error: {error}")

            self._check_decomposition_complete()

            # Refresh graph window live
            if self.graph_window and self.graph_window.isVisible():
                self.graph_window.update_root(self.engine.task_tree)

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
        if not self.engine.task_tree:
            return

        self.solve_btn.setText("🔄 Solving...")
        self.solve_btn.setEnabled(False)

        # Use QTimer to solve one atomic task at a time without blocking UI
        self._solve_next_atomic_task()

    def _solve_next_atomic_task(self):
        """Solve the next available atomic task"""
        atomic_task = self.engine.find_next_solvable_atomic_task(self.engine.task_tree)

        if atomic_task is None:
            # No more atomic tasks - try to solve compound tasks
            compound_task = self.engine.find_next_solvable_compound_task(self.engine.task_tree)
            if compound_task:
                self._solve_compound_task(compound_task)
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
        ctx = self.engine.get_equation_context(task)
        question_for_model = task.description if not ctx else f"{task.description}\n\nApply this to: {ctx}"

        # Create worker for solving atomic task
        worker = LLMWorker("solve_atomic", question_for_model, self.model_combo.currentText(), self.api_key)
        worker.finished.connect(lambda task_type, q, resp, w=worker: self._on_atomic_solve_finished_and_cleanup(task, resp, w))
        worker.error.connect(lambda task_type, q, err, w=worker: self._on_atomic_solve_error_and_cleanup(task, err, w))

        self.workers.append(worker)
        worker.start()

    def _on_atomic_solve_finished_and_cleanup(self, task: TaskNode, response: str, worker: LLMWorker):
        self._on_atomic_solve_finished(task, response)
        self._remove_worker(worker)

    def _on_atomic_solve_error_and_cleanup(self, task: TaskNode, error: str, worker: LLMWorker):
        self._on_atomic_solve_error(task, error)
        self._remove_worker(worker)

    def _on_atomic_solve_finished(self, task: TaskNode, response: str):
        """Handle completed atomic task solving."""
        try:
            data = self.engine.parse_llm_response(response)
            answer = self.engine.extract_answer(data, response)
            task.answer = str(answer)
            self._update_tree_item(task, "Atomic", "Solved")
            self._log_debug(f"✅ LLM solved atomic: '{task.description}' = {answer}")
        except Exception as e:
            self._on_atomic_solve_error(task, str(e))
            return

        # Refresh graph window live
        try:
            if self.graph_window and self.graph_window.isVisible():
                self.graph_window.update_root(self.engine.task_tree)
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
                self.graph_window.update_root(self.engine.task_tree)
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
            data = self.engine.parse_llm_response(response)
            answer = self.engine.extract_answer(data, response)

            # Store only the pure answer (no explanation) and mark status as solved
            task.answer = str(answer)
            self._update_tree_item(task, f"Compound ({len(task.subtasks)} steps)", "Solved")
            self._log_debug(f"✅ LLM solved compound: '{task.description}' = {answer}")

            # Clean up worker
            worker = next((w for w in self.workers if hasattr(w, 'question') and w.question == task.description), None)
            self._remove_worker(worker)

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
        self._remove_worker(worker)

        # Continue solving after a short delay
        QTimer.singleShot(500, self._solve_next_atomic_task)

    def _finish_solving(self):
        """Finish the solving process"""
        self.solve_btn.setText("🧮 Solve Tree")
        self.solve_btn.setEnabled(True)

        if self.engine.task_tree and self.engine.task_tree.is_solved():
            self._log_debug("🎉 Tree solving complete!")
            self._log_debug(f" {self.engine.task_tree.answer}")
            QMessageBox.information(self, "Solution Complete",
                                  f"Problem solved!\n\nFinal Answer:\n{self.engine.task_tree.answer}")
        else:
            self._log_debug("⚠️ Tree solving incomplete")

        self._update_statistics()
        # Render solved tree and final answer
        if self.engine.task_tree:
            tree_lines = self.engine.render_tree(self.engine.task_tree)
            tree_lines.append(f"\nFinal Answer: {self.engine.task_tree.answer or ''}")
            self.solved_tree_text.setPlainText("\n".join(tree_lines))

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
            elif "Error" in status_text:
                item.setBackground(3, QColor(255, 200, 200)) # Light red
            elif node.is_atomic:
                item.setBackground(1, QColor(255, 255, 200))  # Light yellow

    def _update_statistics(self):
        """Update tree statistics display"""
        if not self.engine.task_tree:
            return

        stats = self.engine.collect_tree_stats(self.engine.task_tree)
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
        if self.engine.task_tree:
            lines = self.engine.render_tree(self.engine.task_tree)
            lines.append("")
            lines.append(f"Final Answer: {self.engine.task_tree.answer or ''}")
            self.solved_tree_text.setPlainText("\n".join(lines))

        # Update graph window (if open)
        if self.graph_window and self.graph_window.isVisible():
            self.graph_window.update_root(self.engine.task_tree)

    def on_tree_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        """Handle double-click on tree item to manually trigger solving."""
        # Find corresponding node
        node_id_to_find = None
        for node_id, tree_item in self.tree_items.items():
            if tree_item == item:
                node_id_to_find = node_id
                break
        
        if node_id_to_find and self.engine.task_tree:
            node = self.engine.find_node_by_id(self.engine.task_tree, node_id_to_find)
            if node and node.is_atomic and not node.is_solved():
                self._log_debug(f"Manually triggering solve for atomic task: {node.description}")
                self._solve_atomic_task(node)

    def open_graph_view(self):
        """Open (or refresh) the tree graph viewer"""
        if not self.engine.task_tree:
            QMessageBox.information(self, "No Tree", "Please decompose a problem first.")
            return
        if not self.graph_window or not self.graph_window.isVisible():
            self.graph_window = TreeGraphWindow(self.engine.task_tree, self)
            self.graph_window.show()
        else:
            self.graph_window.update_root(self.engine.task_tree)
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
        except Exception as e:
            # Ensure logging never crashes the app
            print(f"Logging failed: {e}")
            try:
                logger.error(f"GUI logging failed: {e}")
                logger.info(message)
            except Exception:
                pass
                
    def _remove_worker(self, worker: Optional[QThread]):
        """Safely remove a worker from the active list."""
        if worker and worker in self.workers:
            try:
                self.workers.remove(worker)
            except ValueError:
                # Can happen in rare race conditions, it's fine.
                pass

# Main execution block
if __name__ == "__main__":
    try:
        print("Starting Math Agent GUI...")
        logger.info("Starting Math Agent GUI")
    except Exception as e:
        print(f"Initial logging failed: {e}")

    app = QApplication(sys.argv)

    # Set application style
    try:
        app.setStyle("Fusion")
    except Exception:
        pass

    window = DecomposerApp()
    window.show()
    
    # Ensure the window is brought to front on some platforms
    try:
        window.raise_()
        window.activateWindow()
    except Exception:
        pass

    try:
        sys.exit(app.exec())
    except SystemExit:
        logger.info("Application exited.")