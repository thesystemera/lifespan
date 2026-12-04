import os
import sqlite3
import sys
from datetime import datetime

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

import numpy as np
import sounddevice as sd
import soundfile as sf
from annoy import AnnoyIndex
from google.genai import types
from google.genai.errors import APIError
from mutagen import MutagenError
from mutagen.flac import FLAC
from PyQt5.QtCore import QStringListModel, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QAction,
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sentence_transformers import SentenceTransformer

from core.config import get_settings
from services.llm_service import LLMTask, gemini_generate_response_sync
from services import logger

settings = get_settings()

def resolve_backend_path(path):
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(BACKEND_DIR, path))

AUDIO_ROOT = resolve_backend_path(os.path.join(settings.VOICE_DATA_DIR, "audio"))
VECTOR_ROOT = resolve_backend_path(os.path.join(settings.VOICE_DATA_DIR, "vector"))
VECTOR_DOMAINS = set(settings.VOICE_DOMAINS)
EDITOR_DOMAINS = list(settings.VOICE_AUDIO_SUBDIRS)
DATA_ROLE_PATH = Qt.UserRole
DATA_ROLE_DOMAIN = Qt.UserRole + 1
COLUMN_LABELS = ["File", "Domain", "TITLE", "DESCRIPTION", "EMOJI", "Modified"]

def clean_tag(value):
    return " ".join(str(value or "").split())

def first_tag(audio, key):
    return clean_tag(audio.get(key, [""])[0])

def infer_domain(file_path):
    parent = os.path.basename(os.path.dirname(file_path))
    if parent in EDITOR_DOMAINS:
        return parent
    return ""

def read_flac_tags(file_path):
    audio = FLAC(file_path)
    title = first_tag(audio, "TITLE")
    description = first_tag(audio, "DESCRIPTION")
    emoji = first_tag(audio, "EMOJI")
    genre = first_tag(audio, "GENRE")
    domain = genre if genre in EDITOR_DOMAINS else infer_domain(file_path)
    if not domain and EDITOR_DOMAINS:
        domain = EDITOR_DOMAINS[0]
    return title, description, emoji, domain

def write_flac_tags(file_path, title, description, emoji, domain):
    audio = FLAC(file_path)
    audio["TITLE"] = clean_tag(title)
    audio["DESCRIPTION"] = clean_tag(description)
    if domain:
        audio["GENRE"] = clean_tag(domain)
    elif "GENRE" in audio:
        del audio["GENRE"]
    if emoji:
        audio["EMOJI"] = clean_tag(emoji)
    elif "EMOJI" in audio:
        del audio["EMOJI"]
    audio.save()

def vector_db_path(domain):
    return os.path.join(VECTOR_ROOT, f"{domain}_embeddings.db")

def vector_index_path(domain):
    return os.path.join(VECTOR_ROOT, f"{domain}_embeddings_index.ann")

def vector_table_name(domain):
    return f"{domain}_embeddings"

def rebuild_vector_index(domain):
    try:
        if domain not in VECTOR_DOMAINS:
            return
        db_path = vector_db_path(domain)
        if not os.path.exists(db_path):
            return
        table_name = vector_table_name(domain)
        conn = sqlite3.connect(db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(f"SELECT rowid, embedding FROM {table_name}")
            rows = cursor.fetchall()
        finally:
            conn.close()

        index = AnnoyIndex(settings.VOICE_EMBED_DIM, "angular")
        for rowid, embedding_bytes in rows:
            row_embedding = np.frombuffer(embedding_bytes, dtype=np.float32)
            index.add_item(rowid - 1, row_embedding)
        if rows:
            index.build(10)
            index.save(vector_index_path(domain))
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        logger.warning("metadata editor index rebuild failed for %s: %s", domain, exc)

def remove_vector_record(filename, domain):
    try:
        if domain not in VECTOR_DOMAINS:
            return
        db_path = vector_db_path(domain)
        if not os.path.exists(db_path):
            return
        table_name = vector_table_name(domain)
        conn = sqlite3.connect(db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(f"DELETE FROM {table_name} WHERE filename = ?", (filename,))
            conn.commit()
        finally:
            conn.close()
        rebuild_vector_index(domain)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        logger.warning("metadata editor vector cleanup failed for %s/%s: %s", domain, filename, exc)

def remove_vector_records(entries):
    grouped = {}
    for filename, domain in entries:
        if domain in VECTOR_DOMAINS:
            grouped.setdefault(domain, set()).add(filename)

    for domain, filenames in grouped.items():
        try:
            db_path = vector_db_path(domain)
            if not os.path.exists(db_path):
                continue
            table_name = vector_table_name(domain)
            conn = sqlite3.connect(db_path)
            try:
                cursor = conn.cursor()
                cursor.executemany(
                    f"DELETE FROM {table_name} WHERE filename = ?",
                    [(filename,) for filename in filenames],
                )
                conn.commit()
            finally:
                conn.close()
            rebuild_vector_index(domain)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            logger.warning("metadata editor bulk vector cleanup failed for %s: %s", domain, exc)

_embed_model = None

def get_embed_model():
    global _embed_model
    if _embed_model is None:
        _embed_model = SentenceTransformer(settings.VOICE_EMBED_MODEL)
    return _embed_model

def target_path_for_domain(file_path, domain):
    if domain not in EDITOR_DOMAINS:
        return file_path
    return os.path.join(AUDIO_ROOT, domain, os.path.basename(file_path))

class VectorSyncThread(QThread):
    finished_sync = pyqtSignal(str)
    failed_sync = pyqtSignal(str)

    def __init__(self, file_path, title, description, emoji, domain):
        super().__init__()
        self.file_path = file_path
        self.title = clean_tag(title)
        self.description = clean_tag(description) or self.title
        self.emoji = clean_tag(emoji)
        self.domain = clean_tag(domain)

    def run(self):
        try:
            if self.domain not in VECTOR_DOMAINS:
                self.finished_sync.emit(f"Saved tags. No vector sync for domain '{self.domain}'.")
                return
            if not self.title:
                self.failed_sync.emit("Saved tags, but vector sync needs a TITLE.")
                return

            os.makedirs(VECTOR_ROOT, exist_ok=True)
            embedding = get_embed_model().encode(
                self.title,
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
            ).astype(np.float32)

            db_path = vector_db_path(self.domain)
            table_name = vector_table_name(self.domain)
            conn = sqlite3.connect(db_path)
            try:
                cursor = conn.cursor()
                cursor.execute(
                    f"CREATE TABLE IF NOT EXISTS {table_name} (filename TEXT PRIMARY KEY, title TEXT, description TEXT, embedding BLOB)"
                )
                if self.domain == "paralanguage":
                    try:
                        cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN emoji TEXT")
                    except sqlite3.OperationalError:
                        pass
                    cursor.execute(
                        f"INSERT OR REPLACE INTO {table_name} (filename, title, description, emoji, embedding) VALUES (?, ?, ?, ?, ?)",
                        (os.path.basename(self.file_path), self.title, self.description, self.emoji, embedding.tobytes()),
                    )
                else:
                    cursor.execute(
                        f"INSERT OR REPLACE INTO {table_name} (filename, title, description, embedding) VALUES (?, ?, ?, ?)",
                        (os.path.basename(self.file_path), self.title, self.description, embedding.tobytes()),
                    )
                conn.commit()
            finally:
                conn.close()

            rebuild_vector_index(self.domain)

            self.finished_sync.emit(f"Saved tags and synced vector cache for {self.domain}.")
        except (OSError, sqlite3.Error, MutagenError, ValueError, RuntimeError) as exc:
            self.failed_sync.emit(f"Saved tags, but vector sync failed: {exc}")

class AudioPlaybackThread(QThread):
    failed = pyqtSignal(str)
    finished_playback = pyqtSignal(str)

    def __init__(self, file_path):
        super().__init__()
        self.file_path = file_path

    def run(self):
        try:
            audio, sample_rate = sf.read(self.file_path, dtype="float32", always_2d=True)
            if audio.shape[1] > 2:
                audio = audio[:, :2]
            sd.stop()
            sd.play(audio, sample_rate, blocking=True)
            self.finished_playback.emit(os.path.basename(self.file_path))
        except (OSError, RuntimeError, ValueError) as exc:
            self.failed.emit(f"Audio playback failed: {exc}")

    @staticmethod
    def stop():
        sd.stop()

class SuggestionThread(QThread):
    suggestions_ready = pyqtSignal(list)

    def __init__(self, prefix, domain):
        super().__init__()
        self.prefix = clean_tag(prefix).lower()
        self.domain = clean_tag(domain)

    def run(self):
        try:
            if len(self.prefix) < 2 or not settings.GEMINI_API_KEY:
                self.suggestions_ready.emit([])
                return

            prompt = (
                "Suggest concise voice cache TITLE metadata entries for a FLAC cache item. "
                "Return lowercase comma-separated suggestions only. "
                f"Domain: {self.domain}. Prefix: {self.prefix}."
            )
            response = gemini_generate_response_sync(
                model=settings.VOICE_METADATA_EDITOR_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=settings.LLM_TEMPERATURE_META,
                    max_output_tokens=settings.VOICE_METADATA_EDITOR_MAX_SUGGESTIONS * 12,
                ),
                task=LLMTask.META_EDITOR.value,
            )
            text = response.text.strip() if response.text else ""
            suggestions = []
            seen = set()
            for raw in text.split(","):
                item = clean_tag(raw).lower()
                if item and item not in seen:
                    seen.add(item)
                    suggestions.append(item)
            self.suggestions_ready.emit(suggestions[: settings.VOICE_METADATA_EDITOR_MAX_SUGGESTIONS])
        except (APIError, ValueError, RuntimeError, OSError) as exc:
            logger.warning("metadata editor suggestion failed: %s", exc)
            self.suggestions_ready.emit([])

class MetadataEditor(QMainWindow):
    def __init__(self):
        super().__init__()
        self.current_directory = AUDIO_ROOT
        self.current_item = None
        self.dirty = False
        self.loading_fields = False
        self.vector_thread = None
        self.suggestion_thread = None
        self.playback_thread = None
        self.local_titles = set()

        self.setWindowTitle("Lifespan Voice Metadata Editor")
        self.resize(1280, 760)
        self.apply_style()
        self.build_actions()
        self.build_ui()
        self.load_directory(AUDIO_ROOT)

    def apply_style(self):
        self.setStyleSheet("""
            QWidget {
                background-color: #181a1f;
                color: #e8eaed;
                font-size: 14px;
            }
            QTreeWidget, QLineEdit, QPlainTextEdit, QComboBox {
                background-color: #101217;
                border: 1px solid #303640;
                border-radius: 4px;
                padding: 6px;
                selection-background-color: #3a516f;
            }
            QTreeWidget::item {
                min-height: 28px;
            }
            QTreeWidget::item:selected {
                background-color: #33445c;
            }
            QPushButton {
                background-color: #2d3542;
                border: 1px solid #465162;
                border-radius: 4px;
                padding: 7px 12px;
            }
            QPushButton:hover {
                background-color: #394456;
            }
            QPushButton:pressed {
                background-color: #4a5870;
            }
            QLabel#statusLabel {
                color: #aeb7c2;
            }
        """)

    def build_actions(self):
        save_action = QAction("Save", self)
        save_action.setShortcut(QKeySequence.Save)
        save_action.triggered.connect(self.save_current)
        self.addAction(save_action)

        refresh_action = QAction("Refresh", self)
        refresh_action.setShortcut("F5")
        refresh_action.triggered.connect(self.refresh_current_directory)
        self.addAction(refresh_action)

    def build_ui(self):
        root = QWidget()
        layout = QVBoxLayout(root)

        toolbar = QHBoxLayout()
        open_button = QPushButton("Open Directory")
        open_button.clicked.connect(self.open_directory)
        refresh_button = QPushButton("Refresh")
        refresh_button.clicked.connect(self.refresh_current_directory)
        save_button = QPushButton("Save")
        save_button.clicked.connect(self.save_current)
        play_button = QPushButton("Play")
        play_button.clicked.connect(self.play_current)
        stop_button = QPushButton("Stop")
        stop_button.clicked.connect(self.stop_playback)
        fit_columns_button = QPushButton("Fit columns")
        fit_columns_button.clicked.connect(self.fit_columns)
        delete_button = QPushButton("Delete selected")
        delete_button.clicked.connect(self.delete_selected)

        self.autoplay_checkbox = QCheckBox("Autoplay")
        self.autoplay_checkbox.setChecked(True)
        self.vector_sync_checkbox = QCheckBox("Sync vectors on save")
        self.vector_sync_checkbox.setChecked(settings.VOICE_METADATA_EDITOR_SYNC_VECTOR_ON_SAVE)
        self.ai_suggestions_checkbox = QCheckBox("AI suggestions")
        self.ai_suggestions_checkbox.setChecked(
            settings.VOICE_METADATA_EDITOR_AI_SUGGESTIONS and bool(settings.GEMINI_API_KEY)
        )
        self.ai_suggestions_checkbox.setEnabled(bool(settings.GEMINI_API_KEY))
        if not settings.GEMINI_API_KEY:
            self.ai_suggestions_checkbox.setToolTip("Set GEMINI_API_KEY to enable Flash Lite title suggestions.")

        toolbar.addWidget(open_button)
        toolbar.addWidget(refresh_button)
        toolbar.addWidget(save_button)
        toolbar.addWidget(play_button)
        toolbar.addWidget(stop_button)
        toolbar.addWidget(fit_columns_button)
        toolbar.addWidget(delete_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self.autoplay_checkbox)
        toolbar.addWidget(self.vector_sync_checkbox)
        toolbar.addWidget(self.ai_suggestions_checkbox)
        layout.addLayout(toolbar)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by filename, title, description, emoji, or domain")
        self.filter_edit.textChanged.connect(self.apply_filter)
        layout.addWidget(self.filter_edit)

        sort_toolbar = QHBoxLayout()
        sort_toolbar.addWidget(QLabel("Sort by"))
        self.sort_column_combo = QComboBox()
        self.sort_column_combo.addItems(COLUMN_LABELS)
        self.sort_column_combo.setCurrentIndex(2)
        self.sort_column_combo.currentIndexChanged.connect(self.apply_sort_from_controls)
        self.sort_direction_combo = QComboBox()
        self.sort_direction_combo.addItems(["Ascending", "Descending"])
        self.sort_direction_combo.currentIndexChanged.connect(self.apply_sort_from_controls)
        self.selection_label = QLabel("0 selected")
        self.selection_label.setObjectName("statusLabel")
        sort_toolbar.addWidget(self.sort_column_combo)
        sort_toolbar.addWidget(self.sort_direction_combo)
        sort_toolbar.addStretch(1)
        sort_toolbar.addWidget(self.selection_label)
        layout.addLayout(sort_toolbar)

        splitter = QSplitter(Qt.Horizontal)
        self.file_tree = QTreeWidget()
        self.file_tree.setHeaderLabels(COLUMN_LABELS)
        self.file_tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.file_tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.file_tree.setSortingEnabled(True)
        self.file_tree.currentItemChanged.connect(self.on_current_item_changed)
        self.file_tree.itemSelectionChanged.connect(self.update_selection_label)
        self.configure_file_tree_columns()
        self.file_tree.header().sectionClicked.connect(self.on_header_sort_requested)
        delete_action = QAction("Delete Selected", self.file_tree)
        delete_action.setShortcut("Delete")
        delete_action.setShortcutContext(Qt.WidgetShortcut)
        delete_action.triggered.connect(self.delete_selected)
        self.file_tree.addAction(delete_action)
        select_all_action = QAction("Select All", self.file_tree)
        select_all_action.setShortcut(QKeySequence.SelectAll)
        select_all_action.setShortcutContext(Qt.WidgetShortcut)
        select_all_action.triggered.connect(self.select_all_visible)
        self.file_tree.addAction(select_all_action)
        splitter.addWidget(self.file_tree)

        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        form = QFormLayout()

        self.title_edit = QLineEdit()
        self.title_edit.textEdited.connect(self.on_field_edited)
        self.title_edit.textEdited.connect(self.schedule_suggestions)
        self.title_completer = QCompleter(self)
        self.title_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.title_completer.setCompletionMode(QCompleter.PopupCompletion)
        self.title_edit.setCompleter(self.title_completer)

        self.description_edit = QPlainTextEdit()
        self.description_edit.setMaximumHeight(180)
        self.description_edit.textChanged.connect(self.on_field_edited)

        self.emoji_edit = QLineEdit()
        self.emoji_edit.textEdited.connect(self.on_field_edited)

        self.domain_combo = QComboBox()
        self.domain_combo.addItems(EDITOR_DOMAINS)
        self.domain_combo.currentTextChanged.connect(self.on_field_edited)

        form.addRow("TITLE", self.title_edit)
        form.addRow("DESCRIPTION", self.description_edit)
        form.addRow("EMOJI", self.emoji_edit)
        form.addRow("Domain", self.domain_combo)
        editor_layout.addLayout(form)

        self.file_label = QLabel("No file selected")
        self.file_label.setWordWrap(True)
        editor_layout.addWidget(self.file_label)
        editor_layout.addStretch(1)

        splitter.addWidget(editor)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        self.status_label = QLabel("")
        self.status_label.setObjectName("statusLabel")
        layout.addWidget(self.status_label)

        self.suggestion_timer = QTimer(self)
        self.suggestion_timer.setSingleShot(True)
        self.suggestion_timer.timeout.connect(self.start_suggestion_thread)

        self.setCentralWidget(root)

    def configure_file_tree_columns(self):
        header = self.file_tree.header()
        header.setSectionsMovable(True)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSortIndicatorShown(True)
        self.file_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.file_tree.setColumnWidth(0, 260)
        self.file_tree.setColumnWidth(1, 120)
        self.file_tree.setColumnWidth(2, 320)
        self.file_tree.setColumnWidth(3, 520)
        self.file_tree.setColumnWidth(4, 90)
        self.file_tree.setColumnWidth(5, 170)

    def fit_columns(self):
        for column in range(self.file_tree.columnCount()):
            self.file_tree.resizeColumnToContents(column)
        self.file_tree.setColumnWidth(2, max(self.file_tree.columnWidth(2), 260))
        self.file_tree.setColumnWidth(3, max(self.file_tree.columnWidth(3), 420))

    def apply_sort_from_controls(self):
        column = self.sort_column_combo.currentIndex()
        order = Qt.DescendingOrder if self.sort_direction_combo.currentIndex() else Qt.AscendingOrder
        self.file_tree.sortItems(column, order)
        self.file_tree.header().setSortIndicator(column, order)

    def on_header_sort_requested(self, column):
        header = self.file_tree.header()
        order = header.sortIndicatorOrder()
        self.sort_column_combo.blockSignals(True)
        self.sort_direction_combo.blockSignals(True)
        self.sort_column_combo.setCurrentIndex(column)
        self.sort_direction_combo.setCurrentIndex(1 if order == Qt.DescendingOrder else 0)
        self.sort_column_combo.blockSignals(False)
        self.sort_direction_combo.blockSignals(False)
        self.file_tree.sortItems(column, order)

    def update_selection_label(self):
        count = len(self.file_tree.selectedItems())
        self.selection_label.setText(f"{count} selected")

    def select_all_visible(self):
        self.file_tree.clearSelection()
        for index in range(self.file_tree.topLevelItemCount()):
            item = self.file_tree.topLevelItem(index)
            if not item.isHidden():
                item.setSelected(True)

    def set_status(self, message):
        self.status_label.setText(message)
        logger.info("metadata editor: %s", message)

    def open_directory(self):
        directory = QFileDialog.getExistingDirectory(self, "Open Voice Cache Directory", self.current_directory)
        if directory:
            self.load_directory(directory)

    def refresh_current_directory(self):
        if self.confirm_pending_change():
            self.load_directory(self.current_directory)

    def confirm_pending_change(self):
        if not self.dirty:
            return True
        result = QMessageBox.question(
            self,
            "Unsaved metadata",
            "Save changes to the selected FLAC?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if result == QMessageBox.Save:
            return self.save_current()
        if result == QMessageBox.Discard:
            self.dirty = False
            return True
        return False

    def discover_files(self, directory):
        files = []
        if not os.path.isdir(directory):
            return files

        base_name = os.path.basename(directory)
        if base_name in EDITOR_DOMAINS:
            for filename in sorted(os.listdir(directory)):
                if filename.lower().endswith(".flac"):
                    files.append(os.path.join(directory, filename))
            return files

        for domain in EDITOR_DOMAINS:
            domain_dir = os.path.join(directory, domain)
            if not os.path.isdir(domain_dir):
                continue
            for filename in sorted(os.listdir(domain_dir)):
                if filename.lower().endswith(".flac"):
                    files.append(os.path.join(domain_dir, filename))

        if files:
            return files

        for filename in sorted(os.listdir(directory)):
            if filename.lower().endswith(".flac"):
                files.append(os.path.join(directory, filename))
        return files

    def load_directory(self, directory):
        self.stop_playback()
        self.file_tree.clear()
        self.local_titles.clear()
        self.current_directory = directory
        loaded = 0
        skipped = 0

        for file_path in self.discover_files(directory):
            try:
                title, description, emoji, domain = read_flac_tags(file_path)
                modified = datetime.fromtimestamp(os.path.getmtime(file_path)).strftime("%Y-%m-%d %H:%M:%S")
                item = QTreeWidgetItem([os.path.basename(file_path), domain, title, description, emoji, modified])
                item.setData(0, DATA_ROLE_PATH, file_path)
                item.setData(0, DATA_ROLE_DOMAIN, domain)
                self.file_tree.addTopLevelItem(item)
                if title:
                    self.local_titles.add(title.lower())
                loaded += 1
            except (MutagenError, OSError, ValueError, RuntimeError) as exc:
                skipped += 1
                logger.warning("metadata editor skipped %s: %s", file_path, exc)

        self.update_title_completer([])
        self.dirty = False
        self.clear_fields()
        self.configure_file_tree_columns()
        self.apply_filter(self.filter_edit.text())
        self.apply_sort_from_controls()
        self.update_selection_label()
        self.set_status(f"Loaded {loaded} FLAC file(s) from {directory}. Skipped {skipped}.")

    def clear_fields(self):
        self.loading_fields = True
        self.title_edit.clear()
        self.description_edit.clear()
        self.emoji_edit.clear()
        self.file_label.setText("No file selected")
        self.loading_fields = False

    def on_current_item_changed(self, current, previous):
        if previous and self.dirty:
            result = QMessageBox.question(
                self,
                "Unsaved metadata",
                "Save changes before switching files?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if result == QMessageBox.Cancel:
                self.file_tree.blockSignals(True)
                self.file_tree.setCurrentItem(previous)
                self.file_tree.blockSignals(False)
                return
            if result == QMessageBox.Save and not self.save_item(previous):
                self.file_tree.blockSignals(True)
                self.file_tree.setCurrentItem(previous)
                self.file_tree.blockSignals(False)
                return
            self.dirty = False

        self.current_item = current
        if current is None:
            self.clear_fields()
            return
        self.load_item_into_fields(current)
        if self.autoplay_checkbox.isChecked():
            self.play_current()

    def load_item_into_fields(self, item):
        self.loading_fields = True
        self.title_edit.setText(item.text(2))
        self.description_edit.setPlainText(item.text(3))
        self.emoji_edit.setText(item.text(4))
        domain = item.text(1)
        index = self.domain_combo.findText(domain)
        if index >= 0:
            self.domain_combo.setCurrentIndex(index)
        elif self.domain_combo.count():
            self.domain_combo.setCurrentIndex(0)
        file_path = item.data(0, DATA_ROLE_PATH)
        self.file_label.setText(file_path)
        self.loading_fields = False
        self.dirty = False
        self.schedule_suggestions(self.title_edit.text())

    def on_field_edited(self, *args):
        if not self.loading_fields and self.current_item is not None:
            self.dirty = True

    def schedule_suggestions(self, text):
        if self.loading_fields:
            return
        local = self.local_suggestions(text)
        self.update_title_completer(local)
        if self.ai_suggestions_checkbox.isChecked():
            self.suggestion_timer.start(settings.VOICE_METADATA_EDITOR_SUGGESTION_DELAY_MS)

    def local_suggestions(self, prefix):
        prefix = clean_tag(prefix).lower()
        if not prefix:
            return sorted(self.local_titles)[: settings.VOICE_METADATA_EDITOR_MAX_SUGGESTIONS]
        return [
            title
            for title in sorted(self.local_titles)
            if title.startswith(prefix)
        ][: settings.VOICE_METADATA_EDITOR_MAX_SUGGESTIONS]

    def update_title_completer(self, suggestions):
        model = self.title_completer.model()
        if model is None:
            model = QStringListModel(self.title_completer)
            self.title_completer.setModel(model)
        model.setStringList(suggestions)

    def start_suggestion_thread(self):
        if not self.current_item or not self.ai_suggestions_checkbox.isChecked():
            return
        self.suggestion_thread = SuggestionThread(self.title_edit.text(), self.domain_combo.currentText())
        self.suggestion_thread.suggestions_ready.connect(self.on_suggestions_ready)
        self.suggestion_thread.start()

    def on_suggestions_ready(self, ai_suggestions):
        suggestions = []
        seen = set()
        for item in self.local_suggestions(self.title_edit.text()) + ai_suggestions:
            key = item.lower()
            if key and key not in seen:
                seen.add(key)
                suggestions.append(item)
        self.update_title_completer(suggestions[: settings.VOICE_METADATA_EDITOR_MAX_SUGGESTIONS])
        if suggestions and self.title_edit.hasFocus():
            self.title_completer.complete()

    def apply_filter(self, text):
        needle = text.lower().strip()
        for index in range(self.file_tree.topLevelItemCount()):
            item = self.file_tree.topLevelItem(index)
            haystack = " ".join(item.text(col) for col in range(len(COLUMN_LABELS))).lower()
            item.setHidden(bool(needle and needle not in haystack))
        self.update_selection_label()

    def play_current(self):
        item = self.file_tree.currentItem()
        if not item:
            return
        file_path = item.data(0, DATA_ROLE_PATH)
        if not file_path or not os.path.exists(file_path):
            self.set_status("Selected file no longer exists.")
            return
        self.stop_playback()
        if self.playback_thread and self.playback_thread.isRunning():
            self.set_status("Previous audio is still stopping.")
            return
        self.playback_thread = AudioPlaybackThread(file_path)
        self.playback_thread.failed.connect(self.set_status)
        self.playback_thread.finished_playback.connect(lambda filename: self.set_status(f"Finished {filename}"))
        self.playback_thread.finished.connect(self.on_playback_thread_finished)
        self.playback_thread.start()
        self.set_status(f"Playing {os.path.basename(file_path)}")

    def stop_playback(self):
        thread = self.playback_thread
        AudioPlaybackThread.stop()
        if thread and thread.isRunning():
            thread.wait(2000)
        if thread and not thread.isRunning():
            self.playback_thread = None

    def on_playback_thread_finished(self):
        self.playback_thread = None

    def save_current(self):
        item = self.file_tree.currentItem()
        if not item:
            self.set_status("No file selected.")
            return False
        return self.save_item(item)

    def save_item(self, item):
        file_path = item.data(0, DATA_ROLE_PATH)
        previous_file_path = file_path
        previous_domain = clean_tag(item.data(0, DATA_ROLE_DOMAIN)) or infer_domain(file_path)
        title = clean_tag(self.title_edit.text())
        description = clean_tag(self.description_edit.toPlainText())
        emoji = clean_tag(self.emoji_edit.text())
        domain = clean_tag(self.domain_combo.currentText())

        if not title:
            QMessageBox.warning(self, "TITLE required", "TITLE is required for voice cache lookup.")
            return False
        if not description:
            QMessageBox.warning(self, "DESCRIPTION required", "DESCRIPTION is required for voice cache metadata.")
            return False

        try:
            self.stop_playback()
            target_path = target_path_for_domain(file_path, domain)
            if os.path.normcase(os.path.abspath(target_path)) != os.path.normcase(os.path.abspath(file_path)):
                if os.path.exists(target_path):
                    raise FileExistsError(f"Target file already exists: {target_path}")
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                os.replace(file_path, target_path)
                file_path = target_path
            write_flac_tags(file_path, title, description, emoji, domain)
            modified = datetime.fromtimestamp(os.path.getmtime(file_path)).strftime("%Y-%m-%d %H:%M:%S")
            item.setText(0, os.path.basename(file_path))
            item.setText(1, domain)
            item.setText(2, title)
            item.setText(3, description)
            item.setText(4, emoji)
            item.setText(5, modified)
            item.setData(0, DATA_ROLE_PATH, file_path)
            item.setData(0, DATA_ROLE_DOMAIN, domain)
            self.file_label.setText(file_path)
            self.local_titles.add(title.lower())
            self.dirty = False
            self.update_title_completer(self.local_suggestions(title))
            if self.vector_sync_checkbox.isChecked():
                if previous_domain != domain or os.path.basename(previous_file_path) != os.path.basename(file_path):
                    remove_vector_record(os.path.basename(previous_file_path), previous_domain)
                self.start_vector_sync(file_path, title, description, emoji, domain)
            else:
                self.set_status(f"Saved tags for {os.path.basename(file_path)}.")
            return True
        except (MutagenError, OSError, ValueError, RuntimeError) as exc:
            QMessageBox.critical(self, "Save failed", str(exc))
            self.set_status(f"Save failed: {exc}")
            return False

    def start_vector_sync(self, file_path, title, description, emoji, domain):
        if self.vector_thread and self.vector_thread.isRunning():
            self.set_status("Saved tags. Vector sync already running; save again after it finishes.")
            return
        self.set_status("Saved tags. Syncing vector cache...")
        self.vector_thread = VectorSyncThread(file_path, title, description, emoji, domain)
        self.vector_thread.finished_sync.connect(self.set_status)
        self.vector_thread.failed_sync.connect(self.set_status)
        self.vector_thread.start()

    def delete_selected(self):
        selected = self.file_tree.selectedItems()
        if not selected:
            self.set_status("No files selected.")
            return

        if self.dirty and self.current_item in selected:
            result = QMessageBox.question(
                self,
                "Delete unsaved item?",
                "The current file has unsaved metadata. Delete it anyway?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if result != QMessageBox.Yes:
                return

        result = QMessageBox.question(
            self,
            "Delete selected FLAC files",
            f"Permanently delete {len(selected)} selected FLAC file(s) and their vector cache rows?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if result != QMessageBox.Yes:
            return

        self.stop_playback()
        deleted = 0
        failed = 0
        vector_entries = []
        current_deleted = self.current_item in selected

        for item in selected:
            file_path = item.data(0, DATA_ROLE_PATH)
            domain = clean_tag(item.data(0, DATA_ROLE_DOMAIN)) or infer_domain(file_path)
            filename = os.path.basename(file_path)
            try:
                if os.path.exists(file_path):
                    os.remove(file_path)
                vector_entries.append((filename, domain))
                root = self.file_tree.invisibleRootItem()
                root.removeChild(item)
                deleted += 1
            except OSError as exc:
                failed += 1
                logger.warning("metadata editor delete failed for %s: %s", file_path, exc)

        remove_vector_records(vector_entries)
        if current_deleted:
            self.current_item = None
            self.dirty = False
            self.clear_fields()
        self.update_selection_label()
        self.set_status(f"Deleted {deleted} FLAC file(s). Failed {failed}.")

    def closeEvent(self, event):
        if self.confirm_pending_change():
            self.stop_playback()
            event.accept()
        else:
            event.ignore()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    font = app.font()
    font.setPointSize(12)
    app.setFont(font)
    window = MetadataEditor()
    window.show()
    sys.exit(app.exec_())
