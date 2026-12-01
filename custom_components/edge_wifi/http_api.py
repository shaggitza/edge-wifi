"""Authenticated, uncached HTTP delivery for authorized Wi-Fi key reveals."""

from aiohttp import web
from homeassistant.components.http import KEY_HASS, HomeAssistantView

from . import get_ready_manager
from .const import DOMAIN, ID_RE, REVEAL_API_NAME, REVEAL_API_PATH
from .openwrt_client import WifiError

_REGISTERED = f"{DOMAIN}_reveal_view_registered"
_STATUS = {
    "invalid_reveal": 403,
    "expired_reveal": 403,
    "unauthorized": 403,
    "unknown_client": 404,
    "not_ready": 503,
}


def _error(status, code, message):
    return web.json_response(
        {"error": code, "message": message}, status=status, headers={"Cache-Control": "no-store"}
    )


class EdgeWifiRevealView(HomeAssistantView):
    """Consume a reveal authorization for the current administrator."""

    url = REVEAL_API_PATH
    name = REVEAL_API_NAME
    requires_auth = True

    async def post(self, request):
        user = request.get("hass_user")
        if not user or not user.is_admin:
            return _error(403, "unauthorized", "Administrator access is required")

        if request.content_type != "application/json":
            return _error(400, "invalid_request", "Expected an application/json request")
        try:
            body = await request.json()
        except ValueError, LookupError, RecursionError, web.HTTPBadRequest:
            return _error(400, "invalid_request", "Expected a JSON object")

        if not isinstance(body, dict) or body.keys() != {"client", "reveal_id"}:
            return _error(400, "invalid_request", "Expected a client and a reveal ID")
        client, reveal_id = body["client"], body["reveal_id"]
        if not (
            isinstance(client, str)
            and ID_RE.fullmatch(client)
            and isinstance(reveal_id, str)
            and 1 <= len(reveal_id) <= 128
        ):
            return _error(400, "invalid_request", "Invalid client or reveal ID")

        hass = request.app[KEY_HASS] if KEY_HASS in request.app else request.app["hass"]
        manager = get_ready_manager(hass)
        if manager is None:
            return _error(503, "not_ready", "Edge Wi-Fi integration is not loaded")
        try:
            result = await manager.async_consume_reveal(user.id, client, reveal_id)
        except WifiError as err:
            return _error(_STATUS.get(err.code, 502), err.code, err.message)
        return web.json_response(
            result,
            headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
        )


def async_register_views(hass) -> None:
    if not hass.data.get(_REGISTERED):
        hass.http.register_view(EdgeWifiRevealView)
        hass.data[_REGISTERED] = True
