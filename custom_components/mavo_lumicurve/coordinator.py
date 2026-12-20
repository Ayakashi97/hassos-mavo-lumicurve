"""Syncs the scale over Home Assistant's own Bluetooth stack (local adapter or ESPHome proxy) and keeps the brew history."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import brews as brewlib
from . import parser
from .const import DOMAIN, EVENT_SYNCED, RAW_KEEP_CHARS, STORE_VERSION
from .protocol import BATTERY_CHAR, LogDownloadError, download_log

_LOGGER = logging.getLogger(__name__)
def not_reachable(hass: HomeAssistant, address: str) -> str:
    """Why Home Assistant cannot connect: it only connects through an adapter that recently heard the scale and can connect."""
    if any(not d.scanner.connectable for d in bluetooth.async_scanner_devices_by_address(hass, address, connectable=False)):
        return ("the scale is only heard by Bluetooth proxies that cannot connect (e.g. Shelly, passive ESPHome proxy); "
                "a USB/built-in adapter or an ESPHome proxy with active connections must be in range")
    return "no Bluetooth adapter or proxy has heard the scale recently (wake it up; check range and that the Mavo app is closed)"


TSV = 2  # stored time version: 2 = clock model (parser.parse_sync); a higher value re-reads the kept raw logs once
RETRY_S = 30


class MavoCoordinator:
    """Push-style coordinator: the scale only advertises while awake, so a sync starts when HA sees it."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass, self.entry = hass, entry
        self.uid: str = entry.unique_id or entry.data["address"]  # stable id of device and entities (first address)
        self.address: str = entry.data.get("address") or self.uid  # where to connect; can change (reconfigure) without new entities
        self.last_error: str | None = None
        self.store: Store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.raw_store: Store = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.raw")
        self.brews: list[dict] = []
        self.notes: dict[str, dict] = {}
        self.last_sync: datetime | None = None
        self.battery: int | None = None
        self.syncing = False
        self._trace: list[str] = []
        self._lock = asyncio.Lock()
        self._listeners: list[CALLBACK_TYPE] = []
        self._poll_task: asyncio.Task | None = None
        self.clock: dict = {}  # parser context between reads: scale date, offset to real time (UTC), unfinished tail

    @property
    def settings(self) -> dict:
        return brewlib.settings_from_options(self.entry.options)

    async def async_start(self) -> None:
        data = await self.store.async_load() or {}
        self.brews, self.notes, self.clock = data.get("brews", []), data.get("notes", {}), data.get("clock", {})
        if data.get("last_sync"):
            self.last_sync = dt_util.parse_datetime(data["last_sync"])
        if data.get("tsv") != TSV:
            await self._migrate_times()
        self.entry.async_on_unload(
            bluetooth.async_register_callback(
                self.hass,
                self._on_advertisement,
                bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True),
                bluetooth.BluetoothScanningMode.ACTIVE,
            )
        )

    def _local(self, iso: str) -> str:
        return dt_util.as_local(dt_util.parse_datetime(iso)).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _utc(iso: str) -> datetime:
        """synced_at of a kept raw log as naive UTC (older logs stored local time without an offset)."""
        d = datetime.fromisoformat(iso)
        return dt_util.as_utc(d if d.tzinfo else d.replace(tzinfo=dt_util.get_default_time_zone())).replace(tzinfo=None)

    def _to_local(self, brews: list[dict]) -> list[dict]:
        """The parser works in UTC (no daylight saving jumps); stored times are local for display."""
        for b in brews:
            if b.get("real_ts"):
                b["real_ts"] = dt_util.as_local(datetime.strptime(b["real_ts"], parser.FMT).replace(tzinfo=UTC)).strftime(parser.FMT)
        return brews

    async def _migrate_times(self) -> None:
        """Once per parser version: re-read every kept raw log in order with the clock model and correct the stored times
        (also doses and brews that a read had split), then stamp what is still unknown with the time it was added."""
        ctx: dict = {}
        fixed = 0
        for log in (await self.raw_store.async_load() or {}).get("logs", []):
            parsed, ctx = await self.hass.async_add_executor_job(parser.parse_sync, ctx.get("tail", "") + log["text"], self._utc(log["synced_at"]), self.settings, ctx)
            self.brews, added = brewlib.merge(self.brews, self._to_local(parsed), dt_util.utcnow().isoformat(), override=True)
            brewlib.place(self.brews, added)
            fixed += len(added)
        if ctx:
            self.clock = ctx
        n = brewlib.backfill(self.brews, self._local)
        _LOGGER.info("Brew times re-read from the kept logs (%d brews added, %d stamped from the time they were added)", fixed, n)
        await self._save()

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> Callable[[], None]:
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    @callback
    def _on_advertisement(self, _info, _change) -> None:
        """The scale only advertises while it is awake: the first advertisement starts the read loop."""
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = self.entry.async_create_background_task(self.hass, self._poll(), f"{DOMAIN} poll")

    async def _poll(self) -> None:
        """Read now, then every `min_sync_interval_min` minutes while the scale is awake; two failed reads in a row = it is off.
        A failed read is retried after 30 s. The next advertisement (next wake-up) starts the loop again."""
        fails, any_ok = 0, False
        while fails < 2:
            ok = await self.async_sync()
            fails, any_ok = (0, True) if ok else (fails + 1, any_ok)
            await asyncio.sleep(self.settings["min_sync_interval_min"] * 60 if ok else RETRY_S)
        if any_ok:  # failures after a good read: the scale switched off, that is normal
            _LOGGER.debug("%s is off (two failed reads), waiting for the next wake-up", self.address)
        else:  # woke up but could not be read at all: say why, once per wake-up
            _LOGGER.warning("%s was seen but could not be read: %s", self.address, self.last_error)

    async def async_sync(self, manual: bool = False) -> bool:
        """Connect, download the log, merge new brews. Safe to call at any time; only one sync runs. Returns False when the read failed.
        `manual` (the Sync now button): the trace of every step is logged as one warning (HA logs warnings by default), no debug logging needed."""
        if self._lock.locked():
            if manual:
                _LOGGER.warning("Manual sync of %s: a read is already running, try again in a minute", self.address)
            return True
        self._trace = []
        async with self._lock:
            self.syncing = True
            self._notify()
            try:
                await self._sync()
                self.last_error = None
                return True
            except (LogDownloadError, BleakError, TimeoutError) as err:
                self.last_error = str(err) or type(err).__name__
                self._step("failed: %s", self.last_error)  # the loop decides what is worth a warning
                return False
            except Exception as err:  # keep the loop from dying silently
                self.last_error = f"{type(err).__name__}: {err}"
                _LOGGER.exception("Unexpected error while syncing %s", self.address)
                return False
            finally:
                if manual:
                    _LOGGER.warning("Manual sync of %s %s:\n  %s", self.address, "failed" if self.last_error else "done", "\n  ".join(self._trace))
                self.syncing = False
                self._notify()

    def _step(self, msg: str, *args) -> None:
        """One step of a read: debug log, and kept for the trace of a manual sync."""
        line = msg % args if args else msg
        self._trace.append(f"{dt_util.now().strftime('%H:%M:%S')} {line}")
        _LOGGER.debug("Sync %s: %s", self.address, line)

    async def _sync(self) -> None:
        heard = bluetooth.async_scanner_devices_by_address(self.hass, self.address, connectable=False)
        self._step("heard by %s", ", ".join(f"{d.scanner.name} (rssi {d.advertisement.rssi}, {'can connect' if d.scanner.connectable else 'listen only'})" for d in heard) or "no adapter")
        device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        # HA remembers a scale for minutes after it switched off; connecting then only burns ~36 s. Awake, it advertises about every second.
        if device is None or not any(d.scanner.connectable for d in heard):
            raise BleakError(not_reachable(self.hass, self.address))
        self._step("connecting")
        client: BleakClient = await establish_connection(BleakClientWithServiceCache, device, self.entry.title, max_attempts=3)
        try:
            synced_at = dt_util.utcnow().replace(tzinfo=None)  # the log's last line is this very connection
            self._step("connected, MTU %s", getattr(client, "mtu_size", "?"))
            try:
                self.battery = (await client.read_gatt_char(BATTERY_CHAR))[0]
                self._step("battery %s %%", self.battery)
            except (BleakError, IndexError) as err:
                self._step("no battery value (%s)", err)  # battery is optional
            self._step("downloading the log")
            text = await download_log(client)
            self._step("log downloaded: %d chars", len(text))
        finally:
            await client.disconnect()
        await self._keep_raw(text, synced_at)  # reading erases the log on the scale: keep the text before anything can go wrong
        parsed, clock = await self.hass.async_add_executor_job(parser.parse_sync, self.clock.get("tail", "") + text, synced_at, self.settings, self.clock)
        self.clock = clock
        seen = self._local(synced_at.replace(tzinfo=UTC).isoformat())
        self.brews, added = brewlib.merge(self.brews, self._to_local(parsed), dt_util.utcnow().isoformat(), seen)
        brewlib.prune_curves(self.brews, self.settings)
        self.last_sync = dt_util.utcnow()
        await self._save()
        self._step("parsed: %d brews in this log, %d new, %d stored", len(parsed), len(added), len(self.brews))
        _LOGGER.info("Synced %s: %d chars of log, %d log brews, %d new", self.address, len(text), len(parsed), len(added))
        _LOGGER.debug("Log starts %r ... ends %r", text[:300], text[-300:])
        if added:
            self.hass.bus.async_fire(EVENT_SYNCED, {"entry_id": self.entry.entry_id, "new": len(added)})

    async def _keep_raw(self, text: str, synced_at: datetime) -> None:
        """Keep the latest raw logs (at most RAW_KEEP_CHARS), so a parser fix can re-read them."""
        logs = (await self.raw_store.async_load() or {}).get("logs", [])
        logs.append({"synced_at": synced_at.replace(tzinfo=UTC).isoformat(), "text": text})
        while len(logs) > 1 and sum(len(x["text"]) for x in logs) > RAW_KEEP_CHARS:
            logs.pop(0)
        await self.raw_store.async_save({"logs": logs})

    async def async_import(self, old: list[dict]) -> int:
        """Add brews read elsewhere (service mavo_lumicurve.import_brews). Returns how many were new."""
        self.brews, added = brewlib.import_history(self.brews, old, dt_util.utcnow().isoformat(), self._local(dt_util.utcnow().isoformat()))
        brewlib.prune_curves(self.brews, self.settings)
        await self._save()
        self.hass.bus.async_fire(EVENT_SYNCED, {"entry_id": self.entry.entry_id, "new": len(added)})
        self._notify()
        return len(added)

    async def _save(self) -> None:
        await self.store.async_save({"tsv": TSV, "clock": self.clock, "brews": self.brews, "notes": self.notes, "last_sync": self.last_sync.isoformat() if self.last_sync else None})

    async def async_set_note(self, brew_id: str, stars: int, bean: str, note: str) -> None:
        if stars or bean or note:
            self.notes[brew_id] = {"stars": stars, "bean": bean, "note": note}
        else:
            self.notes.pop(brew_id, None)
        await self._save()
        self.hass.bus.async_fire(EVENT_SYNCED, {"entry_id": self.entry.entry_id, "new": 0})

    def payload(self) -> dict:
        s = self.settings
        return {
            "brews": brewlib.public(self.brews, s, self.notes),
            "settings": s,
            "last_sync": self.last_sync.isoformat() if self.last_sync else None,
            "battery": self.battery,
        }

    def valid_brews(self) -> list[dict]:
        s = self.settings
        return [d for d in (brewlib.derive(b, s) for b in self.brews) if d["valid"]]
