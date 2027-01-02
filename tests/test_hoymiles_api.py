"""Tests for the Hoymiles API client."""
import asyncio
from datetime import datetime

import pytest

from tests.module_loader import load_integration_module
from tests.pb_wire import encode_line_chart

auth_module = load_integration_module("auth")
hoymiles_api_module = load_integration_module("hoymiles_api")
HoymilesAPI = hoymiles_api_module.HoymilesAPI
# The verification read-back waits between attempts against the real cloud;
# tests drive a fake session, so there is nothing to wait for.
hoymiles_api_module.BATTERY_WRITE_VERIFY_DELAY = 0
AUTH_ERROR_APP_UPDATE_REQUIRED = auth_module.AUTH_ERROR_APP_UPDATE_REQUIRED
AUTH_ERROR_S_MILES_HOME_REQUIRED = auth_module.AUTH_ERROR_S_MILES_HOME_REQUIRED
auth_error_to_config_error = auth_module.auth_error_to_config_error


class FakeResponse:
    """Minimal aiohttp-like response wrapper for tests."""

    def __init__(self, payload: dict):
        self._payload = payload

    async def text(self) -> str:
        import json

        return json.dumps(self._payload)

    async def json(self) -> dict:
        return self._payload


class FakeRequest:
    """Object that works as both awaitable and async context manager."""

    def __init__(self, payload: dict):
        self._response = FakeResponse(payload)

    def __await__(self):
        async def _result():
            return self._response

        return _result().__await__()

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeBytesResponse:
    """Minimal aiohttp-like binary response wrapper for tests."""

    def __init__(self, body: bytes):
        self._body = body

    async def read(self) -> bytes:
        return self._body


class FakeBytesRequest:
    """Binary counterpart of FakeRequest."""

    def __init__(self, body: bytes):
        self._response = FakeBytesResponse(body)

    def __await__(self):
        async def _result():
            return self._response

        return _result().__await__()

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeSession:
    """Simple fake session with queued responses."""

    def __init__(self, responses: list[dict]):
        self._responses = responses
        self.requests: list[dict] = []

    def post(self, *args, **kwargs):  # noqa: ANN002, ANN003 - test double
        if not self._responses:
            raise AssertionError("No fake responses left")
        self.requests.append({"args": args, "kwargs": kwargs})
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, bytes):
            return FakeBytesRequest(response)
        return FakeRequest(response)


def test_get_stations_paginates_all_pages() -> None:
    """The client should fetch more than the first 10 stations."""
    api = HoymilesAPI(
        FakeSession(
            [
                {
                    "status": "0",
                    "message": "success",
                    "data": {
                        "total": 3,
                        "list": [
                            {"id": 1, "name": "Roof"},
                            {"id": 2, "name": "Garage"},
                        ],
                    },
                },
                {
                    "status": "0",
                    "message": "success",
                    "data": {
                        "total": 3,
                        "list": [
                            {"id": 3, "name": "Shed"},
                        ],
                    },
                },
            ]
        ),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    stations = asyncio.run(api.get_stations())

    assert stations == {"1": "Roof", "2": "Garage", "3": "Shed"}


def test_microinverter_inventory_distinguishes_empty_from_denied(monkeypatch) -> None:
    session = FakeSession([
        {"status": "0", "message": "success", "data": {"total": 0, "list": []}},
        {"status": "3", "message": "No Permission.", "data": None},
    ])
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    monkeypatch.setattr(api, "is_token_expired", lambda: False)

    async def check_inventory():
        assert await api.get_microinverters_by_stations("123") == {}
        status = api.device_fetch_status["123:microinverters"]
        assert status["ok"] is True and status["count"] == 0

        assert await api.get_microinverters_by_stations("123") == {}
        status = api.device_fetch_status["123:microinverters"]
        assert status["ok"] is False and "count" not in status

    asyncio.run(check_inventory())


def test_get_battery_settings_permission_denied_returns_capabilities() -> None:
    """Permission errors should not be converted into fake mode defaults."""
    api = HoymilesAPI(
        FakeSession(
            [
                {
                    "status": "3",
                    "message": "No Permission.",
                    "data": None,
                }
            ]
        ),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    battery_settings = asyncio.run(api.get_battery_settings("123"))

    assert battery_settings["readable"] is False
    assert battery_settings["writable"] is False
    assert battery_settings["data"] == {}
    assert battery_settings["error_status"] == "3"
    assert battery_settings["error_message"] == "No Permission."


def test_get_battery_settings_success_exposes_available_modes() -> None:
    """Successful responses should preserve the full mode shape."""
    api = HoymilesAPI(
        FakeSession(
            [
                {
                    "status": "0",
                    "message": "success",
                    "data": "job-123",
                },
                {
                    "status": "0",
                    "message": "success",
                    "data": {
                        "code": 0,
                        "data": {
                            "mode": 7,
                            "data": {
                                "k_1": {"reserve_soc": 20},
                                "k_7": {
                                    "reserve_soc": 30,
                                    "max_soc": 70,
                                    "meter_power": 3000,
                                },
                            },
                        }
                    },
                }
            ]
        ),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    battery_settings = asyncio.run(api.get_battery_settings("123"))

    assert battery_settings["readable"] is True
    assert battery_settings["writable"] is True
    assert battery_settings["available_modes"] == [1, 7]
    assert battery_settings["data"]["mode"] == 7
    assert battery_settings["data"]["reserve_soc"] == 30
    assert api._session.requests[0]["kwargs"]["json"] == {"action": 1013, "data": {"sid": 123}}
    assert api._session.requests[1]["kwargs"]["json"] == {"id": "job-123"}


def test_authenticate_preserves_s_miles_home_failure_details() -> None:
    """Auto auth should keep the most useful account-type failure."""
    session = FakeSession(
        [
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce1"}},
            {"status": "1", "message": "Invalid credentials"},
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce2"}},
            {"status": "1", "message": "Invalid credentials"},
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce3"}},
            {"status": "1", "message": "Can only login to the S-Miles Home."},
            {"status": "1", "message": "Invalid credentials"},
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")

    authenticated = asyncio.run(api.authenticate())

    assert authenticated is False
    assert api.last_auth_error_key == AUTH_ERROR_S_MILES_HOME_REQUIRED
    assert api.last_auth_message == "Can only login to the S-Miles Home."
    assert auth_error_to_config_error(api.last_auth_error_key) == "s_miles_home_required"


def test_authenticate_classifies_version_gated_failures() -> None:
    """Auto auth should surface app-version-gated responses clearly."""
    session = FakeSession(
        [
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce1"}},
            {"status": "1", "message": "Invalid credentials"},
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce2"}},
            {"status": "1", "message": "Your app version is low. Please update to the latest version."},
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce3"}},
            {"status": "1", "message": "Invalid credentials"},
            {"status": "1", "message": "Invalid credentials"},
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")

    authenticated = asyncio.run(api.authenticate())

    assert authenticated is False
    assert api.last_auth_error_key == AUTH_ERROR_APP_UPDATE_REQUIRED
    assert auth_error_to_config_error(api.last_auth_error_key) == "app_update_required"


def test_installer_profile_headers_include_version_metadata() -> None:
    """Installer-profile requests should include explicit version headers."""
    api = HoymilesAPI(FakeSession([]), "user@example.com", "secret")

    headers = api._json_headers(client_profile="installer", app_version="3.7.1")

    assert headers["User-Agent"] == "S-Miles Installer/3.7.1"
    assert headers["App-Version"] == "3.7.1"
    assert headers["X-App-Version"] == "3.7.1"
    assert headers["X-Client-Type"] == "mobile"


def test_home_profile_uses_smiles_app_user_agent() -> None:
    """The S-Miles Home profile must present the genuine consumer-app User-Agent.

    The server gates these accounts unless the request sends
    ``sma/ad/{version}/{tid}/{dc}`` (tid 159 = HOYMILES). It must NOT send the
    installer-style App-Version / X-Client-Type headers.
    """
    api = HoymilesAPI(FakeSession([]), "user@example.com", "secret")

    headers = api._json_headers(client_profile="home", app_version="2.10.0")

    assert headers["User-Agent"] == "sma/ad/2.10.0/159/0"
    assert "App-Version" not in headers
    assert "X-App-Version" not in headers
    assert "X-Client-Type" not in headers


def test_decode_v3_salt_prefers_hex_browser_format() -> None:
    """Salt values observed in the browser should decode from hex."""
    api = HoymilesAPI(FakeSession([]), "user@example.com", "secret")

    salt = api._decode_v3_salt("d5e3f019748d7a36d69840fdfd873d15")

    assert salt == bytes.fromhex("d5e3f019748d7a36d69840fdfd873d15")


def test_decode_v3_salt_still_accepts_base64() -> None:
    """Legacy assumptions about base64 salts should remain supported."""
    api = HoymilesAPI(FakeSession([]), "user@example.com", "secret")

    salt = api._decode_v3_salt("YWJjZA==")

    assert salt == b"abcd"


def test_configured_auth_preferences_affect_future_attempts() -> None:
    """Configured auth preferences should affect subsequent authenticate calls.

    The S-Miles Home profile sends the consumer-app User-Agent; an explicit
    ``auth_base_url`` override is honored for the request host.
    """
    session = FakeSession(
        [
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce1"}},
            {"status": "0", "message": "success", "data": {"token": "token-123"}},
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api.configure_auth(
        auth_mode="home_v3",
        app_version="2.10.0",
        auth_base_url="https://home.example.com",
    )

    authenticated = asyncio.run(api.authenticate())

    assert authenticated is True
    assert api.auth_method == "home_v3:sha256_v3"
    assert api.last_auth_attempt == "home_v3"
    assert session.requests[0]["kwargs"]["headers"]["User-Agent"] == "sma/ad/2.10.0/159/0"
    # The override host is honored for both pre-insp and login.
    assert session.requests[0]["args"][0] == "https://home.example.com/iam/pub/3/auth/pre-insp"
    assert session.requests[1]["args"][0] == "https://home.example.com/iam/pub/3/auth/login"


def test_auto_detect_falls_through_to_home_profile_when_gated() -> None:
    """When web/installer hit the S-Miles Home gate, auto-detect tries home.

    The home profile sends the consumer-app User-Agent, which passes the gate,
    so auto-detect succeeds via home_v3 instead of failing.
    """
    session = FakeSession(
        [
            # web_v3 pre-insp -> account-type gate
            {"status": "1", "message": "The account can only be used for logging in to the S-Miles Home app."},
            # installer_v3 pre-insp -> account-type gate
            {"status": "1", "message": "The account can only be used for logging in to the S-Miles Home app."},
            # home_v3 pre-insp + login succeed (consumer-app User-Agent passes the gate)
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonceH"}},
            {"status": "0", "message": "success", "data": {"token": "token-home"}},
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")

    authenticated = asyncio.run(api.authenticate())

    assert authenticated is True
    assert api.last_auth_attempt == "home_v3"
    assert api.auth_method == "home_v3:sha256_v3"
    # The home pre-insp/login used the consumer-app User-Agent.
    home_ua = session.requests[-1]["kwargs"]["headers"]["User-Agent"]
    assert home_ua.startswith("sma/ad/") and home_ua.endswith("/159/0")


def test_unsalted_v3_retries_with_sha256_hex_variant() -> None:
    """Unsalted v3 auth should retry a browser-like SHA-256 hex variant."""
    session = FakeSession(
        [
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce1"}},
            {"status": "1", "message": "Log in failed. Please check your account and password.#7"},
            {"status": "0", "message": "success", "data": {"a": None, "n": "nonce2"}},
            {"status": "0", "message": "success", "data": {"token": "token-hex"}},
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api.configure_auth(auth_mode="web_v3")

    authenticated = asyncio.run(api.authenticate())

    assert authenticated is True
    assert api.auth_method == "web_v3:sha256_hex_v3"
    first_login_payload = session.requests[1]["kwargs"]["json"]
    second_login_payload = session.requests[3]["kwargs"]["json"]
    assert "." in first_login_payload["ch"]
    assert len(second_login_payload["ch"]) == 64
    assert "." not in second_login_payload["ch"]


def test_pre_insp_accepts_top_level_payload_shape() -> None:
    """Top-level pre-inspection payloads should be treated as a successful response."""
    session = FakeSession(
        [
            {"u": "user@example.com", "n": "nonce-top"},
            {"status": "0", "message": "success", "data": {"token": "token-top"}},
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api.configure_auth(auth_mode="web_v3")

    authenticated = asyncio.run(api.authenticate())

    assert authenticated is True
    assert api.auth_method == "web_v3:sha256_v3"


def test_authenticate_raises_connection_error_when_cloud_unreachable() -> None:
    """A DNS/connection failure is no credential verdict and must not trigger reauth."""
    import aiohttp

    session = FakeSession([aiohttp.ClientConnectionError("Could not contact DNS servers")] * 4)
    api = HoymilesAPI(session, "user@example.com", "secret")

    with pytest.raises(hoymiles_api_module.HoymilesConnectionError):
        asyncio.run(api.authenticate())

    assert api.last_auth_error_key != auth_module.AUTH_ERROR_INVALID_AUTH


def test_authenticate_mixed_rejection_and_unreachable_is_not_an_auth_verdict() -> None:
    """Only a run where every profile answered may conclude the credentials are bad."""
    import aiohttp

    session = FakeSession(
        [
            {"status": "1", "message": "Invalid credentials"},  # web_v3 pre-insp
            {"status": "1", "message": "Invalid credentials"},  # installer_v3 pre-insp
            asyncio.TimeoutError(),  # home_v3 pre-insp
            {"status": "1", "message": "Invalid credentials"},  # legacy_v0 login
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")

    with pytest.raises(aiohttp.ClientError):
        asyncio.run(api.authenticate())


def test_auth_attempt_summary_records_attempted_profiles() -> None:
    """Failed auth runs should keep a readable summary of attempted profiles."""
    session = FakeSession(
        [
            # web_v3 pre-insp -> gate
            {"status": "1", "message": "The account can only be used for logging in to the S-Miles Home app."},
            # installer_v3 pre-insp -> gate
            {"status": "1", "message": "The account can only be used for logging in to the S-Miles Home app."},
            # home_v3 pre-insp -> gate
            {"status": "1", "message": "The account can only be used for logging in to the S-Miles Home app."},
            # legacy_v0 login -> failure
            {"status": "1", "message": "Log in failed. Please check your account and password."},
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")

    authenticated = asyncio.run(api.authenticate())

    assert authenticated is False
    # All four profiles are attempted and recorded (auto-detect no longer
    # short-circuits, so the home profile is always tried).
    assert "web_v3[web]" in api.last_auth_attempt_summary
    assert "installer_v3[installer/3.7.1]" in api.last_auth_attempt_summary
    assert "home_v3[home/2.10.0]" in api.last_auth_attempt_summary
    assert "legacy_v0[web]" in api.last_auth_attempt_summary


def test_get_station_details_uses_station_find_endpoint() -> None:
    """Station detail reads should pass the station id as an integer."""
    session = FakeSession(
        [
            {
                "status": "0",
                "message": "success",
                "data": {"id": 123, "name": "Roof"},
            }
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    details = asyncio.run(api.get_station_details("123"))

    assert details == {"id": 123, "name": "Roof"}
    assert session.requests[0]["kwargs"]["json"] == {"id": 123}


def test_get_relay_settings_success_exposes_payload() -> None:
    """Successful relay reads should preserve the nested payload."""
    session = FakeSession(
        [
            {
                "status": "0",
                "message": "success",
                "data": "relay-job",
            },
            {
                "status": "0",
                "message": "success",
                "data": {
                    "code": 0,
                    "data": {
                        "mode": 0,
                        "data": {
                            "k_2": {"mode": 2},
                            "k_3": {"mode": 0},
                        },
                    },
                },
            },
        ]
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    relay_settings = asyncio.run(api.get_relay_settings("123"))

    assert relay_settings["readable"] is True
    assert relay_settings["writable"] is True
    assert relay_settings["data"]["data"]["k_2"]["mode"] == 2
    assert session.requests[0]["kwargs"]["json"] == {"action": 1014, "data": {"sid": 123}}
    assert session.requests[1]["kwargs"]["json"] == {"id": "relay-job"}


def test_relay_does_not_invent_settings_when_no_snapshot_exists():
    from unittest.mock import AsyncMock

    api = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
    api.get_relay_settings = AsyncMock(return_value={
        "readable": True, "writable": True,
        "data": {"mode": 0, "data": {"k_2": {"mode": 0}, "k_3": {"mode": 0}}},
    })
    api._write_relay_payload = AsyncMock(return_value=True)
    assert not asyncio.run(api.set_relay_enabled("123", True))
    api._write_relay_payload.assert_not_awaited()


def test_relay_persists_exact_configuration_and_protects_external_edits():
    from copy import deepcopy
    from unittest.mock import AsyncMock

    original = {"mode": 3, "data": {"k_2": {"mode": 0}, "k_3": {"mode": 4, "limit": 56}},
                "other": {"items": [1, 2]}}
    disabled = deepcopy(original)
    disabled["mode"] = disabled["data"]["k_3"]["mode"] = 0
    settings = {"readable": True, "writable": True, "data": original}
    saved = {}

    async def persist(payload):
        assert not api._write_relay_payload.await_count
        saved["payload"] = deepcopy(payload)

    async def exercise():
        api.get_relay_settings = AsyncMock(return_value=settings)
        api._write_relay_payload = AsyncMock(return_value=True)
        assert await api.set_relay_enabled("123", False, save_payload=persist)
        assert saved["payload"] == original
        api._write_relay_payload.assert_awaited_once_with("123", disabled)
        assert settings["data"]["mode"] == 3
        settings["data"] = disabled
        assert await api.set_relay_enabled("123", False, save_payload=persist)
        assert api._write_relay_payload.await_count == 1

        # A new client after reload should be able to restore the saved rule.
        restored = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
        restored.get_relay_settings = AsyncMock(return_value=settings)
        restored._write_relay_payload = AsyncMock(return_value=True)
        settings["data"]["other"]["items"].append(3)
        assert not await restored.set_relay_enabled("123", True, saved_payload=saved["payload"])
        restored._write_relay_payload.assert_not_awaited()
        settings["data"]["other"]["items"].pop()
        assert await restored.set_relay_enabled("123", True, saved_payload=saved["payload"])
        restored._write_relay_payload.assert_awaited_once_with("123", original)

    api = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
    asyncio.run(exercise())


@pytest.mark.parametrize("payload", [None, {}, {"mode": 1, "data": {"k_3": None}}])
def test_unusable_relay_data_never_writes(payload):
    from unittest.mock import AsyncMock

    api = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
    api.get_relay_settings = AsyncMock(return_value={"readable": True, "writable": True, "data": payload})
    api._write_relay_payload = AsyncMock()
    save = AsyncMock()
    assert not asyncio.run(api.set_relay_enabled("123", False, save_payload=save))
    save.assert_not_awaited()
    api._write_relay_payload.assert_not_awaited()


@pytest.mark.parametrize("mode,block,writable", [
    (7, {}, True), (7, None, True), (7, [], True), (7, {"meter_power": 42}, False),
    (2, {}, True), (8, {}, True), (1, {}, True), (5, {}, True),
])
def test_battery_writes_require_live_settings_and_permission(mode, block, writable):
    from unittest.mock import AsyncMock

    api = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
    api.get_battery_settings = AsyncMock(return_value={
        "readable": True, "writable": writable, "available_modes": [mode],
        "mode_data": {f"k_{mode}": block},
    })
    api.apply_battery_mode_payload = AsyncMock(return_value=True)
    assert not asyncio.run(api.set_battery_mode("123", mode))
    assert not asyncio.run(api.set_battery_mode_settings("123", mode, {"reserve_soc": 12}))
    assert not asyncio.run(api.set_battery_mode_settings("123", mode, {}, merge=False))
    api.apply_battery_mode_payload.assert_not_awaited()


def test_off_grid_has_no_parameters_but_must_be_explicitly_present():
    from unittest.mock import AsyncMock

    api = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
    settings = {"readable": True, "writable": True, "available_modes": [4], "mode_data": {}}
    api.get_battery_settings = AsyncMock(return_value=settings)
    api.apply_battery_mode_payload = AsyncMock(return_value=True)
    assert not asyncio.run(api.set_battery_mode("123", 4))
    settings["mode_data"]["k_4"] = {}
    assert asyncio.run(api.set_battery_mode("123", 4))
    api.apply_battery_mode_payload.assert_awaited_once_with("123", 4, {})


def test_get_module_channel_data_returns_last_series_values() -> None:
    """Module chart data should expose the freshest value per quota."""
    api = HoymilesAPI(
        FakeSession(
            [
                encode_line_chart(
                    ["11:40", "11:45"],
                    [
                        ("MODULE_POWER", [100.0, 140.8]),
                        ("MODULE_V", [30.0, 35.3]),
                        ("MODULE_I", [3.0, 3.98]),
                    ],
                )
            ]
        ),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    now = datetime(2026, 8, 20, 11, 47)
    values = asyncio.run(
        api.get_module_channel_data("15068730", 34762140, 1, now=now)
    )

    assert values["MODULE_POWER"] == pytest.approx(140.8, abs=1e-3)
    assert values["MODULE_V"] == pytest.approx(35.3, abs=1e-3)
    assert values["MODULE_I"] == pytest.approx(3.98, abs=1e-3)
    request = api._session.requests[0]["kwargs"]
    assert request["json"] == {
        "sid": 15068730,
        "date": "2026-08-20",
        "mi_list": [{"id": 34762140, "port": 1}],
        "quota": ["MODULE_POWER", "MODULE_V", "MODULE_I"],
    }


def test_get_module_channel_data_json_error_returns_empty() -> None:
    """Non-protobuf error bodies should degrade to an empty mapping."""
    api = HoymilesAPI(
        FakeSession([b'{"status": "3", "message": "Query error."}']),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    assert asyncio.run(api.get_module_channel_data("15068730", 34762140, 1)) == {}


def test_get_module_channel_data_empty_series_keeps_none() -> None:
    """Empty series should leave metrics unset."""
    api = HoymilesAPI(
        FakeSession([encode_line_chart(["06:00"], [("MODULE_V", [])])]),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    values = asyncio.run(
        api.get_module_channel_data(
            "15068730", 34762140, 1, now=datetime(2026, 8, 20, 6, 2)
        )
    )

    assert values == {"MODULE_POWER": None, "MODULE_V": None, "MODULE_I": None}


def test_get_module_channel_data_stale_series_reports_zero() -> None:
    """After sunset the last daylight sample must not be repeated."""
    api = HoymilesAPI(
        FakeSession(
            [
                encode_line_chart(
                    ["20:35", "20:40"],
                    [
                        ("MODULE_POWER", [40.0, 12.5]),
                        ("MODULE_V", [30.0, 18.2]),
                        ("MODULE_I", [1.3, 0.68]),
                    ],
                )
            ]
        ),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    values = asyncio.run(
        api.get_module_channel_data(
            "15068730", 34762140, 1, now=datetime(2026, 8, 20, 23, 30)
        )
    )

    assert values == {"MODULE_POWER": 0.0, "MODULE_V": 0.0, "MODULE_I": 0.0}


def test_get_module_channel_data_rounds_float32_noise() -> None:
    """Raw float32 samples should be rounded to sensible precision."""
    api = HoymilesAPI(
        FakeSession(
            [
                encode_line_chart(
                    ["11:45"],
                    [
                        ("MODULE_POWER", [140.8499984741211]),
                        ("MODULE_V", [35.34999847412109]),
                        ("MODULE_I", [3.9849998950958252]),
                    ],
                )
            ]
        ),
        "user@example.com",
        "secret",
    )
    api._token = "token"
    api._token_expires_at = 9999999999

    values = asyncio.run(
        api.get_module_channel_data(
            "15068730", 34762140, 1, now=datetime(2026, 8, 20, 11, 47)
        )
    )

    assert values == {"MODULE_POWER": 140.9, "MODULE_V": 35.3, "MODULE_I": 3.98}


def _read_battery_settings_responses(mode: int, mode_key: str) -> list[dict]:
    """Return the two responses of a battery-settings read job."""
    return [
        {"status": "0", "message": "success", "data": "read-job"},
        {
            "status": "0",
            "message": "success",
            "data": {
                "code": 0,
                "data": {"mode": mode, "data": {mode_key: {"reserve_soc": 10}}},
            },
        },
    ]



def _read_job(mode: int, mode_key: str, settings: dict) -> list[dict]:
    """The two responses of a battery-settings read job."""
    return [
        {"status": "0", "message": "success", "data": "read-job"},
        {
            "status": "0",
            "message": "success",
            "data": {"code": 0, "data": {"mode": mode, "data": {mode_key: settings}}},
        },
    ]


def _async_write_job(ok: bool = True) -> list[dict]:
    """The two responses of an action-1013 write job."""
    if not ok:
        return [{"status": "1", "message": "failed", "data": None}]
    return [
        {"status": "0", "message": "success", "data": "write-job"},
        {"status": "0", "message": "success", "data": {"code": 0}},
    ]


def test_battery_write_prefers_the_documented_async_job_flow() -> None:
    """The documented action-1013 flow must be tried before the direct endpoint.

    The direct endpoint was primary until issue #59, where it was shown to
    answer `{"status":"0","message":"success","data":true}` while applying
    nothing at all - reproduced on two unrelated accounts and different
    hardware.
    """
    session = FakeSession(
        _read_job(1, "k_1", {"reserve_soc": 10})      # settings read before write
        + _async_write_job()                          # documented write
        + _read_job(1, "k_1", {"reserve_soc": 10})    # verification read
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    assert asyncio.run(api.set_battery_mode("123", 1)) is True

    write_payload = session.requests[2]["kwargs"]["json"]
    assert write_payload["action"] == 1013
    assert write_payload["data"]["sid"] == 123
    assert write_payload["data"]["data"]["mode"] == 1


def test_battery_write_fails_when_the_plant_did_not_change() -> None:
    """A success response that does not change the plant must not be trusted.

    This is the exact issue #59 signature: both transports answer success while
    the mode stays where it was.
    """
    session = FakeSession(
        _read_job(1, "k_1", {"reserve_soc": 10})
        + _async_write_job()
        + _read_job(1, "k_1", {"reserve_soc": 10})   # verify: still mode 1, not 5
        + [{"status": "0", "message": "success", "data": True}]  # direct claims success
        + _read_job(1, "k_1", {"reserve_soc": 10})   # verify again: still unchanged
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    assert asyncio.run(api.set_battery_mode("123", 5)) is False


def test_battery_write_falls_back_to_direct_when_async_flow_fails() -> None:
    """If the documented flow errors, the direct endpoint is still tried."""
    session = FakeSession(
        _read_job(1, "k_1", {"reserve_soc": 10})
        + _async_write_job(ok=False)
        + [{"status": "0", "message": "success", "data": True}]
        + _read_job(1, "k_1", {"reserve_soc": 10})   # verification passes
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    assert asyncio.run(api.set_battery_mode("123", 1)) is True


def test_battery_write_verification_tolerates_loose_numeric_types() -> None:
    """The cloud round-trips 50 as 50.0 and "20" as 20; that is not a failure."""
    session = FakeSession(
        _read_job(5, "k_5", {"reserve_soc": 70, "max_power": 50.0})
        + _async_write_job()
        + _read_job(5, "k_5", {"reserve_soc": "70", "max_power": 50.0})
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    assert asyncio.run(api.set_battery_mode("123", 5)) is True


def test_battery_write_retries_verification_while_the_plant_is_pending() -> None:
    """A write leaves the plant briefly unreadable; verification must retry.

    Observed against real hardware: immediately after a write the settings read
    returns "[Working Mode] pending, please wait." Without a retry the check
    degrades to "assume it worked" in exactly the window it is needed.
    """
    session = FakeSession(
        _read_job(1, "k_1", {"reserve_soc": 10})
        + _async_write_job()
        + [{"status": "1", "message": "failed", "data": None}]   # pending
        + _read_job(1, "k_1", {"reserve_soc": 11})               # now readable
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    assert asyncio.run(api.set_battery_mode_settings("123", 1, {"reserve_soc": 11})) is True


def test_battery_write_is_not_claimed_applied_when_verification_is_unreadable() -> None:
    """An unverified write is inconclusive and must not be duplicated."""
    session = FakeSession(
        _read_job(1, "k_1", {"reserve_soc": 10})
        + _async_write_job()
        + [{"status": "1", "message": "failed", "data": None}] * 3  # never readable
    )
    api = HoymilesAPI(session, "user@example.com", "secret")
    api._token = "token"
    api._token_expires_at = 9999999999

    assert asyncio.run(api.set_battery_mode("123", 1)) is False

@pytest.mark.parametrize('kind', ['battery', 'relay'])
@pytest.mark.parametrize('failure', ['timeout', 'transport', 'pending', 'expired_job'])
def test_settings_transient_failure_preserves_cache(kind, failure):
    from unittest.mock import AsyncMock
    import aiohttp
    data = load_integration_module('data')
    api = HoymilesAPI(FakeSession([]), 'example', 'example')
    api._token = 'synthetic'
    api._token_expires_at = 9999999999
    api._ensure_authenticated = AsyncMock()
    if failure in ('timeout', 'transport'):
        error = TimeoutError() if failure == 'timeout' else aiohttp.ClientConnectionError()
        api._submit_battery_settings_command = AsyncMock(side_effect=error)
    else:
        api._submit_battery_settings_command = AsyncMock(return_value={
            'status': '0' if failure == 'pending' else 'timeout',
            'message': 'success' if failure == 'pending' else 'Timed out',
            'data': {'code': 2},
        })
    async def optional_read():
        try:
            return await getattr(api, f'get_{kind}_settings')('1')
        except hoymiles_api_module.SettingsReadError:
            return None
    result = asyncio.run(optional_read())
    assert result is None
    previous = {f'{kind}_settings': {'readable': True, 'writable': True, 'data': {'mode': 1}}}
    assert data.merge_control_settings(previous, None, None)[f'{kind}_settings'] == previous[f'{kind}_settings']


@pytest.mark.parametrize('kind', ['battery', 'relay'])
def test_settings_denial_still_revokes_cached_permissions(kind):
    from unittest.mock import AsyncMock
    data = load_integration_module('data')
    api = HoymilesAPI(FakeSession([]), 'example', 'example')
    api._ensure_authenticated = AsyncMock()
    api._submit_battery_settings_command = AsyncMock(return_value={
        'status': '3', 'message': 'No Permission.', 'data': {'code': 2},
    })
    result = asyncio.run(getattr(api, f'get_{kind}_settings')('1'))
    previous = {f'{kind}_settings': {'readable': True, 'writable': True}}
    merged = data.merge_control_settings(previous, result if kind == 'battery' else None,
                                        result if kind == 'relay' else None)
    assert not merged[f'{kind}_settings']['writable']


def test_settings_reads_serialize_the_complete_job():
    from unittest.mock import AsyncMock
    api = HoymilesAPI(FakeSession([]), 'example', 'example')
    api._ensure_authenticated = AsyncMock()
    async def run():
        active = 0
        peak = 0
        async def submit(*args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return {'status': '0', 'message': 'success', 'data': 'synthetic-job'}
        async def resolve(*args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return {'status': '0', 'message': 'success', 'data': {'code': 0, 'data': {'mode': 1, 'data': {}}}}
        api._submit_battery_settings_command = submit
        api._resolve_battery_settings_command = resolve
        results = await asyncio.gather(api.get_battery_settings('1'), api.get_relay_settings('1'))
        assert all(item['readable'] for item in results)
        assert peak == 1
    asyncio.run(run())


def test_write_verification_retries_transient_reads_without_duplicate_write():
    from unittest.mock import AsyncMock
    api = HoymilesAPI(FakeSession([]), 'example', 'example')
    api.get_battery_settings = AsyncMock(side_effect=[
        hoymiles_api_module.SettingsReadError('pending'),
        hoymiles_api_module.SettingsReadError('timeout'),
        hoymiles_api_module.SettingsReadError('timeout'),
    ])
    assert asyncio.run(api._verify_battery_mode_applied('1', 1, {})) is None
    assert api.get_battery_settings.await_count == 3
    assert api._session.requests == []


@pytest.mark.parametrize('failure_kind', ['connection', 'timeout', 'json'])
def test_transient_login_error_is_safe_and_recoverable(failure_kind, caplog):
    import aiohttp
    import json
    import logging
    marker = 'SYNTHETIC_SENSITIVE_MARKER'
    failure = {'connection': aiohttp.ClientConnectionError(marker),
               'timeout': TimeoutError(marker),
               'json': json.JSONDecodeError(marker, marker, 0)}[failure_kind]
    session = FakeSession([failure, {'status': '0', 'message': 'success', 'data': {'token': 'synthetic-token'}}])
    api = HoymilesAPI(session, 'example@example.test', 'synthetic-password')
    with caplog.at_level(logging.DEBUG), pytest.raises(hoymiles_api_module.HoymilesConnectionError) as result:
        asyncio.run(api.authenticate(auth_mode='legacy_v0'))
    assert marker not in str(result.value)
    assert marker not in api.last_auth_attempt_summary
    assert marker not in repr(api.last_auth_attempts)
    assert marker not in caplog.text
    assert api.last_auth_error_key == 'cannot_connect'
    assert asyncio.run(api.authenticate(auth_mode='legacy_v0'))


def test_successful_profile_wins_over_other_profile_outage():
    from unittest.mock import AsyncMock
    api = HoymilesAPI(FakeSession([]), 'example@example.test', 'synthetic-password')
    api._build_auth_attempts = lambda mode: [('web_v3', 'web'), ('installer_v3', 'installer')]
    api._authenticate_v3 = AsyncMock(side_effect=[
        auth_module.AuthAttempt('web_v3', 'web', False, connection_error=True),
        auth_module.AuthAttempt('installer_v3', 'installer', True, token='synthetic-token'),
    ])
    assert asyncio.run(api.authenticate())


def test_real_credential_rejection_still_returns_false():
    api = HoymilesAPI(FakeSession([{'status': '1', 'message': 'Invalid credentials'}]),
                      'example@example.test', 'synthetic-password')
    assert not asyncio.run(api.authenticate(auth_mode='legacy_v0'))
    assert api.last_auth_error_key == 'invalid_auth'


def test_incomplete_battery_readback_does_not_confirm_or_repeat_write():
    from unittest.mock import AsyncMock
    api = HoymilesAPI(FakeSession([]), 'example', 'example')
    api._write_battery_mode_payload = AsyncMock(return_value=True)
    api.set_battery_config_direct = AsyncMock(return_value=True)
    api.get_battery_settings = AsyncMock(return_value={
        'readable': True, 'writable': True, 'data': {'mode': 1},
        'mode_settings': {1: {}},
    })
    assert asyncio.run(api.apply_battery_mode_payload('1', 1, {'reserve_soc': 20})) is False
    api.set_battery_config_direct.assert_not_awaited()
    api.get_battery_settings.return_value['mode_settings'][1]['reserve_soc'] = 20
    assert asyncio.run(api.apply_battery_mode_payload('1', 1, {'reserve_soc': 20})) is True


def test_auto_login_stops_at_first_success():
    """A later profile must never open a second session after success."""
    session = FakeSession([
        {"status": "0", "message": "success", "data": {"a": None, "n": "nonce"}},
        {"status": "0", "message": "success", "data": {"token": "synthetic"}},
        *[{"status": "1", "message": "version is low"} for _ in range(3)],
    ])
    api = HoymilesAPI(session, "user@example.test", "synthetic")

    assert asyncio.run(api.authenticate())
    assert len(session.requests) == 2
    assert [attempt.method for attempt in api.last_auth_attempts] == ["web_v3"]
    assert api.last_auth_error_key is None


def test_rejected_login_only_reports_normalized_results(caplog):
    """Distinguish a profile-specific version gate without logging the response."""
    marker = "SYNTHETIC_ECHO"
    session = FakeSession([
        {"status": "1", "message": "Invalid credentials"},
        {"status": marker, "message": f"Your app version is low. {marker}"},
        {"status": "1", "message": "Invalid credentials"},
        {"status": "1", "message": "Invalid credentials"},
    ])
    api = HoymilesAPI(session, "user@example.test", "synthetic")

    assert not asyncio.run(api.authenticate())
    assert api.last_auth_error_key == AUTH_ERROR_APP_UPDATE_REQUIRED
    assert "installer_v3" in api.last_auth_attempt_summary
    assert AUTH_ERROR_APP_UPDATE_REQUIRED in api.last_auth_attempt_summary
    assert "invalid_auth" in api.last_auth_attempt_summary
    assert marker not in api.last_auth_attempt_summary
    assert marker not in repr(api.last_auth_attempts)
    assert marker not in caplog.text


def test_relay_requires_permission_and_durable_storage_before_disable():
    from unittest.mock import AsyncMock

    api = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
    settings = {"readable": True, "writable": False, "data": {"mode": 2, "data": {}}}
    api.get_relay_settings = AsyncMock(return_value=settings)
    api._write_relay_payload = AsyncMock()
    save = AsyncMock(side_effect=OSError("synthetic storage failure"))
    assert not asyncio.run(api.set_relay_enabled("123", False, save_payload=save))
    save.assert_not_awaited()
    settings["writable"] = True
    assert not asyncio.run(api.set_relay_enabled("123", False))
    with pytest.raises(OSError):
        asyncio.run(api.set_relay_enabled("123", False, save_payload=save))
    api._write_relay_payload.assert_not_awaited()


@pytest.mark.parametrize("kind", ["battery", "relay"])
@pytest.mark.parametrize("level", ["outer", "job", "settings"])
def test_explicit_control_write_denial_survives_successful_read(kind, level):
    api = HoymilesAPI(FakeSession([]), "sample@example.test", "synthetic")
    payload = {"mode": 1, "data": {"k_1": {"reserve_soc": 12}}}
    job = {"code": 0, "data": payload}
    response = {"status": "0", "message": "success", "data": job}
    {"outer": response, "job": job, "settings": payload}[level]["writable"] = False
    result = getattr(api, f"_parse_{kind}_settings_response")(response)
    assert result["readable"] is True
    assert result["writable"] is False
