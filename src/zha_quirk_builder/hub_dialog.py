from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from zha_quirk_builder.hub_export import (
    HubExport,
    ZdefcError,
    compile_with_zdefc,
    default_definition_id,
    export_hub_definition,
    find_zdefc,
)
from zha_quirk_builder.hub_upload import HubUploadError, upload_definition
from zha_quirk_builder.model import QuirkProject

ZDEFC_HINT = (
    "zdefc not found: the YAML is validated against the bundled hub schema only. "
    "Install it with `cargo install --locked --git https://github.com/faronov/zigbee-rs-hub "
    "zdefc` (or set ZDEFC) to compile it and to upload it from here."
)


class HubUploadDialog(QDialog):
    last_address = ""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Upload to zigbee-rs-hub")
        layout = QFormLayout(self)
        note = QLabel(
            "Stores the definition as a user definition through the hub's WebSocket API "
            "(definitions/upload). It replaces a user definition with the same ID, and "
            "devices it matches are resolved again."
        )
        note.setWordWrap(True)
        layout.addRow(note)
        self.address = QLineEdit(HubUploadDialog.last_address)
        self.address.setPlaceholderText("hub address, e.g. 192.0.2.10 or ws://hub.local/api")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setPlaceholderText("API token (web UI or the USB console's `token`)")
        layout.addRow("Hub address", self.address)
        layout.addRow("API token", self.token)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("Upload")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addRow(buttons)


class HubExportDialog(QDialog):
    def __init__(self, parent: QWidget, project: QuirkProject) -> None:
        super().__init__(parent)
        self.project = project
        self.export: HubExport | None = None
        self.cbor: bytes | None = None
        self.saved_path: str | None = None
        self.zdefc = find_zdefc()
        self.setWindowTitle("Export → zigbee-rs-hub definition")
        self.resize(900, 760)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.definition_id = QLineEdit(default_definition_id(project))
        self.revision = QSpinBox()
        self.revision.setRange(1, 2_147_483_647)
        self.revision.setToolTip("Increase it when you upload a changed definition.")
        form.addRow("Definition ID", self.definition_id)
        form.addRow("Revision", self.revision)
        layout.addLayout(form)

        fixed_font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        self.yaml = QPlainTextEdit()
        self.yaml.setReadOnly(True)
        self.yaml.setFont(fixed_font)
        layout.addWidget(self.yaml, 3)

        self.warnings_title = QLabel("WARNINGS")
        self.warnings_title.setObjectName("eyebrow")
        layout.addWidget(self.warnings_title)
        self.warnings = QPlainTextEdit()
        self.warnings.setReadOnly(True)
        layout.addWidget(self.warnings, 1)

        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)

        actions = QHBoxLayout()
        self.save_button = QPushButton("Save .yaml…")
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(self._save)
        self.upload_button = QPushButton("Upload to hub…")
        self.upload_button.clicked.connect(self._upload)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.reject)
        actions.addWidget(self.save_button)
        actions.addWidget(self.upload_button)
        actions.addStretch()
        actions.addWidget(close_button)
        layout.addLayout(actions)

        self.definition_id.editingFinished.connect(self.refresh)
        self.revision.valueChanged.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self.cbor = None
        self.export = export_hub_definition(
            self.project, self.definition_id.text().strip() or None, self.revision.value()
        )
        export = self.export
        self.warnings_title.setText(f"WARNINGS ({len(export.warnings)})")
        self.warnings.setPlainText(
            "\n".join(f"• {warning}" for warning in export.warnings)
            or "None: every mapping and cluster setting has a hub equivalent."
        )
        errors = list(export.errors)
        status = "SCHEMA OK · zdef v1"
        if not errors and self.zdefc is not None:
            try:
                result = compile_with_zdefc(export.yaml, self.zdefc)
            except ZdefcError as error:
                errors.append(f"zdefc: {error}")
            else:
                self.cbor = result.cbor
                status += f" · zdefc: {result.summary}"
        elif not errors:
            status += f" · {ZDEFC_HINT}"
        if errors:
            self.yaml.setPlainText("")
            self.status.setText("\n".join(f"ERROR · {error}" for error in errors))
        else:
            self.yaml.setPlainText(export.yaml)
            self.status.setText(status)
        self.save_button.setEnabled(not errors)
        self.upload_button.setEnabled(self.cbor is not None)
        self.upload_button.setToolTip("" if self.zdefc else ZDEFC_HINT)

    def _save(self) -> None:
        if self.export is None or not self.export.ok:
            return
        suggested = self.export.definition["id"].split("/")[-1] + ".yaml"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export zigbee-rs-hub definition", suggested, "YAML files (*.yaml *.yml)"
        )
        if not path:
            return
        try:
            Path(path).write_text(self.export.yaml, encoding="utf-8")
        except OSError as error:
            QMessageBox.critical(self, "Export failed", str(error))
            return
        self.saved_path = path
        self.status.setText(f"EXPORTED · {path}")

    def _upload(self) -> None:
        if self.export is None or self.cbor is None:
            return
        dialog = HubUploadDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        HubUploadDialog.last_address = dialog.address.text().strip()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = upload_definition(
                dialog.address.text(), dialog.token.text(), self.cbor, self.export.yaml
            )
        except HubUploadError as error:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Upload failed", str(error))
            return
        QApplication.restoreOverrideCursor()
        matches = result.get("matches") or []
        message = (
            f"Uploaded {result.get('id', self.export.definition['id'])}; "
            f"it matches {len(matches)} paired device(s)."
        )
        self.status.setText(f"UPLOADED · {message}")
        QMessageBox.information(self, "Uploaded", message)
