import base64
import hashlib
import json
import os
import re
import subprocess
import threading
from importlib import resources
from pathlib import Path

import pytest
import yaml

from zha_quirk_builder.hub_export import (
    Hex,
    ZdefcError,
    build_definition,
    compile_with_zdefc,
    emit_yaml,
    export_hub_definition,
    find_zdefc,
    hub_schema_pin,
    schema_errors,
)
from zha_quirk_builder.hub_upload import (
    HubUploadError,
    hub_api_url,
    upload_definition,
    upload_request,
)
from zha_quirk_builder.model import AttributeSpec, ClusterSpec, QuirkProject

GOLDEN = Path(__file__).parent / "golden" / "hub"
PROJECTS = sorted(GOLDEN.glob("*.json"))


def load_project(path: Path) -> QuirkProject:
    return QuirkProject.from_dict(json.loads(path.read_text(encoding="utf-8")))


def zdefc_or_skip() -> str:
    executable = find_zdefc()
    if executable is None:
        if os.environ.get("REQUIRE_ZDEFC"):
            pytest.fail("REQUIRE_ZDEFC is set but zdefc was not found")
        pytest.skip("zdefc not installed (set ZDEFC or put it on PATH)")
    return executable


@pytest.mark.parametrize("path", PROJECTS, ids=lambda path: path.stem)
def test_export_matches_golden_yaml(path: Path) -> None:
    export = export_hub_definition(load_project(path))

    assert export.errors == []
    golden = path.with_suffix(".yaml")
    if os.environ.get("UPDATE_GOLDENS"):
        golden.write_text(export.yaml, encoding="utf-8")
    assert export.yaml == golden.read_text(encoding="utf-8")

    # The YAML text means exactly the validated definition.
    def as_json(value):
        return json.loads(json.dumps(value))

    assert as_json(yaml.safe_load(export.yaml)) == as_json(export.definition)


@pytest.mark.parametrize("path", PROJECTS, ids=lambda path: path.stem)
def test_golden_yaml_compiles_with_zdefc(path: Path, tmp_path: Path) -> None:
    executable = zdefc_or_skip()
    text = path.with_suffix(".yaml").read_text(encoding="utf-8")

    result = compile_with_zdefc(text, executable)

    assert "definition.yaml" in result.summary
    cbor = tmp_path / "definition.cbor"
    cbor.write_bytes(result.cbor)
    decompiled = subprocess.run(
        [executable, "decompile", str(cbor), "--format", "yaml"],
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    # What the hub stores means the same as the exported YAML.
    assert yaml.safe_load(decompiled) == yaml.safe_load(text)


def test_zdefc_errors_are_reported() -> None:
    executable = zdefc_or_skip()

    with pytest.raises(ZdefcError, match="definition.yaml"):
        compile_with_zdefc("zdef: 1\nid: user/x-y\nrevision: 1\n", executable)


def test_bundled_schema_matches_its_pin() -> None:
    schema = resources.files("zha_quirk_builder").joinpath("hub_schema/zdef-v1.schema.json")
    pin = hub_schema_pin()

    assert hashlib.sha256(schema.read_bytes()).hexdigest() == pin["sha256"]
    assert len(pin["commit"]) == 40


def test_schema_rejects_what_the_hub_rejects() -> None:
    definition, _ = build_definition(load_project(GOLDEN / "switch.json"))
    definition["entities"][0]["platform"] = "toggle"
    definition["id"] = "User/Upper"

    errors = schema_errors(definition)

    assert any("entities/0/platform" in error for error in errors)
    assert any(error.startswith("hub schema: id:") for error in errors)


def test_invalid_project_is_not_exported() -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="",
        attributes=[AttributeSpec("value", 0xFC00, 1, "uint8", entity_kind="sensor")],
    )

    export = export_hub_definition(project)

    assert export.yaml == ""
    assert "Model is required." in export.errors


def test_project_without_hub_equivalent_is_not_exported() -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="Remote",
        clusters=[ClusterSpec(0x0006, cluster_type="client", action="replace", skip_binding=True)],
    )

    export = export_hub_definition(project)

    assert any("Nothing to export" in error for error in export.errors)
    assert any("output clusters" in warning for warning in export.warnings)


def test_custom_definition_id_and_revision() -> None:
    export = export_hub_definition(
        load_project(GOLDEN / "switch.json"), definition_id="user/my-relay", revision=7
    )

    assert export.definition["id"] == "user/my-relay"
    assert export.definition["revision"] == 7


def test_colliding_entity_keys_are_made_unique() -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="Sensor",
        attributes=[
            AttributeSpec(
                "a",
                0xFC00,
                1,
                "uint8",
                manufacturer_code=0x1234,
                entity_kind="sensor",
                translation_key="level-1",
            ),
            AttributeSpec(
                "b",
                0xFC00,
                2,
                "uint8",
                manufacturer_code=0x1234,
                entity_kind="sensor",
                translation_key="level_1",
            ),
        ],
    )

    export = export_hub_definition(project)

    assert [entity["key"] for entity in export.definition["entities"]] == [
        "level_1",
        "level_1_fc00_0002",
    ]
    assert any("already used" in warning for warning in export.warnings)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("on", '"on"'),
        ("No", '"No"'),
        ("null", '"null"'),
        ("0x10", '"0x10"'),
        ("123", '"123"'),
        ("_TZE200_abc", "_TZE200_abc"),
        ("SP 120", '"SP 120"'),
        ("a: b", '"a: b"'),
        (0.00001, "0.00001"),
        (1e20, "100000000000000000000.0"),
        (-0.5, "-0.5"),
        (Hex(0x1002), "0x1002"),
        (Hex(0x5, 2), "0x05"),
    ],
)
def test_yaml_scalars_stay_in_the_strict_subset(value, text) -> None:
    assert emit_yaml({"value": value}) == f"value: {text}\n"
    assert yaml.safe_load(emit_yaml({"value": value}))["value"] == value


@pytest.mark.parametrize(
    ("address", "url"),
    [
        ("192.0.2.10", "ws://192.0.2.10/api"),
        ("hub.local:8080", "ws://hub.local:8080/api"),
        ("http://hub.local/", "ws://hub.local/api"),
        ("https://hub.local", "wss://hub.local/api"),
        ("ws://hub.local/custom", "ws://hub.local/custom"),
    ],
)
def test_hub_api_url(address: str, url: str) -> None:
    assert hub_api_url(address) == url


def test_upload_request_drops_source_that_does_not_fit() -> None:
    assert upload_request(b"\xa0", "x" * 9000).keys() == {"id", "type", "cbor"}
    assert upload_request(b"\xa0", "zdef: 1\n")["source"] == "zdef: 1\n"
    with pytest.raises(HubUploadError, match="frame"):
        upload_request(b"\x00" * 13000, None)


def serve_hub(handler):
    from websockets.sync.server import serve

    server = serve(handler, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"127.0.0.1:{server.socket.getsockname()[1]}"


def test_upload_definition_over_websocket() -> None:
    frames = []

    def handler(websocket) -> None:
        websocket.send(
            json.dumps({"type": "auth_required", "hub": "zrs-hub", "api_version": "1.13"})
        )
        frames.append(json.loads(websocket.recv()))
        websocket.send(
            json.dumps(
                {
                    "type": "auth_ok",
                    "hub": "zrs-hub",
                    "api_version": "1.13",
                    "zdef_versions": [1],
                    "features": [],
                }
            )
        )
        request = json.loads(websocket.recv())
        frames.append(request)
        websocket.send(json.dumps({"id": 0, "type": "event", "seq": 1, "event": {}}))
        websocket.send(
            json.dumps(
                {
                    "id": request["id"],
                    "type": "result",
                    "success": True,
                    "result": {"id": "user/example-relay", "matches": ["zb:0"], "resolution": []},
                }
            )
        )

    server, address = serve_hub(handler)
    try:
        result = upload_definition(address, "secret", b"\xa1\x00\x01", "zdef: 1\n", timeout=5)
    finally:
        server.shutdown()

    assert result["id"] == "user/example-relay"
    assert frames[0] == {"type": "auth", "token": "secret"}
    assert frames[1]["type"] == "definitions/upload"
    assert base64.b64decode(frames[1]["cbor"]) == b"\xa1\x00\x01"
    assert frames[1]["source_format"] == "yaml"


def test_upload_reports_rejected_token_and_refused_definition() -> None:
    def rejecting(websocket) -> None:
        websocket.send(json.dumps({"type": "auth_required", "hub": "h", "api_version": "1.13"}))
        websocket.recv()
        websocket.send(json.dumps({"type": "auth_invalid", "message": "bad token"}))

    def refusing(websocket) -> None:
        websocket.send(json.dumps({"type": "auth_required", "hub": "h", "api_version": "1.13"}))
        websocket.recv()
        websocket.send(
            json.dumps(
                {
                    "type": "auth_ok",
                    "hub": "h",
                    "api_version": "1.13",
                    "zdef_versions": [1],
                    "features": [],
                }
            )
        )
        request = json.loads(websocket.recv())
        websocket.send(
            json.dumps(
                {
                    "id": request["id"],
                    "type": "result",
                    "success": False,
                    "error": {"code": "verification_failed", "message": "bad cbor"},
                }
            )
        )

    for handler, message in ((rejecting, "token"), (refusing, "verification_failed: bad cbor")):
        server, address = serve_hub(handler)
        try:
            with pytest.raises(HubUploadError, match=message):
                upload_definition(address, "secret", b"\xa0", timeout=5)
        finally:
            server.shutdown()


def offset_number(**changes) -> AttributeSpec:
    values = {
        "name": "temperature_calibration",
        "cluster_id": 0x0402,
        "attribute_id": 0xF010,
        "data_type": "int16",
        "manufacturer_specific": False,
        "entity_kind": "number",
        "device_class": "temperature",
        "unit": "°C",
        "min_value": -10,
        "max_value": 10,
        "step": 0.1,
        "divisor": 10,
    }
    return AttributeSpec(**{**values, **changes})


def temperature_sensor(**changes) -> AttributeSpec:
    values = {
        "name": "measured_value",
        "cluster_id": 0x0402,
        "attribute_id": 0x0000,
        "data_type": "int16",
        "access": "rp",
        "manufacturer_specific": False,
        "define_attribute": False,
        "entity_kind": "sensor",
        "device_class": "temperature",
        "unit": "°C",
        "divisor": 100,
    }
    return AttributeSpec(**{**values, **changes})


def test_builtin_key_of_another_attribute_is_not_reused() -> None:
    project = QuirkProject("Example", "Sensor", attributes=[offset_number()])

    definition, warnings = build_definition(project)

    assert definition["entities"][0]["key"] == "temperature_calibration"
    assert any("built-in hub entity of another attribute" in warning for warning in warnings)


def test_builtin_key_is_reused_for_its_own_attribute_with_hub_default_reporting() -> None:
    project = QuirkProject("Example", "Sensor", attributes=[temperature_sensor()])

    definition, warnings = build_definition(project)

    entity = definition["entities"][0]
    assert entity["key"] == "temperature"
    assert entity["report"] == [30, 900, 50]
    assert any("hub's default [30, 900, 50]" in warning for warning in warnings)


def test_explicit_or_skipped_reporting_wins_over_hub_default() -> None:
    explicit = QuirkProject(
        "Example",
        "Sensor",
        attributes=[
            temperature_sensor(
                reporting_min_interval=10, reporting_max_interval=60, reporting_change=5
            )
        ],
    )
    skipped = QuirkProject(
        "Example",
        "Sensor",
        attributes=[temperature_sensor()],
        clusters=[ClusterSpec(0x0402, action="replace", skip_reporting=True)],
    )

    assert build_definition(explicit)[0]["entities"][0]["report"] == [10, 60, 5]
    assert build_definition(skipped)[0]["entities"][0]["report"] == "off"


def test_replaced_default_entity_keeps_hub_default_reporting() -> None:
    project = QuirkProject(
        "Example",
        "Sensor",
        attributes=[
            AttributeSpec(
                "battery_percentage_remaining",
                0x0001,
                0x0021,
                "uint8",
                access="rp",
                manufacturer_specific=False,
                define_attribute=False,
                replace_default_entity=True,
                entity_kind="sensor",
                translation_key="battery_level",
                divisor=2,
            )
        ],
    )

    definition, _ = build_definition(project)

    assert definition["generic"] == {"exclude": ["battery"]}
    assert definition["entities"][0]["report"] == [3600, 21600, 2]


def test_renamed_entity_does_not_stop_exclude_or_reporting_patch() -> None:
    project = QuirkProject(
        "Example",
        "Sensor",
        attributes=[offset_number(replace_default_entity=True)],
        clusters=[ClusterSpec(0x0405, action="replace", skip_reporting=True)],
    )
    humidity = QuirkProject(
        "Example",
        "Sensor",
        attributes=[offset_number(cluster_id=0x0405, device_class="humidity", unit="%")],
        clusters=[ClusterSpec(0x0405, action="replace", skip_reporting=True)],
    )

    assert build_definition(project)[0]["generic"]["exclude"] == ["temperature"]
    assert build_definition(humidity)[0]["generic"]["patch"] == {"humidity": {"report": "off"}}


def test_builtin_tables_match_the_pinned_hub_source() -> None:
    """HUB_SOURCE: a zigbee-rs-hub checkout at the commit of pin.json (CI)."""
    root = os.environ.get("HUB_SOURCE")
    if not root:
        if os.environ.get("REQUIRE_HUB_SOURCE"):
            pytest.fail("REQUIRE_HUB_SOURCE is set but HUB_SOURCE is not")
        pytest.skip("HUB_SOURCE not set")
    from zha_quirk_builder.hub_export import (
        _CONCENTRATION_KEYS,
        GENERIC_KEYS,
        HUB_REPORTING_DEFAULTS,
    )

    source = Path(root) / "crates" / "hub-devices" / "src"
    zcl = (source / "zcl" / "mod.rs").read_text(encoding="utf-8")
    block = zcl[zcl.index("pub mod cluster") :]
    block = block[: block.index("\n}\n")]
    clusters = {
        name: int(value, 16)
        for name, value in re.findall(r"pub const (\w+): u16 = (0x[0-9A-Fa-f]+);", block)
    }
    reporting = (source / "reporting.rs").read_text(encoding="utf-8")
    table = reporting[reporting.index("pub const CLASSES") :]
    rows = re.findall(
        r'class\(\s*"\w+",\s*&\[(.*?)\],\s*cfg\((\d+),\s*(\d+),\s*(None|Some\(([\d._]+)\))\)',
        table,
        re.DOTALL,
    )
    assert len(rows) > 20
    for attrs, minimum, maximum, _, change in rows:
        expected_change = float(change.replace("_", "")) if change else None
        for cluster, attr in re.findall(r"\(cl::(\w+),\s*(0x[0-9A-Fa-f]+|\d+),", attrs):
            key = (clusters[cluster], int(attr, 0))
            assert HUB_REPORTING_DEFAULTS[key] == (int(minimum), int(maximum), expected_change)

    generic = (source / "generic.rs").read_text(encoding="utf-8")
    concentration = {
        int(cluster, 16): key
        for cluster, key in re.findall(r'(0x04[0-9A-F]{2}) => \("(\w+)"', generic)
    }
    assert concentration == _CONCENTRATION_KEYS
    literal_keys = set(re.findall(r'(?:EntityDef::new|sensor)\(\s*"(\w+)"', generic))
    assert literal_keys <= GENERIC_KEYS
