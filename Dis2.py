#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DIS (IEEE 1278.1 v6/v7) Full-Parameter Tactical Simulator
Dependencies: Python 3.8+ standard library only (tkinter, socket, struct, etc.)
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import ipaddress
import math
import queue
import socket
import struct
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Deque, Dict, List, Optional, Set, Tuple


# =============================================================================
# Visual Theme (Futuristic Minimalist Dark HUD)
# =============================================================================
THEME = {
    "bg_root": "#050912",
    "bg_panel": "#0A1221",
    "bg_card": "#0E182B",
    "bg_input": "#070E1A",
    "bg_radar": "#040811",
    "border": "#1B3252",
    "grid": "#10243D",
    "text_main": "#E2F1FF",
    "text_dim": "#6E8BAD",
    "cyan": "#00E5FF",
    "cyan_soft": "#0B3A4D",
    "emerald": "#00FF9C",
    "crimson": "#FF3B6B",
    "magenta": "#FF4DC4",
    "amber": "#FFB300",
    "other": "#90A4AE",
}

FORCE_LABELS = {0: "OTHER", 1: "FRIENDLY", 2: "OPPOSING", 3: "NEUTRAL"}
FORCE_BY_LABEL = {v: k for k, v in FORCE_LABELS.items()}
FORCE_COLORS = {
    0: THEME["other"],
    1: THEME["cyan"],
    2: THEME["crimson"],
    3: THEME["amber"],
}

ENTITY_TYPE_PRESETS = {
    "Fighter (Air/JP)": (1, 2, 110, 1, 0, 0, 0),
    "Transport (Air/US)": (1, 2, 225, 4, 0, 0, 0),
    "MBT (Land/JP)": (1, 1, 110, 1, 1, 0, 0),
    "Destroyer (Surf/JP)": (1, 3, 110, 4, 0, 0, 0),
    "Submarine (Sub/JP)": (1, 4, 110, 5, 0, 0, 0),
    "AAM Missile (Munition)": (2, 2, 110, 1, 2, 0, 0),
    "Radar Emitter (Custom)": (1, 1, 110, 28, 0, 0, 0),
}

DR_ALGORITHMS = {
    0: "0: Other",
    1: "1: Static",
    2: "2: DRM (F,P,W)",
    3: "3: DRM (R,P,W)",
    4: "4: DRM (R,V,W)",
    5: "5: DRM (F,V,W)",
    6: "6: DRM (F,P,B)",
    7: "7: DRM (R,P,B)",
    8: "8: DRM (R,V,B)",
    9: "9: DRM (F,V,B)",
}
DR_BY_LABEL = {v: k for k, v in DR_ALGORITHMS.items()}

CHARSET_LABELS = {
    0: "0: Unused",
    1: "1: ASCII",
    2: "2: Army GFX",
    3: "3: Digit Chevron",
}
CHARSET_BY_LABEL = {v: k for k, v in CHARSET_LABELS.items()}

DETONATION_RESULTS = {
    0: "0: Other",
    1: "1: Entity Impact",
    2: "2: Entity Proximate",
    3: "3: Ground Impact",
    4: "4: Ground Proximate",
    5: "5: Detonation",
    6: "6: None / Dud",
    7: "7: HE Hit Small",
    8: "8: HE Hit Medium",
    9: "9: HE Hit Large",
    10: "10: Armor-Piercing Hit",
    11: "11: Dirt Blast Small",
    17: "17: Air Hit",
    18: "18: Air Burst",
    25: "25: Kill w/o Debris",
}
DET_BY_LABEL = {v: k for k, v in DETONATION_RESULTS.items()}

DAMAGE_LABELS = {0: "0: None", 1: "1: Slight", 2: "2: Moderate", 3: "3: Destroyed"}
SMOKE_LABELS = {0: "0: None", 1: "1: Smoke Plume", 2: "2: Engine Smoke", 3: "3: Both"}
TRAIL_LABELS = {0: "0: None", 1: "1: Small", 2: "2: Medium", 3: "3: Large"}


# =============================================================================
# Bit Clamp & Parse Utilities
# =============================================================================
def u8(val: int) -> int:
    return max(0, min(255, int(val)))


def u16(val: int) -> int:
    return max(0, min(65535, int(val)))


def u32(val: int) -> int:
    return max(0, min(0xFFFFFFFF, int(val)))


def parse_int_any(text: str, default: int = 0) -> int:
    s = text.strip()
    if not s:
        return default
    return int(s, 0)


def parse_hex_bytes(text: str, length: int) -> bytes:
    clean = text.strip().replace(" ", "").replace(":", "").replace("-", "")
    if clean.lower().startswith("0x"):
        clean = clean[2:]
    if not clean:
        return b"\x00" * length
    if len(clean) % 2 == 1:
        clean = "0" + clean
    raw = bytes.fromhex(clean)
    return raw[:length].ljust(length, b"\x00")


def bytes_to_hex(raw: bytes) -> str:
    return raw.hex().upper()


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


# =============================================================================
# DIS (IEEE 1278.1 v6 / v7) Constants & Struct Definitions
# =============================================================================
PDU_TYPE_ENTITY_STATE = 1
PDU_TYPE_FIRE = 2
PDU_TYPE_DETONATION = 3
FAMILY_ENTITY_INFO = 1
FAMILY_WARFARE = 2

HEADER_FMT = ">BBBBIHBB"         # 12 bytes (ver, ex, type, fam, ts, len, status, pad)
ENTITY_ID_FMT = ">HHH"           # 6 bytes
ENTITY_META_FMT = ">BB"          # 2 bytes (force_id, num_artic_params)
ENTITY_TYPE_FMT = ">BBHBBBB"     # 8 bytes
KINEMATICS_FMT = ">fffdddfff"    # 48 bytes (vel, loc, ori)
UINT32_FMT = ">I"                # 4 bytes
DR_FMT = ">B15sffffff"           # 40 bytes (algo, other[15], acc[3], ang_vel[3])
MARKING_FMT = ">B11s"            # 12 bytes (charset, text[11])
ARTIC_FMT = ">BBHIff"            # 16 bytes (record_type, change, attached_to, param_type, val, pad)
BURST_TAIL_FMT = ">HHHH"         # 8 bytes (warhead, fuse, qty, rate)
FIRE_TAIL_FMT = ">ffff"          # 16 bytes (vx, vy, vz, range)
DET_TAIL_FMT = ">fffBBH"         # 16 bytes (loc_ent[3], result, num_artic, pad)

ESPDU_BASE_LENGTH = 144
FIRE_PDU_LENGTH = 96
DETONATION_BASE_LENGTH = 104
ARTIC_LENGTH = 16


def make_dis_timestamp(absolute: bool = False, now: Optional[float] = None) -> int:
    t = time.time() if now is None else now
    ticks = int((t % 3600.0) * (2147483647.0 / 3600.0))
    return ((ticks << 1) | (1 if absolute else 0)) & 0xFFFFFFFF


def encode_marking(text: str) -> bytes:
    return text.strip().encode("ascii", errors="replace")[:11].ljust(11, b"\x00")


def decode_marking(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip() or "UNKNOWN"


@dataclass(frozen=True)
class EntityID:
    site: int = 1
    app: int = 1
    entity: int = 1

    def as_tuple(self) -> Tuple[int, int, int]:
        return (u16(self.site), u16(self.app), u16(self.entity))

    def __str__(self) -> str:
        return f"{self.site}:{self.app}:{self.entity}"


@dataclass(frozen=True)
class EntityType:
    kind: int = 1
    domain: int = 2
    country: int = 110
    category: int = 1
    subcategory: int = 0
    specific: int = 0
    extra: int = 0

    def as_tuple(self) -> Tuple[int, int, int, int, int, int, int]:
        return (
            u8(self.kind), u8(self.domain), u16(self.country),
            u8(self.category), u8(self.subcategory), u8(self.specific), u8(self.extra),
        )

    def __str__(self) -> str:
        return f"{self.kind}.{self.domain}.{self.country}.{self.category}.{self.subcategory}.{self.specific}.{self.extra}"


@dataclass
class ArticulationParam:
    record_type: int = 0          # 0=Articulated, 1=Attached
    change_indicator: int = 0
    part_attached_to: int = 0
    param_type: int = 4096        # e.g. 4096 = primary turret azimuth
    param_value: float = 0.0

    def pack(self) -> bytes:
        return struct.pack(
            ARTIC_FMT,
            u8(self.record_type),
            u8(self.change_indicator),
            u16(self.part_attached_to),
            u32(self.param_type),
            float(self.param_value),
            0.0,
        )

    @classmethod
    def unpack(cls, data: bytes, offset: int) -> "ArticulationParam":
        rtype, chg, att, ptype, pval, _pad = struct.unpack_from(ARTIC_FMT, data, offset)
        return cls(rtype, chg, att, ptype, pval)

    def __str__(self) -> str:
        return f"T:{self.record_type} C:{self.change_indicator} A:{self.part_attached_to} PT:{self.param_type} V:{self.param_value:.2f}"


@dataclass
class EntityStatePDU:
    protocol_version: int
    exercise_id: int
    pdu_status: int
    timestamp: int
    entity_id: EntityID
    force_id: int
    entity_type: EntityType
    alt_entity_type: EntityType
    velocity_xyz: Tuple[float, float, float]
    location_xyz: Tuple[float, float, float]
    orientation_rtp: Tuple[float, float, float]  # psi, theta, phi (rad)
    appearance: int = 0
    dr_algorithm: int = 2
    dr_other_params: bytes = b"\x00" * 15
    dr_lin_acc: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    dr_ang_vel: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    marking_charset: int = 1
    marking: str = "NODE-01"
    capabilities: int = 0
    artic_params: List[ArticulationParam] = field(default_factory=list)

    def pack(self) -> bytes:
        n_art = u8(len(self.artic_params))
        total_len = ESPDU_BASE_LENGTH + n_art * ARTIC_LENGTH
        header = struct.pack(
            HEADER_FMT,
            u8(self.protocol_version), u8(self.exercise_id),
            PDU_TYPE_ENTITY_STATE, FAMILY_ENTITY_INFO,
            u32(self.timestamp), u16(total_len),
            u8(self.pdu_status) if self.protocol_version >= 7 else 0, 0,
        )
        eid = struct.pack(ENTITY_ID_FMT, *self.entity_id.as_tuple())
        meta = struct.pack(ENTITY_META_FMT, u8(self.force_id), n_art)
        etype = struct.pack(ENTITY_TYPE_FMT, *self.entity_type.as_tuple())
        aetype = struct.pack(ENTITY_TYPE_FMT, *self.alt_entity_type.as_tuple())
        kin = struct.pack(KINEMATICS_FMT, *self.velocity_xyz, *self.location_xyz, *self.orientation_rtp)
        app = struct.pack(UINT32_FMT, u32(self.appearance))
        other15 = self.dr_other_params[:15].ljust(15, b"\x00")
        dr = struct.pack(DR_FMT, u8(self.dr_algorithm), other15, *self.dr_lin_acc, *self.dr_ang_vel)
        mark = struct.pack(MARKING_FMT, u8(self.marking_charset), encode_marking(self.marking))
        caps = struct.pack(UINT32_FMT, u32(self.capabilities))
        arts = b"".join(p.pack() for p in self.artic_params[:n_art])
        return header + eid + meta + etype + aetype + kin + app + dr + mark + caps + arts

    @classmethod
    def unpack(cls, data: bytes) -> "EntityStatePDU":
        if len(data) < ESPDU_BASE_LENGTH:
            raise ValueError(f"ESPDU too short: {len(data)} bytes")
        off = 0
        ver, ex_id, _ptype, _fam, ts, _length, pstatus, _pad = struct.unpack_from(HEADER_FMT, data, off)
        off += 12
        eid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off))
        off += 6
        force_id, num_art = struct.unpack_from(ENTITY_META_FMT, data, off)
        off += 2
        et = EntityType(*struct.unpack_from(ENTITY_TYPE_FMT, data, off))
        off += 8
        aet = EntityType(*struct.unpack_from(ENTITY_TYPE_FMT, data, off))
        off += 8
        vx, vy, vz, lx, ly, lz, psi, theta, phi = struct.unpack_from(KINEMATICS_FMT, data, off)
        off += 48
        (appearance,) = struct.unpack_from(UINT32_FMT, data, off)
        off += 4
        dr_algo, dr_other, ax, ay, az, wx, wy, wz = struct.unpack_from(DR_FMT, data, off)
        off += 40
        charset, raw_mark = struct.unpack_from(MARKING_FMT, data, off)
        off += 12
        (caps,) = struct.unpack_from(UINT32_FMT, data, off)
        off += 4

        arts: List[ArticulationParam] = []
        for _ in range(num_art):
            if off + ARTIC_LENGTH <= len(data):
                arts.append(ArticulationParam.unpack(data, off))
                off += ARTIC_LENGTH

        return cls(
            protocol_version=ver, exercise_id=ex_id, pdu_status=pstatus, timestamp=ts,
            entity_id=eid, force_id=force_id, entity_type=et, alt_entity_type=aet,
            velocity_xyz=(vx, vy, vz), location_xyz=(lx, ly, lz), orientation_rtp=(psi, theta, phi),
            appearance=appearance, dr_algorithm=dr_algo, dr_other_params=dr_other,
            dr_lin_acc=(ax, ay, az), dr_ang_vel=(wx, wy, wz),
            marking_charset=charset, marking=decode_marking(raw_mark),
            capabilities=caps, artic_params=arts,
        )


@dataclass
class FirePDU:
    protocol_version: int
    exercise_id: int
    pdu_status: int
    timestamp: int
    firing_entity_id: EntityID
    target_entity_id: EntityID
    munition_entity_id: EntityID
    event_id: EntityID
    fire_mission_index: int
    location_xyz: Tuple[float, float, float]
    munition_type: EntityType
    warhead: int
    fuse: int
    quantity: int
    rate: int
    velocity_xyz: Tuple[float, float, float]
    range_m: float

    def pack(self) -> bytes:
        header = struct.pack(
            HEADER_FMT,
            u8(self.protocol_version), u8(self.exercise_id),
            PDU_TYPE_FIRE, FAMILY_WARFARE,
            u32(self.timestamp), FIRE_PDU_LENGTH,
            u8(self.pdu_status) if self.protocol_version >= 7 else 0, 0,
        )
        ids = (
            struct.pack(ENTITY_ID_FMT, *self.firing_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.target_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.munition_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.event_id.as_tuple())
            + struct.pack(UINT32_FMT, u32(self.fire_mission_index))
        )
        loc = struct.pack(">ddd", *self.location_xyz)
        burst = struct.pack(ENTITY_TYPE_FMT, *self.munition_type.as_tuple()) + struct.pack(
            BURST_TAIL_FMT, u16(self.warhead), u16(self.fuse), u16(self.quantity), u16(self.rate)
        )
        tail = struct.pack(FIRE_TAIL_FMT, *self.velocity_xyz, float(self.range_m))
        return header + ids + loc + burst + tail

    @classmethod
    def unpack(cls, data: bytes) -> "FirePDU":
        if len(data) < FIRE_PDU_LENGTH:
            raise ValueError(f"FirePDU too short: {len(data)} bytes")
        off = 0
        ver, ex_id, _ptype, _fam, ts, _length, pstatus, _pad = struct.unpack_from(HEADER_FMT, data, off)
        off += 12
        fid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        tid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        mid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        evid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        (fmi,) = struct.unpack_from(UINT32_FMT, data, off); off += 4
        lx, ly, lz = struct.unpack_from(">ddd", data, off); off += 24
        mt = EntityType(*struct.unpack_from(ENTITY_TYPE_FMT, data, off)); off += 8
        warhead, fuse, qty, rate = struct.unpack_from(BURST_TAIL_FMT, data, off); off += 8
        vx, vy, vz, rng = struct.unpack_from(FIRE_TAIL_FMT, data, off)
        return cls(
            ver, ex_id, pstatus, ts, fid, tid, mid, evid, fmi,
            (lx, ly, lz), mt, warhead, fuse, qty, rate, (vx, vy, vz), rng,
        )


@dataclass
class DetonationPDU:
    protocol_version: int
    exercise_id: int
    pdu_status: int
    timestamp: int
    firing_entity_id: EntityID
    target_entity_id: EntityID
    munition_entity_id: EntityID
    event_id: EntityID
    velocity_xyz: Tuple[float, float, float]
    location_xyz: Tuple[float, float, float]
    munition_type: EntityType
    warhead: int
    fuse: int
    quantity: int
    rate: int
    location_in_entity: Tuple[float, float, float]
    detonation_result: int
    artic_params: List[ArticulationParam] = field(default_factory=list)

    def pack(self) -> bytes:
        n_art = u8(len(self.artic_params))
        total_len = DETONATION_BASE_LENGTH + n_art * ARTIC_LENGTH
        header = struct.pack(
            HEADER_FMT,
            u8(self.protocol_version), u8(self.exercise_id),
            PDU_TYPE_DETONATION, FAMILY_WARFARE,
            u32(self.timestamp), u16(total_len),
            u8(self.pdu_status) if self.protocol_version >= 7 else 0, 0,
        )
        ids = (
            struct.pack(ENTITY_ID_FMT, *self.firing_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.target_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.munition_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.event_id.as_tuple())
        )
        vel = struct.pack(">fff", *self.velocity_xyz)
        loc = struct.pack(">ddd", *self.location_xyz)
        burst = struct.pack(ENTITY_TYPE_FMT, *self.munition_type.as_tuple()) + struct.pack(
            BURST_TAIL_FMT, u16(self.warhead), u16(self.fuse), u16(self.quantity), u16(self.rate)
        )
        tail = struct.pack(DET_TAIL_FMT, *self.location_in_entity, u8(self.detonation_result), n_art, 0)
        arts = b"".join(p.pack() for p in self.artic_params[:n_art])
        return header + ids + vel + loc + burst + tail + arts

    @classmethod
    def unpack(cls, data: bytes) -> "DetonationPDU":
        if len(data) < DETONATION_BASE_LENGTH:
            raise ValueError(f"DetonationPDU too short: {len(data)} bytes")
        off = 0
        ver, ex_id, _ptype, _fam, ts, _length, pstatus, _pad = struct.unpack_from(HEADER_FMT, data, off)
        off += 12
        fid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        tid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        mid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        evid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off)); off += 6
        vx, vy, vz = struct.unpack_from(">fff", data, off); off += 12
        lx, ly, lz = struct.unpack_from(">ddd", data, off); off += 24
        mt = EntityType(*struct.unpack_from(ENTITY_TYPE_FMT, data, off)); off += 8
        warhead, fuse, qty, rate = struct.unpack_from(BURST_TAIL_FMT, data, off); off += 8
        ex, ey, ez, result, num_art, _pad2 = struct.unpack_from(DET_TAIL_FMT, data, off); off += 16
        arts: List[ArticulationParam] = []
        for _ in range(num_art):
            if off + ARTIC_LENGTH <= len(data):
                arts.append(ArticulationParam.unpack(data, off))
                off += ARTIC_LENGTH
        return cls(
            ver, ex_id, pstatus, ts, fid, tid, mid, evid,
            (vx, vy, vz), (lx, ly, lz), mt, warhead, fuse, qty, rate,
            (ex, ey, ez), result, arts,
        )


# =============================================================================
# WGS-84 Geodetic <-> ECEF <-> ENU & Strict NED <-> ECEF Euler Orientation
# =============================================================================
def _mat3_mul(a: List[List[float]], b: List[List[float]]) -> List[List[float]]:
    return [
        [sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]


def _mat3_t(a: List[List[float]]) -> List[List[float]]:
    return [[a[j][i] for j in range(3)] for i in range(3)]


def _euler_to_mat3(psi: float, theta: float, phi: float) -> List[List[float]]:
    cy, sy = math.cos(psi), math.sin(psi)
    cp, sp = math.cos(theta), math.sin(theta)
    cr, sr = math.cos(phi), math.sin(phi)
    return [
        [cp * cy, sr * sp * cy - cr * sy, cr * sp * cy + sr * sy],
        [cp * sy, sr * sp * sy + cr * cy, cr * sp * sy - sr * cy],
        [-sp, sr * cp, cr * cp],
    ]


def _mat3_to_euler(r: List[List[float]]) -> Tuple[float, float, float]:
    sp = clamp(-r[2][0], -1.0, 1.0)
    theta = math.asin(sp)
    if abs(math.cos(theta)) > 1e-6:
        psi = math.atan2(r[1][0], r[0][0])
        phi = math.atan2(r[2][1], r[2][2])
    else:
        psi = math.atan2(-r[0][1], r[1][1])
        phi = 0.0
    return psi, theta, phi


class GeoConverter:
    A = 6378137.0
    F = 1.0 / 298.257223563
    E2 = F * (2.0 - F)

    def __init__(self, ref_lat_deg: float = 34.6937, ref_lon_deg: float = 135.5023, ref_alt_m: float = 0.0):
        self.set_origin(ref_lat_deg, ref_lon_deg, ref_alt_m)

    def set_origin(self, ref_lat_deg: float, ref_lon_deg: float, ref_alt_m: float) -> None:
        self.ref_lat_deg = ref_lat_deg
        self.ref_lon_deg = ref_lon_deg
        self.ref_alt_m = ref_alt_m
        self.ref_lat = math.radians(ref_lat_deg)
        self.ref_lon = math.radians(ref_lon_deg)
        self.sin_lat = math.sin(self.ref_lat)
        self.cos_lat = math.cos(self.ref_lat)
        self.sin_lon = math.sin(self.ref_lon)
        self.cos_lon = math.cos(self.ref_lon)
        self.ref_x, self.ref_y, self.ref_z = self.geodetic_to_ecef(ref_lat_deg, ref_lon_deg, ref_alt_m)

    def geodetic_to_ecef(self, lat_deg: float, lon_deg: float, alt_m: float) -> Tuple[float, float, float]:
        lat, lon = math.radians(lat_deg), math.radians(lon_deg)
        s_lat, c_lat = math.sin(lat), math.cos(lat)
        n = self.A / math.sqrt(1.0 - self.E2 * s_lat * s_lat)
        return (
            (n + alt_m) * c_lat * math.cos(lon),
            (n + alt_m) * c_lat * math.sin(lon),
            (n * (1.0 - self.E2) + alt_m) * s_lat,
        )

    def ecef_to_geodetic(self, x: float, y: float, z: float) -> Tuple[float, float, float]:
        lon = math.atan2(y, x)
        p = math.hypot(x, y)
        lat = math.atan2(z, p * (1.0 - self.E2))
        alt = 0.0
        for _ in range(5):
            s_lat = math.sin(lat)
            n = self.A / math.sqrt(1.0 - self.E2 * s_lat * s_lat)
            alt = p / max(math.cos(lat), 1e-12) - n
            lat = math.atan2(z, p * (1.0 - self.E2 * n / max(n + alt, 1e-6)))
        return math.degrees(lat), math.degrees(lon), alt

    def enu_vec_to_ecef(self, e: float, n: float, u: float) -> Tuple[float, float, float]:
        return (
            -self.sin_lon * e - self.sin_lat * self.cos_lon * n + self.cos_lat * self.cos_lon * u,
            self.cos_lon * e - self.sin_lat * self.sin_lon * n + self.cos_lat * self.sin_lon * u,
            self.cos_lat * n + self.sin_lat * u,
        )

    def enu_to_ecef(self, e: float, n: float, u: float) -> Tuple[float, float, float]:
        dx, dy, dz = self.enu_vec_to_ecef(e, n, u)
        return (self.ref_x + dx, self.ref_y + dy, self.ref_z + dz)

    def ecef_to_enu(self, x: float, y: float, z: float) -> Tuple[float, float, float]:
        return self.ecef_vec_to_enu(x - self.ref_x, y - self.ref_y, z - self.ref_z)

    def ecef_vec_to_enu(self, dx: float, dy: float, dz: float) -> Tuple[float, float, float]:
        return (
            -self.sin_lon * dx + self.cos_lon * dy,
            -self.sin_lat * self.cos_lon * dx - self.sin_lat * self.sin_lon * dy + self.cos_lat * dz,
            self.cos_lat * self.cos_lon * dx + self.cos_lat * self.sin_lon * dy + self.sin_lat * dz,
        )

    def _r_ecef_ned(self, lat_deg: float, lon_deg: float) -> List[List[float]]:
        lat, lon = math.radians(lat_deg), math.radians(lon_deg)
        sl, cl = math.sin(lat), math.cos(lat)
        so, co = math.sin(lon), math.cos(lon)
        return [
            [-sl * co, -so, -cl * co],
            [-sl * so, co, -cl * so],
            [cl, 0.0, -sl],
        ]

    def ned_euler_to_ecef_euler(
        self, lat_deg: float, lon_deg: float, yaw_deg: float, pitch_deg: float, roll_deg: float
    ) -> Tuple[float, float, float]:
        r_en = self._r_ecef_ned(lat_deg, lon_deg)
        r_nb = _euler_to_mat3(math.radians(yaw_deg), math.radians(pitch_deg), math.radians(roll_deg))
        return _mat3_to_euler(_mat3_mul(r_en, r_nb))

    def ecef_euler_to_ned_euler(
        self, lat_deg: float, lon_deg: float, psi: float, theta: float, phi: float
    ) -> Tuple[float, float, float]:
        r_en = self._r_ecef_ned(lat_deg, lon_deg)
        r_eb = _euler_to_mat3(psi, theta, phi)
        yaw, pitch, roll = _mat3_to_euler(_mat3_mul(_mat3_t(r_en), r_eb))
        return math.degrees(yaw) % 360.0, math.degrees(pitch), math.degrees(roll)


# =============================================================================
# Entity & Radar Data Structures
# =============================================================================
@dataclass
class LocalEntity:
    entity_id: EntityID
    force_id: int = 1
    marking: str = "ALPHA-01"
    marking_charset: int = 1
    entity_type: EntityType = field(default_factory=EntityType)
    alt_entity_type: EntityType = field(default_factory=EntityType)
    east: float = 0.0
    north: float = 0.0
    alt: float = 120.0
    heading_deg: float = 45.0
    pitch_deg: float = 0.0
    roll_deg: float = 0.0
    speed_mps: float = 110.0
    appearance: int = 0x00400000  # Power plant ON (bit 22)
    capabilities: int = 0
    dr_algorithm: int = 2
    dr_other_hex: str = "00" * 15
    dr_lin_acc: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    dr_ang_vel: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    artic_params: List[ArticulationParam] = field(default_factory=list)
    radar_range_m: float = 2000.0
    radar_fov_deg: float = 360.0
    auto_patrol: bool = True
    waypoint: Optional[Tuple[float, float]] = None
    trail: Deque[Tuple[float, float]] = field(default_factory=lambda: deque(maxlen=65))


@dataclass
class RemoteEntity:
    entity_id: EntityID
    protocol_version: int
    exercise_id: int
    pdu_status: int
    force_id: int
    entity_type: EntityType
    alt_entity_type: EntityType
    marking: str
    marking_charset: int
    east: float
    north: float
    alt: float
    ve: float
    vn: float
    vu: float
    heading_deg: float
    pitch_deg: float
    roll_deg: float
    speed_mps: float
    appearance: int
    capabilities: int
    dr_algorithm: int
    dr_other_hex: str
    dr_lin_acc: Tuple[float, float, float]
    dr_ang_vel: Tuple[float, float, float]
    artic_params: List[ArticulationParam]
    last_seen: float
    addr: Tuple[str, int]
    trail: Deque[Tuple[float, float]] = field(default_factory=lambda: deque(maxlen=65))


@dataclass
class RadarTrack:
    observer_id: str
    observer_marking: str
    observer_is_local: bool
    observer_pos: Tuple[float, float]
    target_id: str
    target_marking: str
    target_is_local: bool
    target_pos: Tuple[float, float]
    target_force: int
    range_m: float
    bearing_deg: float
    alt_diff_m: float
    status: str  # "MUTUAL", "LOCK", "WARN"


@dataclass
class FireEffect:
    start_e: float
    start_n: float
    end_e: float
    end_n: float
    color: str
    created_at: float
    duration: float = 1.4


@dataclass
class DetonationEffect:
    e: float
    n: float
    color: str
    result_code: int
    created_at: float
    duration: float = 1.6


# =============================================================================
# UDP Network Node (Unicast / Broadcast / Multicast)
# =============================================================================
class DISNetworkNode:
    def __init__(self, rx_queue: "queue.Queue[Tuple[str, object]]"):
        self.rx_queue = rx_queue
        self.sock: Optional[socket.socket] = None
        self.rx_thread: Optional[threading.Thread] = None
        self.stop_event = threading.Event()
        self.remote_addr: Optional[Tuple[str, int]] = None
        self.tx_count = 0
        self.rx_count = 0
        self.last_tx_info = "-"
        self.last_rx_info = "-"
        self.connected = False

    def start(self, local_ip: str, local_port: int, remote_ip: str, remote_port: int, mcast_ttl: int = 2) -> None:
        self.stop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)

        r_ip_obj = ipaddress.ip_address(remote_ip)
        is_mcast = r_ip_obj.is_multicast
        bind_ip = "0.0.0.0" if (is_mcast and local_ip == "127.0.0.1") else local_ip
        sock.bind((bind_ip, local_port))

        if is_mcast:
            mreq = struct.pack("4s4s", socket.inet_aton(remote_ip), socket.inet_aton("0.0.0.0"))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, max(1, min(64, mcast_ttl)))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)

        self.sock = sock
        self.remote_addr = (remote_ip, remote_port)
        self.stop_event.clear()
        self.connected = True
        self.rx_thread = threading.Thread(target=self._recv_loop, daemon=True)
        self.rx_thread.start()

    def stop(self) -> None:
        self.connected = False
        self.stop_event.set()
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        if self.rx_thread is not None and self.rx_thread.is_alive():
            self.rx_thread.join(timeout=0.5)
        self.rx_thread = None

    def send_pdu(self, payload: bytes, tag: str) -> bool:
        if not self.connected or self.sock is None or self.remote_addr is None:
            return False
        try:
            self.sock.sendto(payload, self.remote_addr)
            self.tx_count += 1
            self.last_tx_info = f"{tag} ({len(payload)}B) {payload[:12].hex().upper()}"
            return True
        except OSError as exc:
            self.rx_queue.put(("error", f"TX failed: {exc}"))
            return False

    def _recv_loop(self) -> None:
        while not self.stop_event.is_set() and self.sock is not None:
            try:
                data, addr = self.sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break

            if len(data) < 12:
                continue
            ver, _ex_id, pdu_type, _fam, _ts, _length, _status, _pad = struct.unpack_from(HEADER_FMT, data, 0)
            if ver not in (6, 7):
                self.rx_queue.put(("info", f"Ignored PDU ver={ver} from {addr[0]}:{addr[1]}"))
                continue

            try:
                if pdu_type == PDU_TYPE_ENTITY_STATE:
                    pdu = EntityStatePDU.unpack(data)
                    self.rx_count += 1
                    self.last_rx_info = f"ESPDU ({len(data)}B) {data[:12].hex().upper()}"
                    self.rx_queue.put(("espdu", (pdu, addr)))
                elif pdu_type == PDU_TYPE_FIRE:
                    pdu = FirePDU.unpack(data)
                    self.rx_count += 1
                    self.last_rx_info = f"FIRE ({len(data)}B) {data[:12].hex().upper()}"
                    self.rx_queue.put(("fire", (pdu, addr)))
                elif pdu_type == PDU_TYPE_DETONATION:
                    pdu = DetonationPDU.unpack(data)
                    self.rx_count += 1
                    self.last_rx_info = f"DET ({len(data)}B) {data[:12].hex().upper()}"
                    self.rx_queue.put(("det", (pdu, addr)))
            except ValueError as exc:
                self.rx_queue.put(("error", f"RX parse error: {exc}"))


# =============================================================================
# Scrollable Frame Helper (Dark HUD)
# =============================================================================
class ScrollableFrame(tk.Frame):
    def __init__(self, parent: tk.Widget, bg: str = THEME["bg_panel"]):
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vsb.set)

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win_id, width=e.width))
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def _on_wheel(self, event: tk.Event) -> None:
        if getattr(event, "num", None) == 4:
            self.canvas.yview_scroll(-1, "units")
        elif getattr(event, "num", None) == 5:
            self.canvas.yview_scroll(1, "units")
        elif getattr(event, "delta", 0):
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _bind_wheel(self, _e: tk.Event) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        self.canvas.bind_all("<Button-4>", self._on_wheel)
        self.canvas.bind_all("<Button-5>", self._on_wheel)

    def _unbind_wheel(self, _e: tk.Event) -> None:
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")


# =============================================================================
# Main Simulator Application
# =============================================================================
class DISSimulatorApp:
    RANGE_STEPS = [1000.0, 2000.0, 2500.0, 4000.0, 6000.0, 10000.0, 20000.0]
    ENTITY_TIMEOUT_S = 8.0

    def __init__(self, root: tk.Tk, args: argparse.Namespace):
        self.root = root
        self.root.title("DIS // Full-Parameter Tactical Simulator (IEEE 1278.1 v6/v7)")
        self.root.geometry("1360x820")
        self.root.minsize(1120, 680)
        self.root.configure(bg=THEME["bg_root"])

        self.geo = GeoConverter(args.ref_lat, args.ref_lon, args.ref_alt)
        self.rx_queue: "queue.Queue[Tuple[str, object]]" = queue.Queue()
        self.net = DISNetworkNode(self.rx_queue)

        self.range_idx = 2  # 2500m default
        self.radar_range_scale = self.RANGE_STEPS[self.range_idx]
        self.sweep_angle = 0.0
        self.last_frame_t = time.monotonic()
        self.last_tx_t = 0.0
        self.event_seq = 1
        self.closing = False
        self.after_id: Optional[str] = None
        self.pressed_keys: Set[str] = set()
        self._loading_ui = False

        # Entities
        self.local_entities: List[LocalEntity] = []
        self.selected_idx = 0
        self.remote_entities: Dict[Tuple[int, int, int], RemoteEntity] = {}
        self.radar_tracks: List[RadarTrack] = []
        self.fire_effects: List[FireEffect] = []
        self.det_effects: List[DetonationEffect] = []
        self.pending_detonations: List[Tuple[float, LocalEntity, EntityID, EntityID, Tuple[float, float, float], Tuple[float, float, float]]] = []

        # Create initial local entities from CLI args
        base_force = FORCE_BY_LABEL.get(args.force.upper(), 1)
        count = max(1, min(20, args.entities))
        for i in range(count):
            ang = (2.0 * math.pi * i) / max(count, 1)
            dist = 0.0 if count == 1 else 650.0
            mk = args.marking if i == 0 else f"{args.marking[:7]}-{i + 1:02d}"
            self.local_entities.append(
                LocalEntity(
                    entity_id=EntityID(args.site, args.app, args.entity + i),
                    force_id=base_force,
                    marking=mk,
                    east=dist * math.sin(ang),
                    north=dist * math.cos(ang),
                    heading_deg=(45.0 + i * 90.0) % 360.0,
                )
            )
        self.next_entity_num = args.entity + count

        # --- Global / Header / Network Variables ---
        self.var_local_ip = tk.StringVar(value=args.local_ip)
        self.var_local_port = tk.StringVar(value=str(args.local_port))
        self.var_remote_ip = tk.StringVar(value=args.remote_ip)
        self.var_remote_port = tk.StringVar(value=str(args.remote_port))
        self.var_mcast_ttl = tk.StringVar(value="2")
        self.var_proto_ver = tk.StringVar(value="6")
        self.var_exercise = tk.StringVar(value=str(args.exercise))
        self.var_pdu_status = tk.StringVar(value="0x00")
        self.var_ts_abs = tk.BooleanVar(value=False)
        self.var_strict_ori = tk.BooleanVar(value=True)
        self.var_dr_extrap = tk.BooleanVar(value=True)
        self.var_ignore_self = tk.BooleanVar(value=True)
        self.var_tx_hz = tk.DoubleVar(value=2.0)
        self.var_ref_lat = tk.StringVar(value=f"{args.ref_lat:.4f}")
        self.var_ref_lon = tk.StringVar(value=f"{args.ref_lon:.4f}")
        self.var_ref_alt = tk.StringVar(value=f"{args.ref_alt:.1f}")
        self.var_radar_rule = tk.StringVar(value="DIFF_FORCE")
        self.var_hide_undetected = tk.BooleanVar(value=False)
        self.var_remote_radar_rng = tk.StringVar(value="2000")
        self.var_remote_radar_fov = tk.StringVar(value="360")
        self.var_show_rings = tk.BooleanVar(value=True)

        # --- Selected Entity Variables (ENT Tab) ---
        self.var_e_site = tk.StringVar()
        self.var_e_app = tk.StringVar()
        self.var_e_ent = tk.StringVar()
        self.var_e_force = tk.StringVar(value="FRIENDLY")
        self.var_e_marking = tk.StringVar()
        self.var_e_charset = tk.StringVar(value=CHARSET_LABELS[1])
        self.var_e_preset = tk.StringVar(value=list(ENTITY_TYPE_PRESETS.keys())[0])
        self.var_et = [tk.StringVar() for _ in range(7)]
        self.var_aet = [tk.StringVar() for _ in range(7)]
        self.var_e_east = tk.StringVar()
        self.var_e_north = tk.StringVar()
        self.var_e_alt = tk.StringVar()
        self.var_e_hdg = tk.StringVar()
        self.var_e_pitch = tk.StringVar()
        self.var_e_roll = tk.StringVar()
        self.var_e_speed = tk.DoubleVar(value=110.0)
        self.var_e_rrng = tk.DoubleVar(value=2000.0)
        self.var_e_rfov = tk.DoubleVar(value=360.0)
        self.var_e_autopatrol = tk.BooleanVar(value=True)

        # --- Extended DIS Variables (EXT Tab) ---
        self.var_app_hex = tk.StringVar(value="0x00400000")
        self.var_app_paint = tk.BooleanVar()
        self.var_app_mobkill = tk.BooleanVar()
        self.var_app_firekill = tk.BooleanVar()
        self.var_app_damage = tk.StringVar(value=DAMAGE_LABELS[0])
        self.var_app_smoke = tk.StringVar(value=SMOKE_LABELS[0])
        self.var_app_trail = tk.StringVar(value=TRAIL_LABELS[0])
        self.var_app_headlight = tk.BooleanVar()
        self.var_app_taillight = tk.BooleanVar()
        self.var_app_brakelight = tk.BooleanVar()
        self.var_app_flaming = tk.BooleanVar()
        self.var_app_launch = tk.BooleanVar()
        self.var_app_frozen = tk.BooleanVar()
        self.var_app_power = tk.BooleanVar(value=True)
        self.var_app_deact = tk.BooleanVar()

        self.var_cap_hex = tk.StringVar(value="0x00000000")
        self.var_cap_ammo = tk.BooleanVar()
        self.var_cap_fuel = tk.BooleanVar()
        self.var_cap_rec = tk.BooleanVar()
        self.var_cap_rep = tk.BooleanVar()

        self.var_dr_algo = tk.StringVar(value=DR_ALGORITHMS[2])
        self.var_dr_other = tk.StringVar(value="00" * 15)
        self.var_dr_acc = [tk.StringVar(value="0.0") for _ in range(3)]
        self.var_dr_ang = [tk.StringVar(value="0.0") for _ in range(3)]

        self.var_art_rtype = tk.StringVar(value="0")
        self.var_art_chg = tk.StringVar(value="0")
        self.var_art_att = tk.StringVar(value="0")
        self.var_art_ptype = tk.StringVar(value="4096")
        self.var_art_pval = tk.StringVar(value="0.0")

        # --- Weapons / Fire & Detonation Variables (WEAP Tab) ---
        self.var_w_auto_target = tk.BooleanVar(value=True)
        self.var_w_tgt_site = tk.StringVar(value="0")
        self.var_w_tgt_app = tk.StringVar(value="0")
        self.var_w_tgt_ent = tk.StringVar(value="0")
        self.var_w_mun_site = tk.StringVar(value="1")
        self.var_w_mun_app = tk.StringVar(value="1")
        self.var_w_mun_ent = tk.StringVar(value="9001")
        self.var_w_fmi = tk.StringVar(value="0")
        self.var_w_mt = [tk.StringVar(value=v) for v in ("2", "2", "110", "1", "2", "0", "0")]
        self.var_w_warhead = tk.StringVar(value="1000")
        self.var_w_fuse = tk.StringVar(value="2000")
        self.var_w_qty = tk.StringVar(value="1")
        self.var_w_rate = tk.StringVar(value="1")
        self.var_w_speed = tk.StringVar(value="650.0")
        self.var_w_range = tk.StringVar(value="1500.0")
        self.var_w_det_res = tk.StringVar(value=DETONATION_RESULTS[1])
        self.var_w_loc_ent = [tk.StringVar(value="0.0") for _ in range(3)]
        self.var_w_auto_det = tk.BooleanVar(value=True)

        # --- Status / Telemetry Strings ---
        self.var_status = tk.StringVar(value="STANDBY")
        self.var_tx_rx = tk.StringVar(value="TX 0000  |  RX 0000")
        self.var_clock = tk.StringVar(value="")
        self.var_telemetry = tk.StringVar(value="")
        self.var_radar_alert = tk.StringVar(value="RADAR CLEAR")
        self.var_last_tx = tk.StringVar(value="LAST TX: -")
        self.var_last_rx = tk.StringVar(value="LAST RX: -")
        self.var_log_filter = tk.StringVar(value="ALL")
        self.var_ent_count = tk.StringVar(value=f"LOCAL: {len(self.local_entities)}")

        self._setup_styles()
        self._build_ui()
        self._bind_events()
        self._refresh_entity_tree()
        self._load_selected_to_ui()

        self.log_msg("DIS Full-Parameter Node ready. Use NET tab to link or ENT tab to spawn units.", THEME["cyan"], "INFO")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._loop()

    # -------------------------------------------------------------------------
    # Theme & Styles
    # -------------------------------------------------------------------------
    def _setup_styles(self) -> None:
        s = ttk.Style()
        s.theme_use("clam")

        s.configure("TNotebook", background=THEME["bg_root"], borderwidth=0)
        s.configure(
            "TNotebook.Tab",
            background=THEME["bg_panel"],
            foreground=THEME["text_dim"],
            padding=(12, 6),
            font=("Consolas", 9, "bold"),
            borderwidth=1,
            bordercolor=THEME["border"],
        )
        s.map(
            "TNotebook.Tab",
            background=[("selected", THEME["cyan_soft"])],
            foreground=[("selected", THEME["cyan"])],
        )

        s.configure(
            "Futuristic.TButton",
            background=THEME["cyan_soft"],
            foreground=THEME["cyan"],
            bordercolor=THEME["cyan"],
            borderwidth=1,
            padding=(8, 5),
            font=("Consolas", 9, "bold"),
        )
        s.map("Futuristic.TButton", background=[("active", "#115975")], foreground=[("active", THEME["text_main"])])

        s.configure(
            "Danger.TButton",
            background="#381020",
            foreground=THEME["crimson"],
            bordercolor=THEME["crimson"],
            borderwidth=1,
            padding=(8, 5),
            font=("Consolas", 9, "bold"),
        )
        s.map("Danger.TButton", background=[("active", "#5A1731")], foreground=[("active", THEME["text_main"])])

        s.configure(
            "Neutral.TButton",
            background=THEME["bg_card"],
            foreground=THEME["text_main"],
            bordercolor=THEME["border"],
            borderwidth=1,
            padding=(6, 4),
            font=("Consolas", 8),
        )
        s.map("Neutral.TButton", background=[("active", "#182946")])

        s.configure(
            "Dark.TCombobox",
            fieldbackground=THEME["bg_input"],
            background=THEME["bg_card"],
            foreground=THEME["text_main"],
            bordercolor=THEME["border"],
            arrowcolor=THEME["cyan"],
        )
        s.map("Dark.TCombobox", fieldbackground=[("readonly", THEME["bg_input"])], foreground=[("readonly", THEME["text_main"])])

        s.configure(
            "Dark.TCheckbutton",
            background=THEME["bg_panel"],
            foreground=THEME["text_main"],
            font=("Consolas", 8),
        )
        s.map("Dark.TCheckbutton", background=[("active", THEME["bg_panel"])], foreground=[("active", THEME["cyan"])])

        s.configure(
            "Dark.Treeview",
            background=THEME["bg_input"],
            fieldbackground=THEME["bg_input"],
            foreground=THEME["text_main"],
            bordercolor=THEME["border"],
            rowheight=20,
            font=("Consolas", 8),
        )
        s.configure(
            "Dark.Treeview.Heading",
            background=THEME["bg_card"],
            foreground=THEME["cyan"],
            bordercolor=THEME["border"],
            font=("Consolas", 8, "bold"),
        )
        s.map("Dark.Treeview", background=[("selected", THEME["cyan_soft"])], foreground=[("selected", THEME["cyan"])])

    # -------------------------------------------------------------------------
    # UI Builders
    # -------------------------------------------------------------------------
    def _lbl(self, parent: tk.Widget, text: str, fg: str = THEME["text_dim"], size: int = 8, bold: bool = False) -> tk.Label:
        return tk.Label(
            parent, text=text, bg=THEME["bg_panel"], fg=fg,
            font=("Consolas", size, "bold" if bold else "normal"),
        )

    def _entry(self, parent: tk.Widget, var: tk.StringVar, width: int = 10) -> tk.Entry:
        return tk.Entry(
            parent, textvariable=var, width=width,
            bg=THEME["bg_input"], fg=THEME["text_main"], insertbackground=THEME["cyan"],
            disabledbackground="#0A0F18", disabledforeground=THEME["text_dim"],
            relief=tk.FLAT, highlightthickness=1,
            highlightbackground=THEME["border"], highlightcolor=THEME["cyan"],
            font=("Consolas", 8),
        )

    def _card(self, parent: tk.Widget, title: str) -> tk.Frame:
        outer = tk.Frame(parent, bg=THEME["bg_panel"], highlightthickness=1, highlightbackground=THEME["border"])
        outer.pack(fill=tk.X, padx=6, pady=(6, 0))
        tk.Label(
            outer, text=title, bg=THEME["bg_panel"], fg=THEME["cyan"],
            font=("Consolas", 8, "bold"), anchor="w",
        ).pack(fill=tk.X, padx=8, pady=(6, 2))
        inner = tk.Frame(outer, bg=THEME["bg_panel"])
        inner.pack(fill=tk.X, padx=8, pady=(0, 8))
        return inner

    def _build_ui(self) -> None:
        # Header Bar
        hdr = tk.Frame(self.root, bg=THEME["bg_panel"], height=48, highlightthickness=1, highlightbackground=THEME["border"])
        hdr.pack(fill=tk.X, padx=8, pady=(8, 5))
        hdr.pack_propagate(False)

        left_h = tk.Frame(hdr, bg=THEME["bg_panel"])
        left_h.pack(side=tk.LEFT, padx=12)
        tk.Label(left_h, text="DIS // FULL-SPEC SIMULATOR", bg=THEME["bg_panel"], fg=THEME["cyan"], font=("Consolas", 13, "bold")).pack(side=tk.LEFT)
        tk.Label(left_h, text="  IEEE 1278.1 v6/v7", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 9)).pack(side=tk.LEFT, pady=(2, 0))

        self.lbl_radar_badge = tk.Label(
            hdr, textvariable=self.var_radar_alert, bg=THEME["bg_card"], fg=THEME["emerald"],
            font=("Consolas", 9, "bold"), padx=10, pady=3,
            highlightthickness=1, highlightbackground=THEME["border"],
        )
        self.lbl_radar_badge.pack(side=tk.LEFT, padx=18)

        right_h = tk.Frame(hdr, bg=THEME["bg_panel"])
        right_h.pack(side=tk.RIGHT, padx=12)
        tk.Label(right_h, textvariable=self.var_tx_rx, bg=THEME["bg_panel"], fg=THEME["text_main"], font=("Consolas", 9)).pack(side=tk.LEFT, padx=(0, 14))
        self.status_dot = tk.Canvas(right_h, width=10, height=10, bg=THEME["bg_panel"], highlightthickness=0)
        self.status_dot.pack(side=tk.LEFT, padx=(0, 5))
        self.dot_id = self.status_dot.create_oval(1, 1, 9, 9, fill=THEME["amber"], outline="")
        self.lbl_status = tk.Label(right_h, textvariable=self.var_status, bg=THEME["bg_panel"], fg=THEME["amber"], font=("Consolas", 9, "bold"))
        self.lbl_status.pack(side=tk.LEFT, padx=(0, 12))
        tk.Label(right_h, textvariable=self.var_clock, bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).pack(side=tk.LEFT)

        # Body Split
        body = tk.Frame(self.root, bg=THEME["bg_root"])
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        # Left: Scope + Telemetry + Radar Contact Monitor
        left = tk.Frame(body, bg=THEME["bg_panel"], highlightthickness=1, highlightbackground=THEME["border"])
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        scope_hdr = tk.Frame(left, bg=THEME["bg_panel"])
        scope_hdr.pack(fill=tk.X, padx=10, pady=(6, 3))
        self.lbl_scope_title = tk.Label(
            scope_hdr, text="TACTICAL SCOPE  [RNG 2.5 KM]", bg=THEME["bg_panel"],
            fg=THEME["text_dim"], font=("Consolas", 9, "bold"),
        )
        self.lbl_scope_title.pack(side=tk.LEFT)
        tk.Label(
            scope_hdr, text="L-CLICK: WAYPOINT  |  R-CLICK: SELECT  |  WHEEL: ZOOM  |  WASD: STEER",
            bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8),
        ).pack(side=tk.RIGHT)

        self.radar = tk.Canvas(
            left, bg=THEME["bg_radar"], highlightthickness=1,
            highlightbackground=THEME["border"], cursor="crosshair",
        )
        self.radar.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))

        # Telemetry Bar
        tel = tk.Frame(left, bg=THEME["bg_card"], height=28, highlightthickness=1, highlightbackground=THEME["border"])
        tel.pack(fill=tk.X, padx=10, pady=(0, 6))
        tel.pack_propagate(False)
        tk.Label(tel, textvariable=self.var_telemetry, bg=THEME["bg_card"], fg=THEME["emerald"], font=("Consolas", 8)).pack(side=tk.LEFT, padx=8)

        # Detected Enemy Radar Monitor
        mon = tk.Frame(left, bg=THEME["bg_card"], highlightthickness=1, highlightbackground=THEME["border"])
        mon.pack(fill=tk.X, padx=10, pady=(0, 8))
        tk.Label(
            mon, text="// RADAR CONTACTS (MUTUAL & HOSTILE DETECTION)",
            bg=THEME["bg_card"], fg=THEME["crimson"], font=("Consolas", 8, "bold"), anchor="w",
        ).pack(fill=tk.X, padx=8, pady=(4, 2))
        self.tree_contacts = ttk.Treeview(
            mon, columns=("status", "obs", "tgt", "rng", "brg", "dalt", "force"),
            show="headings", height=4, style="Dark.Treeview",
        )
        for col, txt, w in [
            ("status", "STATE", 78),
            ("obs", "OBSERVER", 120),
            ("tgt", "DETECTED ENEMY", 130),
            ("rng", "RNG", 75),
            ("brg", "BRG", 58),
            ("dalt", "dALT", 65),
            ("force", "FORCE", 75),
        ]:
            self.tree_contacts.heading(col, text=txt)
            self.tree_contacts.column(col, width=w, anchor="center")
        self.tree_contacts.pack(fill=tk.X, padx=6, pady=(0, 6))
        self.tree_contacts.tag_configure("MUTUAL", foreground=THEME["magenta"])
        self.tree_contacts.tag_configure("LOCK", foreground=THEME["amber"])
        self.tree_contacts.tag_configure("WARN", foreground=THEME["crimson"])

        # Right: Control Console
        right = tk.Frame(body, bg=THEME["bg_root"], width=480)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)

        # Quick Bar above Notebook
        qbar = tk.Frame(right, bg=THEME["bg_panel"], highlightthickness=1, highlightbackground=THEME["border"])
        qbar.pack(fill=tk.X, pady=(0, 5))
        tk.Label(qbar, textvariable=self.var_ent_count, bg=THEME["bg_panel"], fg=THEME["cyan"], font=("Consolas", 8, "bold")).pack(side=tk.LEFT, padx=8, pady=5)
        ttk.Button(qbar, text="+ ADD", style="Neutral.TButton", command=lambda: self.add_entity(force_id=1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(qbar, text="+ ENEMY", style="Danger.TButton", command=lambda: self.add_entity(force_id=2)).pack(side=tk.LEFT, padx=2)
        ttk.Button(qbar, text="- DEL", style="Neutral.TButton", command=self.delete_selected_entity).pack(side=tk.LEFT, padx=2)
        self.btn_connect = ttk.Button(qbar, text="CONNECT LINK", style="Futuristic.TButton", command=self.toggle_connection)
        self.btn_connect.pack(side=tk.RIGHT, padx=6, pady=4)

        self.nb = ttk.Notebook(right)
        self.nb.pack(fill=tk.BOTH, expand=True)

        tab_net = ScrollableFrame(self.nb)
        tab_ent = ScrollableFrame(self.nb)
        tab_ext = ScrollableFrame(self.nb)
        tab_weap = ScrollableFrame(self.nb)
        tab_log = tk.Frame(self.nb, bg=THEME["bg_panel"])

        self.nb.add(tab_net, text="NET")
        self.nb.add(tab_ent, text="ENT")
        self.nb.add(tab_ext, text="EXT")
        self.nb.add(tab_weap, text="WEAP")
        self.nb.add(tab_log, text="LOG")

        self._build_tab_net(tab_net.inner)
        self._build_tab_ent(tab_ent.inner)
        self._build_tab_ext(tab_ext.inner)
        self._build_tab_weap(tab_weap.inner)
        self._build_tab_log(tab_log)

    def _build_tab_net(self, p: tk.Widget) -> None:
        self.net_widgets: List[tk.Widget] = []

        c1 = self._card(p, "// UDP / MULTICAST TRANSPORT")
        for r, (l1, v1, l2, v2) in enumerate([
            ("LOCAL IP (0.0.0.0=ALL)", self.var_local_ip, "LOCAL PORT", self.var_local_port),
            ("REMOTE IP (UNI/BC/MC)", self.var_remote_ip, "REMOTE PORT", self.var_remote_port),
        ]):
            self._lbl(c1, l1).grid(row=r * 2, column=0, sticky="w")
            self._lbl(c1, l2).grid(row=r * 2, column=1, sticky="w", padx=(6, 0))
            e1 = self._entry(c1, v1, 24)
            e2 = self._entry(c1, v2, 10)
            e1.grid(row=r * 2 + 1, column=0, sticky="ew", pady=(1, 5))
            e2.grid(row=r * 2 + 1, column=1, sticky="ew", padx=(6, 0), pady=(1, 5))
            self.net_widgets.extend([e1, e2])
        self._lbl(c1, "MULTICAST TTL").grid(row=4, column=0, sticky="w")
        e_ttl = self._entry(c1, self.var_mcast_ttl, 8)
        e_ttl.grid(row=5, column=0, sticky="w", pady=(1, 2))
        self.net_widgets.append(e_ttl)
        c1.columnconfigure(0, weight=3)
        c1.columnconfigure(1, weight=1)

        c2 = self._card(p, "// DIS PDU HEADER & COORDINATES")
        row_h = tk.Frame(c2, bg=THEME["bg_panel"])
        row_h.pack(fill=tk.X, pady=(0, 6))
        for col, (txt, var, w) in enumerate([
            ("VER(6/7)", self.var_proto_ver, 7),
            ("EX ID", self.var_exercise, 6),
            ("PDU STAT(v7)", self.var_pdu_status, 10),
        ]):
            self._lbl(row_h, txt).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 8, 0))
            self._entry(row_h, var, w).grid(row=1, column=col, sticky="w", padx=(0 if col == 0 else 8, 0), pady=(1, 0))

        ttk.Checkbutton(c2, text="Absolute Timestamp (LSB=1)", variable=self.var_ts_abs, style="Dark.TCheckbutton").pack(anchor="w")
        ttk.Checkbutton(c2, text="Strict NED <-> ECEF Orientation", variable=self.var_strict_ori, style="Dark.TCheckbutton").pack(anchor="w")
        ttk.Checkbutton(c2, text="Dead Reckoning Extrapolation (RX)", variable=self.var_dr_extrap, style="Dark.TCheckbutton").pack(anchor="w")
        ttk.Checkbutton(c2, text="Ignore Self Entity IDs on RX", variable=self.var_ignore_self, style="Dark.TCheckbutton").pack(anchor="w")

        row_hz = tk.Frame(c2, bg=THEME["bg_panel"])
        row_hz.pack(fill=tk.X, pady=(6, 4))
        self._lbl(row_hz, "TX RATE (Hz)").pack(side=tk.LEFT)
        tk.Scale(
            row_hz, variable=self.var_tx_hz, from_=0.5, to=10.0, resolution=0.5,
            orient=tk.HORIZONTAL, bg=THEME["bg_panel"], fg=THEME["cyan"],
            troughcolor=THEME["bg_input"], activebackground=THEME["cyan"],
            highlightthickness=0, bd=0, font=("Consolas", 8),
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))

        row_geo = tk.Frame(c2, bg=THEME["bg_panel"])
        row_geo.pack(fill=tk.X, pady=(4, 0))
        for col, (txt, var) in enumerate([("REF LAT", self.var_ref_lat), ("REF LON", self.var_ref_lon), ("REF ALT", self.var_ref_alt)]):
            self._lbl(row_geo, txt).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 6, 0))
            self._entry(row_geo, var, 10).grid(row=1, column=col, sticky="w", padx=(0 if col == 0 else 6, 0))
        ttk.Button(row_geo, text="SET ORIGIN", style="Neutral.TButton", command=self.apply_geo_origin).grid(row=1, column=3, padx=(8, 0))

        c3 = self._card(p, "// RADAR & MUTUAL DETECTION SETTINGS")
        row_rr = tk.Frame(c3, bg=THEME["bg_panel"])
        row_rr.pack(fill=tk.X, pady=(0, 4))
        self._lbl(row_rr, "HOSTILE RULE").pack(side=tk.LEFT)
        ttk.Combobox(
            row_rr, textvariable=self.var_radar_rule,
            values=["DIFF_FORCE", "OPPOSING_ONLY"], state="readonly",
            width=14, style="Dark.TCombobox", font=("Consolas", 8),
        ).pack(side=tk.LEFT, padx=(6, 0))

        row_rem = tk.Frame(c3, bg=THEME["bg_panel"])
        row_rem.pack(fill=tk.X, pady=(2, 4))
        self._lbl(row_rem, "ASSUMED REMOTE RNG(m)").pack(side=tk.LEFT)
        self._entry(row_rem, self.var_remote_radar_rng, 7).pack(side=tk.LEFT, padx=(4, 10))
        self._lbl(row_rem, "FOV").pack(side=tk.LEFT)
        self._entry(row_rem, self.var_remote_radar_fov, 5).pack(side=tk.LEFT, padx=(4, 0))

        ttk.Checkbutton(c3, text="Hide Undetected Enemies (Strict Scope)", variable=self.var_hide_undetected, style="Dark.TCheckbutton").pack(anchor="w")
        ttk.Checkbutton(c3, text="Draw Radar Coverage Rings / Cones", variable=self.var_show_rings, style="Dark.TCheckbutton").pack(anchor="w")

        row_tx = tk.Frame(c3, bg=THEME["bg_panel"])
        row_tx.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(row_tx, text="SEND ALL ESPDU NOW", style="Futuristic.TButton", command=lambda: self.send_all_espdus(silent=False)).pack(fill=tk.X)

    def _build_tab_ent(self, p: tk.Widget) -> None:
        c_list = self._card(p, "// LOCAL & REMOTE ENTITY ROSTER")
        self.tree_local = ttk.Treeview(
            c_list, columns=("id", "mark", "force", "pos", "spd"),
            show="headings", height=5, style="Dark.Treeview",
        )
        for col, txt, w in [("id", "ID", 64), ("mark", "MARKING", 90), ("force", "FORCE", 68), ("pos", "E/N (m)", 112), ("spd", "SPD", 50)]:
            self.tree_local.heading(col, text=txt)
            self.tree_local.column(col, width=w, anchor="center")
        self.tree_local.pack(fill=tk.X, pady=(0, 4))
        self.tree_local.bind("<<TreeviewSelect>>", self._on_local_tree_select)

        b_row = tk.Frame(c_list, bg=THEME["bg_panel"])
        b_row.pack(fill=tk.X)
        ttk.Button(b_row, text="+ FRIEND", style="Neutral.TButton", command=lambda: self.add_entity(1)).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 2))
        ttk.Button(b_row, text="+ ENEMY", style="Danger.TButton", command=lambda: self.add_entity(2)).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        ttk.Button(b_row, text="CLONE", style="Neutral.TButton", command=self.clone_selected_entity).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        ttk.Button(b_row, text="- DEL", style="Neutral.TButton", command=self.delete_selected_entity).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(2, 0))

        # Identity & Marking
        c_id = self._card(p, "// SELECTED ENTITY IDENTITY & MARKING")
        g1 = tk.Frame(c_id, bg=THEME["bg_panel"])
        g1.pack(fill=tk.X, pady=(0, 4))
        for col, (txt, var, w) in enumerate([
            ("SITE", self.var_e_site, 6), ("APP", self.var_e_app, 6),
            ("ENT", self.var_e_ent, 6), ("MARKING(11)", self.var_e_marking, 13),
        ]):
            self._lbl(g1, txt).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 5, 0))
            self._entry(g1, var, w).grid(row=1, column=col, sticky="w", padx=(0 if col == 0 else 5, 0))

        g2 = tk.Frame(c_id, bg=THEME["bg_panel"])
        g2.pack(fill=tk.X)
        self._lbl(g2, "FORCE").grid(row=0, column=0, sticky="w")
        self._lbl(g2, "CHARSET").grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Combobox(g2, textvariable=self.var_e_force, values=list(FORCE_LABELS.values()), state="readonly", width=11, style="Dark.TCombobox", font=("Consolas", 8)).grid(row=1, column=0, sticky="w")
        ttk.Combobox(g2, textvariable=self.var_e_charset, values=list(CHARSET_LABELS.values()), state="readonly", width=16, style="Dark.TCombobox", font=("Consolas", 8)).grid(row=1, column=1, sticky="w", padx=(8, 0))

        # Entity Type & Alternative Entity Type
        c_et = self._card(p, "// ENTITY TYPE (7-FIELD) & ALTERNATIVE")
        p_row = tk.Frame(c_et, bg=THEME["bg_panel"])
        p_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Combobox(p_row, textvariable=self.var_e_preset, values=list(ENTITY_TYPE_PRESETS.keys()), state="readonly", width=24, style="Dark.TCombobox", font=("Consolas", 8)).pack(side=tk.LEFT)
        ttk.Button(p_row, text="LOAD PRESET", style="Neutral.TButton", command=self.apply_type_preset).pack(side=tk.LEFT, padx=(6, 0))

        et_hdr = ["KND", "DOM", "CTRY", "CAT", "SUB", "SPC", "EXT"]
        for row_idx, (lbl_txt, vars_list) in enumerate([("PRI", self.var_et), ("ALT", self.var_aet)]):
            fr = tk.Frame(c_et, bg=THEME["bg_panel"])
            fr.pack(fill=tk.X, pady=(2, 0))
            self._lbl(fr, lbl_txt, width=4 if False else 8).grid(row=1, column=0, sticky="w") if False else tk.Label(
                fr, text=lbl_txt, width=4, anchor="w", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8, "bold")
            ).grid(row=1, column=0)
            for i, h in enumerate(et_hdr):
                if row_idx == 0:
                    self._lbl(fr, h).grid(row=0, column=i + 1, sticky="w", padx=1)
                self._entry(fr, vars_list[i], 5).grid(row=1, column=i + 1, padx=1)

        # Kinematics & Radar Sensor
        c_k = self._card(p, "// KINEMATICS & RADAR SENSOR")
        kg = tk.Frame(c_k, bg=THEME["bg_panel"])
        kg.pack(fill=tk.X, pady=(0, 4))
        fields = [
            ("EAST(m)", self.var_e_east), ("NORTH(m)", self.var_e_north), ("ALT(m)", self.var_e_alt),
            ("YAW(deg)", self.var_e_hdg), ("PITCH", self.var_e_pitch), ("ROLL", self.var_e_roll),
        ]
        for idx, (txt, var) in enumerate(fields):
            r, c = divmod(idx, 3)
            self._lbl(kg, txt).grid(row=r * 2, column=c, sticky="w", padx=(0 if c == 0 else 6, 0))
            self._entry(kg, var, 11).grid(row=r * 2 + 1, column=c, sticky="w", padx=(0 if c == 0 else 6, 0), pady=(0, 3))

        for txt, var, lo, hi, res in [
            ("SPEED (m/s)", self.var_e_speed, 0, 450, 5),
            ("RADAR RNG(m)", self.var_e_rrng, 200, 12000, 100),
            ("RADAR FOV(°)", self.var_e_rfov, 20, 360, 10),
        ]:
            sr = tk.Frame(c_k, bg=THEME["bg_panel"])
            sr.pack(fill=tk.X)
            tk.Label(sr, text=txt, width=13, anchor="w", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).pack(side=tk.LEFT)
            tk.Scale(
                sr, variable=var, from_=lo, to=hi, resolution=res, orient=tk.HORIZONTAL,
                bg=THEME["bg_panel"], fg=THEME["cyan"], troughcolor=THEME["bg_input"],
                activebackground=THEME["cyan"], highlightthickness=0, bd=0, font=("Consolas", 8),
                command=lambda _v: self._apply_sliders_live(),
            ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        op = tk.Frame(c_k, bg=THEME["bg_panel"])
        op.pack(fill=tk.X, pady=(4, 0))
        ttk.Checkbutton(op, text="Auto Patrol / WP", variable=self.var_e_autopatrol, command=self._apply_sliders_live, style="Dark.TCheckbutton").pack(side=tk.LEFT)
        ttk.Button(op, text="CLEAR WP", style="Neutral.TButton", command=self.clear_selected_wp).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(op, text="APPLY ENTITY", style="Futuristic.TButton", command=self.apply_selected_from_ui).pack(side=tk.RIGHT)

    def _build_tab_ext(self, p: tk.Widget) -> None:
        # Appearance (32-bit)
        c_app = self._card(p, "// ENTITY APPEARANCE (32-BIT)")
        hr = tk.Frame(c_app, bg=THEME["bg_panel"])
        hr.pack(fill=tk.X, pady=(0, 4))
        self._lbl(hr, "RAW HEX:").pack(side=tk.LEFT)
        self._entry(hr, self.var_app_hex, 12).pack(side=tk.LEFT, padx=6)
        ttk.Button(hr, text="DECODE HEX", style="Neutral.TButton", command=self.decode_appearance_hex).pack(side=tk.LEFT, padx=2)
        ttk.Button(hr, text="APPLY", style="Futuristic.TButton", command=self.apply_ext_to_selected).pack(side=tk.RIGHT)

        cb_grid = tk.Frame(c_app, bg=THEME["bg_panel"])
        cb_grid.pack(fill=tk.X, pady=(0, 4))
        checks = [
            ("Camo (b0)", self.var_app_paint), ("Mob Kill (b1)", self.var_app_mobkill),
            ("Fire Kill (b2)", self.var_app_firekill), ("Head Light (b12)", self.var_app_headlight),
            ("Tail Light (b13)", self.var_app_taillight), ("Brake Light (b14)", self.var_app_brakelight),
            ("Flaming (b15)", self.var_app_flaming), ("Launch Flash (b16)", self.var_app_launch),
            ("Frozen (b21)", self.var_app_frozen), ("Power ON (b22)", self.var_app_power),
            ("Deactivated (b23)", self.var_app_deact),
        ]
        for idx, (txt, var) in enumerate(checks):
            r, c = divmod(idx, 2)
            ttk.Checkbutton(cb_grid, text=txt, variable=var, command=self._rebuild_appearance_hex, style="Dark.TCheckbutton").grid(row=r, column=c, sticky="w", padx=(0, 12))

        cg = tk.Frame(c_app, bg=THEME["bg_panel"])
        cg.pack(fill=tk.X, pady=(2, 0))
        for col, (txt, var, vals) in enumerate([
            ("DMG(b3-4)", self.var_app_damage, list(DAMAGE_LABELS.values())),
            ("SMOKE(b5-6)", self.var_app_smoke, list(SMOKE_LABELS.values())),
            ("TRAIL(b7-8)", self.var_app_trail, list(TRAIL_LABELS.values())),
        ]):
            self._lbl(cg, txt).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 4, 0))
            cmb = ttk.Combobox(cg, textvariable=var, values=vals, state="readonly", width=13, style="Dark.TCombobox", font=("Consolas", 7))
            cmb.grid(row=1, column=col, padx=(0 if col == 0 else 4, 0))
            cmb.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_appearance_hex())

        # Capabilities
        c_cap = self._card(p, "// CAPABILITIES (32-BIT)")
        cr = tk.Frame(c_cap, bg=THEME["bg_panel"])
        cr.pack(fill=tk.X, pady=(0, 4))
        self._lbl(cr, "RAW HEX:").pack(side=tk.LEFT)
        self._entry(cr, self.var_cap_hex, 12).pack(side=tk.LEFT, padx=6)
        ttk.Button(cr, text="DECODE", style="Neutral.TButton", command=self.decode_caps_hex).pack(side=tk.LEFT)

        ccg = tk.Frame(c_cap, bg=THEME["bg_panel"])
        ccg.pack(fill=tk.X)
        for idx, (txt, var) in enumerate([
            ("Ammo (b0)", self.var_cap_ammo), ("Fuel (b1)", self.var_cap_fuel),
            ("Recovery (b2)", self.var_cap_rec), ("Repair (b3)", self.var_cap_rep),
        ]):
            ttk.Checkbutton(ccg, text=txt, variable=var, command=self._rebuild_caps_hex, style="Dark.TCheckbutton").grid(row=0, column=idx, sticky="w", padx=(0, 6))

        # Dead Reckoning Parameters
        c_dr = self._card(p, "// DEAD RECKONING PARAMETERS (40 BYTES)")
        dr1 = tk.Frame(c_dr, bg=THEME["bg_panel"])
        dr1.pack(fill=tk.X, pady=(0, 4))
        self._lbl(dr1, "ALGO").pack(side=tk.LEFT)
        ttk.Combobox(dr1, textvariable=self.var_dr_algo, values=list(DR_ALGORITHMS.values()), state="readonly", width=18, style="Dark.TCombobox", font=("Consolas", 8)).pack(side=tk.LEFT, padx=6)
        self._lbl(c_dr, "OTHER PARAMS (15 BYTES HEX)").pack(anchor="w")
        self._entry(c_dr, self.var_dr_other, 38).pack(fill=tk.X, pady=(1, 4))

        ag = tk.Frame(c_dr, bg=THEME["bg_panel"])
        ag.pack(fill=tk.X)
        for i, lbl in enumerate(["ACC X", "ACC Y", "ACC Z"]):
            self._lbl(ag, lbl).grid(row=0, column=i, sticky="w", padx=(0 if i == 0 else 4, 0))
            self._entry(ag, self.var_dr_acc[i], 10).grid(row=1, column=i, padx=(0 if i == 0 else 4, 0), pady=(0, 3))
        for i, lbl in enumerate(["ANG VX", "ANG VY", "ANG VZ"]):
            self._lbl(ag, lbl).grid(row=2, column=i, sticky="w", padx=(0 if i == 0 else 4, 0))
            self._entry(ag, self.var_dr_ang[i], 10).grid(row=3, column=i, padx=(0 if i == 0 else 4, 0))

        # Articulation Parameters (Variable Length 16B)
        c_art = self._card(p, "// ARTICULATION PARAMS (+16B EACH)")
        self.lst_art = tk.Listbox(
            c_art, height=4, bg=THEME["bg_input"], fg=THEME["text_main"],
            relief=tk.FLAT, highlightthickness=1, highlightbackground=THEME["border"], font=("Consolas", 8),
        )
        self.lst_art.pack(fill=tk.X, pady=(0, 4))
        af = tk.Frame(c_art, bg=THEME["bg_panel"])
        af.pack(fill=tk.X, pady=(0, 4))
        for col, (txt, var, w) in enumerate([
            ("TYPE", self.var_art_rtype, 5), ("CHG", self.var_art_chg, 5),
            ("ATT", self.var_art_att, 6), ("PARAM_T", self.var_art_ptype, 9), ("VAL", self.var_art_pval, 8),
        ]):
            self._lbl(af, txt).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 4, 0))
            self._entry(af, var, w).grid(row=1, column=col, padx=(0 if col == 0 else 4, 0))
        ab = tk.Frame(c_art, bg=THEME["bg_panel"])
        ab.pack(fill=tk.X)
        ttk.Button(ab, text="+ ADD ARTIC", style="Neutral.TButton", command=self.add_artic_param).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 3))
        ttk.Button(ab, text="- DEL ARTIC", style="Neutral.TButton", command=self.remove_artic_param).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(3, 0))

    def _build_tab_weap(self, p: tk.Widget) -> None:
        c_w = self._card(p, "// FIRE & DETONATION TARGET / MUNITION IDS")
        ttk.Checkbutton(c_w, text="Auto-Lock Closest Hostile / Detected Target", variable=self.var_w_auto_target, style="Dark.TCheckbutton").pack(anchor="w", pady=(0, 4))

        ig = tk.Frame(c_w, bg=THEME["bg_panel"])
        ig.pack(fill=tk.X)
        self._lbl(ig, "TARGET ID (S:A:E)").grid(row=0, column=0, columnspan=3, sticky="w")
        for i, v in enumerate((self.var_w_tgt_site, self.var_w_tgt_app, self.var_w_tgt_ent)):
            self._entry(ig, v, 6).grid(row=1, column=i, padx=(0, 3), pady=(0, 4))
        self._lbl(ig, "MUNITION ID (S:A:E)").grid(row=0, column=3, columnspan=3, sticky="w", padx=(8, 0))
        for i, v in enumerate((self.var_w_mun_site, self.var_w_mun_app, self.var_w_mun_ent)):
            self._entry(ig, v, 6).grid(row=1, column=3 + i, padx=(8 if i == 0 else 0, 3), pady=(0, 4))

        c_b = self._card(p, "// BURST DESCRIPTOR & BALLISTICS")
        mh = ["KND", "DOM", "CTRY", "CAT", "SUB", "SPC", "EXT"]
        mg = tk.Frame(c_b, bg=THEME["bg_panel"])
        mg.pack(fill=tk.X, pady=(0, 4))
        for i, h in enumerate(mh):
            self._lbl(mg, h).grid(row=0, column=i, sticky="w", padx=1)
            self._entry(mg, self.var_w_mt[i], 5).grid(row=1, column=i, padx=1)

        bg = tk.Frame(c_b, bg=THEME["bg_panel"])
        bg.pack(fill=tk.X, pady=(2, 0))
        for idx, (txt, var) in enumerate([
            ("WARHEAD", self.var_w_warhead), ("FUSE", self.var_w_fuse), ("QTY", self.var_w_qty), ("RATE", self.var_w_rate),
            ("MISSION IDX", self.var_w_fmi), ("VEL(m/s)", self.var_w_speed), ("RANGE(m)", self.var_w_range),
        ]):
            r, c = divmod(idx, 4)
            self._lbl(bg, txt).grid(row=r * 2, column=c, sticky="w", padx=(0 if c == 0 else 5, 0))
            self._entry(bg, var, 9).grid(row=r * 2 + 1, column=c, padx=(0 if c == 0 else 5, 0), pady=(0, 3))

        c_d = self._card(p, "// DETONATION PARAMETERS")
        dr = tk.Frame(c_d, bg=THEME["bg_panel"])
        dr.pack(fill=tk.X, pady=(0, 4))
        self._lbl(dr, "RESULT").pack(side=tk.LEFT)
        ttk.Combobox(dr, textvariable=self.var_w_det_res, values=list(DETONATION_RESULTS.values()), state="readonly", width=22, style="Dark.TCombobox", font=("Consolas", 8)).pack(side=tk.LEFT, padx=6)
        eg = tk.Frame(c_d, bg=THEME["bg_panel"])
        eg.pack(fill=tk.X, pady=(0, 4))
        for i, txt in enumerate(["LOC_ENT X", "LOC_ENT Y", "LOC_ENT Z"]):
            self._lbl(eg, txt).grid(row=0, column=i, sticky="w", padx=(0 if i == 0 else 6, 0))
            self._entry(eg, self.var_w_loc_ent[i], 10).grid(row=1, column=i, padx=(0 if i == 0 else 6, 0))
        ttk.Checkbutton(c_d, text="Auto-send Detonation PDU after Fire flight", variable=self.var_w_auto_det, style="Dark.TCheckbutton").pack(anchor="w")

        br = tk.Frame(p, bg=THEME["bg_panel"], highlightthickness=1, highlightbackground=THEME["border"])
        br.pack(fill=tk.X, padx=6, pady=(6, 6))
        ttk.Button(br, text="TRANSMIT FIRE PDU (96B)", style="Danger.TButton", command=self.send_fire_pdu).pack(fill=tk.X, padx=8, pady=(8, 4))
        ttk.Button(br, text="TRANSMIT DETONATION PDU (104B+)", style="Futuristic.TButton", command=self.send_detonation_pdu_manual).pack(fill=tk.X, padx=8, pady=(0, 8))

    def _build_tab_log(self, p: tk.Widget) -> None:
        top = tk.Frame(p, bg=THEME["bg_card"], highlightthickness=1, highlightbackground=THEME["border"])
        top.pack(fill=tk.X, padx=6, pady=(6, 4))
        tk.Label(top, textvariable=self.var_last_tx, bg=THEME["bg_card"], fg=THEME["emerald"], font=("Consolas", 7), anchor="w").pack(fill=tk.X, padx=6, pady=(4, 1))
        tk.Label(top, textvariable=self.var_last_rx, bg=THEME["bg_card"], fg=THEME["cyan"], font=("Consolas", 7), anchor="w").pack(fill=tk.X, padx=6, pady=(0, 4))

        fl = tk.Frame(p, bg=THEME["bg_panel"])
        fl.pack(fill=tk.X, padx=6, pady=(0, 4))
        self._lbl(fl, "FILTER").pack(side=tk.LEFT)
        ttk.Combobox(fl, textvariable=self.var_log_filter, values=["ALL", "TX", "RX", "RADAR", "ERR", "INFO"], state="readonly", width=8, style="Dark.TCombobox", font=("Consolas", 8)).pack(side=tk.LEFT, padx=6)
        ttk.Button(fl, text="CLEAR", style="Neutral.TButton", command=self.clear_log).pack(side=tk.RIGHT)

        self.txt_log = tk.Text(
            p, bg=THEME["bg_input"], fg=THEME["text_main"], relief=tk.FLAT,
            highlightthickness=1, highlightbackground=THEME["border"],
            font=("Consolas", 8), state=tk.DISABLED, wrap=tk.WORD,
        )
        self.txt_log.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        for color in (THEME["cyan"], THEME["emerald"], THEME["crimson"], THEME["magenta"], THEME["amber"], THEME["text_dim"]):
            self.txt_log.tag_configure(color, foreground=color)

    # -------------------------------------------------------------------------
    # Event Handlers & Mouse Interaction
    # -------------------------------------------------------------------------
    def _bind_events(self) -> None:
        self.radar.bind("<Button-1>", self._on_radar_left_click)
        self.radar.bind("<Button-3>", self._on_radar_right_click)
        self.radar.bind("<MouseWheel>", self._on_radar_wheel)
        self.radar.bind("<Button-4>", lambda _e: self._zoom_radar(-1))
        self.radar.bind("<Button-5>", lambda _e: self._zoom_radar(1))
        self.root.bind("<KeyPress>", self._on_key_press)
        self.root.bind("<KeyRelease>", self._on_key_release)

    def _on_key_press(self, event: tk.Event) -> None:
        if isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text, tk.Listbox)):
            return
        self.pressed_keys.add(event.keysym.lower())

    def _on_key_release(self, event: tk.Event) -> None:
        self.pressed_keys.discard(event.keysym.lower())

    def _zoom_radar(self, step: int) -> None:
        self.range_idx = max(0, min(len(self.RANGE_STEPS) - 1, self.range_idx + step))
        self.radar_range_scale = self.RANGE_STEPS[self.range_idx]
        self.lbl_scope_title.configure(text=f"TACTICAL SCOPE  [RNG {self.radar_range_scale / 1000.0:.1f} KM]")

    def _on_radar_wheel(self, event: tk.Event) -> None:
        self._zoom_radar(-1 if event.delta > 0 else 1)

    def _on_radar_left_click(self, event: tk.Event) -> None:
        ent = self._selected_entity()
        if ent is None:
            return
        cx, cy, radius = self._radar_geometry()
        scale = self.radar_range_scale / max(radius, 1.0)
        e = (event.x - cx) * scale
        n = (cy - event.y) * scale
        ent.waypoint = (e, n)
        self.log_msg(f"WP [{ent.marking}] -> E:{e:+.0f}m N:{n:+.0f}m", THEME["cyan"], "INFO")

    def _on_radar_right_click(self, event: tk.Event) -> None:
        if not self.local_entities:
            return
        cx, cy, radius = self._radar_geometry()
        best_i, best_d = self.selected_idx, 36.0
        for i, ent in enumerate(self.local_entities):
            px, py = self._enu_to_px(ent.east, ent.north, cx, cy, radius)
            d = math.hypot(event.x - px, event.y - py)
            if d < best_d:
                best_d = d
                best_i = i
        if best_i != self.selected_idx:
            self.selected_idx = best_i
            self._load_selected_to_ui()
            self._refresh_entity_tree()
            self.log_msg(f"Selected [{self.local_entities[best_i].marking}]", THEME["cyan"], "INFO")

    def _on_local_tree_select(self, _e: tk.Event) -> None:
        sel = self.tree_local.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith("L:"):
            idx = int(iid[2:])
            if 0 <= idx < len(self.local_entities) and idx != self.selected_idx:
                self.selected_idx = idx
                self._load_selected_to_ui()

    # -------------------------------------------------------------------------
    # Entity Roster Management
    # -------------------------------------------------------------------------
    def _selected_entity(self) -> Optional[LocalEntity]:
        if not self.local_entities:
            return None
        self.selected_idx = max(0, min(self.selected_idx, len(self.local_entities) - 1))
        return self.local_entities[self.selected_idx]

    def add_entity(self, force_id: int = 1) -> None:
        try:
            site = u16(parse_int_any(self.var_e_site.get(), 1))
            app = u16(parse_int_any(self.var_e_app.get(), 1))
        except ValueError:
            site, app = 1, 1
        num = self.next_entity_num
        self.next_entity_num += 1
        angle = (num * 1.1) % (2.0 * math.pi)
        dist = 1350.0 if force_id == 2 else 550.0
        prefix = "HOSTILE" if force_id == 2 else ("NEUTRAL" if force_id == 3 else "ALPHA")
        ent = LocalEntity(
            entity_id=EntityID(site, app, u16(num)),
            force_id=force_id,
            marking=f"{prefix[:7]}-{num:02d}",
            east=dist * math.sin(angle),
            north=dist * math.cos(angle),
            alt=150.0 if force_id == 2 else 120.0,
            heading_deg=math.degrees(math.atan2(-math.sin(angle), -math.cos(angle))) % 360.0,
            speed_mps=125.0 if force_id == 2 else 105.0,
        )
        self.local_entities.append(ent)
        self.selected_idx = len(self.local_entities) - 1
        self._load_selected_to_ui()
        self._refresh_entity_tree()
        self.log_msg(f"Added [{ent.entity_id}] {ent.marking} ({FORCE_LABELS.get(force_id)})", FORCE_COLORS.get(force_id, THEME["cyan"]), "INFO")

    def clone_selected_entity(self) -> None:
        src = self._selected_entity()
        if src is None:
            return
        num = self.next_entity_num
        self.next_entity_num += 1
        clone = LocalEntity(
            entity_id=EntityID(src.entity_id.site, src.entity_id.app, u16(num)),
            force_id=src.force_id,
            marking=f"{src.marking[:7]}-{num:02d}",
            marking_charset=src.marking_charset,
            entity_type=src.entity_type,
            alt_entity_type=src.alt_entity_type,
            east=src.east + 160.0,
            north=src.north + 160.0,
            alt=src.alt,
            heading_deg=src.heading_deg,
            pitch_deg=src.pitch_deg,
            roll_deg=src.roll_deg,
            speed_mps=src.speed_mps,
            appearance=src.appearance,
            capabilities=src.capabilities,
            dr_algorithm=src.dr_algorithm,
            dr_other_hex=src.dr_other_hex,
            dr_lin_acc=src.dr_lin_acc,
            dr_ang_vel=src.dr_ang_vel,
            artic_params=[ArticulationParam(a.record_type, a.change_indicator, a.part_attached_to, a.param_type, a.param_value) for a in src.artic_params],
            radar_range_m=src.radar_range_m,
            radar_fov_deg=src.radar_fov_deg,
            auto_patrol=src.auto_patrol,
        )
        self.local_entities.append(clone)
        self.selected_idx = len(self.local_entities) - 1
        self._load_selected_to_ui()
        self._refresh_entity_tree()
        self.log_msg(f"Cloned -> [{clone.entity_id}] {clone.marking}", THEME["cyan"], "INFO")

    def delete_selected_entity(self) -> None:
        if len(self.local_entities) <= 1:
            self.log_msg("At least 1 local entity is required.", THEME["amber"], "INFO")
            return
        removed = self.local_entities.pop(self.selected_idx)
        self.selected_idx = max(0, min(self.selected_idx, len(self.local_entities) - 1))
        self._load_selected_to_ui()
        self._refresh_entity_tree()
        self.log_msg(f"Removed [{removed.entity_id}] {removed.marking}", THEME["amber"], "INFO")

    def clear_selected_wp(self) -> None:
        ent = self._selected_entity()
        if ent is not None:
            ent.waypoint = None

    def apply_type_preset(self) -> None:
        vals = ENTITY_TYPE_PRESETS.get(self.var_e_preset.get())
        if vals:
            for i, v in enumerate(vals):
                self.var_et[i].set(str(v))
            self.apply_selected_from_ui()

    def _load_selected_to_ui(self) -> None:
        ent = self._selected_entity()
        if ent is None:
            return
        self._loading_ui = True
        try:
            self.var_e_site.set(str(ent.entity_id.site))
            self.var_e_app.set(str(ent.entity_id.app))
            self.var_e_ent.set(str(ent.entity_id.entity))
            self.var_e_force.set(FORCE_LABELS.get(ent.force_id, "OTHER"))
            self.var_e_marking.set(ent.marking)
            self.var_e_charset.set(CHARSET_LABELS.get(ent.marking_charset, CHARSET_LABELS[1]))
            for i, v in enumerate(ent.entity_type.as_tuple()):
                self.var_et[i].set(str(v))
            for i, v in enumerate(ent.alt_entity_type.as_tuple()):
                self.var_aet[i].set(str(v))
            self.var_e_east.set(f"{ent.east:.1f}")
            self.var_e_north.set(f"{ent.north:.1f}")
            self.var_e_alt.set(f"{ent.alt:.1f}")
            self.var_e_hdg.set(f"{ent.heading_deg:.1f}")
            self.var_e_pitch.set(f"{ent.pitch_deg:.1f}")
            self.var_e_roll.set(f"{ent.roll_deg:.1f}")
            self.var_e_speed.set(ent.speed_mps)
            self.var_e_rrng.set(ent.radar_range_m)
            self.var_e_rfov.set(ent.radar_fov_deg)
            self.var_e_autopatrol.set(ent.auto_patrol)

            self.var_app_hex.set(f"0x{ent.appearance:08X}")
            self.decode_appearance_hex(silent=True)
            self.var_cap_hex.set(f"0x{ent.capabilities:08X}")
            self.decode_caps_hex(silent=True)

            self.var_dr_algo.set(DR_ALGORITHMS.get(ent.dr_algorithm, DR_ALGORITHMS[2]))
            self.var_dr_other.set(ent.dr_other_hex)
            for i in range(3):
                self.var_dr_acc[i].set(f"{ent.dr_lin_acc[i]:.2f}")
                self.var_dr_ang[i].set(f"{ent.dr_ang_vel[i]:.3f}")
            self._refresh_artic_list()
        finally:
            self._loading_ui = False

    def _apply_sliders_live(self) -> None:
        if self._loading_ui:
            return
        ent = self._selected_entity()
        if ent is None:
            return
        ent.speed_mps = float(self.var_e_speed.get())
        ent.radar_range_m = float(self.var_e_rrng.get())
        ent.radar_fov_deg = float(self.var_e_rfov.get())
        ent.auto_patrol = bool(self.var_e_autopatrol.get())

    def apply_selected_from_ui(self) -> None:
        ent = self._selected_entity()
        if ent is None:
            return
        try:
            ent.entity_id = EntityID(
                u16(parse_int_any(self.var_e_site.get())),
                u16(parse_int_any(self.var_e_app.get())),
                u16(parse_int_any(self.var_e_ent.get())),
            )
            ent.force_id = FORCE_BY_LABEL.get(self.var_e_force.get(), 1)
            ent.marking = self.var_e_marking.get().strip()[:11] or "NODE"
            ent.marking_charset = CHARSET_BY_LABEL.get(self.var_e_charset.get(), 1)
            et_vals = [parse_int_any(v.get()) for v in self.var_et]
            aet_vals = [parse_int_any(v.get()) for v in self.var_aet]
            ent.entity_type = EntityType(*et_vals)
            ent.alt_entity_type = EntityType(*aet_vals)
            ent.east = float(self.var_e_east.get())
            ent.north = float(self.var_e_north.get())
            ent.alt = float(self.var_e_alt.get())
            ent.heading_deg = float(self.var_e_hdg.get()) % 360.0
            ent.pitch_deg = float(self.var_e_pitch.get())
            ent.roll_deg = float(self.var_e_roll.get())
            ent.speed_mps = float(self.var_e_speed.get())
            ent.radar_range_m = float(self.var_e_rrng.get())
            ent.radar_fov_deg = float(self.var_e_rfov.get())
            ent.auto_patrol = bool(self.var_e_autopatrol.get())
            self._refresh_entity_tree()
            self.log_msg(f"Applied ENT [{ent.entity_id}] {ent.marking} ({ent.entity_type})", THEME["emerald"], "INFO")
        except Exception as exc:
            self.log_msg(f"Entity apply error: {exc}", THEME["crimson"], "ERR")

    def _rebuild_appearance_hex(self) -> None:
        if self._loading_ui:
            return
        val = 0
        if self.var_app_paint.get(): val |= 1 << 0
        if self.var_app_mobkill.get(): val |= 1 << 1
        if self.var_app_firekill.get(): val |= 1 << 2
        dmg = int(self.var_app_damage.get().split(":")[0])
        val |= (dmg & 0x3) << 3
        smk = int(self.var_app_smoke.get().split(":")[0])
        val |= (smk & 0x3) << 5
        trl = int(self.var_app_trail.get().split(":")[0])
        val |= (trl & 0x3) << 7
        if self.var_app_headlight.get(): val |= 1 << 12
        if self.var_app_taillight.get(): val |= 1 << 13
        if self.var_app_brakelight.get(): val |= 1 << 14
        if self.var_app_flaming.get(): val |= 1 << 15
        if self.var_app_launch.get(): val |= 1 << 16
        if self.var_app_frozen.get(): val |= 1 << 21
        if self.var_app_power.get(): val |= 1 << 22
        if self.var_app_deact.get(): val |= 1 << 23
        self.var_app_hex.set(f"0x{val:08X}")
        self.apply_ext_to_selected(silent=True)

    def decode_appearance_hex(self, silent: bool = False) -> None:
        try:
            val = u32(parse_int_any(self.var_app_hex.get(), 0))
        except ValueError as exc:
            self.log_msg(f"Invalid Appearance Hex: {exc}", THEME["crimson"], "ERR")
            return
        prev = self._loading_ui
        self._loading_ui = True
        try:
            self.var_app_paint.set(bool(val & (1 << 0)))
            self.var_app_mobkill.set(bool(val & (1 << 1)))
            self.var_app_firekill.set(bool(val & (1 << 2)))
            self.var_app_damage.set(DAMAGE_LABELS.get((val >> 3) & 0x3, DAMAGE_LABELS[0]))
            self.var_app_smoke.set(SMOKE_LABELS.get((val >> 5) & 0x3, SMOKE_LABELS[0]))
            self.var_app_trail.set(TRAIL_LABELS.get((val >> 7) & 0x3, TRAIL_LABELS[0]))
            self.var_app_headlight.set(bool(val & (1 << 12)))
            self.var_app_taillight.set(bool(val & (1 << 13)))
            self.var_app_brakelight.set(bool(val & (1 << 14)))
            self.var_app_flaming.set(bool(val & (1 << 15)))
            self.var_app_launch.set(bool(val & (1 << 16)))
            self.var_app_frozen.set(bool(val & (1 << 21)))
            self.var_app_power.set(bool(val & (1 << 22)))
            self.var_app_deact.set(bool(val & (1 << 23)))
        finally:
            self._loading_ui = prev
        if not silent:
            self.apply_ext_to_selected(silent=False)

    def _rebuild_caps_hex(self) -> None:
        if self._loading_ui:
            return
        val = 0
        if self.var_cap_ammo.get(): val |= 1 << 0
        if self.var_cap_fuel.get(): val |= 1 << 1
        if self.var_cap_rec.get(): val |= 1 << 2
        if self.var_cap_rep.get(): val |= 1 << 3
        self.var_cap_hex.set(f"0x{val:08X}")
        self.apply_ext_to_selected(silent=True)

    def decode_caps_hex(self, silent: bool = False) -> None:
        try:
            val = u32(parse_int_any(self.var_cap_hex.get(), 0))
        except ValueError as exc:
            self.log_msg(f"Invalid Capabilities Hex: {exc}", THEME["crimson"], "ERR")
            return
        prev = self._loading_ui
        self._loading_ui = True
        try:
            self.var_cap_ammo.set(bool(val & (1 << 0)))
            self.var_cap_fuel.set(bool(val & (1 << 1)))
            self.var_cap_rec.set(bool(val & (1 << 2)))
            self.var_cap_rep.set(bool(val & (1 << 3)))
        finally:
            self._loading_ui = prev
        if not silent:
            self.apply_ext_to_selected(silent=False)

    def apply_ext_to_selected(self, silent: bool = False) -> None:
        ent = self._selected_entity()
        if ent is None:
            return
        try:
            ent.appearance = u32(parse_int_any(self.var_app_hex.get(), 0))
            ent.capabilities = u32(parse_int_any(self.var_cap_hex.get(), 0))
            ent.dr_algorithm = DR_BY_LABEL.get(self.var_dr_algo.get(), 2)
            ent.dr_other_hex = bytes_to_hex(parse_hex_bytes(self.var_dr_other.get(), 15))
            ent.dr_lin_acc = tuple(float(v.get()) for v in self.var_dr_acc)  # type: ignore[assignment]
            ent.dr_ang_vel = tuple(float(v.get()) for v in self.var_dr_ang)  # type: ignore[assignment]
            if not silent:
                self.log_msg(
                    f"Applied EXT [{ent.marking}] APP:0x{ent.appearance:08X} DR:{ent.dr_algorithm} ART:{len(ent.artic_params)}",
                    THEME["emerald"], "INFO",
                )
        except Exception as exc:
            self.log_msg(f"EXT apply error: {exc}", THEME["crimson"], "ERR")

    def _refresh_artic_list(self) -> None:
        self.lst_art.delete(0, tk.END)
        ent = self._selected_entity()
        if ent is None:
            return
        for idx, ap in enumerate(ent.artic_params):
            self.lst_art.insert(tk.END, f"[{idx}] {ap}")

    def add_artic_param(self) -> None:
        ent = self._selected_entity()
        if ent is None:
            return
        try:
            ap = ArticulationParam(
                record_type=u8(parse_int_any(self.var_art_rtype.get())),
                change_indicator=u8(parse_int_any(self.var_art_chg.get())),
                part_attached_to=u16(parse_int_any(self.var_art_att.get())),
                param_type=u32(parse_int_any(self.var_art_ptype.get())),
                param_value=float(self.var_art_pval.get()),
            )
            ent.artic_params.append(ap)
            self._refresh_artic_list()
            self.log_msg(f"Added Articulation Param -> ESPDU size {ESPDU_BASE_LENGTH + 16 * len(ent.artic_params)}B", THEME["cyan"], "INFO")
        except Exception as exc:
            self.log_msg(f"Articulation error: {exc}", THEME["crimson"], "ERR")

    def remove_artic_param(self) -> None:
        ent = self._selected_entity()
        if ent is None:
            return
        sel = self.lst_art.curselection()
        if not sel:
            return
        ent.artic_params.pop(sel[0])
        self._refresh_artic_list()

    def apply_geo_origin(self) -> None:
        try:
            self.geo.set_origin(float(self.var_ref_lat.get()), float(self.var_ref_lon.get()), float(self.var_ref_alt.get()))
            self.log_msg(f"Geo Origin -> ({self.geo.ref_lat_deg:.4f}, {self.geo.ref_lon_deg:.4f}, {self.geo.ref_alt_m:.1f}m)", THEME["cyan"], "INFO")
        except ValueError as exc:
            self.log_msg(f"Geo Origin error: {exc}", THEME["crimson"], "ERR")

    # -------------------------------------------------------------------------
    # Networking & PDU Transmission
    # -------------------------------------------------------------------------
    def _header_params(self) -> Tuple[int, int, int, int]:
        ver = 7 if parse_int_any(self.var_proto_ver.get(), 6) >= 7 else 6
        ex_id = u8(parse_int_any(self.var_exercise.get(), 1))
        pstatus = u8(parse_int_any(self.var_pdu_status.get(), 0))
        ts = make_dis_timestamp(absolute=self.var_ts_abs.get())
        return ver, ex_id, pstatus, ts

    def toggle_connection(self) -> None:
        if self.net.connected:
            self.net.stop()
            for w in self.net_widgets:
                w.configure(state="normal")
            self.btn_connect.configure(text="CONNECT LINK", style="Futuristic.TButton")
            self.var_status.set("STANDBY")
            self.lbl_status.configure(fg=THEME["amber"])
            self.status_dot.itemconfigure(self.dot_id, fill=THEME["amber"])
            self.log_msg("Link disconnected.", THEME["amber"], "INFO")
            return

        try:
            lip = str(ipaddress.ip_address(self.var_local_ip.get().strip()))
            rip = str(ipaddress.ip_address(self.var_remote_ip.get().strip()))
            lp = u16(parse_int_any(self.var_local_port.get(), 3000))
            rp = u16(parse_int_any(self.var_remote_port.get(), 3001))
            ttl = parse_int_any(self.var_mcast_ttl.get(), 2)
            self.net.start(lip, lp, rip, rp, mcast_ttl=ttl)
        except Exception as exc:
            self.var_status.set("ERROR")
            self.lbl_status.configure(fg=THEME["crimson"])
            self.status_dot.itemconfigure(self.dot_id, fill=THEME["crimson"])
            self.log_msg(f"Link error: {exc}", THEME["crimson"], "ERR")
            return

        for w in self.net_widgets:
            w.configure(state="disabled")
        self.btn_connect.configure(text="DISCONNECT", style="Danger.TButton")
        self.var_status.set("ONLINE")
        self.lbl_status.configure(fg=THEME["emerald"])
        self.status_dot.itemconfigure(self.dot_id, fill=THEME["emerald"])
        self.last_tx_t = 0.0
        self.log_msg(f"ONLINE | {lip}:{lp} <-> {rip}:{rp} (TTL={ttl})", THEME["emerald"], "INFO")

    def _compute_orientation(self, ent: LocalEntity, loc_xyz: Tuple[float, float, float]) -> Tuple[float, float, float]:
        if self.var_strict_ori.get():
            lat, lon, _ = self.geo.ecef_to_geodetic(*loc_xyz)
            return self.geo.ned_euler_to_ecef_euler(lat, lon, ent.heading_deg, ent.pitch_deg, ent.roll_deg)
        return (math.radians(ent.heading_deg), math.radians(ent.pitch_deg), math.radians(ent.roll_deg))

    def send_all_espdus(self, silent: bool = True) -> None:
        if not self.net.connected:
            if not silent:
                self.log_msg("Cannot transmit: link is offline.", THEME["amber"], "ERR")
            return
        try:
            ver, ex_id, pstatus, ts = self._header_params()
        except ValueError as exc:
            self.log_msg(f"Header error: {exc}", THEME["crimson"], "ERR")
            return

        for ent in self.local_entities:
            hdg_r = math.radians(ent.heading_deg)
            pitch_r = math.radians(ent.pitch_deg)
            ve = ent.speed_mps * math.cos(pitch_r) * math.sin(hdg_r)
            vn = ent.speed_mps * math.cos(pitch_r) * math.cos(hdg_r)
            vu = ent.speed_mps * math.sin(pitch_r)
            loc_xyz = self.geo.enu_to_ecef(ent.east, ent.north, ent.alt)
            vel_xyz = self.geo.enu_vec_to_ecef(ve, vn, vu)
            ori = self._compute_orientation(ent, loc_xyz)
            other_b = parse_hex_bytes(ent.dr_other_hex, 15)
            pdu = EntityStatePDU(
                protocol_version=ver, exercise_id=ex_id, pdu_status=pstatus, timestamp=ts,
                entity_id=ent.entity_id, force_id=ent.force_id,
                entity_type=ent.entity_type, alt_entity_type=ent.alt_entity_type,
                velocity_xyz=vel_xyz, location_xyz=loc_xyz, orientation_rtp=ori,
                appearance=ent.appearance, dr_algorithm=ent.dr_algorithm, dr_other_params=other_b,
                dr_lin_acc=ent.dr_lin_acc, dr_ang_vel=ent.dr_ang_vel,
                marking_charset=ent.marking_charset, marking=ent.marking,
                capabilities=ent.capabilities, artic_params=ent.artic_params,
            )
            raw = pdu.pack()
            if self.net.send_pdu(raw, f"ESPDU[{ent.entity_id}]") and not silent:
                self.log_msg(f"TX ESPDU [{ent.entity_id}] {len(raw)}B E:{ent.east:+.0f} N:{ent.north:+.0f}", THEME["emerald"], "TX")

    def _resolve_target(self, shooter: LocalEntity) -> Tuple[EntityID, float, float, float, float]:
        if self.var_w_auto_target.get():
            candidates: List[Tuple[float, EntityID, float, float]] = []
            for r in self.remote_entities.values():
                if r.force_id != shooter.force_id:
                    candidates.append((math.hypot(r.east - shooter.east, r.north - shooter.north), r.entity_id, r.east, r.north))
            for o in self.local_entities:
                if o.entity_id != shooter.entity_id and o.force_id != shooter.force_id:
                    candidates.append((math.hypot(o.east - shooter.east, o.north - shooter.north), o.entity_id, o.east, o.north))
            if candidates:
                dist, tid, te, tn = min(candidates, key=lambda x: x[0])
                dx, dy = te - shooter.east, tn - shooter.north
                d = max(dist, 1.0)
                return tid, dx / d, dy / d, min(d, 4000.0), te
        tid = EntityID(
            u16(parse_int_any(self.var_w_tgt_site.get())),
            u16(parse_int_any(self.var_w_tgt_app.get())),
            u16(parse_int_any(self.var_w_tgt_ent.get())),
        )
        hdg_r = math.radians(shooter.heading_deg)
        rng = float(self.var_w_range.get() or 1500.0)
        return tid, math.sin(hdg_r), math.cos(hdg_r), rng, shooter.east + math.sin(hdg_r) * rng

    def send_fire_pdu(self) -> None:
        shooter = self._selected_entity()
        if shooter is None:
            return
        try:
            ver, ex_id, pstatus, ts = self._header_params()
            target_id, ux, uy, rng, _ = self._resolve_target(shooter)
            mun_id = EntityID(
                u16(parse_int_any(self.var_w_mun_site.get(), shooter.entity_id.site)),
                u16(parse_int_any(self.var_w_mun_app.get(), shooter.entity_id.app)),
                u16(parse_int_any(self.var_w_mun_ent.get(), 9001)),
            )
            mt = EntityType(*[parse_int_any(v.get()) for v in self.var_w_mt])
            fmi = u32(parse_int_any(self.var_w_fmi.get()))
            wh = u16(parse_int_any(self.var_w_warhead.get()))
            fuse = u16(parse_int_any(self.var_w_fuse.get()))
            qty = u16(parse_int_any(self.var_w_qty.get(), 1))
            rate = u16(parse_int_any(self.var_w_rate.get(), 1))
            spd = max(50.0, float(self.var_w_speed.get() or 650.0))
        except Exception as exc:
            self.log_msg(f"FirePDU param error: {exc}", THEME["crimson"], "ERR")
            return

        evid = EntityID(shooter.entity_id.site, shooter.entity_id.app, self.event_seq & 0xFFFF)
        self.event_seq += 1
        loc_xyz = self.geo.enu_to_ecef(shooter.east, shooter.north, shooter.alt)
        vel_xyz = self.geo.enu_vec_to_ecef(ux * spd, uy * spd, 0.0)
        end_e, end_n = shooter.east + ux * rng, shooter.north + uy * rng

        pdu = FirePDU(
            ver, ex_id, pstatus, ts, shooter.entity_id, target_id, mun_id, evid, fmi,
            loc_xyz, mt, wh, fuse, qty, rate, vel_xyz, rng,
        )
        sent = self.net.send_pdu(pdu.pack(), "FIRE") if self.net.connected else False
        self.fire_effects.append(FireEffect(shooter.east, shooter.north, end_e, end_n, THEME["amber"], time.monotonic()))
        tag = "TX" if sent else "LOCAL"
        self.log_msg(f"{tag} FIRE [{shooter.entity_id}] -> [{target_id}] RNG:{rng:.0f}m WH:{wh}", THEME["amber"], "TX")

        if self.var_w_auto_det.get():
            flight_t = clamp(rng / spd, 0.3, 2.2)
            det_loc = self.geo.enu_to_ecef(end_e, end_n, shooter.alt)
            self.pending_detonations.append((time.monotonic() + flight_t, shooter, target_id, evid, det_loc, vel_xyz))

    def _transmit_detonation(
        self, shooter: LocalEntity, target_id: EntityID, evid: EntityID,
        loc_xyz: Tuple[float, float, float], vel_xyz: Tuple[float, float, float],
    ) -> None:
        try:
            ver, ex_id, pstatus, ts = self._header_params()
            mun_id = EntityID(
                u16(parse_int_any(self.var_w_mun_site.get(), shooter.entity_id.site)),
                u16(parse_int_any(self.var_w_mun_app.get(), shooter.entity_id.app)),
                u16(parse_int_any(self.var_w_mun_ent.get(), 9001)),
            )
            mt = EntityType(*[parse_int_any(v.get()) for v in self.var_w_mt])
            wh = u16(parse_int_any(self.var_w_warhead.get()))
            fuse = u16(parse_int_any(self.var_w_fuse.get()))
            qty = u16(parse_int_any(self.var_w_qty.get(), 1))
            rate = u16(parse_int_any(self.var_w_rate.get(), 1))
            loc_ent = tuple(float(v.get()) for v in self.var_w_loc_ent)  # type: ignore[assignment]
            res = int(self.var_w_det_res.get().split(":")[0])
        except Exception as exc:
            self.log_msg(f"DetonationPDU error: {exc}", THEME["crimson"], "ERR")
            return

        pdu = DetonationPDU(
            ver, ex_id, pstatus, ts, shooter.entity_id, target_id, mun_id, evid,
            vel_xyz, loc_xyz, mt, wh, fuse, qty, rate, loc_ent, res, shooter.artic_params,
        )
        raw = pdu.pack()
        sent = self.net.send_pdu(raw, "DET") if self.net.connected else False
        e, n, _u = self.geo.ecef_to_enu(*loc_xyz)
        self.det_effects.append(DetonationEffect(e, n, THEME["amber"], res, time.monotonic()))
        self.log_msg(f"{'TX' if sent else 'LOCAL'} DET [{evid}] {len(raw)}B RES:{res}", THEME["amber"], "TX")

    def send_detonation_pdu_manual(self) -> None:
        shooter = self._selected_entity()
        if shooter is None:
            return
        tid, ux, uy, rng, _ = self._resolve_target(shooter)
        evid = EntityID(shooter.entity_id.site, shooter.entity_id.app, self.event_seq & 0xFFFF)
        self.event_seq += 1
        loc_xyz = self.geo.enu_to_ecef(shooter.east + ux * rng, shooter.north + uy * rng, shooter.alt)
        vel_xyz = self.geo.enu_vec_to_ecef(ux * 600.0, uy * 600.0, 0.0)
        self._transmit_detonation(shooter, tid, evid, loc_xyz, vel_xyz)

    # -------------------------------------------------------------------------
    # Logging & Receive Queue
    # -------------------------------------------------------------------------
    def clear_log(self) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def log_msg(self, msg: str, color: str = THEME["text_main"], category: str = "INFO") -> None:
        flt = self.var_log_filter.get()
        if flt != "ALL" and flt != category:
            return
        ts = datetime.now().strftime("%H:%M:%S")
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.insert(tk.END, f"[{ts}] [{category:<5}] {msg}\n", color)
        lines = int(self.txt_log.index("end-1c").split(".")[0])
        if lines > 220:
            self.txt_log.delete("1.0", f"{lines - 180}.0")
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _drain_rx_queue(self, now: float) -> None:
        self_ids = {e.entity_id.as_tuple() for e in self.local_entities}
        while True:
            try:
                kind, payload = self.rx_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "error":
                self.log_msg(str(payload), THEME["crimson"], "ERR")
            elif kind == "info":
                self.log_msg(str(payload), THEME["text_dim"], "INFO")
            elif kind == "espdu":
                pdu, addr = payload  # type: ignore[misc]
                key = pdu.entity_id.as_tuple()
                if self.var_ignore_self.get() and key in self_ids:
                    continue
                e, n, u = self.geo.ecef_to_enu(*pdu.location_xyz)
                ve, vn, vu = self.geo.ecef_vec_to_enu(*pdu.velocity_xyz)
                spd = math.hypot(ve, vn)
                if self.var_strict_ori.get():
                    lat, lon, _ = self.geo.ecef_to_geodetic(*pdu.location_xyz)
                    hdg, pitch, roll = self.geo.ecef_euler_to_ned_euler(lat, lon, *pdu.orientation_rtp)
                else:
                    hdg = math.degrees(pdu.orientation_rtp[0]) % 360.0
                    pitch = math.degrees(pdu.orientation_rtp[1])
                    roll = math.degrees(pdu.orientation_rtp[2])

                is_new = key not in self.remote_entities
                ent = self.remote_entities.get(key)
                if ent is None:
                    ent = RemoteEntity(
                        entity_id=pdu.entity_id, protocol_version=pdu.protocol_version,
                        exercise_id=pdu.exercise_id, pdu_status=pdu.pdu_status,
                        force_id=pdu.force_id, entity_type=pdu.entity_type,
                        alt_entity_type=pdu.alt_entity_type, marking=pdu.marking,
                        marking_charset=pdu.marking_charset, east=e, north=n, alt=u,
                        ve=ve, vn=vn, vu=vu, heading_deg=hdg, pitch_deg=pitch, roll_deg=roll,
                        speed_mps=spd, appearance=pdu.appearance, capabilities=pdu.capabilities,
                        dr_algorithm=pdu.dr_algorithm, dr_other_hex=bytes_to_hex(pdu.dr_other_params),
                        dr_lin_acc=pdu.dr_lin_acc, dr_ang_vel=pdu.dr_ang_vel,
                        artic_params=pdu.artic_params, last_seen=now, addr=addr,
                    )
                    self.remote_entities[key] = ent
                else:
                    ent.force_id = pdu.force_id
                    ent.entity_type = pdu.entity_type
                    ent.marking = pdu.marking
                    ent.east, ent.north, ent.alt = e, n, u
                    ent.ve, ent.vn, ent.vu = ve, vn, vu
                    ent.heading_deg, ent.pitch_deg, ent.roll_deg = hdg, pitch, roll
                    ent.speed_mps = spd
                    ent.appearance = pdu.appearance
                    ent.capabilities = pdu.capabilities
                    ent.dr_algorithm = pdu.dr_algorithm
                    ent.dr_lin_acc = pdu.dr_lin_acc
                    ent.dr_ang_vel = pdu.dr_ang_vel
                    ent.artic_params = pdu.artic_params
                    ent.last_seen = now
                    ent.addr = addr
                ent.trail.append((e, n))
                if is_new:
                    self.log_msg(
                        f"RX NEW [{pdu.entity_id}] {pdu.marking} v{pdu.protocol_version} DR:{pdu.dr_algorithm} ({addr[0]}:{addr[1]})",
                        FORCE_COLORS.get(pdu.force_id, THEME["cyan"]), "RX",
                    )
            elif kind == "fire":
                pdu, addr = payload  # type: ignore[misc]
                if self.var_ignore_self.get() and pdu.firing_entity_id.as_tuple() in self_ids:
                    continue
                e, n, _u = self.geo.ecef_to_enu(*pdu.location_xyz)
                ve, vn, _vu = self.geo.ecef_vec_to_enu(*pdu.velocity_xyz)
                vnorm = max(math.hypot(ve, vn), 1e-3)
                rng = max(min(pdu.range_m, 15000.0), 300.0)
                self.fire_effects.append(FireEffect(e, n, e + (ve / vnorm) * rng, n + (vn / vnorm) * rng, THEME["crimson"], now))
                self.log_msg(f"RX FIRE [{pdu.firing_entity_id}] -> [{pdu.target_entity_id}] WH:{pdu.warhead}", THEME["crimson"], "RX")
            elif kind == "det":
                pdu, addr = payload  # type: ignore[misc]
                e, n, _u = self.geo.ecef_to_enu(*pdu.location_xyz)
                self.det_effects.append(DetonationEffect(e, n, THEME["magenta"], pdu.detonation_result, now))
                self.log_msg(f"RX DET [{pdu.event_id}] RES:{pdu.detonation_result} ({addr[0]}:{addr[1]})", THEME["magenta"], "RX")

    # -------------------------------------------------------------------------
    # Physics, Dead Reckoning & Mutual Radar Detection
    # -------------------------------------------------------------------------
    def _remote_display_pos(self, ent: RemoteEntity, now: float) -> Tuple[float, float, float]:
        if not self.var_dr_extrap.get() or ent.dr_algorithm in (0, 1):
            return ent.east, ent.north, ent.heading_deg
        dt = clamp(now - ent.last_seen, 0.0, 5.0)
        pe = ent.east + ent.ve * dt
        pn = ent.north + ent.vn * dt
        if ent.dr_algorithm in (4, 5, 8, 9):
            pe += 0.5 * ent.dr_lin_acc[0] * dt * dt
            pn += 0.5 * ent.dr_lin_acc[1] * dt * dt
        hdg = (ent.heading_deg + math.degrees(ent.dr_ang_vel[2]) * dt) % 360.0
        return pe, pn, hdg

    def _update_physics(self, dt: float, now: float) -> None:
        sel = self._selected_entity()
        for ent in self.local_entities:
            # Skip frozen or destroyed entities
            if (ent.appearance & (1 << 21)) or (((ent.appearance >> 3) & 0x3) == 3):
                continue
            manual_turn = 0.0
            if ent is sel:
                spd_d = 0.0
                if "w" in self.pressed_keys or "up" in self.pressed_keys:
                    spd_d += 130.0 * dt
                if "s" in self.pressed_keys or "down" in self.pressed_keys:
                    spd_d -= 130.0 * dt
                if spd_d != 0.0:
                    ent.speed_mps = clamp(ent.speed_mps + spd_d, 0.0, 450.0)
                    self.var_e_speed.set(ent.speed_mps)
                if "a" in self.pressed_keys or "left" in self.pressed_keys:
                    manual_turn -= 95.0 * dt
                if "d" in self.pressed_keys or "right" in self.pressed_keys:
                    manual_turn += 95.0 * dt

            if manual_turn != 0.0:
                ent.heading_deg = (ent.heading_deg + manual_turn) % 360.0
            elif ent.auto_patrol:
                if ent.waypoint is not None:
                    we, wn = ent.waypoint
                    if math.hypot(we - ent.east, wn - ent.north) < 60.0:
                        ent.waypoint = None
                    else:
                        tgt_hdg = math.degrees(math.atan2(we - ent.east, wn - ent.north)) % 360.0
                        diff = (tgt_hdg - ent.heading_deg + 540.0) % 360.0 - 180.0
                        ent.heading_deg = (ent.heading_deg + clamp(diff, -70.0 * dt, 70.0 * dt)) % 360.0
                else:
                    dist_o = math.hypot(ent.east, ent.north)
                    limit = max(self.radar_range_scale * 0.72, 900.0)
                    if dist_o > limit:
                        to_c = math.degrees(math.atan2(-ent.east, -ent.north)) % 360.0
                        diff = (to_c - ent.heading_deg + 540.0) % 360.0 - 180.0
                        ent.heading_deg = (ent.heading_deg + clamp(diff, -60.0 * dt, 60.0 * dt)) % 360.0
                    else:
                        turn_rate = 14.0 if ent.force_id == 1 else -13.0
                        ent.heading_deg = (ent.heading_deg + turn_rate * dt) % 360.0

            hdg_r = math.radians(ent.heading_deg)
            ent.east += ent.speed_mps * math.sin(hdg_r) * dt
            ent.north += ent.speed_mps * math.cos(hdg_r) * dt
            if not ent.trail or math.hypot(ent.east - ent.trail[-1][0], ent.north - ent.trail[-1][1]) > 40.0:
                ent.trail.append((ent.east, ent.north))

        # Pending auto-detonations
        remain = []
        for item in self.pending_detonations:
            fire_t, shooter, tid, evid, loc_xyz, vel_xyz = item
            if now >= fire_t:
                self._transmit_detonation(shooter, tid, evid, loc_xyz, vel_xyz)
            else:
                remain.append(item)
        self.pending_detonations = remain

        self.sweep_angle = (self.sweep_angle + 80.0 * dt) % 360.0

    def _is_hostile_pair(self, f1: int, f2: int) -> bool:
        if self.var_radar_rule.get() == "OPPOSING_ONLY":
            return (f1 == 1 and f2 == 2) or (f1 == 2 and f2 == 1)
        return f1 != f2

    def _can_detect(
        self, se: float, sn: float, shdg: float, srng: float, sfov: float, de: float, dn: float
    ) -> Tuple[bool, float, float]:
        dx, dy = de - se, dn - sn
        dist = math.hypot(dx, dy)
        brg = math.degrees(math.atan2(dx, dy)) % 360.0
        if dist > srng:
            return False, dist, brg
        if sfov < 359.5:
            rel = (brg - shdg + 540.0) % 360.0 - 180.0
            if abs(rel) > sfov * 0.5:
                return False, dist, brg
        return True, dist, brg

    def _update_radar_detections(self, now: float) -> Tuple[Set[str], Set[str]]:
        try:
            rem_rng = max(100.0, float(self.var_remote_radar_rng.get() or 2000.0))
            rem_fov = clamp(float(self.var_remote_radar_fov.get() or 360.0), 10.0, 360.0)
        except ValueError:
            rem_rng, rem_fov = 2000.0, 360.0

        # Unified node list for mutual radar check
        nodes = []
        for le in self.local_entities:
            nodes.append({
                "key": f"L:{le.entity_id}",
                "is_local": True,
                "id": str(le.entity_id),
                "mark": le.marking,
                "force": le.force_id,
                "e": le.east, "n": le.north, "alt": le.alt,
                "hdg": le.heading_deg,
                "rng": le.radar_range_m, "fov": le.radar_fov_deg,
            })
        for re in self.remote_entities.values():
            pe, pn, phdg = self._remote_display_pos(re, now)
            nodes.append({
                "key": f"R:{re.entity_id}",
                "is_local": False,
                "id": str(re.entity_id),
                "mark": re.marking,
                "force": re.force_id,
                "e": pe, "n": pn, "alt": re.alt,
                "hdg": phdg,
                "rng": rem_rng, "fov": rem_fov,
            })

        tracks: List[RadarTrack] = []
        detected_remote_ids: Set[str] = set()
        alerted_local_ids: Set[str] = set()
        has_mutual = False
        has_warn = False

        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                a, b = nodes[i], nodes[j]
                if not self._is_hostile_pair(a["force"], b["force"]):
                    continue
                a_sees_b, dist, brg_ab = self._can_detect(a["e"], a["n"], a["hdg"], a["rng"], a["fov"], b["e"], b["n"])
                b_sees_a, _, brg_ba = self._can_detect(b["e"], b["n"], b["hdg"], b["rng"], b["fov"], a["e"], a["n"])
                if not (a_sees_b or b_sees_a):
                    continue

                if a_sees_b and b_sees_a:
                    state = "MUTUAL"
                    has_mutual = True
                elif a["is_local"] and a_sees_b:
                    state = "LOCK"
                elif b["is_local"] and b_sees_a:
                    state = "LOCK"
                else:
                    state = "WARN"
                    has_warn = True

                if a_sees_b and not b["is_local"]:
                    detected_remote_ids.add(b["id"])
                if b_sees_a and not a["is_local"]:
                    detected_remote_ids.add(a["id"])
                if b_sees_a and a["is_local"]:
                    alerted_local_ids.add(a["id"])
                if a_sees_b and b["is_local"]:
                    alerted_local_ids.add(b["id"])

                # Normalize display so local observer leads when one side is local
                obs, tgt, brg = (a, b, brg_ab) if (a["is_local"] or not b["is_local"]) else (b, a, brg_ba)
                tracks.append(
                    RadarTrack(
                        observer_id=obs["id"], observer_marking=obs["mark"], observer_is_local=obs["is_local"],
                        observer_pos=(obs["e"], obs["n"]),
                        target_id=tgt["id"], target_marking=tgt["mark"], target_is_local=tgt["is_local"],
                        target_pos=(tgt["e"], tgt["n"]), target_force=tgt["force"],
                        range_m=dist, bearing_deg=brg, alt_diff_m=tgt["alt"] - obs["alt"],
                        status=state,
                    )
                )

        prev_cnt = len(self.radar_tracks)
        self.radar_tracks = tracks
        if len(tracks) > prev_cnt:
            t = tracks[0]
            self.log_msg(f"RADAR {t.status}: {t.observer_marking} <-> {t.target_marking} ({t.range_m:.0f}m)", THEME["magenta"] if t.status == "MUTUAL" else THEME["amber"], "RADAR")

        if has_mutual:
            self.var_radar_alert.set(f"MUTUAL LOCK [{len(tracks)}]")
            self.lbl_radar_badge.configure(fg=THEME["magenta"])
        elif tracks or has_warn:
            self.var_radar_alert.set(f"CONTACT [{len(tracks)}]")
            self.lbl_radar_badge.configure(fg=THEME["amber"])
        else:
            self.var_radar_alert.set("RADAR CLEAR")
            self.lbl_radar_badge.configure(fg=THEME["emerald"])

        return detected_remote_ids, alerted_local_ids

    # -------------------------------------------------------------------------
    # Rendering (Tactical Radar Scope)
    # -------------------------------------------------------------------------
    def _radar_geometry(self) -> Tuple[float, float, float]:
        w = max(self.radar.winfo_width(), 200)
        h = max(self.radar.winfo_height(), 200)
        return w / 2.0, h / 2.0, min(w, h) * 0.44

    def _enu_to_px(self, e: float, n: float, cx: float, cy: float, radius: float) -> Tuple[float, float]:
        scale = radius / self.radar_range_scale
        return cx + e * scale, cy - n * scale

    def _draw_entity_marker(
        self, cx: float, cy: float, radius: float, e: float, n: float, hdg: float,
        color: str, label: str, sublabel: str, is_local: bool, is_selected: bool,
        is_alerted: bool, is_locked: bool, ghost: bool = False,
    ) -> None:
        px, py = self._enu_to_px(e, n, cx, cy, radius)
        rad = math.radians(hdg)
        sz = 11 if is_selected else (9 if is_local else 8)
        draw_col = THEME["text_dim"] if ghost else color

        nose = (px + sz * math.sin(rad), py - sz * math.cos(rad))
        lw = (px + sz * 0.72 * math.sin(rad + 2.45), py - sz * 0.72 * math.cos(rad + 2.45))
        rw = (px + sz * 0.72 * math.sin(rad - 2.45), py - sz * 0.72 * math.cos(rad - 2.45))
        self.radar.create_line(px, py, px + (sz + 14) * math.sin(rad), py - (sz + 14) * math.cos(rad), fill=draw_col, width=1)
        self.radar.create_polygon(
            nose[0], nose[1], lw[0], lw[1], rw[0], rw[1],
            fill=draw_col if is_local and not ghost else "",
            outline=draw_col, width=2 if not is_local else 1,
        )

        if is_selected:
            self.radar.create_oval(px - 15, py - 15, px + 15, py + 15, outline=THEME["emerald"], width=1, dash=(3, 3))
        if is_alerted:
            self.radar.create_oval(px - 20, py - 20, px + 20, py + 20, outline=THEME["crimson"], width=2)
        if is_locked:
            b = 15
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                self.radar.create_line(px + sx * b, py + sy * b, px + sx * (b - 5), py + sy * b, fill=THEME["magenta"], width=2)
                self.radar.create_line(px + sx * b, py + sy * b, px + sx * b, py + sy * (b - 5), fill=THEME["magenta"], width=2)

        self.radar.create_text(px + 17, py - 7, text=label, anchor="w", fill=draw_col, font=("Consolas", 8, "bold"))
        self.radar.create_text(px + 17, py + 5, text=sublabel, anchor="w", fill=THEME["text_dim"], font=("Consolas", 7))

    def _draw_radar_coverage(self, cx: float, cy: float, radius: float, e: float, n: float, hdg: float, rng_m: float, fov_deg: float, color: str) -> None:
        px, py = self._enu_to_px(e, n, cx, cy, radius)
        rr = rng_m * (radius / self.radar_range_scale)
        if fov_deg >= 359.5:
            self.radar.create_oval(px - rr, py - rr, px + rr, py + rr, outline=color, width=1, dash=(2, 6))
        else:
            start_tk = 90.0 - hdg - fov_deg / 2.0
            self.radar.create_arc(px - rr, py - rr, px + rr, py + rr, start=start_tk, extent=fov_deg, style=tk.PIESLICE, outline=color, width=1, dash=(2, 5))

    def _render_radar(self, now: float, detected_remote: Set[str], alerted_local: Set[str]) -> None:
        self.radar.delete("all")
        cx, cy, radius = self._radar_geometry()

        # Sweep sector
        sweep_start = 90.0 - self.sweep_angle
        for i, col in enumerate(("#072436", "#061C2C", "#051522", "#040F1A")):
            self.radar.create_arc(cx - radius, cy - radius, cx + radius, cy + radius, start=sweep_start + i * 7, extent=7, fill=col, outline="")

        # Range rings
        for frac in (0.25, 0.5, 0.75, 1.0):
            rr = radius * frac
            self.radar.create_oval(cx - rr, cy - rr, cx + rr, cy + rr, outline=THEME["cyan"] if frac == 1.0 else THEME["grid"], width=1)
            self.radar.create_text(cx + 4, cy - rr + 10, text=f"{(self.radar_range_scale * frac) / 1000.0:.2f}km", anchor="w", fill=THEME["text_dim"], font=("Consolas", 7))

        self.radar.create_line(cx - radius, cy, cx + radius, cy, fill=THEME["grid"])
        self.radar.create_line(cx, cy - radius, cx, cy + radius, fill=THEME["grid"])
        for t, ox, oy in (("N", 0, -radius - 12), ("S", 0, radius + 12), ("E", radius + 12, 0), ("W", -radius - 12, 0)):
            self.radar.create_text(cx + ox, cy + oy, text=t, fill=THEME["cyan"], font=("Consolas", 9, "bold"))

        srad = math.radians(self.sweep_angle)
        self.radar.create_line(cx, cy, cx + radius * math.sin(srad), cy - radius * math.cos(srad), fill=THEME["cyan"], width=1)

        # Coverage rings
        if self.var_show_rings.get():
            for ent in self.local_entities:
                self._draw_radar_coverage(cx, cy, radius, ent.east, ent.north, ent.heading_deg, ent.radar_range_m, ent.radar_fov_deg, "#1B465F" if ent.force_id == 1 else "#4B1E30")

        # Radar track link lines
        locked_target_ids: Set[str] = set()
        for tr in self.radar_tracks:
            locked_target_ids.add(tr.target_id)
            x1, y1 = self._enu_to_px(*tr.observer_pos, cx, cy, radius)
            x2, y2 = self._enu_to_px(*tr.target_pos, cx, cy, radius)
            line_col = THEME["magenta"] if tr.status == "MUTUAL" else (THEME["amber"] if tr.status == "LOCK" else THEME["crimson"])
            self.radar.create_line(x1, y1, x2, y2, fill=line_col, width=2 if tr.status == "MUTUAL" else 1, dash=(6, 4))
            mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            self.radar.create_text(mx, my - 7, text=f"{tr.status} {tr.range_m:.0f}m", fill=line_col, font=("Consolas", 7, "bold"))

        # Effects: Fire & Detonation
        self.fire_effects = [ef for ef in self.fire_effects if now - ef.created_at < ef.duration]
        for ef in self.fire_effects:
            x1, y1 = self._enu_to_px(ef.start_e, ef.start_n, cx, cy, radius)
            x2, y2 = self._enu_to_px(ef.end_e, ef.end_n, cx, cy, radius)
            age = now - ef.created_at
            self.radar.create_line(x1, y1, x2, y2, fill=ef.color, width=3 if age < 0.3 else 1, dash=() if age < 0.3 else (5, 4))

        self.det_effects = [de for de in self.det_effects if now - de.created_at < de.duration]
        for de in self.det_effects:
            px, py = self._enu_to_px(de.e, de.n, cx, cy, radius)
            rr = 6 + ((now - de.created_at) / de.duration) * 32
            self.radar.create_oval(px - rr, py - rr, px + rr, py + rr, outline=de.color, width=2)
            self.radar.create_text(px, py - rr - 6, text=f"DET:{de.result_code}", fill=de.color, font=("Consolas", 7, "bold"))

        # Prune stale remote entities
        stale = [k for k, v in self.remote_entities.items() if now - v.last_seen > self.ENTITY_TIMEOUT_S]
        for k in stale:
            rem = self.remote_entities.pop(k)
            self.log_msg(f"Timeout [{rem.entity_id}] {rem.marking}", THEME["text_dim"], "INFO")

        # Draw remote entities
        hide_un = self.var_hide_undetected.get()
        for ent in self.remote_entities.values():
            eid_s = str(ent.entity_id)
            is_det = eid_s in detected_remote
            if hide_un and not is_det:
                continue
            pe, pn, phdg = self._remote_display_pos(ent, now)
            if len(ent.trail) >= 2 and (not hide_un or is_det):
                pts = [c for e, n in ent.trail for c in self._enu_to_px(e, n, cx, cy, radius)]
                self.radar.create_line(*pts, fill=FORCE_COLORS.get(ent.force_id, THEME["cyan"]), width=1, stipple="gray50")
            # Raw received position dot when DR moves marker
            if self.var_dr_extrap.get() and math.hypot(pe - ent.east, pn - ent.north) > 15.0:
                rx, ry = self._enu_to_px(ent.east, ent.north, cx, cy, radius)
                self.radar.create_oval(rx - 2, ry - 2, rx + 2, ry + 2, fill=THEME["text_dim"], outline="")
            self._draw_entity_marker(
                cx, cy, radius, pe, pn, phdg,
                FORCE_COLORS.get(ent.force_id, THEME["cyan"]),
                ent.marking, f"{eid_s} {ent.speed_mps:.0f}m/s",
                is_local=False, is_selected=False, is_alerted=False,
                is_locked=(eid_s in locked_target_ids), ghost=(not is_det and ent.force_id != 1),
            )

        # Draw local entities
        for idx, ent in enumerate(self.local_entities):
            is_sel = idx == self.selected_idx
            eid_s = str(ent.entity_id)
            if ent.waypoint is not None:
                wx, wy = self._enu_to_px(*ent.waypoint, cx, cy, radius)
                ox, oy = self._enu_to_px(ent.east, ent.north, cx, cy, radius)
                self.radar.create_line(ox, oy, wx, wy, fill=THEME["cyan_soft"], dash=(4, 4))
                self.radar.create_oval(wx - 5, wy - 5, wx + 5, wy + 5, outline=THEME["cyan"])
            if len(ent.trail) >= 2:
                pts = [c for e, n in ent.trail for c in self._enu_to_px(e, n, cx, cy, radius)]
                col = THEME["emerald"] if is_sel else FORCE_COLORS.get(ent.force_id, THEME["cyan"])
                self.radar.create_line(*pts, fill=col, width=1)
            dmg = (ent.appearance >> 3) & 0x3
            sub = f"HDG {ent.heading_deg:05.1f}° {ent.speed_mps:.0f}m/s" + (f" D:{dmg}" if dmg else "")
            self._draw_entity_marker(
                cx, cy, radius, ent.east, ent.north, ent.heading_deg,
                FORCE_COLORS.get(ent.force_id, THEME["cyan"]),
                ent.marking, sub, is_local=True, is_selected=is_sel,
                is_alerted=(eid_s in alerted_local), is_locked=(eid_s in locked_target_ids),
            )

    # -------------------------------------------------------------------------
    # HUD Updates
    # -------------------------------------------------------------------------
    def _refresh_entity_tree(self) -> None:
        self.var_ent_count.set(f"LOCAL: {len(self.local_entities)}  REM: {len(self.remote_entities)}")
        self.tree_local.delete(*self.tree_local.get_children())
        for idx, ent in enumerate(self.local_entities):
            iid = f"L:{idx}"
            self.tree_local.insert(
                "", tk.END, iid=iid,
                values=(str(ent.entity_id), ent.marking, FORCE_LABELS.get(ent.force_id, "OTH")[:6],
                        f"{ent.east:+.0f}/{ent.north:+.0f}", f"{ent.speed_mps:.0f}"),
            )
            if idx == self.selected_idx:
                self.tree_local.selection_set(iid)

    def _update_hud_text(self) -> None:
        self.var_tx_rx.set(f"TX {self.net.tx_count:04d}  |  RX {self.net.rx_count:04d}")
        self.var_clock.set(datetime.now().strftime("%Y-%m-%d  %H:%M:%S"))
        self.var_last_tx.set(f"LAST TX: {self.net.last_tx_info}")
        self.var_last_rx.set(f"LAST RX: {self.net.last_rx_info}")
        self.var_ent_count.set(f"LOCAL: {len(self.local_entities)}  REM: {len(self.remote_entities)}")

        sel = self._selected_entity()
        if sel is not None:
            ex, ey, ez = self.geo.enu_to_ecef(sel.east, sel.north, sel.alt)
            lat, lon, alt = self.geo.ecef_to_geodetic(ex, ey, ez)
            self.var_telemetry.set(
                f"[{sel.marking}] E:{sel.east:+06.0f} N:{sel.north:+06.0f} ALT:{sel.alt:04.0f}m  "
                f"HDG:{sel.heading_deg:05.1f}° SPD:{sel.speed_mps:03.0f}m/s  "
                f"| LL({lat:.4f},{lon:.4f})  ECEF({ex:.0f},{ey:.0f},{ez:.0f})"
            )

        # Contacts Tree
        self.tree_contacts.delete(*self.tree_contacts.get_children())
        for tr in self.radar_tracks:
            self.tree_contacts.insert(
                "", tk.END,
                values=(
                    tr.status,
                    f"{tr.observer_marking} ({tr.observer_id})",
                    f"{tr.target_marking} ({tr.target_id})",
                    f"{tr.range_m:.0f}m",
                    f"{tr.bearing_deg:05.1f}°",
                    f"{tr.alt_diff_m:+.0f}m",
                    FORCE_LABELS.get(tr.target_force, "OTH")[:6],
                ),
                tags=(tr.status,),
            )

    def _loop(self) -> None:
        if self.closing:
            return
        now = time.monotonic()
        dt = clamp(now - self.last_frame_t, 0.001, 0.1)
        self.last_frame_t = now

        self._drain_rx_queue(now)
        self._update_physics(dt, now)
        det_remote, alert_local = self._update_radar_detections(now)

        if self.net.connected:
            interval = 1.0 / max(float(self.var_tx_hz.get()), 0.5)
            if now - self.last_tx_t >= interval:
                self.send_all_espdus(silent=True)
                self.last_tx_t = now

        self._render_radar(now, det_remote, alert_local)
        if int(now * 4) != int((now - dt) * 4):
            self._update_hud_text()
            self._refresh_entity_tree()

        self.after_id = self.root.after(33, self._loop)

    def on_close(self) -> None:
        self.closing = True
        if self.after_id is not None:
            self.root.after_cancel(self.after_id)
        self.net.stop()
        self.root.destroy()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="DIS (IEEE 1278.1 v6/v7) Full-Parameter Simulator")
    p.add_argument("--local-ip", default="127.0.0.1")
    p.add_argument("--local-port", type=int, default=3000)
    p.add_argument("--remote-ip", default="127.0.0.1")
    p.add_argument("--remote-port", type=int, default=3001)
    p.add_argument("--exercise", type=int, default=1)
    p.add_argument("--site", type=int, default=1)
    p.add_argument("--app", type=int, default=1)
    p.add_argument("--entity", type=int, default=1)
    p.add_argument("--marking", default="ALPHA-01")
    p.add_argument("--force", default="FRIENDLY", choices=list(FORCE_LABELS.values()))
    p.add_argument("--entities", type=int, default=1, help="Initial local entity count")
    p.add_argument("--ref-lat", type=float, default=34.6937)
    p.add_argument("--ref-lon", type=float, default=135.5023)
    p.add_argument("--ref-alt", type=float, default=0.0)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    root = tk.Tk()
    DISSimulatorApp(root, args)
    root.mainloop()


if __name__ == "__main__":
    main()
