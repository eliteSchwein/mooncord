"""Run G-code for buttons, modals and /execute (ConsoleHelper).

Each command gets two seconds to fail; a command still running after that
(homing, heating) counts as accepted and finishes in the background.
"""

import asyncio
from dataclasses import dataclass, field
import logging

from .connection import MoonrakerConnection
from .moonraker import MoonrakerError

logger = logging.getLogger(__name__)

ERROR_WINDOW = 2
RUNNING = -1
FAILED = 0
VALID = 1


@dataclass
class ConsoleResult:
    state: int
    successful: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)


class Console:
    def __init__(self, connection: MoonrakerConnection) -> None:
        self.connection = connection
        self.running = False

    async def execute(self, gcodes: list[str]) -> ConsoleResult:
        gcodes = [gcode.strip() for gcode in gcodes if gcode.strip()]
        if not gcodes:
            return ConsoleResult(FAILED)
        if self.running:
            return ConsoleResult(RUNNING)
        self.running = True
        result = ConsoleResult(VALID)
        try:
            for gcode in gcodes:
                gcode = gcode.upper()
                logger.info('Execute gcode "%s"', gcode)
                task = asyncio.ensure_future(
                    self.connection.call("printer.gcode.script", {"script": gcode}, timeout=24 * 3600)
                )
                done, _ = await asyncio.wait({task}, timeout=ERROR_WINDOW)
                if not done:
                    task.add_done_callback(_log_late_failure)
                    result.successful.append(gcode)
                    continue
                try:
                    task.result()
                except MoonrakerError as error:
                    target = result.unknown if "unknown command" in str(error).lower() else result.errors
                    target.append(gcode)
                    continue
                result.successful.append(gcode)
        finally:
            self.running = False
        if result.errors or result.unknown:
            result.state = FAILED
        return result


def _log_late_failure(task: asyncio.Future) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("A G-code command failed: %s", task.exception())
