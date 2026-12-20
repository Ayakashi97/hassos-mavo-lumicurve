"""Config flow: Bluetooth discovery, manual pick, and an options form for all settings."""
from __future__ import annotations

import re
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak, async_discovered_service_info, async_last_service_info
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import NumberSelector, NumberSelectorConfig, SelectSelector, SelectSelectorConfig

from . import brews as brewlib
from .const import DOMAIN
from .protocol import is_scale


def _is_scale(info: BluetoothServiceInfoBleak) -> bool:
    return is_scale(info.name if info.name != info.address else None, info.address)


class MavoConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._info: BluetoothServiceInfoBleak | None = None
        self._warned: str | None = None

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        if not _is_scale(discovery_info):  # the fff0 rule also wakes on other cheap modules: drop those silently
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if any(e.data.get("address") == discovery_info.address for e in self._async_current_entries()):
            return self.async_abort(reason="already_configured")  # an entry whose address was changed by reconfigure
        self._info = discovery_info
        self.context["title_placeholders"] = {"name": self._name()}
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._info
        if user_input is not None:
            return self.async_create_entry(title=self._name(), data={"address": self._info.address})
        self._set_confirm_only()
        return self.async_show_form(step_id="confirm", description_placeholders={"name": self._name()})

    def _name(self) -> str:
        n = self._info.name if self._info and self._info.name != self._info.address else ""
        return n or f"Mavo Lumicurve ({self._info.address})"

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Address of the scale; empty = no scale yet. Typed, because a passive scan has no name and so cannot recognise the scale."""
        errors: dict[str, str] = {}
        if user_input is not None:
            addr = (user_input.get("address") or "").strip().upper()
            if not addr:
                return await self.async_step_no_scale()
            if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", addr):
                errors["address"] = "invalid_address"
            elif (err := self._reach_error(addr)) and self._warned != addr:
                errors["address"], self._warned = err, addr  # submitting the same address again adds it anyway
            else:
                await self.async_set_unique_id(addr)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=f"Mavo Lumicurve ({addr})", data={"address": addr})
        current = self._async_current_ids() | {e.data.get("address") for e in self._async_current_entries()}
        seen = [i for i in async_discovered_service_info(self.hass, False) if i.address not in current and _is_scale(i)]
        found = [i.address for i in sorted(seen, key=lambda i: (not i.connectable, -(i.rssi or -127)))]  # connectable and strongest first
        return self.async_show_form(step_id="user", errors=errors, data_schema=vol.Schema({vol.Optional("address", default=found[0] if found else ""): str}))

    def _reach_error(self, addr: str) -> str | None:
        """Home Assistant only connects through an adapter that has recently heard the scale and can connect."""
        if async_last_service_info(self.hass, addr, connectable=True):
            return None
        return "not_connectable" if async_last_service_info(self.hass, addr, connectable=False) else "not_heard"

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the scale's address (e.g. after a reset); brews, device and entities stay."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            addr = (user_input.get("address") or "").strip().upper()
            if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", addr):
                errors["address"] = "invalid_address"
            elif any(e.data.get("address") == addr and e.entry_id != entry.entry_id for e in self._async_current_entries()):
                return self.async_abort(reason="already_configured")
            elif (err := self._reach_error(addr)) and self._warned != addr:
                errors["address"], self._warned = err, addr
            else:
                return self.async_update_reload_and_abort(entry, data={**entry.data, "address": addr})
        return self.async_show_form(step_id="reconfigure", errors=errors,
                                    data_schema=vol.Schema({vol.Required("address", default=entry.data.get("address", "")): str}))

    async def async_step_no_scale(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """No scale in range: offer an entry without a scale, so the card is installed and shows example data until one is added."""
        if user_input is not None:
            if any(not e.data.get("address") for e in self._async_current_entries()):
                return self.async_abort(reason="already_configured")
            return self.async_create_entry(title="Mavo Lumicurve (no scale yet)", data={})
        return self.async_show_form(step_id="no_scale")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return MavoOptionsFlow()


def _num(lo: float, hi: float, step: float = 1, unit: str | None = None) -> NumberSelector:
    cfg = NumberSelectorConfig(min=lo, max=hi, step=step, mode="box")
    if unit:  # newer Home Assistant rejects unit_of_measurement=None ("expected str"), which broke the whole options form
        cfg["unit_of_measurement"] = unit
    return NumberSelector(cfg)


class MavoOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={k: v for k, v in user_input.items() if v not in (None, "")})
        cur = brewlib.options_from_settings(brewlib.settings_from_options(self.config_entry.options))
        schema: dict = {
            vol.Required("pourover_min_s", default=cur["pourover_min_s"]): _num(30, 600, 1, "s"),
            vol.Required("min_time_s", default=cur["min_time_s"]): _num(1, 60, 1, "s"),
            vol.Required("min_yield_g", default=cur["min_yield_g"]): _num(1, 100, 1, "g"),
            vol.Required("dose_min_g", default=cur["dose_min_g"]): _num(1, 50, 0.5, "g"),
            vol.Required("dose_max_g", default=cur["dose_max_g"]): _num(1, 50, 0.5, "g"),
            vol.Required("flow_value", default=cur["flow_value"]): SelectSelector(SelectSelectorConfig(options=["auto", "avg", "peak"], translation_key="flow_value")),
            vol.Required("min_sync_interval_min", default=cur["min_sync_interval_min"]): _num(1, 1440, 1, "min"),
            vol.Required("keep_curves", default=cur["keep_curves"]): _num(0, 2000, 10),
        }
        for mode in brewlib.MODES:
            for m in brewlib.METRICS:
                for end in ("min", "max"):
                    key = f"{mode}_{m}_{end}"
                    kw = {"description": {"suggested_value": cur.get(key)}}
                    schema[vol.Optional(key, **kw)] = _num(0, 1000, 0.1)
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
