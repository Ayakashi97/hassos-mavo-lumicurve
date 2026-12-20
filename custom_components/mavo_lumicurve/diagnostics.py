"""Diagnostics download: what the integration knows and which Bluetooth adapters hear the scale."""
from __future__ import annotations

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry) -> dict:
    c = entry.runtime_data
    if c is None:
        return {"scale": None}
    heard = []
    for d in bluetooth.async_scanner_devices_by_address(hass, c.address, connectable=False):
        a = d.advertisement
        heard.append({
            "adapter": d.scanner.name, "source": d.scanner.source, "can_connect": d.scanner.connectable, "rssi": a.rssi,
            "local_name": a.local_name, "service_uuids": a.service_uuids,
            "manufacturer_data": {k: v.hex() for k, v in a.manufacturer_data.items()},
            "service_data": {k: v.hex() for k, v in a.service_data.items()},
        })
    return {
        "address": c.address, "device_id": c.uid, "settings": c.settings, "brews": len(c.brews),
        "last_sync": c.last_sync.isoformat() if c.last_sync else None, "last_error": c.last_error, "last_trace": c._trace, "battery": c.battery,
        "syncing": c.syncing, "clock": {k: v for k, v in c.clock.items() if k != "tail"} | {"tail_chars": len(c.clock.get("tail", ""))},
        "heard_by": heard,
        "connectable_adapters": [s.name for s in bluetooth.async_current_scanners(hass) if s.connectable] if hasattr(bluetooth, "async_current_scanners") else None,
    }
