# ZHA Quirk Builder

Standalone desktop editor for generating and validating ZHA QuirkBuilder v2 files.
It does not depend on Zigbee Hub and does not connect to a coordinator.

![ZHA Quirk Builder running on Windows](docs/images/zha-quirk-builder-windows.jpg)

## Features

- visual mapping of Zigbee attributes to ZHA sensors, numbers, switches, binary
  sensors, and enum selects;
- searchable standard-cluster names alongside numeric Zigbee cluster IDs;
- attribute duplication and optional rounded sensor value conversion after scaling;
- generation of custom clusters while preserving standard ZCL attributes;
- adding/replacing standard clusters without custom attributes, including native OnOff;
- optional per-cluster binding and Configure Reporting suppression;
- reporting configuration and replacement of default ZHA entities;
- validation against bundled, latest stable, or custom zigpy/ZHA/zha-quirks versions;
- export of the same project as a [zigbee-rs-hub](https://github.com/faronov/zigbee-rs-hub)
  device definition (YAML), with optional upload to a hub;
- project import/export and standalone desktop packages for Windows, macOS, and Linux.

If **Translation key** is blank, the generator uses the Python attribute name
when a key is required, including for enum selects and switches. An explicit key
is preserved. Sensors, numbers, and binary sensors with a device class can omit
the key.

Generation validates numeric limits, scaling, entity classes, and enum names.
Export runs an upstream import check using the selected compatibility profile;
invalid projects are not exported. Warnings remain visible after export.

**Fractional number writes:** ZHA 2.2.0 and 2.3.0 truncate writes to floating-point
number attributes and can lose precision when writing scaled integers. The builder
warns about these mappings without changing their ZCL datatype or adding an
unverified workaround. Successful import validation does not test device reads,
writes, or reporting; verify fractional settings with your ZHA version and device.

## Native OnOff and per-cluster configuration

Use the **Standard clusters** tab instead of an attribute mapping for native
OnOff control:

1. Click **+ Add cluster** and select **0x0006 — OnOff**.
2. Select the device's existing endpoint and **Input (server)**.
3. Use **Add missing cluster** if it is absent from the descriptor, or **Replace
   existing cluster** to modify an already-present OnOff cluster.
4. Enable **Skip binding for this cluster only** and **Skip Configure Reporting
   for this cluster only** if neither operation should be sent to this cluster.
   The two options are independent.

For example, replacing OnOff on endpoint 1 with binding and reporting setup disabled generates:

```python
from zhaquirks.clusters import CustomCluster
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import OnOff
from zhaquirks.builder import QuirkBuilder


class RelayCluster0006Endpoint1(CustomCluster, OnOff):
    cluster_id = 0x0006

    async def bind(self, **kwargs):
        """Skip binding only for this cluster."""
        self.debug("Skipping binding for this cluster")
        return (foundation.Status.SUCCESS,)

    async def _configure_reporting(self, *args, **kwargs):
        """Skip reporting setup; preserve reads and commands."""
        self.debug("Skipping Configure Reporting for this cluster")
        return (foundation.ConfigureReportingResponse.deserialize(b"\x00")[0],)


(
    QuirkBuilder("Example", "Relay")
    .replaces(RelayCluster0006Endpoint1, endpoint_id=1)
    .add_to_registry()
)
```

ZHA uses its native entity discovery and OnOff commands; the builder does not
create a second attribute-based switch. Entity type (for example, light versus
switch) depends on the device and ZHA discovery. Adding a cluster only repairs
the descriptor: it does not add firmware capabilities or create an endpoint.

**Suppression is limited to the selected cluster, endpoint, and direction.**
The reporting option is analogous to Zigbee2MQTT's `configureReporting: false`;
the binding option additionally suppresses binding to the coordinator.
Reads, incoming reports, and commands remain unchanged, and other clusters
configure normally. These options do not remove existing bindings or disable
reports already configured on the device. Explicit reporting settings for this
cluster remain saved but are ignored while reporting suppression is enabled.
No device-wide `.skip_configuration()` is generated.

Zigbee2MQTT's `powerOnBehavior: false` is a separate option; reporting suppression
does not disable ZHA's power-on-behavior entities. Attribute switches are still available for
writable attributes; zigpy calls the standard OnOff attribute `on_off` (type
`bool`), not `onOff`. Native OnOff control normally sends commands rather than
writing that attribute.

## zigbee-rs-hub export

**Export → zigbee-rs-hub (.yaml)** turns the project into a
[zigbee-rs-hub](https://github.com/faronov/zigbee-rs-hub) device definition: a
zdef v1 YAML document (hub `docs/device-support.md` section 6) that the hub's
`zdefc` compiles to CBOR. Uploaded as a *user definition* it takes precedence over
the hub's catalog for the matching device. The dialog shows the YAML, the
definition ID (`user/<manufacturer>-<model>`, editable) and revision, and a
warnings panel listing everything that has no hub equivalent or changes meaning;
those parts are left out, and the warnings are also written as comments at the top
of the file. The export never writes a file that fails the hub's schema.

Validation:

- The YAML is always validated against the hub's JSON Schema
  (`schema/zdef-v1.schema.json`), bundled in
  `src/zha_quirk_builder/hub_schema/` and pinned to a hub commit in `pin.json`.
  Update both with `python tools/update_hub_schema.py [REF]`, then regenerate the
  golden files with `UPDATE_GOLDENS=1 pytest tests/test_hub_export.py`.
- The hub's built-in (generic) entity keys and their default reporting are kept
  in `hub_export.py` (`GENERIC_ATTRIBUTE_KEYS`, `GENERIC_OTHER_KEYS`,
  `HUB_REPORTING_DEFAULTS`). CI checks them against the hub's engine sources at
  the pinned commit (`HUB_SOURCE=<hub checkout> pytest tests/test_hub_export.py`
  locally); update them with the pin.
- If `zdefc` is installed, the dialog also compiles the YAML with it and shows the
  CBOR size and hash; a compile error blocks the export. The builder looks for
  `$ZDEFC`, `zdefc` on `PATH` and `~/.cargo/bin/zdefc`. Install it with
  `cargo install --locked --git https://github.com/faronov/zigbee-rs-hub zdefc`
  (Rust stable).

Getting the definition onto the hub:

- **Upload to hub…** (needs `zdefc`): enter the hub address (`192.0.2.10`,
  `hub.local:8080` or `ws://hub/api`) and its API token (web UI, or `token` on the
  hub's USB console). The builder compiles the YAML and sends it with the YAML
  source through the WebSocket API (`definitions/upload`); the hub answers with the
  paired devices it matches. Uploading the same ID again replaces the definition;
  raise the revision when you change it. The token is not stored.
- **Web UI**: open the hub's **Catalog** page, card **Device definitions**, pick the
  device, paste the YAML into **Definition**, then **Check**, **Preview** (the
  entities it adds, changes and removes) and **Upload as user definition**. The web
  UI compiles with the hub's definition compiler (installed with the catalog's web
  tools).

| Builder | zigbee-rs-hub definition |
| --- | --- |
| Basic manufacturer and model | `match: [{manufacturer, model}]` (exact names) |
| Display manufacturer and model | `vendor`, `model` |
| Endpoint, cluster ID, attribute ID, datatype | `ep`, `zcl: {cluster, attr, type}` (`bool`, `map8`/`map16`, `enum8`/`enum16`, `str`, `u8`–`u32`, `i8`–`i32`, `f32`) |
| Manufacturer code | `zcl.mfr` |
| Translation key / unique ID suffix | entity `key` (snake_case). A built-in hub entity's key (`temperature`, `battery`, `power`, …) is kept only when the mapping binds that entity's own attribute, and then replaces it; otherwise the key comes from the attribute name (warning), so the built-in entity stays |
| Fallback name | `name` (left out when a device class names the entity) |
| Sensor | `platform: sensor` with `device_class`, `unit`, `state_class` |
| Binary sensor | `platform: binary_sensor` with `device_class` |
| Number | `platform: number`, `category: config`, `min`, `max`, `step` |
| Switch | `platform: switch`, `category: config`; non-boolean datatypes get `value_on: 1`, `value_off: 0` |
| Enum select (writable) | `platform: select`, `category: config`, `map: {value: name}` |
| Enum select (read-only) | enum sensor: `device_class: enum` and `map` (warning) |
| Multiplier, divisor | `mul`, `div` (the hub writes the inverse, rounded to the attribute type, so fractional numbers are not truncated) |
| Rounding (sensors) | `precision` |
| Access | `access`, only where read/write differs from the platform's default |
| Reporting min/max/change | `report: [min, max, change]` |
| Skip Configure Reporting (input cluster) | `report: off` on the cluster's entities and `generic.patch: {<key>: {report: off}}` for the hub's generic entities of that cluster |
| Skip binding together with Skip Configure Reporting | the same: the hub binds a cluster only for the attributes it configures reporting on |
| Replace default entity | `generic.exclude: [<generic key>]` (not needed when the entity reuses the built-in key) |
| Mapping that replaces or excludes a built-in entity, without reporting settings | `report:` with the hub's built-in default for that attribute (warning), as the built-in entity configured it |
| Replace existing standard cluster | nothing: the hub uses the device's clusters as they are |

Gaps (each shown in the warnings panel, except translation keys):

- adding a missing cluster to the descriptor: the hub has no descriptor repair and
  creates no generic entities for it (mapped attributes still work, with `ep`);
- skipping only the binding of a cluster whose reporting is configured, and
  skipping the binding of an output (client) cluster: the hub has no separate
  bind switch;
- attribute mappings on output (client) clusters;
- device classes, units and state classes the hub's tables do not have;
- manufacturer-specific attributes without a manufacturer code are exported
  without one: ZHA sends the device's own code, the hub exactly the definition's;
- `generic.exclude` and `generic.patch` act on a generic key on every endpoint,
  not on one endpoint as ZHA's default-entity and per-cluster settings do;
- ZHA translation keys: hub definitions carry a `name` instead.

Definition entities get Configure Reporting (and the cluster's bind) from the hub
only when they carry `report`. The export adds the hub's default where a mapping
takes over a built-in entity; give reporting settings to other attributes that
should report. The builder
does not create Tuya EF00 datapoints, expressions, buttons, events or composite
entities; write those by hand in the exported YAML if needed.

## Home Assistant result

Generated quirks can expose standard measurements and manufacturer-specific
attributes as native ZHA entities.

| Sensors | Configuration entities |
| --- | --- |
| ![Generated sensors in Home Assistant](docs/images/home-assistant-device.jpg) | ![Generated configuration entities in Home Assistant](docs/images/home-assistant-settings.jpg) |

## Download

Download the latest standalone package from
[GitHub Releases](https://github.com/faronov/zha-quirk-builder/releases/latest).
No separate Python installation is required.

## Development

Python 3.12 or newer is required because the current ZHA and zha-quirks releases
require Python 3.12.

```shell
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/zha-quirk-builder
```

On Windows, use `.venv\Scripts\pip` and `.venv\Scripts\zha-quirk-builder`.

The compatibility result always includes the exact installed Python, zigpy, ZHA,
and zha-quirks versions. Dependencies track the current compatible minor release
line and resolve to the newest version available from the configured package
index. A successful syntax check alone is not presented as upstream compatibility.

Use the profile selector above the generated Python preview to choose:

- **Bundled** for the versions shipped inside the application;
- **Latest stable** for the current stable zigpy/ZHA/zha-quirks combination;
- **Custom versions** to enter an exact three-version compatibility matrix.

Non-bundled profiles are installed into separate cached environments with `uv`.
Changing a profile never modifies the application environment. **Latest stable**
checks for current, mutually compatible non-prerelease packages on each validation
and reports the resolved versions. It requires access to the package index.
**Custom versions** reuse their cached exact-version environment after the first
installation.

## Desktop packages

GitHub Actions builds:

- Windows x64 and ARM64 ZIP archives containing a standalone `.exe`;
- macOS Intel x64 and Apple Silicon ARM64 ZIP archives containing a standalone `.app`;
- Linux x64 and ARM64 `.tar.gz` archives containing a standalone executable.

No separate Python installation is required for packaged applications. Push a
tag such as `v0.1.0` to create a GitHub release containing all platform archives.
