"""Paged lists (PageHelper): G-code files, timelapses, logs, config files and the print history.

The page number travels in the custom IDs of the page buttons as
`<list id>:<page>`, since Components v2 messages have no embed footer to read
it back from. Lists that the TypeScript bot drew as an SVG page graph are
shown as one section per entry with a small thumbnail beside it when the
embed sets `entry_thumbnails: true`.
"""

import asyncio
import contextlib
from math import ceil
from pathlib import PurePosixPath

import discord

from .caches import LIST_ROOTS
from .cards import Card, Entry, file_size
from .config import get_bool, get_list, section
from .locale import format_time, icon, lookup, render
from .status import StatusService

def page_state(page_id: str, page: int) -> str:
    return f"{page_id}:{page}"


def status_name(status: str) -> str:
    """`klippy_shutdown` → `Klippy Shutdown`."""
    return status.replace("_", " ").title()


def entry_state(page_id: str, index: int, item: dict) -> str:
    """The value an entry button selects: its path, or its position when the path is too long."""
    value = str(item.get("path") or item.get("job_id") or "")
    return value if 0 < len(value) <= 55 else f"@{page_id}:{index}"


def file_entry(item: dict) -> Entry:
    """A file without a thumbnail: its name, then its size and when it last changed (`entry_details: true`)."""
    parts = [file_size(item.get("size"))]
    modified = item.get("modified")
    if isinstance(modified, (int, float)) and modified > 0:
        parts.append(f"<t:{int(modified)}:R>")
    details = " · ".join(part for part in parts if part)
    return Entry(f"**{discord.utils.escape_markdown(str(item.get('path', '')))}**" + (f"\n-# {details}" if details else ""))


FOLDER_ID_LIMIT = 50  # a custom ID holds 100 characters: the button name, the folder and the page


def split_list(page_id: str) -> tuple[str, str]:
    """`gcode_files/sub/dir` → (`gcode_files`, `sub/dir`)."""
    list_id, _, folder = page_id.partition("/")
    return list_id, folder


def folder_listing(files: list, folder: str) -> list:
    """The subfolders of `folder` (with how many files each holds, sorted by name), then its files
    (in the order of `files`)."""
    prefix = f"{folder}/" if folder else ""
    folders: dict[str, int] = {}
    entries = []
    for item in files:
        if not isinstance(item, dict) or not str(item.get("path", "")).startswith(prefix):
            continue
        name, _, rest = str(item["path"])[len(prefix):].partition("/")
        if rest:
            folders[name] = folders.get(name, 0) + 1
        else:
            entries.append(item)
    listed = [{"folder": True, "path": f"{prefix}{name}", "name": name, "label": f"📁 {name}", "count": count}
              for name, count in sorted(folders.items(), key=lambda pair: pair[0].lower())]
    return listed + entries


def parse_page_state(state: str) -> tuple[str, int] | None:
    page_id, _, page = state.rpartition(":")
    if not page_id or not page.isdecimal():
        return None
    return page_id, int(page)


class Pages:
    def __init__(self, status: StatusService) -> None:
        self.status = status
        self.sections = status.sections
        self.cache = status.cache
        # File lists (G-codes, timelapses, configs, logs) while a card of theirs is made, then let go: read fresh
        # from Moonraker each time. Counted, so actions at the same time share one read.
        self._lists: dict[str, list] = {}
        self._users: dict[str, int] = {}

    def _key(self, list_id: str) -> str:
        return section(self.sections, f"embed {list_id}").get("page_cache_key") or list_id

    @contextlib.asynccontextmanager
    async def loaded(self, page_id: str):
        """Read the file list behind `page_id` for what happens inside (pages, folders, entry buttons)."""
        key = self._key(split_list(page_id)[0])
        if key not in LIST_ROOTS:
            yield
            return
        if not self._users.get(key):
            self._lists[key] = await self.cache.file_list(LIST_ROOTS[key])
        self._users[key] = self._users.get(key, 0) + 1
        try:
            yield
        finally:
            self._users[key] -= 1
            if not self._users[key]:
                del self._users[key]
                self._lists.pop(key, None)

    def per_page(self, page_id: str) -> int:
        """`page_entries` of the embed, else of `[message]`."""
        value = section(self.sections, f"embed {page_id}").get("page_entries") \
            or section(self.sections, "message").get("page_entries") or 9
        try:
            return max(1, min(10, int(value)))
        except ValueError:
            return 9

    def data(self, page_id: str) -> list:
        """The entries of a list; with `folders: true` those of one folder (`gcode_files/<folder>`),
        its subfolders first, like a file browser."""
        list_id, token = split_list(page_id)
        value = self.entries(list_id)
        if not get_bool(section(self.sections, f"embed {list_id}"), "folders"):
            return value
        return folder_listing(value, self.folder_path(list_id, token))

    def entries(self, list_id: str) -> list:
        """Every entry of a list, folders or not."""
        key = self._key(list_id)
        value = self._lists.get(key) if key in LIST_ROOTS else lookup(self.cache.values(), key)
        return value if isinstance(value, list) else []

    def folders(self, list_id: str) -> list[str]:
        """Every folder of a list, sorted."""
        found = set()
        for item in self.entries(list_id):
            if isinstance(item, dict):
                parent = PurePosixPath(str(item.get("path", ""))).parent
                while str(parent) != ".":
                    found.add(str(parent))
                    parent = parent.parent
        return sorted(found)

    def folder_path(self, list_id: str, token: str) -> str:
        """A folder from the list id: its path, or `#<index>` for a path too long for a custom ID."""
        if token.startswith("#") and token[1:].isdecimal():
            folders = self.folders(list_id)
            return folders[int(token[1:])] if int(token[1:]) < len(folders) else ""
        return token

    def folder_id(self, list_id: str, folder: str) -> str:
        """The list id that opens `folder`."""
        if not folder or folder == ".":
            return list_id
        if len(f"{list_id}/{folder}") <= FOLDER_ID_LIMIT:
            return f"{list_id}/{folder}"
        folders = self.folders(list_id)
        return f"{list_id}/#{folders.index(folder)}" if folder in folders else list_id

    def parent_id(self, page_id: str) -> str:
        """The list id of the folder above."""
        list_id, token = split_list(page_id)
        return self.folder_id(list_id, str(PurePosixPath(self.folder_path(list_id, token)).parent))

    async def page(self, page_id: str, current: int = 2, up: bool = False) -> Card | None:
        """The page after (`up`) or before `current`; `current=2, up=False` is the first page.

        `page_id` is a list, or with `folders: true` a folder of one: `gcode_files/<folder>`."""
        async with self.loaded(page_id):
            return await self._page(page_id, current, up)

    async def _page(self, page_id: str, current: int, up: bool) -> Card | None:
        list_id, token = split_list(page_id)
        folder = self.folder_path(list_id, token)
        config = section(self.sections, f"embed {list_id}")
        await self.cache.ensure(get_list(config, "fetch"))
        embeds = get_list(config, "page_embed_entries")
        # `page_source: history` pages request their entries from Moonraker instead of a cache.
        remote = config.get("page_source") == "history"
        data = [] if remote else self.data(page_id)
        count = self.cache.job_count if remote else len(data)
        per_page = self.per_page(list_id)
        last = ceil(count / per_page) + len(embeds)
        if last == 0:
            return None
        page = current - 1
        if up:
            page = 0 if page + 1 >= last else page + 1
        else:
            page = last - 1 if page <= 0 else min(page - 1, last - 1)
        pages = f"{page + 1}/{last}"
        state = page_state(page_id, page + 1)
        if page < len(embeds):
            return await self.status.card(embeds[page], {"pages": pages}, state=state)
        if not count:
            return None
        start = (page - len(embeds)) * per_page
        raw = await self.cache.jobs_page(start, per_page) if remote else data[start : start + per_page]
        template = self.status.locale.get(f"pages.{list_id}.entry_label") or "`${data.path}`"
        base = self.status.renderer.context(self.status.context())
        labels = [render(str(template), {**base, "data": entry}) for entry in raw]
        extra = {
            "pages": pages, "raw_entries": raw, "page_entries": "\n".join(labels),
            "page_entries_count": len(raw), "folder": folder,
        }
        options: dict = {"selects": {name: raw for name in get_list(config, "select_menus")}, "state": state}
        if get_bool(config, "entry_thumbnails"):
            options["entries"] = await self.graph_entries(list_id, raw)
            options["description"] = ""
        elif get_bool(config, "entry_details"):
            options["entries"] = [file_entry(item) for item in raw if isinstance(item, dict)]
            options["description"] = ""
        if get_bool(config, "entry_buttons"):
            entries = options.get("entries") or [Entry(label) for label in labels]
            selects = get_list(config, "select_menus")
            for offset, (entry, item) in enumerate(zip(entries, raw)):
                if isinstance(item, dict) and item.get("folder"):
                    entry.button = self.status.renderer.button(
                        "printlist_open_folder", base, page_state(self.folder_id(list_id, item["path"]), 0))
                elif selects and isinstance(item, dict):
                    entry.button = self.status.renderer.entry_button(
                        selects[0], item, entry_state(page_id, start + offset, item), base)
            options["entries"] = entries
            options["description"] = ""
        if folder:
            options["description"] = f"📂 `{folder}`"
        return await self.status.card(list_id, extra, **options)

    async def graph_entries(self, page_id: str, raw: list) -> list[Entry]:
        async def entry(index: int, item: dict) -> Entry:
            if page_id == "history":
                return await self.history_entry(index, item)
            path = str(item.get("path", ""))
            name = discord.utils.escape_markdown(path)
            if item.get("folder"):
                files = self.status.locale.text("embeds.fields.files", "${count} files", count=item["count"])
                return Entry(f"📁 **{discord.utils.escape_markdown(item['name'])}**\n-# {files}",
                             (f"entry{index}.png", self.status.job.asset("printlist.png")[1]))
            if page_id == "gcode_files":  # in a folder: just the name
                name = discord.utils.escape_markdown(PurePosixPath(path).name)
            if page_id == "timelapse_files":
                thumbnail = await self.status.job.timelapse_thumbnail(path)
                return Entry(f"**{name}**", (f"entry{index}{PurePosixPath(thumbnail[0]).suffix}", thumbnail[1]))
            details = await self.file_details(path)
            thumbnail = await self.status.job.thumbnail(path)
            line = f"{self.status.locale.text('embeds.fields.print_time', 'Print Time')}: {details['estimated_time']}"
            job = details.get("job_status")
            if isinstance(job, dict):
                line += f" · {icon(self.sections, job['status'])} {job['count']}"
            return Entry(f"**{name}**\n-# {line}", (f"entry{index}{PurePosixPath(thumbnail[0]).suffix}", thumbnail[1]))

        return list(await asyncio.gather(*(entry(index, item) for index, item in enumerate(raw) if isinstance(item, dict))))

    async def history_entry(self, index: int, job: dict) -> Entry:
        """A print job: file name, then status, end time, duration and filament in small text."""
        filename = str(job.get("filename") or "")
        status = str(job.get("status") or "")
        parts = [f"{icon(self.sections, status)} {status_name(status)}".strip()]
        end = job.get("end_time") or job.get("start_time")
        if isinstance(end, (int, float)) and end > 0:
            parts.append(f"<t:{int(end)}:f>")
        duration = job.get("print_duration")
        if isinstance(duration, (int, float)) and duration > 0:
            parts.append(format_time(duration))
        filament = job.get("filament_used")
        if isinstance(filament, (int, float)) and filament > 0:
            parts.append(f"{filament / 1000:.2f} m")
        thumbnail = await self.status.job.thumbnail(filename)
        return Entry(f"**{discord.utils.escape_markdown(filename)}**\n-# {' · '.join(parts)}",
                     (f"entry{index}{PurePosixPath(thumbnail[0]).suffix}", thumbnail[1]))

    async def resolve(self, value: str) -> str:
        """Turn an `@<list>:<index>` entry button value back into the entry's path."""
        parsed = parse_page_state(value[1:]) if value.startswith("@") else None
        if parsed is None:
            return value
        async with self.loaded(parsed[0]):
            data = self.data(parsed[0])
        item = data[parsed[1]] if parsed[1] < len(data) else {}
        return str(item.get("path") or item.get("job_id") or "") if isinstance(item, dict) else ""

    async def file_details(self, filename: str) -> dict:
        """File metadata as MetadataHelper.getMetaData returned it: formatted time and job status."""
        metadata = dict(await self.status.job.get_metadata(filename))
        if not metadata:
            return {"filename": filename, "estimated_time": "N/A", "found": False}
        metadata.pop("thumbnails", None)
        metadata["estimated_time"] = format_time(metadata.get("estimated_time"))
        metadata["filename"] = filename
        metadata["job_status"] = self.cache.job_status(filename)
        metadata["found"] = True
        return metadata
