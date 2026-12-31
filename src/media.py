import json
import logging
from enum import Enum

import broadlink
import questionary

from helpers import CommandsEncoding, learn_command, parse_comma_separated


class MediaCommands(Enum):
    OFF = "off"
    ON = "on"
    PREVIOUS_CHANNEL = "previousChannel"
    NEXT_CHANNEL = "nextChannel"
    VOLUME_UP = "volumeUp"
    VOLUME_DOWN = "volumeDown"
    MUTE = "mute"


class MediaDevice:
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
        self.selectedCommands = self._promptMediaCommands()
        self.sources = self._promptMediaSources()
        if self._promptIncludeChannelDigits():
            for digit in range(10):
                channelName = f"Channel {digit}"
                if channelName not in self.sources:
                    self.sources.append(channelName)
        self.logger = logger
        self.outputConfig = self._buildBaseOutputConfig(manufacturer, supportedModels)

    def _promptMediaCommands(self) -> list[str]:
        choices = [
            questionary.Choice(title=command.value, value=command.value, checked=True)
            for command in MediaCommands
        ]
        return questionary.checkbox(
            "Select Supported Media Commands (omit unsupported commands)",
            choices=choices,
        ).ask()

    def _promptMediaSources(self) -> list[str]:
        mediaSources = questionary.text(
            "Enter Media Source names (comma separated, leave blank if unsupported)"
        ).ask()
        return parse_comma_separated(mediaSources)

    def _promptIncludeChannelDigits(self) -> bool:
        return questionary.confirm(
            "Include numeric channel digit sources (Channel 0 through Channel 9)?",
            default=False,
        ).ask()

    def _buildBaseOutputConfig(self, manufacturer: str, supportedModels: list[str]):
        # Build the base output config
        outputConfig = {}
        outputConfig["manufacturer"] = manufacturer
        outputConfig["supportedModels"] = supportedModels
        outputConfig["supportedController"] = "Broadlink"
        outputConfig["commandsEncoding"] = self.commandsEncoding
        outputConfig["commands"] = {}

        # Build the base config for each selected Media Command
        for command in self.selectedCommands:
            outputConfig["commands"][command] = ""

        # Build the base config for each source (if any)
        if self.sources:
            outputConfig["commands"]["sources"] = {}
            for source in self.sources:
                outputConfig["commands"]["sources"][source] = ""

        return outputConfig

    def _learnCommand(self, key: str, nestedKey: str | None):
        if key and nestedKey:
            label = f"Learning {key.upper()} {nestedKey.upper()} - Point the remote to the device and press the button"
        else:
            label = f"Learning {key.upper()} - Point the remote to the device and press the button"

        command = learn_command(self.device, label, self.commandsEncoding)
        self._writeCommandToConfig(command, key, nestedKey)

    def _writeCommandToConfig(
        self, command: str | list[str], key: str, nestedKey: str | None
    ):
        if key and nestedKey:
            self.outputConfig["commands"][key][nestedKey] = command
        elif key:
            self.outputConfig["commands"][key] = command

    def learn(self):
        # Learn the selected media commands
        for command in self.selectedCommands:
            self._learnCommand(command, None)
            self.logger.debug(json.dumps(self.outputConfig, indent=4))

        # Learn the sources
        for source in self.sources:
            self._learnCommand("sources", source)
            self.logger.debug(json.dumps(self.outputConfig, indent=4))

        return self.outputConfig
