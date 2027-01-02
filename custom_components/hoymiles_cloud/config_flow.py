"""Config flow for Hoymiles Cloud integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.network import async_get_adapters
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .auth import AUTH_ERROR_NO_ACCESSIBLE_STATIONS, auth_error_to_config_error
from .const import (
    CONF_FAST_POLLING,
    DEFAULT_FAST_POLLING,
    AUTH_MODE_AUTO,
    AUTH_MODE_OPTIONS,
    CONF_APP_VERSION,
    CONF_AUTH_MODE,
    CONF_FETCH_ENERGY_FLOW,
    CONF_FETCH_EPS_PROFIT,
    CONF_FETCH_GRID_INDICATORS,
    CONF_LOCAL_ENDPOINTS,
    CONF_LOCAL_INTERVAL,
    DEFAULT_FETCH_ENERGY_FLOW,
    DEFAULT_FETCH_EPS_PROFIT,
    DEFAULT_FETCH_GRID_INDICATORS,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_LOCAL_INTERVAL,
    MIN_LOCAL_INTERVAL,
    DOMAIN,
)
from .hoymiles_api import HoymilesAPI
from .local_api import LocalDtsClient, LocalIdentityError, normalize_host
from .local_discovery import discover_dts, discovery_hosts, known_neighbors

_LOGGER = logging.getLogger(__name__)


class _LocalEntryUnavailable(Exception):
    """Local setup needs a loaded entry to verify the cloud inventory."""


def _build_user_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Return the config-flow schema for user credentials."""
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required(CONF_USERNAME, default=defaults.get(CONF_USERNAME, "")): str,
            vol.Required(CONF_PASSWORD): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
            vol.Required(
                CONF_AUTH_MODE,
                default=defaults.get(CONF_AUTH_MODE, AUTH_MODE_AUTO),
            ): vol.In(AUTH_MODE_OPTIONS),
            vol.Optional(
                CONF_APP_VERSION,
                default=defaults.get(CONF_APP_VERSION, ""),
            ): str,
        }
    )


class _LocalSetup:
    """Shared local configuration steps for new and existing accounts."""

    async def async_step_local_station(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        stations = self._local_stations()
        if user_input is not None:
            self._local_station = user_input["station"]
            return await self.async_step_local_host()
        return self.async_show_form(
            step_id="local_station",
            data_schema=vol.Schema({
                vol.Required("station", default=next(iter(stations))): vol.In(stations)
            }),
        )

    async def async_step_local_host(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        sid = self._local_station
        endpoints = dict(self._pending_options.get(CONF_LOCAL_ENDPOINTS, {}))
        previous_host = endpoints.get(sid, {}).get("host", "")
        host = previous_host
        errors = {}
        if user_input is not None:
            if user_input.get("skip_local"):
                return await self._finish_local_setup()
            if user_input.get("remove_local"):
                endpoints.pop(sid, None)
                return await self._save_local_endpoints(endpoints)
            host = user_input.get("host", "").strip()
            if host:
                try:
                    host = normalize_host(host)
                except ValueError:
                    errors["host"] = "local_invalid_host"
            if not errors:
                try:
                    inverter_sn = await self._async_local_inverter(sid)
                    if host:
                        endpoint = await LocalDtsClient(host).identify(inverter_sn)
                    else:
                        adapters = await async_get_adapters(self.hass)
                        neighbors = await self.hass.async_add_executor_job(known_neighbors)
                        found = await discover_dts(
                            discovery_hosts(adapters), inverter_sn, neighbors=neighbors,
                        )
                        if len(found) != 1:
                            errors["base"] = "local_multiple" if found else "local_not_found"
                        else:
                            endpoint = found[0]
                    if not errors:
                        endpoints[sid] = endpoint.as_options()
                        return await self._save_local_endpoints(endpoints)
                except _LocalEntryUnavailable:
                    errors["base"] = "local_entry_not_loaded"
                except LocalIdentityError:
                    errors["base"] = "local_identity"
                except Exception as err:
                    _LOGGER.debug("Could not verify local DTS configuration: %s", type(err).__name__)
                    errors["base"] = "local_cannot_connect"

        schema = {
            vol.Optional("host", default=host): str,
            vol.Optional("skip_local", default=False): bool,
        }
        if previous_host:
            schema[vol.Optional("remove_local", default=False)] = bool
        return self.async_show_form(
            step_id="local_host",
            data_schema=vol.Schema(schema),
            description_placeholders={"station": self._local_stations()[sid]},
            errors=errors,
        )

    async def _async_local_inverter(self, sid: str) -> str:
        # The station's DTU list can be empty for HYT. Match the inverter
        # inventory instead and reject station totals that would be partial.
        api = self._local_cloud_api()
        inverters = await api.get_inverters(sid)
        if len(inverters) != 1 or not str(inverters[0].get("model_no", "")).startswith("HYT-"):
            raise LocalIdentityError("Expected one HYT inverter in cloud inventory")
        microinverters = await api.get_microinverters_by_stations(sid)
        inventory = api.device_fetch_status.get(f"{sid}:microinverters", {})
        if microinverters or not inventory.get("ok") or inventory.get("count") != 0:
            raise LocalIdentityError("Could not verify a station without microinverters")
        return str(inverters[0].get("sn", ""))

    async def _save_local_endpoints(self, endpoints: dict[str, Any]) -> FlowResult:
        self._pending_options[CONF_LOCAL_ENDPOINTS] = endpoints
        return await self._finish_local_setup()


class ConfigFlow(_LocalSetup, config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Hoymiles Cloud."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the Hoymiles config flow."""
        self._pending_entry_data: dict[str, Any] | None = None
        self._pending_station_names: list[str] = []
        self._pending_username: str | None = None
        self._pending_options: dict[str, Any] = {
            CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
            CONF_FETCH_GRID_INDICATORS: DEFAULT_FETCH_GRID_INDICATORS,
            CONF_FETCH_ENERGY_FLOW: DEFAULT_FETCH_ENERGY_FLOW,
            CONF_FETCH_EPS_PROFIT: DEFAULT_FETCH_EPS_PROFIT,
        }

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """Get the options flow for this handler."""
        return OptionsFlowHandler(config_entry)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        schema = _build_user_schema(user_input)

        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

        username = user_input[CONF_USERNAME]
        password = user_input[CONF_PASSWORD]
        auth_mode = user_input.get(CONF_AUTH_MODE, AUTH_MODE_AUTO)
        app_version = user_input.get(CONF_APP_VERSION, "").strip() or None

        session = async_get_clientsession(self.hass)
        api = HoymilesAPI(session, username, password)
        api.configure_auth(auth_mode=auth_mode, app_version=app_version)

        try:
            authenticated = await api.authenticate()
            if not authenticated:
                _LOGGER.error(
                    "Hoymiles authentication rejected via %s: %s (%s)",
                    api.last_auth_attempt,
                    api.last_auth_error_key,
                    api.last_auth_attempt_summary,
                )
                errors["base"] = auth_error_to_config_error(api.last_auth_error_key)
                return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

            stations = await api.get_stations()
            if not stations:
                errors["base"] = AUTH_ERROR_NO_ACCESSIBLE_STATIONS
                return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

            station_metadata: dict[str, dict[str, Any]] = {}
            for station_id, station_name in stations.items():
                try:
                    details = await api.get_station_details(station_id)
                except Exception as err:
                    _LOGGER.debug("Failed to fetch station details during config flow: %s", err)
                    details = {}
                station_metadata[station_id] = {
                    "name": details.get("name") or station_name,
                    "timezone": details.get("timezone") or details.get("tz_name"),
                    "classify": details.get("classify"),
                }

            self._pending_entry_data = {
                CONF_USERNAME: username,
                CONF_PASSWORD: password,
                CONF_AUTH_MODE: auth_mode,
                "station_metadata": station_metadata,
            }
            if app_version:
                self._pending_entry_data[CONF_APP_VERSION] = app_version
            self._pending_station_names = [item["name"] for item in station_metadata.values()]
            self._pending_username = username
            self._setup_api = api
            return await self.async_step_confirm()

        except Exception as err:
            _LOGGER.error("Error connecting to Hoymiles API: %s", type(err).__name__)
            errors["base"] = "cannot_connect"
            return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Confirm the discovered stations before creating the entry."""
        if self._pending_entry_data is None or self._pending_username is None:
            return await self.async_step_user()

        if user_input is not None:
            if user_input.get("configure_local"):
                await self.async_set_unique_id(self._pending_username)
                self._abort_if_unique_id_configured()
                return await self.async_step_local_station()
            return await self._finish_local_setup()

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({vol.Optional("configure_local", default=False): bool}),
            description_placeholders={
                "stations": ", ".join(self._pending_station_names),
            },
        )

    def _local_stations(self) -> dict[str, str]:
        metadata = (self._pending_entry_data or {}).get("station_metadata", {})
        return {key: value["name"] for key, value in metadata.items()}

    def _local_cloud_api(self) -> HoymilesAPI:
        return self._setup_api

    async def _finish_local_setup(self) -> FlowResult:
        await self.async_set_unique_id(self._pending_username)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=self._pending_username,
            data=self._pending_entry_data,
            options=self._pending_options,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Prompt for replacement credentials for an existing account."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Validate the new credentials before updating the existing entry."""
        entry = self._reauth_entry
        if entry is None:
            return self.async_abort(reason="unknown")
        errors: dict[str, str] = {}
        defaults = {CONF_USERNAME: entry.data[CONF_USERNAME],
                    CONF_AUTH_MODE: entry.data.get(CONF_AUTH_MODE, AUTH_MODE_AUTO),
                    CONF_APP_VERSION: entry.data.get(CONF_APP_VERSION, "")}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            if username.casefold() != entry.data[CONF_USERNAME].casefold():
                errors["base"] = "account_mismatch"
                return self.async_show_form(
                    step_id="reauth_confirm",
                    data_schema=_build_user_schema(user_input),
                    errors=errors,
                )
            session = async_get_clientsession(self.hass)
            api = HoymilesAPI(session, username, user_input[CONF_PASSWORD])
            api.configure_auth(
                auth_mode=user_input.get(CONF_AUTH_MODE, AUTH_MODE_AUTO),
                app_version=user_input.get(CONF_APP_VERSION, "").strip() or None,
            )
            try:
                authenticated = await api.authenticate()
                if authenticated and not await api.get_stations():
                    errors["base"] = AUTH_ERROR_NO_ACCESSIBLE_STATIONS
                elif not authenticated:
                    errors["base"] = auth_error_to_config_error(api.last_auth_error_key)
            except Exception as err:
                _LOGGER.debug("Reauthentication failed: %s", type(err).__name__)
                errors["base"] = "cannot_connect"
            if not errors:
                for other in self.hass.config_entries.async_entries(DOMAIN):
                    if other.entry_id != entry.entry_id and (
                        other.unique_id or other.data.get(CONF_USERNAME, "")
                    ).casefold() == username.casefold():
                        errors["base"] = "already_configured"
                        break
            if not errors:
                data = dict(entry.data)
                data.update({CONF_USERNAME: username, CONF_PASSWORD: user_input[CONF_PASSWORD],
                             CONF_AUTH_MODE: user_input.get(CONF_AUTH_MODE, AUTH_MODE_AUTO)})
                app_version = user_input.get(CONF_APP_VERSION, "").strip()
                if app_version:
                    data[CONF_APP_VERSION] = app_version
                else:
                    data.pop(CONF_APP_VERSION, None)
                self.hass.config_entries.async_update_entry(entry, data=data)
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_build_user_schema(user_input or defaults),
            errors=errors,
        )


class OptionsFlowHandler(_LocalSetup, config_entries.OptionsFlow):
    """Handle options flow for Hoymiles Cloud."""

    def __init__(self, config_entry) -> None:
        """Initialize options flow."""
        self._entry = config_entry
        self._pending_options = dict(config_entry.options)

    def _local_stations(self) -> dict[str, str]:
        runtime = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id, {})
        return runtime.get("stations") or {
            key: value["name"]
            for key, value in self._entry.data.get("station_metadata", {}).items()
        }

    def _local_cloud_api(self) -> HoymilesAPI:
        runtime = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id, {})
        api = runtime.get("api")
        if api is None:
            raise _LocalEntryUnavailable
        return api

    async def _finish_local_setup(self) -> FlowResult:
        return self.async_create_entry(title="", data=self._pending_options)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Manage the options."""
        if user_input is not None:
            configure_local = user_input.get("configure_local")
            self._pending_options.update({
                key: value for key, value in user_input.items() if key != "configure_local"
            })
            if configure_local and self._local_stations():
                return await self.async_step_local_station()
            return await self._finish_local_setup()

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    **({vol.Optional("configure_local", default=False): bool} if self._local_stations() else {}),
                    vol.Required(
                        CONF_LOCAL_INTERVAL,
                        default=self._entry.options.get(CONF_LOCAL_INTERVAL, DEFAULT_LOCAL_INTERVAL),
                    ): vol.All(vol.Coerce(int), vol.Range(min=MIN_LOCAL_INTERVAL, max=3600)),
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=self._entry.options.get(
                            CONF_SCAN_INTERVAL,
                            DEFAULT_SCAN_INTERVAL,
                        ),
                    ): vol.All(vol.Coerce(int), vol.Range(min=30, max=3600)),
                    vol.Required(
                        CONF_FAST_POLLING,
                        default=self._entry.options.get(CONF_FAST_POLLING, DEFAULT_FAST_POLLING),
                    ): bool,
                    vol.Required(
                        CONF_FETCH_GRID_INDICATORS,
                        default=self._entry.options.get(
                            CONF_FETCH_GRID_INDICATORS,
                            DEFAULT_FETCH_GRID_INDICATORS,
                        ),
                    ): bool,
                    vol.Required(
                        CONF_FETCH_ENERGY_FLOW,
                        default=self._entry.options.get(
                            CONF_FETCH_ENERGY_FLOW,
                            DEFAULT_FETCH_ENERGY_FLOW,
                        ),
                    ): bool,
                    vol.Required(
                        CONF_FETCH_EPS_PROFIT,
                        default=self._entry.options.get(
                            CONF_FETCH_EPS_PROFIT,
                            DEFAULT_FETCH_EPS_PROFIT,
                        ),
                    ): bool,
                }
            ),
        )
