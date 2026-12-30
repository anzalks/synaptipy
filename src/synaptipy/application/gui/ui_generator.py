# src/synaptipy/application/gui/ui_generator.py
# -*- coding: utf-8 -*-
"""
Helper module to generate UI widgets from metadata parameters.
"""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

log = logging.getLogger(__name__)


class FileBrowseWidget(QtWidgets.QWidget):
    """A QLineEdit paired with a Browse button for filepath or directory parameters."""

    textChanged = QtCore.Signal(str)

    def __init__(self, mode: str = "file", parent=None):
        """
        Initialize the widget.

        Args:
            mode: ``"file"`` opens a file-picker dialog;
                  ``"dir"`` opens a directory-picker dialog.
        """
        super().__init__(parent)
        self._mode = mode
        hbox = QtWidgets.QHBoxLayout(self)
        hbox.setContentsMargins(0, 0, 0, 0)
        hbox.setSpacing(4)
        self._line_edit = QtWidgets.QLineEdit()
        self._browse_btn = QtWidgets.QPushButton("Browse...")
        self._browse_btn.setMinimumWidth(88)
        hbox.addWidget(self._line_edit)
        hbox.addWidget(self._browse_btn)
        self._line_edit.textChanged.connect(self.textChanged)
        self._browse_btn.clicked.connect(self._on_browse)

    # ------------------------------------------------------------------
    # Public interface matching QLineEdit so callers need no special casing
    # ------------------------------------------------------------------

    def text(self) -> str:
        """Return the current text from the inner QLineEdit."""
        return self._line_edit.text()

    def setText(self, value: str) -> None:
        """Set the text in the inner QLineEdit."""
        self._line_edit.setText(value)

    def setPlaceholderText(self, text: str) -> None:
        """Forward placeholder text to the inner QLineEdit."""
        self._line_edit.setPlaceholderText(text)

    def setToolTip(self, text: str) -> None:  # type: ignore[override]
        """Apply the tooltip to both the line-edit and the browse button."""
        self._line_edit.setToolTip(text)
        self._browse_btn.setToolTip(text)

    # ------------------------------------------------------------------
    # Browse slot
    # ------------------------------------------------------------------

    def _on_browse(self) -> None:
        """Open a file or directory picker and populate the line-edit."""
        current = self._line_edit.text().strip()
        start_dir = current if current else str(Path.home())
        if self._mode == "dir":
            chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Select Directory", start_dir)
        else:
            chosen, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Select File",
                start_dir,
                "Model files (*.h5 *.keras);;All files (*)",
            )
        if chosen:
            self._line_edit.setText(chosen)


class FlexibleDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    """
    A QDoubleSpinBox that allows truly free-form numeric entry.

    Standard QDoubleSpinBox rejects intermediate text states during editing
    (e.g. clearing the field, typing a lone "-", or entering more decimal
    places than `decimals`).  This subclass relaxes the validator so users
    can freely type a value and have it committed on focus-out / Enter.
    Adaptive decimal step-type is enabled so the arrow-key increment
    matches the magnitude of the current value.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStepType(QtWidgets.QAbstractSpinBox.StepType.AdaptiveDecimalStepType)

    # ------------------------------------------------------------------
    # Relax the validator so partial / intermediate text is not rejected
    # ------------------------------------------------------------------

    def validate(self, text: str, pos: int):
        """Allow empty, lone sign, or lone decimal point as intermediate states."""
        stripped = text.strip()
        if stripped in ("", "-", "+", ".", "-.", "+."):
            return (QtGui.QValidator.State.Intermediate, text, pos)
        return super().validate(text, pos)

    def fixup(self, text: str) -> str:
        """On invalid committed text keep the current value rather than snapping to minimum."""
        try:
            val = float(text)
            clamped = max(self.minimum(), min(self.maximum(), val))
            return f"{clamped:.{self.decimals()}f}"
        except (ValueError, TypeError):
            return f"{self.value():.{self.decimals()}f}"

    def minimumSizeHint(self) -> QtCore.QSize:
        hint = super().minimumSizeHint()
        return QtCore.QSize(min(hint.width(), 105), hint.height())

    def sizeHint(self) -> QtCore.QSize:
        hint = super().sizeHint()
        return QtCore.QSize(min(hint.width(), 125), hint.height())


class _CompactSpinBox(QtWidgets.QSpinBox):
    """QSpinBox whose width hint is not inflated by wide (-1e9, 1e9) validation bounds."""

    def minimumSizeHint(self) -> QtCore.QSize:
        hint = super().minimumSizeHint()
        return QtCore.QSize(min(hint.width(), 105), hint.height())

    def sizeHint(self) -> QtCore.QSize:
        hint = super().sizeHint()
        return QtCore.QSize(min(hint.width(), 125), hint.height())


class ParameterWidgetGenerator:
    """
    Generates and manages widgets for analysis parameters based on metadata.
    """

    def __init__(self, parent_layout: QtWidgets.QFormLayout):
        """
        Initialize the generator.

        Args:
            parent_layout: The QFormLayout where widgets will be added.
        """
        self.layout = parent_layout
        self.widgets: Dict[str, QtWidgets.QWidget] = {}
        self.callbacks: List[callable] = []
        self.visibility_map: Dict[str, Dict[str, Any]] = {}
        # name -> {context_value: default}, from a param's "default_by_clamp_mode"
        self.context_defaults: Dict[str, Dict[str, Any]] = {}
        # Last value this generator itself wrote for each of those params, so a
        # value that no longer matches can only have come from the user.
        self._context_written: Dict[str, Any] = {}
        # Params the user has set by hand; their context-derived default is
        # never re-applied over an explicit choice.
        self._user_edited: set = set()

    def generate_widgets(self, ui_params: List[Dict[str, Any]], callback: Optional[callable] = None):
        """
        Generate widgets for the given parameters.

        Args:
            ui_params: List of parameter definitions.
            callback: Optional function to call when a parameter changes.
        """
        self.clear_widgets()
        if callback:
            self.callbacks.append(callback)

        if not ui_params:
            self.layout.addRow(QtWidgets.QLabel("No parameters defined."))
            return

        for param in ui_params:
            self._create_widget_for_param(param)

    def clear_widgets(self):
        """Remove all generated widgets from the layout."""
        if isinstance(self.layout, QtWidgets.QFormLayout):
            while self.layout.rowCount() > 0:
                self.layout.removeRow(0)
        else:
            while self.layout.count():
                item = self.layout.takeAt(0)
                widget = item.widget()
                if widget:
                    widget.deleteLater()
        self.widgets.clear()
        self.visibility_map.clear()
        self.callbacks.clear()
        self.context_defaults.clear()
        self._context_written.clear()
        self._user_edited.clear()

    def _create_widget_for_param(self, param: Dict[str, Any]):
        """Create and add a widget for a single parameter."""
        if param.get("hidden", False):
            return

        name = param.get("name")
        label = param.get("label", name)
        param_type = param.get("type", "float")

        widget = None

        if param_type == "float":
            widget = FlexibleDoubleSpinBox()
            # Use a very wide range by default to avoid restricting the user
            param_min = param.get("min", -1e9)
            param_max = param.get("max", 1e9)
            widget.setRange(param_min, param_max)
            widget.setDecimals(param.get("decimals", 4))
            default_val = param.get("default", 0.0)
            widget.setValue(default_val)
            widget.valueChanged.connect(lambda v: self._validate_and_update(widget, v, param_min, param_max))
            widget.valueChanged.connect(self._on_param_changed)

        elif param_type == "int":
            widget = _CompactSpinBox()
            param_min = int(param.get("min", -1e9))
            param_max = int(param.get("max", 1e9))
            widget.setRange(param_min, param_max)
            default_val = int(param.get("default", 0))
            widget.setValue(default_val)
            widget.valueChanged.connect(lambda v: self._validate_and_update(widget, v, param_min, param_max))
            widget.valueChanged.connect(self._on_param_changed)

        elif param_type == "choice" or param_type == "combo":
            widget = QtWidgets.QComboBox()
            widget.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            widget.setMinimumContentsLength(8)
            widget.view().setTextElideMode(QtCore.Qt.TextElideMode.ElideNone)
            # Handle both 'choices' and 'options' keys for flexibility
            items = param.get("choices") or param.get("options") or []
            widget.addItems(items)
            default = param.get("default")
            if default:
                widget.setCurrentText(str(default))
            widget.currentTextChanged.connect(self._on_param_changed)

        elif param_type == "bool":
            widget = QtWidgets.QCheckBox()
            widget.setChecked(param.get("default", False))
            widget.stateChanged.connect(self._on_param_changed)

        elif param_type in ("string", "str", "path"):
            widget = QtWidgets.QLineEdit()
            widget.setText(str(param.get("default", "")))
            placeholder = param.get("placeholder", "")
            if placeholder:
                widget.setPlaceholderText(placeholder)
            widget.textChanged.connect(self._on_param_changed)

        elif param_type in ("filepath", "dirpath"):
            mode = "dir" if param_type == "dirpath" else "file"
            widget = FileBrowseWidget(mode=mode)
            widget.setText(str(param.get("default", "")))
            placeholder = param.get("placeholder", "")
            if placeholder:
                widget.setPlaceholderText(placeholder)
            widget.textChanged.connect(self._on_param_changed)

        else:
            log.warning(f"Unknown parameter type '{param_type}' for {name}")
            return

        import re as _re

        safe_label = _re.sub(r"(?<!&)&(?!&)", "&&", label) if isinstance(label, str) else label
        self.layout.addRow(safe_label, widget)
        self.widgets[name] = widget
        if isinstance(label, str) and isinstance(self.layout, QtWidgets.QFormLayout):
            lbl_w = self.layout.labelForField(widget)
            if isinstance(lbl_w, QtWidgets.QLabel) and len(label) > 18:
                lbl_w.setWordWrap(True)

        # Add tooltip AFTER addRow so labelForField resolves the created QLabel
        tooltip = param.get("tooltip", param.get("description", ""))
        if tooltip:
            widget.setToolTip(tooltip)
            if isinstance(label, str) and isinstance(self.layout, QtWidgets.QFormLayout):
                label_widget = self.layout.labelForField(widget)
                if label_widget:
                    label_widget.setToolTip(tooltip)

        # Record a clamp-mode-dependent default, applied by apply_context_defaults()
        # once the recording's channel units are known.
        context_default = param.get("default_by_clamp_mode")
        if isinstance(context_default, dict):
            self.context_defaults[name] = dict(context_default)
            self._context_written[name] = param.get("default")

        # Store visibility rule if present
        if "visible_when" in param:
            self.visibility_map[name] = {
                "widget": widget,
                # We might need to track the label widget too if we want to hide it
                "label": label if isinstance(label, QtWidgets.QWidget) else None,
                "rule": param["visible_when"],
            }

    @staticmethod
    def _widget_value(widget: QtWidgets.QWidget) -> Any:
        """Return a widget's current value, or None for an unsupported type."""
        if isinstance(widget, QtWidgets.QComboBox):
            return widget.currentText()
        if isinstance(widget, QtWidgets.QCheckBox):
            return widget.isChecked()
        if isinstance(widget, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
            return widget.value()
        if isinstance(widget, (QtWidgets.QLineEdit, FileBrowseWidget)):
            return widget.text()
        return None

    def apply_context_defaults(self, context: Dict[str, Any]):
        """Re-default params declaring ``default_by_clamp_mode`` for this recording.

        A polarity that is right for voltage clamp is wrong for current clamp,
        and a stale default silently detects zero responses.  A param is left
        alone once its value differs from the last one written here, which is
        the only way it can hold a value the user chose.  The comparison is used
        instead of listening for change signals because the generator's own
        change callback runs first and would re-apply the default before an
        edit could be recorded.
        """
        clamp_mode = context.get("clamp_mode")
        if not clamp_mode:
            return

        for name, mapping in self.context_defaults.items():
            if clamp_mode not in mapping:
                continue
            widget = self.widgets.get(name)
            if widget is None:
                continue
            try:
                current = self._widget_value(widget)
                written = self._context_written.get(name)
                if current is not None and written is not None and str(current) != str(written):
                    self._user_edited.add(name)
                if name in self._user_edited:
                    continue

                value = mapping[clamp_mode]
                blocked = widget.blockSignals(True)
                if isinstance(widget, QtWidgets.QComboBox):
                    widget.setCurrentText(str(value))
                elif isinstance(widget, QtWidgets.QCheckBox):
                    widget.setChecked(bool(value))
                elif isinstance(widget, QtWidgets.QSpinBox):
                    widget.setValue(int(value))
                elif isinstance(widget, QtWidgets.QDoubleSpinBox):
                    widget.setValue(float(value))
                elif isinstance(widget, (QtWidgets.QLineEdit, FileBrowseWidget)):
                    widget.setText(str(value))
                widget.blockSignals(blocked)
                self._context_written[name] = self._widget_value(widget)
            except RuntimeError:
                continue  # widget deleted during a rebuild

    def update_visibility(self, context: Dict[str, Any]):  # noqa: C901
        """
        Update widget visibility based on context.

        Args:
            context: Dictionary of current context variables
                     (e.g. ``{"clamp_mode": "voltage_clamp"}``).
                     In addition, the current values of all parameter
                     widgets are automatically merged in so that
                     ``visible_when: {param: "event_type", value: "Events"}``
                     works without extra plumbing.
        """
        # Augment fixed context with live widget values
        live_context: Dict[str, Any] = dict(context)
        for wname, w in self.widgets.items():
            if isinstance(w, QtWidgets.QComboBox):
                live_context[wname] = w.currentText()
            elif isinstance(w, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
                live_context[wname] = w.value()
            elif isinstance(w, QtWidgets.QCheckBox):
                live_context[wname] = w.isChecked()
            elif isinstance(w, (QtWidgets.QLineEdit, FileBrowseWidget)):
                live_context[wname] = w.text()

        def _match_single_rule(single_rule: Dict[str, Any]) -> Optional[bool]:
            c_key = single_rule.get("context") or single_rule.get("param")
            if not c_key or c_key not in live_context:
                return None
            exp = single_rule.get("value")
            cur = live_context[c_key]
            if isinstance(exp, (list, tuple, set)) and not isinstance(cur, (list, tuple, set)):
                return cur in exp
            return cur == exp

        for name, info in self.visibility_map.items():
            rule = info["rule"]
            widget = info["widget"]

            rules_list = rule if isinstance(rule, (list, tuple)) else [rule]
            outcomes = [_match_single_rule(r) for r in rules_list if isinstance(r, dict)]
            if not outcomes or any(o is None for o in outcomes):
                continue  # rule cannot be evaluated — leave as-is
            is_visible = all(bool(o) for o in outcomes)

            try:
                # Use FormLayout to hide the row (Label + Widget)
                if isinstance(self.layout, QtWidgets.QFormLayout):
                    self.layout.setRowVisible(widget, is_visible)
                else:
                    widget.setVisible(is_visible)
                    if info["label"]:
                        info["label"].setVisible(is_visible)
            except RuntimeError:
                # Widget was deleted during a UI rebuild — skip silently.
                continue

    def _validate_and_update(self, widget, value, min_val, max_val):
        """Validate parameter range without applying QSS borders that break QSpinBox subcontrols."""
        out_of_range = value < min_val or value > max_val
        widget.setProperty("invalidRange", out_of_range)

    def _on_param_changed(self):
        """Trigger registered callbacks."""
        for cb in self.callbacks:
            cb()

    def gather_params(self) -> Dict[str, Any]:
        """Gather current values from all widgets."""
        params = {}
        for name, widget in self.widgets.items():
            if isinstance(widget, QtWidgets.QDoubleSpinBox) or isinstance(widget, QtWidgets.QSpinBox):
                params[name] = widget.value()
            elif isinstance(widget, QtWidgets.QComboBox):
                params[name] = widget.currentText()
            elif isinstance(widget, QtWidgets.QCheckBox):
                params[name] = widget.isChecked()
            elif isinstance(widget, (QtWidgets.QLineEdit, FileBrowseWidget)):
                params[name] = widget.text()
        return params

    def set_params(self, params: Dict[str, Any]):
        """Set widget values programmatically."""
        for name, value in params.items():
            if name in self.widgets:
                widget = self.widgets[name]
                if isinstance(widget, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
                    widget.setValue(value)
                elif isinstance(widget, QtWidgets.QComboBox):
                    widget.setCurrentText(str(value))
                elif isinstance(widget, QtWidgets.QCheckBox):
                    widget.setChecked(bool(value))
                elif isinstance(widget, (QtWidgets.QLineEdit, FileBrowseWidget)):
                    widget.setText(str(value))
