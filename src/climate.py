import json
import logging
from enum import Enum

import broadlink
import questionary

from helpers import (
    CommandsEncoding,
    decode_broadlink_data,
    encode_broadlink_data,
    format_number,
    learn_command,
    parse_comma_separated,
    validateNumber,
)
from smart_learn import (
    NO_TEMP_MODES,
    AnchorSample,
    ClimateState,
    SmartClimateModel,
    SmartLearnError,
    build_smart_model,
    select_verification_states,
)


class ClimateOperationModes(Enum):
    OFF = "off"
    ON = "on"
    COOL = "cool"
    HEAT = "heat"
    HEAT_COOL = "heat_cool"
    AUTO = "auto"
    FAN = "fan_only"
    DRY = "dry"


class ClimateFanModes(Enum):
    AUTO = "auto"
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


class ClimateDevice:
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
        self.tempMin = self._promptTemperature("Minimum")
        self.tempMax = self._promptTemperature("Maximum")
        self.precision = self._promptPrecision()
        self.operationModes = self._promptOperationModes()
        self.fanModes = self._promptFanModes()
        self.swingModes = self._promptSwingModes()
        self.includeOnCommand = self._promptIncludeOnCommand()
        self.logger = logger

        # Grab our temps with precision, and trim the ending .0's
        steps = round((self.tempMax - self.tempMin) / self.precision) + 1
        self.temps = [
            format_number(self.tempMin + self.precision * i) for i in range(steps)
        ]

        self.outputConfig = self._buildBaseOutputConfig(manufacturer, supportedModels)

    def _promptTemperature(self, minOrMax: str) -> int | float:
        temperature = questionary.text(
            f"Enter the {minOrMax} Temperature", validate=validateNumber
        ).ask()
        return format_number(float(temperature))

    def _promptPrecision(self) -> int | float:
        precision = questionary.select(
            "Select Precision (Default is 1)", choices=["1", "0.5"]
        ).ask()
        return format_number(float(precision))

    def _promptOperationModes(self) -> list[str]:
        # Remove OFF and ON from selectable operation modes; they are handled as top-level commands
        operationModes = [
            operationMode.value
            for operationMode in ClimateOperationModes
            if operationMode
            not in (ClimateOperationModes.OFF, ClimateOperationModes.ON)
        ]

        selectedOperationModes = questionary.checkbox(
            "Select Operation Modes", choices=operationModes
        ).ask()

        return selectedOperationModes

    def _promptFanModes(self) -> list[str]:
        selectedFanModes = questionary.checkbox(
            "Select Fan Modes (Number of speeds supported)",
            choices=[fanMode.value for fanMode in ClimateFanModes],
        ).ask()

        return selectedFanModes

    def _promptSwingModes(self) -> list[str]:
        swingModesInput = questionary.text(
            "Enter Swing Modes (comma separated, leave blank if unsupported)"
        ).ask()
        return parse_comma_separated(swingModesInput)

    def _promptIncludeOnCommand(self) -> bool:
        return questionary.confirm(
            'Include optional top-level "on" command (sent before operating commands)?',
            default=False,
        ).ask()

    def _promptLearningMode(self) -> str:
        return questionary.select(
            "Select learning mode",
            choices=[
                "Smart Learn (learn a few anchor commands & generate the rest)",
                "Standard (learn every command one by one)",
            ],
        ).ask()

    def _formatStateLabel(self, state: ClimateState) -> str:
        parts = [state.operation_mode.upper(), state.fan_mode.upper()]
        if state.swing_mode:
            parts.append(state.swing_mode.upper())
        if state.temp is not None:
            parts.append(f"{state.temp}°")
        return " ".join(parts)

    def _buildAnchorPlan(self) -> tuple[ClimateState, list[ClimateState]]:
        base_mode = next(
            (mode for mode in self.operationModes if mode not in NO_TEMP_MODES),
            self.operationModes[0],
        )
        base_fan = self.fanModes[0]
        base_swing = self.swingModes[0] if self.swingModes else None
        base_temp = (
            self.temps[0] if base_mode not in NO_TEMP_MODES and self.temps else None
        )

        base_state = ClimateState(base_mode, base_fan, base_swing, base_temp)
        anchors: list[ClimateState] = [base_state]

        def add_anchor(state: ClimateState):
            if state not in anchors:
                anchors.append(state)

        # Temperature anchors (min is baseline; add min+step and max)
        if base_mode not in NO_TEMP_MODES and len(self.temps) >= 2:
            if len(self.temps) >= 3:
                add_anchor(ClimateState(base_mode, base_fan, base_swing, self.temps[1]))
            add_anchor(ClimateState(base_mode, base_fan, base_swing, self.temps[-1]))

        # Fan mode anchors
        for fan_mode in self.fanModes[1:]:
            add_anchor(ClimateState(base_mode, fan_mode, base_swing, base_temp))

        # Operation mode anchors
        for op_mode in self.operationModes:
            if op_mode == base_mode:
                continue
            temp = None if op_mode in NO_TEMP_MODES else base_temp
            add_anchor(ClimateState(op_mode, base_fan, base_swing, temp))

        # Swing mode anchors
        for swing_mode in self.swingModes[1:]:
            add_anchor(ClimateState(base_mode, base_fan, swing_mode, base_temp))

        return base_state, anchors

    def _countStandardCommands(self) -> int:
        swings = len(self.swingModes) if self.swingModes else 1
        total = 0
        for op_mode in self.operationModes:
            temps_count = 1 if op_mode in NO_TEMP_MODES else len(self.temps)
            total += len(self.fanModes) * swings * temps_count
        return total

    def _confirmGeneratedCommands(
        self, model: SmartClimateModel, anchor_states: set[ClimateState]
    ) -> bool:
        test_states = select_verification_states(
            self.operationModes,
            self.fanModes,
            self.swingModes,
            self.temps,
            model.base_state,
            anchor_states,
        )
        if not test_states:
            print("\nNo extra non-anchor states to test.\n")
            return True

        print(
            "\nTesting generated commands on your AC before saving "
            "(point the Broadlink blaster at your AC):"
        )
        for state in test_states:
            label = self._formatStateLabel(state)
            raw = model.synthesize(
                state.operation_mode,
                state.fan_mode,
                state.swing_mode,
                state.temp,
            )
            send_now = questionary.confirm(
                f"Send test command for {label}?", default=True
            ).ask()
            if not send_now:
                continue

            self.device.send_data(raw)
            worked = questionary.confirm(
                f"Did the AC respond with {label}?", default=True
            ).ask()
            if not worked:
                return False

        return True

    def _populateFromModel(self, model: SmartClimateModel):
        for operationMode in self.operationModes:
            for fanMode in self.fanModes:
                if self.swingModes:
                    for swingMode in self.swingModes:
                        if operationMode in NO_TEMP_MODES:
                            raw = model.synthesize(
                                operationMode, fanMode, swingMode, None
                            )
                            cmd = encode_broadlink_data(raw, self.commandsEncoding)
                            for temp in self.temps:
                                self._writeCommandToConfig(
                                    cmd, operationMode, fanMode, temp, swingMode
                                )
                        else:
                            for temp in self.temps:
                                raw = model.synthesize(
                                    operationMode, fanMode, swingMode, temp
                                )
                                cmd = encode_broadlink_data(raw, self.commandsEncoding)
                                self._writeCommandToConfig(
                                    cmd, operationMode, fanMode, temp, swingMode
                                )
                else:
                    if operationMode in NO_TEMP_MODES:
                        raw = model.synthesize(operationMode, fanMode, None, None)
                        cmd = encode_broadlink_data(raw, self.commandsEncoding)
                        for temp in self.temps:
                            self._writeCommandToConfig(
                                cmd, operationMode, fanMode, temp
                            )
                    else:
                        for temp in self.temps:
                            raw = model.synthesize(operationMode, fanMode, None, temp)
                            cmd = encode_broadlink_data(raw, self.commandsEncoding)
                            self._writeCommandToConfig(
                                cmd, operationMode, fanMode, temp
                            )

    def _learnSmart(self) -> bool:
        """Attempt Smart Learn. Returns True if complete, False to fall back to standard."""
        base_state, anchors = self._buildAnchorPlan()
        standard_total = self._countStandardCommands()
        print(
            f"\nSmart Learn will capture {len(anchors)} anchor command(s) "
            f"instead of {standard_total} commands, then generate the rest.\n"
        )

        samples: list[AnchorSample] = []
        learned_cache: dict[ClimateState, str | list[str]] = {}

        for state in anchors:
            command = self._promptAndLearnCommand(
                state.operation_mode,
                state.fan_mode,
                state.temp,
                state.swing_mode,
            )
            learned_cache[state] = command
            if isinstance(command, list):
                print(
                    "\nSmart Learn only supports single-packet IR commands "
                    "(multi-packet sequence detected)."
                )
                self._learnedCache = learned_cache
                return False

            raw_bytes = decode_broadlink_data(command, self.commandsEncoding)
            samples.append(AnchorSample(state=state, raw_bytes=raw_bytes))

        try:
            model = build_smart_model(samples, base_state, self.temps, self.precision)
        except SmartLearnError as err:
            print(f"\nSmart Learn could not model this remote: {err}")
            self._learnedCache = learned_cache
            return False

        print("\nInferred IR model:")
        print(model.summary())

        if model.warnings:
            proceed = questionary.confirm(
                "Warnings were detected. Continue to test generated commands?",
                default=True,
            ).ask()
            if not proceed:
                self._learnedCache = learned_cache
                return False

        anchor_states = set(anchors)
        if not self._confirmGeneratedCommands(model, anchor_states):
            print("\nGenerated command verification failed.")
            self._learnedCache = learned_cache
            return False

        self._populateFromModel(model)
        self.logger.debug(json.dumps(self.outputConfig, indent=4))
        return True

    def _buildBaseOutputConfig(self, manufacturer: str, supportedModels: list[str]):
        # Build the base output config
        outputConfig = {}
        outputConfig["manufacturer"] = manufacturer
        outputConfig["supportedModels"] = supportedModels
        outputConfig["supportedController"] = "Broadlink"
        outputConfig["commandsEncoding"] = self.commandsEncoding
        outputConfig["minTemperature"] = self.tempMin
        outputConfig["maxTemperature"] = self.tempMax
        outputConfig["precision"] = self.precision
        outputConfig["operationModes"] = self.operationModes
        outputConfig["fanModes"] = self.fanModes
        if self.swingModes:
            outputConfig["swingModes"] = self.swingModes
        outputConfig["commands"] = {}

        # Build the base config for each operation mode
        for operationMode in self.operationModes:
            outputConfig["commands"][operationMode] = {}
            for fanMode in self.fanModes:
                outputConfig["commands"][operationMode][fanMode] = {}
                if self.swingModes:
                    for swingMode in self.swingModes:
                        outputConfig["commands"][operationMode][fanMode][swingMode] = {}
                        for temp in self.temps:
                            outputConfig["commands"][operationMode][fanMode][swingMode][
                                str(temp)
                            ] = ""
                else:
                    for temp in self.temps:
                        outputConfig["commands"][operationMode][fanMode][str(temp)] = ""

        return outputConfig

    def _promptAndLearnCommand(
        self,
        operationMode: str,
        fanMode: str | None,
        temp: float | None,
        swingMode: str | None = None,
    ) -> str | list[str]:
        parts = [operationMode.upper()]
        if fanMode:
            parts.append(fanMode.upper())
        if swingMode:
            parts.append(swingMode.upper())
        if temp is not None:
            parts.append(f"{temp}°")

        label = f"Learning {' '.join(parts)}"
        return learn_command(self.device, label, self.commandsEncoding)

    def _learnCommand(
        self,
        operationMode: str,
        fanMode: str | None,
        temp: float | None,
        swingMode: str | None = None,
    ):
        command = self._promptAndLearnCommand(operationMode, fanMode, temp, swingMode)
        self._writeCommandToConfig(command, operationMode, fanMode, temp, swingMode)

    def _learnCommandsForMode(
        self,
        operationMode: str,
        fanMode: str,
        swingMode: str | None = None,
        learned_cache: dict[ClimateState, str | list[str]] | None = None,
    ):
        cache = learned_cache or {}
        # Most ACs don't support temperature in fan_only or dry mode, so learn
        # once and reuse the command for every temperature key expected by SmartIR.
        if operationMode in NO_TEMP_MODES:
            state = ClimateState(operationMode, fanMode, swingMode, None)
            command = cache.get(state)
            if command is None:
                command = self._promptAndLearnCommand(
                    operationMode, fanMode, None, swingMode
                )
            for temp in self.temps:
                self._writeCommandToConfig(
                    command, operationMode, fanMode, temp, swingMode
                )
            self.logger.debug(json.dumps(self.outputConfig, indent=4))
            return

        for temp in self.temps:
            state = ClimateState(operationMode, fanMode, swingMode, temp)
            command = cache.get(state)
            if command is not None:
                self._writeCommandToConfig(
                    command, operationMode, fanMode, temp, swingMode
                )
            else:
                self._learnCommand(operationMode, fanMode, temp, swingMode)
            self.logger.debug(json.dumps(self.outputConfig, indent=4))

    def _learnStandard(
        self, learned_cache: dict[ClimateState, str | list[str]] | None = None
    ):
        for operationMode in self.operationModes:
            for fanMode in self.fanModes:
                if self.swingModes:
                    for swingMode in self.swingModes:
                        self._learnCommandsForMode(
                            operationMode, fanMode, swingMode, learned_cache
                        )
                else:
                    self._learnCommandsForMode(
                        operationMode, fanMode, learned_cache=learned_cache
                    )

    def _writeCommandToConfig(
        self,
        command: str | list[str],
        operationMode: str,
        fanMode: str | None,
        temp: float | None,
        swingMode: str | None = None,
    ):
        if operationMode and fanMode and swingMode and temp is not None:
            self.outputConfig["commands"][operationMode][fanMode][swingMode][
                str(temp)
            ] = command
        elif operationMode and fanMode and temp is not None:
            self.outputConfig["commands"][operationMode][fanMode][str(temp)] = command
        elif operationMode and fanMode:
            self.outputConfig["commands"][operationMode][fanMode] = command
        elif operationMode:
            self.outputConfig["commands"][operationMode] = command

    def learn(self):
        print(
            "\nYou will now be prompted to press the corresponding button on the remote for each command\n"
        )

        # Learn the OFF Command
        self._learnCommand(ClimateOperationModes.OFF.value, None, None)
        self.logger.debug(json.dumps(self.outputConfig, indent=4))

        # Learn the optional ON Command
        if self.includeOnCommand:
            self._learnCommand(ClimateOperationModes.ON.value, None, None)
            self.logger.debug(json.dumps(self.outputConfig, indent=4))

        # Choose Smart Learn or Standard learning
        if self.operationModes and self.fanModes:
            mode = self._promptLearningMode()
            if mode and mode.startswith("Smart Learn"):
                self._learnedCache: dict[ClimateState, str | list[str]] = {}
                if self._learnSmart():
                    return self.outputConfig

                fallback = questionary.confirm(
                    "Fall back to standard learning (reusing any already-captured commands)?",
                    default=True,
                ).ask()
                if not fallback:
                    raise SystemExit("Learning aborted.")
                self._learnStandard(self._learnedCache)
                return self.outputConfig

        # Learn each temperature at each fanMode, swingMode (if configured), and operationMode
        self._learnStandard()

        return self.outputConfig
