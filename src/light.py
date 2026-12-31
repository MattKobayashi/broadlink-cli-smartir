import json
import logging
from enum import Enum

import broadlink
import questionary

from helpers import (
    CommandsEncoding,
    learn_command,
    parse_comma_separated,
    validateIntList,
)


class LightCommands(Enum):
    ON = "on"
    OFF = "off"
    BRIGHTEN = "brighten"
    DIM = "dim"
    WARMER = "warmer"
    COLDER = "colder"
    NIGHT = "night"


class LightDevice:
    def __init__(
        self,
        device: broadlink.rm4pro | broadlink.rm4mini,
        manufacturer: str,
        supportedModels: list[str],
        logger: logging.Logger,
        commandsEncoding: str = CommandsEncoding.BASE64.value,
    ):
        self.device = device
        self.commandsEncoding = commandsEncoding
        self.brightness = self._promptBrightness()
        self.colorTemperature = self._promptColorTemperature()
        self.selectedCommands = self._promptLightCommands()
        self.logger = logger
        self.outputConfig = self._buildBaseOutputConfig(manufacturer, supportedModels)

    def _promptBrightness(self) -> list[int]:
        raw = questionary.text(
            "Enter brightness levels (1-255, comma separated, leave blank if unsupported)",
            validate=lambda v: validateIntList(v, min_val=1, max_val=255),
        ).ask()
        return sorted(int(item) for item in parse_comma_separated(raw))

    def _promptColorTemperature(self) -> list[int]:
        raw = questionary.text(
            "Enter color temperature levels in Kelvin (comma separated, leave blank if unsupported)",
            validate=lambda v: validateIntList(v, min_val=1),
        ).ask()
        return sorted(int(item) for item in parse_comma_separated(raw))

    def _promptLightCommands(self) -> list[str]:
        default_checked = {LightCommands.ON.value, LightCommands.OFF.value}
        if self.brightness:
            default_checked.update(
                {LightCommands.BRIGHTEN.value, LightCommands.DIM.value}
            )
        if self.colorTemperature:
            default_checked.update(
                {LightCommands.WARMER.value, LightCommands.COLDER.value}
            )

        choices = [
            questionary.Choice(
                title=command.value,
                value=command.value,
                checked=command.value in default_checked,
            )
            for command in LightCommands
        ]
        return questionary.checkbox(
            "Select Supported Light Commands (relative controls for brightness/color temperature)",
            choices=choices,
        ).ask()

    def _buildBaseOutputConfig(self, manufacturer: str, supportedModels: list[str]):
        outputConfig = {}
        outputConfig["manufacturer"] = manufacturer
        outputConfig["supportedModels"] = supportedModels
        outputConfig["supportedController"] = "Broadlink"
        outputConfig["commandsEncoding"] = self.commandsEncoding
        outputConfig["brightness"] = self.brightness
        outputConfig["colorTemperature"] = self.colorTemperature
        outputConfig["commands"] = {}

        for command in self.selectedCommands:
            outputConfig["commands"][command] = ""

        return outputConfig

    def _learnCommand(self, key: str):
        label = f"Learning {key.upper()} - Point the remote to the device and press the button"
        command = learn_command(self.device, label, self.commandsEncoding)
        self.outputConfig["commands"][key] = command

    def learn(self):
        print(
            "\nYou will now be prompted to press the corresponding button on the remote for each command\n"
        )

        for command in self.selectedCommands:
            self._learnCommand(command)
            self.logger.debug(json.dumps(self.outputConfig, indent=4))

        return self.outputConfig
