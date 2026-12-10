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
    "machine.proc_stats": {"cpu_temp": 51.2, "moonraker_stats": {"cpu_usage": 3.5}},
    "server.files.get_directory": {"disk_usage": {"total": 32 * 1024**3, "used": 8 * 1024**3, "free": 24 * 1024**3}},
    "machine.device_power.devices": {"devices": [{"device": "printer", "status": "on"}]},
}


def test_every_page_renders(sections):
    async def scenario():
        service, connection, _ = make_service(sections)

        async def call(method, params=None, timeout=10):
            return MOONRAKER.get(method, {})

        connection.call = call
        connection.event_count, connection.ready_since = 42, 1_700_000_000
        connection.state |= {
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
        for component in (*COMPONENTS, "mcu"):
            card = await info.card(component)
            pages[component] = ("\n".join(texts(card.view)), str(card.view.to_components()))
        return pages, info.components()

    pages, components = asyncio.run(scenario())
    assert "**Cores** 4" in pages["cpu"][0] and "51.2 °C" in pages["cpu"][0]
    assert "3.81 GB" in pages["memory"][0] and "24.00 GB" in pages["memory"][0]
    assert "25.00 %" in pages["system"][0] and "bookworm" in pages["system"][0]
    assert "5.00 %" in pages["klipper"][0]
    assert "stm32f446" in pages["mcu"][0] and "180.0 MHz" in pages["mcu"][0] and "2.00 %" in pages["mcu"][0]
    assert "printer" in pages["power_devices"][0] and "On" in pages["power_devices"][0]
    assert "42" in pages["moonraker_client"][0]
    assert "mooncord:select:systeminfo_select" in pages["cpu"][1]
    assert ("MCU", "mcu") in components and ("CPU", "cpu") in components
