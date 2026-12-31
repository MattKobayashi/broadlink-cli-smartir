import ipaddress
import json
import logging
import os
import sys
import time

import broadlink
import questionary
from broadlink.exceptions import BroadlinkException, NetworkTimeoutError

from climate import ClimateDevice
from fan import FanDevice
from helpers import CommandsEncoding, DeviceType, parse_comma_separated
from light import LightDevice
from media import MediaDevice


def getLogger():
    configLogLevel = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=logging._nameToLevel[configLogLevel])
    return logging.getLogger(__name__)


def validateIpAddress(value: str) -> bool | str:
    try:
        ipaddress.ip_address(value.strip())
        return True
    except ValueError:
        return "Please enter a valid IP address."


def validateAndAuthDevice(device: broadlink.Device) -> broadlink.Device:
    # Currently only support RM4 Pro + RM4 Mini
    if "rm4" not in device.model.lower():
        print(f"Invalid Device - {device.model} is not supported")
        sys.exit()

    device.auth()
    return device


def scanDevices() -> list[broadlink.Device]:
    print("Scanning for devices...\n")
    try:
        return list(broadlink.xdiscover())
    except OSError as err:
        print(f"Device scan failed: {err}")
        return []


def promptAndConnectByIp() -> broadlink.Device:
    while True:
        ip = questionary.text(
            "Enter Broadlink Device IP Address", validate=validateIpAddress
        ).ask()
        if not ip:
            sys.exit()
        ip = ip.strip()

        print(f"Connecting to {ip}...\n")
        try:
            device = broadlink.hello(ip)
        except (NetworkTimeoutError, BroadlinkException, OSError) as err:
            print(f"Could not connect to {ip}: {err}")
            retry = questionary.confirm("Try another IP address?", default=True).ask()
            if not retry:
                sys.exit()
            continue

        return validateAndAuthDevice(device)


def showAndSelectDevice(devices: list[broadlink.Device]) -> broadlink.Device:
    # Build hashmap of deviceIp to device
    deviceIpToDevice = {}
    deviceHosts = []
    for device in devices:
        deviceIpToDevice[device.host[0]] = device
        deviceHosts.append(device.host[0])

    selectedDeviceIp = questionary.select("Select Device", choices=deviceHosts).ask()

    # Fetch the device from the hashmap
    device = deviceIpToDevice[selectedDeviceIp]
    return validateAndAuthDevice(device)


def discoverOrSelectDevice() -> broadlink.Device:
    method = questionary.select(
        "How would you like to find your Broadlink device?",
        choices=[
            "Scan local network",
            "Enter device IP address",
        ],
    ).ask()

    if method == "Enter device IP address":
        return promptAndConnectByIp()

    devices = scanDevices()
    if len(devices) == 0:
        print("No devices found")
        if questionary.confirm(
            "Would you like to enter a device IP address directly?", default=True
        ).ask():
            return promptAndConnectByIp()
        sys.exit()

    return showAndSelectDevice(devices)


def selectDeviceType() -> DeviceType:
    selectedDeviceType = questionary.select(
        "Select Device Type", choices=[deviceType.name for deviceType in DeviceType]
    ).ask()
    return selectedDeviceType


def promptManufacturer():
    manufacturer = questionary.text("Enter Manufacturer").ask()
    return manufacturer


def promptSupportedModels():
    supportedModels = questionary.text(
        "Enter Supported Models Number / Names (comma separated)"
    ).ask()
    return parse_comma_separated(supportedModels)


def promptCommandsEncoding() -> str:
    return questionary.select(
        "Select Commands Encoding (Default is Base64)",
        choices=[encoding.value for encoding in CommandsEncoding],
    ).ask()


def saveConfig(config: dict, deviceType: str):
    # Create the out folder if it doesn't exist
    if not os.path.exists("./out"):
        os.makedirs("./out")

    manufacturer = config["manufacturer"]
    fileName = f"./out/{deviceType}-{manufacturer}-{time.time()}.json"
    with open(fileName, "w") as f:
        json.dump(config, f, indent=4)


def main():
    logger = getLogger()
    device = discoverOrSelectDevice()
    deviceType = selectDeviceType()

    manufacturer = promptManufacturer()
    supportedModels = promptSupportedModels()
    commandsEncoding = promptCommandsEncoding()

    # Call the appropriate device class to learn
    if deviceType == DeviceType.CLIMATE.name:
        climate = ClimateDevice(
            device, manufacturer, supportedModels, logger, commandsEncoding
        )
        outputConfig = climate.learn()

    if deviceType == DeviceType.FAN.name:
        fan = FanDevice(device, manufacturer, supportedModels, logger, commandsEncoding)
        outputConfig = fan.learn()

    if deviceType == DeviceType.MEDIA.name:
        media = MediaDevice(
            device, manufacturer, supportedModels, logger, commandsEncoding
        )
        outputConfig = media.learn()

    if deviceType == DeviceType.LIGHT.name:
        light = LightDevice(
            device, manufacturer, supportedModels, logger, commandsEncoding
        )
        outputConfig = light.learn()

    # Save the output file
    saveConfig(outputConfig, deviceType)
    print("Finished - Config saved to ./out directory\n")


if __name__ == "__main__":
    main()
