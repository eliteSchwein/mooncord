import asyncio
from copy import deepcopy
from collections.abc import Callable

from .moonraker import MoonrakerClient, MoonrakerError

NAMESPACE = "mooncord"
KEY = "dataset"
DATABASE_PATH = "/server/database/item"


def _empty_dataset() -> dict:
    return {
        "guilds": {}, "notify": [], "invite_url": "",
        "permissions": {"controllers": [], "admins": {"users": [], "roles": []}},
    }


class MooncordDatabase:
    def __init__(self, client: MoonrakerClient) -> None:
        self.client = client
        self.data = _empty_dataset()
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        async with self._lock:
            self.data = await self._fetch()

    async def change(self, edit: Callable[[dict], str]) -> str:
        async with self._lock:
            data = deepcopy(await self._fetch())
            result = edit(data)
            await self._write(data)
            return result

    async def reset(self) -> None:
        async with self._lock:
            await self._write(_empty_dataset())

    async def _fetch(self) -> dict:
        try:
            result = await asyncio.to_thread(self.client.get, DATABASE_PATH, namespace=NAMESPACE, key=KEY)
        except MoonrakerError as error:
            if error.status == 404:
                return _empty_dataset()
            raise
        if not isinstance(result, dict) or not isinstance(result.get("value"), dict):
            raise MoonrakerError("Moonraker returned an invalid Mooncord database")
        value = result["value"]
        data = _empty_dataset() | value
        permissions = data["permissions"]
        if not isinstance(permissions, dict) or not isinstance(data["guilds"], dict):
            raise MoonrakerError("Moonraker returned invalid Mooncord settings")
        data["permissions"] = _empty_dataset()["permissions"] | permissions
        if not isinstance(data["permissions"]["admins"], dict):
            data["permissions"]["admins"] = {"users": [], "roles": []}
        return data

    async def _write(self, data: dict) -> None:
        await asyncio.to_thread(self.client.post, DATABASE_PATH, namespace=NAMESPACE, key=KEY, value=data)
        self.data = data


def ids(value: object) -> set[str]:
    if isinstance(value, (str, int)):
        value = [value]
    if not isinstance(value, list):
        return set()
    return {str(item).strip() for item in value if isinstance(item, (str, int))}


def toggle(value: object, target: int) -> tuple[list[str], bool]:
    entries = ids(value)
    key = str(target)
    enabled = key not in entries
    if enabled:
        entries.add(key)
    else:
        entries.remove(key)
    return sorted(entries), enabled
