"""Desktop review and approval of an assistant-generated analysis plugin."""

import json

from PySide6 import QtWidgets

from synaptipy.application.plugin_drafts.store import install_review, list_reviews


class PluginDraftDialog(QtWidgets.QDialog):
    """Show the immutable draft, including the validation report, before approval."""

    def __init__(self, parent, *, plugins_enabled: bool):
        super().__init__(parent)
        self.setWindowTitle("Review Plugin Drafts")
        self.resize(820, 560)
        self.installed_path = None
        self._plugins_enabled = plugins_enabled

        layout = QtWidgets.QVBoxLayout(self)
        self.drafts = QtWidgets.QComboBox()
        layout.addWidget(self.drafts)
        self.details = QtWidgets.QLabel()
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        tabs = QtWidgets.QTabWidget()
        self.pages = {}
        for title in ("Definition", "Source", "Validation"):
            page = QtWidgets.QPlainTextEdit(readOnly=True)
            tabs.addTab(page, title)
            self.pages[title] = page
        layout.addWidget(tabs)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        self.install_button = buttons.addButton(
            "Install Reviewed Revision", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.install_button.setAutoDefault(False)
        self.install_button.clicked.connect(self._install)
        buttons.rejected.connect(self.reject)
        refresh = buttons.addButton("Refresh", QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        refresh.clicked.connect(self._refresh)
        layout.addWidget(buttons)
        self.drafts.currentIndexChanged.connect(self._show_draft)
        self._refresh()

    def _refresh(self):
        selected = self.drafts.currentData()
        self.drafts.blockSignals(True)
        self.drafts.clear()
        for review in sorted(list_reviews(), key=lambda item: (item["name"], item["revision"])):
            self.drafts.addItem(f'{review["name"]} [{review["revision"][:12]}]', review)
            if selected and selected["draft_id"] == review["draft_id"]:
                self.drafts.setCurrentIndex(self.drafts.count() - 1)
        self.drafts.blockSignals(False)
        self._show_draft()

    def _show_draft(self):
        review = self.drafts.currentData()
        self.install_button.setEnabled(False)
        if not review:
            self.details.setText("Ask your connected assistant to save a plugin draft.")
            for page in self.pages.values():
                page.clear()
            return

        report = review["validation"]
        definition = review["definition"]
        self.pages["Definition"].setPlainText(
            definition if isinstance(definition, str) else json.dumps(definition, indent=2, ensure_ascii=False)
        )
        self.pages["Source"].setPlainText(review["source"])
        self.pages["Validation"].setPlainText(
            json.dumps(report, indent=2, ensure_ascii=False) if report else "This revision needs a validation report."
        )
        self.details.setText(
            "Installing runs this Python code as part of Synaptipy."
            if self._plugins_enabled
            else "Enable Custom Plugins in Preferences to install and load this draft."
        )
        self.install_button.setEnabled(self._plugins_enabled and bool(report and report["passed"]))

    def _install(self):
        try:
            self.installed_path = install_review(self.drafts.currentData())
        except (OSError, ValueError) as exc:
            message = QtWidgets.QMessageBox(self)
            from PySide6.QtCore import Qt

            message.setTextFormat(Qt.TextFormat.PlainText)
            message.setWindowTitle("Plugin Draft Installation")
            message.setText(str(exc))
            message.exec()
            return
        self.accept()
