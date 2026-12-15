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
