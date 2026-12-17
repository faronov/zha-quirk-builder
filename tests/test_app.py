import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QDialog

from zha_quirk_builder.app import AttributeDialog, ClusterDialog, MainWindow
from zha_quirk_builder.hub_dialog import HubExportDialog, HubUploadDialog
from zha_quirk_builder.hub_export import ZdefcResult
from zha_quirk_builder.model import AttributeSpec, ClusterSpec, QuirkProject
from zha_quirk_builder.profiles import LATEST_PROFILE
from zha_quirk_builder.validator import ValidationIssue


@pytest.fixture
def window(qtbot) -> MainWindow:
    widget = MainWindow()
    qtbot.addWidget(widget)
    return widget


def test_invalid_preview_is_cleared_instead_of_crashing(window: MainWindow) -> None:
    project = QuirkProject(
        manufacturer="Review",
        model="Invalid",
        attributes=[
            AttributeSpec(
                name="custom_value",
                cluster_id=0xFC00,
                attribute_id=1,
                data_type="unknown",
            )
        ],
    )

    window._load_project(project)

    assert window.code.toPlainText() == ""
    assert "unsupported zigpy datatype" in window.result.text()


def test_changing_entity_kind_does_not_keep_disabled_rounding(window: MainWindow, qtbot) -> None:
    attribute = AttributeSpec(
        name="custom_value",
        cluster_id=0xFC00,
        attribute_id=1,
        data_type="uint8",
        entity_kind="sensor",
        round_digits=1,
    )
    dialog = AttributeDialog(window, attribute)
    qtbot.addWidget(dialog)

    dialog.entity_kind.setCurrentText("number")

    assert not dialog.round_digits.isEnabled()
    assert dialog.value().round_digits is None
    dialog.entity_kind.setCurrentText("sensor")
    assert dialog.value().round_digits == 1


def test_enum_export_validates_selected_profile_and_generates_keys(
    window: MainWindow, qtbot, tmp_path: Path, monkeypatch
) -> None:
    project = QuirkProject(
        manufacturer="EfektaLab",
        model="EFEKTA_DigiBaro",
        attributes=[
            AttributeSpec(
                name="basic_data",
                cluster_id=1,
                attribute_id=0xF005,
                data_type="uint8",
                entity_kind="enum",
                enum_values={"Barometer": 0, "TH": 1},
            ),
            AttributeSpec(
                name="invert_color",
                cluster_id=1,
                attribute_id=0xF004,
                data_type="int8",
                entity_kind="enum",
                enum_values={"BW": 0, "WB": 1},
            ),
        ],
    )
    window._load_project(project)
    window.profile.setCurrentIndex(1)
    validator = Mock(return_value=[ValidationIssue("success", "Imported")])
    monkeypatch.setattr("zha_quirk_builder.app.validate_with_profile", validator)
    output = tmp_path / "digibaro.py"
    monkeypatch.setattr(
        "zha_quirk_builder.app.QFileDialog.getSaveFileName", lambda *args: (str(output), "")
    )

    window._export_python()

    validator.assert_called_once_with(project, LATEST_PROFILE)
    source = output.read_text()
    assert "translation_key='basic_data'" in source
    assert "translation_key='invert_color'" in source
    assert ".skip_configuration(" not in source
    dialog = AttributeDialog(window, project.attributes[0])
    qtbot.addWidget(dialog)
    assert "Automatic" in dialog.translation_key.placeholderText()


def test_import_failure_blocks_export(window: MainWindow, monkeypatch) -> None:
    monkeypatch.setattr(
        "zha_quirk_builder.app.validate_with_profile",
        lambda *args: [ValidationIssue("error", "Upstream import failed")],
    )
    warning = Mock()
    chooser = Mock()
    monkeypatch.setattr("zha_quirk_builder.app.QMessageBox.warning", warning)
    monkeypatch.setattr("zha_quirk_builder.app.QFileDialog.getSaveFileName", chooser)

    window._export_python()

    warning.assert_called_once()
    chooser.assert_not_called()
    assert "Upstream import failed" in window.result.text()


def test_warnings_allow_export_and_remain_visible(
    window: MainWindow, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "zha_quirk_builder.app.validate_with_profile",
        lambda *args: [
            ValidationIssue("warning", "Fractional writes"),
            ValidationIssue("success", "OK"),
        ],
    )
    output = tmp_path / "warning.py"
    monkeypatch.setattr(
        "zha_quirk_builder.app.QFileDialog.getSaveFileName", lambda *args: (str(output), "")
    )

    window._export_python()

    assert output.is_file()
    assert "EXPORTED" in window.result.text()
    assert "WARNING · Fractional writes" in window.result.text()


@pytest.mark.parametrize(
    "bad_attribute",
    [
        {"name": "custom_value", "cluster_id": "0xFC00", "attribute_id": 1, "data_type": "uint8"},
        {"name": "custom_value", "cluster_id": 0xFC00, "attribute_id": 1, "data_type": "unknown"},
    ],
)
def test_invalid_import_keeps_current_project(
    window: MainWindow, tmp_path: Path, monkeypatch, bad_attribute: dict[str, object]
) -> None:
    original = window.project
    source = tmp_path / "invalid.json"
    source.write_text(
        json.dumps(
            {
                "manufacturer": "Review",
                "model": "Invalid",
                "attributes": [bad_attribute],
            }
        )
    )
    monkeypatch.setattr(
        "zha_quirk_builder.app.QFileDialog.getOpenFileName", lambda *args: (str(source), "")
    )
    error = Mock()
    monkeypatch.setattr("zha_quirk_builder.app.QMessageBox.critical", error)

    window._import_project()

    error.assert_called_once()
    assert window.project is original


def test_standard_cluster_dialog_defaults_to_native_onoff_and_validates_ids(window, qtbot) -> None:
    dialog = ClusterDialog(window)
    qtbot.addWidget(dialog)
    assert dialog.value() == ClusterSpec(6)
    dialog.cluster_id.setCurrentText("0xFC00")
    with pytest.raises(ValueError, match="known standard cluster"):
        dialog.value()

    dialog.cluster_id.setCurrentText("0x0006")
    dialog.endpoint_id.setValue(2)
    dialog.cluster_type.setCurrentIndex(dialog.cluster_type.findData("client"))
    dialog.action.setCurrentIndex(dialog.action.findData("replace"))
    dialog.skip_reporting.setChecked(True)
    dialog.skip_binding.setChecked(True)
    assert dialog.value() == ClusterSpec(
        6,
        endpoint_id=2,
        cluster_type="client",
        action="replace",
        skip_reporting=True,
        skip_binding=True,
    )


def test_standard_cluster_add_edit_remove_updates_preview(window, monkeypatch) -> None:
    window._load_project(QuirkProject("Example", "OnOff"))
    monkeypatch.setattr(ClusterDialog, "exec", lambda self: QDialog.Accepted)

    window._add_cluster()

    assert window._current_project().clusters == [ClusterSpec(6)]
    assert window.cluster_table.rowCount() == 1
    assert "OnOff" in window.cluster_table.item(0, 0).text()
    assert ".adds(OnOff, endpoint_id=1)" in window.code.toPlainText()
    assert window.cluster_table.item(0, 4).text() == "Default"

    window.cluster_table.selectRow(0)
    monkeypatch.setattr(
        ClusterDialog, "value", lambda self: ClusterSpec(6, endpoint_id=2, action="replace")
    )
    window._edit_cluster()
    assert ".replaces(OnOff, endpoint_id=2)" in window.code.toPlainText()
    assert ".adds(" not in window.code.toPlainText()

    window._remove_cluster()
    assert window._current_project().clusters == []
    assert window.cluster_table.rowCount() == 0
    assert window.code.toPlainText() == ""


def test_cluster_and_skip_options_are_saved_reloaded_and_exported(
    window, tmp_path, monkeypatch
) -> None:
    project = QuirkProject(
        "Example",
        "OnOff",
        clusters=[
            ClusterSpec(6, endpoint_id=2, action="replace", skip_reporting=True, skip_binding=True)
        ],
    )
    window._load_project(project)
    assert window.cluster_table.item(0, 4).text() == "Skip setup"
    assert window.cluster_table.item(0, 5).text() == "Skip"
    assert "async def bind(" in window.code.toPlainText()
    assert "async def _configure_reporting" in window.code.toPlainText()
    assert ".skip_configuration(" not in window.code.toPlainText()

    saved = tmp_path / "onoff.json"
    monkeypatch.setattr(
        "zha_quirk_builder.app.QFileDialog.getSaveFileName", lambda *args: (str(saved), "")
    )
    window._save_project()
    assert QuirkProject.from_dict(json.loads(saved.read_text())) == project
    window._load_project(QuirkProject("Example", "Other"))
    monkeypatch.setattr(
        "zha_quirk_builder.app.QFileDialog.getOpenFileName", lambda *args: (str(saved), "")
    )
    window._import_project()
    assert window._current_project() == project
    assert window.cluster_table.rowCount() == 1

    output = tmp_path / "onoff.py"
    validator = Mock(return_value=[ValidationIssue("success", "Imported")])
    monkeypatch.setattr("zha_quirk_builder.app.validate_with_profile", validator)
    monkeypatch.setattr(
        "zha_quirk_builder.app.QFileDialog.getSaveFileName", lambda *args: (str(output), "")
    )
    window._export_python()
    assert validator.call_args.args[0] == project
    source = output.read_text()
    assert ".replaces(OnoffCluster0006Endpoint2, endpoint_id=2)" in source
    assert "async def _configure_reporting" in source
    assert "async def bind(" in source
    assert ".skip_configuration(" not in source
    assert ".switch(" not in source

    window.project.clusters[0].skip_reporting = False
    window.project.clusters[0].skip_binding = False
    window._refresh_cluster_table()
    window._generate()
    assert "async def _configure_reporting" not in window.code.toPlainText()
    assert "async def bind(" not in window.code.toPlainText()
    assert ".replaces(OnOff, endpoint_id=2)" in window.code.toPlainText()
    assert window.cluster_table.item(0, 4).text() == "Default"


def test_hub_export_saves_yaml_and_shows_warnings(
    window: MainWindow, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("zha_quirk_builder.hub_dialog.find_zdefc", lambda: None)
    output = tmp_path / "efekta.yaml"
    monkeypatch.setattr(
        "zha_quirk_builder.hub_dialog.QFileDialog.getSaveFileName",
        lambda *args: (str(output), ""),
    )
    monkeypatch.setattr(HubExportDialog, "exec", lambda dialog: dialog._save() or 0)

    window._export_hub()

    text = output.read_text(encoding="utf-8")
    assert "id: user/efekta-efekta_iaq3" in text
    assert "zcl: {cluster: 0x0402, attr: 0x0000, type: i16}" in text
    assert "EXPORTED zigbee-rs-hub definition" in window.result.text()
    assert "manufacturer code" in window.result.text()


def test_hub_export_dialog_blocks_invalid_projects_and_uploads_compiled_cbor(
    window: MainWindow, qtbot, monkeypatch
) -> None:
    invalid = QuirkProject(manufacturer="Example", model="", attributes=[])
    dialog = HubExportDialog(window, invalid)
    qtbot.addWidget(dialog)
    assert not dialog.save_button.isEnabled()
    assert not dialog.upload_button.isEnabled()
    assert "ERROR" in dialog.status.text()

    monkeypatch.setattr("zha_quirk_builder.hub_dialog.find_zdefc", lambda: "zdefc")
    monkeypatch.setattr(
        "zha_quirk_builder.hub_dialog.compile_with_zdefc",
        lambda text, executable: ZdefcResult(b"\xa0", "definition.yaml: 1 B"),
    )
    uploads = []

    def upload(address, token, cbor, source):
        uploads.append((address, token, cbor, source))
        return {"id": "user/example", "matches": ["zb:0011223344556677"], "resolution": []}

    monkeypatch.setattr("zha_quirk_builder.hub_dialog.upload_definition", upload)

    def accept(upload_dialog) -> int:
        upload_dialog.address.setText("hub.local")
        upload_dialog.token.setText("secret")
        return QDialog.Accepted

    monkeypatch.setattr(HubUploadDialog, "exec", accept)
    information = Mock()
    monkeypatch.setattr("zha_quirk_builder.hub_dialog.QMessageBox.information", information)
    dialog = HubExportDialog(window, window._current_project())
    qtbot.addWidget(dialog)
    dialog.revision.setValue(3)

    assert dialog.upload_button.isEnabled()
    assert "zdefc: definition.yaml" in dialog.status.text()
    assert "WARNINGS (1)" == dialog.warnings_title.text()
    dialog._upload()

    assert uploads[0][:3] == ("hub.local", "secret", b"\xa0")
    assert "revision: 3" in uploads[0][3]
    information.assert_called_once()
    assert "1 paired device" in dialog.status.text()
