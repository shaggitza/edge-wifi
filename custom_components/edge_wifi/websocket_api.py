"""Administrative WebSocket commands for Edge Wi-Fi."""

import functools

import probatio as vol
from homeassistant.components import websocket_api
from homeassistant.exceptions import Unauthorized

from . import get_ready_manager
from .const import DEFAULT_NETWORK, DOMAIN, ID_RE, NETWORK_RE
from .openwrt_client import WifiError, valid_name


def _command(action, fields):
    # A compound schema keeps validation enabled even for the type-only list command.
    schema = vol.All(
        vol.Schema({vol.Required("type"): f"{DOMAIN}/{action}", **fields}, extra=vol.PREVENT_EXTRA)
    )

    def decorate(handler):
        @websocket_api.require_admin
        @websocket_api.websocket_command(schema)
        @websocket_api.async_response
        @functools.wraps(handler)
        async def dispatch(hass, connection, msg):
            if not connection.user or not connection.user.is_admin:
                raise Unauthorized
            manager = get_ready_manager(hass)
            if manager is None:
                connection.send_error(
                    msg["id"], "not_ready", "Edge Wi-Fi integration is not loaded"
                )
                return
            try:
                result = await handler(manager, connection, msg)
            except WifiError as err:
                connection.send_error(msg["id"], err.code, err.message)
                return
            connection.send_result(msg["id"], result)

        return dispatch

    return decorate


def _name(value):
    if not valid_name(value):
        raise vol.Invalid("Invalid client name")
    return value


_CLIENT = {vol.Required("client"): vol.All(str, vol.Match(ID_RE))}
_NETWORK = vol.All(str, vol.Match(NETWORK_RE))


@_command("list", {})
async def ws_list(manager, connection, msg):
    return await manager.async_view()


@_command(
    "add", {vol.Required("name"): _name, vol.Optional("network", default=DEFAULT_NETWORK): _NETWORK}
)
async def ws_add(manager, connection, msg):
    return await manager.async_add(connection.user.id, msg["name"], msg["network"])


@_command("rename", {**_CLIENT, vol.Required("name"): _name})
async def ws_rename(manager, connection, msg):
    return await manager.async_rename(msg["client"], msg["name"])


@_command("move", {**_CLIENT, vol.Required("network"): _NETWORK})
async def ws_move(manager, connection, msg):
    return await manager.async_move(msg["client"], msg["network"])


@_command("reveal", _CLIENT)
async def ws_reveal(manager, connection, msg):
    return await manager.async_authorize_reveal(connection.user.id, msg["client"])


@_command("unpin", _CLIENT)
async def ws_unpin(manager, connection, msg):
    return await manager.async_unpin(msg["client"])


@_command("remove", _CLIENT)
async def ws_remove(manager, connection, msg):
    return await manager.async_remove(msg["client"])


COMMANDS = (ws_list, ws_add, ws_rename, ws_move, ws_reveal, ws_unpin, ws_remove)


def async_register_commands(hass) -> None:
    for command in COMMANDS:
        websocket_api.async_register_command(hass, command)
