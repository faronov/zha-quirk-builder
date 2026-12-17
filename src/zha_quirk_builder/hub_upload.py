"""Upload a compiled definition to a zigbee-rs-hub over its WebSocket API.

The hub stores user definitions as CBOR only; YAML is compiled on the client
by ``zdefc`` (device-support 14.1 envelope, 14.4 ``definitions/upload``).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from zha_quirk_builder.hub_export import MAX_SOURCE_BYTES

# The hub reads WebSocket frames of up to 16 KiB.
MAX_FRAME_BYTES = 16 * 1024


class HubUploadError(RuntimeError):
    pass


def hub_api_url(address: str) -> str:
    """``ws://<hub>/api`` from a host, host:port, http(s) or ws(s) URL."""
    address = address.strip()
    if not address:
        raise HubUploadError("Enter the hub address.")
    if "://" not in address:
        address = f"ws://{address}"
    parts = urlsplit(address)
    scheme = {"http": "ws", "https": "wss"}.get(parts.scheme, parts.scheme)
    if scheme not in {"ws", "wss"} or not parts.hostname:
        raise HubUploadError(f"Not a hub address: {address}")
    path = parts.path if parts.path not in {"", "/"} else "/api"
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def upload_request(cbor: bytes, source: str | None, request_id: int = 1) -> dict[str, Any]:
    request: dict[str, Any] = {
        "id": request_id,
        "type": "definitions/upload",
        "cbor": base64.b64encode(cbor).decode("ascii"),
    }
    if source is not None and len(source.encode("utf-8")) <= MAX_SOURCE_BYTES:
        candidate = {**request, "source": source, "source_format": "yaml"}
        if len(json.dumps(candidate).encode("utf-8")) <= MAX_FRAME_BYTES:
            request = candidate
    if len(json.dumps(request).encode("utf-8")) > MAX_FRAME_BYTES:
        raise HubUploadError("The compiled definition does not fit one hub WebSocket frame.")
    return request


def _receive(websocket: Any, timeout: float) -> dict[str, Any]:
    try:
        frame = json.loads(websocket.recv(timeout=timeout))
    except TimeoutError as error:
        raise HubUploadError("The hub did not answer in time.") from error
    except json.JSONDecodeError as error:
        raise HubUploadError("The hub sent a frame that is not JSON.") from error
    if not isinstance(frame, dict):
        raise HubUploadError("The hub sent an unexpected frame.")
    return frame


def upload_definition(
    address: str,
    token: str,
    cbor: bytes,
    source: str | None = None,
    timeout: float = 15,
    connect: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Store a user definition; return the hub's result (id, matches, resolution)."""
    if connect is None:
        from websockets.sync.client import connect
    url = hub_api_url(address)
    request = upload_request(cbor, source)
    try:
        with connect(url, open_timeout=timeout, close_timeout=2, max_size=None) as websocket:
            hello = _receive(websocket, timeout)
            if hello.get("type") != "auth_required":
                raise HubUploadError("This does not look like a zigbee-rs-hub WebSocket API.")
            websocket.send(json.dumps({"type": "auth", "token": token}))
            auth = _receive(websocket, timeout)
            if auth.get("type") == "auth_invalid":
                raise HubUploadError("The hub rejected the API token.")
            if auth.get("type") != "auth_ok":
                raise HubUploadError(f"Unexpected answer to auth: {auth.get('type')!r}.")
            if 1 not in auth.get("zdef_versions", [1]):
                raise HubUploadError("This hub does not accept zdef v1 definitions.")
            websocket.send(json.dumps(request))
            while True:
                frame = _receive(websocket, timeout)
                if frame.get("type") != "result" or frame.get("id") != request["id"]:
                    continue
                if frame.get("success"):
                    result = frame.get("result")
                    return result if isinstance(result, dict) else {}
                error = frame.get("error") or {}
                raise HubUploadError(
                    f"The hub refused the definition: {error.get('code', 'error')}: "
                    f"{error.get('message', '')}".rstrip(": ")
                )
    except HubUploadError:
        raise
    except Exception as error:
        raise HubUploadError(f"Connection to {url} failed: {error}") from error
