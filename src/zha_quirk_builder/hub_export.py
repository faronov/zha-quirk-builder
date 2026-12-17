"""Export a builder project as a zigbee-rs-hub device definition (zdef v1 YAML).

The hub compiles YAML definitions with ``zdefc`` into CBOR and lets users
upload them as user definitions, which take precedence over its catalog
(faronov/zigbee-rs-hub ``docs/device-support.md`` sections 3.3, 6 and 14.4).
Features without a hub equivalent are reported as warnings and left out, so
the exported YAML always validates against the bundled hub schema.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any, Self

from zha_quirk_builder.generator import entity_unique_id_suffix, standard_cluster_class
from zha_quirk_builder.model import AttributeSpec, ClusterSpec, QuirkProject
from zha_quirk_builder.validator import validate_project

HUB_ZCL_TYPES = {
    "bool": "bool",
    "bitmap8": "map8",
    "bitmap16": "map16",
    "enum8": "enum8",
    "enum16": "enum16",
    "string": "str",
    "uint8": "u8",
    "uint16": "u16",
    "uint32": "u32",
    "int8": "i8",
    "int16": "i16",
    "int32": "i32",
    "float": "f32",
}

# Read/write defaults of the hub's platforms (device-support 6.3).
PLATFORM_DEFAULT_ACCESS = {
    "sensor": "rp",
    "binary_sensor": "rp",
    "number": "rwp",
    "select": "rwp",
    "switch": "rwp",
}

SETTING_PLATFORMS = frozenset({"number", "select", "switch"})
DEVICE_CLASS_KINDS = frozenset({"sensor", "number", "binary_sensor"})

_CONCENTRATION_KEYS = {
    0x040C: "carbon_monoxide",
    0x040D: "co2",
    0x040E: "ethylene",
    0x040F: "ethylene_oxide",
    0x0410: "hydrogen",
    0x0411: "hydrogen_sulfide",
    0x0412: "nitric_oxide",
    0x0413: "nitrogen_dioxide",
    0x0414: "oxygen",
    0x0415: "ozone",
    0x0416: "sulfur_dioxide",
    0x042A: "pm25",
    0x042B: "formaldehyde",
    0x042C: "pm1",
    0x042D: "pm10",
    0x042E: "voc",
    0x042F: "radon",
}

# The hub's generic-tier entity a ZHA default entity of the cluster corresponds
# to (device-support 5.1): what "replace default entity" excludes.
GENERIC_PRIMARY_KEYS: dict[int, tuple[str, ...]] = {
    0x0001: ("battery",),
    0x0002: ("device_temperature",),
    0x0003: ("identify",),
    0x0006: ("switch", "light"),
    0x000C: ("analog_input",),
    0x000F: ("binary_input",),
    0x0012: ("multistate_input",),
    0x0101: ("lock",),
    0x0102: ("cover",),
    0x0201: ("thermostat",),
    0x0202: ("fan",),
    0x0400: ("illuminance",),
    0x0402: ("temperature",),
    0x0403: ("pressure",),
    0x0405: ("humidity",),
    0x0406: ("occupancy",),
    0x0408: ("soil_moisture",),
    0x0500: ("motion", "contact", "smoke", "water_leak", "carbon_monoxide", "vibration", "alarm"),
    0x0502: ("siren",),
    0x0702: ("energy",),
    0x0B04: ("power",),
    **{cluster_id: (key,) for cluster_id, key in _CONCENTRATION_KEYS.items()},
}

# Generic entities whose attributes the hub configures reporting for (5.2).
GENERIC_REPORTED_KEYS: dict[int, tuple[str, ...]] = {
    0x0001: ("battery", "battery_voltage"),
    0x0006: ("switch", "light"),
    0x0008: ("light",),
    0x0101: ("lock",),
    0x0102: ("cover",),
    0x0201: ("thermostat", "pi_heating_demand"),
    0x0202: ("fan",),
    0x0300: ("light",),
    0x0400: ("illuminance",),
    0x0402: ("temperature",),
    0x0403: ("pressure",),
    0x0405: ("humidity",),
    0x0406: ("occupancy",),
    0x0408: ("soil_moisture",),
    0x0702: ("energy", "power"),
    0x0B04: ("power", "voltage", "current"),
    **{cluster_id: (key,) for cluster_id, key in _CONCENTRATION_KEYS.items()},
}

# Built-in generic entities that bind one ZCL attribute (hub-devices generic.rs at
# the pinned commit): an exported entity reuses such a key, and so replaces the
# built-in entity on its endpoint, only when it binds the same attribute.
GENERIC_ATTRIBUTE_KEYS: dict[str, frozenset[tuple[int, int]]] = {
    "battery": frozenset({(0x0001, 0x0021)}),
    "battery_voltage": frozenset({(0x0001, 0x0020)}),
    "device_temperature": frozenset({(0x0002, 0x0000)}),
    "power_on_behavior": frozenset({(0x0006, 0x4003)}),
    "on_level": frozenset({(0x0008, 0x0011)}),
    "transition": frozenset({(0x0008, 0x0010)}),
    "analog_input": frozenset({(0x000C, 0x0055)}),
    "binary_input": frozenset({(0x000F, 0x0055)}),
    "multistate_input": frozenset({(0x0012, 0x0055)}),
    "pi_heating_demand": frozenset({(0x0201, 0x0008)}),
    "local_temperature_calibration": frozenset({(0x0201, 0x0010)}),
    "temperature_display_mode": frozenset({(0x0204, 0x0000)}),
    "keypad_lockout": frozenset({(0x0204, 0x0001)}),
    "illuminance": frozenset({(0x0400, 0x0000)}),
    "temperature": frozenset({(0x0402, 0x0000)}),
    "pressure": frozenset({(0x0403, 0x0000)}),
    "humidity": frozenset({(0x0405, 0x0000)}),
    "occupancy": frozenset({(0x0406, 0x0000)}),
    "occupancy_timeout": frozenset({(0x0406, 0x0010)}),
    "soil_moisture": frozenset({(0x0408, 0x0000)}),
    "energy": frozenset({(0x0702, 0x0000)}),
    "power": frozenset({(0x0702, 0x0400), (0x0B04, 0x050B)}),
    "frequency": frozenset({(0x0B04, 0x0300)}),
    "voltage": frozenset({(0x0B04, 0x0505)}),
    "current": frozenset({(0x0B04, 0x0508)}),
    "power_factor": frozenset({(0x0B04, 0x0510)}),
    "last_message_lqi": frozenset({(0x0B05, 0x011C)}),
    "last_message_rssi": frozenset({(0x0B05, 0x011D)}),
    **{key: frozenset({(cluster_id, 0x0000)}) for cluster_id, key in _CONCENTRATION_KEYS.items()},
}

# Built-in keys an attribute entity never reuses: commands, composite entities,
# IAS Zone bits and device-level values.
GENERIC_OTHER_KEYS = frozenset(
    {
        "action",
        "alarm",
        "battery_low",
        "contact",
        "cover",
        "fan",
        "identify",
        "last_seen",
        "light",
        "linkquality",
        "lock",
        "lock_event",
        "motion",
        "rssi",
        "siren",
        "smoke",
        "switch",
        "tamper",
        "thermostat",
        "vibration",
        "water_leak",
    }
)

GENERIC_KEYS = frozenset(GENERIC_ATTRIBUTE_KEYS) | GENERIC_OTHER_KEYS


def _concentration_change(cluster_id: int) -> float:
    if cluster_id in {0x042B, 0x042E}:
        return 0.00000001
    return 0.000025 if cluster_id <= 0x0416 else 1


# The hub's built-in Configure Reporting of generic attributes (device-support
# 5.2; hub-devices generic.rs and reporting.rs CLASSES at the pinned commit):
# (cluster, attribute) -> (min, max, change or None).
HUB_REPORTING_DEFAULTS: dict[tuple[int, int], tuple[int, int, float | None]] = {
    (0x0001, 0x0020): (3600, 21600, 1),
    (0x0001, 0x0021): (3600, 21600, 2),
    (0x0006, 0x0000): (0, 900, None),
    (0x0008, 0x0000): (1, 900, 1),
    (0x0101, 0x0000): (0, 900, None),
    (0x0102, 0x0008): (1, 900, 1),
    (0x0102, 0x0009): (1, 900, 1),
    (0x0201, 0x0000): (30, 900, 10),
    (0x0201, 0x0008): (30, 900, 5),
    (0x0201, 0x0011): (0, 900, 1),
    (0x0201, 0x0012): (0, 900, 1),
    (0x0201, 0x001C): (0, 900, None),
    (0x0201, 0x0029): (0, 900, None),
    (0x0202, 0x0000): (0, 900, None),
    (0x0300, 0x0000): (1, 900, 1),
    (0x0300, 0x0001): (1, 900, 1),
    (0x0300, 0x0003): (1, 900, 1),
    (0x0300, 0x0004): (1, 900, 1),
    (0x0300, 0x0007): (1, 900, 1),
    (0x0400, 0x0000): (30, 900, 500),
    (0x0402, 0x0000): (30, 900, 50),
    (0x0403, 0x0000): (30, 900, 1),
    (0x0405, 0x0000): (30, 900, 100),
    (0x0406, 0x0000): (0, 900, None),
    (0x0408, 0x0000): (30, 900, 100),
    (0x0702, 0x0000): (10, 900, 1),
    (0x0702, 0x0400): (5, 900, 1),
    (0x0B04, 0x0505): (5, 900, 10),
    (0x0B04, 0x0508): (5, 900, 10),
    (0x0B04, 0x050B): (5, 900, 10),
    **{
        (cluster_id, 0x0000): (30, 900, _concentration_change(cluster_id))
        for cluster_id in _CONCENTRATION_KEYS
    },
}

LIGHT_CLUSTERS = frozenset({0x0006, 0x0008, 0x0300})
MAX_SOURCE_BYTES = 8 * 1024


class Hex(int):
    """An integer written as ``0xHHHH`` in YAML (schema-wise a plain integer)."""

    def __new__(cls, value: int, width: int = 4) -> Self:
        instance = super().__new__(cls, value)
        instance.width = width
        return instance


@dataclass(slots=True)
class HubExport:
    definition: dict[str, Any]
    yaml: str
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass(frozen=True, slots=True)
class ZdefcResult:
    cbor: bytes
    summary: str


class ZdefcError(RuntimeError):
    pass


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9._]+", "-", value.strip().lower()).strip("-._")


def default_definition_id(project: QuirkProject) -> str:
    manufacturer = _slug(project.manufacturer) or "device"
    model = _slug(project.model) or "model"
    return f"user/{manufacturer}-{model}"[:64].rstrip("-._/")


def hub_entity_key(attribute: AttributeSpec) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", entity_unique_id_suffix(attribute).lower()).strip("_")
    if not key:
        key = f"attr_{attribute.cluster_id:04x}_{attribute.attribute_id:04x}"
    elif not key[0].isalpha():
        key = f"attr_{key}"
    return key[:64]


@cache
def hub_schema() -> dict[str, Any]:
    text = resources.files("zha_quirk_builder").joinpath("hub_schema/zdef-v1.schema.json")
    return json.loads(text.read_text(encoding="utf-8"))


@cache
def hub_schema_pin() -> dict[str, str]:
    text = resources.files("zha_quirk_builder").joinpath("hub_schema/pin.json")
    return json.loads(text.read_text(encoding="utf-8"))


def _schema_enum(name: str) -> frozenset[str]:
    return frozenset(hub_schema()["$defs"][name]["enum"])


def _state_classes() -> frozenset[str]:
    return frozenset(hub_schema()["$defs"]["entity"]["properties"]["state_class"]["enum"])


def _json_form(value: Any) -> Any:
    """The JSON shape of a definition: integer map keys become strings."""
    if isinstance(value, dict):
        return {str(key): _json_form(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_form(item) for item in value]
    return value


def schema_errors(definition: dict[str, Any]) -> list[str]:
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(hub_schema())
    errors = []
    for error in sorted(
        validator.iter_errors(_json_form(definition)), key=lambda item: list(item.path)
    ):
        path = "/".join(str(part) for part in error.path) or "(root)"
        errors.append(f"hub schema: {path}: {error.message}")
    return errors


def _attribute_label(attribute: AttributeSpec) -> str:
    return (
        f"{attribute.name} (endpoint {attribute.endpoint_id}, "
        f"0x{attribute.cluster_id:04X}/0x{attribute.attribute_id:04X})"
    )


def _cluster_label(cluster: ClusterSpec) -> str:
    cluster_class = standard_cluster_class(cluster.cluster_id)
    name = f" {cluster_class.__name__}" if cluster_class is not None else ""
    direction = "output (client)" if cluster.cluster_type == "client" else "input (server)"
    return (
        f"cluster 0x{cluster.cluster_id:04X}{name} on endpoint {cluster.endpoint_id}, {direction}"
    )


def _read_write(access: str) -> tuple[bool, bool]:
    return "r" in access, "w" in access


def _entity(
    attribute: AttributeSpec,
    key: str,
    skip_reporting: bool,
    default_report: tuple[int, int, float | None] | None,
    warnings: list[str],
) -> dict[str, Any]:
    label = _attribute_label(attribute)
    kind = attribute.entity_kind
    writable = "w" in attribute.access
    if kind == "enum":
        platform = "select" if writable else "sensor"
        if not writable:
            warnings.append(
                f"{label}: read-only enum exported as an enum sensor (a select needs write access)."
            )
    else:
        platform = kind
    entity: dict[str, Any] = {"key": key, "platform": platform}

    if kind == "enum" and platform == "sensor":
        entity["device_class"] = "enum"
    elif kind in DEVICE_CLASS_KINDS and attribute.device_class:
        if attribute.device_class in _schema_enum("device_class"):
            entity["device_class"] = attribute.device_class
        else:
            warnings.append(
                f"{label}: device class {attribute.device_class!r} is not supported by the hub; "
                "left out."
            )
    if kind in {"sensor", "number"} and attribute.unit:
        if attribute.unit in _schema_enum("unit"):
            entity["unit"] = attribute.unit
        else:
            warnings.append(
                f"{label}: unit {attribute.unit!r} is not supported by the hub; left out."
            )
    if kind == "sensor" and attribute.state_class:
        if attribute.state_class in _state_classes():
            entity["state_class"] = attribute.state_class
        else:
            warnings.append(
                f"{label}: state class {attribute.state_class!r} is not supported by the hub; "
                "left out."
            )
    if platform in SETTING_PLATFORMS:
        entity["category"] = "config"
    if attribute.fallback_name:
        entity["name"] = attribute.fallback_name
    elif "device_class" not in entity:
        entity["name"] = attribute.name.replace("_", " ").title()
    entity["ep"] = attribute.endpoint_id

    binding: dict[str, Any] = {
        "cluster": Hex(attribute.cluster_id),
        "attr": Hex(attribute.attribute_id),
        "type": HUB_ZCL_TYPES[attribute.data_type],
    }
    if attribute.manufacturer_code is not None:
        binding["mfr"] = Hex(attribute.manufacturer_code)
    entity["zcl"] = binding

    if kind in {"sensor", "number"}:
        if attribute.multiplier is not None and attribute.multiplier != 1:
            entity["mul"] = attribute.multiplier
        if attribute.divisor is not None and attribute.divisor != 1:
            entity["div"] = attribute.divisor
    if kind == "sensor" and attribute.round_digits is not None:
        entity["precision"] = attribute.round_digits
    if kind == "enum":
        entity["map"] = {
            value: name
            for name, value in sorted(attribute.enum_values.items(), key=lambda item: item[1])
        }
    if kind == "switch" and attribute.data_type != "bool":
        entity["value_on"] = 1
        entity["value_off"] = 0
    if kind == "number":
        for name, value in (
            ("min", attribute.min_value),
            ("max", attribute.max_value),
            ("step", attribute.step),
        ):
            if value is not None:
                entity[name] = value
    if _read_write(attribute.access) != _read_write(PLATFORM_DEFAULT_ACCESS[platform]):
        entity["access"] = attribute.access
    if skip_reporting:
        entity["report"] = "off"
    elif attribute.reporting_min_interval is not None:
        entity["report"] = [
            attribute.reporting_min_interval,
            attribute.reporting_max_interval,
            attribute.reporting_change,
        ]
    elif default_report is not None:
        minimum, maximum, change = default_report
        entity["report"] = [minimum, maximum] + ([change] if change is not None else [])
        warnings.append(
            f"{label}: replaces a built-in hub entity, which configures reporting; the hub "
            "configures it for definition entities only when they ask, so the hub's default "
            f"{_flow(entity['report'])} is exported (ZHA keeps its cluster's default reporting)."
        )
    return entity


def _entity_key(attribute: AttributeSpec, warnings: list[str]) -> tuple[str, bool]:
    """The entity key and whether it deliberately reuses a built-in hub key."""
    key = hub_entity_key(attribute)
    if key not in GENERIC_KEYS:
        return key, False
    binding = (attribute.cluster_id, attribute.attribute_id)
    if binding in GENERIC_ATTRIBUTE_KEYS.get(key, frozenset()):
        return key, True
    unique = re.sub(r"[^a-z0-9]+", "_", attribute.name.lower()).strip("_")
    if not unique or not unique[0].isalpha() or unique in GENERIC_KEYS:
        unique = f"{key[:54]}_{attribute.cluster_id:04x}_{attribute.attribute_id:04x}"
    warnings.append(
        f"{_attribute_label(attribute)}: entity key {key!r} belongs to a built-in hub entity "
        f"of another attribute, which it would replace; exported as {unique[:64]!r}."
    )
    return unique[:64], False


def build_definition(
    project: QuirkProject,
    definition_id: str | None = None,
    revision: int = 1,
) -> tuple[dict[str, Any], list[str]]:
    """Map a project onto a zdef v1 definition; return it with its warnings."""
    warnings: list[str] = []
    clusters = {
        (cluster.endpoint_id, cluster.cluster_id, cluster.cluster_type): cluster
        for cluster in project.clusters
    }
    endpoints = {attribute.endpoint_id for attribute in project.attributes} | {
        cluster.endpoint_id for cluster in project.clusters
    }

    replaced = sorted(
        {
            (attribute.endpoint_id, attribute.cluster_id)
            for attribute in project.attributes
            if attribute.replace_default_entity and attribute.cluster_type == "server"
        }
    )
    entities: list[dict[str, Any]] = []
    keys: set[tuple[int, str]] = set()
    # (endpoint, key) of built-in entities an exported entity replaces.
    takeovers: set[tuple[int, str]] = set()
    without_code: list[str] = []
    for attribute in project.attributes:
        label = _attribute_label(attribute)
        if attribute.cluster_type == "client":
            warnings.append(
                f"{label}: attributes of output (client) clusters have no hub equivalent; skipped."
            )
            continue
        cluster = clusters.get((attribute.endpoint_id, attribute.cluster_id, "server"))
        skip_reporting = cluster is not None and cluster.skip_reporting
        if skip_reporting and attribute.reporting_min_interval is not None:
            warnings.append(
                f"{label}: Configure Reporting is skipped for its cluster; "
                "its reporting settings are not exported."
            )
        key, reuses = _entity_key(attribute, warnings)
        if (attribute.endpoint_id, key) in keys:
            unique = f"{key[:54]}_{attribute.cluster_id:04x}_{attribute.attribute_id:04x}"
            warnings.append(
                f"{label}: entity key {key!r} is already used on endpoint "
                f"{attribute.endpoint_id}; exported as {unique!r}."
            )
            key, reuses = unique, False
        keys.add((attribute.endpoint_id, key))
        if reuses:
            takeovers.add((attribute.endpoint_id, key))
        default_report = None
        if reuses or (attribute.endpoint_id, attribute.cluster_id) in replaced:
            default_report = HUB_REPORTING_DEFAULTS.get(
                (attribute.cluster_id, attribute.attribute_id)
            )
        if attribute.manufacturer_specific and attribute.manufacturer_code is None:
            without_code.append(attribute.name)
        entities.append(_entity(attribute, key, skip_reporting, default_report, warnings))
    if without_code:
        warnings.append(
            "Manufacturer-specific attributes without a manufacturer code ("
            + ", ".join(without_code)
            + "): ZHA sends the device's own manufacturer code, the hub sends exactly the "
            "code of the definition, so these are exported without one. Set the manufacturer "
            "code if the device requires it."
        )

    exclude: list[str] = []
    for endpoint_id, cluster_id in replaced:
        for key in GENERIC_PRIMARY_KEYS.get(cluster_id, ()):
            if (endpoint_id, key) not in takeovers and key not in exclude:
                exclude.append(key)
    if exclude and len(endpoints) > 1:
        warnings.append(
            "Replaced default entities: the hub excludes generic entities by key on every "
            f"endpoint ({', '.join(exclude)}), not on one endpoint as ZHA does."
        )

    patch: dict[str, dict[str, Any]] = {}
    for (endpoint_id, cluster_id, cluster_type), cluster in sorted(clusters.items()):
        label = _cluster_label(cluster)
        if cluster.action == "add":
            warnings.append(
                f"{label}: the hub cannot add a cluster to the device descriptor; "
                "the hub creates no generic entities for it (mapped attributes still work)."
            )
        if cluster_type == "client":
            if cluster.skip_binding:
                warnings.append(
                    f"{label}: the hub binds output clusters whose commands become events; "
                    "skipping that bind has no hub equivalent and is not exported."
                )
            continue
        generic_keys = [
            key
            for key in GENERIC_REPORTED_KEYS.get(cluster_id, ())
            if (endpoint_id, key) not in takeovers and key not in exclude
        ]
        if cluster.skip_reporting:
            for key in generic_keys:
                patch.setdefault(key, {"report": "off"})
            if generic_keys and cluster_id in LIGHT_CLUSTERS and "light" in generic_keys:
                warnings.append(
                    f"{label}: if the device is a light, turning off the generic light's "
                    "reporting turns it off for all its parts (On/Off, level and color)."
                )
            if generic_keys and len(endpoints) > 1:
                warnings.append(
                    f"{label}: the hub patches generic entities by key on every endpoint "
                    f"({', '.join(generic_keys)})."
                )
        elif cluster.skip_binding:
            reported = bool(generic_keys) or any(
                attribute.endpoint_id == cluster.endpoint_id
                and attribute.cluster_id == cluster_id
                and attribute.cluster_type == "server"
                and attribute.reporting_min_interval is not None
                for attribute in project.attributes
            )
            if reported:
                warnings.append(
                    f"{label}: the hub binds a cluster exactly when it configures reporting on "
                    "it, so skipping only the binding has no hub equivalent and is not "
                    "exported. Also skip Configure Reporting to avoid the bind."
                )

    definition: dict[str, Any] = {
        "zdef": 1,
        "id": definition_id or default_definition_id(project),
        "revision": revision,
        "vendor": project.friendly_manufacturer or project.manufacturer,
        "model": project.friendly_model or project.model,
        "match": [{"manufacturer": project.manufacturer, "model": project.model}],
    }
    generic: dict[str, Any] = {}
    if exclude:
        generic["exclude"] = exclude
    if patch:
        generic["patch"] = patch
    if generic:
        definition["generic"] = generic
    if entities:
        definition["entities"] = entities
    return definition, warnings


_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]*")
_YAML_WORDS = frozenset({"y", "n", "yes", "no", "on", "off", "true", "false", "null"})


def _yaml_string(value: str) -> str:
    if _PLAIN.fullmatch(value) and value.lower() not in _YAML_WORDS:
        return value
    return json.dumps(value, ensure_ascii=False)


def _yaml_float(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("non-finite numbers cannot be exported")
    text = format(Decimal(repr(value)), "f")
    return text if "." in text else f"{text}.0"


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Hex):
        return f"0x{int(value):0{value.width}X}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _yaml_float(value)
    if isinstance(value, str):
        return _yaml_string(value)
    raise TypeError(f"cannot export {type(value).__name__}")


def _is_scalar(value: Any) -> bool:
    return not isinstance(value, (dict, list))


def _is_inline(value: Any) -> bool:
    if _is_scalar(value):
        return True
    items = value.values() if isinstance(value, dict) else value
    return all(
        _is_scalar(item) or (isinstance(item, list) and all(map(_is_scalar, item)))
        for item in items
    )


def _flow(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_yaml_scalar(k)}: {_flow(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_flow(item) for item in value) + "]"
    return _yaml_scalar(value)


def _block_map(value: dict[Any, Any], indent: int, out: list[str]) -> None:
    pad = " " * indent
    for key, item in value.items():
        if _is_inline(item):
            out.append(f"{pad}{_yaml_scalar(key)}: {_flow(item)}")
        elif isinstance(item, dict):
            out.append(f"{pad}{_yaml_scalar(key)}:")
            _block_map(item, indent + 2, out)
        else:
            out.append(f"{pad}{_yaml_scalar(key)}:")
            _block_seq(item, indent + 2, out)


def _block_seq(value: list[Any], indent: int, out: list[str]) -> None:
    pad = " " * indent
    for item in value:
        if _is_inline(item):
            out.append(f"{pad}- {_flow(item)}")
        elif isinstance(item, dict):
            lines: list[str] = []
            _block_map(item, indent + 2, lines)
            lines[0] = f"{pad}- {lines[0][indent + 2 :]}"
            out.extend(lines)
        else:
            raise TypeError("nested sequences are not exported")


def emit_yaml(definition: dict[str, Any], comments: list[str] | None = None) -> str:
    """One YAML document in the strict scalar subset ``zdefc`` accepts."""
    out: list[str] = []
    for comment in comments or []:
        wrapped = textwrap.wrap(
            comment,
            88,
            subsequent_indent="  " if comment[:2] == "- " else "",
            break_long_words=False,
            break_on_hyphens=False,
        )
        out.extend(f"# {line}".rstrip() for line in wrapped or [""])
    _block_map(definition, 0, out)
    return "\n".join(out) + "\n"


def export_hub_definition(
    project: QuirkProject,
    definition_id: str | None = None,
    revision: int = 1,
) -> HubExport:
    errors = [issue.message for issue in validate_project(project) if issue.severity == "error"]
    if errors:
        return HubExport({}, "", errors=errors)
    definition, warnings = build_definition(project, definition_id, revision)
    errors = schema_errors(definition)
    if not definition.get("entities") and not definition.get("generic"):
        errors.append(
            "Nothing to export: no mapping or cluster setting has a zigbee-rs-hub equivalent."
        )
    pin = hub_schema_pin()
    comments = [
        f"zigbee-rs-hub device definition for {project.manufacturer} {project.model}.",
        (
            "Exported by ZHA Quirk Builder; validated against the zdef v1 schema of "
            f"{pin['repository']}@{pin['commit'][:12]}."
        ),
        "Upload it as a user definition (web UI: Catalog > Device definitions).",
    ]
    if warnings:
        comments.append("")
        comments.append("Not exported (no hub equivalent) or changed:")
        comments.extend(f"- {warning}" for warning in warnings)
    return HubExport(definition, emit_yaml(definition, comments), warnings, errors)


def find_zdefc() -> str | None:
    """The ``zdefc`` executable: ``$ZDEFC``, ``PATH`` or ``~/.cargo/bin``."""
    configured = os.environ.get("ZDEFC")
    if configured:
        return configured if Path(configured).is_file() else None
    found = shutil.which("zdefc")
    if found:
        return found
    cargo = Path.home() / ".cargo" / "bin" / ("zdefc.exe" if os.name == "nt" else "zdefc")
    return str(cargo) if cargo.is_file() else None


def compile_with_zdefc(yaml_text: str, executable: str, timeout: float = 30) -> ZdefcResult:
    """Compile YAML to the hub's CBOR with ``zdefc compile``."""
    with tempfile.TemporaryDirectory(prefix="zqb-zdef-") as directory:
        source = Path(directory) / "definition.yaml"
        source.write_text(yaml_text, encoding="utf-8")
        try:
            completed = subprocess.run(
                [executable, "compile", str(source), "--format", "yaml"],
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ZdefcError(f"zdefc could not run: {error}") from error
    stderr = completed.stderr.decode("utf-8", "replace").strip()
    if completed.returncode != 0 or not completed.stdout:
        raise ZdefcError(stderr.replace(str(source), "definition.yaml") or "zdefc failed")
    return ZdefcResult(completed.stdout, stderr.replace(str(source), "definition.yaml"))
