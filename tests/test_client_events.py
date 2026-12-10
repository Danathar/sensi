"""Tests for the parts of SensiClient that need no socket.io connection.

`tests/e2e/` covers the client the way Home Assistant drives it - connect,
handshake, setters, refresh. What it cannot reach are the branches that only
happen when something goes wrong at an awkward moment: an ack that arrives after
its future was cancelled, an emit loop that finds the socket gone mid-drain, a
token that expires between two connection attempts.

Those are pure in-process logic, so they are covered here directly rather than
by contorting the fake backend into producing them.

The event-registry, dispatcher and state-handler cases came from PR #37, which
covered them more thoroughly than the first version of this file did - it
asserts the payload each waiter receives rather than only that it completed.
"""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
import socketio

from custom_components.sensi.auth import AuthenticationError, SensiConnectionError
from custom_components.sensi.client import (
    SETTER_NOT_WANTED,
    UNKNOWN_SETTER_ERROR,
    ActionResponse,
    EventInfo,
    SensiClient,
    SensiDevice,
    extract_icd_id,
    get_error_description_from_event_callback,
    is_token_expired,
)
from custom_components.sensi.data import AuthenticationConfig
from custom_components.sensi.utils import redact_identifier
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

ICD_ID = "aa-bb-cc-dd-ee-ff-00-01"


@pytest.fixture
def client(hass: HomeAssistant) -> SensiClient:
    """Return a client with credentials that are valid and not near expiry.

    Unexpired on purpose: the token-refresh tests below drive `_connect`, and a
    client whose stored token is already expired would try to refresh it for
    real before reaching the branch under test.
    """
    config = AuthenticationConfig(
        refresh_token="refresh",
        access_token="access",
        expires_at=99_999_999_999,
        user_id="user",
    )
    return SensiClient(hass, config)


class TestContextManager:
    """`async with SensiClient(...)` disconnects on the way out."""

    async def test_aenter_returns_the_client(self, client: SensiClient) -> None:
        """Entering yields the same client instance."""
        async with client as entered:
            assert entered is client

    async def test_aexit_disconnects_and_does_not_swallow(
        self, client: SensiClient
    ) -> None:
        """Leaving disconnects, and returns False so exceptions propagate."""
        with patch.object(client, "_async_disconnect", AsyncMock()) as mock_disconnect:
            assert await client.__aexit__(None, None, None) is False
            mock_disconnect.assert_awaited_once()

    async def test_aexit_lets_an_exception_through(self, client: SensiClient) -> None:
        """A failure inside the block is not suppressed by the context manager."""
        with (
            patch.object(client, "_async_disconnect", AsyncMock()),
            pytest.raises(ValueError, match="boom"),
        ):
            async with client:
                raise ValueError("boom")


class TestAsyncDisconnect:
    """`_async_disconnect` tears down what shutdown() can reach, and no more.

    socketio.AsyncClient sets `connected` only at the very end of connect(),
    and its shutdown() does nothing for a client that is neither connected
    nor reconnecting. A socket taken mid-handshake is therefore left as it
    was, and wait() on it blocks on the live engine.io transport until the
    DISCONNECT_TIMEOUT expires - ten seconds added to whatever took the
    socket, for nothing.
    """

    @staticmethod
    def _socket(connected: bool) -> MagicMock:
        """Return a socket whose wait() never returns on its own."""

        async def block_forever() -> None:
            await asyncio.Event().wait()

        sio = MagicMock()
        sio.connected = connected
        sio.shutdown = AsyncMock()
        sio.disconnect = AsyncMock()
        sio.wait = AsyncMock(side_effect=block_forever)
        return sio

    async def test_a_connected_socket_is_shut_down_and_drained(
        self, client: SensiClient, monkeypatch
    ) -> None:
        """The established case is unchanged: shutdown(), then wait()."""
        monkeypatch.setattr("custom_components.sensi.client.DISCONNECT_TIMEOUT", 0.01)
        sio = self._socket(connected=True)
        client._sio = sio

        await client._async_disconnect()

        assert client._sio is None
        sio.shutdown.assert_awaited_once()
        sio.wait.assert_awaited_once()
        sio.disconnect.assert_not_awaited()

    async def test_a_socket_that_never_connected_is_not_waited_on(
        self, client: SensiClient, monkeypatch
    ) -> None:
        """A socket shutdown() could not tear down is not drained either.

        With the real library that wait() is DISCONNECT_TIMEOUT of dead time
        on the caller - a coordinator refresh or a setter's recovery. The
        socket here would block for that long if wait() were called; the
        timeout is lowered so a regression fails the test rather than
        stalling it, and the assertion is on the call, not the clock.
        """
        monkeypatch.setattr("custom_components.sensi.client.DISCONNECT_TIMEOUT", 0.01)
        sio = self._socket(connected=False)
        client._sio = sio

        await client._async_disconnect()

        assert client._sio is None
        sio.shutdown.assert_awaited_once()
        sio.wait.assert_not_awaited()

    async def test_a_failed_connection_has_its_http_session_closed(
        self, client: SensiClient
    ) -> None:
        """The session a failed connect() opened does not outlive the socket.

        Uses the real library, left as a failed connect() leaves it: never
        connected, with engine.io's HTTP session still open. shutdown() does
        nothing in that state, so only disconnect() closes the session.
        """
        sio = socketio.AsyncClient(handle_sigint=False)
        session = sio.eio.http = aiohttp.ClientSession()
        client._sio = sio

        try:
            await client._async_disconnect()

            assert session.closed
        finally:
            await session.close()

    @pytest.mark.parametrize("failure", ["raises", "hangs"])
    async def test_a_failing_close_neither_raises_nor_hangs(
        self, client: SensiClient, monkeypatch, failure: str
    ) -> None:
        """disconnect() runs after shutdown(), bounded and with errors suppressed."""
        monkeypatch.setattr("custom_components.sensi.client.DISCONNECT_TIMEOUT", 0.01)
        sio = self._socket(connected=False)
        calls: list[str] = []

        async def shutdown() -> None:
            calls.append("shutdown")

        async def disconnect() -> None:
            calls.append("disconnect")
            if failure == "raises":
                raise RuntimeError("boom")
            await asyncio.Event().wait()

        sio.shutdown = AsyncMock(side_effect=shutdown)
        sio.disconnect = AsyncMock(side_effect=disconnect)
        client._sio = sio

        async with asyncio.timeout(1):
            await client._async_disconnect()

        assert calls == ["shutdown", "disconnect"]

    async def test_the_decision_is_made_before_shutdown_clears_the_flag(
        self, client: SensiClient, monkeypatch
    ) -> None:
        """A socket that shutdown() disconnects is still drained afterwards.

        shutdown() on a connected socket clears `connected` as it goes, so a
        check made after it would skip wait() for every socket, including the
        ones it exists for.
        """
        monkeypatch.setattr("custom_components.sensi.client.DISCONNECT_TIMEOUT", 0.01)
        sio = self._socket(connected=True)

        async def shutdown() -> None:
            sio.connected = False

        sio.shutdown = AsyncMock(side_effect=shutdown)
        client._sio = sio

        await client._async_disconnect()

        sio.wait.assert_awaited_once()

    async def test_without_a_socket_there_is_nothing_to_do(
        self, client: SensiClient
    ) -> None:
        """A client that never connected, or was already stopped, is a no-op."""
        client._sio = None

        await client._async_disconnect()

        assert client._sio is None


class TestUpdateDevices:
    """The coordinator's refresh: reconnect, then wait for each device's state."""

    async def test_a_failed_connect_leaves_no_state_waiter_pending(
        self, client: SensiClient, mock_json
    ) -> None:
        """The waiters registered before connecting go when the connect fails.

        They are created before connect() so that a state burst inside the
        handshake resolves them. A refresh whose connect raised has nobody
        left waiting, and a pending waiter would sit in the registry until
        the next state event - one per device for every refresh that fails
        through an outage.
        """
        client._update_state([mock_json])

        with (
            patch.object(
                client,
                "_connect",
                AsyncMock(side_effect=SensiConnectionError("Sensi is down")),
            ),
            pytest.raises(SensiConnectionError),
        ):
            await client.async_update_devices()

        waiters = client._futures.get(("state", mock_json["icd_id"]), [])
        assert [waiter for waiter in waiters if not waiter.done()] == []


class TestEventFutures:
    """Test cases for the (event, icd_id) future registry."""

    async def test_create_event_future_registers_future(self, client) -> None:
        """A created future is registered under its (event, icd_id) key."""
        future = await client._create_event_future("info", "icd-1")

        assert client._futures[("info", "icd-1")] == [future]
        assert not future.done()

        future.cancel()

    async def test_create_event_future_appends_to_existing_key(self, client) -> None:
        """Two waiters on the same key share one future list."""
        first = await client._create_event_future("info", "icd-1")
        second = await client._create_event_future("info", "icd-1")

        assert client._futures[("info", "icd-1")] == [first, second]
        assert first is not second

        first.cancel()
        second.cancel()

    async def test_create_event_future_separates_keys(self, client) -> None:
        """The same event for two devices uses two separate keys."""
        first = await client._create_event_future("info", "icd-1")
        second = await client._create_event_future("info", "icd-2")

        assert client._futures[("info", "icd-1")] == [first]
        assert client._futures[("info", "icd-2")] == [second]

        first.cancel()
        second.cancel()

    async def test_resolve_futures_resolves_and_clears(self, client) -> None:
        """Resolving hands the data to every waiter and drops the key."""
        first = await client._create_event_future("info", "icd-1")
        second = await client._create_event_future("info", "icd-1")

        client._resolve_futures("info", "icd-1", {"payload": 1})

        assert await first == {"payload": 1}
        assert await second == {"payload": 1}
        assert ("info", "icd-1") not in client._futures

    async def test_resolve_futures_without_waiters(self, client) -> None:
        """Resolving an unknown key is a no-op rather than a KeyError."""
        client._resolve_futures("info", "icd-unknown", {"payload": 1})

        assert client._futures == {}

    async def test_resolve_futures_ignores_already_resolved(self, client) -> None:
        """An already-resolved future does not raise InvalidStateError."""
        future = await client._create_event_future("info", "icd-1")
        future.set_result("first")

        client._resolve_futures("info", "icd-1", "second")

        assert await future == "first"
        assert ("info", "icd-1") not in client._futures

    async def test_resolve_futures_resolves_the_waiters_behind_a_cancelled_one(
        self, client
    ) -> None:
        """One dead future must not strand the waiters queued behind it.

        `set_result` on a cancelled future raises `InvalidStateError`. With the
        suppress wrapped around the loop rather than around the call, that
        exception left the loop and every later waiter went unresolved until
        its own timeout - one wasted coordinator cycle per timeout.
        """
        stale = await client._create_event_future("info", "icd-1")
        first = await client._create_event_future("info", "icd-1")
        second = await client._create_event_future("info", "icd-1")
        # Cancelled after the others were created, so the pruning in
        # _create_event_future cannot remove it: this is the ordering that
        # actually happens, with the corpse first in the list.
        stale.cancel()
        assert stale.cancelled()

        client._resolve_futures("info", "icd-1", {"payload": 1})

        # done() before await: on the unfixed client these are never resolved,
        # and awaiting one would hang the suite instead of failing it.
        assert first.done()
        assert second.done()
        assert await first == {"payload": 1}
        assert await second == {"payload": 1}

    async def test_resolve_futures_resolves_the_waiters_behind_a_resolved_one(
        self, client
    ) -> None:
        """The same holds for a future that already has a result."""
        stale = await client._create_event_future("info", "icd-1")
        live = await client._create_event_future("info", "icd-1")
        stale.set_result("first")

        client._resolve_futures("info", "icd-1", "second")

        assert live.done()
        assert await stale == "first"
        assert await live == "second"

    async def test_a_timed_out_waiter_does_not_strand_the_next_one(
        self, client
    ) -> None:
        """The whole shape, as it happens in production.

        `asyncio.wait_for` cancels the future it was handed, and only
        `_resolve_futures` clears the key, so the cancelled future is still
        sitting in the list when the next event for that key arrives. The
        fresh waiter behind it used to time out too.
        """
        with pytest.raises(TimeoutError):
            await client._wait_for_event("info", "icd-1", timeout=0)

        async def resolve_soon() -> None:
            # Let the second _wait_for_event register its future first.
            await asyncio.sleep(0)
            client._resolve_futures("info", "icd-1", {"payload": 3})

        # An explicit short timeout: the unfixed client leaves this waiter
        # unresolved, and the default 5s would just make the failure slow.
        results = await asyncio.gather(
            client._wait_for_event("info", "icd-1", timeout=1), resolve_soon()
        )

        assert results[0] == {"payload": 3}

    async def test_create_event_future_drops_futures_nobody_awaits(
        self, client
    ) -> None:
        """A new waiter clears the corpses left behind by earlier ones.

        Nothing else prunes this list between events, so without it a key
        collects one dead future per timeout and the "Resolving N futures"
        debug line counts them as real waiters.
        """
        cancelled = await client._create_event_future("info", "icd-1")
        resolved = await client._create_event_future("info", "icd-1")
        cancelled.cancel()
        resolved.set_result("done")

        fresh = await client._create_event_future("info", "icd-1")

        assert client._futures[("info", "icd-1")] == [fresh]

        fresh.cancel()

    async def test_create_event_future_keeps_the_waiters_still_waiting(
        self, client
    ) -> None:
        """Pruning must not evict a waiter that is still pending."""
        waiting = await client._create_event_future("info", "icd-1")

        fresh = await client._create_event_future("info", "icd-1")

        assert client._futures[("info", "icd-1")] == [waiting, fresh]

        client._resolve_futures("info", "icd-1", "data")

        assert waiting.done()
        assert fresh.done()
        assert await waiting == "data"
        assert await fresh == "data"

    async def test_resolve_futures_distinguishes_icd_id(self, client) -> None:
        """Resolving one device's future leaves another device's future pending."""
        mine = await client._create_event_future("info", "icd-1")
        theirs = await client._create_event_future("info", "icd-2")

        client._resolve_futures("info", "icd-1", "data")

        assert await mine == "data"
        assert not theirs.done()

        theirs.cancel()

    async def test_wait_for_event_returns_resolved_data(self, client) -> None:
        """A resolved future is handed back to the waiter."""

        async def resolve_soon() -> None:
            # Let _wait_for_event register its future first.
            await asyncio.sleep(0)
            client._resolve_futures("info", "icd-1", {"payload": 2})

        results = await asyncio.gather(
            client._wait_for_event("info", "icd-1"), resolve_soon()
        )

        assert results[0] == {"payload": 2}

    async def test_wait_for_event_times_out(self, client, caplog) -> None:
        """A timed out wait logs and raises.

        It used to return None, which is also what a resolved initial `state`
        future yields - so wait_for_devices could not tell a backend that
        answered from one that never did, and finished setup with no devices.
        """
        with pytest.raises(TimeoutError):
            await client._wait_for_event("info", "icd-1", timeout=0)

        assert "Timed out waiting for event 'info'" in caplog.text


class TestOnEvent:
    """Test cases for the _on_event dispatcher."""

    @pytest.mark.parametrize(
        ("event", "handler"),
        [
            ("state", "_update_state"),
            ("capabilities", "_update_capabilities"),
            ("info", "_update_info"),
        ],
    )
    def test_dispatches_to_handler(self, client, event: str, handler: str) -> None:
        """Each known event is routed to its own handler."""
        data = {"icd_id": "icd-1"}

        with patch.object(client, handler) as mock_handler:
            client._on_event(event, data)

        mock_handler.assert_called_once_with(data)

    async def test_unknown_event_resolves_futures(self, client) -> None:
        """An unrecognized event resolves its (event, None) waiters."""
        future = await client._create_event_future("set_temperature", None)

        client._on_event("set_temperature", {"icd_id": "icd-1"})

        # The dispatcher deliberately resolves with None, not with the payload.
        assert await future is None

    def test_unknown_event_does_not_call_update_handlers(self, client) -> None:
        """An unrecognized event touches none of the state handlers."""
        with (
            patch.object(client, "_update_state") as mock_state,
            patch.object(client, "_update_capabilities") as mock_capabilities,
            patch.object(client, "_update_info") as mock_info,
        ):
            client._on_event("set_temperature", {"icd_id": "icd-1"})

        mock_state.assert_not_called()
        mock_capabilities.assert_not_called()
        mock_info.assert_not_called()


class TestUpdateState:
    """Test cases for the _update_state handler."""

    @pytest.mark.parametrize("data", [None, []])
    async def test_empty_payload_answers_the_initial_wait_only(
        self, client, data
    ) -> None:
        """An empty state event creates no device but is still the answer.

        The initial-state waiter resolves, so an account with no thermostats
        finishes setup at once instead of waiting out PREPARE_DEVICES_TIMEOUT
        and then looking exactly like a backend that never sent `state`. The
        per-device waiters a refresh creates stay pending: nothing in the
        payload updated them.
        """
        initial = await client._create_event_future("state", None)
        per_device = await client._create_event_future("state", ICD_ID)

        client._update_state(data)

        assert client.get_devices() == []
        assert initial.done()
        assert await initial is None
        assert not per_device.done()

        per_device.cancel()

    async def test_creates_device_and_resolves_futures(self, client, mock_json) -> None:
        """A first state event creates the device and resolves both futures."""
        icd_id = mock_json["icd_id"]
        initial_future = await client._create_event_future("state", None)
        device_future = await client._create_event_future("state", icd_id)

        client._update_state([mock_json])

        assert [device.identifier for device in client.get_devices()] == [icd_id]
        assert await initial_future is None
        assert await device_future == mock_json

    async def test_updates_existing_device(self, client, mock_json) -> None:
        """A second state event updates the device already in the registry."""
        client._update_state([mock_json])
        device = client.get_devices()[0]

        update = {
            "icd_id": mock_json["icd_id"],
            "state": {**mock_json["state"], "display_temp": 61},
        }
        device_future = await client._create_event_future("state", update["icd_id"])

        client._update_state([update])

        assert client.get_devices() == [device]
        assert device.state.display_temp == 61
        assert await device_future == update

    async def test_registration_only_payload_skips_device_future(
        self, client, mock_json
    ) -> None:
        """A payload carrying no state resolves the initial future only.

        The first state event on connect usually carries registration and
        capabilities but no state, so per-device waiters must stay pending.
        """
        client._update_state([mock_json])

        stateless = {
            "icd_id": mock_json["icd_id"],
            "registration": mock_json["registration"],
        }
        initial_future = await client._create_event_future("state", None)
        device_future = await client._create_event_future("state", stateless["icd_id"])

        client._update_state([stateless])

        assert await initial_future is None
        assert not device_future.done()

        device_future.cancel()

    async def test_item_without_icd_id_is_skipped(self, client) -> None:
        """An entry with no icd_id creates no device."""
        initial_future = await client._create_event_future("state", None)

        client._update_state([{"state": {"display_temp": 70}}])

        assert client.get_devices() == []
        # The initial future is resolved regardless of whether any item was usable.
        assert await initial_future is None

    async def test_resolves_each_device_in_a_batch(self, client, mock_json) -> None:
        """A multi-device event resolves every device's future."""
        second = {**mock_json, "icd_id": "aa-bb-cc-dd-ee-ff-00-03"}
        first_future = await client._create_event_future("state", mock_json["icd_id"])
        second_future = await client._create_event_future("state", second["icd_id"])

        client._update_state([mock_json, second])

        assert len(client.get_devices()) == 2
        assert await first_future == mock_json
        assert await second_future == second

    async def test_one_unparseable_device_does_not_block_the_others(
        self, client, mock_json
    ) -> None:
        """A device this parser chokes on must not cost every other device.

        _update_state parses every device in one loop and then resolves the
        state futures for all of them. An exception escaping the parse skipped
        that entirely: on connect the initial state wait timed out and setup
        raised ConfigEntryNotReady, and at runtime every entity went
        unavailable after two failed refreshes - over one thermostat.
        """
        broken = {**mock_json, "icd_id": "aa-bb-cc-dd-ee-ff-00-04"}
        initial_future = await client._create_event_future("state", None)
        broken_future = await client._create_event_future("state", broken["icd_id"])
        healthy_future = await client._create_event_future("state", mock_json["icd_id"])

        real_create = SensiDevice.create

        def create(item):
            if item["icd_id"] == broken["icd_id"]:
                raise AttributeError("'NoneType' object has no attribute 'get'")
            return real_create(item)

        with patch(
            "custom_components.sensi.client.SensiDevice.create", side_effect=create
        ):
            # Broken first, so a failure that ended the loop would take the
            # healthy device with it.
            client._update_state([broken, mock_json])

        assert [device.identifier for device in client.get_devices()] == [
            mock_json["icd_id"]
        ]
        assert await initial_future is None
        assert await healthy_future == mock_json
        assert not broken_future.done()
        # Unparseable is not the same as not on the account.
        assert client.get_reported_identifiers() == {
            broken["icd_id"],
            mock_json["icd_id"],
        }

        broken_future.cancel()

    async def test_the_unparseable_device_is_not_named_in_the_log(
        self, client, mock_json, caplog
    ) -> None:
        """The parse failure is logged; the identifier in it is redacted.

        `docs/SECURITY-AI.md` forbids a real `icd_id` in a log statement, and
        this one repeats every 30 seconds for as long as the backend keeps
        sending the shape it cannot read.
        """
        broken = {**mock_json, "icd_id": "aa-bb-cc-dd-ee-ff-00-04"}

        def create(item):
            raise AttributeError("'NoneType' object has no attribute 'get'")

        with (
            patch(
                "custom_components.sensi.client.SensiDevice.create", side_effect=create
            ),
            caplog.at_level(logging.DEBUG, logger="custom_components.sensi"),
        ):
            client._update_state([broken])

        assert "Unable to parse the state payload" in caplog.text
        assert broken["icd_id"] not in caplog.text
        assert redact_identifier(broken["icd_id"]) in caplog.text

    async def test_a_null_container_no_longer_discards_the_event(
        self, client, mock_json_with_nulls
    ) -> None:
        """The payload from the issue, straight through the handler.

        With the containers guarded this parses rather than raising, so it
        needs no per-device rescue - the guard above is for shapes nobody has
        thought of yet.
        """
        icd_id = mock_json_with_nulls["icd_id"]
        initial_future = await client._create_event_future("state", None)
        device_future = await client._create_event_future("state", icd_id)

        client._update_state([mock_json_with_nulls])

        assert [device.identifier for device in client.get_devices()] == [icd_id]
        assert await initial_future is None
        assert await device_future == mock_json_with_nulls

    async def test_an_unparseable_update_leaves_the_previous_state(
        self, client, mock_json
    ) -> None:
        """A device already known keeps the state it had, rather than losing it."""
        client._update_state([mock_json])
        device = client.get_devices()[0]
        previous_temp = device.state.display_temp

        with patch.object(device, "update_state", side_effect=AttributeError("boom")):
            client._update_state([{**mock_json, "state": {"display_temp": 61}}])

        assert device.state.display_temp == previous_temp


class TestUpdateInfo:
    """Test cases for the _update_info handler."""

    async def test_updates_known_device_and_resolves(self, client, mock_json) -> None:
        """Info for a known device updates it and resolves its future."""
        client._update_state([mock_json])
        device = client.get_devices()[0]

        data = {
            "icd_id": mock_json["icd_id"],
            "serial_number": "TESTSERIAL0001",
            "model_number": "1FTEST-MODEL",
        }
        future = await client._create_event_future("info", data["icd_id"])

        client._update_info(data)

        assert device.info.serial_number == "TESTSERIAL0001"
        assert device.info.model_number == "1FTEST-MODEL"
        assert await future == data

    async def test_unknown_device_still_resolves(self, client) -> None:
        """Info for an unknown device resolves the waiter without a device update."""
        data = {"icd_id": "icd-unknown", "serial_number": "S1"}
        future = await client._create_event_future("info", "icd-unknown")

        client._update_info(data)

        assert client.get_devices() == []
        assert await future == data

    @pytest.mark.parametrize("data", [None, {}, {"serial_number": "S1"}])
    async def test_unusable_payload_is_ignored(self, client, data) -> None:
        """A falsy payload, or one with no icd_id, resolves nothing."""
        future = await client._create_event_future("info", "icd-1")

        client._update_info(data)

        assert not future.done()

        future.cancel()


class TestUpdateCapabilities:
    """Test cases for the _update_capabilities handler."""

    async def test_updates_known_device_and_resolves(self, client, mock_json) -> None:
        """Capabilities for a known device update it and resolve its future."""
        client._update_state([mock_json])
        device = client.get_devices()[0]

        data = {"icd_id": mock_json["icd_id"], **mock_json["capabilities"]}
        data["keypad_lockout"] = "yes"
        future = await client._create_event_future("capabilities", data["icd_id"])

        client._update_capabilities(data)

        assert device.capabilities.keypad_lockout is True
        assert await future == data

    async def test_unknown_device_still_resolves(self, client) -> None:
        """Capabilities for an unknown device resolve the waiter only."""
        data = {"icd_id": "icd-unknown", "keypad_lockout": "yes"}
        future = await client._create_event_future("capabilities", "icd-unknown")

        client._update_capabilities(data)

        assert client.get_devices() == []
        assert await future == data

    @pytest.mark.parametrize("data", [None, {}, {"keypad_lockout": "yes"}])
    async def test_unusable_payload_is_ignored(self, client, data) -> None:
        """A falsy payload, or one with no icd_id, resolves nothing."""
        future = await client._create_event_future("capabilities", "icd-1")

        client._update_capabilities(data)

        assert not future.done()

        future.cancel()


class TestSetterAcks:
    """`_async_invoke_setter` and the ack callback it installs."""

    async def _invoke(self, client: SensiClient, ack: tuple | None):
        """Run a setter, replying with `ack` (or not replying at all)."""

        async def fake_send(name, data, callback=None, future=None, still_wanted=None):
            if ack is not None and callback is not None:
                callback(*ack)

        with patch.object(client, "_send_event", fake_send):
            return await client._async_invoke_setter("set_thing", {"icd_id": ICD_ID})

    async def test_empty_ack_is_a_success(self, client: SensiClient) -> None:
        """A callback invoked with no arguments means "accepted"."""
        response = await self._invoke(client, ())
        assert response.error is None
        assert response.data == {}

    async def test_none_payload_ack_is_a_success(self, client: SensiClient) -> None:
        """An explicit null payload is also a success, not a failure."""
        response = await self._invoke(client, (None,))
        assert response.error is None
        assert response.data == {}

    @pytest.mark.parametrize("payload", ["accepted", ""], ids=["accepted", "empty"])
    async def test_an_accepting_string_is_a_success_with_no_detail(
        self, client: SensiClient, payload: str
    ) -> None:
        """An "accepted" string carries no detail, like an empty ack."""
        response = await self._invoke(client, (payload,))
        assert response.error is None
        assert response.data == {}

    @pytest.mark.parametrize("ack", [("rejected",), (None, "rejected")])
    async def test_any_other_string_is_a_refusal(
        self, client: SensiClient, ack: tuple
    ) -> None:
        """A text reply other than "accepted" is the thermostat saying no."""
        response = await self._invoke(client, ack)
        assert response.error == "rejected"
        assert response.data is None

    async def test_a_dict_payload_is_passed_through(self, client: SensiClient) -> None:
        """A setter that reads detail out of the ack gets it unchanged."""
        response = await self._invoke(client, ({"mode": "heat"},))
        assert response.error is None
        assert response.data == {"mode": "heat"}

    async def test_error_payload_becomes_the_error_description(
        self, client: SensiClient
    ) -> None:
        """The thermostat's error code is what the caller sees."""
        response = await self._invoke(
            client, ({"error": {"description": "ThermostatOffline"}},)
        )
        assert response.error == "ThermostatOffline"
        assert response.data is None

    async def test_two_argument_ack_is_split_into_error_and_data(
        self, client: SensiClient
    ) -> None:
        """socket.io acks arrive as (error, data) when both are present."""
        response = await self._invoke(client, (None, {"mode": "heat"}))
        assert response.error is None
        assert response.data == {"mode": "heat"}

    async def test_no_ack_at_all_is_reported_as_a_failure(
        self, client: SensiClient
    ) -> None:
        """A thermostat that never answers must not leave the caller hanging."""
        with patch("custom_components.sensi.client.SET_EVENT_TIMEOUT", 0.01):
            response = await self._invoke(client, None)

        assert response.error == "Future not done"
        assert response.data is None

    async def test_ack_arriving_after_cancellation_is_dropped(
        self, client: SensiClient
    ) -> None:
        """A late ack must not touch a future that was already cancelled."""
        captured: list = []

        async def capture(name, data, callback=None, future=None, still_wanted=None):
            captured.append(callback)

        with (
            patch.object(client, "_send_event", capture),
            patch("custom_components.sensi.client.SET_EVENT_TIMEOUT", 0.01),
        ):
            response = await client._async_invoke_setter("set_thing", {})

        assert response.error == "Future not done"

        # The late reply lands after the setter has given up. It must be a
        # no-op rather than an InvalidStateError in a socket.io callback.
        captured[0]({"late": True})


class TestEmitLoop:
    """The background queue drain."""

    async def _run_once(self, client: SensiClient) -> None:
        """Run the emit loop just long enough for one pass."""
        task = asyncio.get_running_loop().create_task(client._emit_loop())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def test_queued_events_are_emitted_while_connected(
        self, client: SensiClient
    ) -> None:
        """The happy path: drain the queue onto the socket."""
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        await client._send_event("get_info", {"icd_id": ICD_ID})
        await self._run_once(client)

        sio.emit.assert_awaited_once_with("get_info", {"icd_id": ICD_ID}, None, None)

    async def test_a_disconnect_mid_drain_requeues_the_event(
        self, client: SensiClient
    ) -> None:
        """Work is put back rather than dropped when the socket goes away.

        The loop checks `connected` once for itself and again for each item it
        pulls off the queue. This socket answers True to the first check and
        False to the second, which is exactly the race the requeue branch
        exists for - the connection drops between deciding to drain and
        emitting.
        """
        checks = 0

        class FlakySocket:
            emit = AsyncMock()

            @property
            def connected(self) -> bool:
                nonlocal checks
                checks += 1
                return checks == 1

        client._sio = FlakySocket()
        client._event_queue.put_nowait(EventInfo("get_info", {}, None))

        await self._run_once(client)

        assert checks >= 2, "the loop never reached the per-item check"
        FlakySocket.emit.assert_not_awaited()
        assert client._event_queue.qsize() == 1

    async def test_an_emit_type_error_is_logged_not_fatal(
        self, client: SensiClient
    ) -> None:
        """A malformed payload must not kill the background task."""
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock(side_effect=TypeError("not serialisable"))
        client._sio = sio

        await client._send_event("set_thing", object())
        await self._run_once(client)

        sio.emit.assert_awaited()

    async def test_a_setter_nobody_is_waiting_for_is_discarded(
        self, client: SensiClient
    ) -> None:
        """A timed out setter must not reach the thermostat on the next connect.

        _async_invoke_setter waits SET_EVENT_TIMEOUT and then tells the caller
        "Future not done", but the event stayed on the queue. The socket is
        torn down and rebuilt on every 30-second refresh, so the command went
        out on the next connect - the thermostat acting on something the user
        was told had failed, possibly an hour later.
        """
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        timed_out = asyncio.get_running_loop().create_future()
        timed_out.cancel()
        client._event_queue.put_nowait(
            EventInfo("set_temperature", {"value": 72}, None, timed_out)
        )

        await self._run_once(client)

        sio.emit.assert_not_awaited()
        assert client._event_queue.qsize() == 0

    async def test_a_setter_still_being_waited_on_is_emitted(
        self, client: SensiClient
    ) -> None:
        """The discard must not swallow a setter with a live caller."""
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        waiting = asyncio.get_running_loop().create_future()
        client._event_queue.put_nowait(
            EventInfo("set_temperature", {"value": 72}, None, waiting)
        )

        await self._run_once(client)

        sio.emit.assert_awaited_once_with("set_temperature", {"value": 72}, None, None)

        waiting.cancel()

    async def test_a_setter_no_longer_wanted_is_discarded_and_answered(
        self, client: SensiClient
    ) -> None:
        """A withdrawn setter is not emitted, and its caller hears so at once.

        The dropped-setpoint re-send withdraws itself this way when a newer
        value replaces its record while it waits for the wire (#638).
        """
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        async def setter() -> ActionResponse:
            return await client._async_emit_setter(
                "set_temperature", {"value": 72}, still_wanted=lambda: False
            )

        task = asyncio.get_running_loop().create_task(setter())
        await asyncio.sleep(0)
        await self._run_once(client)
        response = await asyncio.wait_for(task, 1)

        sio.emit.assert_not_awaited()
        assert client._event_queue.qsize() == 0
        assert response.error == SETTER_NOT_WANTED
        assert response.sent is False
        assert client._setter_acks_in_flight == 0

    async def test_a_withdrawn_event_with_no_caller_is_discarded(
        self, client: SensiClient
    ) -> None:
        """No future to answer: the event is dropped and the queue moves on."""
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        client._event_queue.put_nowait(
            EventInfo("set_temperature", {"value": 72}, None, None, lambda: False)
        )
        client._event_queue.put_nowait(EventInfo("get_info", {}, None))

        await self._run_once(client)

        sio.emit.assert_awaited_once_with("get_info", {}, None, None)
        assert client._event_queue.qsize() == 0

    async def test_a_setter_still_wanted_is_emitted(self, client: SensiClient) -> None:
        """A predicate that still says yes leaves the setter alone."""
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        waiting = asyncio.get_running_loop().create_future()
        client._event_queue.put_nowait(
            EventInfo("set_temperature", {"value": 72}, None, waiting, lambda: True)
        )

        await self._run_once(client)

        sio.emit.assert_awaited_once_with("set_temperature", {"value": 72}, None, None)

        waiting.cancel()

    async def test_a_getter_survives_because_it_queues_no_future(
        self, client: SensiClient
    ) -> None:
        """Getters legitimately want to outlive a reconnect.

        get_info and get_capabilities are re-requested rather than retried by
        the caller, so they carry no future and the discard never applies to
        them.
        """
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        await client._send_event("get_info", {"icd_id": ICD_ID})

        queued = client._event_queue.get_nowait()
        assert queued.future is None
        client._event_queue.put_nowait(queued)

        await self._run_once(client)

        sio.emit.assert_awaited_once_with("get_info", {"icd_id": ICD_ID}, None, None)

    async def test_a_stale_setter_does_not_block_the_ones_behind_it(
        self, client: SensiClient
    ) -> None:
        """Discarding one item continues the drain rather than ending it."""
        sio = MagicMock()
        sio.connected = True
        sio.emit = AsyncMock()
        client._sio = sio

        timed_out = asyncio.get_running_loop().create_future()
        timed_out.cancel()
        client._event_queue.put_nowait(
            EventInfo("set_temperature", {}, None, timed_out)
        )
        client._event_queue.put_nowait(EventInfo("get_info", {"icd_id": ICD_ID}, None))

        await self._run_once(client)

        sio.emit.assert_awaited_once_with("get_info", {"icd_id": ICD_ID}, None, None)
        assert client._event_queue.qsize() == 0

    async def test_the_loop_idles_while_disconnected(self, client: SensiClient) -> None:
        """With no socket the loop waits instead of spinning or crashing."""
        client._sio = None

        await client._send_event("get_info", {"icd_id": ICD_ID})
        await self._run_once(client)

        # Nothing was consumed - the event is still waiting for a connection.
        assert client._event_queue.qsize() == 1


class TestCirculatingFan:
    """Capability gating on the circulating fan setter."""

    async def test_setting_it_on_an_incapable_device_raises(
        self, client: SensiClient, mock_device
    ) -> None:
        """The thermostat is never asked for something it cannot do."""
        mock_device.capabilities.circulating_fan.capable = False

        with pytest.raises(HomeAssistantError, match="does not support it") as err:
            await client.async_set_circulating_fan_mode(mock_device, True, 20)

        # Home Assistant logs this message as well as showing it, so it is
        # subject to the same rule as a log statement: the device name says
        # which thermostat refused, the icd_id stays redacted.
        assert mock_device.identifier not in str(err.value)
        assert mock_device.name in str(err.value)


class TestTokenRefresh:
    """`try_refresh_access_token` and the refresh branches of `_connect`."""

    async def test_an_unexpected_refresh_failure_becomes_a_connection_error(
        self, client: SensiClient
    ) -> None:
        """A type the auth layer does not document is normalised.

        Only unexpected types. AuthenticationError and SensiConnectionError
        already say which kind of failure they are, and that difference is
        what decides whether Home Assistant retries or asks for a new token -
        see the two tests below.
        """
        with (
            patch(
                "custom_components.sensi.client.refresh_access_token",
                side_effect=RuntimeError("no network"),
            ),
            pytest.raises(SensiConnectionError, match="Error refreshing tokens"),
        ):
            await client.try_refresh_access_token()

    async def test_rotated_tokens_go_to_the_clients_own_entry(
        self, hass: HomeAssistant, mock_coordinator
    ) -> None:
        """The refresh names the entry, so the store writes that entry's record.

        The store keeps one record per config entry. A refresh that did not
        say which entry it was for could not keep a second account's tokens
        apart from the first's.
        """
        client = mock_coordinator.client
        sent = client._config.refresh_token
        fresh = AuthenticationConfig(
            refresh_token="refresh2",
            access_token="access2",
            expires_at=99_999_999_999,
            user_id="user",
        )

        with patch(
            "custom_components.sensi.client.refresh_access_token",
            AsyncMock(return_value=fresh),
        ) as mock_refresh:
            await client.try_refresh_access_token()

        mock_refresh.assert_awaited_once_with(
            hass, mock_coordinator.config_entry.entry_id, sent
        )

    async def test_a_rejected_token_is_not_disguised_as_a_connection_error(
        self, client: SensiClient
    ) -> None:
        """AuthenticationError has to reach the caller intact.

        auth._get_new_tokens raises it for a 4xx, meaning the refresh token
        itself is bad. Wrapping it in SensiConnectionError left the
        coordinator's ConfigEntryAuthFailed branch - and therefore the reauth
        prompt - unreachable from the only place that can detect a bad token.
        """
        with (
            patch(
                "custom_components.sensi.client.refresh_access_token",
                side_effect=AuthenticationError("Invalid token"),
            ),
            pytest.raises(AuthenticationError, match="Invalid token"),
        ):
            await client.try_refresh_access_token()

    async def test_a_connection_error_is_passed_through_unwrapped(
        self, client: SensiClient
    ) -> None:
        """A 5xx is already the right type; re-wrapping only loses its message."""
        with (
            patch(
                "custom_components.sensi.client.refresh_access_token",
                side_effect=SensiConnectionError("Sensi is down"),
            ),
            pytest.raises(SensiConnectionError, match="Sensi is down"),
        ):
            await client.try_refresh_access_token()

    async def test_connect_does_not_rewrap_a_rejected_token(
        self, hass: HomeAssistant
    ) -> None:
        """The second layer that was erasing the distinction.

        The pre-connect refresh runs inside _connect's try, whose catch-all
        turned everything into SensiConnectionError("Failed to connect"). Even
        with try_refresh_access_token fixed, that would have re-disguised the
        rejected token one frame later.
        """
        expired = AuthenticationConfig(
            refresh_token="revoked",
            access_token="access",
            expires_at=0,
            user_id="user",
        )
        client = SensiClient(hass, expired)

        with (
            patch(
                "custom_components.sensi.client.refresh_access_token",
                side_effect=AuthenticationError("Invalid token"),
            ),
            patch.object(client, "_connect_client", AsyncMock()) as mock_connect,
            pytest.raises(AuthenticationError, match="Invalid token"),
        ):
            await client._connect()

        # It never got as far as the socket: the token was rejected first.
        mock_connect.assert_not_awaited()

    async def test_an_expired_token_is_refreshed_before_connecting(
        self, hass: HomeAssistant
    ) -> None:
        """A token known to be expired is renewed rather than tried and failed."""
        expired = AuthenticationConfig(
            refresh_token="refresh",
            access_token="access",
            expires_at=0,
            user_id="user",
        )
        client = SensiClient(hass, expired)
        fresh = AuthenticationConfig(
            refresh_token="refresh2",
            access_token="access2",
            expires_at=99_999_999_999,
            user_id="user",
        )

        with (
            patch(
                "custom_components.sensi.client.refresh_access_token",
                AsyncMock(return_value=fresh),
            ) as mock_refresh,
            patch.object(client, "_connect_client", AsyncMock()),
            patch("custom_components.sensi.client.socketio.AsyncClient", MagicMock()),
        ):
            await client._connect()

        mock_refresh.assert_awaited_once()

    async def test_a_connection_timeout_is_wrapped(self, client: SensiClient) -> None:
        """A timeout reaching Sensi is reported as a connection error."""
        with (
            patch.object(
                client, "_connect_client", AsyncMock(side_effect=TimeoutError)
            ),
            patch("custom_components.sensi.client.socketio.AsyncClient", MagicMock()),
            pytest.raises(
                SensiConnectionError, match="Timed out making the connection"
            ),
        ):
            await client._connect()

    async def test_an_unexpected_failure_is_wrapped(self, client: SensiClient) -> None:
        """Anything else is still a connection error, never a bare exception."""
        with (
            patch.object(
                client, "_connect_client", AsyncMock(side_effect=RuntimeError("odd"))
            ),
            patch("custom_components.sensi.client.socketio.AsyncClient", MagicMock()),
            pytest.raises(SensiConnectionError, match="Failed to connect"),
        ):
            await client._connect()


class TestGetErrorDescriptionFromEventCallback:
    """Test cases for get_error_description_from_event_callback."""

    def test_none(self):
        """No error payload yields an empty description."""
        assert get_error_description_from_event_callback(None) == ""

    def test_empty_dict(self):
        """An empty payload yields an empty description."""
        assert get_error_description_from_event_callback({}) == ""

    def test_description_with_icd_id(self):
        """The description is read out of the nested error object."""
        error = {
            "error": {"description": "InvalidScale"},
            "icd_id": "aa-bb-cc-dd-ee-ff-00-02",
        }
        assert get_error_description_from_event_callback(error) == "InvalidScale"

    def test_description_without_icd_id(self):
        """A payload with no icd_id still yields its description."""
        assert (
            get_error_description_from_event_callback(
                {"error": {"description": "Forbidden"}}
            )
            == "Forbidden"
        )

    @pytest.mark.parametrize(
        "error",
        [
            {"error": {}},
            {"error": {"code": 403}},
            {"error": {"description": ""}},
            {"error": {"description": None}},
            {"error": {"description": 403}},
            {"error": ""},
            {"error": None},
            {"error": 403},
            {"icd_id": "abc"},
            ["Forbidden"],
            403,
        ],
        ids=[
            "empty_error_object",
            "code_only",
            "empty_description",
            "none_description",
            "non_string_description",
            "empty_string_error",
            "none_error",
            "int_error",
            "no_error_key",
            "list_payload",
            "int_payload",
        ],
    )
    def test_a_truthy_error_without_a_readable_message_is_still_an_error(self, error):
        """An error we cannot read a message out of is never the empty string.

        The setter path treats a falsy description as an accepted write, so
        "" here would turn a refusal into a success (#216).
        """
        assert get_error_description_from_event_callback(error) == UNKNOWN_SETTER_ERROR

    def test_string_error(self):
        """A two-argument ack can carry the error as a bare string."""
        assert get_error_description_from_event_callback("Forbidden") == "Forbidden"

    def test_string_error_object(self):
        """The nested error can itself be a bare string."""
        assert (
            get_error_description_from_event_callback({"error": "Forbidden"})
            == "Forbidden"
        )

    def test_message_is_read_when_description_is_absent(self):
        """A `message` field stands in for a missing `description`."""
        assert (
            get_error_description_from_event_callback(
                {"error": {"message": "jwt expired"}}
            )
            == "jwt expired"
        )

    def test_unknown_error_does_not_echo_the_payload(self):
        """The fallback is fixed text, not repr(payload), which can carry an icd_id."""
        assert "aa-bb-cc" not in get_error_description_from_event_callback(
            {"error": {"code": 403}, "icd_id": "aa-bb-cc-dd-ee-ff-00-02"}
        )


class TestIsTokenExpired:
    """Test cases for is_token_expired."""

    def test_jwt_expired(self):
        """The documented expiry message is recognized."""
        assert is_token_expired({"message": "jwt expired"}) is True

    def test_other_message(self):
        """An unrelated message is not an expiry."""
        assert is_token_expired({"message": "Unauthorized"}) is False

    def test_empty_dict(self):
        """An empty dict is not an expiry."""
        assert not is_token_expired({})

    def test_none(self):
        """A missing payload is not an expiry."""
        assert is_token_expired(None) is False

    def test_non_dict(self):
        """A non-dict payload (socketio can hand back a string) is not an expiry."""
        assert is_token_expired("jwt expired") is False


class TestExtractIcdId:
    """Test cases for extract_icd_id."""

    def test_present(self):
        """The icd_id is returned when present."""
        assert extract_icd_id({"icd_id": "aa-bb-cc-dd-ee-ff-00-01"}) == (
            "aa-bb-cc-dd-ee-ff-00-01"
        )

    def test_absent(self):
        """A payload without an icd_id yields an empty string."""
        assert extract_icd_id({"state": {}}) == ""

    def test_none(self):
        """A missing payload yields an empty string."""
        assert extract_icd_id(None) == ""

    def test_empty_dict(self):
        """An empty payload yields an empty string."""
        assert extract_icd_id({}) == ""


class TestTheSetterAckWaitIsRecheckedAfterEveryWake:
    """Both disconnects re-check the in-flight count after every wake.

    async_update_devices and the `Forbidden` recovery in _async_invoke_setter
    each wait for setters on the wire before they tear the socket down,
    because python-socketio drops pending ack callbacks on disconnect. The
    event that wakes them is set when the count reaches zero, but the emit
    loop can put another setter on the wire before the waiter resumes. A
    single wait then disconnects under that setter, and its write - which the
    thermostat accepted - fails with "Future not done".

    The hand-over is made deterministic with done callbacks: the first ack's
    own bookkeeping sets the event, and the next callback in line tracks a
    second setter before the waiting coroutine gets control back.
    """

    def _hand_over(self, client: SensiClient) -> tuple[asyncio.Future, asyncio.Future]:
        """Track a setter whose settling puts a second one on the wire."""
        loop = asyncio.get_running_loop()
        first: asyncio.Future = loop.create_future()
        second: asyncio.Future = loop.create_future()
        client._track_setter_ack(first)
        # Registered after _track_setter_ack's own callback, so it runs right
        # behind the one that sets the event and before the waiter resumes.
        first.add_done_callback(lambda _future: client._track_setter_ack(second))
        return first, second

    async def _settle_first_and_check(
        self,
        first: asyncio.Future,
        second: asyncio.Future,
        disconnect: AsyncMock,
        task: asyncio.Task,
    ) -> None:
        """Settle the first ack, then require the disconnect to wait for the second."""
        await asyncio.sleep(0)
        assert disconnect.await_count == 0, "disconnected before the first ack"

        first.set_result(None)
        for _ in range(5):
            await asyncio.sleep(0)
        assert disconnect.await_count == 0, (
            "disconnected under a setter put on the wire as the first ack settled"
        )
        assert not task.done()

        second.set_result(None)
        await asyncio.wait_for(task, 1)
        disconnect.assert_awaited_once()

    async def test_the_refresh_waits_for_a_setter_sent_as_the_last_ack_settled(
        self, client: SensiClient
    ) -> None:
        """The coordinator's reconnect does not drop the second setter's ack."""
        first, second = self._hand_over(client)
        disconnect = AsyncMock()

        with (
            patch.object(client, "_async_disconnect", disconnect),
            patch.object(client, "_connect", AsyncMock()),
        ):
            refresh = asyncio.create_task(client.async_update_devices())
            await self._settle_first_and_check(first, second, disconnect, refresh)

    async def test_a_setter_recovery_waits_for_a_setter_sent_as_the_last_ack_settled(
        self, client: SensiClient
    ) -> None:
        """A refused setter's reconnect does not drop the second setter's ack."""
        first, second = self._hand_over(client)
        disconnect = AsyncMock()
        emit = AsyncMock(
            side_effect=[ActionResponse("Forbidden", None), ActionResponse(None, {})]
        )

        with (
            patch.object(client, "_async_emit_setter", emit),
            patch.object(client, "try_refresh_access_token", AsyncMock()),
            patch.object(client, "_async_disconnect", disconnect),
            patch.object(client, "_connect", AsyncMock()),
        ):
            setter = asyncio.create_task(
                client._async_invoke_setter("set_thing", {"icd_id": ICD_ID})
            )
            await self._settle_first_and_check(first, second, disconnect, setter)

        assert setter.result().error is None
        assert emit.await_count == 2


class TestUpdateCoordinatorListeners:
    """The redraw a re-sent setpoint asks for once it has been applied."""

    async def test_a_client_without_a_config_entry_has_nothing_to_redraw(
        self, client: SensiClient
    ) -> None:
        """No entry, so no coordinator: nothing is called and nothing raises."""
        client._update_coordinator_listeners()

    async def test_an_entry_without_runtime_data_has_nothing_to_redraw(
        self, client: SensiClient
    ) -> None:
        """An entry not set up yet, or already unloaded, carries no coordinator."""
        client._config_entry = MagicMock(spec=[])

        client._update_coordinator_listeners()

    async def test_the_coordinator_listeners_are_updated(
        self, client: SensiClient
    ) -> None:
        """With a coordinator, its listeners are told once."""
        entry = MagicMock()
        client._config_entry = entry

        client._update_coordinator_listeners()

        entry.runtime_data.async_update_listeners.assert_called_once_with()
