import base64
import time
from enum import Enum

import broadlink
from broadlink.exceptions import ReadError, StorageError


class DeviceType(Enum):
    CLIMATE = 1
    MEDIA = 2
    FAN = 3
    LIGHT = 4


class CommandsEncoding(Enum):
    BASE64 = "Base64"
    HEX = "Hex"


def parse_comma_separated(value: str) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def format_number(value: float) -> int | float:
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def encode_broadlink_data(
    data: bytes, encoding: str = CommandsEncoding.BASE64.value
) -> str:
    raw = bytes(bytearray(data))
    if encoding == CommandsEncoding.HEX.value:
        return raw.hex()
    return base64.b64encode(raw).decode("utf-8")


def decode_broadlink_data(
    command: str, encoding: str = CommandsEncoding.BASE64.value
) -> bytes:
    if encoding == CommandsEncoding.HEX.value:
        return bytes.fromhex(command)
    return base64.b64decode(command)


def async_learn(
    device: broadlink.Device, encoding: str = CommandsEncoding.BASE64.value
) -> str:
    device.enter_learning()
    start = time.time()
    TIMEOUT = 600
    data = None
    while time.time() - start < TIMEOUT:
        time.sleep(1)
        try:
            data = device.check_data()
        except (ReadError, StorageError):
            continue
        else:
            break

    if data is None:
        raise TimeoutError("Timed out waiting for IR/RF command.")

    return encode_broadlink_data(data, encoding)


def learn_command(
    device: broadlink.Device,
    label: str,
    encoding: str = CommandsEncoding.BASE64.value,
) -> str | list[str]:
    packets: list[str] = []
    while True:
        print(label)
        command = async_learn(device, encoding)
        choice = (
            input(
                f"Press Enter or Y to confirm, N to relearn, or A to add another packet to sequence - {command}\n"
            )
            .strip()
            .lower()
        )

        if choice == "a":
            packets.append(command)
            print("Packet added. Learning next packet in sequence...")
            continue
        elif choice == "y" or choice == "":
            packets.append(command)
            return packets[0] if len(packets) == 1 else packets
        else:
            continue


def validateNumber(value: str):
    try:
        float(value)
        return True
    except ValueError:
        return "Please enter a valid number."


def validateIntList(value: str, min_val: int | None = None, max_val: int | None = None):
    items = parse_comma_separated(value)
    if not items:
        return True

    for item in items:
        try:
            num = int(item)
        except ValueError:
            return f"Invalid integer value: '{item}'."
        if min_val is not None and num < min_val:
            return f"Value {num} must be at least {min_val}."
        if max_val is not None and num > max_val:
            return f"Value {num} must be at most {max_val}."
    return True
