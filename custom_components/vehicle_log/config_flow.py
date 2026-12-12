"""Config flow: single instance, no fields. Options: the Claude Code CLI for AI refuels."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .ai_refuel import executable
from .const import (
    CONF_CLAUDE_MODEL,
    CONF_CLAUDE_PATH,
    CONF_CLAUDE_TOKEN,
    DEFAULT_CLAUDE_MODEL,
    DEFAULT_CLAUDE_PATH,
    DOMAIN,
)


class VehicleLogConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        await self.async_set_unique_id(DOMAIN)
        if user_input is not None:
            return self.async_create_entry(title="Vehicle Log", data={})
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return VehicleLogOptionsFlow()


class VehicleLogOptionsFlow(OptionsFlow):
    """Claude Code settings. An empty path turns AI refuels off."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = dict(self.config_entry.options)
        if user_input is not None:
            values = {
                CONF_CLAUDE_PATH: (user_input.get(CONF_CLAUDE_PATH) or "").strip(),
                CONF_CLAUDE_TOKEN: (user_input.get(CONF_CLAUDE_TOKEN) or "").strip(),
                CONF_CLAUDE_MODEL: (user_input.get(CONF_CLAUDE_MODEL) or "").strip()
                or DEFAULT_CLAUDE_MODEL,
            }
            path = values[CONF_CLAUDE_PATH]
            if path and not await self.hass.async_add_executor_job(executable, path):
                errors[CONF_CLAUDE_PATH] = "not_executable"
            else:
                return self.async_create_entry(data=values)
            current = values

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_CLAUDE_PATH,
                    default=current.get(CONF_CLAUDE_PATH, DEFAULT_CLAUDE_PATH),
                ): TextSelector(),
                vol.Optional(
                    CONF_CLAUDE_TOKEN,
                    default=current.get(CONF_CLAUDE_TOKEN, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Optional(
                    CONF_CLAUDE_MODEL,
                    default=current.get(CONF_CLAUDE_MODEL, DEFAULT_CLAUDE_MODEL),
                ): TextSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
