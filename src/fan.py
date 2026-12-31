import json
import logging
from enum import Enum

import broadlink
import questionary

from helpers import CommandsEncoding, learn_command


class FanOperationModes(Enum):
    OFF = "off"
    OSCILLATE = "oscillate"
    DEFAULT = "default"
    FORWARD = "forward"
    REVERSE = "reverse"


class FanOperationHelper(Enum):
    ONE_DIRECTION = "one_direction"
    FORWARD_REVERSE = "forward_reverse"


class FanSpeedModes(Enum):
    LEVEL1 = "level1"
    LEVEL2 = "level2"
    LEVEL3 = "level3"
    LEVEL4 = "level4"
    LEVEL5 = "level5"
    LEVEL6 = "level6"
    LEVEL7 = "level7"
    LEVEL8 = "level8"
    LEVEL9 = "level9"
    LEVEL10 = "level10"


class FanDevice:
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
        self.operationModes = self._promptOperationModes()
        self.fanModes = self._promptFanModes()
        self.includeOscillate = self._promptOscillate()
        self.logger = logger
        self.outputConfig = self._buildBaseOutputConfig(manufacturer, supportedModels)

    def _promptOperationModes(self):
        operationModes = [operationMode.value for operationMode in FanOperationHelper]

        selectedOperationModes = questionary.select(
            "Select Operation Modes (Most fans are one direction)",
            choices=operationModes,
        ).ask()

        if selectedOperationModes == FanOperationHelper.ONE_DIRECTION.value:
            return [FanOperationModes.DEFAULT.value]
        else:
            return [FanOperationModes.FORWARD.value, FanOperationModes.REVERSE.value]

    def _promptFanModes(self):
        selectedFanModes = questionary.checkbox(
            "Select Fan Modes (Number of speeds supported)",
            choices=[fanMode.value for fanMode in FanSpeedModes],
        ).ask()

        return selectedFanModes

    def _promptOscillate(self) -> bool:
        return questionary.confirm(
            'Include optional "oscillate" command?',
            default=False,
        ).ask()

    def _buildBaseOutputConfig(self, manufacturer: str, supportedModels: list[str]):
        # Build the base output config
        outputConfig = {}
        outputConfig["manufacturer"] = manufacturer
        outputConfig["supportedModels"] = supportedModels
        outputConfig["supportedController"] = "Broadlink"
        outputConfig["commandsEncoding"] = self.commandsEncoding
        outputConfig["speed"] = self.fanModes
        outputConfig["commands"] = {}

        if self.includeOscillate:
            outputConfig["commands"][FanOperationModes.OSCILLATE.value] = ""

        # Build the base config for each operation mode
        for operationMode in self.operationModes:
            outputConfig["commands"][operationMode] = {}
            for fanMode in self.fanModes:
                outputConfig["commands"][operationMode][fanMode] = ""

        return outputConfig

    def _learnCommand(self, operationMode: str, fanMode: str | None):
        if operationMode and fanMode:
            if operationMode == FanOperationModes.DEFAULT.value:
                label = f"Learning Speed {fanMode.upper()}"
            else:
                label = f"Learning {operationMode.upper()} Speed {fanMode.upper()}"
        else:
            label = f"Learning {operationMode.upper()}"

        command = learn_command(self.device, label, self.commandsEncoding)
        self._writeCommandToConfig(command, operationMode, fanMode)

    def _writeCommandToConfig(
        self, command: str | list[str], operationMode: str, fanMode: str | None
    ):
        if operationMode and fanMode:
            self.outputConfig["commands"][operationMode][fanMode] = command
        elif operationMode:
            self.outputConfig["commands"][operationMode] = command

    def learn(self):
        print(
            "\nYou will now be prompted to press the corresponding button on the remote for each command\n"
        )

        # Learn the OFF Command
        self._learnCommand(FanOperationModes.OFF.value, None)
        self.logger.debug(json.dumps(self.outputConfig, indent=4))

        # Learn the optional OSCILLATE Command
        if self.includeOscillate:
            self._learnCommand(FanOperationModes.OSCILLATE.value, None)
            self.logger.debug(json.dumps(self.outputConfig, indent=4))

        for operationMode in self.operationModes:
            for fanMode in self.fanModes:
                self._learnCommand(operationMode, fanMode)
                self.logger.debug(json.dumps(self.outputConfig, indent=4))

        return self.outputConfig
