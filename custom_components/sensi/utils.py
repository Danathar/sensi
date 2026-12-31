"""Utils for Sensi integration."""

from enum import StrEnum
import math

from homeassistant.helpers.typing import StateType
from homeassistant.util.enum import try_parse_enum


def to_int(value: StateType, default: int | None) -> int | None:
    """Convert a value to an integer, or return the default if not possible."""
    number = to_float(value, None)
    return default if number is None else int(value)


def to_float(value: StateType, default: float | None) -> float | None:
    """Convert a value to a float, or return the default if not possible.

    NaN and infinity count as not possible. The JSON decoder accepts both
    (`NaN`, `1e999`), and either one raises later, in `int()` or in a date.
    """
    if not isinstance(value, (int, float)):
        return default

    try:
        number = float(value)
    except OverflowError:  # An integer too large for a float.
        return default

    return number if math.isfinite(number) else default


def to_str(value: any) -> str:
    """Return the value if it is a string, otherwise an empty one."""
    return value if isinstance(value, str) else ""


def to_enum[EnumT: StrEnum](
    enum_type: type[EnumT], value: any, default: EnumT
) -> EnumT:
    """Convert a value to an enum member, or return the default if not possible.

    `try_parse_enum` handles an unknown value but raises TypeError on a list or
    an object, which cannot be looked up.
    """
    return try_parse_enum(enum_type, to_str(value)) or default


def to_dict(value: any) -> dict:
    """Return the value if it is a mapping, otherwise an empty one.

    `data.get("key", {})` only applies its default when the key is *absent*. A
    key present with a JSON null returns None, and the `.get()` that follows
    raises AttributeError. This backend does send unused objects as null rather
    than omitting them - `geofencing`, `lcd_sleep_mode`, `night_light` and the
    three inside `control` are all null in `tests/sample.json` - so a
    thermostat without a circulating fan or without humidity control reporting
    `"circulating_fan": null` is the same convention applied to a field this
    integration reads.

    isinstance rather than `or {}` so a list or a scalar where an object was
    expected degrades the same way instead of raising one call later.
    """
    return value if isinstance(value, dict) else {}


def to_bool(value: StateType) -> bool:
    """Determine if a value is truthy."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if not isinstance(value, str):
        # The API is expected to send "on"/"yes" strings, but a numeric or
        # otherwise unexpected value must not raise.
        return bool(value)

    return value.lower() in {"true", "yes", "on"}


def bool_to_onoff(value: bool) -> str:
    """Determine if a value is truthy."""
    return "on" if value else "off"


def redact_token(value: str | None) -> str:
    """Return a token rendering that is safe to write to the log.

    Refresh and access tokens are bearer credentials for the account. Logging
    them leaks account control into any debug log that gets shared, so no part
    of the value is kept: only whether there was one.
    """
    if not value:
        return "<missing>"

    return "<redacted>"


def redact_identifier(value: str | None) -> str:
    """Return a device identifier rendering that is safe to write to the log.

    An `icd_id` names one physical thermostat, and a Home Assistant log is
    routinely pasted into an issue or a forum post when a setter misbehaves -
    so a log statement is a publication path, not a private record.

    The last two octets are kept deliberately. A fully masked identifier makes
    a multi-thermostat report unreadable, because every line then names the
    same anonymous device; two octets are enough to tell one unit's timeouts
    from another's without writing down the value the backend addresses it by.

    `None` renders as its own thing rather than as a redaction: `_resolve_futures`
    is documented to receive `icd_id=None` for the initial `state` event, and
    that is a real distinction to keep in the log.
    """
    if value is None:
        return "<no-device>"
    if not value:
        return "<empty-device>"
    # Too short to keep a tail from without reproducing most of the value.
    if len(value) <= 5:
        return "<device:redacted>"

    return f"<device:...{value[-5:]}>"
