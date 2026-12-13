"""The commands Mooncord runs before and after a webcam picture: [snapshot] before/after_snapshot_commands.

One per list line, `kind: value`:

    - gcode: SET_LED LED=chamber WHITE=1
    - website: http://192.168.1.20/relay/0?turn=on            (GET, as Mooncord 1)
    - website_post: http://homeassistant.local/api/webhook/x   (POST, as Mooncord 1)
    - http: {"method": "PUT", "url": "http://…", "headers": {"Content-Type": "application/json"}, "body": "{…}"}
    - websocket: {"method": "machine.device_power.post_device", "params": {"device": "light", "action": "on"}}

Plain Python: the Moonraker component checks the settings with it, without Mooncord's packages.
"""

import json
import re

KINDS = ("gcode", "website", "website_post", "http", "websocket")
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
DEFAULT_TIMEOUT = 5
MAX_TIMEOUT = 60
METHOD_NAME = re.compile(r"[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)+")
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


class TaskError(ValueError):
    pass


def _json(text: str, what: str) -> object:
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise TaskError(f"{what} is not valid JSON: {error.msg}") from error


def _url(url: object) -> str:
    if not isinstance(url, str) or not re.fullmatch(r"https?://\S+", url.strip()):
        raise TaskError(f"{url} is not an http(s) address")
    return url.strip()


def parse(item: str) -> dict:
    """A task line as a dict with its kind ("gcode", "http" or "websocket"); TaskError when it cannot run."""
    kind, _, value = str(item).partition(":")
    kind, value = kind.strip().lower(), value.strip().strip("'")
    if kind not in KINDS:
        raise TaskError(f"“{item}” is not a G-code, an HTTP request or a Moonraker command")
    if not value:
        raise TaskError(f"“{item}” has nothing to run")
    if kind == "gcode":
        return {"kind": "gcode", "script": value}
    if kind in ("website", "website_post"):
        return {"kind": "http", "method": "POST" if kind == "website_post" else "GET", "url": _url(value),
                "headers": {}, "body": "", "timeout": DEFAULT_TIMEOUT}
    if kind == "websocket":
        data = _json(value, "The Moonraker command") if value.startswith("{") else {"method": value}
        if not isinstance(data, dict):
            raise TaskError("The Moonraker command must be a JSON object with a method")
        method, params = data.get("method"), data.get("params", {})
        if not isinstance(method, str) or not METHOD_NAME.fullmatch(method):
            raise TaskError(f"{method} is not a Moonraker method, like machine.device_power.post_device")
        if not isinstance(params, dict):
            raise TaskError("The Moonraker command's params must be a JSON object")
        return {"kind": "websocket", "method": method, "params": params}
    data = _json(value, "The HTTP request")
    if not isinstance(data, dict):
        raise TaskError("The HTTP request must be a JSON object with a method and a url")
    method = str(data.get("method", "GET")).upper()
    if method not in HTTP_METHODS:
        raise TaskError(f"{method} is not one of {', '.join(HTTP_METHODS)}")
    headers = data.get("headers") or {}
    if not isinstance(headers, dict) or not all(
            isinstance(name, str) and HEADER_NAME.fullmatch(name) and isinstance(text, str)
            and "\n" not in text and "\r" not in text for name, text in headers.items()):
        raise TaskError("The HTTP headers must be names with text values")
    body = data.get("body") or ""
    if not isinstance(body, str):
        raise TaskError("The HTTP body must be text")
    try:
        timeout = float(data.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError) as error:
        raise TaskError("The HTTP timeout must be a number of seconds") from error
    if not 0 < timeout <= MAX_TIMEOUT:
        raise TaskError(f"The HTTP timeout must be between 1 and {MAX_TIMEOUT} seconds")
    return {"kind": "http", "method": method, "url": _url(data.get("url")), "headers": headers, "body": body,
            "timeout": timeout}
