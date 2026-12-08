# pylint: disable=duplicate-code
"""Support for IntesisHome and airconwithme Smart AC Controllers."""
from __future__ import annotations

import logging

from pyintesishome import IntesisBase

from homeassistant import config_entries, core
from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    SWING_OFF,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, CONF_HOST, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import IntesisEntity

_LOGGER = logging.getLogger(__name__)

MAP_IH_TO_HVAC_MODE = {
    "auto": HVACMode.HEAT_COOL,
    "cool": HVACMode.COOL,
    "dry": HVACMode.DRY,
    "fan": HVACMode.FAN_ONLY,
    "heat": HVACMode.HEAT,
    "off": HVACMode.OFF,
}
MAP_HVAC_MODE_TO_IH = {v: k for k, v in MAP_IH_TO_HVAC_MODE.items()}

MAP_IH_TO_PRESET_MODE = {
    "eco": PRESET_ECO,
    "comfort": PRESET_COMFORT,
    "powerful": PRESET_BOOST,
}
MAP_PRESET_MODE_TO_IH = {v: k for k, v in MAP_IH_TO_PRESET_MODE.items()}

_VANE_POSITIONS = {
    SWING_OFF: "auto/stop",
    "Swing": "swing",
    **{f"Position{n}": f"manual{n}" for n in range(1, 10)},
}
MAP_SWING_TO_IH = _VANE_POSITIONS
MAP_HORIZONTAL_SWING_TO_IH = _VANE_POSITIONS
MAP_IH_TO_SWING = {v: k for k, v in _VANE_POSITIONS.items()}

MAP_STATE_ICONS = {
    HVACMode.COOL: "mdi:snowflake",
    HVACMode.DRY: "mdi:water-off",
    HVACMode.FAN_ONLY: "mdi:fan",
    HVACMode.HEAT: "mdi:white-balance-sunny",
    HVACMode.HEAT_COOL: "mdi:cached",
}


def _swing_names_from_controller_list(ih_positions: list[str] | None) -> list[str]:
    """Translate the controller's IH-name swing positions into HA names.

    Unknown IH positions are logged at warning level and skipped.
    """
    if not ih_positions:
        return []
    names: list[str] = []
    for ih in ih_positions:
        ha = MAP_IH_TO_SWING.get(ih)
        if ha is None:
            _LOGGER.warning("Unexpected swingmode reported by device: %s", ih)
            continue
        names.append(ha)
    return names

async def async_setup_entry(
    hass: core.HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create climate entities from config flow.

    The controller is constructed in __init__.async_setup_entry and stored
    on hass.data so every platform shares one TCP session.
    """
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    controller: IntesisBase = entry_data["controller"]
    host: str | None = entry_data["config"].get(CONF_HOST)
    ih_devices = controller.get_devices() or {}
    async_add_entities(
        [
            IntesisAC(ih_device_id, device, controller, host)
            for ih_device_id, device in ih_devices.items()
        ],
        update_before_add=True,
    )


# pylint: disable=too-many-instance-attributes, too-many-arguments, too-many-public-methods
class IntesisAC(IntesisEntity, ClimateEntity):
    """Represents an Intesishome air conditioning device."""

    _enable_turn_on_off_backwards_compatibility = False
    # The AC unit is the device's primary feature, so it carries the device's
    # own name. This keeps friendly_name byte-identical to what it was before
    # has_entity_name was adopted, so no existing install sees a rename.
    _attr_name = None

    def __init__(self, ih_device_id, ih_device, controller, host=None) -> None:
        """Initialize the thermostat."""
        super().__init__(controller, ih_device_id, ih_device, host)
        self._host: str | None = host
        self._available: bool = False
        self._setpoint_step: float = 1.0
        self._current_temp: float = None
        self._max_temp: float = None
        self._attr_hvac_modes = []
        self._min_temp: int = None
        self._target_temp: float = None
        self._outdoor_temp: float = None
        self._hvac_mode: HVACMode = None
        self._preset: str = None
        self._preset_list: list[str] = [PRESET_ECO, PRESET_COMFORT, PRESET_BOOST]
        self._run_hours: int = None
        self._rssi = None
        self._swing_list: list[str] = []
        self._swing_horizontal_list: list[str] = []
        self._vvane: str = None
        self._hvane: str = None
        self._power: bool = False
        self._fan_speed = None
        self._attr_supported_features = 0
        self._power_consumption_heat = None
        self._power_consumption_cool = None

        # On / off support
        self._attr_supported_features |= ClimateEntityFeature.TURN_ON
        self._attr_supported_features |= ClimateEntityFeature.TURN_OFF

        # Setpoint support
        if controller.has_setpoint_control(ih_device_id):
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE

        # Setup swing lists. Positions advertised by the device are
        # translated to user-facing names via MAP_IH_TO_SWING; anything
        # not in the map is logged and skipped.
        self._swing_list = _swing_names_from_controller_list(
            controller.get_vertical_swing_list(ih_device_id)
        )
        self._swing_horizontal_list = _swing_names_from_controller_list(
            controller.get_horizontal_swing_list(ih_device_id)
        )
        if self._swing_list:
            self._attr_supported_features |= ClimateEntityFeature.SWING_MODE
        if self._swing_horizontal_list:
            self._attr_supported_features |= ClimateEntityFeature.SWING_HORIZONTAL_MODE

        # Setup fan speeds
        self._fan_modes = controller.get_fan_speed_list(ih_device_id)
        if self._fan_modes:
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE

        # Preset support
        if ih_device.get("climate_working_mode"):
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE

        # Setup HVAC modes
        if modes := controller.get_mode_list(ih_device_id):
            mode_list = []
            for mode in modes:
                if mode in MAP_IH_TO_HVAC_MODE:
                    mode_list.append(MAP_IH_TO_HVAC_MODE[mode])
                else:
                    _LOGGER.warning("Unexpected mode: %s", mode)
            self._attr_hvac_modes.extend(mode_list)
        self._attr_hvac_modes.append(HVACMode.OFF)

    async def async_added_to_hass(self):
        """Subscribe to event updates.

        The controller is already connected by the time the entity is
        added (see __init__.async_setup_entry) so the base class only needs to
        register the state-update callback.
        """
        _LOGGER.debug("Added climate device with state: %s", repr(self._ih_device))
        await super().async_added_to_hass()

    @property
    def native_temperature_unit(self):
        """Intesishome API uses celsius on the backend."""
        return UnitOfTemperature.CELSIUS

    @property
    def extra_state_attributes(self):
        """Return the device specific state attributes."""
        attrs = {}
        if self._outdoor_temp is not None:
            attrs["outdoor_temp"] = self._outdoor_temp
        if self._power_consumption_heat:
            attrs["power_consumption_heat_kw"] = round(
                self._power_consumption_heat / 1000, 1
            )
        if self._power_consumption_cool:
            attrs["power_consumption_cool_kw"] = round(
                self._power_consumption_cool / 1000, 1
            )

        return attrs

    @property
    def unique_id(self):
        """Return unique ID for this device.

        Deliberately the bare device_id, not a suffixed key like the sensor
        entities use. This looks inconsistent but must not be "fixed":
        changing it would orphan every existing user's climate entity, taking
        its history and any automations referencing it with it.
        """
        return self._device_id

    @property
    def target_temperature_step(self) -> float:
        """Return whether setpoint should be whole or half degree precision."""
        return self._setpoint_step

    @property
    def preset_modes(self):
        """Return a list of HVAC preset modes."""
        return self._preset_list

    @property
    def preset_mode(self):
        """Return the current preset mode."""
        return self._preset
    
    def _expect_ack(self, success: bool, description: str) -> None:
        """Raise HomeAssistantError when a controller SET returns False.

        The library's set_* methods return True when the cloud
        acknowledges the command and False on timeout or invalid input.
        Surface that as a service-call error so the user sees a
        notification instead of a silently-dropped change.
        """
        if not success:
            raise HomeAssistantError(
                f"IntesisHome did not acknowledge {description}"
            )

    async def async_turn_on(self) -> None:
        """Turn device on."""
        ok = await self._controller.set_power_on(self._device_id)
        self._expect_ack(ok, "power on")
        self._power = True

    async def async_turn_off(self) -> None:
        """Turn device off."""
        ok = await self._controller.set_power_off(self._device_id)
        self._expect_ack(ok, "power off")
        self._power = False

    async def async_toggle(self) -> None:
        """Toggle device status."""
        if not self._controller.is_on(self._device_id):
            await self.async_turn_on()
        else:
            await self.async_turn_off()

    async def async_set_temperature(self, **kwargs):
        """Set new target temperature."""
        if hvac_mode := kwargs.get(ATTR_HVAC_MODE):
            await self.async_set_hvac_mode(hvac_mode)

        if temperature := kwargs.get(ATTR_TEMPERATURE):
            _LOGGER.debug("Setting %s to %s degrees", self._device_type, temperature)
            ok = await self._controller.set_temperature(self._device_id, temperature)
            self._expect_ack(ok, f"temperature {temperature}")
            self._target_temp = temperature

        # Write updated temperature to HA state to avoid flapping (API confirmation is slow)
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set operation mode."""
        _LOGGER.debug("Setting %s to %s mode", self._device_type, hvac_mode)
        if hvac_mode == HVACMode.OFF:
            ok = await self._controller.set_power_off(self._device_id)
            self._expect_ack(ok, "power off")
            self._power = False
            # Write changes to HA, API can be slow to push changes
            self.async_write_ha_state()
            return

        # First check device is turned on
        if not self._controller.is_on(self._device_id):
            ok = await self._controller.set_power_on(self._device_id)
            self._expect_ack(ok, "power on")
            self._power = True

        # Set the mode
        ok = await self._controller.set_mode(
            self._device_id, MAP_HVAC_MODE_TO_IH[hvac_mode]
        )
        self._expect_ack(ok, f"HVAC mode {hvac_mode}")

        # Send the temperature again in case changing modes has changed it.
        # Best-effort; a failure to re-apply isn't worth a user-facing
        # error since the explicit hvac-mode change already landed.
        if self._target_temp:
            await self._controller.set_temperature(self._device_id, self._target_temp)

        # Updates can take longer than 2 seconds, so update locally
        self._hvac_mode = hvac_mode
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode):
        """Set fan mode (from quiet, low, medium, high, auto)."""
        ok = await self._controller.set_fan_speed(self._device_id, fan_mode)
        self._expect_ack(ok, f"fan mode {fan_mode!r}")

        # Updates can take longer than 2 seconds, so update locally
        self._fan_speed = fan_mode
        self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode):
        """Set preset mode."""
        ih_preset_mode = MAP_PRESET_MODE_TO_IH.get(preset_mode)
        ok = await self._controller.set_preset_mode(self._device_id, ih_preset_mode)
        self._expect_ack(ok, f"preset mode {preset_mode!r}")

    async def async_set_swing_mode(self, swing_mode):
        """Set the vertical vane."""
        if swingmode := MAP_SWING_TO_IH.get(swing_mode):
            ok = await self._controller.set_vertical_vane(
                self._device_id, swingmode
            )
            self._expect_ack(ok, f"vertical vane {swing_mode!r}")

    async def async_set_swing_horizontal_mode(self, swing_mode):
        """Set the horizontal vane."""
        if swingmode := MAP_SWING_TO_IH.get(swing_mode):
            ok = await self._controller.set_horizontal_vane(
                self._device_id, swingmode
            )
            self._expect_ack(ok, f"horizontal vane {swing_mode!r}")

    async def async_update(self):
        """Copy values from controller dictionary to climate device."""
        # Update values from controller's device dictionary
        self._available = self._controller.is_available
        self._current_temp = self._controller.get_temperature(self._device_id)
        self._fan_speed = self._controller.get_fan_speed(self._device_id)
        self._power = self._controller.is_on(self._device_id)
        self._min_temp = self._controller.get_min_setpoint(self._device_id)
        self._max_temp = self._controller.get_max_setpoint(self._device_id)
        self._rssi = self._controller.get_rssi(self._device_id)
        self._run_hours = self._controller.get_run_hours(self._device_id)
        self._target_temp = self._controller.get_setpoint(self._device_id)
        self._outdoor_temp = self._controller.get_outdoor_temperature(self._device_id)

        # Operation mode
        mode = self._controller.get_mode(self._device_id)
        self._hvac_mode = MAP_IH_TO_HVAC_MODE.get(mode)

        # Preset mode
        preset = self._controller.get_preset_mode(self._device_id)
        self._preset = MAP_IH_TO_PRESET_MODE.get(preset)

        # Swing mode
        self._vvane = self._controller.get_vertical_swing(self._device_id)
        self._hvane = self._controller.get_horizontal_swing(self._device_id)

        # Power usage
        self._power_consumption_heat = self._controller.get_heat_power_consumption(
            self._device_id
        )
        self._power_consumption_cool = self._controller.get_cool_power_consumption(
            self._device_id
        )

        if not self._attr_supported_features:
            if self._fan_modes:
                self._attr_supported_features |= ClimateEntityFeature.FAN_MODE
            if self._controller.has_setpoint_control(self._device_id):
                self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE
            if len(self._swing_list) > 0:
                self._attr_supported_features |= ClimateEntityFeature.SWING_MODE
            if len(self._swing_horizontal_list) > 0:
                self._attr_supported_features |= ClimateEntityFeature.SWING_HORIZONTAL_MODE
            if self._ih_device.get("climate_working_mode"):
                self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE

    @property
    def icon(self):
        """Return the icon for the current state."""
        icon = None
        if self._power:
            icon = MAP_STATE_ICONS.get(self._hvac_mode)
        return icon

    async def async_update_callback(self, device_id=None):
        """Let HA know there has been an update from the controller."""
        # Track availability transitions for logging. This follows
        # is_available rather than is_connected so it logs when state
        # actually stops arriving, not on every cloud push-socket drop --
        # those are routine since pyintesishome 2.3.0 stopped reconnecting
        # the socket and moved state onto HTTPS polling.
        if self._controller and not self._controller.is_available and self._available:
            self._available = False
            _LOGGER.info("No longer receiving state from the %s API", self._device_type)
        elif self._controller and self._controller.is_available and not self._available:
            self._available = True
            _LOGGER.debug("Receiving state from the %s API again", self._device_type)

        await super().async_update_callback(device_id)

    @property
    def min_temp(self):
        """Return the minimum temperature for the current mode of operation."""
        return self._min_temp

    @property
    def max_temp(self):
        """Return the maximum temperature for the current mode of operation."""
        return self._max_temp

    @property
    def fan_mode(self):
        """Return whether the fan is on."""
        return self._fan_speed

    @property
    def swing_mode(self):
        """Return the current vertical vane position as an HA-facing name."""
        if self._vvane is None:
            return None
        return MAP_IH_TO_SWING.get(self._vvane)

    @property
    def swing_horizontal_mode(self):
        """Return the current horizontal vane position as an HA-facing name."""
        if self._hvane is None:
            return None
        return MAP_IH_TO_SWING.get(self._hvane)

    @property
    def fan_modes(self):
        """List of available fan modes."""
        return self._fan_modes

    @property
    def swing_modes(self):
        """List of available vertical swing positions."""
        return self._swing_list
    
    @property
    def swing_horizontal_modes(self):
        """List of available horizontal swing positions."""
        return self._swing_horizontal_list

    # No `available` override: IntesisEntity.available reads
    # controller.is_available live. The old override served a cached
    # `_connected` flag that could only be refreshed by an update, so an
    # entity that stopped receiving updates kept reporting available. The
    # cached flag survives purely to detect transitions for logging.

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._current_temp

    @property
    def hvac_mode(self) -> HVACMode:
        """Return the current mode of operation if unit is on."""
        if self._power:
            return self._hvac_mode
        return HVACMode.OFF

    @property
    def native_target_temperature(self) -> float | None:
        """Return the current setpoint temperature if unit is on."""

        # Don't show temperature for FAN_ONLY mode (no temperature control)
        if self.hvac_mode == HVACMode.FAN_ONLY:
            return None

        # Return setpoint for all other modes, even when off
        return self._target_temp


    # Home Assistant 2026.11 renamed these to native_*; the old names are
    # deprecated there and removed in 2027.11. Older releases only read the
    # old names, so alias them back there - and only there, so newer releases
    # don't log a deprecation warning for overriding them.
    if not hasattr(ClimateEntity, "native_temperature_unit"):
        temperature_unit = native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature
