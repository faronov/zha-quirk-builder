from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from zha_quirk_builder.generator import (
    generate_quirk,
    python_identifier,
    standard_cluster_choices,
)
from zha_quirk_builder.hub_dialog import HubExportDialog
from zha_quirk_builder.hub_export import export_hub_definition
from zha_quirk_builder.model import (
    ENTITY_KINDS,
    ZIGPY_TYPES,
    AttributeSpec,
    ClusterSpec,
    QuirkProject,
    efekta_sample,
)
from zha_quirk_builder.profiles import (
    BUNDLED_PROFILE,
    LATEST_PROFILE,
    CompatibilityProfile,
    validate_with_profile,
)
from zha_quirk_builder.validator import (
    ValidationIssue,
    installed_profile,
    validate_cluster_spec,
    validate_import,
    validate_project,
)

STYLE = """
QWidget {
    background: #f3f1ea;
    color: #20302a;
    font-family: "Avenir Next", "Segoe UI";
    font-size: 13px;
}
QMainWindow { background: #ebe8df; }
QFrame#panel {
    background: #fffdf8;
    border: 1px solid #d9ddd5;
    border-radius: 14px;
}
QLabel#eyebrow {
    color: #39715f;
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 2px;
}
QLabel#title {
    color: #17241f;
    font-size: 28px;
    font-weight: 700;
}
QLabel#muted { color: #68766f; }
QComboBox#profile {
    color: #285847;
    background: #e8f1eb;
    border: 1px solid #c9ddd0;
    border-radius: 10px;
    padding: 8px 12px;
}
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTableWidget {
    color: #20302a;
    background: #f9faf6;
    border: 1px solid #ccd3cc;
    border-radius: 7px;
    padding: 7px;
    selection-background-color: #39715f;
    selection-color: #ffffff;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border-color: #39715f;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    color: #929b95;
    background: #eff0eb;
}
QPlainTextEdit {
    color: #24342d;
    background: #f5f7f2;
    border-color: #c7d0c8;
}
QTableWidget {
    alternate-background-color: #f3f5f0;
    gridline-color: #e1e5df;
    padding: 0;
}
QTableWidget::item:selected {
    color: #183328;
    background: #dcebe1;
}
QHeaderView::section {
    color: #50645a;
    background: #edf1eb;
    border: 0;
    border-bottom: 1px solid #d5dbd4;
    padding: 8px;
    font-weight: 700;
}
QPushButton {
    color: #30473d;
    background: #f5f6f1;
    border: 1px solid #cbd3cc;
    border-radius: 8px;
    padding: 9px 14px;
    font-weight: 700;
}
QPushButton:hover {
    color: #204f3e;
    border-color: #7da491;
    background: #eef5ef;
}
QPushButton:pressed { background: #dfeae2; }
QPushButton#primary {
    color: #ffffff;
    background: #39715f;
    border-color: #39715f;
}
QPushButton#primary:hover {
    background: #2f624f;
    border-color: #2f624f;
}
QPushButton#danger {
    color: #a54b42;
    background: #fff7f4;
    border-color: #e7c7c1;
}
QDialog { background: #f3f1ea; }
QCheckBox { spacing: 8px; }
QSplitter::handle { background: #d6dbd5; width: 2px; }
"""


def parse_int(value: str) -> int:
    return int(value.strip(), 0)


def parse_optional_int(value: str) -> int | None:
    return parse_int(value) if value.strip() else None


def parse_optional_float(value: str) -> float | None:
    return float(value.strip()) if value.strip() else None


def parse_cluster_id(value: str) -> int:
    return parse_int(value.split("—", 1)[0])


def parse_enum_values(value: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for item in value.split(","):
        if not item.strip():
            continue
        name, separator, raw_value = item.partition("=")
        name = name.strip()
        if not separator or not name:
            raise ValueError("Enum values must use NAME=value pairs separated by commas.")
        if name in values:
            raise ValueError(f"Duplicate enum value name: {name}.")
        values[name] = parse_int(raw_value)
    return values


def cluster_selector(cluster_id: int) -> QComboBox:
    selector = QComboBox()
    selector.setEditable(True)
    selector.setInsertPolicy(QComboBox.NoInsert)
    for candidate_id, name in standard_cluster_choices():
        selector.addItem(f"0x{candidate_id:04X} — {name}", candidate_id)
    index = selector.findData(cluster_id)
    if index >= 0:
        selector.setCurrentIndex(index)
    else:
        selector.setCurrentText(f"0x{cluster_id:04X}")
    return selector


class ClusterDialog(QDialog):
    def __init__(self, parent: QWidget, cluster: ClusterSpec | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Standard cluster")
        self.setMinimumWidth(520)
        source = cluster or ClusterSpec(cluster_id=0x0006)
        layout = QVBoxLayout(self)
        help_text = QLabel(
            "Use standard clusters for native ZHA controls such as OnOff (on/off commands). "
            "Add a missing cluster, or replace an existing one with the standard implementation. "
            "The endpoint must already exist on the device."
        )
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        form = QFormLayout()
        self.cluster_id = cluster_selector(source.cluster_id)
        self.endpoint_id = QSpinBox()
        self.endpoint_id.setRange(1, 240)
        self.endpoint_id.setValue(source.endpoint_id)
        self.cluster_type = QComboBox()
        self.cluster_type.addItem("Input (server)", "server")
        self.cluster_type.addItem("Output (client)", "client")
        self.cluster_type.setCurrentIndex(self.cluster_type.findData(source.cluster_type))
        self.action = QComboBox()
        self.action.addItem("Add missing cluster", "add")
        self.action.addItem("Replace existing cluster", "replace")
        self.action.setCurrentIndex(self.action.findData(source.action))
        self.skip_reporting = QCheckBox("Skip Configure Reporting for this cluster only")
        self.skip_reporting.setChecked(source.skip_reporting)
        self.skip_reporting.setToolTip(
            "Do not send Configure Reporting to this endpoint's selected cluster. "
            "Reads, on/off commands, and all other clusters remain unchanged."
        )
        self.skip_binding = QCheckBox("Skip binding for this cluster only")
        self.skip_binding.setChecked(source.skip_binding)
        self.skip_binding.setToolTip(
            "Do not bind this endpoint's selected cluster to the coordinator. "
            "Enable both skip options to prevent binding and Configure Reporting. "
            "Reads, on/off commands, and all other clusters remain unchanged."
        )
        form.addRow("Cluster", self.cluster_id)
        form.addRow("Endpoint", self.endpoint_id)
        form.addRow("Direction", self.cluster_type)
        form.addRow("Operation", self.action)
        form.addRow("Binding", self.skip_binding)
        form.addRow("Reporting", self.skip_reporting)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Save)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._accept_if_valid)
        layout.addWidget(buttons)

    def value(self) -> ClusterSpec:
        cluster = ClusterSpec(
            cluster_id=parse_cluster_id(self.cluster_id.currentText()),
            endpoint_id=self.endpoint_id.value(),
            cluster_type=self.cluster_type.currentData(),
            action=self.action.currentData(),
            skip_reporting=self.skip_reporting.isChecked(),
            skip_binding=self.skip_binding.isChecked(),
        )
        issues = validate_cluster_spec(cluster)
        if issues:
            raise ValueError("\n".join(issue.message for issue in issues))
        return cluster

    def _accept_if_valid(self) -> None:
        try:
            self.value()
        except ValueError as error:
            QMessageBox.warning(self, "Invalid cluster", str(error))
            return
        self.accept()


class AttributeDialog(QDialog):
    def __init__(self, parent: QWidget, attribute: AttributeSpec | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Attribute mapping")
        self.setMinimumWidth(520)
        source = attribute or AttributeSpec(
            name="custom_value",
            cluster_id=0xFC00,
            attribute_id=0x0001,
            data_type="uint16",
            fallback_name="Custom value",
            translation_key="custom_value",
            min_value=0,
            max_value=100,
            step=1,
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        heading = QLabel("MAP ZIGBEE ATTRIBUTE")
        heading.setObjectName("eyebrow")
        layout.addWidget(heading)
        help_text = QLabel(
            "For native OnOff control, use the Standard clusters tab. "
            "Attribute switches write attributes directly; zigpy names use on_off, not onOff."
        )
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        scroll_area = QScrollArea()
        scroll_area.setObjectName("attributeScrollArea")
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        form_widget = QWidget()
        form = QFormLayout(form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(11)
        scroll_area.setWidget(form_widget)
        layout.addWidget(scroll_area)

        self.name = QLineEdit(source.name)
        self.cluster_id = cluster_selector(source.cluster_id)
        self.attribute_id = QLineEdit(f"0x{source.attribute_id:04X}")
        self.endpoint_id = QSpinBox()
        self.endpoint_id.setRange(1, 240)
        self.endpoint_id.setValue(source.endpoint_id)
        self.cluster_type = QComboBox()
        self.cluster_type.addItem("Input (server)", "server")
        self.cluster_type.addItem("Output (client)", "client")
        self.cluster_type.setCurrentIndex(max(0, self.cluster_type.findData(source.cluster_type)))
        self.data_type = QComboBox()
        self.data_type.addItems(ZIGPY_TYPES)
        self.data_type.setCurrentText(source.data_type)
        self.access = QComboBox()
        self.access.addItems(("r", "rw", "rp", "rwp", "w"))
        self.access.setCurrentText(source.access)
        self.manufacturer_specific = QCheckBox("Manufacturer-specific attribute")
        self.manufacturer_specific.setChecked(source.manufacturer_specific)
        self.define_attribute = QCheckBox("Define attribute in a CustomCluster")
        self.define_attribute.setChecked(source.define_attribute)
        self.replace_default_entity = QCheckBox("Replace ZHA default entity for this cluster")
        self.replace_default_entity.setChecked(source.replace_default_entity)
        self.manufacturer_code = QLineEdit(
            f"0x{source.manufacturer_code:04X}" if source.manufacturer_code is not None else ""
        )
        self.entity_kind = QComboBox()
        self.entity_kind.addItems(ENTITY_KINDS)
        self.entity_kind.setCurrentText(source.entity_kind)
        self.fallback_name = QLineEdit(source.fallback_name)
        self.translation_key = QLineEdit(source.translation_key)
        self.translation_key.setPlaceholderText("Automatic from attribute name when required")
        self.device_class = QLineEdit(source.device_class)
        self.unit = QLineEdit(source.unit)
        self.minimum = QLineEdit("" if source.min_value is None else str(source.min_value))
        self.maximum = QLineEdit("" if source.max_value is None else str(source.max_value))
        self.step = QLineEdit("" if source.step is None else str(source.step))
        self.divisor = QLineEdit("" if source.divisor is None else str(source.divisor))
        self.multiplier = QLineEdit("" if source.multiplier is None else str(source.multiplier))
        self.round_digits = QLineEdit(
            "" if source.round_digits is None else str(source.round_digits)
        )
        self.round_digits.setPlaceholderText("0")
        self.state_class = QComboBox()
        self.state_class.addItems(("", "measurement", "total", "total_increasing"))
        self.state_class.setCurrentText(source.state_class)
        self.enum_class = QLineEdit(source.enum_class)
        self.enum_class.setPlaceholderText("TxRadioPowerEnum")
        self.enum_values = QLineEdit(
            ", ".join(f"{name}={value}" for name, value in source.enum_values.items())
        )
        self.enum_values.setPlaceholderText("LOW=0, MEDIUM=1, HIGH=2")
        self.reporting_min = QLineEdit(
            "" if source.reporting_min_interval is None else str(source.reporting_min_interval)
        )
        self.reporting_max = QLineEdit(
            "" if source.reporting_max_interval is None else str(source.reporting_max_interval)
        )
        self.reporting_change = QLineEdit(
            "" if source.reporting_change is None else str(source.reporting_change)
        )

        for label, widget in (
            ("Python attribute name", self.name),
            ("Cluster ID", self.cluster_id),
            ("Attribute ID", self.attribute_id),
            ("Endpoint", self.endpoint_id),
            ("Direction", self.cluster_type),
            ("zigpy datatype", self.data_type),
            ("Access", self.access),
            ("Flags", self.manufacturer_specific),
            ("Cluster definition", self.define_attribute),
            ("Default entity", self.replace_default_entity),
            ("Manufacturer code", self.manufacturer_code),
            ("Entity", self.entity_kind),
            ("Fallback name", self.fallback_name),
            ("Translation key", self.translation_key),
            ("Device class", self.device_class),
            ("Unit", self.unit),
            ("Minimum", self.minimum),
            ("Maximum", self.maximum),
            ("Step", self.step),
            ("Divisor", self.divisor),
            ("Multiplier", self.multiplier),
            ("Round decimal places", self.round_digits),
            ("State class", self.state_class),
            ("Enum class", self.enum_class),
            ("Enum values", self.enum_values),
            ("Reporting min (seconds)", self.reporting_min),
            ("Reporting max (seconds)", self.reporting_max),
            ("Reporting change (raw ZCL)", self.reporting_change),
        ):
            form.addRow(label, widget)

        self.entity_kind.currentTextChanged.connect(self._update_entity_fields)
        self._update_entity_fields(self.entity_kind.currentText())

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Save)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._accept_if_valid)
        layout.addWidget(buttons)

        available_height = self.screen().availableGeometry().height()
        self.resize(620, min(800, max(320, available_height - 80)))

    def _update_entity_fields(self, entity_kind: str) -> None:
        is_enum = entity_kind == "enum"
        self.enum_class.setEnabled(is_enum)
        self.enum_values.setEnabled(is_enum)
        self.round_digits.setEnabled(entity_kind == "sensor")

    def _accept_if_valid(self) -> None:
        try:
            self.value()
        except ValueError as error:
            QMessageBox.warning(self, "Invalid attribute", str(error))
            return
        self.accept()

    def value(self) -> AttributeSpec:
        name = self.name.text().strip()
        if name != python_identifier(name):
            raise ValueError("Attribute name must be a snake_case Python identifier.")
        entity_kind = self.entity_kind.currentText()
        return AttributeSpec(
            name=name,
            cluster_id=parse_cluster_id(self.cluster_id.currentText()),
            attribute_id=parse_int(self.attribute_id.text()),
            endpoint_id=self.endpoint_id.value(),
            cluster_type=self.cluster_type.currentData(),
            data_type=self.data_type.currentText(),
            access=self.access.currentText(),
            manufacturer_specific=self.manufacturer_specific.isChecked(),
            manufacturer_code=parse_optional_int(self.manufacturer_code.text()),
            define_attribute=self.define_attribute.isChecked(),
            replace_default_entity=self.replace_default_entity.isChecked(),
            entity_kind=entity_kind,
            fallback_name=self.fallback_name.text().strip(),
            translation_key=self.translation_key.text().strip(),
            device_class=self.device_class.text().strip(),
            unit=self.unit.text().strip(),
            min_value=parse_optional_float(self.minimum.text()),
            max_value=parse_optional_float(self.maximum.text()),
            step=parse_optional_float(self.step.text()),
            divisor=parse_optional_int(self.divisor.text()),
            multiplier=parse_optional_int(self.multiplier.text()),
            round_digits=parse_optional_int(self.round_digits.text())
            if entity_kind == "sensor"
            else None,
            state_class=self.state_class.currentText(),
            enum_class=self.enum_class.text().strip() if entity_kind == "enum" else "",
            enum_values=parse_enum_values(self.enum_values.text()) if entity_kind == "enum" else {},
            reporting_min_interval=parse_optional_int(self.reporting_min.text()),
            reporting_max_interval=parse_optional_int(self.reporting_max.text()),
            reporting_change=parse_optional_int(self.reporting_change.text()),
        )


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.project = efekta_sample()
        self.setWindowTitle("ZHA Quirk Builder")
        self.resize(1480, 900)

        splitter = QSplitter()
        splitter.addWidget(self._build_editor())
        splitter.addWidget(self._build_preview())
        splitter.setSizes([680, 800])
        self.setCentralWidget(splitter)
        self._load_project(self.project)

    def _panel(self) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("panel")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        return frame, layout

    def _build_editor(self) -> QWidget:
        container = QWidget()
        outer = QVBoxLayout(container)
        outer.setContentsMargins(18, 18, 9, 18)

        panel, layout = self._panel()
        outer.addWidget(panel)
        eyebrow = QLabel("STANDALONE · QUIRKBUILDER V2")
        eyebrow.setObjectName("eyebrow")
        title = QLabel("Device definition")
        title.setObjectName("title")
        subtitle = QLabel(
            "Describe what the device reports. No coordinator or hub connection is used."
        )
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(eyebrow)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        form = QFormLayout()
        self.manufacturer = QLineEdit()
        self.model = QLineEdit()
        self.friendly_manufacturer = QLineEdit()
        self.friendly_model = QLineEdit()
        form.addRow("Basic manufacturer", self.manufacturer)
        form.addRow("Basic model", self.model)
        form.addRow("Display manufacturer", self.friendly_manufacturer)
        form.addRow("Display model", self.friendly_model)
        layout.addLayout(form)

        sample_row = QHBoxLayout()
        load_sample = QPushButton("Load EFEKTA sample")
        load_sample.clicked.connect(lambda: self._load_project(efekta_sample()))
        import_button = QPushButton("Import project JSON")
        import_button.clicked.connect(self._import_project)
        sample_row.addWidget(load_sample)
        sample_row.addWidget(import_button)
        layout.addLayout(sample_row)

        tabs = QTabWidget()
        tabs.addTab(self._build_attribute_editor(), "Attribute mappings")
        tabs.addTab(self._build_cluster_editor(), "Standard clusters")
        layout.addWidget(tabs, 1)
        return container

    def _build_attribute_editor(self) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        mapping_label = QLabel("ATTRIBUTE MAPPINGS")
        mapping_label.setObjectName("eyebrow")
        layout.addWidget(mapping_label)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(
            (
                "Name",
                "Endpoint",
                "Direction",
                "Cluster",
                "Attribute",
                "Type",
                "Entity",
                "Reporting",
                "Label",
            )
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(8, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.doubleClicked.connect(self._edit_attribute)
        layout.addWidget(self.table, 1)

        attribute_buttons = QHBoxLayout()
        add_button = QPushButton("+ Add mapping")
        add_button.setObjectName("primary")
        add_button.clicked.connect(self._add_attribute)
        edit_button = QPushButton("Edit")
        edit_button.clicked.connect(self._edit_attribute)
        copy_button = QPushButton("Copy")
        copy_button.clicked.connect(self._copy_attribute)
        remove_button = QPushButton("Remove")
        remove_button.setObjectName("danger")
        remove_button.clicked.connect(self._remove_attribute)
        attribute_buttons.addWidget(add_button)
        attribute_buttons.addWidget(edit_button)
        attribute_buttons.addWidget(copy_button)
        attribute_buttons.addWidget(remove_button)
        attribute_buttons.addStretch()
        layout.addLayout(attribute_buttons)
        return container

    def _build_cluster_editor(self) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        help_text = QLabel(
            "Standard clusters enable native ZHA entities without custom attributes. "
            "For OnOff, select 0x0006, Input (server), and the device's endpoint. "
            "To skip its setup, replace the cluster and enable Skip binding and Skip Configure Reporting."
        )
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        self.cluster_table = QTableWidget(0, 6)
        self.cluster_table.setHorizontalHeaderLabels(
            ("Cluster", "Endpoint", "Direction", "Operation", "Reporting", "Binding")
        )
        self.cluster_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.cluster_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.cluster_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.cluster_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.cluster_table.setAlternatingRowColors(True)
        self.cluster_table.doubleClicked.connect(self._edit_cluster)
        layout.addWidget(self.cluster_table, 1)
        buttons = QHBoxLayout()
        add_button = QPushButton("+ Add cluster")
        add_button.setObjectName("primary")
        add_button.clicked.connect(self._add_cluster)
        edit_button = QPushButton("Edit")
        edit_button.clicked.connect(self._edit_cluster)
        remove_button = QPushButton("Remove")
        remove_button.setObjectName("danger")
        remove_button.clicked.connect(self._remove_cluster)
        buttons.addWidget(add_button)
        buttons.addWidget(edit_button)
        buttons.addWidget(remove_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        return container

    def _build_preview(self) -> QWidget:
        container = QWidget()
        outer = QVBoxLayout(container)
        outer.setContentsMargins(9, 18, 18, 18)
        panel, layout = self._panel()
        outer.addWidget(panel)

        header = QHBoxLayout()
        heading = QVBoxLayout()
        eyebrow = QLabel("GENERATED ARTIFACT")
        eyebrow.setObjectName("eyebrow")
        title = QLabel("Python preview")
        title.setObjectName("title")
        heading.addWidget(eyebrow)
        heading.addWidget(title)
        self.profile = QComboBox()
        self.profile.setObjectName("profile")
        self.profile.addItem(BUNDLED_PROFILE.label, BUNDLED_PROFILE)
        self.profile.addItem(LATEST_PROFILE.label, LATEST_PROFILE)
        self.profile.addItem("Custom versions…", None)
        self.profile.currentIndexChanged.connect(self._profile_changed)
        header.addLayout(heading)
        header.addStretch()
        header.addWidget(self.profile)
        layout.addLayout(header)

        self.code = QPlainTextEdit()
        self.code.setReadOnly(True)
        fixed_font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        fixed_font.setPointSize(12)
        self.code.setFont(fixed_font)
        layout.addWidget(self.code, 1)

        self.result = QLabel("Generate a quirk to inspect its validation status.")
        self.result.setObjectName("muted")
        self.result.setWordWrap(True)
        layout.addWidget(self.result)

        actions = QHBoxLayout()
        generate_button = QPushButton("Generate")
        generate_button.clicked.connect(self._generate)
        validate_button = QPushButton("Validate against installed ZHA")
        validate_button.setObjectName("primary")
        validate_button.clicked.connect(self._validate)
        export_button = QPushButton("Export .py")
        export_button.clicked.connect(self._export_python)
        hub_export_button = QPushButton("Export → zigbee-rs-hub (.yaml)")
        hub_export_button.setToolTip(
            "Export a zigbee-rs-hub device definition (zdef YAML) with its warnings"
        )
        hub_export_button.clicked.connect(self._export_hub)
        save_project_button = QPushButton("Save project")
        save_project_button.clicked.connect(self._save_project)
        for button in (
            generate_button,
            validate_button,
            export_button,
            hub_export_button,
            save_project_button,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)
        return container

    def _current_project(self) -> QuirkProject:
        return QuirkProject(
            manufacturer=self.manufacturer.text().strip(),
            model=self.model.text().strip(),
            friendly_manufacturer=self.friendly_manufacturer.text().strip(),
            friendly_model=self.friendly_model.text().strip(),
            attributes=list(self.project.attributes),
            clusters=list(self.project.clusters),
        )

    def _load_project(self, project: QuirkProject) -> None:
        self.project = project
        self.manufacturer.setText(project.manufacturer)
        self.model.setText(project.model)
        self.friendly_manufacturer.setText(project.friendly_manufacturer)
        self.friendly_model.setText(project.friendly_model)
        self._refresh_table()
        self._refresh_cluster_table()
        self._generate()

    def _refresh_cluster_table(self) -> None:
        self.cluster_table.setRowCount(len(self.project.clusters))
        cluster_names = dict(standard_cluster_choices())
        for row, cluster in enumerate(self.project.clusters):
            name = cluster_names.get(cluster.cluster_id, "Unknown")
            values = (
                f"0x{cluster.cluster_id:04X} — {name}",
                str(cluster.endpoint_id),
                "Input" if cluster.cluster_type == "server" else "Output",
                "Add" if cluster.action == "add" else "Replace",
                "Skip setup" if cluster.skip_reporting else "Default",
                "Skip" if cluster.skip_binding else "Default",
            )
            for column, value in enumerate(values):
                self.cluster_table.setItem(row, column, QTableWidgetItem(value))

    def _selected_cluster_row(self) -> int | None:
        rows = self.cluster_table.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    def _add_cluster(self) -> None:
        dialog = ClusterDialog(self)
        if dialog.exec() == QDialog.Accepted:
            self.project.clusters.append(dialog.value())
            self._refresh_cluster_table()
            self._generate()

    def _edit_cluster(self) -> None:
        row = self._selected_cluster_row()
        if row is None:
            QMessageBox.information(self, "Edit cluster", "Select a standard cluster first.")
            return
        dialog = ClusterDialog(self, self.project.clusters[row])
        if dialog.exec() == QDialog.Accepted:
            self.project.clusters[row] = dialog.value()
            self._refresh_cluster_table()
            self.cluster_table.selectRow(row)
            self._generate()

    def _remove_cluster(self) -> None:
        row = self._selected_cluster_row()
        if row is None:
            QMessageBox.information(self, "Remove cluster", "Select a standard cluster first.")
            return
        del self.project.clusters[row]
        self._refresh_cluster_table()
        self._generate()

    def _refresh_table(self) -> None:
        self.table.setRowCount(len(self.project.attributes))
        for row, attribute in enumerate(self.project.attributes):
            values = (
                attribute.name,
                str(attribute.endpoint_id),
                "Input" if attribute.cluster_type == "server" else "Output",
                f"0x{attribute.cluster_id:04X}",
                f"0x{attribute.attribute_id:04X}",
                attribute.data_type,
                attribute.entity_kind,
                (
                    f"{attribute.reporting_min_interval}/"
                    f"{attribute.reporting_max_interval}/"
                    f"{attribute.reporting_change}"
                    if attribute.reporting_min_interval is not None
                    else "ZHA default"
                ),
                attribute.fallback_name,
            )
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))

    def _selected_row(self) -> int | None:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    def _add_attribute(self) -> None:
        dialog = AttributeDialog(self)
        if dialog.exec() == QDialog.Accepted:
            self.project.attributes.append(dialog.value())
            self._refresh_table()
            self._generate()

    def _edit_attribute(self) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.information(self, "Edit mapping", "Select an attribute mapping first.")
            return
        dialog = AttributeDialog(self, self.project.attributes[row])
        if dialog.exec() == QDialog.Accepted:
            self.project.attributes[row] = dialog.value()
            self._refresh_table()
            self.table.selectRow(row)
            self._generate()

    def _copy_attribute(self) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.information(self, "Copy mapping", "Select an attribute mapping first.")
            return
        dialog = AttributeDialog(self, deepcopy(self.project.attributes[row]))
        if dialog.exec() == QDialog.Accepted:
            self.project.attributes.insert(row + 1, dialog.value())
            self._refresh_table()
            self.table.selectRow(row + 1)
            self._generate()

    def _remove_attribute(self) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.information(self, "Remove mapping", "Select an attribute mapping first.")
            return
        del self.project.attributes[row]
        self._refresh_table()
        self._generate()

    def _generate(self) -> None:
        project = self._current_project()
        issues = validate_project(project)
        if issues:
            self.result.setText(
                "\n".join(f"{issue.severity.upper()} · {issue.message}" for issue in issues)
            )
        else:
            self.result.setText("STRUCTURE OK · Ready for upstream import validation.")
        self.code.setPlainText(
            generate_quirk(project)
            if not any(issue.severity == "error" for issue in issues)
            else ""
        )
        profile = installed_profile()
        self.profile.setItemText(
            0,
            "Bundled · "
            f"zigpy {profile['zigpy']} / ZHA {profile['zha']} / quirks {profile['zha-quirks']}",
        )

    def _validate(self) -> None:
        self._validate_project(self._current_project())

    def _validate_project(self, project: QuirkProject) -> list[ValidationIssue]:
        profile = self.profile.currentData()
        if not isinstance(profile, CompatibilityProfile):
            issues = [ValidationIssue("error", "Select a compatibility profile first.")]
            self.result.setText(f"ERROR · {issues[0].message}")
            return issues
        progress = QProgressDialog(
            f"Preparing {profile.name} compatibility environment…",
            "",
            0,
            0,
            self,
        )
        progress.setWindowTitle("Validating quirk")
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModal)
        progress.show()
        QApplication.processEvents()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            issues = validate_with_profile(project, profile)
        finally:
            QApplication.restoreOverrideCursor()
            progress.close()
        self.result.setText(
            "\n".join(f"{issue.severity.upper()} · {issue.message}" for issue in issues)
            or "VALID · No compatibility issues found."
        )
        return issues

    def _profile_changed(self, index: int) -> None:
        if self.profile.itemData(index) is not None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Custom compatibility profile")
        layout = QFormLayout(dialog)
        zigpy = QLineEdit("2.1.0")
        zha = QLineEdit("2.2.1")
        quirks = QLineEdit("2.2.1")
        layout.addRow("zigpy version", zigpy)
        layout.addRow("ZHA version", zha)
        layout.addRow("zha-quirks version", quirks)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Save)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            self.profile.setCurrentIndex(0)
            return
        versions = (zigpy.text().strip(), zha.text().strip(), quirks.text().strip())
        if not all(versions):
            QMessageBox.warning(dialog, "Invalid profile", "All three versions are required.")
            self.profile.setCurrentIndex(0)
            return
        custom = CompatibilityProfile("Custom", *versions)
        custom_index = self.profile.count() - 1
        self.profile.insertItem(custom_index, custom.label, custom)
        self.profile.setCurrentIndex(custom_index)

    def _export_python(self) -> None:
        project = self._current_project()
        issues = self._validate_project(project)
        if any(issue.severity == "error" for issue in issues):
            QMessageBox.warning(
                self,
                "Cannot export",
                "\n".join(issue.message for issue in issues),
            )
            return
        suggested = (
            f"{python_identifier(project.manufacturer)}_{python_identifier(project.model)}.py"
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "Export ZHA quirk", suggested, "Python files (*.py)"
        )
        if not path:
            return
        try:
            Path(path).write_text(generate_quirk(project), encoding="utf-8")
        except OSError as error:
            QMessageBox.critical(self, "Export failed", str(error))
            return
        warnings = "\n".join(
            f"WARNING · {issue.message}" for issue in issues if issue.severity == "warning"
        )
        self.result.setText(f"EXPORTED · {path}" + (f"\n{warnings}" if warnings else ""))

    def _export_hub(self) -> None:
        dialog = HubExportDialog(self, self._current_project())
        dialog.exec()
        if dialog.saved_path and dialog.export is not None:
            warnings = "\n".join(f"WARNING · {warning}" for warning in dialog.export.warnings)
            self.result.setText(
                f"EXPORTED zigbee-rs-hub definition · {dialog.saved_path}"
                + (f"\n{warnings}" if warnings else "")
            )

    def _save_project(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save builder project", "quirk-project.json", "JSON files (*.json)"
        )
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(self._current_project().to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError as error:
            QMessageBox.critical(self, "Save failed", str(error))

    def _import_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import builder project", "", "JSON files (*.json)"
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            project = QuirkProject.from_dict(data)
            issues = validate_project(project)
            errors = [issue.message for issue in issues if issue.severity == "error"]
            if errors:
                raise ValueError("\n".join(errors))
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
            QMessageBox.critical(self, "Import failed", str(error))
            return
        self._load_project(project)


def main() -> int:
    if "--self-test" in sys.argv:
        issues = validate_import(efekta_sample())
        for issue in issues:
            print(f"{issue.severity.upper()} · {issue.message}")
        hub = export_hub_definition(efekta_sample())
        for error in hub.errors:
            print(f"ERROR · zigbee-rs-hub export: {error}")
        if hub.ok:
            print(f"SUCCESS · zigbee-rs-hub export: {len(hub.yaml)} bytes of schema-valid YAML.")
        failed = any(issue.severity == "error" for issue in issues) or not hub.ok
        return 1 if failed else 0

    app = QApplication(sys.argv)
    app.setApplicationName("ZHA Quirk Builder")
    app.setStyleSheet(STYLE)
    window = MainWindow()
    window.show()
    return app.exec()
