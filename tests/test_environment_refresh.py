"""Exercise polling and Home Assistant state with mocked Dreame HTTP responses."""

import logging
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests
from homeassistant import core, loader
from homeassistant.bootstrap import async_load_base_functionality
from homeassistant.config_entries import SOURCE_USER, ConfigEntries, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component

from custom_components.dreame_fp10.api import DreameCloudAPI, DreameCloudUnavailable
from custom_components.dreame_fp10.const import DOMAIN

NAMESPACE = f"custom_components.{DOMAIN}"
VALUES = {
    (1, 4): "2072", (1, 5): "test-serial",
    (2, 1): 1, (2, 3): 4, (2, 4): 7,
    (3, 2): 56, (3, 3): 25, (3, 9): 700, (3, 11): 2, (3, 12): 49,
    (4, 1): 98, (4, 2): 709, (4, 3): 12,
    (6, 3): "test-location", (6, 5): 1, (6, 6): 50, (6, 8): 4, (6, 12): 1, (6, 17): 1,
}


def response(payload=None, *, status=200, headers=None):
    """Create an HTTP response without any network access."""
    return Mock(status_code=status, headers=headers or {}, json=Mock(return_value=payload))


def property_response(rows):
    return response({"code": 0, "data": {"result": rows}})


class MockCloud:
    """Respond to the integration's actual request envelopes."""

    def __init__(self):
        self.devices = []
        self.values = {}
        self.add_device("device-1", "00:00:00:00:00:01")
        self.reads = []
        self.writes = []
        self.batch_responses = {}

    def add_device(self, did, mac):
        self.devices.append({
            "did": did, "mac": mac, "model": "dreame.airp.u2513",
            "bindDomain": "shard.test", "customName": f"FP10 {did}",
        })
        self.values[did] = VALUES.copy()

    def post(self, url, *, headers, timeout, json=None, data=None):
        if url.endswith("/oauth/token"):
            return response({"access_token": "test-token", "refresh_token": "test-refresh-token"})
        if url.endswith("/listV2"):
            return response({"code": 0, "data": {"page": {"records": self.devices}}})
        if not url.endswith("/dreame-iot-com-shard/device/sendCommand"):
            raise AssertionError("Unexpected HTTP endpoint")
        did = json["did"]
        if json["data"]["did"] != did or headers["Dreame-Auth"] != "test-token":
            raise AssertionError("Incorrect command routing")
        method, params = json["data"]["method"], json["data"]["params"]
        if method != "get_properties":
            self.writes.append((method, params))
            return response({"code": 0, "success": True})
        keys = tuple((prop["siid"], prop["piid"]) for prop in params)
        self.reads.append((did, keys))
        override = self.batch_responses.get((did, keys))
        if isinstance(override, Exception):
            raise override
        if override is not None:
            return override
        values = self.values[did]
        return property_response([
            {"siid": siid, "piid": piid, "code": 0, "value": values[siid, piid]}
            for siid, piid in keys if (siid, piid) in values
        ])


class EnvironmentRefreshTests(unittest.IsolatedAsyncioTestCase):
    """Verify state publication through the real coordinator and sensor platform."""

    async def asyncSetUp(self):
        config_dir = self.enterContext(TemporaryDirectory())
        Path(config_dir, "custom_components").symlink_to(
            Path(__file__).resolve().parents[1] / "custom_components", target_is_directory=True
        )
        self.cloud = MockCloud()
        self.values = self.cloud.values["device-1"]
        self.enterContext(patch.object(requests.Session, "post", side_effect=self.cloud.post))
        self.hass = core.HomeAssistant(config_dir)
        self.addAsyncCleanup(self.hass.async_stop, force=True)
        loader.async_setup(self.hass)
        self.hass.config_entries = ConfigEntries(self.hass, {})
        await async_load_base_functionality(self.hass)

    async def setup_entry(self, expected_state=ConfigEntryState.LOADED):
        result = await self.hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USER},
            data={"username": "test-user", "password": "test-password", "country": "eu"},
        )
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        self.assertIs(result["result"].state, expected_state)
        await self.hass.async_block_till_done()
        if expected_state is ConfigEntryState.LOADED:
            entry_data = self.hass.data[DOMAIN][result["result"].entry_id]
            self.coordinator = entry_data["coordinator"]
            self.purifier = entry_data["purifiers"][0]

    def entity_id(self, platform, key, device=1):
        unique_id = f"{device:012x}_{key}"
        entity_id = entity_registry.async_get(self.hass).async_get_entity_id(platform, DOMAIN, unique_id)
        self.assertIsNotNone(entity_id, unique_id)
        return entity_id

    def state(self, key, platform="sensor", device=1):
        state = self.hass.states.get(self.entity_id(platform, key, device))
        self.assertIsNotNone(state)
        return state

    async def test_complete_poll_propagates_environment_and_controls(self):
        await self.setup_entry()
        requested = {key for _, batch in self.cloud.reads for key in batch}
        self.assertEqual(requested, VALUES.keys())
        for key, value in {
            "pm25": "49", "tvoc": "700", "temperature": "25", "humidity": "56",
            "air_quality": "2", "filter_life": "98", "filter_days_left": "709",
            "filter_used": "12", "device_location": "test-location",
        }.items():
            with self.subTest(key=key):
                self.assertEqual(self.state(key).state, value)
        self.assertEqual(self.state("fan", "fan").attributes["percentage"], 70)
        self.assertEqual(self.state("mode", "select").state, "Pet")
        self.assertEqual(self.state("timer", "number").state, "4")
        self.assertEqual(self.state("keypress_tone", "switch").state, "on")
        self.assertEqual(self.state("ambient_light", "light").state, "on")

        fan_target = {"entity_id": self.entity_id("fan", "fan")}
        await self.hass.services.async_call("fan", "set_percentage", {**fan_target, "percentage": 60}, blocking=True)
        self.assertEqual(self.state("fan", "fan").attributes["percentage"], 60)
        self.assertEqual(
            [(method, props[0]["piid"], props[0]["value"]) for method, props in self.cloud.writes],
            [("set_properties", 3, 3), ("set_properties", 4, 6)],
        )
        await self.hass.services.async_call("fan", "turn_off", fan_target, blocking=True)
        self.assertEqual(self.state("fan", "fan").state, "off")
        self.assertEqual(self.state("fan", "fan").attributes["preset_mode"], "Sleep")
        await self.hass.services.async_call("fan", "turn_on", fan_target, blocking=True)
        self.assertEqual(self.state("fan", "fan").state, "on")
        self.assertEqual(self.state("fan", "fan").attributes["preset_mode"], "Smart")

    async def test_empty_and_failed_intermediate_batches_do_not_skip_later_reads(self):
        self.cloud.batch_responses["device-1", ((3, 3),)] = property_response([])
        self.cloud.batch_responses["device-1", ((3, 2),)] = response(status=502)
        with self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            await self.setup_entry()
        self.assertIn(("device-1", ((3, 9),)), self.cloud.reads)
        self.assertIn("partial success", "\n".join(logs.output))
        self.assertEqual(self.state("temperature").state, STATE_UNAVAILABLE)
        self.assertEqual(self.state("humidity").state, STATE_UNAVAILABLE)
        self.assertEqual(self.state("pm25").state, "49")
        self.assertEqual(self.state("tvoc").state, "700")
        self.assertEqual(self.state("filter_life").state, "98")

    async def test_missing_and_invalid_measurements_become_unavailable_and_recover(self):
        await self.setup_entry()
        initial_tvoc = self.purifier._environment_readings[(3, 9)][1]
        self.values.pop((2, 1))
        self.values.pop((3, 9))
        self.values[(3, 3)] = None
        self.values[(3, 2)] = "unexpected-sensitive-data"
        self.cloud.batch_responses["device-1", ((3, 11), (3, 12))] = property_response([
            None,
            {"siid": 3, "piid": 11, "code": 7, "value": 0},
            {"siid": 3, "piid": 12, "code": 0, "value": 48},
            {"siid": 3, "piid": 9, "code": 0, "value": 99},
        ])
        with self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            await self.coordinator.async_refresh()
            await self.coordinator.async_refresh()
        for key in ("tvoc", "temperature", "humidity", "air_quality"):
            self.assertEqual(self.state(key).state, STATE_UNAVAILABLE)
        self.assertTrue(self.coordinator.last_update_success)
        self.assertEqual(self.state("pm25").state, "48")
        self.assertEqual(self.state("fan", "fan").state, "on")
        self.assertEqual(self.purifier._environment_readings[(3, 9)][1], initial_tvoc)
        output = "\n".join(logs.output)
        self.assertIn("Cached value 700 retained internally", output)
        self.assertIn("sensor (3, 9) became unavailable", output)
        self.assertNotIn("unexpected-sensitive-data", output)

        self.values[(3, 9)] = 693
        with self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            await self.coordinator.async_refresh()
        self.assertEqual(self.state("tvoc").state, "693")
        self.assertIn("sensor (3, 9) became available", "\n".join(logs.output))
        self.assertIn("sensor (3, 9) wrote Home Assistant state 693", "\n".join(logs.output))

    async def test_unchanged_measurements_refresh_retrieval_times(self):
        await self.setup_entry()
        initial = self.purifier._environment_readings.copy()
        now = time.monotonic() + 10
        with patch(f"{NAMESPACE}.api.time") as clock, self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            clock.monotonic.return_value = now
            await self.coordinator.async_refresh()
        self.assertEqual(self.state("pm25").state, "49")
        self.assertEqual(self.state("tvoc").state, "700")
        self.assertTrue(all(initial[key][1] < timestamp for key, (_, timestamp) in self.purifier._environment_readings.items()))
        self.assertIn("received 700 (unchanged", "\n".join(logs.output))

    async def test_complete_failure_reaches_coordinator_and_can_recover(self):
        await self.setup_entry()
        self.values.clear()
        with self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            await self.coordinator.async_refresh()
            await self.coordinator.async_refresh()
        self.assertFalse(self.coordinator.last_update_success)
        self.assertIsInstance(self.coordinator.last_exception, UpdateFailed)
        self.assertIn("complete failure", "\n".join(logs.output))
        self.assertEqual(self.state("pm25").state, STATE_UNAVAILABLE)
        self.assertEqual(self.state("fan", "fan").state, STATE_UNAVAILABLE)

        self.values.update(VALUES)
        await self.coordinator.async_refresh()
        self.assertTrue(self.coordinator.last_update_success)
        self.assertEqual(self.state("pm25").state, "49")

    async def test_complete_failure_on_first_poll_retries_setup(self):
        self.values.clear()
        await self.setup_entry(ConfigEntryState.SETUP_RETRY)

    async def test_zero_is_valid_but_missing_pm25_never_defaults_to_zero(self):
        self.values.pop((3, 12))
        self.values[(3, 9)] = 0
        await self.setup_entry()
        self.assertIsNone(self.purifier.pm25)
        self.assertEqual(self.state("pm25").state, STATE_UNAVAILABLE)
        self.assertEqual(self.state("tvoc").state, "0")
        self.values[(3, 12)] = 0
        await self.coordinator.async_refresh()
        self.assertEqual(self.state("pm25").state, "0")

    async def test_one_failed_purifier_does_not_make_another_unavailable(self):
        self.cloud.add_device("device-2", "00:00:00:00:00:02")
        await self.setup_entry()
        self.values.clear()
        self.cloud.values["device-2"][(3, 12)] = 3
        await self.coordinator.async_refresh()
        self.assertTrue(self.coordinator.last_update_success)
        self.assertEqual(self.state("pm25").state, STATE_UNAVAILABLE)
        self.assertEqual(self.state("pm25", device=2).state, "3")

    async def test_update_entity_requests_the_shared_poll(self):
        self.values.pop((3, 12))
        await self.setup_entry()
        self.assertEqual(self.state("pm25").state, STATE_UNAVAILABLE)
        self.assertTrue(await async_setup_component(self.hass, "homeassistant", {}))
        self.values[(3, 12)] = 48
        self.values[(3, 9)] = 693
        await self.hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": self.entity_id("sensor", "pm25")}, blocking=True
        )
        self.assertEqual(self.state("pm25").state, "48")
        self.assertEqual(self.state("tvoc").state, "693")

    async def test_read_timeouts_retry_once_then_continue_to_other_properties(self):
        await self.setup_entry()
        temperature = ("device-1", ((3, 3),))
        humidity = ("device-1", ((3, 2),))
        for batch in (temperature, humidity):
            self.cloud.batch_responses[batch] = requests.ReadTimeout("sensitive exception text")
        self.cloud.reads.clear()
        with patch(f"{NAMESPACE}.api.time.sleep"), self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            await self.coordinator.async_refresh()
        self.assertEqual(self.cloud.reads.count(temperature), 2)
        self.assertEqual(self.cloud.reads.count(humidity), 1)
        self.assertEqual(self.state("temperature").state, STATE_UNAVAILABLE)
        self.assertEqual(self.state("humidity").state, STATE_UNAVAILABLE)
        self.assertEqual(self.state("tvoc").state, "700")
        output = "\n".join(logs.output)
        self.assertIn("transport failure, retrying", output)
        self.assertNotIn("sensitive exception text", output)

    async def test_consecutive_connection_failures_end_poll_and_log_skipped_properties(self):
        await self.setup_entry()
        batches = self.cloud.reads[:2]
        for batch in batches:
            self.cloud.batch_responses[batch] = requests.ConnectTimeout()
        self.cloud.reads.clear()
        with patch(f"{NAMESPACE}.api.time.sleep"), self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            await self.coordinator.async_refresh()
        self.assertEqual(self.cloud.reads, [batches[0], batches[0], batches[1]])
        self.assertFalse(self.coordinator.last_update_success)
        self.assertIn("consecutive connection failures", "\n".join(logs.output))
        self.assertIn("skipped properties [(3, 3), (3, 2), (3, 9)", "\n".join(logs.output))

    async def test_rate_limit_keeps_earlier_values_and_defers_more_requests(self):
        await self.setup_entry()
        batch = ("device-1", ((3, 9),))
        self.cloud.batch_responses[batch] = response(status=429, headers={"Retry-After": "120"})
        self.values[(3, 12)] = 48
        self.cloud.reads.clear()
        now = time.monotonic()
        with patch(f"{NAMESPACE}.api.time") as clock:
            clock.monotonic.return_value = now
            await self.coordinator.async_refresh()
            self.assertEqual(self.state("pm25").state, "48")
            self.assertEqual(self.state("tvoc").state, STATE_UNAVAILABLE)
            self.assertEqual(self.cloud.reads[-1], batch)

            self.cloud.reads.clear()
            await self.coordinator.async_refresh()
            self.assertFalse(self.coordinator.last_update_success)
            self.assertFalse(self.cloud.reads)

            del self.cloud.batch_responses[batch]
            clock.monotonic.return_value = now + 121
            await self.coordinator.async_refresh()
            self.assertEqual(self.state("tvoc").state, "700")


class AuthenticationTests(unittest.TestCase):
    """Test read reauthentication and write retry behavior at the HTTP layer."""

    def setUp(self):
        self.api = DreameCloudAPI("test-user", "test-password")
        self.post = self.enterContext(patch.object(requests.Session, "post"))
        self.post.return_value = response({"access_token": "first-token", "refresh_token": "refresh-secret"})
        self.assertTrue(self.api.login())
        self.post.reset_mock()

    def test_expired_token_refreshes_before_read(self):
        self.post.side_effect = [
            response({"access_token": "renewed-token"}),
            property_response([{"siid": 3, "piid": 12, "code": 0, "value": 0}]),
        ]
        with patch(f"{NAMESPACE}.api.time") as clock:
            clock.monotonic.return_value = time.monotonic() + 3600
            self.assertEqual(self.api.get_properties("1", [{"siid": 3, "piid": 12}]), {(3, 12): 0})
        refresh, read = self.post.call_args_list
        self.assertEqual(refresh.kwargs["data"]["grant_type"], "refresh_token")
        self.assertEqual(read.kwargs["headers"]["Dreame-Auth"], "renewed-token")

    def test_read_reauthenticates_once_after_401(self):
        self.post.side_effect = [
            response(status=401),
            response({"access_token": "renewed-token"}),
            property_response([{"siid": 3, "piid": 12, "code": 0, "value": 48}]),
        ]
        with self.assertLogs(NAMESPACE, logging.DEBUG) as logs:
            self.assertEqual(self.api.get_properties("1", [{"siid": 3, "piid": 12}]), {(3, 12): 48})
        self.assertEqual(self.post.call_count, 3)
        output = "\n".join(logs.output)
        for value in ("test-user", "test-password", "first-token", "renewed-token", "refresh-secret"):
            self.assertNotIn(value, output)

    def test_repeated_401_stops_commands_until_cooldown(self):
        self.post.side_effect = [
            response(status=401),
            response({"access_token": "renewed-token"}),
            response(status=401),
        ]
        for _ in range(2):
            with self.assertRaises(DreameCloudUnavailable):
                self.api.get_properties("1", [{"siid": 3, "piid": 12}])
        self.assertEqual(self.post.call_count, 3)

    def test_transport_retry_budget_is_preserved_after_reauth(self):
        self.post.side_effect = [
            response(status=401),
            response({"access_token": "renewed-token"}),
            requests.ReadTimeout(),
            requests.ReadTimeout(),
        ]
        with patch(f"{NAMESPACE}.api.time.sleep"), self.assertRaises(requests.ReadTimeout):
            self.api.get_properties("1", [{"siid": 3, "piid": 12}])
        self.assertEqual(self.post.call_count, 4)

    def test_timed_out_write_is_never_retried(self):
        self.post.side_effect = requests.ReadTimeout("sensitive exception text")
        self.assertFalse(self.api.call_action("1", 2, 3))
        self.post.assert_called_once()
