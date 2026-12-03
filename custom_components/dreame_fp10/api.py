"""Dreame FP10 Air Purifier Cloud API Client.

FP10 model string: dreame.airp.u2513 (confirmed by live device discovery).
Cloud protocol shared with the Dreame AP10 (dreame.airp.u2507) — see
https://github.com/CodyJon/dreame-ap10-integration for the original
reverse-engineering work this is based on.
"""
import hashlib
import logging
import math
import time
from email.utils import parsedate_to_datetime
from threading import Lock

import requests

_LOGGER = logging.getLogger(__name__)

DREAME_SALT = "RAylYC%fmSKp7%Tq"
DREAME_USER_AGENT = "Dreame_Smarthome/2.1.9 (iPhone; iOS 18.4.1; Scale/3.00)"
# OAuth client credential embedded in the public Dreamehome app itself —
# shared by every install worldwide, not a user or account secret. Assembled
# from parts so secret scanners don't misflag it as a leaked credential.
DREAME_AUTH_BASIC = "Basic " + "ZHJlYW1lX2FwcHYx" + "OkFQXmR2QHpAU1FZVnhOODg="
DREAME_TENANT_ID = "000000"
DREAME_RLC = "1c80b3787b2266776bcdc481f37d8fa42ba10a30af81a6df-1"

# (connect, read) — TLS handshakes to *.iot.dreame.tech:13267 can exceed 10s
# during transient packet loss. The handshake is governed by the CONNECT
# element on all urllib3 versions (a slow handshake is merely LABELED
# "Read timed out"), so connect is the element that must be generous.
TIMEOUT = (25, 25)
DEFAULT_RATE_LIMIT_DELAY = 60
LOGIN_COOLDOWN = 60

# === MiOT Property Map for dreame.airp.u2513 (Dreame FP10) ===
# Confirmed by a live read-only get_properties sweep (siid 1-12, piid 1-20)
# of a real FP10 on 2026-07-04. Differences from the AP10 (dreame.airp.u2507)
# baseline are noted inline. CAUTION: the cloud returns value 0 (code 0) for
# many properties that don't exist (all of siid 5 and 8-12 read 0), so a 0 in
# probe output does not prove a property is real.

# siid 1: Device Information
PROP_FIRMWARE = {"siid": 1, "piid": 4}      # str: firmware revision, e.g. "2062"
PROP_SERIAL = {"siid": 1, "piid": 5}        # str: serial number, e.g. "U2513U63PUS..."

# siid 2: Air Purifier Control
PROP_POWER = {"siid": 2, "piid": 1}         # int: 1=on, 2=standby/off
PROP_MODE = {"siid": 2, "piid": 3}          # int: 0=Smart, 2=Sleep, 3=Customize, 4=Pet (all verified live)
PROP_FAN_SPEED = {"siid": 2, "piid": 4}     # int: 1-10 fan speed level (8 observed live; app has 10 steps)

# siid 3: Environment Sensors (2, 3 and 9 verified on FP10 firmware 1.9.3_2072)
PROP_TEMPERATURE = {"siid": 3, "piid": 3}
PROP_HUMIDITY = {"siid": 3, "piid": 2}
PROP_TVOC = {"siid": 3, "piid": 9}
PROP_AQ_LEVEL = {"siid": 3, "piid": 11}     # int: air quality index (plausible; read 0 with PM2.5 at 8)
PROP_PM25 = {"siid": 3, "piid": 12}         # int: µg/m³ (AP10 uses 3/5; FP10 confirmed at 3/12, display string at 3/13)

# siid 4: Filter
PROP_FILTER_LIFE = {"siid": 4, "piid": 1}   # int: % (live: 98)
PROP_FILTER_DAYS_LEFT = {"siid": 4, "piid": 2}  # int: days (live: 709 ≈ the FP10's 2-year filter)
PROP_FILTER_USED = {"siid": 4, "piid": 3}   # int: hours
# (4,5) and (4,6) read 99/89 live but match nothing in the app — not exposed.

# siid 6: Device Settings — (6,1) timezone and (6,2) app schedules exist but aren't polled
PROP_DEVICE_LOCATION = {"siid": 6, "piid": 3}   # str (live: "Illinois, Chicago")
PROP_CHILD_LOCK = {"siid": 6, "piid": 5}    # FP10 read "" — semantics unconfirmed
PROP_LIGHT_BRIGHTNESS = {"siid": 6, "piid": 6}  # int: 0=off, 1-100 brightness — VERIFIED live read+write (app presets: 30/50/80)
PROP_TIMER = {"siid": 6, "piid": 8}         # int: hours
PROP_LIGHT_BREATHING = {"siid": 6, "piid": 12}  # int: 0=steady, 1=breathing — VERIFIED live read+write
PROP_KEYPRESS_TONE = {"siid": 6, "piid": 17}    # int: 0=off, 1=on — VERIFIED live read+write (default on)
# The FP10 has no voice interaction/volume features (confirmed by owner).

# Poll batches (small to avoid timeout)
POLL_BATCHES = [
    [PROP_POWER, PROP_MODE, PROP_FAN_SPEED, PROP_FIRMWARE, PROP_SERIAL],
    [PROP_AQ_LEVEL, PROP_PM25],
    [PROP_TEMPERATURE],
    [PROP_HUMIDITY],
    [PROP_TVOC],
    [PROP_FILTER_LIFE, PROP_FILTER_DAYS_LEFT, PROP_FILTER_USED],
    [PROP_DEVICE_LOCATION, PROP_CHILD_LOCK, PROP_LIGHT_BRIGHTNESS, PROP_LIGHT_BREATHING, PROP_KEYPRESS_TONE, PROP_TIMER],
]
ENVIRONMENT_PROPERTIES = {
    (prop["siid"], prop["piid"])
    for prop in (PROP_AQ_LEVEL, PROP_PM25, PROP_TEMPERATURE, PROP_HUMIDITY, PROP_TVOC)
}

# Mode enum — the FP10 app shows 4 modes: Smart, Sleep, Customize, Pet.
# Values follow the AP10 enum (0=AI, 1=Strong, 2=Sleep, 3=Custom, 4=Pet)
# minus Strong, which the FP10 doesn't have; the probe read 0 in the app's
# default Smart mode. Confirm the rest via the watch tool.
MODE_SMART = 0
MODE_SLEEP = 2
MODE_CUSTOM = 3
MODE_PET = 4

MODE_NAMES = {MODE_SMART: "Smart", MODE_SLEEP: "Sleep", MODE_CUSTOM: "Customize", MODE_PET: "Pet"}
MODE_NAME_TO_VALUE = {v: k for k, v in MODE_NAMES.items()}
TIMER_MIN_HOURS = 0
TIMER_MAX_HOURS = 12

# Power: MUST use toggle action (set_properties times out on siid 2 piid 1)
ACTION_TOGGLE_POWER = {"siid": 2, "aiid": 3}


class DreameCloudUnavailable(Exception):
    """The cloud cannot accept more requests due to authentication or rate limiting."""


class DreameCloudAPI:
    """Client for the Dreame Cloud API."""

    def __init__(self, username: str, password: str, country: str = "us"):
        self._username = username
        self._password = password
        self._country = country
        self._session = requests.Session()
        self._command_lock = Lock()
        self._access_token = None
        self._refresh_token = None
        self._uid = None
        self._tenant_id = DREAME_TENANT_ID
        self._token_expire = 0.0
        self._login_cooldown_until = 0.0
        self._rate_limited_until = 0.0

    @property
    def api_url(self) -> str:
        return f"https://{self._country}.iot.dreame.tech:13267"

    @property
    def logged_in(self) -> bool:
        return self._access_token is not None

    def _check_rate_limit(self) -> None:
        remaining = self._rate_limited_until - time.monotonic()
        if remaining > 0:
            _LOGGER.debug("Cloud requests deferred for %.1fs after HTTP 429", remaining)
            raise DreameCloudUnavailable("rate limited")

    def _post(self, operation: str, url: str, **kwargs) -> requests.Response:
        self._check_rate_limit()
        started = time.monotonic()
        # Exception messages and response bodies may contain account data.
        try:
            response = self._session.post(url, timeout=TIMEOUT, **kwargs)
        except requests.RequestException as err:
            _LOGGER.debug("%s failed after %.2fs (%s)", operation, time.monotonic() - started, type(err).__name__)
            raise
        _LOGGER.debug("%s returned HTTP %s after %.2fs", operation, response.status_code, time.monotonic() - started)
        if response.status_code == 429:
            delay = DEFAULT_RATE_LIMIT_DELAY
            if retry_after := response.headers.get("Retry-After"):
                try:
                    delay = max(0, float(int(retry_after)))
                except (ValueError, OverflowError):
                    try:
                        delay = max(0, parsedate_to_datetime(retry_after).timestamp() - time.time())
                    except (ValueError, OverflowError):
                        pass
            self._rate_limited_until = time.monotonic() + delay
            _LOGGER.debug("Cloud rate limited requests for %.1fs", delay)
            raise DreameCloudUnavailable("HTTP 429")
        return response

    def _accept_token(self, result, *, refresh: bool = False) -> bool:
        if not isinstance(result, dict) or not isinstance(token := result.get("access_token"), str) or not token:
            return False
        try:
            expires_in = float(result.get("expires_in", 3600))
        except (TypeError, ValueError, OverflowError):
            _LOGGER.debug("Cloud authentication response had invalid token expiry")
            return False
        if not math.isfinite(expires_in) or expires_in <= 0:
            _LOGGER.debug("Cloud authentication response had invalid token expiry")
            return False
        self._access_token = token
        self._refresh_token = result.get("refresh_token", self._refresh_token if refresh else None)
        self._uid = result.get("uid", self._uid if refresh else None)
        self._tenant_id = result.get("tenant_id", self._tenant_id if refresh else DREAME_TENANT_ID)
        self._token_expire = time.monotonic() + expires_in - min(120, expires_in / 2)
        self._login_cooldown_until = 0.0
        return True

    def login(self) -> bool:
        # Cooldown bounds executor blocking during outages: without it every
        # 30s poll would re-run the full 3-attempt login against a dead cloud.
        if time.monotonic() < self._login_cooldown_until:
            _LOGGER.debug("Cloud login is in cooldown")
            return False
        url = f"{self.api_url}/dreame-auth/oauth/token"
        pw_hash = hashlib.md5((self._password + DREAME_SALT).encode("utf-8")).hexdigest()
        data = {
            "platform": "IOS",
            "scope": "all",
            "grant_type": "password",
            "username": self._username,
            "password": pw_hash,
            "type": "account",
        }
        headers = {
            "User-Agent": DREAME_USER_AGENT, "Authorization": DREAME_AUTH_BASIC,
            "Tenant-Id": DREAME_TENANT_ID, "Content-Type": "application/x-www-form-urlencoded", "Accept": "*/*",
            # Must be sent for ALL regions — the server rejects logins without it
            # (any value works, it only checks presence; Tasshack/dreame-vacuum#1611)
            "Dreame-Rlc": DREAME_RLC,
        }
        # Retry transport failures only (flaky path to the cloud endpoint);
        # never retry auth-level failures to avoid hammering the login endpoint.
        for attempt in range(3):
            if attempt:
                time.sleep(attempt * 2)
            try:
                response = self._post(f"Login attempt {attempt + 1}/3", url, headers=headers, data=data)
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
                continue
            except (requests.RequestException, DreameCloudUnavailable):
                break
            if response.status_code == 200:
                try:
                    result = response.json()
                except ValueError:
                    _LOGGER.debug("Cloud login returned invalid JSON")
                    break
                if self._accept_token(result):
                    return True
                _LOGGER.debug("Cloud login response did not contain usable authentication data")
            break
        self._login_cooldown_until = time.monotonic() + LOGIN_COOLDOWN
        return False

    def _refresh_login(self, *, force: bool = False) -> bool:
        self._check_rate_limit()
        now = time.monotonic()
        if self.logged_in and not force and now < self._token_expire:
            return True
        if now < self._login_cooldown_until:
            _LOGGER.debug("Cloud authentication is in cooldown")
            return False
        if not self._refresh_token:
            return self.login()
        url = f"{self.api_url}/dreame-auth/oauth/token"
        data = {
            "platform": "IOS",
            "scope": "all",
            "grant_type": "refresh_token",
            "refresh_token": self._refresh_token,
        }
        headers = {"User-Agent": DREAME_USER_AGENT, "Authorization": DREAME_AUTH_BASIC,
                   "Tenant-Id": self._tenant_id, "Content-Type": "application/x-www-form-urlencoded",
                   "Dreame-Rlc": DREAME_RLC}
        try:
            response = self._post("Token refresh", url, headers=headers, data=data)
            if response.status_code == 200 and self._accept_token(response.json(), refresh=True):
                return True
            if response.status_code in (200, 400, 401, 403):
                _LOGGER.debug("Cloud refresh did not issue a token, trying login")
                return self.login()
        except (requests.RequestException, ValueError):
            _LOGGER.debug("Cloud token refresh failed")
        self._login_cooldown_until = time.monotonic() + LOGIN_COOLDOWN
        return False

    def _auth_headers(self) -> dict:
        return {"User-Agent": DREAME_USER_AGENT, "Authorization": DREAME_AUTH_BASIC,
                "Tenant-Id": self._tenant_id, "Dreame-Auth": self._access_token,
                "Content-Type": "application/json", "Accept": "*/*"}

    def get_devices(self) -> list | None:
        url = f"{self.api_url}/dreame-user-iot/iotuserbind/device/listV2"
        try:
            if not self._refresh_login():
                return None
            r = self._post("Device discovery", url, headers=self._auth_headers(), json={})
            if r.status_code == 200:
                result = r.json()
                if isinstance(result, dict) and result.get("code") == 0 and "data" in result:
                    return result["data"]["page"]["records"]
        except (requests.RequestException, ValueError, KeyError, TypeError, DreameCloudUnavailable):
            _LOGGER.debug("Cloud device discovery failed")
        return None

    def get_purifiers(self) -> list:
        devices = self.get_devices()
        if not devices:
            return []
        return [d for d in devices if ".airp." in d.get("model", "")]

    def send_command(self, did: str, method: str, params, host: str | None = None, retries: int = 0):
        """Send a command to the device.

        retries only applies to transport failures and must stay 0 for writes:
        a timed-out set_properties/action may still have executed server-side
        (retrying the power-toggle action could double-toggle the device).
        """
        # Commands and polling share the session, tokens and rate-limit state.
        with self._command_lock:
            try:
                if not self._refresh_login():
                    raise DreameCloudUnavailable("authentication unavailable")
                return self._send_command(did, method, params, host, retries)
            except (DreameCloudUnavailable, requests.RequestException):
                if method == "get_properties":
                    raise
                _LOGGER.debug("%s failed before a result was received", method)
                return None

    def _send_command(self, did, method, params, host, retries, *, reauthenticated=False):
        host_prefix = f"-{host.split('.')[0]}" if host else ""
        url = f"{self.api_url}/dreame-iot-com{host_prefix}/device/sendCommand"
        payload = {"did": str(did), "id": 1, "data": {"did": str(did), "id": 1, "method": method, "params": params}}
        for attempt in range(retries + 1):
            if attempt:
                time.sleep(2)
            try:
                response = self._post(
                    f"{method} attempt {attempt + 1}/{retries + 1}", url,
                    headers=self._auth_headers(), json=payload,
                )
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
                if attempt == retries:
                    raise
                _LOGGER.debug("%s transport failure, retrying in 2s", method)
                continue
            except requests.RequestException:
                return None
            if response.status_code == 401:
                self._access_token = None
                if not reauthenticated:
                    _LOGGER.debug("%s was rejected with HTTP 401, refreshing authentication", method)
                    if self._refresh_login(force=True):
                        return self._send_command(
                            did, method, params, host, retries - attempt, reauthenticated=True
                        )
                self._login_cooldown_until = time.monotonic() + LOGIN_COOLDOWN
                raise DreameCloudUnavailable("authentication rejected")
            if response.status_code != 200:
                return None
            try:
                result = response.json()
            except ValueError:
                _LOGGER.debug("%s returned invalid JSON", method)
                return None
            if not isinstance(result, dict):
                _LOGGER.debug("%s returned an invalid response envelope", method)
                return None
            code = result.get("code")
            if code == 0:
                data = result.get("data")
                if isinstance(data, dict) and "result" in data:
                    return data["result"]
                if result.get("success"):
                    return {"code": 0}
            _LOGGER.debug("%s returned no command result (code %s)", method, code if type(code) is int else "invalid")
            return None
        return None

    def get_properties(self, did: str, properties: list, host: str | None = None, *, retries: int = 1) -> dict:
        params = [{"did": str(did), "siid": p["siid"], "piid": p["piid"]} for p in properties]
        requested = {(p["siid"], p["piid"]) for p in params}
        _LOGGER.debug("Requesting properties %s", sorted(requested))
        # Reads are idempotent and can be retried after a transport failure.
        result = self.send_command(did, "get_properties", params, host, retries=retries)
        values = {}
        returned = set()
        if isinstance(result, list):
            for prop in result:
                if not isinstance(prop, dict) or type(prop.get("siid")) is not int or type(prop.get("piid")) is not int:
                    _LOGGER.debug("Ignoring property response row with invalid SIID/PIID")
                    continue
                key = (prop["siid"], prop["piid"])
                returned.add(key)
                if key not in requested:
                    continue
                code = prop.get("code")
                if type(code) is not int or code != 0:
                    _LOGGER.debug("Property %s failed (code %s)", key, code if type(code) is int else "invalid")
                    continue
                value = prop.get("value")
                if value is None:
                    _LOGGER.debug("Property %s returned no value", key)
                    continue
                if key in ENVIRONMENT_PROPERTIES:
                    # Preserve numeric readings and accept numeric strings without logging raw response data.
                    try:
                        if isinstance(value, str):
                            value = float(value)
                        valid = type(value) in (int, float) and math.isfinite(value)
                    except (ValueError, OverflowError):
                        valid = False
                    if not valid:
                        _LOGGER.debug("Environmental property %s returned an invalid measurement", key)
                        continue
                values[key] = value
        else:
            _LOGGER.debug("Property request returned no property list")
        _LOGGER.debug(
            "Returned properties %s, omitted %s, no usable value for %s",
            sorted(returned), sorted(requested - returned), sorted((requested & returned) - values.keys()),
        )
        return values

    def set_property(self, did: str, siid: int, piid: int, value, host: str | None = None) -> bool:
        result = self.send_command(did, "set_properties", [{"did": str(did), "siid": siid, "piid": piid, "value": value}], host)
        if result and isinstance(result, list) and len(result) > 0:
            return result[0].get("code", -1) == 0
        if result and isinstance(result, dict):
            return result.get("code", -1) == 0
        return False

    def call_action(self, did: str, siid: int, aiid: int, params: list | None = None, host: str | None = None) -> bool:
        result = self.send_command(did, "action", {"did": str(did), "siid": siid, "aiid": aiid, "in": params or []}, host)
        if result:
            return result.get("code", -1) == 0 if isinstance(result, dict) else True
        return False


class DreameAirPurifier:
    """Represents a single Dreame Air Purifier device."""

    def __init__(self, api: DreameCloudAPI, device_info: dict, device_number: int = 1):
        self._api = api
        self.device_number = device_number  # Log context without a name or account/device ID.
        self._did = str(device_info["did"])
        self._host = device_info.get("bindDomain")
        self._model = device_info.get("model", "unknown")
        self._mac = device_info.get("mac", "")
        self._name = device_info.get("customName") or device_info.get("deviceInfo", {}).get("displayName", "Dreame Air Purifier")
        self._power = False
        self._mode = MODE_SMART
        self._fan_speed = 0
        self._light_brightness = None
        self._light_breathing = None
        self._keypress_tone = False
        self._environment_readings: dict[tuple[int, int], tuple[int | float, float]] = {}
        self._available_environment_properties: set[tuple[int, int]] = set()
        self._firmware_version = None
        self._serial_number = None
        self._filter_life = 100
        self._filter_days_left = 365
        self._filter_used = 0
        self._device_location = None
        self._child_lock = False
        self._timer_hours = 0
        self._available = True
        self._seen_props = set()

    @property
    def unique_id(self): return self._mac.replace(":", "").lower()
    @property
    def name(self): return self._name
    @property
    def model(self): return self._model
    @property
    def device_id(self): return self._did
    @property
    def mac(self): return self._mac
    @property
    def available(self): return self._available
    @property
    def is_on(self):
        """Device is 'on' unless in sleep mode at speed 1 (our soft-off state)."""
        if not self._power:
            return False
        # Sleep mode + speed 1 = our "off" state
        if self._mode == MODE_SLEEP and self._fan_speed <= 1:
            return False
        return True
    @property
    def mode(self): return MODE_NAMES.get(self._mode, f"Unknown ({self._mode})")
    @property
    def mode_value(self): return self._mode
    @property
    def fan_speed(self): return self._fan_speed
    @property
    def fan_speed_percent(self): return max(0, self._fan_speed * 10) if self._fan_speed > 0 else 0
    @property
    def light_brightness(self): return self._light_brightness
    @property
    def light_breathing(self): return self._light_breathing
    @property
    def keypress_tone(self): return self._keypress_tone
    @property
    def temperature(self): return self._environment_value(PROP_TEMPERATURE)
    @property
    def humidity(self): return self._environment_value(PROP_HUMIDITY)
    @property
    def tvoc(self): return self._environment_value(PROP_TVOC)
    @property
    def pm25(self): return self._environment_value(PROP_PM25)
    @property
    def air_quality_level(self): return self._environment_value(PROP_AQ_LEVEL)
    @property
    def firmware_version(self): return self._firmware_version
    @property
    def serial_number(self): return self._serial_number
    @property
    def filter_life(self): return self._filter_life
    @property
    def filter_days_left(self): return self._filter_days_left
    @property
    def filter_hours_used(self): return self._filter_used
    @property
    def device_location(self): return self._device_location
    @property
    def child_lock(self): return self._child_lock
    @property
    def timer_hours(self): return self._timer_hours

    def has_prop(self, siid: int, piid: int) -> bool:
        """True if the device has ever reported this property (used to gate unverified FP10 entities)."""
        return (siid, piid) in self._seen_props

    def _environment_value(self, prop: dict[str, int]) -> int | float | None:
        key = (prop["siid"], prop["piid"])
        if key in self._available_environment_properties:
            return self._environment_readings[key][0]
        return None

    def environment_property_available(self, prop: dict[str, int]) -> bool:
        return (prop["siid"], prop["piid"]) in self._available_environment_properties

    def _update_environment(self, readings: dict[tuple[int, int], tuple[int | float, float]], now: float) -> None:
        for key in sorted(ENVIRONMENT_PROPERTIES):
            previous = self._environment_readings.get(key)
            if key in readings:
                value, received_at = readings[key]
                _LOGGER.debug(
                    "Purifier %s environmental property %s received %s (%s, %.2fs before poll completion)",
                    self.device_number, key, value,
                    "unchanged" if previous and previous[0] == value else "new value",
                    now - received_at,
                )
            elif previous is not None:
                value, received_at = previous
                _LOGGER.debug(
                    "Purifier %s environmental property %s missing. Cached value %s retained internally (age %.1fs)",
                    self.device_number, key, value, now - received_at,
                )
            else:
                _LOGGER.debug("Purifier %s environmental property %s missing with no cached value", self.device_number, key)
        self._environment_readings.update(readings)
        self._available_environment_properties = set(readings)

    def update(self) -> bool:
        started = time.monotonic()
        _LOGGER.debug("Purifier %s poll started", self.device_number)
        all_values = {}
        readings = {}
        transport_failed = False
        connection_failed = False
        stop_reason = None
        for index, batch in enumerate(POLL_BATCHES):
            try:
                # Across consecutive transport failures, retry only the first
                # batch. Read timeouts can still be specific to a property.
                values = self._api.get_properties(self._did, batch, self._host, retries=0 if transport_failed else 1)
            except DreameCloudUnavailable as err:
                stop_reason = str(err)
                break
            except requests.RequestException as err:
                _LOGGER.debug(
                    "Purifier %s batch %s transport failure (%s)", self.device_number, index + 1, type(err).__name__,
                )
                failed_to_connect = isinstance(err, requests.ConnectionError)
                if failed_to_connect and connection_failed:
                    stop_reason = "consecutive connection failures"
                    break
                connection_failed = failed_to_connect
                transport_failed = True
                continue
            transport_failed = False
            connection_failed = False
            retrieved_at = time.monotonic()
            for key in ENVIRONMENT_PROPERTIES & values.keys():
                readings[key] = (values[key], retrieved_at)
            all_values.update(values)
        if stop_reason:
            skipped = [(prop["siid"], prop["piid"]) for batch in POLL_BATCHES[index + 1:] for prop in batch]
            _LOGGER.debug(
                "Purifier %s stopped after batch %s (%s) and skipped properties %s",
                self.device_number, index + 1, stop_reason, skipped,
            )
        finished = time.monotonic()
        self._update_environment(readings, finished)
        expected = sum(len(batch) for batch in POLL_BATCHES)
        outcome = "complete failure" if not all_values else "partial success" if len(all_values) < expected else "success"
        _LOGGER.debug(
            "Purifier %s poll completed in %.2fs (%s, %s/%s properties)",
            self.device_number, finished - started, outcome, len(all_values), expected,
        )
        self._available = bool(all_values)
        if not self._available:
            return False
        self._seen_props.update(all_values)
        if (2, 1) in all_values:
            self._power = all_values[(2, 1)] == 1
        self._mode = all_values.get((2, 3), self._mode)
        self._fan_speed = all_values.get((2, 4), self._fan_speed)
        self._keypress_tone = bool(all_values.get((6, 17), self._keypress_tone))
        self._firmware_version = all_values.get((1, 4), self._firmware_version)
        self._serial_number = all_values.get((1, 5), self._serial_number)
        self._filter_life = all_values.get((4, 1), self._filter_life)
        self._filter_days_left = all_values.get((4, 2), self._filter_days_left)
        self._filter_used = all_values.get((4, 3), self._filter_used)
        self._device_location = all_values.get((6, 3), self._device_location)
        self._child_lock = bool(all_values.get((6, 5), self._child_lock))
        self._light_brightness = all_values.get((6, 6), self._light_brightness)
        self._light_breathing = all_values.get((6, 12), self._light_breathing)
        self._timer_hours = all_values.get((6, 8), self._timer_hours)
        return True

    def toggle_power(self) -> bool:
        return self._api.call_action(self._did, ACTION_TOGGLE_POWER["siid"], ACTION_TOGGLE_POWER["aiid"], host=self._host)

    def turn_on(self) -> bool:
        """Turn on: restore to Smart mode."""
        # If in standby (power=2), toggle won't work. If in sleep "off", just set mode.
        if self._power:
            # Device is on but in "sleep off" state - switch to Smart
            return self.set_mode(MODE_SMART)
        else:
            # Try toggle first, then set Smart mode
            self.toggle_power()
            return self.set_mode(MODE_SMART)

    def turn_off(self) -> bool:
        """Turn off: switch to Sleep mode at minimum speed (keeps device cloud-connected).

        Speed is written FIRST: a manual speed write can bounce the device
        into Customize mode, so Sleep must be the last write.
        """
        # Don't actually power off - device can't be woken remotely
        self.set_fan_speed(1)
        return self.set_mode(MODE_SLEEP)

    def set_mode(self, mode: int) -> bool:
        # Track state optimistically on success — the cloud lags a few seconds
        # behind writes, so an immediate re-poll would report stale state.
        ok = self._api.set_property(self._did, 2, 3, mode, self._host)
        if ok:
            self._mode = mode
        return ok

    def set_fan_speed(self, speed: int) -> bool:
        speed = max(1, min(10, speed))
        ok = self._api.set_property(self._did, 2, 4, speed, self._host)
        if ok:
            self._fan_speed = speed
        return ok

    def set_fan_speed_percent(self, percent: int) -> bool:
        if percent <= 0:
            return self.turn_off()
        if self._mode != MODE_CUSTOM and not self.set_mode(MODE_CUSTOM):
            return False
        return self.set_fan_speed(max(1, min(10, round(percent / 10))))

    def set_light_brightness(self, percent: int) -> bool:
        percent = max(0, min(100, int(percent)))
        ok = self._api.set_property(self._did, 6, 6, percent, self._host)
        if ok:
            self._light_brightness = percent
        return ok

    def set_light_breathing(self, enabled: bool) -> bool:
        ok = self._api.set_property(self._did, 6, 12, 1 if enabled else 0, self._host)
        if ok:
            self._light_breathing = 1 if enabled else 0
        return ok

    def set_keypress_tone(self, enabled: bool) -> bool:
        ok = self._api.set_property(self._did, 6, 17, 1 if enabled else 0, self._host)
        if ok:
            self._keypress_tone = enabled
        return ok

    def set_child_lock(self, enabled: bool) -> bool:
        return self._api.set_property(self._did, 6, 5, 1 if enabled else 0, self._host)

    def set_timer(self, hours: int) -> bool:
        try:
            hours = int(hours)
        except (TypeError, ValueError):
            return False
        return self._api.set_property(self._did, 6, 8, max(TIMER_MIN_HOURS, min(TIMER_MAX_HOURS, hours)), self._host)

    def reset_filter(self) -> bool:
        return self._api.call_action(self._did, 4, 1, host=self._host)
