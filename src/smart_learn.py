from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median
from typing import Literal

# Broadlink IR timing unit: 1 tick = 269 / 8192 ms (~32.8369 us)
BROADLINK_TICK_US = 269_000 / 8192
IR_PACKET_TYPE = 0x26
IR_TRAILER = b"\x0d\x05"

BitOrder = Literal["lsb", "msb"]
EncodingType = Literal["pulse_distance", "pulse_width"]

# Operation modes where ACs typically don't allow setting a target temperature.
# SmartIR still expects every temperature key to exist in the output JSON.
NO_TEMP_MODES = frozenset({"fan_only", "dry"})


class SmartLearnError(ValueError):
    """Raised when anchor IR packets cannot be decoded or modeled safely."""


@dataclass
class BroadlinkIRPacket:
    repeat: int
    timings_us: list[float]
    has_trailer: bool = True


@dataclass
class PulseProtocol:
    encoding_type: EncodingType
    headers: list[tuple[float, float]]
    stop_marks_us: list[float]
    gap_spaces_us: list[float]
    bit_counts: list[int]
    data_mark_us: float = 0.0
    data_space_us: float = 0.0
    zero_us: float = 0.0
    one_us: float = 0.0
    bit_order: BitOrder = "lsb"
    repeat: int = 0
    has_trailer: bool = True


@dataclass
class ChecksumSpec:
    kind: Literal[
        "none",
        "sum_mod_256",
        "inv_sum_mod_256_ff",
        "inv_sum_mod_256_100",
        "xor",
        "complement_byte",
        "nibble_sum_low",
        "nibble_sum_high",
    ]
    segment_idx: int
    chk_byte_idx: int
    start_idx: int = 0
    end_idx: int = 0
    offset: int = 0
    source_byte_idx: int | None = None

    def apply(self, frame_bytes: list[int]) -> None:
        if self.kind == "none":
            return

        data = frame_bytes[self.start_idx : self.end_idx]
        if self.kind == "sum_mod_256":
            frame_bytes[self.chk_byte_idx] = (sum(data) + self.offset) & 0xFF
        elif self.kind == "inv_sum_mod_256_ff":
            frame_bytes[self.chk_byte_idx] = (0xFF - sum(data) + self.offset) & 0xFF
        elif self.kind == "inv_sum_mod_256_100":
            frame_bytes[self.chk_byte_idx] = (0x100 - sum(data) + self.offset) & 0xFF
        elif self.kind == "xor":
            val = 0
            for b in data:
                val ^= b
            frame_bytes[self.chk_byte_idx] = (val ^ self.offset) & 0xFF
        elif self.kind == "complement_byte":
            assert self.source_byte_idx is not None
            frame_bytes[self.chk_byte_idx] = (~frame_bytes[self.source_byte_idx]) & 0xFF
        elif self.kind == "nibble_sum_low":
            nib_sum = sum((b & 0x0F) + ((b >> 4) & 0x0F) for b in data)
            low = (nib_sum + self.offset) & 0x0F
            frame_bytes[self.chk_byte_idx] = (
                frame_bytes[self.chk_byte_idx] & 0xF0
            ) | low
        elif self.kind == "nibble_sum_high":
            nib_sum = sum((b & 0x0F) + ((b >> 4) & 0x0F) for b in data)
            high = ((nib_sum + self.offset) & 0x0F) << 4
            frame_bytes[self.chk_byte_idx] = (
                frame_bytes[self.chk_byte_idx] & 0x0F
            ) | high

    def describe(self) -> str:
        if self.kind == "complement_byte":
            return (
                f"seg[{self.segment_idx}] byte {self.chk_byte_idx} = "
                f"~byte {self.source_byte_idx}"
            )
        offset_str = f" + {self.offset}" if self.offset else ""
        return (
            f"seg[{self.segment_idx}] byte {self.chk_byte_idx} = "
            f"{self.kind}(bytes[{self.start_idx}:{self.end_idx}]{offset_str})"
        )


@dataclass
class TempFieldSpec:
    segment_idx: int
    start_bit: int
    width: int
    step: float
    direction: Literal[1, -1]
    base_temp: float
    base_value: int

    def encode_value(self, temp: float) -> int:
        delta_steps = round((temp - self.base_temp) / self.step)
        val = self.base_value + self.direction * delta_steps
        max_val = (1 << self.width) - 1
        if val < 0 or val > max_val:
            raise SmartLearnError(
                f"Temperature {temp} maps to value {val}, outside {self.width}-bit range [0, {max_val}]."
            )
        return val

    def bit_positions(self) -> set[tuple[int, int]]:
        return {
            (self.segment_idx, self.start_bit + i) for i in range(self.width)
        }


@dataclass(frozen=True)
class ClimateState:
    operation_mode: str
    fan_mode: str
    swing_mode: str | None
    temp: float | None


@dataclass
class AnchorSample:
    state: ClimateState
    raw_bytes: bytes
    frames_bits: list[list[int]] = field(default_factory=list)


@dataclass
class SmartClimateModel:
    protocol: PulseProtocol
    base_state: ClimateState
    base_bits: list[list[int]]
    mirrored_segments: dict[int, int]
    checksums: list[ChecksumSpec]
    temp_field: TempFieldSpec | None
    mode_overrides: dict[str, dict[tuple[int, int], int]]
    fan_overrides: dict[str, dict[tuple[int, int], int]]
    swing_overrides: dict[str, dict[tuple[int, int], int]]
    warnings: list[str] = field(default_factory=list)

    def synthesize(
        self,
        operation_mode: str,
        fan_mode: str,
        swing_mode: str | None,
        temp: float | None,
    ) -> bytes:
        frames = [seg[:] for seg in self.base_bits]

        # Apply independent field overrides
        for (seg_idx, bit_idx), val in self.mode_overrides.get(
            operation_mode, {}
        ).items():
            frames[seg_idx][bit_idx] = val

        for (seg_idx, bit_idx), val in self.fan_overrides.get(fan_mode, {}).items():
            frames[seg_idx][bit_idx] = val

        if swing_mode is not None:
            for (seg_idx, bit_idx), val in self.swing_overrides.get(
                swing_mode, {}
            ).items():
                frames[seg_idx][bit_idx] = val

        # For modes without temperature control (e.g. fan_only, dry), keep baseline temp bits.
        if (
            self.temp_field is not None
            and temp is not None
            and operation_mode not in NO_TEMP_MODES
        ):
            encoded = self.temp_field.encode_value(temp)
            tf = self.temp_field
            for i in range(tf.width):
                bit_val = (
                    (encoded >> i) & 1
                    if self.protocol.bit_order == "lsb"
                    else (encoded >> (tf.width - 1 - i)) & 1
                )
                frames[tf.segment_idx][tf.start_bit + i] = bit_val

        # Recompute checksums per segment where byte-aligned
        if self.checksums:
            byte_frames = [
                bits_to_bytes(seg, self.protocol.bit_order)
                if len(seg) % 8 == 0
                else []
                for seg in frames
            ]
            for chk in self.checksums:
                if byte_frames[chk.segment_idx]:
                    chk.apply(byte_frames[chk.segment_idx])
            for chk in self.checksums:
                if byte_frames[chk.segment_idx]:
                    frames[chk.segment_idx] = bytes_to_bits(
                        byte_frames[chk.segment_idx], self.protocol.bit_order
                    )

        # Mirror repeated segments
        for dst_idx, src_idx in self.mirrored_segments.items():
            frames[dst_idx] = frames[src_idx][:]

        return encode_frames(frames, self.protocol)

    def summary(self) -> str:
        lines = [
            f"Protocol: {self.protocol.encoding_type} "
            f"({len(self.protocol.bit_counts)} segment(s), "
            f"bits={self.protocol.bit_counts}, order={self.protocol.bit_order})"
        ]
        if self.checksums:
            chk_desc = ", ".join(c.describe() for c in self.checksums)
            lines.append(f"Checksums: {chk_desc}")
        else:
            lines.append("Checksums: none detected")

        if self.mirrored_segments:
            mirrors = ", ".join(
                f"seg[{d}]=seg[{s}]" for d, s in sorted(self.mirrored_segments.items())
            )
            lines.append(f"Mirrored segments: {mirrors}")

        if self.temp_field:
            tf = self.temp_field
            direction_str = "ascending" if tf.direction == 1 else "descending"
            lines.append(
                f"Temperature field: seg[{tf.segment_idx}] bits "
                f"{tf.start_bit}..{tf.start_bit + tf.width - 1} ({direction_str})"
            )
        else:
            lines.append("Temperature field: none")

        for label, overrides in (
            ("Mode", self.mode_overrides),
            ("Fan", self.fan_overrides),
            ("Swing", self.swing_overrides),
        ):
            if overrides:
                positions = sorted({pos for mapping in overrides.values() for pos in mapping})
                pos_str = ", ".join(f"s{s}:b{b}" for s, b in positions)
                lines.append(f"{label} bits: {pos_str}")

        for warning in self.warnings:
            lines.append(f"Warning: {warning}")

        return "\n".join(lines)


def decode_broadlink_ir(raw: bytes) -> BroadlinkIRPacket:
    if len(raw) < 4:
        raise SmartLearnError("Broadlink packet is too short.")
    if raw[0] != IR_PACKET_TYPE:
        raise SmartLearnError(
            f"Expected IR packet (0x{IR_PACKET_TYPE:02x}), got 0x{raw[0]:02x}."
        )

    repeat = raw[1]
    length = int.from_bytes(raw[2:4], byteorder="little")
    payload = raw[4 : 4 + length]
    if len(payload) < length:
        raise SmartLearnError("Broadlink IR packet payload is truncated.")

    # Parse left-to-right so an extended timing like 0x00 0x0d 0x05 isn't
    # misread as a trailing 0x0d 0x05 end marker, and trailing 0x00 padding
    # (common on RM4 captures) is ignored cleanly.
    timings_us: list[float] = []
    has_trailer = False
    idx = 0
    while idx < len(payload):
        if payload[idx : idx + 2] == IR_TRAILER and all(
            b == 0 for b in payload[idx + 2 :]
        ):
            has_trailer = True
            break

        val = payload[idx]
        idx += 1
        if val == 0:
            if idx + 2 > len(payload):
                if all(b == 0 for b in payload[idx:]):
                    break
                raise SmartLearnError("Truncated extended timing value in IR packet.")
            ticks = int.from_bytes(payload[idx : idx + 2], byteorder="big")
            if ticks == 0:
                if all(b == 0 for b in payload[idx + 2 :]):
                    break
                raise SmartLearnError(
                    "Invalid zero-duration extended timing value in IR packet."
                )
            idx += 2
        else:
            ticks = val
        timings_us.append(ticks * BROADLINK_TICK_US)

    if len(timings_us) < 6:
        raise SmartLearnError("IR packet has too few timing pulses to decode.")

    return BroadlinkIRPacket(
        repeat=repeat, timings_us=timings_us, has_trailer=has_trailer
    )


def encode_broadlink_ir(
    timings_us: list[float], repeat: int = 0, has_trailer: bool = True
) -> bytes:
    payload = bytearray()
    for us in timings_us:
        ticks = max(1, round(us / BROADLINK_TICK_US))
        if ticks <= 0xFF:
            payload.append(ticks)
        else:
            if ticks > 0xFFFF:
                raise SmartLearnError(
                    f"Timing duration {us:.0f} us exceeds Broadlink max encoding."
                )
            payload.append(0x00)
            payload.extend(ticks.to_bytes(2, byteorder="big"))

    if has_trailer:
        payload.extend(IR_TRAILER)

    header = bytes([IR_PACKET_TYPE, repeat]) + len(payload).to_bytes(2, "little")
    return header + bytes(payload)


def timings_match(a_us: list[float], b_us: list[float], tolerance: float = 0.25) -> bool:
    if len(a_us) != len(b_us):
        return False
    for x, y in zip(a_us, b_us):
        scale = max(x, y, 1.0)
        if abs(x - y) / scale > tolerance:
            return False
    return True


def _cluster_two_values(values: list[float]) -> tuple[float, float]:
    sorted_vals = sorted(values)
    if len(sorted_vals) < 2:
        raise SmartLearnError("Not enough timing samples to distinguish 0 and 1.")

    # Split at the largest relative gap between consecutive sorted values.
    best_idx = 0
    best_ratio = 0.0
    for i in range(len(sorted_vals) - 1):
        low = max(sorted_vals[i], 1.0)
        ratio = sorted_vals[i + 1] / low
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = i

    if best_ratio < 1.5:
        raise SmartLearnError(
            "Timing durations do not separate cleanly into two bit clusters."
        )

    low_cluster = sorted_vals[: best_idx + 1]
    high_cluster = sorted_vals[best_idx + 1 :]
    return median(low_cluster), median(high_cluster)


def _split_segments(timings_us: list[float]) -> tuple[list[list[float]], list[float]]:
    """Split a packet into segments separated by long inter-frame gap spaces."""
    if len(timings_us) < 6:
        raise SmartLearnError("IR packet too short to split into segments.")

    marks = timings_us[0::2]
    spaces = timings_us[1::2]
    med_mark = median(marks) if marks else 0.0
    # Use the 25th-percentile space so frames with >50% "1" bits don't inflate the threshold.
    sorted_spaces = sorted(spaces)
    short_space = sorted_spaces[len(sorted_spaces) // 4] if sorted_spaces else 0.0
    gap_threshold = max(6000.0, short_space * 6.0)

    segments: list[list[float]] = []
    gaps: list[float] = []
    start = 0

    for idx in range(1, len(timings_us), 2):
        # Don't split on the very last timing
        if idx >= len(timings_us) - 2:
            continue
        # Don't split on a leading header pair (long mark + long space)
        if idx == start + 1 and timings_us[idx - 1] > med_mark * 1.8:
            continue
        if timings_us[idx] >= gap_threshold:
            segments.append(timings_us[start:idx])
            gaps.append(timings_us[idx])
            start = idx + 1

    segments.append(timings_us[start:])
    return segments, gaps


def _extract_segment_parts(
    seg: list[float],
) -> tuple[tuple[float, float], list[tuple[float, float]], float]:
    # Each segment should end with a trailing stop mark (odd length).
    # If even length, append a zero stop mark fallback or trim trailing space.
    if len(seg) % 2 == 0:
        # Ignore a trailing pause if present
        stop_mark = seg[-2]
        body = seg[:-2]
    else:
        stop_mark = seg[-1]
        body = seg[:-1]

    if len(body) < 4:
        raise SmartLearnError("IR segment is too short to contain header and data.")

    # Estimate typical data mark/space from the body after the first pair.
    rest_marks = body[2::2]
    rest_spaces = body[3::2]
    if not rest_marks or not rest_spaces:
        raise SmartLearnError("IR segment lacks enough data pulses.")

    med_mark = median(rest_marks)
    med_space = median(rest_spaces)

    # Detect leading header pair if substantially longer than typical data pulses.
    has_header = body[0] > med_mark * 1.8 or body[1] > med_space * 1.8
    if has_header:
        header = (body[0], body[1])
        data = body[2:]
    else:
        header = (0.0, 0.0)
        data = body

    pairs = [(data[i], data[i + 1]) for i in range(0, len(data) - 1, 2)]
    return header, pairs, stop_mark


def infer_pulse_protocol(packet: BroadlinkIRPacket) -> PulseProtocol:
    raw_segments, gaps = _split_segments(packet.timings_us)
    headers: list[tuple[float, float]] = []
    all_pairs_per_seg: list[list[tuple[float, float]]] = []
    stop_marks: list[float] = []

    for seg in raw_segments:
        header, pairs, stop_mark = _extract_segment_parts(seg)
        if not pairs:
            raise SmartLearnError("IR segment has no data bit pairs.")
        headers.append(header)
        all_pairs_per_seg.append(pairs)
        stop_marks.append(stop_mark)

    flat_marks = [m for seg_pairs in all_pairs_per_seg for m, _ in seg_pairs]
    flat_spaces = [s for seg_pairs in all_pairs_per_seg for _, s in seg_pairs]

    # Try pulse-distance first (most AC remotes).
    try:
        zero_space, one_space = _cluster_two_values(flat_spaces)
        data_mark = median(flat_marks)
        mark_spread = (
            max(abs(m - data_mark) / max(data_mark, 1.0) for m in flat_marks)
            if flat_marks
            else 0.0
        )
        if mark_spread <= 0.45:
            return PulseProtocol(
                encoding_type="pulse_distance",
                headers=headers,
                stop_marks_us=stop_marks,
                gap_spaces_us=gaps,
                bit_counts=[len(p) for p in all_pairs_per_seg],
                data_mark_us=data_mark,
                zero_us=zero_space,
                one_us=one_space,
                repeat=packet.repeat,
                has_trailer=packet.has_trailer,
            )
    except SmartLearnError:
        pass

    # Fallback: pulse-width encoding (variable mark, constant space).
    zero_mark, one_mark = _cluster_two_values(flat_marks)
    data_space = median(flat_spaces)
    return PulseProtocol(
        encoding_type="pulse_width",
        headers=headers,
        stop_marks_us=stop_marks,
        gap_spaces_us=gaps,
        bit_counts=[len(p) for p in all_pairs_per_seg],
        data_space_us=data_space,
        zero_us=zero_mark,
        one_us=one_mark,
        repeat=packet.repeat,
        has_trailer=packet.has_trailer,
    )


def decode_frames(packet: BroadlinkIRPacket, protocol: PulseProtocol) -> list[list[int]]:
    raw_segments, _ = _split_segments(packet.timings_us)
    if len(raw_segments) != len(protocol.bit_counts):
        raise SmartLearnError(
            f"Segment count mismatch: expected {len(protocol.bit_counts)}, "
            f"got {len(raw_segments)}."
        )

    threshold = (protocol.zero_us + protocol.one_us) / 2.0
    frames: list[list[int]] = []

    for seg_idx, (seg, expected_bits) in enumerate(
        zip(raw_segments, protocol.bit_counts)
    ):
        _, pairs, _ = _extract_segment_parts(seg)
        if len(pairs) != expected_bits:
            raise SmartLearnError(
                f"Bit count mismatch in segment {seg_idx}: "
                f"expected {expected_bits}, got {len(pairs)}."
            )

        if protocol.encoding_type == "pulse_distance":
            bits = [1 if space >= threshold else 0 for _, space in pairs]
        else:
            bits = [1 if mark >= threshold else 0 for mark, _ in pairs]
        frames.append(bits)

    return frames


def encode_frames(frames: list[list[int]], protocol: PulseProtocol) -> bytes:
    timings: list[float] = []
    for seg_idx, bits in enumerate(frames):
        header_mark, header_space = protocol.headers[seg_idx]
        if header_mark > 0 and header_space > 0:
            timings.extend([header_mark, header_space])

        for bit in bits:
            val = protocol.one_us if bit else protocol.zero_us
            if protocol.encoding_type == "pulse_distance":
                timings.extend([protocol.data_mark_us, val])
            else:
                timings.extend([val, protocol.data_space_us])

        timings.append(protocol.stop_marks_us[seg_idx])
        if seg_idx < len(protocol.gap_spaces_us):
            timings.append(protocol.gap_spaces_us[seg_idx])

    return encode_broadlink_ir(
        timings, repeat=protocol.repeat, has_trailer=protocol.has_trailer
    )


def bits_to_bytes(bits: list[int], bit_order: BitOrder = "lsb") -> list[int]:
    if len(bits) % 8 != 0:
        raise SmartLearnError("Bit length is not a multiple of 8.")
    out: list[int] = []
    for i in range(0, len(bits), 8):
        byte_bits = bits[i : i + 8]
        val = 0
        if bit_order == "lsb":
            for j, b in enumerate(byte_bits):
                val |= (b & 1) << j
        else:
            for b in byte_bits:
                val = (val << 1) | (b & 1)
        out.append(val)
    return out


def bytes_to_bits(data: list[int], bit_order: BitOrder = "lsb") -> list[int]:
    out: list[int] = []
    for byte in data:
        if bit_order == "lsb":
            for j in range(8):
                out.append((byte >> j) & 1)
        else:
            for j in range(7, -1, -1):
                out.append((byte >> j) & 1)
    return out


def _detect_mirrored_segments(samples: list[AnchorSample]) -> dict[int, int]:
    num_segments = len(samples[0].frames_bits)
    mirrored: dict[int, int] = {}
    for dst in range(1, num_segments):
        for src in range(dst):
            if src in mirrored:
                continue
            if all(s.frames_bits[dst] == s.frames_bits[src] for s in samples):
                mirrored[dst] = src
                break
    return mirrored


def _check_spec_all(
    spec: ChecksumSpec, all_byte_frames: list[list[list[int]]]
) -> bool:
    for bf in all_byte_frames:
        seg = bf[spec.segment_idx][:]
        expected = seg[spec.chk_byte_idx]
        spec.apply(seg)
        if seg[spec.chk_byte_idx] != expected:
            return False
    return True


def _infer_checksums_for_order(
    samples: list[AnchorSample],
    mirrored_segments: dict[int, int],
    bit_order: BitOrder,
) -> list[ChecksumSpec]:
    num_segments = len(samples[0].frames_bits)
    if any(len(seg) % 8 != 0 for seg in samples[0].frames_bits):
        return []

    all_byte_frames = [
        [bits_to_bytes(seg, bit_order) for seg in s.frames_bits] for s in samples
    ]
    checksums: list[ChecksumSpec] = []

    for seg_idx in range(num_segments):
        if seg_idx in mirrored_segments:
            continue

        seg_len = len(all_byte_frames[0][seg_idx])
        if seg_len < 2:
            continue

        # Identify which byte indices actually changed across samples
        varying_bytes = [
            i
            for i in range(seg_len)
            if len({bf[seg_idx][i] for bf in all_byte_frames}) > 1
        ]
        if len(varying_bytes) < 2:
            continue

        # 1. Zero-offset full-frame trailing checksums first (start_idx=0, e.g.
        #    Mitsubishi/Daikin/Panasonic sum or xor over bytes[0:N-1]).
        candidate_indices = [seg_len - 1]
        if seg_len - 1 not in varying_bytes:
            candidate_indices = [varying_bytes[-1]]

        base_seg = all_byte_frames[0][seg_idx]
        matched: ChecksumSpec | None = None

        for chk_idx in candidate_indices:
            if chk_idx < 1:
                continue
            for kind in (
                "sum_mod_256",
                "inv_sum_mod_256_ff",
                "inv_sum_mod_256_100",
                "xor",
            ):
                spec = ChecksumSpec(
                    kind=kind,
                    segment_idx=seg_idx,
                    chk_byte_idx=chk_idx,
                    start_idx=0,
                    end_idx=chk_idx,
                    offset=0,
                )
                if _check_spec_all(spec, all_byte_frames):
                    matched = spec
                    break
            if matched:
                break

        if matched:
            checksums.append(matched)
            continue

        # 2. Check adjacent complement byte pairs (e.g., Midea/NEC: b[k+1] == ~b[k]).
        #    Run before partial/offset trailing checksums because a sequence of
        #    complement pairs has b[k] ^ ~b[k] == 0xFF and b[k] + ~b[k] == 0xFF.
        found_for_seg: list[ChecksumSpec] = []
        used_sources: set[int] = set()
        for chk_idx in varying_bytes:
            src_idx = chk_idx - 1
            if src_idx not in varying_bytes or src_idx in used_sources:
                continue
            spec = ChecksumSpec(
                kind="complement_byte",
                segment_idx=seg_idx,
                chk_byte_idx=chk_idx,
                source_byte_idx=src_idx,
            )
            if _check_spec_all(spec, all_byte_frames):
                found_for_seg.append(spec)
                used_sources.add(src_idx)

        if found_for_seg:
            checksums.extend(found_for_seg)
            continue

        # 3. Partial-frame zero-offset, constant-offset trailing checksums, and nibble sums.
        for chk_idx in candidate_indices:
            if chk_idx < 1:
                continue
            start_candidates = list(range(0, min(chk_idx, 4)))
            for kind in (
                "sum_mod_256",
                "inv_sum_mod_256_ff",
                "inv_sum_mod_256_100",
                "xor",
            ):
                for start_idx in start_candidates:
                    if start_idx == 0:
                        continue
                    spec = ChecksumSpec(
                        kind=kind,
                        segment_idx=seg_idx,
                        chk_byte_idx=chk_idx,
                        start_idx=start_idx,
                        end_idx=chk_idx,
                        offset=0,
                    )
                    if _check_spec_all(spec, all_byte_frames):
                        matched = spec
                        break
                if matched:
                    break
            if matched:
                break

            if len(all_byte_frames) >= 3:
                for kind in (
                    "sum_mod_256",
                    "inv_sum_mod_256_ff",
                    "inv_sum_mod_256_100",
                    "xor",
                ):
                    for start_idx in start_candidates:
                        data = base_seg[start_idx:chk_idx]
                        if kind == "sum_mod_256":
                            offset = (base_seg[chk_idx] - sum(data)) & 0xFF
                        elif kind == "inv_sum_mod_256_ff":
                            offset = (base_seg[chk_idx] - (0xFF - sum(data))) & 0xFF
                        elif kind == "inv_sum_mod_256_100":
                            offset = (base_seg[chk_idx] - (0x100 - sum(data))) & 0xFF
                        else:
                            x = 0
                            for b in data:
                                x ^= b
                            offset = (base_seg[chk_idx] ^ x) & 0xFF

                        spec = ChecksumSpec(
                            kind=kind,
                            segment_idx=seg_idx,
                            chk_byte_idx=chk_idx,
                            start_idx=start_idx,
                            end_idx=chk_idx,
                            offset=offset,
                        )
                        if _check_spec_all(spec, all_byte_frames):
                            matched = spec
                            break
                    if matched:
                        break

            if matched:
                break

            # Nibble sum checksums (common in Gree/Fujitsu/Mitsubishi)
            for kind in ("nibble_sum_low", "nibble_sum_high"):
                for start_idx in start_candidates:
                    data = base_seg[start_idx:chk_idx]
                    nib_sum = sum((b & 0x0F) + ((b >> 4) & 0x0F) for b in data)
                    actual = (
                        base_seg[chk_idx] & 0x0F
                        if kind == "nibble_sum_low"
                        else (base_seg[chk_idx] >> 4) & 0x0F
                    )
                    offset = (actual - nib_sum) & 0x0F
                    if offset != 0 and len(all_byte_frames) < 3:
                        continue
                    spec = ChecksumSpec(
                        kind=kind,
                        segment_idx=seg_idx,
                        chk_byte_idx=chk_idx,
                        start_idx=start_idx,
                        end_idx=chk_idx,
                        offset=offset,
                    )
                    if _check_spec_all(spec, all_byte_frames):
                        matched = spec
                        break
                if matched:
                    break

        if matched:
            checksums.append(matched)

        # If no checksum matched 100% of samples, check if a full-frame zero-offset
        # checksum matched almost all samples (helps pinpoint a noisy/misread capture).
        if len(all_byte_frames) >= 4:
            chk_idx = seg_len - 1
            for kind in ("sum_mod_256", "inv_sum_mod_256_ff", "inv_sum_mod_256_100", "xor"):
                spec = ChecksumSpec(
                    kind=kind,
                    segment_idx=seg_idx,
                    chk_byte_idx=chk_idx,
                    start_idx=0,
                    end_idx=chk_idx,
                    offset=0,
                )
                failed: list[str] = []
                for sample, bf in zip(samples, all_byte_frames):
                    seg = bf[seg_idx][:]
                    expected = seg[chk_idx]
                    spec.apply(seg)
                    if seg[chk_idx] != expected:
                        st = sample.state
                        label = f"{st.operation_mode.upper()} {st.fan_mode.upper()}"
                        if st.swing_mode:
                            label += f" {st.swing_mode.upper()}"
                        if st.temp is not None:
                            label += f" {st.temp}°"
                        failed.append(
                            f"{label} (got 0x{expected:02x}, expected 0x{seg[chk_idx]:02x})"
                        )
                if 0 < len(failed) <= max(1, len(all_byte_frames) // 4):
                    raise SmartLearnError(
                        f"Checksum {kind} on seg[{seg_idx}] byte {chk_idx} matched "
                        f"{len(all_byte_frames) - len(failed)}/{len(all_byte_frames)} "
                        f"anchors, but failed on: {', '.join(failed)}."
                    )

    return checksums


def _checksum_bit_positions(checksums: list[ChecksumSpec]) -> set[tuple[int, int]]:
    positions: set[tuple[int, int]] = set()
    for chk in checksums:
        start_bit = chk.chk_byte_idx * 8
        if chk.kind == "nibble_sum_low":
            bit_range = range(start_bit, start_bit + 4)
        elif chk.kind == "nibble_sum_high":
            bit_range = range(start_bit + 4, start_bit + 8)
        else:
            bit_range = range(start_bit, start_bit + 8)
        for bit_idx in bit_range:
            positions.add((chk.segment_idx, bit_idx))
    return positions


def _extract_field_value(bits: list[int], start: int, width: int, order: BitOrder) -> int:
    val = 0
    if order == "lsb":
        for i in range(width):
            val |= (bits[start + i] & 1) << i
    else:
        for i in range(width):
            val = (val << 1) | (bits[start + i] & 1)
    return val


def _group_bit_clusters(bit_indices: list[int], max_gap: int = 3) -> list[list[int]]:
    if not bit_indices:
        return []
    clusters: list[list[int]] = [[bit_indices[0]]]
    for bit in bit_indices[1:]:
        if bit - clusters[-1][-1] <= max_gap + 1:
            clusters[-1].append(bit)
        else:
            clusters.append([bit])
    return clusters


def _fit_temp_cluster(
    base: AnchorSample,
    all_temp_samples: list[AnchorSample],
    seg_idx: int,
    bit_indices: list[int],
    temps: list[int | float],
    precision: int | float,
    bit_order: BitOrder,
) -> TempFieldSpec | None:
    start_bit = bit_indices[0]
    width = bit_indices[-1] - start_bit + 1
    if width > 8:
        return None

    assert base.state.temp is not None
    step = float(precision)
    base_val = _extract_field_value(
        base.frames_bits[seg_idx], start_bit, width, bit_order
    )

    for direction in (1, -1):
        spec = TempFieldSpec(
            segment_idx=seg_idx,
            start_bit=start_bit,
            width=width,
            step=step,
            direction=direction,
            base_temp=float(base.state.temp),
            base_value=base_val,
        )
        ok = True
        for sample in all_temp_samples:
            assert sample.state.temp is not None
            try:
                expected = spec.encode_value(float(sample.state.temp))
            except SmartLearnError:
                ok = False
                break
            actual = _extract_field_value(
                sample.frames_bits[seg_idx], start_bit, width, bit_order
            )
            if actual != expected:
                ok = False
                break

        if not ok:
            continue

        # Also verify every target temperature fits inside this bitfield.
        try:
            for t in temps:
                spec.encode_value(float(t))
        except SmartLearnError:
            continue

        return spec

    return None


def _infer_temp_field(
    base: AnchorSample,
    temp_samples: list[AnchorSample],
    excluded_positions: set[tuple[int, int]],
    mirrored_segments: dict[int, int],
    temps: list[int | float],
    precision: int | float,
    bit_order: BitOrder,
) -> tuple[TempFieldSpec | None, list[str]]:
    if not temp_samples:
        return None, []

    all_temp_samples = [base, *temp_samples]
    changing: list[tuple[int, int]] = []

    for seg_idx, seg_bits in enumerate(base.frames_bits):
        if seg_idx in mirrored_segments:
            continue
        for bit_idx in range(len(seg_bits)):
            if (seg_idx, bit_idx) in excluded_positions:
                continue
            vals = {s.frames_bits[seg_idx][bit_idx] for s in all_temp_samples}
            if len(vals) > 1:
                changing.append((seg_idx, bit_idx))

    if not changing:
        return None, []

    seg_ids = {s for s, _ in changing}
    if len(seg_ids) > 1:
        raise SmartLearnError(
            "Temperature bits span multiple segments; cannot model safely."
        )

    seg_idx = next(iter(seg_ids))
    bit_indices = sorted(b for _, b in changing)
    start_bit = bit_indices[0]
    width = bit_indices[-1] - start_bit + 1

    # Single contiguous field (normal case)
    if width <= 8:
        spec = _fit_temp_cluster(
            base,
            all_temp_samples,
            seg_idx,
            bit_indices,
            temps,
            precision,
            bit_order,
        )
        if spec is not None:
            return spec, []
        raise SmartLearnError(
            "Could not infer a linear temperature encoding from the anchor captures."
        )

    # Multiple disjoint changing regions (e.g. a remote flips an auxiliary
    # flag byte on one anchor capture alongside the real temperature byte).
    clusters = _group_bit_clusters(bit_indices)
    fitting: list[tuple[list[int], TempFieldSpec]] = []
    for cluster in clusters:
        spec = _fit_temp_cluster(
            base, all_temp_samples, seg_idx, cluster, temps, precision, bit_order
        )
        if spec is not None:
            fitting.append((cluster, spec))

    if len(fitting) == 1:
        chosen_cluster, chosen_spec = fitting[0]
        chosen_set = set(chosen_cluster)
        ignored_bytes = sorted({b // 8 for b in bit_indices if b not in chosen_set})
        diffs = []
        for byte_idx in ignored_bytes:
            vals = [
                f"0x{bits_to_bytes(s.frames_bits[seg_idx], bit_order)[byte_idx]:02x}"
                for s in all_temp_samples
            ]
            diffs.append(f"byte {byte_idx}: [{', '.join(vals)}]")
        warning = (
            f"Ignored extra changing byte(s) {ignored_bytes} in seg[{seg_idx}] "
            f"during temperature inference ({'; '.join(diffs)}). "
            f"Verify generated commands carefully on your AC."
        )
        return chosen_spec, [warning]

    changed_bytes = sorted({b // 8 for b in bit_indices})
    diffs = []
    for byte_idx in changed_bytes:
        vals = [
            f"0x{bits_to_bytes(s.frames_bits[seg_idx], bit_order)[byte_idx]:02x}"
            for s in all_temp_samples
        ]
        diffs.append(f"byte {byte_idx}: [{', '.join(vals)}]")
    temps_str = ", ".join(str(s.state.temp) for s in all_temp_samples)
    raise SmartLearnError(
        f"Temperature bitfield appears too wide ({width} bits across "
        f"seg[{seg_idx}] bytes {changed_bytes} for temps [{temps_str}] — "
        f"{'; '.join(diffs)})."
    )


def _diff_overrides(
    base: AnchorSample,
    sample: AnchorSample,
    excluded_positions: set[tuple[int, int]],
    mirrored_segments: dict[int, int],
) -> dict[tuple[int, int], int]:
    diff: dict[tuple[int, int], int] = {}
    for seg_idx, base_seg in enumerate(base.frames_bits):
        if seg_idx in mirrored_segments:
            continue
        for bit_idx, base_bit in enumerate(base_seg):
            if (seg_idx, bit_idx) in excluded_positions:
                continue
            sample_bit = sample.frames_bits[seg_idx][bit_idx]
            if sample_bit != base_bit:
                diff[(seg_idx, bit_idx)] = sample_bit
    return diff


def build_smart_model(
    samples: list[AnchorSample],
    base_state: ClimateState,
    temps: list[int | float],
    precision: int | float,
) -> SmartClimateModel:
    if not samples:
        raise SmartLearnError("No anchor samples provided.")

    base_sample = next((s for s in samples if s.state == base_state), None)
    if base_sample is None:
        raise SmartLearnError("Baseline anchor sample is missing.")

    base_packet = decode_broadlink_ir(base_sample.raw_bytes)
    protocol = infer_pulse_protocol(base_packet)

    for sample in samples:
        pkt = decode_broadlink_ir(sample.raw_bytes)
        sample.frames_bits = decode_frames(pkt, protocol)

    mirrored_segments = _detect_mirrored_segments(samples)

    # Try both LSB and MSB byte orders and pick the one that finds checksums
    # and a valid linear temperature field.
    temp_samples = [
        s
        for s in samples
        if s.state != base_state
        and s.state.operation_mode == base_state.operation_mode
        and s.state.fan_mode == base_state.fan_mode
        and s.state.swing_mode == base_state.swing_mode
        and s.state.temp != base_state.temp
    ]

    best_order: BitOrder = "lsb"
    best_checksums: list[ChecksumSpec] = []
    best_temp_field: TempFieldSpec | None = None
    best_temp_warnings: list[str] = []
    best_score = -1
    best_error: SmartLearnError | None = None
    best_error_score = -1
    checksum_hint_error: SmartLearnError | None = None

    for order in ("lsb", "msb"):
        try:
            checksums = _infer_checksums_for_order(samples, mirrored_segments, order)
        except SmartLearnError as err:
            if checksum_hint_error is None:
                checksum_hint_error = err
            continue
        chk_bits = _checksum_bit_positions(checksums)
        try:
            temp_field, temp_warnings = _infer_temp_field(
                base_sample,
                temp_samples,
                chk_bits,
                mirrored_segments,
                temps,
                precision,
                order,
            )
        except SmartLearnError as err:
            err_score = len(checksums) * 10
            if err_score > best_error_score:
                best_error_score = err_score
                best_error = err
            continue

        score = (
            len(checksums) * 10
            + (5 if temp_field is not None else 0)
            - len(temp_warnings)
        )
        if score > best_score:
            best_score = score
            best_order = order
            best_checksums = checksums
            best_temp_field = temp_field
            best_temp_warnings = temp_warnings

    if temp_samples and best_temp_field is None:
        if checksum_hint_error is not None:
            raise checksum_hint_error
        if best_error is not None:
            raise best_error

    protocol.bit_order = best_order
    chk_bits = _checksum_bit_positions(best_checksums)

    warnings: list[str] = list(best_temp_warnings)
    if not best_checksums and len(samples) >= 3:
        warnings.append(
            "No checksum formula detected; verify generated commands carefully on your AC."
        )

    mode_overrides: dict[str, dict[tuple[int, int], int]] = {}
    fan_overrides: dict[str, dict[tuple[int, int], int]] = {}
    swing_overrides: dict[str, dict[tuple[int, int], int]] = {}

    for sample in samples:
        if sample.state == base_state:
            continue
        st = sample.state
        if (
            st.operation_mode != base_state.operation_mode
            and st.fan_mode == base_state.fan_mode
            and st.swing_mode == base_state.swing_mode
        ):
            diff = _diff_overrides(base_sample, sample, chk_bits, mirrored_segments)
            # For modes without temperature control (e.g. fan_only, dry), drop
            # temp bits so they don't show up as false mode/temp overlaps.
            if st.operation_mode in NO_TEMP_MODES and best_temp_field is not None:
                temp_positions = best_temp_field.bit_positions()
                diff = {k: v for k, v in diff.items() if k not in temp_positions}
            mode_overrides[st.operation_mode] = diff
            if not diff:
                warnings.append(
                    f"Operation mode '{st.operation_mode}' produced the same non-checksum bits as '{base_state.operation_mode}'."
                )
        elif (
            st.fan_mode != base_state.fan_mode
            and st.operation_mode == base_state.operation_mode
            and st.swing_mode == base_state.swing_mode
            and st.temp == base_state.temp
        ):
            diff = _diff_overrides(base_sample, sample, chk_bits, mirrored_segments)
            fan_overrides[st.fan_mode] = diff
            if not diff:
                warnings.append(
                    f"Fan mode '{st.fan_mode}' produced the same non-checksum bits as '{base_state.fan_mode}'."
                )
        elif (
            st.swing_mode != base_state.swing_mode
            and st.operation_mode == base_state.operation_mode
            and st.fan_mode == base_state.fan_mode
            and st.temp == base_state.temp
            and st.swing_mode is not None
        ):
            diff = _diff_overrides(base_sample, sample, chk_bits, mirrored_segments)
            swing_overrides[st.swing_mode] = diff
            if not diff:
                warnings.append(
                    f"Swing mode '{st.swing_mode}' produced the same non-checksum bits as '{base_state.swing_mode}'."
                )

    # Check for overlapping bitfields between independent axes.
    temp_bits = best_temp_field.bit_positions() if best_temp_field else set()
    mode_bits = {p for d in mode_overrides.values() for p in d}
    fan_bits = {p for d in fan_overrides.values() for p in d}
    swing_bits = {p for d in swing_overrides.values() for p in d}

    axis_sets = [
        ("temp", temp_bits),
        ("mode", mode_bits),
        ("fan", fan_bits),
        ("swing", swing_bits),
    ]
    for i in range(len(axis_sets)):
        for j in range(i + 1, len(axis_sets)):
            name_a, set_a = axis_sets[i]
            name_b, set_b = axis_sets[j]
            overlap = set_a & set_b
            if overlap:
                pos_str = ", ".join(f"s{s}:b{b}" for s, b in sorted(overlap))
                warnings.append(
                    f"Overlapping bits between {name_a} and {name_b}: {pos_str}."
                )

    return SmartClimateModel(
        protocol=protocol,
        base_state=base_state,
        base_bits=[seg[:] for seg in base_sample.frames_bits],
        mirrored_segments=mirrored_segments,
        checksums=best_checksums,
        temp_field=best_temp_field,
        mode_overrides=mode_overrides,
        fan_overrides=fan_overrides,
        swing_overrides=swing_overrides,
        warnings=warnings,
    )


def select_verification_states(
    operation_modes: list[str],
    fan_modes: list[str],
    swing_modes: list[str],
    temps: list[int | float],
    base_state: ClimateState,
    anchor_states: set[ClimateState],
) -> list[ClimateState]:
    """Pick up to 3 representative non-anchor states for live AC test-send."""
    candidates: list[ClimateState] = []
    mid_temp = temps[len(temps) // 2] if temps else None
    non_base_modes = [
        m
        for m in operation_modes
        if m != base_state.operation_mode and m not in NO_TEMP_MODES
    ]
    non_base_fans = [f for f in fan_modes if f != base_state.fan_mode]
    non_base_swings = [s for s in swing_modes if s != base_state.swing_mode]

    # 1. Combined change: non-base mode + non-base fan + mid temp
    if non_base_modes and non_base_fans and mid_temp is not None:
        candidates.append(
            ClimateState(
                non_base_modes[0],
                non_base_fans[0],
                non_base_swings[0] if non_base_swings else base_state.swing_mode,
                mid_temp,
            )
        )

    # 2. Base mode + non-base fan + mid temp
    if non_base_fans and mid_temp is not None:
        candidates.append(
            ClimateState(
                base_state.operation_mode,
                non_base_fans[-1],
                base_state.swing_mode,
                mid_temp,
            )
        )

    # 3. Last temp with non-base mode (if available)
    if non_base_modes and temps:
        candidates.append(
            ClimateState(
                non_base_modes[-1],
                base_state.fan_mode,
                non_base_swings[-1] if non_base_swings else base_state.swing_mode,
                temps[-1],
            )
        )

    # 4. Mid temp on base mode + base fan
    if mid_temp is not None:
        candidates.append(
            ClimateState(
                base_state.operation_mode,
                base_state.fan_mode,
                base_state.swing_mode,
                mid_temp,
            )
        )

    # Deduplicate and exclude states already captured as anchors
    selected: list[ClimateState] = []
    for st in candidates:
        if st not in anchor_states and st not in selected:
            selected.append(st)
        if len(selected) == 3:
            break
    return selected
