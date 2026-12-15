import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from zha.application.platforms.switch import Switch
from zha.quirks import DeviceRegistry
from zha.zigbee.cluster_config import (
    AggregatedAttrConfig,
    AggregatedClusterConfig,
    configure_cluster_configs,
)
from zhaquirks.builder import QuirkBuilder
from zigpy.device import Device
from zigpy.types import EUI64, NWK
from zigpy.zcl import ClusterType, ReportingConfig, foundation
from zigpy.zcl.clusters.general import OnOff
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.foundation import Status

from zha_quirk_builder.generator import generate_quirk
from zha_quirk_builder.model import AttributeSpec, ClusterSpec, QuirkProject, efekta_sample
from zha_quirk_builder.validator import validate_import, validate_project


def register_project(project: QuirkProject, monkeypatch):
    registry = DeviceRegistry()
    entries = []
    original = QuirkBuilder.add_to_registry

    def register(builder):
        entry = original(builder, registry=registry)
        entries.append(entry)
        return entry

    monkeypatch.setattr(QuirkBuilder, "add_to_registry", register)
    source = generate_quirk(project)
    namespace = {"__name__": "cluster_test", "__file__": "<cluster-test>"}
    exec(compile(source, "<cluster-test>", "exec"), namespace)  # noqa: S102
    return registry, entries[0]


def synthetic_device(project: QuirkProject) -> Device:
    device = Device(MagicMock(), EUI64([0] * 8), NWK(0))
    device.manufacturer = project.manufacturer
    device.model = project.model
    endpoint = device.add_endpoint(2)
    endpoint.profile_id = 0x0104
    endpoint.device_type = 0x0100
    return device


def test_added_onoff_uses_native_commands_without_skipping_device_configuration(
    monkeypatch,
) -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="NativeOnOff",
        clusters=[ClusterSpec(6, endpoint_id=2, skip_reporting=True, skip_binding=True)],
    )
    registry, entry = register_project(project, monkeypatch)

    async def exercise_commands():
        original = synthetic_device(project)
        applied = registry.resolve(original)
        cluster = applied.endpoints[2].in_clusters[OnOff.cluster_id]
        assert isinstance(cluster, OnOff)
        assert OnOff.cluster_id not in original.endpoints[2].in_clusters
        assert entry.zha_device_factory.quirk_definition.skip_configuration is False
        assert not entry.zha_device_factory.quirk_definition.entity_metadata

        entity = Switch.__new__(Switch)
        entity._cluster = cluster
        entity.maybe_emit_state_changed_event = Mock()
        cluster.endpoint.request = AsyncMock(return_value=(1, Status.SUCCESS))
        cluster.write_attributes = AsyncMock()

        await entity.async_turn_on()
        await entity.async_turn_off()

        requests = cluster.endpoint.request.call_args_list
        assert [call.kwargs["command_id"] for call in requests] == [1, 0]
        assert all(call.kwargs["cluster"] == OnOff.cluster_id for call in requests)
        cluster.write_attributes.assert_not_called()
        assert cluster.get("on_off") == 0

    asyncio.run(exercise_commands())


@pytest.mark.parametrize(
    ("skip_binding", "skip_reporting"),
    [(False, False), (False, True), (True, False), (True, True)],
)
def test_setup_skip_is_limited_to_selected_cluster_and_endpoint(
    skip_binding: bool, skip_reporting: bool, monkeypatch
) -> None:
    project = QuirkProject(
        "Example",
        "PerClusterReporting",
        clusters=[
            ClusterSpec(
                6,
                endpoint_id=2,
                action="replace",
                skip_reporting=skip_reporting,
                skip_binding=skip_binding,
            )
        ],
    )
    registry, entry = register_project(project, monkeypatch)

    async def configure():
        device = synthetic_device(project)
        device.endpoints[2].add_input_cluster(6)
        device.endpoints[2].add_input_cluster(TemperatureMeasurement.cluster_id)
        other_endpoint = device.add_endpoint(1)
        other_endpoint.profile_id = 0x0104
        other_endpoint.device_type = 0x0100
        other_endpoint.add_input_cluster(6)
        applied = registry.resolve(device)
        selected = applied.endpoints[2].in_clusters[6]
        temperature = applied.endpoints[2].in_clusters[TemperatureMeasurement.cluster_id]
        other_onoff = applied.endpoints[1].in_clusters[6]
        response = (foundation.ConfigureReportingResponse.deserialize(b"\x00")[0],)
        for endpoint_id in (1, 2):
            applied.endpoints[endpoint_id].request = AsyncMock(return_value=response)
        applied.zdo.bind = AsyncMock(return_value=(Status.SUCCESS,))
        configs = {}
        for cluster in (selected, temperature, other_onoff):
            attribute = "measured_value" if cluster is temperature else "on_off"
            configs[(cluster.endpoint.endpoint_id, cluster.cluster_id, True)] = (
                AggregatedClusterConfig(
                    cluster=cluster,
                    bind=True,
                    attributes={
                        attribute: AggregatedAttrConfig(
                            reporting=ReportingConfig(
                                min_interval=1, max_interval=300, reportable_change=1
                            )
                        ),
                    },
                )
            )

        await configure_cluster_configs(Mock(ieee=applied.ieee), configs)

        assert applied.zdo.bind.await_count == (2 if skip_binding else 3)
        assert (
            any(call.kwargs["cluster"] is selected for call in applied.zdo.bind.call_args_list)
            is not skip_binding
        )
        endpoint_two_calls = applied.endpoints[2].request.call_args_list
        expected = (
            [TemperatureMeasurement.cluster_id]
            if skip_reporting
            else [6, TemperatureMeasurement.cluster_id]
        )
        assert [call.kwargs["cluster"] for call in endpoint_two_calls] == expected
        assert all(
            call.kwargs["command_id"] == foundation.GeneralCommand.Configure_Reporting
            for call in endpoint_two_calls
        )
        applied.endpoints[1].request.assert_awaited_once()
        assert applied.endpoints[1].request.call_args.kwargs["cluster"] == 6
        assert entry.zha_device_factory.quirk_definition.skip_configuration is False

        applied.endpoints[2].request.reset_mock()
        await selected.read_attributes_raw([OnOff.AttributeDefs.on_off.id])
        applied.endpoints[2].request.assert_awaited_once()
        assert (
            applied.endpoints[2].request.call_args.kwargs["command_id"]
            == foundation.GeneralCommand.Read_Attributes
        )

    asyncio.run(configure())


@pytest.mark.parametrize("cluster_type", ["server", "client"])
def test_replaced_onoff_keeps_cached_state_and_correct_direction(cluster_type, monkeypatch) -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="ReplaceOnOff",
        clusters=[ClusterSpec(6, endpoint_id=2, cluster_type=cluster_type, action="replace")],
    )
    registry, entry = register_project(project, monkeypatch)

    async def apply():
        device = synthetic_device(project)
        endpoint = device.endpoints[2]
        add_cluster = (
            endpoint.add_input_cluster if cluster_type == "server" else endpoint.add_output_cluster
        )
        previous = add_cluster(6)
        previous.update_attribute(OnOff.AttributeDefs.on_off.id, True)

        applied = registry.resolve(device).endpoints[2]

        clusters = applied.in_clusters if cluster_type == "server" else applied.out_clusters
        other_clusters = applied.out_clusters if cluster_type == "server" else applied.in_clusters
        assert isinstance(clusters[6], OnOff)
        assert clusters[6].get("on_off") == 1
        assert 6 not in other_clusters
        assert entry.zha_device_factory.quirk_definition.skip_configuration is False

    asyncio.run(apply())


@pytest.mark.parametrize("action", ["add", "replace"])
@pytest.mark.parametrize("cluster_type", ["server", "client"])
def test_standard_cluster_and_custom_attributes_are_merged_once(
    action: str, cluster_type: str, monkeypatch
) -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="ExtendedOnOff",
        clusters=[
            ClusterSpec(
                6,
                endpoint_id=2,
                cluster_type=cluster_type,
                action=action,
                skip_reporting=True,
                skip_binding=True,
            )
        ],
        attributes=[
            AttributeSpec(
                name="custom_mode",
                cluster_id=6,
                attribute_id=0xF001,
                data_type="uint8",
                endpoint_id=2,
                cluster_type=cluster_type,
                entity_kind="sensor",
            ),
            AttributeSpec(
                name="on_off",
                cluster_id=6,
                attribute_id=0,
                data_type="bool",
                endpoint_id=2,
                cluster_type=cluster_type,
                define_attribute=False,
                manufacturer_specific=False,
                entity_kind="binary_sensor",
            ),
        ],
    )

    assert validate_project(project) == []
    source = generate_quirk(project)
    assert source.count(".adds(") + source.count(".replaces(") == 1
    registry, _entry = register_project(project, monkeypatch)

    async def apply():
        device = synthetic_device(project)
        applied = registry.resolve(device).endpoints[2]
        clusters = applied.in_clusters if cluster_type == "server" else applied.out_clusters
        cluster = clusters[6]
        assert "custom_mode" in cluster.attributes_by_name
        assert "on_off" in cluster.attributes_by_name
        assert cluster.cluster_type == (
            ClusterType.Server if cluster_type == "server" else ClusterType.Client
        )
        assert cluster.server_commands[1].name == "on"

    asyncio.run(apply())


def test_cluster_options_roundtrip_and_old_projects_keep_defaults() -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="OnOff",
        clusters=[ClusterSpec(6, endpoint_id=2, skip_reporting=True, skip_binding=True)],
    )

    assert QuirkProject.from_dict(project.to_dict()) == project
    old_project = QuirkProject.from_dict({"manufacturer": "Example", "model": "Old"})
    assert old_project.clusters == []
    assert ClusterSpec.from_dict({"cluster_id": 6}).skip_reporting is False
    assert ClusterSpec.from_dict({"cluster_id": 6}).skip_binding is False


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"endpoint_id": 0}, "endpoint must be 1..240"),
        ({"cluster_id": -1}, "invalid cluster ID"),
        ({"cluster_id": 0xFC00}, "choose a known standard cluster"),
        ({"cluster_type": "wrong"}, "unsupported cluster direction"),
        ({"action": "remove"}, "unsupported cluster action"),
    ],
)
def test_invalid_cluster_operations_are_rejected(changes, message) -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="Invalid",
        clusters=[replace(ClusterSpec(6), **changes)],
    )

    assert any(message in issue.message for issue in validate_project(project))


@pytest.mark.parametrize(
    "payload",
    [
        {"clusters": "wrong"},
        {"clusters": [None]},
        {"clusters": [{"cluster_id": "0x0006"}]},
        {"clusters": [{"cluster_id": 6, "endpoint_id": True}]},
        {"clusters": [{"cluster_id": 6, "skip_reporting": "false"}]},
        {"clusters": [{"cluster_id": 6, "skip_binding": "false"}]},
    ],
)
def test_invalid_cluster_json_types_are_rejected(payload) -> None:
    with pytest.raises((TypeError, ValueError)):
        QuirkProject.from_dict({"manufacturer": "Example", "model": "Invalid", **payload})


def test_duplicate_actions_for_same_cluster_are_rejected_but_directions_are_independent() -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="ConflictingOnOff",
        clusters=[ClusterSpec(6), ClusterSpec(6, action="replace")],
    )
    assert any(
        "duplicate endpoint/cluster/direction" in issue.message
        for issue in validate_project(project)
    )

    project.clusters[1].cluster_type = "client"
    assert validate_project(project) == []


def test_skip_reporting_warns_only_for_explicit_settings_on_selected_cluster() -> None:
    project = efekta_sample()
    project.clusters = [ClusterSpec(6, action="replace", skip_reporting=True)]
    assert not any(
        "Configure Reporting is skipped" in issue.message for issue in validate_project(project)
    )
    project.clusters[0].cluster_id = 0x0402

    issues = validate_project(project)

    assert not any(issue.severity == "error" for issue in issues), issues
    assert sum("its explicit reporting settings" in issue.message for issue in issues) == 1


def test_enum_cannot_shadow_explicit_standard_cluster_import() -> None:
    project = QuirkProject(
        manufacturer="Example",
        model="Collision",
        clusters=[ClusterSpec(6)],
        attributes=[
            AttributeSpec(
                name="mode",
                cluster_id=1,
                attribute_id=0xF001,
                data_type="uint8",
                entity_kind="enum",
                enum_class="OnOff",
                enum_values={"OFF": 0, "ON": 1},
            )
        ],
    )

    assert any(
        "conflicts with a generated class" in issue.message for issue in validate_project(project)
    )


@pytest.mark.parametrize(
    "project",
    [
        QuirkProject("Example", "OnOffImport", clusters=[ClusterSpec(6)]),
        QuirkProject(
            "Example",
            "SkipReporting",
            clusters=[ClusterSpec(6, action="replace", skip_reporting=True, skip_binding=True)],
        ),
    ],
)
def test_cluster_only_and_skip_reporting_projects_import_with_upstream(project) -> None:
    issues = validate_import(project)

    assert issues[-1].severity == "success", issues


def test_existing_generation_does_not_add_clusters_or_skip_configuration() -> None:
    source = generate_quirk(efekta_sample())

    assert ".adds(" not in source
    assert ".skip_configuration(" not in source
