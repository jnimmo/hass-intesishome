"""Switch platform for IntesisHome."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pyintesishome import IntesisBase

from homeassistant import config_entries, core
from homeassistant.components.switch import (
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import CONF_HOST, EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import IntesisEntity, has_device_property


@dataclass(frozen=True, kw_only=True)
class IntesisSwitchEntityDescription(SwitchEntityDescription):
    """Describes an IntesisHome switch."""

    is_on_fn: Callable[[IntesisBase, str], bool | None]
    turn_on_fn: Callable[[IntesisBase, str], Awaitable[bool]]
    turn_off_fn: Callable[[IntesisBase, str], Awaitable[bool]]
    required_property: str
    # Also accepted in place of required_property: the unknown_uid_<n> key
    # pyintesishome stores a datapoint under before it has a name for it.
    fallback_property: str | None = None


def _zone_value(controller: IntesisBase, device_id: str, zone: int, uid: int):
    """Return a zone's raw value under either of the names it can carry.

    pyintesishome names uids 201/202 zone_1/zone_2 from 2.7.0; older releases
    store them as unknown_uid_201/unknown_uid_202.
    """
    device = controller.get_device(device_id) or {}
    if f"zone_{zone}" in device:
        return device[f"zone_{zone}"]
    return device.get(f"unknown_uid_{uid}")


SWITCH_TYPES: tuple[IntesisSwitchEntityDescription, ...] = (
    IntesisSwitchEntityDescription(
        key="remote_controller_lock",
        translation_key="remote_controller_lock",
        entity_category=EntityCategory.CONFIG,
        icon="mdi:remote-off",
        required_property="remote_controller_lock",
        is_on_fn=lambda controller, device_id: controller.get_device_property(
            device_id, "remote_controller_lock"
        )
        == 1,
        turn_on_fn=lambda controller, device_id: controller._set_value(
            device_id, 12, 1
        ),
        turn_off_fn=lambda controller, device_id: controller._set_value(
            device_id, 12, 0
        ),
    ),
    *(
        IntesisSwitchEntityDescription(
            key=f"zone_{zone}",
            translation_key="zone",
            translation_placeholders={"zone": str(zone)},
            icon="mdi:valve",
            required_property=f"zone_{zone}",
            fallback_property=f"unknown_uid_{uid}",
            is_on_fn=lambda controller, device_id, zone=zone, uid=uid: (
                _zone_value(controller, device_id, zone, uid) == 1
            ),
            turn_on_fn=lambda controller, device_id, uid=uid: controller._set_value(
                device_id, uid, 1
            ),
            turn_off_fn=lambda controller, device_id, uid=uid: controller._set_value(
                device_id, uid, 0
            ),
        )
        # Zones (dampers): 0 is closed, 1 is open.
        for zone, uid in ((1, 201), (2, 202))
    ),
)


async def async_setup_entry(
    hass: core.HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create switch entities for each datapoint the device advertises."""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    controller: IntesisBase = entry_data["controller"]
    host: str | None = entry_data["config"].get(CONF_HOST)

    async_add_entities(
        IntesisSwitch(controller, device_id, ih_device, host, description)
        for device_id, ih_device in (controller.get_devices() or {}).items()
        for description in SWITCH_TYPES
        if any(
            has_device_property(controller, device_id, prop)
            for prop in (description.required_property, description.fallback_property)
            if prop
        )
    )


class IntesisSwitch(IntesisEntity, SwitchEntity):
    """A switch entity for an Intesis controller."""

    entity_description: IntesisSwitchEntityDescription

    def __init__(
        self,
        controller: IntesisBase,
        device_id: str,
        ih_device: dict,
        host: str | None,
        description: IntesisSwitchEntityDescription,
    ) -> None:
        """Initialize the switch."""
        super().__init__(controller, device_id, ih_device, host)
        self.entity_description = description
        self._attr_unique_id = f"{device_id}-{description.key}"

    @property
    def is_on(self) -> bool | None:
        """Return True if switch is on."""
        return self.entity_description.is_on_fn(self._controller, self._device_id)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        if not await self.entity_description.turn_on_fn(
            self._controller, self._device_id
        ):
            raise HomeAssistantError(
                f"IntesisHome did not acknowledge turning on {self.entity_id}"
            )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        if not await self.entity_description.turn_off_fn(
            self._controller, self._device_id
        ):
            raise HomeAssistantError(
                f"IntesisHome did not acknowledge turning off {self.entity_id}"
            )
