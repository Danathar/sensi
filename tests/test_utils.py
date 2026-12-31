"""Tests for Sensi utils module."""

import pytest

from custom_components.sensi.client import ActionResponse, raise_if_error
from custom_components.sensi.data import FanMode
from custom_components.sensi.utils import (
    bool_to_onoff,
    redact_identifier,
    redact_token,
    to_bool,
    to_enum,
    to_float,
    to_int,
)
from homeassistant.exceptions import HomeAssistantError


class TestToInt:
    """Test cases for to_int function."""

    def test_to_int_with_integer(self):
        """Test conversion of integer value."""
        assert to_int(42, 0) == 42

    def test_to_int_with_float(self):
        """Test conversion of float value."""
        assert to_int(42.7, 0) == 42

    def test_to_int_with_negative_integer(self):
        """Test conversion of negative integer."""
        assert to_int(-10, 0) == -10

    def test_to_int_with_negative_float(self):
        """Test conversion of negative float."""
        assert to_int(-10.9, 0) == -10

    def test_to_int_with_zero(self):
        """Test conversion of zero."""
        assert to_int(0, 99) == 0

    def test_to_int_with_invalid_string(self):
        """Test conversion of invalid string returns default."""
        assert to_int("not a number", 100) == 100

    def test_to_int_with_none(self):
        """Test conversion of None returns default."""
        assert to_int(None, 50) == 50

    def test_to_int_with_empty_string(self):
        """Test conversion of empty string returns default."""
        assert to_int("", 75) == 75

    def test_to_int_with_float_default(self):
        """Test that float default is converted to int."""
        assert to_int("invalid", 42.5) == 42.5

    def test_to_int_with_large_number(self):
        """Test conversion of large number."""
        assert to_int(1000000, 0) == 1000000

    @pytest.mark.parametrize(
        "value", [float("nan"), float("inf"), 10**400], ids=["nan", "inf", "huge"]
    )
    def test_to_int_with_number_out_of_range(self, value):
        """NaN, infinity and an integer past float range return the default."""
        assert to_int(value, 7) == 7
        assert to_float(value, 7.5) == 7.5

    def test_to_int_with_scientific_notation(self):
        """Test conversion of scientific notation float."""
        assert to_int(1e3, 0) == 1000


class TestToEnum:
    """Test cases for to_enum function."""

    def test_to_enum_with_known_name(self):
        """A name the enum knows returns its member."""
        assert to_enum(FanMode, "smart", FanMode.UNKNOWN) is FanMode.SMART

    @pytest.mark.parametrize("value", ["turbo", None, 1, ["smart"], {"a": 1}])
    def test_to_enum_with_unreadable_value(self, value):
        """An unknown name, or a value that is no name, returns the default."""
        assert to_enum(FanMode, value, FanMode.UNKNOWN) is FanMode.UNKNOWN


class TestToFloat:
    """Test cases for to_float function."""

    def test_to_float_with_integer(self):
        """Test conversion of integer value."""
        assert to_float(42, 0.0) == 42.0

    def test_to_float_with_float(self):
        """Test conversion of float value."""
        assert to_float(42.7, 0.0) == 42.7

    def test_to_float_with_negative_integer(self):
        """Test conversion of negative integer."""
        assert to_float(-10, 0.0) == -10.0

    def test_to_float_with_negative_float(self):
        """Test conversion of negative float."""
        assert to_float(-10.9, 0.0) == -10.9

    def test_to_float_with_zero(self):
        """Test conversion of zero."""
        assert to_float(0, 99.5) == 0.0

    def test_to_float_with_invalid_string(self):
        """Test conversion of invalid string returns default."""
        assert to_float("not a number", 100.5) == 100.5

    def test_to_float_with_none(self):
        """Test conversion of None returns default."""
        assert to_float(None, 50.5) == 50.5

    def test_to_float_with_empty_string(self):
        """Test conversion of empty string returns default."""
        assert to_float("", 75.5) == 75.5

    def test_to_float_with_precision(self):
        """Test conversion preserves precision."""
        assert to_float(3.14159, 0.0) == 3.14159

    def test_to_float_with_very_small_number(self):
        """Test conversion of very small number."""
        assert to_float(0.0001, 0.0) == 0.0001

    def test_to_float_with_scientific_notation(self):
        """Test conversion of scientific notation."""
        assert to_float(1e-3, 0.0) == 0.001


@pytest.mark.parametrize(
    ("input_val", "expected"),
    [
        ("true", True),
        ("TRUE", True),
        ("True", True),
        ("yes", True),
        ("YES", True),
        ("Yes", True),
        ("on", True),
        ("ON", True),
        ("On", True),
        ("false", False),
        ("no", False),
        ("off", False),
        ("", False),
        (None, False),
        ("random", False),
        (True, True),
        (False, False),
        # A non-string value must not raise.
        (1, True),
        (0, False),
        (1.5, True),
    ],
)
def test_to_bool(input_val, expected) -> None:
    """Test to_bool function."""
    assert to_bool(input_val) == expected


class TestRedactToken:
    """Test cases for redact_token function."""

    def test_token_is_not_revealed(self):
        """The token body must never reach the log."""
        token = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoibWUifQ.s1gnatur3"

        redacted = redact_token(token)

        assert "eyJ" not in redacted
        assert token not in redacted
        assert redacted == "<redacted>"

    @pytest.mark.parametrize("value", [None, ""])
    def test_missing_token(self, value):
        """A missing token is reported as such."""
        assert redact_token(value) == "<missing>"


class TestRedactIdentifier:
    """Test cases for redact_identifier function."""

    def test_identifier_is_not_revealed(self):
        """The identifier that addresses the thermostat must not reach the log."""
        icd_id = "aa-bb-cc-dd-ee-ff-00-01"

        redacted = redact_identifier(icd_id)

        assert icd_id not in redacted
        assert "aa-bb-cc" not in redacted
        assert redacted == "<device:...00-01>"

    def test_two_devices_stay_distinguishable(self):
        """A multi-thermostat log has to remain readable."""
        first = redact_identifier("aa:bb:cc:dd:ee:ff:00:01")
        second = redact_identifier("aa:bb:cc:dd:ee:ff:00:02")

        assert first != second

    def test_none_is_not_a_redaction(self):
        """`icd_id` is None for the initial state event; keep that visible."""
        assert redact_identifier(None) == "<no-device>"

    def test_empty_identifier(self):
        """An empty identifier is distinct from an absent one."""
        assert redact_identifier("") == "<empty-device>"

    @pytest.mark.parametrize("value", ["a", "abcde"])
    def test_short_identifier_reveals_nothing(self, value):
        """Too short to keep a tail from without reproducing most of it."""
        # Equality, not `value not in redacted`: the placeholder is a constant
        # with letters of its own, so a one-character value reads as leaked
        # when it merely collides with one of them.
        assert redact_identifier(value) == "<device:redacted>"


class TestBoolToOnoff:
    """Test cases for bool_to_onoff function."""

    def test_bool_to_onoff_with_true(self):
        """Test conversion of True to 'on'."""
        assert bool_to_onoff(True) == "on"

    def test_bool_to_onoff_with_false(self):
        """Test conversion of False to 'off'."""
        assert bool_to_onoff(False) == "off"


class TestRaiseIfError:
    """Test cases for raise_if_error function."""

    def test_raise_if_error_with_no_error(self):
        """Test no exception raised when error is None."""
        # Should not raise
        raise_if_error(ActionResponse(None, {}), "property", "value")

    def test_raise_if_error_with_no_error_empty_string(self):
        """Test no exception raised when error is empty string."""
        # Should not raise
        raise_if_error(ActionResponse("", {}), "property", "value")

    def test_raise_if_error_with_error(self):
        """Test exception raised when error is present."""
        with pytest.raises(HomeAssistantError) as exc_info:
            raise_if_error(
                ActionResponse("Something went wrong", None), "temperature", 72
            )
        assert "Unable to set temperature to 72" in str(exc_info.value)
        assert "Something went wrong" in str(exc_info.value)

    def test_raise_if_error_with_complex_error_message(self):
        """Test exception includes complex error message."""
        with pytest.raises(HomeAssistantError) as exc_info:
            raise_if_error(
                ActionResponse("API returned status 500", None), "humidity", 50
            )
        assert "Unable to set humidity to 50" in str(exc_info.value)
        assert "API returned status 500" in str(exc_info.value)

    def test_raise_if_error_preserves_value_in_message(self):
        """Test exception message includes the value."""
        with pytest.raises(HomeAssistantError) as exc_info:
            raise_if_error(ActionResponse("Failed", None), "mode", "heat")
        assert "heat" in str(exc_info.value)

    def test_raise_if_error_with_false_error(self):
        """Test no exception raised when error is False."""
        # Should not raise
        raise_if_error(ActionResponse(False, {}), "property", "value")

    def test_raise_if_error_with_zero_error(self):
        """Test no exception raised when error is 0."""
        # Should not raise
        raise_if_error(ActionResponse(0, {}), "property", "value")
