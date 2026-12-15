from __future__ import annotations

import keyword
import re
from collections import defaultdict

from zigpy.zcl import Cluster

from zha_quirk_builder.model import ZIGPY_TYPES, AttributeSpec, QuirkProject

DEVICE_CLASS_ENTITY_KINDS = frozenset({"sensor", "number", "binary_sensor"})


def python_identifier(value: str, fallback: str = "attribute") -> str:
    identifier = re.sub(r"\W+", "_", value.strip().lower()).strip("_")
    if not identifier:
        identifier = fallback
    if identifier[0].isdigit():
        identifier = f"attr_{identifier}"
    if keyword.iskeyword(identifier):
        identifier = f"{identifier}_value"
    return identifier


def class_identifier(
    project: QuirkProject,
    cluster_id: int,
    endpoint_id: int,
    cluster_type: str = "server",
) -> str:
    model = re.sub(r"[^A-Za-z0-9]+", " ", project.model).title().replace(" ", "")
    if not model or model[0].isdigit():
        model = f"Device{model}"
    direction = "Client" if cluster_type == "client" else ""
    return f"{model}Cluster{cluster_id:04X}Endpoint{endpoint_id}{direction}"


def enum_class_identifier(attribute: AttributeSpec) -> str:
    if attribute.enum_class:
        return attribute.enum_class
    name = re.sub(r"[^A-Za-z0-9]+", " ", attribute.name).title().replace(" ", "")
    return f"{name}Enum"


def standard_cluster_class(cluster_id: int) -> type[Cluster] | None:
    return Cluster._registry.get(cluster_id)


def standard_cluster_choices() -> tuple[tuple[int, str], ...]:
    return tuple(
        (cluster_id, cluster_class.__name__)
        for cluster_id, cluster_class in sorted(Cluster._registry.items())
    )


def entity_translation_key(attribute: AttributeSpec) -> str:
    if attribute.translation_key:
        return attribute.translation_key
    if attribute.entity_kind in DEVICE_CLASS_ENTITY_KINDS and attribute.device_class:
        return ""
    return attribute.name


def entity_unique_id_suffix(attribute: AttributeSpec) -> str:
    return entity_translation_key(attribute) or attribute.device_class or attribute.name


def number_multiplier(attribute: AttributeSpec) -> float | int:
    multiplier = attribute.multiplier if attribute.multiplier is not None else 1
    return multiplier / attribute.divisor if attribute.divisor is not None else multiplier


def reserved_enum_names(project: QuirkProject) -> set[str]:
    names = {
        "t",
        "IntEnum",
        "CustomCluster",
        "BaseAttributeDefs",
        "ZCLAttributeDef",
        "QuirkBuilder",
        "ReportingConfig",
        "ClusterType",
        "round",
        "foundation",
    }
    for attribute in project.attributes:
        cluster_class = standard_cluster_class(attribute.cluster_id)
        if cluster_class is not None:
            names.add(cluster_class.__name__)
        if attribute.define_attribute:
            names.add(
                class_identifier(
                    project, attribute.cluster_id, attribute.endpoint_id, attribute.cluster_type
                )
            )
    for cluster in project.clusters:
        cluster_class = standard_cluster_class(cluster.cluster_id)
        if cluster_class is not None:
            names.add(cluster_class.__name__)
        if cluster.skip_reporting or cluster.skip_binding:
            names.add(
                class_identifier(
                    project, cluster.cluster_id, cluster.endpoint_id, cluster.cluster_type
                )
            )
    return names


def _value_argument(name: str, value: object | None) -> str | None:
    if value is None or value == "":
        return None
    return f"{name}={value!r}"


def _entity_lines(attribute: AttributeSpec) -> list[str]:
    arguments = [repr(attribute.name)]
    if attribute.entity_kind == "enum":
        arguments.append(enum_class_identifier(attribute))
    arguments.extend(
        [
            f"cluster_id=0x{attribute.cluster_id:04X}",
        ]
    )
    if attribute.cluster_type == "client":
        arguments.append("cluster_type=ClusterType.Client")
    arguments.append(f"endpoint_id={attribute.endpoint_id}")
    for name, value in (
        ("translation_key", entity_translation_key(attribute)),
        ("fallback_name", attribute.fallback_name or attribute.name.replace("_", " ").title()),
        ("unique_id_suffix", entity_unique_id_suffix(attribute)),
    ):
        argument = _value_argument(name, value)
        if argument:
            arguments.append(argument)

    if attribute.entity_kind in DEVICE_CLASS_ENTITY_KINDS:
        argument = _value_argument("device_class", attribute.device_class)
        if argument:
            arguments.append(argument)
    if attribute.entity_kind in {"sensor", "number"}:
        argument = _value_argument("unit", attribute.unit)
        if argument:
            arguments.append(argument)
    if attribute.entity_kind == "sensor":
        if attribute.round_digits is not None:
            value_expression = "value"
            if attribute.multiplier is not None:
                value_expression = f"value * {attribute.multiplier}"
            if attribute.divisor is not None:
                value_expression = f"({value_expression}) / {attribute.divisor}"
            arguments.append(
                f"attribute_converter=lambda value: round({value_expression}, "
                f"{attribute.round_digits})"
            )
        else:
            for name, value in (
                ("divisor", attribute.divisor),
                ("multiplier", attribute.multiplier),
            ):
                argument = _value_argument(name, value)
                if argument:
                    arguments.append(argument)
        argument = _value_argument("state_class", attribute.state_class)
        if argument:
            arguments.append(argument)
    if attribute.entity_kind == "number":
        effective_multiplier = number_multiplier(attribute)
        argument = _value_argument("multiplier", effective_multiplier)
        if argument and effective_multiplier != 1:
            arguments.append(argument)
        for name, value in (
            ("min_value", attribute.min_value),
            ("max_value", attribute.max_value),
            ("step", attribute.step),
        ):
            argument = _value_argument(name, value)
            if argument:
                arguments.append(argument)
    if attribute.reporting_min_interval is not None:
        arguments.append(
            "reporting_config=ReportingConfig(\n"
            f"                min_interval={attribute.reporting_min_interval},\n"
            f"                max_interval={attribute.reporting_max_interval},\n"
            f"                reportable_change={attribute.reporting_change},\n"
            "            )"
        )

    body = ",\n            ".join(arguments)
    return [f"    .{attribute.entity_kind}(", f"        {body},", "    )"]


def generate_quirk(project: QuirkProject) -> str:
    explicit_clusters = {
        (cluster.cluster_id, cluster.endpoint_id, cluster.cluster_type): cluster
        for cluster in project.clusters
    }
    grouped: dict[tuple[int, int, str], list[AttributeSpec]] = defaultdict(list)
    for attribute in project.attributes:
        if attribute.define_attribute:
            grouped[(attribute.cluster_id, attribute.endpoint_id, attribute.cluster_type)].append(
                attribute
            )
    for key, cluster in explicit_clusters.items():
        if cluster.skip_reporting or cluster.skip_binding:
            grouped.setdefault(key, [])
    direct_client_replacements = {
        (attribute.cluster_id, attribute.endpoint_id)
        for attribute in project.attributes
        if (
            not attribute.define_attribute
            and attribute.cluster_type == "client"
            and standard_cluster_class(attribute.cluster_id) is not None
            and (attribute.cluster_id, attribute.endpoint_id, attribute.cluster_type) not in grouped
            and (attribute.cluster_id, attribute.endpoint_id, attribute.cluster_type)
            not in explicit_clusters
        )
    }

    lines = [
        f'"""ZHA quirk for {project.manufacturer} {project.model}."""',
        "",
        "import zigpy.types as t",
    ]
    if any(attribute.entity_kind == "enum" for attribute in project.attributes):
        lines.append("from enum import IntEnum")
    if any(item.cluster_type == "client" for item in (*project.attributes, *project.clusters)):
        lines.append("from zigpy.zcl import ClusterType")
    cluster_imports: dict[str, set[str]] = defaultdict(set)
    for cluster_id, _endpoint_id, _cluster_type in grouped:
        cluster_class = standard_cluster_class(cluster_id)
        if cluster_class is not None:
            cluster_imports[cluster_class.__module__].add(cluster_class.__name__)
    for cluster_id, _endpoint_id in direct_client_replacements:
        cluster_class = standard_cluster_class(cluster_id)
        if cluster_class is not None:
            cluster_imports[cluster_class.__module__].add(cluster_class.__name__)
    for cluster in project.clusters:
        cluster_class = standard_cluster_class(cluster.cluster_id)
        if cluster_class is not None:
            cluster_imports[cluster_class.__module__].add(cluster_class.__name__)
    if grouped:
        lines.append("from zhaquirks.clusters import CustomCluster")
        if any(grouped.values()):
            lines.append("from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef")
    if any(cluster.skip_reporting or cluster.skip_binding for cluster in project.clusters):
        lines.append("from zigpy.zcl import foundation")
    for module, class_names in sorted(cluster_imports.items()):
        lines.append(f"from {module} import {', '.join(sorted(class_names))}")
    builder_imports = ["QuirkBuilder"]
    if any(attribute.reporting_min_interval is not None for attribute in project.attributes):
        builder_imports.append("ReportingConfig")
    lines.extend([f"from zhaquirks.builder import {', '.join(builder_imports)}", ""])

    enum_classes: dict[str, AttributeSpec] = {}
    for attribute in project.attributes:
        if attribute.entity_kind == "enum":
            enum_classes.setdefault(enum_class_identifier(attribute), attribute)
    for enum_class, attribute in enum_classes.items():
        lines.append(f"class {enum_class}(IntEnum):")
        if attribute.enum_values:
            for name, value in attribute.enum_values.items():
                lines.append(f"    {name} = {value}")
        else:
            lines.append("    pass")
        lines.append("")

    for (cluster_id, endpoint_id, cluster_type), attributes in sorted(grouped.items()):
        class_name = class_identifier(project, cluster_id, endpoint_id, cluster_type)
        cluster_class = standard_cluster_class(cluster_id)
        base_classes = (
            f"CustomCluster, {cluster_class.__name__}" if cluster_class else "CustomCluster"
        )
        attribute_defs_base = (
            f"{cluster_class.__name__}.AttributeDefs" if cluster_class else "BaseAttributeDefs"
        )
        lines.extend(
            [
                f"class {class_name}({base_classes}):",
                f"    cluster_id = 0x{cluster_id:04X}",
            ]
        )
        if attributes:
            lines.extend(["", f"    class AttributeDefs({attribute_defs_base}):"])
        for attribute in attributes:
            definition = [
                f"id=0x{attribute.attribute_id:04X}",
                f"type={ZIGPY_TYPES[attribute.data_type]}",
                f"access={attribute.access!r}",
            ]
            if attribute.manufacturer_specific:
                definition.append("is_manufacturer_specific=True")
            if attribute.manufacturer_code is not None:
                definition.append(f"manufacturer_code=0x{attribute.manufacturer_code:04X}")
            lines.append(f"        {attribute.name} = ZCLAttributeDef({', '.join(definition)})")
        explicit = explicit_clusters.get((cluster_id, endpoint_id, cluster_type))
        if explicit is not None and explicit.skip_binding:
            lines.extend(
                [
                    "",
                    "    async def bind(self, **kwargs):",
                    '        """Skip binding only for this cluster."""',
                    '        self.debug("Skipping binding for this cluster")',
                    "        return (foundation.Status.SUCCESS,)",
                ]
            )
        if explicit is not None and explicit.skip_reporting:
            lines.extend(
                [
                    "",
                    "    async def _configure_reporting(self, *args, **kwargs):",
                    '        """Skip reporting setup; preserve reads and commands."""',
                    '        self.debug("Skipping Configure Reporting for this cluster")',
                    '        return (foundation.ConfigureReportingResponse.deserialize(b"\\x00")[0],)',
                ]
            )
        lines.append("")

    lines.extend(["(", f"    QuirkBuilder({project.manufacturer!r}, {project.model!r})"])
    if project.friendly_model or project.friendly_manufacturer:
        arguments = []
        arguments.append(f"model={(project.friendly_model or project.model)!r}")
        arguments.append(
            f"manufacturer={(project.friendly_manufacturer or project.manufacturer)!r}"
        )
        lines.append(f"    .friendly_name({', '.join(arguments)})")

    for key, cluster in sorted(explicit_clusters.items()):
        if key in grouped:
            continue
        cluster_class = standard_cluster_class(cluster.cluster_id)
        arguments = [cluster_class.__name__, f"endpoint_id={cluster.endpoint_id}"]
        if cluster.cluster_type == "client":
            arguments.append("cluster_type=ClusterType.Client")
        method = "adds" if cluster.action == "add" else "replaces"
        lines.append(f"    .{method}({', '.join(arguments)})")
    for cluster_id, endpoint_id, cluster_type in sorted(grouped):
        arguments = [
            class_identifier(project, cluster_id, endpoint_id, cluster_type),
            f"endpoint_id={endpoint_id}",
        ]
        if cluster_type == "client":
            arguments.append("cluster_type=ClusterType.Client")
        explicit = explicit_clusters.get((cluster_id, endpoint_id, cluster_type))
        method = "adds" if explicit is not None and explicit.action == "add" else "replaces"
        lines.append(f"    .{method}({', '.join(arguments)})")
    for cluster_id, endpoint_id in sorted(direct_client_replacements):
        cluster_class = standard_cluster_class(cluster_id)
        lines.append(
            f"    .replaces({cluster_class.__name__}, endpoint_id={endpoint_id}, "
            "cluster_type=ClusterType.Client)"
        )
    replaced_default_entities = {
        (attribute.endpoint_id, attribute.cluster_id, attribute.cluster_type)
        for attribute in project.attributes
        if attribute.replace_default_entity
    }
    for endpoint_id, cluster_id, cluster_type in sorted(replaced_default_entities):
        default_unique_id_suffix = f"{endpoint_id}-{cluster_id}"
        cluster_type_argument = (
            ", cluster_type=ClusterType.Client" if cluster_type == "client" else ""
        )
        lines.append(
            "    .prevent_default_entity_creation("
            f"endpoint_id={endpoint_id}, cluster_id=0x{cluster_id:04X}, "
            f"unique_id_suffix={default_unique_id_suffix!r}"
            f"{cluster_type_argument})"
        )
    for attribute in project.attributes:
        lines.extend(_entity_lines(attribute))
    lines.extend(["    .add_to_registry()", ")", ""])
    return "\n".join(lines)
