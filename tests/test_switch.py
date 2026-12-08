"""Tests for the IntesisHome switch platform."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import setup_integration
from .conftest import MOCK_DEVICE, MOCK_DEVICE_ID

ZONE_1 = "switch.mock_device_zone_1"
ZONE_2 = "switch.mock_device_zone_2"


def _with_zones(mock_controller: MagicMock, zone_1, zone_2) -> None:
    """Make the mocked device report both zone datapoints."""
    device = {**MOCK_DEVICE, "zone_1": zone_1, "zone_2": zone_2}
    mock_controller.get_devices.return_value = {MOCK_DEVICE_ID: device}
    mock_controller.get_device.return_value = device
    mock_controller.get_device_property.side_effect = (
        lambda device_id, prop: device.get(prop)
    )
    mock_controller._set_value.return_value = True


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    with patch("custom_components.intesishome.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, entry)


async def test_no_zone_switches_without_datapoints(
    hass: HomeAssistant, mock_controller: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """A device that doesn't report uid 201/202 gets no zone switches."""
    await _setup(hass, mock_config_entry)

    assert hass.states.get(ZONE_1) is None
    assert hass.states.get(ZONE_2) is None


async def test_zone_switch_state(
    hass: HomeAssistant, mock_controller: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """1 is open (on), 0 is closed (off)."""
    _with_zones(mock_controller, 1, 0)
    await _setup(hass, mock_config_entry)

    assert hass.states.get(ZONE_1).state == STATE_ON
    assert hass.states.get(ZONE_1).name == "MOCK DEVICE Zone 1"
    assert hass.states.get(ZONE_2).state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "service", "uid", "value"),
    [
        (ZONE_1, SERVICE_TURN_ON, 201, 1),
        (ZONE_1, SERVICE_TURN_OFF, 201, 0),
        (ZONE_2, SERVICE_TURN_ON, 202, 1),
        (ZONE_2, SERVICE_TURN_OFF, 202, 0),
    ],
)
async def test_zone_switch_commands(
    hass: HomeAssistant,
    mock_controller: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    service: str,
    uid: int,
    value: int,
) -> None:
    """Turning a zone on/off writes 1/0 to its uid."""
    _with_zones(mock_controller, 0, 0)
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )

    mock_controller._set_value.assert_awaited_once_with(MOCK_DEVICE_ID, uid, value)


async def test_zone_switch_not_acknowledged_raises(
    hass: HomeAssistant, mock_controller: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """An unacknowledged write surfaces as an error instead of failing silently."""
    _with_zones(mock_controller, 0, 0)
    mock_controller._set_value.return_value = False
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: ZONE_1}, blocking=True
        )


async def test_zone_switches_with_unnamed_uids(
    hass: HomeAssistant, mock_controller: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """pyintesishome < 2.7.0 stores the zones as unknown_uid_201/202."""
    device = {**MOCK_DEVICE, "unknown_uid_201": 1, "unknown_uid_202": 0}
    mock_controller.get_devices.return_value = {MOCK_DEVICE_ID: device}
    mock_controller.get_device.return_value = device
    mock_controller._set_value.return_value = True
    await _setup(hass, mock_config_entry)

    assert hass.states.get(ZONE_1).state == STATE_ON
    assert hass.states.get(ZONE_2).state == STATE_OFF

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: ZONE_1}, blocking=True
    )
    mock_controller._set_value.assert_awaited_once_with(MOCK_DEVICE_ID, 201, 0)
