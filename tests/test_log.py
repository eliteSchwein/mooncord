import logging
import os
import re
import tarfile
import time
from datetime import date, timedelta

from mooncord.discord_bot import configure_logging
from mooncord.log import DailyFileHandler, Formatter, success

LINE = re.compile(r"(\[\w+\] *) \[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\] \[(\w{4})\] (.*)")


def record(name, level, message, exc_info=None):
    return logging.LogRecord(name, level, __file__, 1, message, (), exc_info)


def test_lines_keep_the_aligned_format():
    formatter = Formatter()
    line = formatter.format(record("mooncord.connection", logging.INFO + 1, "connected"))
    assert LINE.fullmatch(line).groups() == ("[info] ", "main", "connected")
    assert LINE.fullmatch(formatter.format(record("discord.gateway", logging.WARNING, "slow"))).group(1) == "[warn] "


def test_previous_day_is_packed_into_an_archive(tmp_path):
    handler = DailyFileHandler(tmp_path)
    handler.emit(record("mooncord.test", logging.INFO, "yesterday"))
    yesterday = date.today() - timedelta(days=1)
    stamp = time.mktime(yesterday.timetuple()) + 3600
    os.utime(tmp_path / "mooncord.log", (stamp, stamp))
    (tmp_path / f"mooncord-{yesterday}.log").write_text("left over\n")  # an archive an earlier run did not finish

    handler._last_maintenance = 0.0
    handler.emit(record("mooncord.test", logging.INFO, "today"))

    assert (tmp_path / "mooncord.log").read_text().endswith("[main] today\n")
    assert "yesterday" not in (tmp_path / "mooncord.log").read_text()
    archives = sorted(path.name for path in tmp_path.glob("mooncord-*"))
    assert archives == [f"mooncord-{yesterday}-1.tar.gz", f"mooncord-{yesterday}.tar.gz"]
    with tarfile.open(tmp_path / f"mooncord-{yesterday}-1.tar.gz") as tar:
        assert tar.getnames() == [f"mooncord-{yesterday}-1.log"]
        assert b"yesterday" in tar.extractfile(tar.getmembers()[0]).read()
    assert oct((tmp_path / "mooncord.log").stat().st_mode & 0o777) == "0o600"
    assert not list(tmp_path.glob(".mooncord-*.tmp"))


def test_configure_logging_writes_in_the_background(tmp_path):
    root = logging.getLogger()
    before = list(root.handlers)
    writer = configure_logging({"logger": {"path": str(tmp_path), "disable_file": "false"}})
    try:
        success(logging.getLogger("mooncord.discord_bot"), "MoonCord is ready")
    finally:
        writer.stop()
        root.handlers = before
    lines = (tmp_path / "mooncord.log").read_text().splitlines()
    assert LINE.fullmatch(lines[-1]).groups() == ("[info] ", "main", "MoonCord is ready")
