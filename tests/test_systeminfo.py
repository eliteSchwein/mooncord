import asyncio
from types import SimpleNamespace

from mooncord.systeminfo import COMPONENTS, SystemInfo
from test_status import make_service, texts

MOONRAKER = {
    "machine.system_info": {"system_info": {
        "cpu_info": {"cpu_count": 4, "processor": "aarch64", "model": "Pi 4", "total_memory": 4_000_000,
                     "memory_units": "kB", "bits": "64bit"},
        "distribution": {"name": "Debian 12", "codename": "bookworm"},
    }},
    "machine.proc_stats": {"cpu_temp": 51.2, "moonraker_stats": [{"cpu_usage": 3.5, "memory": 80_000}],
                           "system_cpu_usage": {"cpu": 12.5}, "system_uptime": 90_000, "websocket_connections": 3,
                           "system_memory": {"total": 4_000_000, "used": 1_000_000}},
    "server.files.get_directory": {"disk_usage": {"total": 32 * 1024**3, "used": 8 * 1024**3, "free": 24 * 1024**3}},
    "machine.device_power.devices": {"devices": [{"device": "printer", "status": "on"}]},
}


def test_every_page_renders(sections, monkeypatch):
    import mooncord.cards
    monkeypatch.setattr(mooncord.cards.time, "time", lambda: 1_800_000_000)  # the same timestamp on every card

    async def scenario():
        service, connection, _ = make_service(sections)

        async def call(method, params=None, timeout=10):
            return MOONRAKER.get(method, {})

        connection.call = call
        connection.event_count, connection.ready_since = 42, 1_700_000_000
        connection.state |= {
            "configfile": {"settings": {"temperature_sensor board": {"sensor_type": "temperature_mcu"}}},
            "temperature_sensor board": {"temperature": 38.25},
            "system_stats": {"sysload": 1.0, "cputime": 10.0, "memavail": 1_000_000},
            "mcu": {"mcu_version": "v0.12", "mcu_constants": {"MCU": "stm32f446"},
                    "last_stats": {"mcu_task_avg": 0.00002, "mcu_task_stddev": 0.00001, "mcu_awake": 0.01,
                                   "freq": 180_000_000}},
        }
        info = SystemInfo(service, SimpleNamespace(user=SimpleNamespace(id=123)))
        info.sample()
        connection.state["system_stats"]["cputime"] = 10.05
        info.sample()
        pages = {}
        for component in (*COMPONENTS, "cpu", "mcu"):
            card = await info.card(component)
            pages[component] = ("\n".join(texts(card.view)), str(card.view.to_components()), card.files)
        return pages, info.components()

    pages, components = asyncio.run(scenario())
    system, services, mcu = pages["system"][0], pages["services"][0], pages["mcu"][0]
    assert "**CPU** · 12.5 %" in system and "4 Cores · 51.2 °C" in system
    assert "**RAM** · 25.0 %" in system and "976.6 MB / 3.8 GB" in system
    assert "**Storage** · 25.0 %" in system and "8.0 GB / 32.0 GB" in system
    assert "bookworm" not in system and "Debian 12" in system and "1d 1h 0m" in system
    assert "**Klipper** · 5.0 %" in services and "**Moonraker** · 3.5 %" in services and "3 WebSockets" in services
    assert "42 Events" in services
    assert "## MCU" in mcu and "**Load** · 2.0 %" in mcu and "stm32f446 · 180.0 MHz · 38.2 °C" in mcu and "v0.12" in mcu
    assert "printer" in pages["power_devices"][0] and "On" in pages["power_devices"][0]
    for name in ("system", "services", "mcu"):
        assert [filename for filename, _ in pages[name][2]] == [f"{name}.png"]  # the ring chart, no icon
    assert pages["cpu"][0] == system  # old page names still work
    assert "'custom_id': 'mooncord:select:systeminfo_select'" in pages["system"][1]
    assert components == [("System", "system"), ("Services", "services"), ("MCU", "mcu"),
                          ("Power Devices", "power_devices"), ("Updates", "update")]
