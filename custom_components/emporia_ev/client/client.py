"""Async REST client for the Emporia cloud EV-charger API.

Accepts an injected aiohttp session (HA owns its lifecycle) and an EmporiaAuth.
All network methods map HTTP/transport failures to the typed error hierarchy so
the HA coordinator can react precisely (reauth / backoff / mark-unavailable).

Key design notes (from live capture, 2026-07-20):
- ``GET customers/devices`` returns the device list; top-level ``customerGid``
  is the account id used as the HA config-entry unique_id.
- ``GET customers/devices/status`` returns a flat ``evChargers[]`` list — NOT a
  ``devices`` list. Iterate that directly.
- Energy is NOT in the status payload. Use ``GET AppAPI?apiMethod=getDeviceListUsages``
  with ``scale=1MIN&energyUnit=KilowattHours``. The ``instant`` param must be
  passed in by the caller (coordinator) so tests can inject a fixed timestamp.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import logging
from typing import Any

import aiohttp

from .auth import EmporiaAuth
from .errors import AuthError, EmporiaConnectionError, EmporiaError, RateLimitError
from .models import Charger, ChargerStatus, Vehicle

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://api.emporiaenergy.com"

# Bounded retry for TRANSIENT connection blips (flaky DNS/IPv6 to the Emporia
# cloud). A momentary connect failure is retried a couple of times with short
# backoff so it never surfaces as a hard error — e.g. so the first poll after
# setup doesn't trip HA's "Failed setup, will retry" banner. A 401 is retried
# once on fresh tokens, with no backoff. Rate-limit (429) errors are NOT retried
# here; they surface immediately.
_MAX_REQUEST_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 1.0


class _TokenRejectedError(AuthError):
    """The API answered 401 to a token the client had just obtained or cached.

    Distinguishes a rejected token, which fresh tokens can cure, from an
    ``AuthError`` raised while obtaining tokens, which they cannot.
    """


def _parse_retry_after(headers: Any) -> float | None:
    """Extract the Retry-After value (seconds) from response headers, or None."""
    raw = headers.get("Retry-After") if headers else None
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _extract_account_id(payload: dict[str, Any]) -> str | None:
    """Pull customerGid from the customers/devices payload."""
    if "customerGid" in payload:
        return str(payload["customerGid"])
    return None


def _iter_devices(devices: Any) -> Iterator[dict[str, Any]]:
    """Yield every device in a ``devices`` list, including nested sub-devices.

    ``customers/devices`` is a TREE, not a flat list: an EV charger can be
    reported as a child of another device (e.g. under a Vue energy monitor) via
    a nested ``devices[]`` array. Scanning only the top level found no chargers
    for such accounts, producing an empty charger list — and therefore zero
    entities — even though the status endpoint returned live telemetry for that
    same charger (GitHub issue #1).
    """
    if not isinstance(devices, list):
        return
    for device in devices:
        if not isinstance(device, dict):
            continue
        yield device
        yield from _iter_devices(device.get("devices"))


class EmporiaClient:
    """Typed async facade over the Emporia cloud REST API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        auth: EmporiaAuth,
        *,
        base_url: str = BASE_URL,
    ) -> None:
        self._session = session
        self._auth = auth
        self._base_url = base_url.rstrip("/")
        self.account_id: str | None = None
        # Last-seen raw evChargers[] object per charger id. The set-charger PUT
        # must echo back the FULL charger object (deviceGid, loadGid, chargerOn,
        # chargingRate, maxChargingRate, breakerPIN, ...) — Emporia rejects a
        # partial body with HTTP 400 — so we cache what the status endpoint gave
        # us and mutate only chargerOn/chargingRate when sending a command.
        self._raw_chargers: dict[str, dict[str, Any]] = {}

    async def authenticate(self) -> None:
        """Ensure a valid token AND populate account_id.

        Raises:
            AuthError: Credentials/token were rejected.
            EmporiaError: Authentication succeeded but the account id could not
                be resolved from the device payload. This must fail loudly:
                account_id becomes the config-entry unique_id, and a None value
                previously produced a titled-but-broken "Emporia (None)" entry
                with no entities (GitHub issue #1).
        """
        await self._auth.async_get_access_token()
        if self.account_id is None:
            await self.async_get_chargers()
        if self.account_id is None:
            raise EmporiaError(
                "Authenticated, but the Emporia API returned no customerGid; "
                "cannot identify the account"
            )

    def raw_charger(self, charger_id: str) -> dict[str, Any] | None:
        """Return the last raw ``evChargers[]`` object for a charger, if seen.

        Lets the coordinator build a charger identity from status data when the
        device list omits that charger (GitHub issue #1).
        """
        return self._raw_chargers.get(charger_id)

    async def async_get_chargers(self) -> list[Charger]:
        """GET customers/devices → list of Charger objects.

        Also sets ``self.account_id`` from the payload's ``customerGid`` if
        not already set.
        """
        payload = await self._request("GET", "customers/devices")
        if self.account_id is None:
            self.account_id = _extract_account_id(payload)
        # Walk the whole device tree: chargers may be nested as child devices.
        return [
            Charger.from_device(d)
            for d in _iter_devices(payload.get("devices"))
            if d.get("evCharger")
        ]

    async def async_get_charger_status(self) -> dict[str, ChargerStatus]:
        """GET customers/devices/status → ``{str(deviceGid): ChargerStatus}``.

        Iterates the flat ``evChargers[]`` list — NOT ``devices`` and NOT a
        nested ``evCharger`` sub-dict.
        """
        payload = await self._request("GET", "customers/devices/status")
        result: dict[str, ChargerStatus] = {}
        for evc in payload.get("evChargers", []):
            cid = str(evc["deviceGid"])
            # Cache the full raw object so async_set_charger can echo it back.
            self._raw_chargers[cid] = evc
            result[cid] = ChargerStatus.from_evcharger(evc)
        return result

    async def async_get_vehicles(self) -> dict[str, Vehicle]:
        """GET customers/devices/status → ``{str(deviceGid): Vehicle}`` (best-effort).

        Iterates ``evChargers[]``; calls ``Vehicle.from_device`` (which looks for
        a ``vehicle`` sub-dict and returns None if absent). With the real fixture
        (no car connected) this returns ``{}``.

        UNPINNED/PROVISIONAL: The vehicle block shape and which endpoint actually
        carries it (this STATUS payload vs the ``customers/devices`` payload) has
        NOT been confirmed — no capture was made with a car connected.  Re-capture
        with a connected vehicle and reconcile payload source + field names in
        ``Vehicle.from_device`` before relying on vehicle battery data.
        """
        payload = await self._request("GET", "customers/devices/status")
        vehicles: dict[str, Vehicle] = {}
        for evc in payload.get("evChargers", []):
            vehicle = Vehicle.from_device(evc)
            if vehicle is not None:
                vehicles[str(evc["deviceGid"])] = vehicle
        return vehicles

    async def async_get_energy(
        self,
        charger_gids: list[str],
        *,
        instant: str,
    ) -> dict[str, float]:
        """GET AppAPI?apiMethod=getDeviceListUsages → ``{str(deviceGid): kWh}``.

        Args:
            charger_gids: List of deviceGid strings to query.
            instant: ISO-8601 UTC timestamp with ``Z`` suffix, e.g.
                ``"2026-07-20T18:13:32Z"``. The coordinator passes
                ``datetime.utcnow().strftime(...)`` so tests can inject a
                fixed value and avoid a hidden clock dependency.

        Returns:
            Dict mapping str(deviceGid) to float kWh usage for the 1-minute
            bucket ending at ``instant``. Missing or empty channels are skipped.
        """
        gids_joined = ",".join(charger_gids)
        path = (
            f"AppAPI"
            f"?apiMethod=getDeviceListUsages"
            f"&deviceGids={gids_joined}"
            f"&instant={instant}"
            f"&scale=1MIN"
            f"&energyUnit=KilowattHours"
        )
        payload = await self._request("GET", path)
        result: dict[str, float] = {}
        devices = payload.get("deviceListUsages", {}).get("devices", [])
        for device in devices:
            gid = str(device.get("deviceGid", ""))
            if not gid:
                continue
            channel_usages = device.get("channelUsages", [])
            if not channel_usages:
                continue
            # Prefer "Main" channel or channelNum "1,2,3"; fall back to first.
            chosen = channel_usages[0]
            for ch in channel_usages:
                if ch.get("name") == "Main" or ch.get("channelNum") == "1,2,3":
                    chosen = ch
                    break
            usage = chosen.get("usage")
            if usage is not None:
                result[gid] = float(usage)
        return result

    async def async_set_charger(
        self, charger_id: str, *, enabled: bool, charge_rate_amps: int
    ) -> None:
        """PUT devices/evcharger — enable/disable the charger and set charge rate.

        Emporia requires the FULL charger object on this PUT (it returns HTTP 400
        for a partial body). We echo back the last raw ``evChargers[]`` object
        seen from the status endpoint, mutating only ``chargerOn`` and
        ``chargingRate`` — mirroring PyEmVue's ``charger.as_dictionary()``
        round-trip (deviceGid, loadGid, chargerOn, chargingRate, maxChargingRate,
        breakerPIN). If no raw object is cached yet (no status poll has run), fall
        back to the minimal identifying fields.
        """
        raw = self._raw_chargers.get(charger_id)
        if raw is not None:
            body: dict[str, Any] = {
                "deviceGid": raw.get("deviceGid", int(charger_id)),
                "loadGid": raw.get("loadGid"),
                "chargerOn": enabled,
                "chargingRate": charge_rate_amps,
                "maxChargingRate": raw.get("maxChargingRate"),
            }
            if raw.get("breakerPIN"):
                body["breakerPIN"] = raw["breakerPIN"]
        else:
            body = {
                "deviceGid": int(charger_id),
                "chargerOn": enabled,
                "chargingRate": charge_rate_amps,
            }
        await self._request("PUT", "devices/evcharger", json=body)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Authenticated request that recovers from a rejected token and connection blips.

        A 401 means the API rejected a token the local clock still trusted. The
        cached tokens are dropped and the request is repeated once on fresh
        ones, so only a 401 that survives re-authentication reaches the caller
        as ``AuthError``. Left to propagate, a single 401 makes the coordinator
        start a reauth flow and stop polling until the user responds (GitHub
        issue #5). An ``AuthError`` raised while obtaining tokens is not
        retried: the stored credentials were refused, and sending them again
        changes nothing.

        ``EmporiaConnectionError`` (flaky DNS/IPv6 to the cloud) is retried up
        to ``_MAX_REQUEST_ATTEMPTS`` with linear backoff, so a momentary connect
        failure never surfaces as a hard error (e.g. so the first poll after
        setup doesn't trip HA's "Failed setup, will retry" banner or leave an
        ``unavailable`` entry in the log). ``RateLimitError`` propagates
        immediately without retry.
        """
        reauthenticated = False
        failed_attempts = 0
        while True:
            try:
                return await self._request_once(method, path, json=json)
            except _TokenRejectedError:
                if reauthenticated:
                    raise
                reauthenticated = True
                _LOGGER.debug(
                    "Emporia API returned 401 for %s %s; fetching new tokens and retrying once",
                    method,
                    path.partition("?")[0],
                )
                self._auth.invalidate()
            except EmporiaConnectionError:
                failed_attempts += 1
                if failed_attempts == _MAX_REQUEST_ATTEMPTS:
                    raise
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS * failed_attempts)

    async def _request_once(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute one authenticated request and return the parsed JSON body.

        Error mapping:
        - HTTP 401 → _TokenRejectedError (an AuthError)
        - HTTP 429 → RateLimitError (retry_after from Retry-After header)
        - Other bad status → EmporiaConnectionError (via raise_for_status)
        - ClientResponseError / ClientConnectionError → EmporiaConnectionError
        - ClientError / TimeoutError → EmporiaConnectionError
        - Genuinely empty body (204, or zero bytes read) → {}
        """
        await self._auth.async_get_access_token()
        headers = self._auth.auth_headers()
        url = f"{self._base_url}/{path}"
        try:
            async with self._session.request(method, url, headers=headers, json=json) as resp:
                if resp.status == 401:
                    raise _TokenRejectedError("Emporia API returned 401 Unauthorized")
                if resp.status == 429:
                    raise RateLimitError(
                        "Emporia API returned 429 Too Many Requests",
                        retry_after=_parse_retry_after(resp.headers),
                    )
                resp.raise_for_status()
                if resp.status == 204:
                    return {}
                # Decide "empty" from the BODY, never from Content-Length.
                # A chunked response (Transfer-Encoding: chunked) carries no
                # Content-Length header at all, so resp.content_length is None
                # even though the body is a full payload. Trusting that header
                # silently discarded real device payloads as {} — leaving
                # account_id None ("Emporia (None)") and zero entities, with no
                # error raised (GitHub issue #1). read() is cached by aiohttp,
                # so the subsequent json() call does not re-read the stream.
                if not await resp.read():
                    return {}
                # content_type=None: don't reject on an unexpected/absent
                # Content-Type header (some Emporia endpoints mislabel JSON).
                return await resp.json(content_type=None)  # type: ignore[no-any-return]
        except (AuthError, RateLimitError):
            raise
        except (aiohttp.ClientResponseError, aiohttp.ClientConnectionError) as err:
            raise EmporiaConnectionError(f"{method} {path} failed: {err}") from err
        except (TimeoutError, aiohttp.ClientError) as err:
            raise EmporiaConnectionError(f"{method} {path} transport error: {err}") from err
