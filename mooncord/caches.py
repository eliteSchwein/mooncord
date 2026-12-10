"""Moonraker data that cards and pages read: file lists, print history, power devices and more.

This is the Python counterpart of the TypeScript cache entries filled by
FileListHelper, HistoryHelper, PowerDeviceHelper and RestApiHelper. The lists
are refreshed on start and whenever Moonraker announces a change.
"""

import asyncio
import logging

from .config import section
from .connection import MoonrakerConnection
from .locale import icon
from .moonraker import MoonrakerError

logger = logging.getLogger(__name__)

FILE_ROOTS = {
    "gcodes": "gcode_files",
    "config": "config_files",
    "logs": "log_files",
    "timelapse": "timelapse_files",
}
HISTORY_CHUNK = 50
TEMP_COLORS = 9


class DataCache:
    def __init__(self, connection: MoonrakerConnection, sections: dict) -> None:
        self.connection = connection
        self.sections = sections
        self.files: dict[str, list[dict]] = {key: [] for key in FILE_ROOTS.values()}
        self.history: dict | None = None
        self._job_stats: dict[str, int] = {}
        self._file_jobs: dict[str, dict] = {}
        self._job_count = 0
        self.power_devices: list[dict] = []
        self.timelapse_settings: dict = {}
        self.proc_stats: dict = {}
        self._history_lock = asyncio.Lock()

    def values(self) -> dict:
        """Template values, named like the TypeScript cache keys."""
        return {
            **self.files,
            "history": self.history or {},
            "power_devices": self.power_devices,
            "timelapse_settings": self.timelapse_settings,
            "proc_stats": self.proc_stats,
        }

    async def refresh(self) -> None:
        await self.load_history()
        await asyncio.gather(
            *(self.refresh_files(root) for root in FILE_ROOTS),
            self.refresh_power_devices(),
            self.refresh_timelapse_settings(),
        )

    async def ensure(self, keys: list[str]) -> None:
        """Load the caches an embed lists under `fetch`."""
        if "history" in keys and self.history is None:
            await self.load_history()

    async def handle(self, method: str, params: list) -> None:
        param = params[0] if params else None
        if method == "notify_filelist_changed":
            item = param.get("item", {}) if isinstance(param, dict) else {}
            root = item.get("root") if isinstance(item, dict) else None
            await asyncio.gather(*(self.refresh_files(name) for name in FILE_ROOTS if root in (None, name)))
        elif method == "notify_history_changed":
            await self.load_history()
            await self.refresh_files("gcodes")
        elif method == "notify_power_changed" and isinstance(param, dict):
            self.update_power_device(param)
        elif method == "notify_proc_stat_update" and isinstance(param, dict):
            self.proc_stats = param

    async def _call(self, method: str, params: dict | None = None) -> object:
        try:
            return await self.connection.call(method, params)
        except MoonrakerError as error:
            logger.debug("%s failed: %s", method, error)
            return None

    # -- files -------------------------------------------------------------

    async def refresh_files(self, root: str) -> None:
        result = await self._call("server.files.list", {"root": root})
        if not isinstance(result, list):
            return
        files = [entry for entry in result if isinstance(entry, dict) and isinstance(entry.get("path"), str)]
        files.sort(key=lambda entry: entry.get("modified") or 0, reverse=True)
        if root == "timelapse":
            files = [entry for entry in files if entry["path"].lower().endswith(".mp4")]
        if root == "gcodes":
            for entry in files:
                entry["label"] = self.file_label(entry["path"])
        self.files[FILE_ROOTS[root]] = files

    def file_label(self, path: str) -> str:
        """The file name followed by the count and icon of its latest job status."""
        status = self.job_status(path)
        if status is None:
            return path
        if status["status"] == "in_progress":
            return f"{path} {icon(self.sections, 'in_progress', 'list_icon')}".strip()
        return f"{path} {status['count']}{icon(self.sections, status['status'], 'list_icon')}"

    # -- history -----------------------------------------------------------

    async def load_history(self) -> dict | None:
        """Read the history totals and summarise every job, without keeping the jobs.

        Only the status counts (for the donut) and each file's results (for the
        G-code list) stay in memory; pages and details request their jobs from
        Moonraker when they are shown.
        """
        async with self._history_lock:
            totals = await self._call("server.history.totals")
            if not isinstance(totals, dict):
                return self.history
            totals.pop("auxiliary_totals", None)
            try:
                # Moonraker may report the count as a float (633.0).
                total_jobs = int(float(totals.get("job_totals", {}).get("total_jobs") or 0))
            except (TypeError, ValueError):
                total_jobs = 0
            stats: dict[str, int] = {}
            files: dict[str, dict] = {}
            listed, start = 0, 0
            while start < total_jobs:
                result = await self._call("server.history.list", {"limit": HISTORY_CHUNK, "start": start})
                chunk = result.get("jobs") if isinstance(result, dict) else None
                if not isinstance(chunk, list) or not chunk:
                    break
                for job in chunk:
                    if not isinstance(job, dict):
                        continue
                    listed += 1
                    status = str(job.get("status") or "unknown")
                    stats[status] = stats.get(status, 0) + 1
                    entry = files.setdefault(str(job.get("filename") or ""), {"latest": status, "time": -1.0, "counts": {}})
                    entry["counts"][status] = entry["counts"].get(status, 0) + 1
                    started = job.get("start_time") if isinstance(job.get("start_time"), (int, float)) else 0
                    if started > entry["time"]:
                        entry["latest"], entry["time"] = status, started
                start += len(chunk)
            self._job_stats, self._file_jobs, self._job_count = stats, files, listed
            self.history = {"total": totals, "jobs": {"count": listed}}
            logger.info("Summarised %d history jobs (%d files)", listed, len(files))
            return self.history

    @property
    def job_count(self) -> int:
        return self._job_count

    async def jobs_page(self, start: int, limit: int) -> list[dict]:
        """One page of jobs, newest first, straight from Moonraker."""
        result = await self._call("server.history.list", {"limit": limit, "start": start, "order": "desc"})
        jobs = result.get("jobs") if isinstance(result, dict) else None
        return [job for job in jobs if isinstance(job, dict)] if isinstance(jobs, list) else []

    async def job(self, job_id: str) -> dict | None:
        result = await self._call("server.history.get_job", {"uid": job_id})
        job = result.get("job") if isinstance(result, dict) else None
        return job if isinstance(job, dict) else None

    def file_stats(self, filename: str) -> dict[str, int]:
        """How often each status occurred for a file."""
        return dict((self._file_jobs.get(filename) or {}).get("counts", {}))

    def job_status(self, filename: str) -> dict | None:
        """The latest job status of a file and how often it ended that way."""
        entry = self._file_jobs.get(filename)
        if not entry:
            return None
        return {"status": entry["latest"], "count": entry["counts"].get(entry["latest"], 0)}

    def print_stats(self) -> dict:
        return {"count": self._job_count, "stats": dict(self._job_stats)}

    # -- power devices and settings -----------------------------------------

    async def refresh_power_devices(self) -> None:
        if "power" not in self.connection.server_info.get("components", ["power"]):
            return
        result = await self._call("machine.device_power.devices")
        devices = result.get("devices") if isinstance(result, dict) else None
        if isinstance(devices, list):
            self.power_devices = [device for device in devices if isinstance(device, dict)]

    def power_device(self, name: str) -> dict | None:
        return next((device for device in self.power_devices if device.get("device") == name), None)

    def update_power_device(self, data: dict) -> None:
        for index, device in enumerate(self.power_devices):
            if device.get("device") == data.get("device"):
                self.power_devices[index] = data
                return
        self.power_devices.append(data)

    async def refresh_timelapse_settings(self) -> None:
        if "timelapse" not in self.connection.server_info.get("components", []):
            self.timelapse_settings = {}
            return
        result = await self._call("machine.timelapse.get_settings")
        self.timelapse_settings = result if isinstance(result, dict) else {}


def temperature_sensors(state: dict) -> list[str]:
    """Sensors with a temperature, in Klipper's order, without hidden `_` sensors."""
    heaters = state.get("heaters", {})
    names = []
    for key in ("available_heaters", "available_sensors"):
        for name in heaters.get(key, []) if isinstance(heaters, dict) else []:
            parts = name.split(" ")
            if len(parts) > 1 and parts[1].startswith("_"):
                continue
            if name not in names:
                names.append(name)
    return names


def temperature_colors(sections: dict, state: dict) -> dict[str, dict]:
    """Assign the `[icon tempN]` colours to the sensors in turn, as TempHelper.generateColors did."""
    palette = [section(sections, f"icon temp{index}") for index in range(1, TEMP_COLORS + 1)]
    palette = [entry for entry in palette if entry] or [{"icon": "", "color": "ffffff"}]
    return {
        sensor: {"icon": palette[index % len(palette)].get("icon", ""),
                 "color": palette[index % len(palette)].get("color", "ffffff")}
        for index, sensor in enumerate(temperature_sensors(state))
    }
