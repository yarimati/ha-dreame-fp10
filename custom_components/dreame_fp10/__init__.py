"""Dreame FP10 Air Purifier integration."""
import logging
from asyncio import Lock
from datetime import timedelta
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import DreameAirPurifier, DreameCloudAPI
from .const import CONF_COUNTRY, DOMAIN, SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.FAN, Platform.LIGHT, Platform.SELECT, Platform.SENSOR, Platform.SWITCH, Platform.NUMBER, Platform.BUTTON]

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = DreameCloudAPI(entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], entry.data.get(CONF_COUNTRY, "us"))
    if not await hass.async_add_executor_job(api.login):
        return False
    devices = await hass.async_add_executor_job(api.get_purifiers)
    if not devices:
        return False
    purifiers = [DreameAirPurifier(api, device, number) for number, device in enumerate(devices, start=1)]
    poll_lock = Lock()

    async def async_update() -> None:
        # A manual refresh can arrive while a scheduled poll is in flight.
        async with poll_lock:
            started = monotonic()
            _LOGGER.debug("Polling cycle started for %s purifier(s)", len(purifiers))
            successful = 0
            for purifier in purifiers:
                if await hass.async_add_executor_job(purifier.update):
                    successful += 1
            _LOGGER.debug(
                "Polling cycle completed in %.2fs (%s/%s purifiers returned usable properties)",
                monotonic() - started, successful, len(purifiers),
            )
            if not successful:
                raise UpdateFailed("No purifier returned usable properties")

    coordinator = DataUpdateCoordinator(hass, _LOGGER, name=DOMAIN, update_method=async_update, update_interval=timedelta(seconds=SCAN_INTERVAL))
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {"coordinator": coordinator, "purifiers": purifiers, "api": api}
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
        return True
    return False
