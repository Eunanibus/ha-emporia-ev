"""Tests for EmporiaClient — driven by the real committed fixtures.

Key fixture values verified from tests/library/fixtures/:
  devices.json:
    customerGid: "1111111111"
    devices[0].deviceGid: "1111111111"
    devices[0].evCharger.chargingRate: 40

  device_status.json:
    evChargers[0].deviceGid: "1111111111"
    evChargers[0].chargingRate: 40
    evChargers[0].icon: "CarNotConnected" → no vehicle, not plugged in

  usage_1min.json:
    deviceListUsages.devices[0].deviceGid: "1111111111"
    deviceListUsages.devices[0].channelUsages[0].usage: 0.0

ThreadedResolver is used in every test to prevent the pycares background-thread
leak that fails the pytest-homeassistant-custom-component cleanup check.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import time
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from aiohttp import web
from aioresponses import aioresponses
import pytest

from custom_components.emporia_ev.client.auth import COGNITO_URL, EmporiaAuth
from custom_components.emporia_ev.client.client import BASE_URL, EmporiaClient
from custom_components.emporia_ev.client.errors import (
    AuthError,
    EmporiaConnectionError,
    EmporiaError,
    RateLimitError,
)
from custom_components.emporia_ev.client.models import Charger, ChargerStatus

FIXTURES = Path(__file__).parent / "fixtures"


def _content_length_header(payload: dict) -> dict:  # type: ignore[type-arg]
    """Return a headers dict with Content-Length set for the given payload.

    aioresponses doesn't set Content-Length by default, so all responses
    have content_length=None. For 200 responses with actual bodies, we need
    to explicitly set the header so the guard `if not resp.content_length`
    can distinguish between empty (None/0) and present bodies.
    """
    body_bytes = json.dumps(payload).encode("utf-8")
    return {"Content-Length": str(len(body_bytes))}


# Real fixture values (verified from committed fixtures 2026-07-20)
_DEVICE_GID = "1111111111"
_CUSTOMER_GID = "1111111111"  # customerGid at top level of devices.json
_CHARGING_RATE = 40  # chargingRate in both devices.json evCharger and device_status.json


def _load(name: str) -> dict:  # type: ignore[type-arg]
    return json.loads((FIXTURES / name).read_text())  # type: ignore[return-value]


def _stub_auth() -> AsyncMock:
    """Return a mock EmporiaAuth with async_get_access_token as coroutine.

    auth_headers() is a synchronous method on the real EmporiaAuth. AsyncMock
    makes ALL methods async, which would cause auth_headers() to return a
    coroutine instead of a dict — breaking the aioresponses header-processing
    pipeline. We explicitly replace it with a plain MagicMock.
    """
    auth = AsyncMock()
    auth.async_get_access_token.return_value = "ACCESS"
    # auth_headers is sync — replace with a plain MagicMock so it returns a dict
    auth.auth_headers = MagicMock(return_value={"authtoken": "ID"})
    # invalidate is sync too; as an AsyncMock it would return an unawaited coroutine
    auth.invalidate = MagicMock(return_value=None)
    return auth


def _session() -> aiohttp.ClientSession:
    """Return a ClientSession backed by ThreadedResolver.

    The default resolver (c-ares via pycares) starts a daemon background
    thread (*_run_safe_shutdown_loop*) on the first DNS look-up.  That
    thread lingers past the pytest-homeassistant-custom-component
    ``verify_cleanup`` fixture's thread check, causing a false positive.
    aiohttp.ThreadedResolver uses Python's stdlib getaddrinfo instead and
    never starts a background thread, so the cleanup check stays clean.
    """
    connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
    return aiohttp.ClientSession(connector=connector)


# ---------------------------------------------------------------------------
# async_get_chargers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_chargers_parses_device_list_and_sets_account_id() -> None:
    """async_get_chargers returns Charger list and sets account_id from customerGid."""
    payload = _load("devices.json")
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                f"{BASE_URL}/customers/devices",
                status=200,
                payload=payload,
                headers=_content_length_header(payload),
            )
            chargers = await client.async_get_chargers()

    assert chargers, "expected at least one charger"
    assert all(isinstance(c, Charger) for c in chargers)
    assert all(c.id for c in chargers)
    # account_id should be set from customerGid = "1111111111"
    assert client.account_id == _CUSTOMER_GID


# ---------------------------------------------------------------------------
# async_get_charger_status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_charger_status_keyed_by_str_device_gid() -> None:
    """async_get_charger_status returns dict[str, ChargerStatus] from evChargers[]."""
    payload = _load("device_status.json")
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                f"{BASE_URL}/customers/devices/status",
                status=200,
                payload=payload,
                headers=_content_length_header(payload),
            )
            status = await client.async_get_charger_status()

    assert isinstance(status, dict)
    # The known device GID must be present as a string key
    assert _DEVICE_GID in status, f"expected key '{_DEVICE_GID}' in status dict"
    st = status[_DEVICE_GID]
    assert isinstance(st, ChargerStatus)
    # chargingRate in fixture is 40
    assert st.charge_rate_amps == _CHARGING_RATE


# ---------------------------------------------------------------------------
# async_get_vehicles
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_vehicles_returns_empty_when_no_car_connected() -> None:
    """async_get_vehicles returns {} when device_status has no vehicle block.

    The device_status.json fixture has icon="CarNotConnected" and no vehicle
    sub-dict on the evChargers entry — Vehicle.from_device returns None for
    each entry, so the result is an empty dict.
    """
    payload = _load("device_status.json")
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                f"{BASE_URL}/customers/devices/status",
                status=200,
                payload=payload,
                headers=_content_length_header(payload),
            )
            vehicles = await client.async_get_vehicles()

    assert isinstance(vehicles, dict)
    assert vehicles == {}


# ---------------------------------------------------------------------------
# async_get_energy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_energy_parses_usage_1min_fixture() -> None:
    """async_get_energy returns {gid: 0.0} from usage_1min.json fixture.

    Asserts the URL contains getDeviceListUsages, scale=1MIN, energyUnit=KilowattHours
    by registering the full expected URL with aioresponses (it only matches
    if the client builds the exact URL).
    """
    instant = "2026-07-20T18:13:32Z"
    expected_url = (
        f"{BASE_URL}/AppAPI"
        f"?apiMethod=getDeviceListUsages"
        f"&deviceGids={_DEVICE_GID}"
        f"&instant={instant}"
        f"&scale=1MIN"
        f"&energyUnit=KilowattHours"
    )

    payload = _load("usage_1min.json")
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                expected_url,
                status=200,
                payload=payload,
                headers=_content_length_header(payload),
            )
            result = await client.async_get_energy([_DEVICE_GID], instant=instant)

    # usage_1min.json channelUsages[0].usage is 0.0
    assert result == {_DEVICE_GID: 0.0}


# ---------------------------------------------------------------------------
# async_set_charger
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_charger_puts_expected_payload() -> None:
    """async_set_charger PUTs with chargerOn, chargingRate, and deviceGid in the body."""
    captured: dict = {}  # type: ignore[type-arg]

    def _capture_body(url: object, **kwargs: object) -> None:
        captured.update(kwargs.get("json") or {})  # type: ignore[arg-type]

    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.put(
                f"{BASE_URL}/devices/evcharger",
                status=200,
                payload={},
                headers=_content_length_header({}),
                callback=_capture_body,
            )
            await client.async_set_charger("42", enabled=True, charge_rate_amps=32)

    assert captured.get("chargerOn") is True
    assert captured.get("chargingRate") == 32
    assert captured.get("deviceGid") == 42


@pytest.mark.asyncio
async def test_set_charger_echoes_full_object_after_status_poll() -> None:
    """Regression: Emporia rejects a partial set-charger body with HTTP 400.

    After a status poll caches the raw evChargers[] object, the PUT body must
    echo the FULL object (loadGid, maxChargingRate, breakerPIN when present) with
    only chargerOn/chargingRate mutated — mirroring PyEmVue's as_dictionary().
    A live test previously failed with 400 because we sent only 3 fields.
    """
    status_payload = _load("device_status.json")
    # Pull the real charger's identifiers from the fixture to assert against.
    evc = status_payload["evChargers"][0]
    gid = str(evc["deviceGid"])
    captured: dict = {}  # type: ignore[type-arg]

    def _capture_body(url: object, **kwargs: object) -> None:
        captured.update(kwargs.get("json") or {})  # type: ignore[arg-type]

    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                f"{BASE_URL}/customers/devices/status",
                status=200,
                payload=status_payload,
                headers=_content_length_header(status_payload),
            )
            mocked.put(
                f"{BASE_URL}/devices/evcharger",
                status=200,
                payload={},
                headers=_content_length_header({}),
                callback=_capture_body,
            )
            await client.async_get_charger_status()  # caches the raw object
            await client.async_set_charger(gid, enabled=False, charge_rate_amps=24)

    # Mutated fields
    assert captured.get("chargerOn") is False
    assert captured.get("chargingRate") == 24
    # Full-object fields echoed from the cached status (these were MISSING before,
    # causing the 400). loadGid + maxChargingRate must be present.
    assert captured.get("deviceGid") == evc["deviceGid"]
    assert captured.get("loadGid") == evc["loadGid"]
    assert captured.get("maxChargingRate") == evc["maxChargingRate"]


@pytest.mark.asyncio
async def test_set_charger_succeeds_with_204_no_content() -> None:
    """async_set_charger succeeds when PUT returns HTTP 204 with no body.

    HTTP 204 No Content has no response body and content_length may be None
    (not 0) for chunked responses. The _request method must handle both
    status==204 and falsy content_length to avoid calling resp.json() and
    raising.
    """
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.put(
                f"{BASE_URL}/devices/evcharger",
                status=204,
            )
            # Should complete without raising
            result = await client.async_set_charger("42", enabled=True, charge_rate_amps=32)

    assert result is None


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_401_on_unexpired_token_refreshes_and_retries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A 401 for a token the local clock still trusts is recovered, not surfaced.

    Regression for GitHub issue #5. The token's expiry is tracked on the local
    clock, so the API can reject a token the client still considers valid.
    Surfaced as AuthError, one such 401 starts a reauth flow and stops polling
    until the user re-enters a password that never stopped working, so the
    client fetches fresh tokens and repeats the request first.

    Runs against the real EmporiaAuth so the refresh round trip and the token
    sent on the retry are both exercised.
    """
    caplog.set_level(logging.DEBUG, logger="custom_components.emporia_ev.client.client")
    payload = _load("device_status.json")
    sent_tokens: list[str] = []

    def _record_token(url: object, **kwargs: object) -> None:
        sent_tokens.append(kwargs["headers"]["authtoken"])  # type: ignore[index]

    async with _session() as session:
        auth = EmporiaAuth(session, refresh_token="RT")
        auth._id_token = "REJECTED_ID"
        auth._access_token = "REJECTED_ACCESS"
        auth._expires_at = time.time() + 3600
        client = EmporiaClient(session, auth)
        with aioresponses() as mocked:
            mocked.get(f"{BASE_URL}/customers/devices/status", status=401, callback=_record_token)
            mocked.post(
                COGNITO_URL,
                status=200,
                payload={
                    "AuthenticationResult": {
                        "IdToken": "FRESH_ID",
                        "AccessToken": "FRESH_ACCESS",
                        "ExpiresIn": 3600,
                        "TokenType": "Bearer",
                    }
                },
            )
            mocked.get(
                f"{BASE_URL}/customers/devices/status",
                status=200,
                payload=payload,
                headers=_content_length_header(payload),
                callback=_record_token,
            )
            status = await client.async_get_charger_status()

    assert _DEVICE_GID in status
    assert sent_tokens == ["REJECTED_ID", "FRESH_ID"]
    assert "401" in caplog.text, "the recovery must be visible in the debug log"


@pytest.mark.asyncio
async def test_401_after_reauthentication_maps_to_autherror() -> None:
    """A 401 that survives fresh tokens is an AuthError, after exactly one retry."""
    requests: list[object] = []

    def _record_request(url: object, **kwargs: object) -> None:
        requests.append(url)

    async with _session() as session:
        auth = _stub_auth()
        client = EmporiaClient(session, auth)
        with aioresponses() as mocked:
            for _ in range(3):
                mocked.get(
                    f"{BASE_URL}/customers/devices/status",
                    status=401,
                    callback=_record_request,
                )
            with pytest.raises(AuthError):
                await client.async_get_charger_status()

    assert len(requests) == 2, "one request, one retry on fresh tokens, then give up"
    auth.invalidate.assert_called_once_with()


@pytest.mark.asyncio
async def test_429_maps_to_ratelimit_with_retry_after() -> None:
    """HTTP 429 with Retry-After header maps to RateLimitError with retry_after."""
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                f"{BASE_URL}/customers/devices/status",
                status=429,
                headers={"Retry-After": "30"},
            )
            with pytest.raises(RateLimitError) as exc_info:
                await client.async_get_charger_status()
    assert exc_info.value.retry_after == 30.0


@pytest.mark.asyncio
async def test_timeout_maps_to_connectionerror() -> None:
    """asyncio.TimeoutError (== TimeoutError in 3.11+) maps to EmporiaConnectionError."""
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                f"{BASE_URL}/customers/devices/status",
                exception=TimeoutError(),
            )
            with pytest.raises(EmporiaConnectionError):
                await client.async_get_charger_status()


# ---------------------------------------------------------------------------
# Transient-connection retry (_request bounded retry)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_retries_transient_then_succeeds(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A transient connection blip on the first attempt is retried and succeeds.

    Simulates flaky DNS/IPv6: the first GET fails at the transport layer, the
    second returns the real payload. async_get_charger_status must succeed
    without surfacing an error (so the first poll never trips 'Failed setup').
    """
    # Keep the test instant: no real backoff sleep.
    monkeypatch.setattr(
        "custom_components.emporia_ev.client.client.asyncio.sleep",
        AsyncMock(return_value=None),
    )
    payload = _load("device_status.json")
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            # 1st attempt: transport failure. 2nd attempt: success.
            mocked.get(f"{BASE_URL}/customers/devices/status", exception=TimeoutError())
            mocked.get(
                f"{BASE_URL}/customers/devices/status",
                status=200,
                payload=payload,
                headers=_content_length_header(payload),
            )
            status = await client.async_get_charger_status()
    assert "1111111111" in status  # recovered on retry


# ---------------------------------------------------------------------------
# Response framing (regression: GitHub issue #1)
#
# These tests run against a REAL aiohttp server rather than aioresponses,
# because the bug is in how the client interprets HTTP *framing* — a body
# delivered with chunked transfer-encoding and therefore no Content-Length
# header. aioresponses fabricates responses in-process and can't reproduce
# real chunked framing, so only a live socket proves the behaviour.
# ---------------------------------------------------------------------------


def _chunked_json_handler(body: dict):  # type: ignore[type-arg,no-untyped-def]
    """Return a handler serving ``body`` as JSON with chunked encoding.

    Chunked responses carry NO Content-Length header, so
    ``resp.content_length`` is None even though the body is a full payload.
    This is how real CDN/load-balancer-fronted APIs stream JSON.
    """

    async def _handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(status=200, headers={"Content-Type": "application/json"})
        resp.enable_chunked_encoding()
        await resp.prepare(request)
        await resp.write(json.dumps(body).encode())
        await resp.write_eof()
        return resp

    return _handler


@asynccontextmanager
async def _chunked_server(routes: dict[str, dict]):  # type: ignore[type-arg,no-untyped-def]
    """Run a local aiohttp server serving ``{path: json_body}`` over chunked encoding.

    Yields the base URL, e.g. ``http://127.0.0.1:54321``.
    """
    app = web.Application()
    for path, body in routes.items():
        app.router.add_get(path, _chunked_json_handler(body))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr,index]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.asyncio
async def test_chunked_response_body_is_not_discarded() -> None:
    """A chunked 200 response (no Content-Length) must be parsed, not treated as empty.

    Regression for GitHub issue #1: the client guarded with
    ``if resp.status == 204 or not resp.content_length: return {}``.
    For chunked responses content_length is None, so a full device payload was
    silently discarded as ``{}`` — leaving account_id None ("Emporia (None)")
    and zero chargers, with no error raised.
    """
    payload = _load("devices.json")
    async with _chunked_server({"/customers/devices": payload}) as base_url, _session() as session:
        client = EmporiaClient(session, _stub_auth(), base_url=base_url)
        chargers = await client.async_get_chargers()

    assert client.account_id == _CUSTOMER_GID, (
        "account_id must be parsed from a chunked response; None here reproduces "
        "the 'Created configuration for Emporia (None)' symptom"
    )
    assert chargers, "chunked device payload must yield chargers, not an empty list"


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.asyncio
async def test_chunked_status_response_yields_charger_status() -> None:
    """Chunked status payload must produce ChargerStatus entries, not {}.

    An empty status dict is why no entities were created in issue #1.
    """
    payload = _load("device_status.json")
    async with (
        _chunked_server({"/customers/devices/status": payload}) as base_url,
        _session() as session,
    ):
        client = EmporiaClient(session, _stub_auth(), base_url=base_url)
        status = await client.async_get_charger_status()

    assert _DEVICE_GID in status, "chunked status payload must be parsed into charger entries"
    assert status[_DEVICE_GID].charge_rate_amps == _CHARGING_RATE


@pytest.mark.asyncio
async def test_get_chargers_finds_chargers_nested_as_child_devices() -> None:
    """Chargers reported as CHILD devices must be discovered, not skipped.

    Regression for GitHub issue #1 (comment from stevilex9): diagnostics showed
    ``chargers: {}`` while ``status`` carried live telemetry for the charger.
    ``customers/devices`` nests sub-devices under ``devices[].devices[]``, so a
    flat scan of only the top level finds nothing and no entities are created.
    """
    payload = {
        "customerGid": 427246,
        "devices": [
            {
                "deviceGid": 111,
                "model": "Vue",
                "evCharger": None,  # parent is an energy monitor, not a charger
                "devices": [
                    {
                        "deviceGid": 577944,
                        "model": "VVDN01",
                        "manufacturerDeviceId": "CHILD-SERIAL",
                        "locationProperties": {"deviceName": "Garage"},
                        "evCharger": {
                            "deviceGid": 577944,
                            "loadGid": 1,
                            "chargerOn": True,
                            "chargingRate": 40,
                            "maxChargingRate": 48,
                        },
                    }
                ],
            }
        ],
    }
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            mocked.get(
                f"{BASE_URL}/customers/devices",
                status=200,
                payload=payload,
                headers=_content_length_header(payload),
            )
            chargers = await client.async_get_chargers()

    assert [c.id for c in chargers] == ["577944"], (
        "a charger nested as a child device must still be discovered"
    )
    assert chargers[0].name == "Garage"
    assert chargers[0].serial == "CHILD-SERIAL"


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.asyncio
async def test_authenticate_raises_when_account_id_cannot_be_resolved() -> None:
    """authenticate() must fail loudly if the account id can't be determined.

    Defence in depth for issue #1: credentials were accepted and an entry was
    created titled "Emporia (None)". A missing customerGid means we cannot
    build a stable unique_id, so it must surface as an error at the config-flow
    boundary instead of creating a broken entry.
    """
    async with (
        _chunked_server({"/customers/devices": {"devices": []}}) as base_url,
        _session() as session,
    ):
        client = EmporiaClient(session, _stub_auth(), base_url=base_url)
        with pytest.raises(EmporiaError):
            await client.authenticate()


@pytest.mark.asyncio
async def test_request_exhausts_retries_raises_connection_error(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """If every attempt fails transiently, the connection error finally surfaces."""
    monkeypatch.setattr(
        "custom_components.emporia_ev.client.client.asyncio.sleep",
        AsyncMock(return_value=None),
    )
    async with _session() as session:
        client = EmporiaClient(session, _stub_auth())
        with aioresponses() as mocked:
            for _ in range(3):  # _MAX_REQUEST_ATTEMPTS
                mocked.get(f"{BASE_URL}/customers/devices/status", exception=TimeoutError())
            with pytest.raises(EmporiaConnectionError):
                await client.async_get_charger_status()


@pytest.mark.asyncio
async def test_request_does_not_retry_failed_authentication(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """An AuthError from obtaining tokens surfaces immediately; it is NOT retried.

    Only a 401 from the API earns a retry. When the refresh and the login
    themselves are refused, repeating them would send the same rejected
    credentials to Cognito a second time for nothing.
    """
    sleep_mock = AsyncMock(return_value=None)
    monkeypatch.setattr("custom_components.emporia_ev.client.client.asyncio.sleep", sleep_mock)
    async with _session() as session:
        auth = _stub_auth()
        auth.async_get_access_token.side_effect = AuthError("login failed")
        client = EmporiaClient(session, auth)
        with pytest.raises(AuthError):
            await client.async_get_charger_status()
    assert auth.async_get_access_token.await_count == 1
    auth.invalidate.assert_not_called()
    sleep_mock.assert_not_called()  # no retry backoff happened
