"""Sensor platform for Dreame FP10 Air Purifier."""
import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    PERCENTAGE,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import (
    PROP_AQ_LEVEL,
    PROP_HUMIDITY,
    PROP_PM25,
    PROP_TEMPERATURE,
    PROP_TVOC,
    DreameAirPurifier,
)
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    entities = []
    for p in data["purifiers"]:
        entities.extend([DreamePM25Sensor(data["coordinator"], p), DreameAirQualitySensor(data["coordinator"], p),
                         DreameFilterLifeSensor(data["coordinator"], p), DreameFilterDaysLeftSensor(data["coordinator"], p),
                         DreameFilterUsedSensor(data["coordinator"], p), DreameDeviceLocationSensor(data["coordinator"], p),
                         DreameTemperatureSensor(data["coordinator"], p), DreameHumiditySensor(data["coordinator"], p),
                         DreameTVOCSensor(data["coordinator"], p)])
    async_add_entities(entities)

class DreameBaseSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    def __init__(self, coordinator, purifier: DreameAirPurifier, key: str, name: str):
        super().__init__(coordinator)
        self._purifier = purifier
        self._attr_unique_id = f"{purifier.unique_id}_{key}"
        self._attr_name = name
    @property
    def device_info(self):
        return {"identifiers": {(DOMAIN, self._purifier.unique_id)}, "name": self._purifier.name, "manufacturer": "Dreame", "model": self._purifier.model}
    @property
    def available(self): return super().available and self._purifier.available


class DreameEnvironmentSensor(DreameBaseSensor):
    """A sensor whose availability depends on its own cloud property."""

    _property: dict[str, int]

    def __init__(self, coordinator, purifier, key: str, name: str):
        super().__init__(coordinator, purifier, key, name)
        self._last_available = self.available

    @property
    def available(self) -> bool:
        return super().available and self._purifier.environment_property_available(self._property)

    @callback
    def _handle_coordinator_update(self) -> None:
        super()._handle_coordinator_update()
        available = self.available
        siid, piid = self._property["siid"], self._property["piid"]
        if available != self._last_available:
            _LOGGER.debug(
                "Purifier %s sensor (%s, %s) became %s",
                self._purifier.device_number, siid, piid, "available" if available else "unavailable",
            )
            self._last_available = available
        if _LOGGER.isEnabledFor(logging.DEBUG):
            state = self.hass.states.get(self.entity_id)
            _LOGGER.debug(
                "Purifier %s sensor (%s, %s) wrote Home Assistant state %s",
                self._purifier.device_number, siid, piid, state.state if state else "missing",
            )


class DreamePM25Sensor(DreameEnvironmentSensor):
    _property = PROP_PM25
    _attr_device_class = SensorDeviceClass.PM25
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = CONCENTRATION_MICROGRAMS_PER_CUBIC_METER
    _attr_icon = "mdi:molecule"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "pm25", "PM2.5")
    @property
    def native_value(self): return self._purifier.pm25

class DreameAirQualitySensor(DreameEnvironmentSensor):
    _property = PROP_AQ_LEVEL
    _attr_icon = "mdi:air-filter"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "air_quality", "Air Quality Level")
    @property
    def native_value(self): return self._purifier.air_quality_level

class DreameFilterLifeSensor(DreameBaseSensor):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:air-filter"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "filter_life", "HEPA Filter Life")
    @property
    def native_value(self): return self._purifier.filter_life

class DreameFilterDaysLeftSensor(DreameBaseSensor):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_icon = "mdi:calendar-clock"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "filter_days_left", "HEPA Filter Days Left")
    @property
    def native_value(self): return self._purifier.filter_days_left

class DreameFilterUsedSensor(DreameBaseSensor):
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_icon = "mdi:clock-outline"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "filter_used", "HEPA Filter Hours Used")
    @property
    def native_value(self): return self._purifier.filter_hours_used

class DreameDeviceLocationSensor(DreameBaseSensor):
    _attr_icon = "mdi:map-marker"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "device_location", "Device Location")
    @property
    def native_value(self): return self._purifier.device_location

class DreameTemperatureSensor(DreameEnvironmentSensor):
    _property = PROP_TEMPERATURE
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_icon = "mdi:thermometer"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "temperature", "Temperature")
    @property
    def native_value(self): return self._purifier.temperature

class DreameHumiditySensor(DreameEnvironmentSensor):
    _property = PROP_HUMIDITY
    _attr_device_class = SensorDeviceClass.HUMIDITY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:water-percent"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "humidity", "Humidity")
    @property
    def native_value(self): return self._purifier.humidity

class DreameTVOCSensor(DreameEnvironmentSensor):
    _property = PROP_TVOC
    _attr_device_class = SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = CONCENTRATION_MICROGRAMS_PER_CUBIC_METER
    _attr_icon = "mdi:molecule"
    def __init__(self, coordinator, purifier): super().__init__(coordinator, purifier, "tvoc", "TVOC")
    @property
    def native_value(self): return self._purifier.tvoc
