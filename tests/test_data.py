"""Tests for Sensi data component."""

import copy
from datetime import datetime
import json
import logging
from pathlib import Path
import time

import pytest

from custom_components.sensi.coordinator import SensiDevice
from custom_components.sensi.data import (
    TOKEN_EXPIRY_SKEW_SECONDS,
    ActiveSavingsEventState,
    AuthenticationConfig,
    CirculatingFan,
    DemandResponse,
    DemandStatus,
    FanMode,
    Firmware,
    HumidityControl,
    OperatingMode,
    State,
    ThermostatInfo,
    get_hvac_mode_from_operating_mode,
    get_operating_mode_from_hvac_mode,
    get_setpoint_mode,
)
from custom_components.sensi.utils import redact_identifier
from homeassistant.components.climate import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.util import dt as dt_util


class TestOperatingMode:
    """Test cases for OperatingMode enum."""

    def test_operating_mode_values(self):
        """Test OperatingMode enum values."""
        assert OperatingMode.OFF == "off"
        assert OperatingMode.AUX == "aux"
        assert OperatingMode.HEAT == "heat"
        assert OperatingMode.COOL == "cool"
        assert OperatingMode.AUTO == "auto"
        assert OperatingMode.UNKNOWN == "unknown"


@pytest.mark.parametrize(
    ("operating_mode", "expected_hvac"),
    [
        (OperatingMode.HEAT, HVACMode.HEAT),
        (OperatingMode.AUX, HVACMode.HEAT),
        (OperatingMode.COOL, HVACMode.COOL),
        (OperatingMode.AUTO, HVACMode.AUTO),
        (OperatingMode.OFF, HVACMode.OFF),
        (OperatingMode.UNKNOWN, None),
    ],
)
def test_hvac_mode_from_operating_mode(operating_mode, expected_hvac) -> None:
    """Test converting OperatingMode.HEAT to HVACMode."""
    assert get_hvac_mode_from_operating_mode(operating_mode) == expected_hvac


@pytest.mark.parametrize(
    ("hvac", "expected_operating_mode"),
    [
        (HVACMode.HEAT, OperatingMode.HEAT),
        (HVACMode.COOL, OperatingMode.COOL),
        (HVACMode.AUTO, OperatingMode.AUTO),
        (
            HVACMode.OFF,
            OperatingMode.OFF,
        ),
        (HVACMode.DRY, None),
    ],
)
def test_hvac_mode_heat_to_operating(hvac, expected_operating_mode) -> None:
    """Test converting HVACMode.HEAT to OperatingMode."""
    assert get_operating_mode_from_hvac_mode(hvac) == expected_operating_mode


@pytest.mark.parametrize(
    ("operating_mode", "expected_setpoint_mode"),
    [
        (OperatingMode.AUX, OperatingMode.HEAT),
        (OperatingMode.HEAT, OperatingMode.HEAT),
        (OperatingMode.COOL, OperatingMode.COOL),
        (OperatingMode.AUTO, OperatingMode.AUTO),
        (OperatingMode.OFF, OperatingMode.OFF),
        (OperatingMode.UNKNOWN, OperatingMode.UNKNOWN),
    ],
)
def test_setpoint_mode(operating_mode, expected_setpoint_mode) -> None:
    """AUX runs the heat setpoint; every other mode is its own."""
    assert get_setpoint_mode(operating_mode) == expected_setpoint_mode


class TestCirculatingFan:
    """Test cases for CirculatingFan class."""

    def test_circulating_fan_enabled(self):
        """Test CirculatingFan with enabled state."""
        data = {"enabled": "on", "duty_cycle": 50}
        fan = CirculatingFan(data)
        assert fan.enabled is True
        assert fan.duty_cycle == 50

    def test_circulating_fan_disabled(self):
        """Test CirculatingFan with disabled state."""
        data = {"enabled": "off", "duty_cycle": 0}
        fan = CirculatingFan(data)
        assert fan.enabled is False
        assert fan.duty_cycle == 0

    def test_circulating_fan_empty_data(self):
        """Test CirculatingFan with empty data."""
        data = {}
        fan = CirculatingFan(data)
        assert fan.enabled is False
        assert fan.duty_cycle == 0

    def test_circulating_fan_with_boolean_values(self):
        """Test CirculatingFan with boolean values."""
        data = {"enabled": True, "duty_cycle": 75}
        fan = CirculatingFan(data)
        assert fan.enabled is True
        assert fan.duty_cycle == 75


class TestDemandStatus:
    """Test cases for DemandStatus class."""

    def test_demand_status_with_all_fields(self):
        """Test DemandStatus with all fields."""
        data = {
            "heat": 1,
            "fan": 1,
            "cool": 0,
            "aux": 0,
            "last": "heat",
            "last_start": 1234567890,
        }
        status = DemandStatus(data)
        assert status.heat == 1
        assert status.fan == 1
        assert status.cool == 0
        assert status.aux == 0
        assert status.last == "heat"
        assert status.last_start == 1234567890

    def test_demand_status_with_empty_data(self):
        """Test DemandStatus with empty data."""
        data = {}
        status = DemandStatus(data)
        assert status.heat == 0
        assert status.fan == 0
        assert status.cool == 0
        assert status.aux == 0
        assert status.last == ""
        assert status.last_start is None

    def test_demand_status_cooling(self):
        """Test DemandStatus with cooling active."""
        data = {
            "heat": 0,
            "fan": 1,
            "cool": 1,
            "aux": 0,
            "last": "cool",
        }
        status = DemandStatus(data)
        assert status.cool == 1
        assert status.last == "cool"

    def test_demand_status_parsing(self, mock_json) -> None:
        """Test DemandStatus parsing using sample.json."""
        state_dict = mock_json.get("state", {})
        state_obj = State(state_dict)

        assert isinstance(state_obj.demand_status, DemandStatus)
        assert state_obj.demand_status.fan == 0
        assert state_obj.demand_status.last == "heat"


class TestDemandResponse:
    """Test cases for DemandResponse class."""

    def test_create_returns_none_when_data_is_none(self):
        """Test DemandResponse.create returns None for missing data."""
        assert DemandResponse.create(None) is None

    def test_demand_response_with_all_fields(self):
        """Test DemandResponse with valid data."""
        start_time = datetime(2024, 1, 1, 12, 0, tzinfo=dt_util.UTC)
        end_time = datetime(2024, 1, 1, 14, 0, tzinfo=dt_util.UTC)
        data = {
            "event_id": "event-123",
            "start_time": start_time.timestamp(),
            "end_time": end_time.timestamp(),
            "criticality": "high",
            "event_status": "started",
        }

        demand_response = DemandResponse.create(data)

        assert isinstance(demand_response, DemandResponse)
        assert demand_response.event_id == "event-123"
        assert demand_response.start_time == dt_util.as_local(start_time)
        assert demand_response.end_time == dt_util.as_local(end_time)

    @pytest.mark.parametrize("field", ["pre_duration", "pre_gap", "notification_time"])
    def test_demand_response_null_numeric_field_falls_back_to_zero(self, field):
        """An explicit null parses as 0 rather than raising TypeError.

        `dict.get(key, default)` returns the default only when the key is
        absent, so a present-but-null field used to reach `int(None)` and raise.
        The missing-key case always worked, which is why this went unnoticed.
        """
        demand_response = DemandResponse({"event_status": "started", field: None})

        assert getattr(demand_response, field) == 0

    def test_demand_response_null_field_does_not_discard_the_state_event(self):
        """A null inside demand_response leaves the rest of the state intact.

        This is the consequence that makes the TypeError worth fixing:
        `DemandResponse` is built inside `State.__init__`, so the exception
        escaped `SensiClient._update_state` and dropped the whole socket.io
        event -- temperature, humidity and setpoints included.
        """
        state = State(
            {
                "status": "online",
                "display_temp": 70,
                "humidity": 42,
                "demand_response": {"event_status": "started", "pre_duration": None},
            }
        )

        assert state.display_temp == 70
        assert state.humidity == 42
        assert state.demand_response.pre_duration == 0

    @pytest.mark.parametrize("field", ["start_time", "end_time"])
    def test_demand_response_unparsable_timestamp_is_left_unset(self, field):
        """A non-numeric timestamp leaves that field unset instead of raising.

        `None` was already guarded, but `datetime.fromtimestamp` raises on any
        other non-numeric value, which would lose the state event the same way
        the nulls above did.
        """
        demand_response = DemandResponse({"event_status": "started", field: "soon"})

        assert getattr(demand_response, field) is None

    @pytest.mark.parametrize("field", ["start_time", "end_time"])
    @pytest.mark.parametrize("value", [1_700_000_000_000, 1e20, float("nan")])
    def test_demand_response_out_of_range_timestamp_is_left_unset(self, field, value):
        """A number that is no date leaves the field unset instead of raising.

        1_700_000_000_000 is an ordinary time sent in milliseconds.
        """
        demand_response = DemandResponse({"event_status": "started", field: value})

        assert getattr(demand_response, field) is None

    def test_demand_response_keeps_valid_timestamps(self):
        """Guarding the timestamps does not stop real ones being parsed."""
        start_time = datetime(2024, 1, 1, 12, 0, tzinfo=dt_util.UTC)

        demand_response = DemandResponse(
            {"event_status": "started", "start_time": start_time.timestamp()}
        )

        assert demand_response.start_time == dt_util.as_local(start_time)

    def test_demand_response_repr_is_balanced(self):
        """Test DemandResponse string representation is complete and balanced."""
        data = {
            "event_id": "event-abc",
            "event_status": "completed",
        }
        demand_response = DemandResponse(data)

        assert repr(demand_response) == (
            "DemandResponse(event_id='event-abc', start_time=None, end_time=None)"
        )

    @pytest.mark.parametrize(
        ("event_status", "now_offset", "expected_state"),
        [
            ("started", -60 * 60, ActiveSavingsEventState.NONE),
            ("started", -45 * 60, ActiveSavingsEventState.NONE),
            ("started", -44 * 60, ActiveSavingsEventState.UPCOMING),
            ("started", -40 * 60, ActiveSavingsEventState.CURRENT),
            ("started", 0, ActiveSavingsEventState.CURRENT),
            ("started", 2 * 60 * 60, ActiveSavingsEventState.CURRENT),
            ("started", 2 * 60 * 60 + 1, ActiveSavingsEventState.NONE),
            ("opt-out", 60, ActiveSavingsEventState.OPTOUT),
            ("partial-opt-out", 60, ActiveSavingsEventState.OPTOUT),
            ("opt-out", 3 * 60 * 60, ActiveSavingsEventState.NONE),
        ],
    )
    def test_get_active_savings_event_state(
        self, monkeypatch, event_status, now_offset, expected_state
    ):
        """Test the active savings event state for each event window."""
        start_time = datetime(2024, 1, 1, 12, 0)
        end_time = datetime(2024, 1, 1, 14, 0)
        demand_response = DemandResponse(
            {
                "start_time": start_time.timestamp(),
                "end_time": end_time.timestamp(),
                "event_status": event_status,
                "pre_duration": 30,
                "pre_gap": 10,
                "notification_time": 5,
            }
        )
        monkeypatch.setattr(
            dt_util,
            "now",
            lambda: datetime.fromtimestamp(
                demand_response.start_time.timestamp() + now_offset,
                tz=dt_util.UTC,
            ),
        )

        state, actual_start, actual_end = (
            demand_response.get_active_savings_event_state()
        )

        assert state == expected_state
        if expected_state in (
            ActiveSavingsEventState.UPCOMING,
            ActiveSavingsEventState.CURRENT,
        ):
            assert actual_end == demand_response.end_time
        else:
            assert actual_start is None
            assert actual_end is None

    def test_get_active_savings_event_state_unknown_for_incomplete_data(self):
        """Test incomplete event data returns an unknown state."""
        demand_response = DemandResponse({"event_status": "started"})

        state, actual_start, actual_end = (
            demand_response.get_active_savings_event_state()
        )

        assert state == ActiveSavingsEventState.UNKNOWN
        assert actual_start is None
        assert actual_end is None


class TestFirmware:
    """Test cases for Firmware class."""

    def test_firmware_with_all_fields(self):
        """Test Firmware with all fields."""
        data = {
            "firmware_version": "1000000002",
            "bootloader_version": "1000000001",
            "wifi_version": "1000000003",
        }
        firmware = Firmware(data)
        assert firmware.firmware_version == "1000000002"
        assert firmware.bootloader_version == "1000000001"
        assert firmware.wifi_version == "1000000003"

    def test_firmware_with_empty_data(self):
        """Test Firmware with empty data."""
        data = {}
        firmware = Firmware(data)
        assert firmware.firmware_version == ""
        assert firmware.bootloader_version == ""
        assert firmware.wifi_version == ""


class TestThermostatInfo:
    """Test cases for ThermostatInfo class."""

    def test_thermostat_info_with_all_fields(self, mock_json):
        """Test ThermostatInfo with valid data."""
        info_data = {
            "test_date": "01/01/2020",
            "build_date": "01/01/2020",
            "serial_number": "TESTSERIAL0001",
            "unique_hardware_id": 1,
            "model_number": "1FTEST-MODEL",
            "images": {
                "bootloader_version": "1000000001",
                "firmware_version": "1000000002",
                "wifi_version": "1000000003",
            },
            "wifi_mac_address": "001122334455",
            "last_changed_timestamp": 1600000000,
        }
        info = ThermostatInfo(info_data)
        assert info.test_date == "01/01/2020"
        assert info.build_date == "01/01/2020"
        assert info.serial_number == "TESTSERIAL0001"
        assert info.unique_hardware_id == 1
        assert info.model_number == "1FTEST-MODEL"
        assert info.wifi_mac_address == "001122334455"
        assert info.last_changed_timestamp == 1600000000
        assert isinstance(info.images, Firmware)

    def test_thermostat_info_with_empty_data(self):
        """Test ThermostatInfo with empty data."""
        data = {}
        info = ThermostatInfo(data)
        assert info.test_date == ""
        assert info.build_date == ""
        assert info.serial_number == ""
        assert info.model_number == ""

    def test_thermostat_info_string_representation(self):
        """Test ThermostatInfo string representation."""
        data = {
            "model_number": "1FTEST-MODEL",
            "serial_number": "TESTSERIAL0001",
            "unique_hardware_id": 1,
            "wifi_mac_address": "001122334455",
        }
        info = ThermostatInfo(data)
        info_str = str(info)

        # Asserted exactly rather than by substring: a substring-only check
        # passes even when the rendering is truncated or unbalanced, which is
        # how a missing closing paren survived here once already.
        assert info_str == (
            "ThermostatInfo(model=1FTEST-MODEL, "
            "serial=<device:...L0001>, "
            "hw_id=<device:redacted>, "
            "wifi_mac=<device:...34455>)"
        )
        # This rendering exists to be logged, and the log gets shared. The
        # model names a product; the other three name one physical unit.
        assert "TESTSERIAL0001" not in info_str
        assert "001122334455" not in info_str


class TestState:
    """Test cases for State class."""

    def test_state_with_fahrenheit(self, mock_json):
        """Test State with Fahrenheit temperature scale."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert state.display_scale == "f"
        assert state.temperature_unit == UnitOfTemperature.FAHRENHEIT

    def test_state_with_celsius(self):
        """Test State with Celsius temperature scale."""
        data = {
            "display_scale": "c",
            "display_temp": 20.0,
            "humidity": 50,
        }
        state = State(data)
        assert state.display_scale == "c"
        assert state.temperature_unit == UnitOfTemperature.CELSIUS

    def test_state_temperature_values(self, mock_json):
        """Test State temperature values."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert state.display_temp is not None
        assert state.current_heat_temp is not None
        assert state.current_cool_temp is not None

    def test_state_with_empty_data(self):
        """Test State with empty data."""
        data = {}
        state = State(data)
        assert state.status == ""
        assert state.humidity is None
        assert state.display_temp is None
        assert state.battery_voltage is None

    def test_state_humidity_values(self, mock_json):
        """Test State humidity values."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert state.humidity >= 0
        assert state.humidity <= 100

    def test_state_operating_mode(self, mock_json):
        """Test State operating mode."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert isinstance(state.operating_mode, OperatingMode)

    def test_state_fan_mode(self, mock_json):
        """Test State fan mode."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert isinstance(state.fan_mode, FanMode)

    def test_state_with_circulating_fan(self, mock_json):
        """Test State with circulating fan data."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert isinstance(state.circulating_fan, CirculatingFan)

    def test_state_with_humidity_control(self, mock_json):
        """Test State with humidity control data."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert isinstance(state.humidity_control, HumidityControl)

    def test_state_string_representation(self, mock_json):
        """Test State string representation."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        state_str = str(state)
        assert "State(" in state_str
        assert "operating_mode=" in state_str
        assert "display_temp=" in state_str

    def test_state_with_custom_offsets(self):
        """Test State with temperature and humidity offsets."""
        data = {
            "temp_offset": 2,
            "humidity_offset": -5,
        }
        state = State(data)
        assert state.temp_offset == 2
        assert state.humidity_offset == -5

    def test_state_with_setpoint_values(self):
        """Test State with setpoint temperature values."""
        data = {
            "current_heat_temp": 68,
            "current_cool_temp": 76,
            "heat_max_temp": 77,
            "cool_min_temp": 75,
        }
        state = State(data)
        assert state.current_heat_temp == 68
        assert state.current_cool_temp == 76
        assert state.heat_max_temp == 77
        assert state.cool_min_temp == 75

    def test_state_power_status(self, mock_json):
        """Test State power status."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert state.power_status in ["c_wire", "battery", ""]

    def test_state_wifi_connection_quality(self, mock_json):
        """Test State wifi connection quality."""
        state_dict = mock_json.get("state", {})
        state = State(state_dict)
        assert isinstance(state.wifi_connection_quality, int)


def test_sensi_device_create_with_state(mock_json) -> None:
    """Test SensiDevice.create with valid state data."""
    have_state, device = SensiDevice.create(mock_json)

    assert have_state is True
    assert device.identifier == mock_json.get("icd_id")
    assert device.name == mock_json.get("registration", {}).get("name")
    assert isinstance(device.state, State)


def test_sensi_device_create_without_state(mock_json) -> None:
    """Test SensiDevice.create without state data."""
    data = {
        "icd_id": "test-id",
        "registration": {"name": "Test Device"},
        "capabilities": {},
        "thermostat_info": {},
    }

    have_state, device = SensiDevice.create(data)

    assert have_state is False
    assert device.identifier == "test-id"


def test_sensi_device_create_missing_fields(mock_json) -> None:
    """Test SensiDevice.create with missing optional fields."""
    data = {"icd_id": "test-id"}

    have_state, device = SensiDevice.create(data)

    assert have_state is False
    assert device.identifier == "test-id"
    assert device.name == ""


class TestSensiDevice:
    """Test cases for SensiDevice class."""

    def test_sensi_device_update_state(self, mock_json):
        """Test SensiDevice.update_state method."""
        have_state, device = SensiDevice.create(mock_json)
        assert have_state is True

        new_state_data = {
            "state": {
                "display_temp": 72.5,
                "humidity": 45,
                "operating_mode": "cool",
            }
        }

        result = device.update_state(new_state_data)
        assert result is True
        assert device.state.display_temp == 72.5
        assert device.state.humidity == 45

    def test_sensi_device_update_state_no_state_data(self, mock_json):
        """Test SensiDevice.update_state with no state data."""
        _have_state, device = SensiDevice.create(mock_json)

        result = device.update_state({})
        assert result is False

    def test_sensi_device_info_attribute(self, mock_json):
        """Test SensiDevice has info attribute."""
        _have_state, device = SensiDevice.create(mock_json)
        assert device.info is not None
        assert isinstance(device.info, ThermostatInfo)

    def test_sensi_device_capabilities_attribute(self, mock_json):
        """Test SensiDevice has capabilities attribute."""
        _have_state, device = SensiDevice.create(mock_json)
        assert device.capabilities is not None

    def test_sensi_device_update_capabilities(self, mock_json):
        """Test SensiDevice capabilities update."""
        _have_state, device = SensiDevice.create(mock_json)
        current_capabilities = device.capabilities
        device.update_capabilities({"last_changed_timestamp": 1756195713})

        assert device.capabilities is not None
        assert device.capabilities != current_capabilities

    def test_sensi_device_update_info(self, mock_json):
        """Test SensiDevice info update."""
        _have_state, device = SensiDevice.create(mock_json)
        current_info = device.info
        device.update_info({"test_date": "01/01/2020"})

        assert device.info is not None
        assert device.info != current_info


class TestNullContainers:
    """A JSON null where an object was expected must not raise.

    `dict.get(key, {})` only applies its default when the key is *absent*. This
    backend sends unused objects as null rather than omitting them -
    `geofencing`, `lcd_sleep_mode`, `night_light` and the three inside
    `control` are all null in sample.json - so a thermostat without a
    circulating fan or without humidity control reporting
    `"circulating_fan": null` is the same convention applied to a field this
    integration reads. Before the fix each of these raised AttributeError out
    of the socket.io handler, which discarded the state event for *every*
    device on the account.
    """

    def test_state_parses_the_null_container_fixture(self, mock_json_with_nulls):
        """Every nulled container falls back to its default."""
        state = State(mock_json_with_nulls["state"])

        assert state.circulating_fan.enabled is False
        assert state.circulating_fan.duty_cycle == 0
        assert state.demand_status.heat == 0
        assert state.demand_status.cool == 0
        assert state.humidity_control.humidification.enabled is False
        assert state.humidity_control.dehumidification.enabled is False
        # The leaf values around them still parse.
        assert state.display_temp == 68.5

    def test_null_display_scale_falls_back_to_fahrenheit(self):
        """display_scale is .lower()-ed, so a null used to raise in __init__."""
        state = State({"status": "online", "display_scale": None})

        assert state.display_scale == ""
        assert state.temperature_unit == UnitOfTemperature.FAHRENHEIT

    def test_null_status_reports_offline_rather_than_raising(self):
        """is_online runs from every entity's `available`, on every write.

        A null status used to make that raise long after parsing succeeded,
        so setup completed and then each entity logged a traceback.
        """
        state = State({"status": None, "display_temp": 70})

        assert state.status == ""
        assert state.is_online is False

    @pytest.mark.parametrize(
        "data",
        [
            {"display_scale": "c", "cool_min_temp": None, "heat_max_temp": None},
            {"display_scale": "c"},
        ],
        ids=["null", "missing"],
    )
    def test_absent_setpoint_limits_are_unknown(self, data):
        """A null or missing limit is unknown, not a Fahrenheit number.

        The old fallbacks were the app's °F limits (45 and 99). Stored as-is
        on a Celsius thermostat, they made every cooling setpoint invalid.
        """
        state = State(data)

        assert state.cool_min_temp is None
        assert state.heat_max_temp is None

    def test_state_from_a_null_object(self):
        """A null `state` container yields defaults, not AttributeError."""
        state = State(None)

        assert state.is_online is False
        assert state.temperature_unit == UnitOfTemperature.FAHRENHEIT

    def test_device_create_from_the_null_container_fixture(self, mock_json_with_nulls):
        """The whole payload parses, and the device is usable."""
        have_state, device = SensiDevice.create(mock_json_with_nulls)

        assert have_state is True
        assert device.identifier == mock_json_with_nulls["icd_id"]
        assert device.name == "Living Room"
        assert device.capabilities.circulating_fan.capable is False
        assert device.capabilities.fan_mode_settings.smart is False
        assert device.capabilities.humidity_control.humidification is None

    def test_device_create_with_every_section_null(self):
        """A payload whose four top-level sections are all null."""
        have_state, device = SensiDevice.create(
            {
                "icd_id": "icd-1",
                "registration": None,
                "capabilities": None,
                "thermostat_info": None,
                "state": None,
            }
        )

        # No state to report is not the same as a state that failed to parse:
        # have_state False leaves the `state` futures unresolved, which is what
        # the first connect event legitimately looks like.
        assert have_state is False
        assert device.identifier == "icd-1"
        assert device.name == ""
        assert device.info.model_number == ""
        assert device.state.is_online is False

    def test_null_thermostat_info_images(self):
        """`images` is fetched then dereferenced the same way."""
        info = ThermostatInfo({"model_number": "1FTEST-MODEL", "images": None})

        assert info.model_number == "1FTEST-MODEL"
        assert info.images.firmware_version == ""

    def test_null_humidity_control_members(self):
        """The two Humidity objects inside humidity_control."""
        control = HumidityControl({"humidification": None, "dehumidification": None})

        assert control.humidification.enabled is False
        assert control.dehumidification.enabled is False

    @pytest.mark.parametrize(
        "value",
        [None, [], "not-an-object", 7],
        ids=["null", "list", "string", "number"],
    )
    def test_a_container_of_the_wrong_type_degrades_the_same_way(self, value):
        """to_dict is isinstance-based, so a list or scalar is not special."""
        state = State({"status": "online", "circulating_fan": value})

        assert state.circulating_fan.duty_cycle == 0
        assert state.is_online is True


class TestAuthenticationConfigIsExpired:
    """Test cases for AuthenticationConfig.is_expired."""

    def test_missing_access_token(self):
        """Missing access token is treated as expired."""
        config = AuthenticationConfig(
            refresh_token="r", access_token=None, expires_at=time.time() + 100000
        )
        assert config.is_expired is True

    def test_missing_expires_at(self):
        """Missing expiry is treated as expired."""
        config = AuthenticationConfig(
            refresh_token="r", access_token="a", expires_at=None
        )
        assert config.is_expired is True

    def test_already_expired(self):
        """A past expiry is expired."""
        config = AuthenticationConfig(
            refresh_token="r", access_token="a", expires_at=time.time() - 100
        )
        assert config.is_expired is True

    def test_within_skew_window(self):
        """A token expiring inside the skew window is treated as expired."""
        config = AuthenticationConfig(
            refresh_token="r",
            access_token="a",
            expires_at=time.time() + (TOKEN_EXPIRY_SKEW_SECONDS / 2),
        )
        assert config.is_expired is True

    def test_valid(self):
        """A comfortably-future token is not expired."""
        config = AuthenticationConfig(
            refresh_token="r",
            access_token="a",
            expires_at=time.time() + (TOKEN_EXPIRY_SKEW_SECONDS + 3600),
        )
        assert config.is_expired is False


class TestUpdatesWithoutASource:
    """An absent container must leave what was already parsed in place.

    update_capabilities and update_info both guard on `if source`, and the
    backend does send these keys as null. Only the populated side was ever
    exercised: an unguarded call would replace a fully parsed Capabilities
    with one built from nothing, silently stripping the thermostat of every
    mode and feature it supports until the next full payload.
    """

    @pytest.mark.parametrize("source", [None, {}])
    def test_update_capabilities_ignores_an_empty_source(self, mock_json, source):
        """Capabilities survive an empty update."""
        _have_state, device = SensiDevice.create(mock_json)
        current_capabilities = device.capabilities

        device.update_capabilities(source)

        assert device.capabilities is current_capabilities

    @pytest.mark.parametrize("source", [None, {}])
    def test_update_info_ignores_an_empty_source(self, mock_json, source):
        """Info survives an empty update."""
        _have_state, device = SensiDevice.create(mock_json)
        current_info = device.info

        device.update_info(source)

        assert device.info is current_info


class TestDeviceIdentifiersStayOutOfTheLog:
    """A device identifier must not reach a log statement.

    `docs/SECURITY-AI.md` forbids a real `icd_id` in a log statement, and
    `tests/test_no_real_identifiers.py` keeps identifiers, serials and MAC
    addresses out of the committed tree. These are the runtime half of the
    same rule: a Home Assistant log is pasted into an issue routinely, so a
    debug statement is a publication path rather than a private record.
    """

    def test_construction_redacts_the_identifier(self, mock_json, caplog):
        """The three statements in SensiDevice.__init__ redact the icd_id."""
        icd_id = mock_json["icd_id"]

        with caplog.at_level(logging.DEBUG, logger="custom_components.sensi"):
            SensiDevice.create(mock_json)

        assert icd_id not in caplog.text
        assert redact_identifier(icd_id) in caplog.text

    def test_state_update_redacts_the_identifier(self, mock_json, caplog):
        """update_state logs the same way __init__ does."""
        _have_state, device = SensiDevice.create(mock_json)

        with caplog.at_level(logging.DEBUG, logger="custom_components.sensi"):
            caplog.clear()
            assert device.update_state({"state": {"status": "online"}}) is True

        assert device.identifier not in caplog.text
        assert "State updated to" in caplog.text

    def test_hardware_values_are_redacted_but_the_model_is_not(self, caplog):
        """Serial, hardware id and MAC identify a unit; the model does not."""
        data = {
            "icd_id": "aa-bb-cc-dd-ee-ff-00-02",
            "thermostat_info": {
                "serial_number": "TESTSERIAL0001",
                "unique_hardware_id": 1,
                "model_number": "1FTEST-MODEL",
                "wifi_mac_address": "001122334455",
            },
        }

        with caplog.at_level(logging.DEBUG, logger="custom_components.sensi"):
            SensiDevice.create(data)

        assert "TESTSERIAL0001" not in caplog.text
        assert "001122334455" not in caplog.text
        assert "1FTEST-MODEL" in caplog.text


UNREADABLE_VALUES = [
    None,
    "soon",
    True,
    -1,
    1.5,
    1_700_000_000_000,
    1e20,
    10**400,
    float("inf"),
    float("nan"),
    [],
    ["x"],
    {},
    {"a": 1},
]


def _payload_fields(node: dict, path: tuple[str, ...] = ()):
    """Yield the path of every key in a payload, containers included."""
    for key, value in node.items():
        yield (*path, key)
        if isinstance(value, dict):
            yield from _payload_fields(value, (*path, key))


@pytest.mark.parametrize("value", UNREADABLE_VALUES, ids=lambda value: str(value)[:16])
@pytest.mark.parametrize(
    "fixture",
    [
        "sample.json",
        "sample_with_humidification.json",
        "sample_with_nulls.json",
    ],
)
def test_no_unreadable_field_makes_a_payload_unusable(fixture, value) -> None:
    """One field the parser cannot read costs that field, never the thermostat.

    An exception while parsing drops the whole state update, and one in
    `is_online` or the savings-event state raises on every entity update. So
    this puts each unreadable value in each field of the captured payloads,
    which also covers a field added to them later.
    """
    payload = json.loads((Path(__file__).parent / fixture).read_text("utf-8"))
    payload["state"]["demand_response"] = {
        "event_id": "event-123",
        "event_status": "started",
        "pre_duration": 30,
        "pre_gap": 10,
        "notification_time": 5,
        "start_time": 1_700_000_000,
        "end_time": 1_700_003_600,
    }
    failures = []

    for path in _payload_fields(payload):
        if path == ("icd_id",):
            continue  # Not a reading: the client looks the device up by it.

        changed = copy.deepcopy(payload)
        parent = changed
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = value

        try:
            _, device = SensiDevice.create(changed)
            _ = device.state.is_online
            if device.state.demand_response:
                device.state.demand_response.get_active_savings_event_state()
        except Exception as err:  # noqa: BLE001
            failures.append(f"{'.'.join(path)}: {err!r}")

    assert not failures
