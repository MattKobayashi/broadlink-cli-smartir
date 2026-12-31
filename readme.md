# Broadlink CLI - SmartIR

Use your Broadlink RM4 Pro and RM4 Mini to easily learn codes to control Climate, Fan, Media and Light devices. Easily be walked through the process of learning each of the codes, while getting a json output that is compatible with [SmartIR](https://github.com/smartHomeHub/SmartIR) & [Home Assistant](https://www.home-assistant.io/).

Supports SmartIR codebook JSON format fields for Broadlink devices:
- `Base64` (without `b64:` prefix) and `Hex` encodings, plus multi-packet command sequences (press `A` during confirmation to append another packet)
- **Climate**: `minTemperature`, `maxTemperature`, `precision`, `operationModes` (including `auto`), `fanModes`, optional `swingModes`, `commands.off`, and optional `commands.on`
- **Fan**: `speed`, `commands.off`, `commands.default` or `commands.forward`/`commands.reverse`, and optional `commands.oscillate`
- **Media player**: selectable optional commands (`on`, `off`, `volumeUp`, `volumeDown`, `mute`, `nextChannel`, `previousChannel`), optional `sources`, and optional numeric channel digits (`Channel 0`–`Channel 9`)
- **Light**: `brightness` (1–255), `colorTemperature` (Kelvin), and selectable commands (`on`, `off`, `brighten`, `dim`, `warmer`, `colder`, `night`)

Check out the demo, you'll see how easy it is.

https://github.com/ericellb/Broadlink-CLI-SmartIR/assets/6540524/9cc76cf1-067a-4d1a-b1a2-269df2b7ded0


## Installation

```
pip3 install -r requirements.txt
```

## Usage

Run the following and follow along, I swear to you its easy!

```
python src/main.py
```

## Motivation & Inspiration

### Motivation

This tool is a replacement for [BroadlinkIRTools](https://github.com/keitetran/BroadlinkIRTools) or [broadlinkmanager-docker](https://github.com/t0mer/broadlinkmanager-docker) 

The first tool `BroadlinkIRTools` was broken at the time of creating this, as it would attempt to use `broadlink.learn` via Home Assistant to learn the codes. This has been deprecated and replaced with `remote.learn` this broke the tool completely, sad because it did exactly what I sought out to do here along with a UI...

The second tool is great, however you must learn one code at a time, then you must manually copy them to a json file and fill out a ton more info to make it compatible with SmartIR.


### Inspiration

Inspiration to make this came from the following
- https://github.com/mjg59/python-broadlink
- https://github.com/smartHomeHub/SmartIR
- https://github.com/keitetran/BroadlinkIRTools
- https://github.com/t0mer/broadlinkmanager-docker
