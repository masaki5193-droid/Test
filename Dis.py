#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DIS (IEEE 1278.1 v6) Futuristic Tactical Simulator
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
from typing import Deque, Dict, List, Optional, Tuple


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
    "amber": "#FFB300",
    "other": "#90A4AE",
}

FORCE_LABELS = {
    0: "OTHER",
    1: "FRIENDLY",
    2: "OPPOSING",
    3: "NEUTRAL",
}
FORCE_BY_LABEL = {v: k for k, v in FORCE_LABELS.items()}
FORCE_COLORS = {
    0: THEME["other"],
    1: THEME["cyan"],
    2: THEME["crimson"],
    3: THEME["amber"],
}


# =============================================================================
# DIS (IEEE 1278.1 v6) Constants & Struct Definitions
# =============================================================================
DIS_PROTOCOL_VERSION = 6
PDU_TYPE_ENTITY_STATE = 1
PDU_TYPE_FIRE = 2
FAMILY_ENTITY_INFO = 1
FAMILY_WARFARE = 2

HEADER_FMT = ">BBBBIHH"         # 12 bytes
ENTITY_ID_FMT = ">HHH"          # 6 bytes
ENTITY_META_FMT = ">BB"         # 2 bytes (force_id, num_articulation_params)
ENTITY_TYPE_FMT = ">BBHBBBB"    # 8 bytes
KINEMATICS_FMT = ">fffdddfff"   # 48 bytes (vel, loc, ori)
UINT32_FMT = ">I"               # 4 bytes
DR_FMT = ">B15sffffff"          # 40 bytes (dead reckoning params)
MARKING_FMT = ">B11s"           # 12 bytes (charset, 11 ASCII chars)
BURST_TAIL_FMT = ">HHHH"        # 8 bytes (warhead, fuse, quantity, rate)
FIRE_TAIL_FMT = ">ffff"         # 16 bytes (vx, vy, vz, range)

ESPDU_LENGTH = 144
FIRE_PDU_LENGTH = 96


def make_dis_timestamp(now: Optional[float] = None) -> int:
    """Relative DIS timestamp (seconds within hour scaled to 31 bits, LSB=0)."""
    t = time.time() if now is None else now
    ticks = int((t % 3600.0) * (2147483647.0 / 3600.0))
    return (ticks << 1) & 0xFFFFFFFF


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
        return (self.site, self.app, self.entity)

    def __str__(self) -> str:
        return f"{self.site}:{self.app}:{self.entity}"


@dataclass(frozen=True)
class EntityType:
    kind: int = 1         # Platform
    domain: int = 2       # Air
    country: int = 110    # Japan
    category: int = 1
    subcategory: int = 0
    specific: int = 0
    extra: int = 0

    def as_tuple(self) -> Tuple[int, int, int, int, int, int, int]:
        return (
            self.kind,
            self.domain,
            self.country,
            self.category,
            self.subcategory,
            self.specific,
            self.extra,
        )


@dataclass
class EntityStatePDU:
    exercise_id: int
    entity_id: EntityID
    force_id: int
    entity_type: EntityType
    velocity_xyz: Tuple[float, float, float]
    location_xyz: Tuple[float, float, float]
    orientation_rtp: Tuple[float, float, float]  # psi, theta, phi (rad)
    marking: str = "NODE-01"
    appearance: int = 0
    capabilities: int = 0
    timestamp: int = field(default_factory=make_dis_timestamp)

    def pack(self) -> bytes:
        header = struct.pack(
            HEADER_FMT,
            DIS_PROTOCOL_VERSION,
            self.exercise_id & 0xFF,
            PDU_TYPE_ENTITY_STATE,
            FAMILY_ENTITY_INFO,
            self.timestamp,
            ESPDU_LENGTH,
            0,
        )
        eid = struct.pack(ENTITY_ID_FMT, *self.entity_id.as_tuple())
        meta = struct.pack(ENTITY_META_FMT, self.force_id & 0xFF, 0)
        etype = struct.pack(ENTITY_TYPE_FMT, *self.entity_type.as_tuple())
        kin = struct.pack(
            KINEMATICS_FMT,
            *self.velocity_xyz,
            *self.location_xyz,
            *self.orientation_rtp,
        )
        app = struct.pack(UINT32_FMT, self.appearance & 0xFFFFFFFF)
        dr = struct.pack(DR_FMT, 2, b"\x00" * 15, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        mark = struct.pack(MARKING_FMT, 1, encode_marking(self.marking))
        caps = struct.pack(UINT32_FMT, self.capabilities & 0xFFFFFFFF)
        return header + eid + meta + etype + etype + kin + app + dr + mark + caps

    @classmethod
    def unpack(cls, data: bytes) -> "EntityStatePDU":
        if len(data) < ESPDU_LENGTH:
            raise ValueError(f"ESPDU too short: {len(data)} bytes")
        off = 0
        _ver, ex_id, _ptype, _fam, ts, _length, _pad = struct.unpack_from(HEADER_FMT, data, off)
        off += struct.calcsize(HEADER_FMT)
        site, app, ent = struct.unpack_from(ENTITY_ID_FMT, data, off)
        off += struct.calcsize(ENTITY_ID_FMT)
        force_id, _num_art = struct.unpack_from(ENTITY_META_FMT, data, off)
        off += struct.calcsize(ENTITY_META_FMT)
        et = struct.unpack_from(ENTITY_TYPE_FMT, data, off)
        off += struct.calcsize(ENTITY_TYPE_FMT)
        # Skip Alternative Entity Type
        off += struct.calcsize(ENTITY_TYPE_FMT)
        vx, vy, vz, lx, ly, lz, psi, theta, phi = struct.unpack_from(KINEMATICS_FMT, data, off)
        off += struct.calcsize(KINEMATICS_FMT)
        (appearance,) = struct.unpack_from(UINT32_FMT, data, off)
        off += struct.calcsize(UINT32_FMT)
        # Skip Dead Reckoning Parameters
        off += struct.calcsize(DR_FMT)
        _charset, raw_mark = struct.unpack_from(MARKING_FMT, data, off)
        off += struct.calcsize(MARKING_FMT)
        (capabilities,) = struct.unpack_from(UINT32_FMT, data, off)

        return cls(
            exercise_id=ex_id,
            entity_id=EntityID(site, app, ent),
            force_id=force_id,
            entity_type=EntityType(*et),
            velocity_xyz=(vx, vy, vz),
            location_xyz=(lx, ly, lz),
            orientation_rtp=(psi, theta, phi),
            marking=decode_marking(raw_mark),
            appearance=appearance,
            capabilities=capabilities,
            timestamp=ts,
        )


@dataclass
class FirePDU:
    exercise_id: int
    firing_entity_id: EntityID
    target_entity_id: EntityID
    munition_entity_id: EntityID
    event_id: EntityID
    location_xyz: Tuple[float, float, float]
    velocity_xyz: Tuple[float, float, float]
    range_m: float = 1200.0
    munition_type: EntityType = field(default_factory=lambda: EntityType(2, 2, 110, 1, 1, 0, 0))
    timestamp: int = field(default_factory=make_dis_timestamp)

    def pack(self) -> bytes:
        header = struct.pack(
            HEADER_FMT,
            DIS_PROTOCOL_VERSION,
            self.exercise_id & 0xFF,
            PDU_TYPE_FIRE,
            FAMILY_WARFARE,
            self.timestamp,
            FIRE_PDU_LENGTH,
            0,
        )
        ids = (
            struct.pack(ENTITY_ID_FMT, *self.firing_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.target_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.munition_entity_id.as_tuple())
            + struct.pack(ENTITY_ID_FMT, *self.event_id.as_tuple())
            + struct.pack(UINT32_FMT, 0)
        )
        loc = struct.pack(">ddd", *self.location_xyz)
        burst = struct.pack(ENTITY_TYPE_FMT, *self.munition_type.as_tuple()) + struct.pack(
            BURST_TAIL_FMT, 0, 0, 1, 0
        )
        tail = struct.pack(FIRE_TAIL_FMT, *self.velocity_xyz, self.range_m)
        return header + ids + loc + burst + tail

    @classmethod
    def unpack(cls, data: bytes) -> "FirePDU":
        if len(data) < FIRE_PDU_LENGTH:
            raise ValueError(f"FirePDU too short: {len(data)} bytes")
        off = 0
        _ver, ex_id, _ptype, _fam, ts, _length, _pad = struct.unpack_from(HEADER_FMT, data, off)
        off += struct.calcsize(HEADER_FMT)
        fid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off))
        off += 6
        tid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off))
        off += 6
        mid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off))
        off += 6
        evid = EntityID(*struct.unpack_from(ENTITY_ID_FMT, data, off))
        off += 6
        off += 4  # fire_mission_index
        lx, ly, lz = struct.unpack_from(">ddd", data, off)
        off += 24
        mt = EntityType(*struct.unpack_from(ENTITY_TYPE_FMT, data, off))
        off += 8 + 8  # munition type + burst tail
        vx, vy, vz, rng = struct.unpack_from(FIRE_TAIL_FMT, data, off)

        return cls(
            exercise_id=ex_id,
            firing_entity_id=fid,
            target_entity_id=tid,
            munition_entity_id=mid,
            event_id=evid,
            location_xyz=(lx, ly, lz),
            velocity_xyz=(vx, vy, vz),
            range_m=rng,
            munition_type=mt,
            timestamp=ts,
        )


# =============================================================================
# WGS-84 Geodetic <-> ECEF <-> Local ENU Converter
# =============================================================================
class GeoConverter:
    A = 6378137.0
    F = 1.0 / 298.257223563
    E2 = F * (2.0 - F)

    def __init__(self, ref_lat_deg: float = 34.6937, ref_lon_deg: float = 135.5023, ref_alt_m: float = 0.0):
        self.ref_lat = math.radians(ref_lat_deg)
        self.ref_lon = math.radians(ref_lon_deg)
        self.sin_lat = math.sin(self.ref_lat)
        self.cos_lat = math.cos(self.ref_lat)
        self.sin_lon = math.sin(self.ref_lon)
        self.cos_lon = math.cos(self.ref_lon)
        self.ref_x, self.ref_y, self.ref_z = self._geodetic_to_ecef(
            self.ref_lat, self.ref_lon, ref_alt_m
        )

    def _geodetic_to_ecef(self, lat: float, lon: float, alt: float) -> Tuple[float, float, float]:
        s_lat = math.sin(lat)
        c_lat = math.cos(lat)
        n = self.A / math.sqrt(1.0 - self.E2 * s_lat * s_lat)
        x = (n + alt) * c_lat * math.cos(lon)
        y = (n + alt) * c_lat * math.sin(lon)
        z = (n * (1.0 - self.E2) + alt) * s_lat
        return (x, y, z)

    def enu_vec_to_ecef(self, e: float, n: float, u: float) -> Tuple[float, float, float]:
        dx = -self.sin_lon * e - self.sin_lat * self.cos_lon * n + self.cos_lat * self.cos_lon * u
        dy = self.cos_lon * e - self.sin_lat * self.sin_lon * n + self.cos_lat * self.sin_lon * u
        dz = self.cos_lat * n + self.sin_lat * u
        return (dx, dy, dz)

    def enu_to_ecef(self, e: float, n: float, u: float) -> Tuple[float, float, float]:
        dx, dy, dz = self.enu_vec_to_ecef(e, n, u)
        return (self.ref_x + dx, self.ref_y + dy, self.ref_z + dz)

    def ecef_to_enu(self, x: float, y: float, z: float) -> Tuple[float, float, float]:
        dx = x - self.ref_x
        dy = y - self.ref_y
        dz = z - self.ref_z
        e = -self.sin_lon * dx + self.cos_lon * dy
        n = -self.sin_lat * self.cos_lon * dx - self.sin_lat * self.sin_lon * dy + self.cos_lat * dz
        u = self.cos_lat * self.cos_lon * dx + self.cos_lat * self.sin_lon * dy + self.sin_lat * dz
        return (e, n, u)

    def ecef_vec_to_enu(self, dx: float, dy: float, dz: float) -> Tuple[float, float, float]:
        e = -self.sin_lon * dx + self.cos_lon * dy
        n = -self.sin_lat * self.cos_lon * dx - self.sin_lat * self.sin_lon * dy + self.cos_lat * dz
        u = self.cos_lat * self.cos_lon * dx + self.cos_lat * self.sin_lon * dy + self.sin_lat * dz
        return (e, n, u)


# =============================================================================
# Runtime State Structures
# =============================================================================
@dataclass
class RemoteEntity:
    entity_id: EntityID
    force_id: int
    marking: str
    east: float
    north: float
    alt: float
    heading_deg: float
    speed_mps: float
    last_seen: float
    addr: Tuple[str, int]
    trail: Deque[Tuple[float, float]] = field(default_factory=lambda: deque(maxlen=60))


@dataclass
class FireEffect:
    start_e: float
    start_n: float
    end_e: float
    end_n: float
    color: str
    created_at: float
    duration: float = 1.4


# =============================================================================
# UDP Network Node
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
        self.connected = False

    def start(self, local_ip: str, local_port: int, remote_ip: str, remote_port: int) -> None:
        self.stop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        sock.bind((local_ip, local_port))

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

    def send_pdu(self, payload: bytes) -> bool:
        if not self.connected or self.sock is None or self.remote_addr is None:
            return False
        try:
            self.sock.sendto(payload, self.remote_addr)
            self.tx_count += 1
            return True
        except OSError as exc:
            self.rx_queue.put(("error", f"TX failed: {exc}"))
            return False

    def _recv_loop(self) -> None:
        while not self.stop_event.is_set() and self.sock is not None:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break

            if len(data) < struct.calcsize(HEADER_FMT):
                continue

            ver, _ex_id, pdu_type, _fam, _ts, _length, _pad = struct.unpack_from(HEADER_FMT, data, 0)
            if ver != DIS_PROTOCOL_VERSION:
                self.rx_queue.put(("info", f"Ignored PDU ver={ver} from {addr[0]}:{addr[1]}"))
                continue

            try:
                if pdu_type == PDU_TYPE_ENTITY_STATE:
                    pdu = EntityStatePDU.unpack(data)
                    self.rx_count += 1
                    self.rx_queue.put(("espdu", (pdu, addr)))
                elif pdu_type == PDU_TYPE_FIRE:
                    pdu = FirePDU.unpack(data)
                    self.rx_count += 1
                    self.rx_queue.put(("fire", (pdu, addr)))
            except ValueError as exc:
                self.rx_queue.put(("error", f"RX parse error: {exc}"))


# =============================================================================
# Futuristic Minimalist GUI Application
# =============================================================================
class DISSimulatorApp:
    RADAR_RANGE_M = 2500.0
    ENTITY_TIMEOUT_S = 8.0

    def __init__(self, root: tk.Tk, args: argparse.Namespace):
        self.root = root
        self.root.title("DIS // Tactical Node Simulator (IEEE 1278.1 v6)")
        self.root.geometry("1220x740")
        self.root.minsize(1020, 640)
        self.root.configure(bg=THEME["bg_root"])

        self.geo = GeoConverter()
        self.rx_queue: "queue.Queue[Tuple[str, object]]" = queue.Queue()
        self.net = DISNetworkNode(self.rx_queue)

        # Own entity kinematics (Local ENU plane)
        self.own_e = 0.0
        self.own_n = 0.0
        self.own_alt = 120.0
        self.own_heading_deg = 45.0
        self.own_speed_mps = 120.0
        self.own_trail: Deque[Tuple[float, float]] = deque(maxlen=70)
        self.waypoint: Optional[Tuple[float, float]] = None
        self.event_seq = 1

        self.remote_entities: Dict[Tuple[int, int, int], RemoteEntity] = {}
        self.fire_effects: List[FireEffect] = []

        # Control states
        self.pressed_keys = set()
        self.sweep_angle = 0.0
        self.last_frame_t = time.monotonic()
        self.last_tx_t = 0.0
        self.closing = False
        self.after_id: Optional[str] = None

        # Tk Variables
        self.var_local_ip = tk.StringVar(value=args.local_ip)
        self.var_local_port = tk.StringVar(value=str(args.local_port))
        self.var_remote_ip = tk.StringVar(value=args.remote_ip)
        self.var_remote_port = tk.StringVar(value=str(args.remote_port))
        self.var_exercise = tk.StringVar(value=str(args.exercise))
        self.var_site = tk.StringVar(value=str(args.site))
        self.var_app = tk.StringVar(value=str(args.app))
        self.var_entity = tk.StringVar(value=str(args.entity))
        self.var_marking = tk.StringVar(value=args.marking)
        self.var_force = tk.StringVar(value=args.force.upper())
        self.var_ignore_self = tk.BooleanVar(value=True)
        self.var_auto_patrol = tk.BooleanVar(value=True)
        self.var_speed = tk.DoubleVar(value=120.0)
        self.var_tx_hz = tk.DoubleVar(value=2.0)

        self.var_status = tk.StringVar(value="STANDBY")
        self.var_tx_rx = tk.StringVar(value="TX 0000  |  RX 0000")
        self.var_clock = tk.StringVar(value="")
        self.var_telemetry = tk.StringVar(value="")

        self._setup_styles()
        self._build_ui()
        self._bind_events()

        self.log_msg("DIS Node initialized. Configure IP/Port and click CONNECT.", THEME["cyan"])
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._loop()

    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")

        style.configure(
            "Futuristic.TButton",
            background=THEME["cyan_soft"],
            foreground=THEME["cyan"],
            bordercolor=THEME["cyan"],
            lightcolor=THEME["cyan"],
            darkcolor=THEME["cyan"],
            borderwidth=1,
            padding=(10, 6),
            font=("Consolas", 9, "bold"),
        )
        style.map(
            "Futuristic.TButton",
            background=[("active", "#115975"), ("disabled", "#101A2B")],
            foreground=[("active", THEME["text_main"]), ("disabled", THEME["text_dim"])],
        )

        style.configure(
            "Danger.TButton",
            background="#381020",
            foreground=THEME["crimson"],
            bordercolor=THEME["crimson"],
            borderwidth=1,
            padding=(10, 6),
            font=("Consolas", 9, "bold"),
        )
        style.map(
            "Danger.TButton",
            background=[("active", "#5A1731")],
            foreground=[("active", THEME["text_main"])],
        )

        style.configure(
            "Neutral.TButton",
            background=THEME["bg_card"],
            foreground=THEME["text_main"],
            bordercolor=THEME["border"],
            borderwidth=1,
            padding=(8, 5),
            font=("Consolas", 9),
        )
        style.map(
            "Neutral.TButton",
            background=[("active", "#182946")],
        )

        style.configure(
            "Dark.TCombobox",
            fieldbackground=THEME["bg_input"],
            background=THEME["bg_card"],
            foreground=THEME["text_main"],
            bordercolor=THEME["border"],
            arrowcolor=THEME["cyan"],
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", THEME["bg_input"])],
            foreground=[("readonly", THEME["text_main"])],
        )

        style.configure(
            "Dark.TCheckbutton",
            background=THEME["bg_panel"],
            foreground=THEME["text_dim"],
            font=("Consolas", 9),
        )
        style.map(
            "Dark.TCheckbutton",
            background=[("active", THEME["bg_panel"])],
            foreground=[("active", THEME["text_main"])],
        )

    def _build_ui(self) -> None:
        # ---- Top Header Bar ----
        header = tk.Frame(self.root, bg=THEME["bg_panel"], height=52, highlightthickness=1, highlightbackground=THEME["border"])
        header.pack(fill=tk.X, padx=10, pady=(10, 6))
        header.pack_propagate(False)

        title_box = tk.Frame(header, bg=THEME["bg_panel"])
        title_box.pack(side=tk.LEFT, padx=14)
        tk.Label(
            title_box,
            text="DIS // TACTICAL SIMULATOR",
            bg=THEME["bg_panel"],
            fg=THEME["cyan"],
            font=("Consolas", 14, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            title_box,
            text="  IEEE 1278.1 v6",
            bg=THEME["bg_panel"],
            fg=THEME["text_dim"],
            font=("Consolas", 9),
        ).pack(side=tk.LEFT, pady=(3, 0))

        right_hdr = tk.Frame(header, bg=THEME["bg_panel"])
        right_hdr.pack(side=tk.RIGHT, padx=14)

        self.lbl_counters = tk.Label(
            right_hdr,
            textvariable=self.var_tx_rx,
            bg=THEME["bg_panel"],
            fg=THEME["text_main"],
            font=("Consolas", 10),
        )
        self.lbl_counters.pack(side=tk.LEFT, padx=(0, 16))

        self.status_dot = tk.Canvas(right_hdr, width=12, height=12, bg=THEME["bg_panel"], highlightthickness=0)
        self.status_dot.pack(side=tk.LEFT, padx=(0, 5))
        self.dot_id = self.status_dot.create_oval(2, 2, 10, 10, fill=THEME["amber"], outline="")

        self.lbl_status = tk.Label(
            right_hdr,
            textvariable=self.var_status,
            bg=THEME["bg_panel"],
            fg=THEME["amber"],
            font=("Consolas", 10, "bold"),
        )
        self.lbl_status.pack(side=tk.LEFT, padx=(0, 14))

        tk.Label(
            right_hdr,
            textvariable=self.var_clock,
            bg=THEME["bg_panel"],
            fg=THEME["text_dim"],
            font=("Consolas", 9),
        ).pack(side=tk.LEFT)

        # ---- Main Split Body ----
        body = tk.Frame(self.root, bg=THEME["bg_root"])
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        # Left: Tactical Radar Scope + Telemetry
        left = tk.Frame(body, bg=THEME["bg_panel"], highlightthickness=1, highlightbackground=THEME["border"])
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8))

        radar_hdr = tk.Frame(left, bg=THEME["bg_panel"])
        radar_hdr.pack(fill=tk.X, padx=12, pady=(8, 4))
        tk.Label(
            radar_hdr,
            text="TACTICAL SCOPE  [RNG 2.5 KM]",
            bg=THEME["bg_panel"],
            fg=THEME["text_dim"],
            font=("Consolas", 9, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            radar_hdr,
            text="CLICK: SET WAYPOINT  |  WASD/ARROWS: STEER",
            bg=THEME["bg_panel"],
            fg=THEME["text_dim"],
            font=("Consolas", 8),
        ).pack(side=tk.RIGHT)

        self.radar = tk.Canvas(
            left,
            bg=THEME["bg_radar"],
            highlightthickness=1,
            highlightbackground=THEME["border"],
            cursor="crosshair",
        )
        self.radar.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 8))

        telemetry_bar = tk.Frame(left, bg=THEME["bg_card"], height=36, highlightthickness=1, highlightbackground=THEME["border"])
        telemetry_bar.pack(fill=tk.X, padx=12, pady=(0, 10))
        telemetry_bar.pack_propagate(False)
        tk.Label(
            telemetry_bar,
            textvariable=self.var_telemetry,
            bg=THEME["bg_card"],
            fg=THEME["emerald"],
            font=("Consolas", 9),
        ).pack(side=tk.LEFT, padx=10)

        # Right: Control & Telemetry Console
        right = tk.Frame(body, bg=THEME["bg_root"], width=410)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)

        self._build_network_card(right)
        self._build_control_card(right)
        self._build_entities_card(right)
        self._build_log_card(right)

    def _section_frame(self, parent: tk.Widget, title: str, expand: bool = False) -> tk.Frame:
        outer = tk.Frame(parent, bg=THEME["bg_panel"], highlightthickness=1, highlightbackground=THEME["border"])
        outer.pack(fill=tk.BOTH if expand else tk.X, expand=expand, pady=(0, 8))
        tk.Label(
            outer,
            text=title,
            bg=THEME["bg_panel"],
            fg=THEME["cyan"],
            font=("Consolas", 9, "bold"),
            anchor="w",
        ).pack(fill=tk.X, padx=12, pady=(8, 4))
        inner = tk.Frame(outer, bg=THEME["bg_panel"])
        inner.pack(fill=tk.BOTH if expand else tk.X, expand=expand, padx=12, pady=(0, 10))
        return inner

    def _make_entry(self, parent: tk.Widget, var: tk.StringVar, width: int = 14) -> tk.Entry:
        entry = tk.Entry(
            parent,
            textvariable=var,
            width=width,
            bg=THEME["bg_input"],
            fg=THEME["text_main"],
            insertbackground=THEME["cyan"],
            disabledbackground="#0A0F18",
            disabledforeground=THEME["text_dim"],
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=THEME["border"],
            highlightcolor=THEME["cyan"],
            font=("Consolas", 9),
        )
        return entry

    def _build_network_card(self, parent: tk.Widget) -> None:
        inner = self._section_frame(parent, "// NETWORK & ENTITY LINK")
        self.net_entries: List[tk.Widget] = []

        # Row 0: Local IP / Port
        tk.Label(inner, text="LOCAL IP", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).grid(row=0, column=0, sticky="w")
        tk.Label(inner, text="PORT", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).grid(row=0, column=1, sticky="w", padx=(8, 0))
        e_lip = self._make_entry(inner, self.var_local_ip, width=22)
        e_lp = self._make_entry(inner, self.var_local_port, width=9)
        e_lip.grid(row=1, column=0, sticky="ew", pady=(2, 6))
        e_lp.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(2, 6))

        # Row 2: Remote IP / Port
        tk.Label(inner, text="REMOTE IP", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).grid(row=2, column=0, sticky="w")
        tk.Label(inner, text="PORT", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).grid(row=2, column=1, sticky="w", padx=(8, 0))
        e_rip = self._make_entry(inner, self.var_remote_ip, width=22)
        e_rp = self._make_entry(inner, self.var_remote_port, width=9)
        e_rip.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        e_rp.grid(row=3, column=1, sticky="ew", padx=(8, 0), pady=(2, 8))

        # Row 4: Identity row
        id_row = tk.Frame(inner, bg=THEME["bg_panel"])
        id_row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        for col, (lbl, var, w) in enumerate(
            [
                ("EX", self.var_exercise, 4),
                ("SITE", self.var_site, 5),
                ("APP", self.var_app, 5),
                ("ENT", self.var_entity, 5),
                ("MARKING", self.var_marking, 11),
            ]
        ):
            tk.Label(id_row, text=lbl, bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 6, 0))
            ent = self._make_entry(id_row, var, width=w)
            ent.grid(row=1, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0), pady=(2, 0))
            self.net_entries.append(ent)

        # Row 5: Force + Ignore self
        opt_row = tk.Frame(inner, bg=THEME["bg_panel"])
        opt_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        tk.Label(opt_row, text="FORCE", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).pack(side=tk.LEFT)
        cmb_force = ttk.Combobox(
            opt_row,
            textvariable=self.var_force,
            values=list(FORCE_LABELS.values()),
            state="readonly",
            width=10,
            style="Dark.TCombobox",
            font=("Consolas", 9),
        )
        cmb_force.pack(side=tk.LEFT, padx=(6, 14))
        chk_self = ttk.Checkbutton(
            opt_row,
            text="Ignore Self ID",
            variable=self.var_ignore_self,
            style="Dark.TCheckbutton",
        )
        chk_self.pack(side=tk.LEFT)

        # Row 6: Connect Button
        self.btn_connect = ttk.Button(
            inner,
            text="CONNECT LINK",
            style="Futuristic.TButton",
            command=self.toggle_connection,
        )
        self.btn_connect.grid(row=6, column=0, columnspan=2, sticky="ew")

        inner.columnconfigure(0, weight=3)
        inner.columnconfigure(1, weight=1)
        self.net_entries.extend([e_lip, e_lp, e_rip, e_rp, cmb_force])

    def _build_control_card(self, parent: tk.Widget) -> None:
        inner = self._section_frame(parent, "// SIMULATION CONTROL")

        # Auto patrol toggle
        top_row = tk.Frame(inner, bg=THEME["bg_panel"])
        top_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Checkbutton(
            top_row,
            text="Auto Patrol / Waypoint",
            variable=self.var_auto_patrol,
            style="Dark.TCheckbutton",
        ).pack(side=tk.LEFT)
        ttk.Button(
            top_row,
            text="CLEAR WP",
            style="Neutral.TButton",
            command=lambda: setattr(self, "waypoint", None),
        ).pack(side=tk.RIGHT)

        # Sliders
        for lbl, var, lo, hi, res in [
            ("SPEED (m/s)", self.var_speed, 0, 350, 5),
            ("TX RATE (Hz)", self.var_tx_hz, 0.5, 10.0, 0.5),
        ]:
            row = tk.Frame(inner, bg=THEME["bg_panel"])
            row.pack(fill=tk.X, pady=(0, 4))
            tk.Label(row, text=lbl, width=12, anchor="w", bg=THEME["bg_panel"], fg=THEME["text_dim"], font=("Consolas", 8)).pack(side=tk.LEFT)
            tk.Scale(
                row,
                variable=var,
                from_=lo,
                to=hi,
                resolution=res,
                orient=tk.HORIZONTAL,
                bg=THEME["bg_panel"],
                fg=THEME["cyan"],
                troughcolor=THEME["bg_input"],
                activebackground=THEME["cyan"],
                highlightthickness=0,
                bd=0,
                sliderlength=16,
                font=("Consolas", 8),
            ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        # Manual action buttons
        btn_row = tk.Frame(inner, bg=THEME["bg_panel"])
        btn_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(
            btn_row,
            text="SEND ESPDU",
            style="Neutral.TButton",
            command=self.send_espdu,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        ttk.Button(
            btn_row,
            text="TRANSMIT FIRE PDU",
            style="Danger.TButton",
            command=self.send_fire_pdu,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

    def _build_entities_card(self, parent: tk.Widget) -> None:
        inner = self._section_frame(parent, "// ACTIVE REMOTE ENTITIES")
        self.txt_entities = tk.Text(
            inner,
            height=4,
            bg=THEME["bg_input"],
            fg=THEME["text_main"],
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=THEME["border"],
            font=("Consolas", 8),
            state=tk.DISABLED,
        )
        self.txt_entities.pack(fill=tk.X)

    def _build_log_card(self, parent: tk.Widget) -> None:
        inner = self._section_frame(parent, "// PDU STREAM LOG", expand=True)
        self.txt_log = tk.Text(
            inner,
            bg=THEME["bg_input"],
            fg=THEME["text_main"],
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=THEME["border"],
            font=("Consolas", 8),
            state=tk.DISABLED,
            wrap=tk.WORD,
        )
        self.txt_log.pack(fill=tk.BOTH, expand=True)
        for tag, color in [
            (THEME["cyan"], THEME["cyan"]),
            (THEME["emerald"], THEME["emerald"]),
            (THEME["crimson"], THEME["crimson"]),
            (THEME["amber"], THEME["amber"]),
            (THEME["text_dim"], THEME["text_dim"]),
        ]:
            self.txt_log.tag_configure(tag, foreground=color)

    def _bind_events(self) -> None:
        self.radar.bind("<Button-1>", self._on_radar_click)
        self.root.bind("<KeyPress>", self._on_key_press)
        self.root.bind("<KeyRelease>", self._on_key_release)

    def _on_key_press(self, event: tk.Event) -> None:
        if isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox)):
            return
        self.pressed_keys.add(event.keysym.lower())

    def _on_key_release(self, event: tk.Event) -> None:
        self.pressed_keys.discard(event.keysym.lower())

    def _on_radar_click(self, event: tk.Event) -> None:
        cx, cy, radius = self._radar_geometry()
        if radius <= 1:
            return
        scale = self.RADAR_RANGE_M / radius
        e = (event.x - cx) * scale
        n = (cy - event.y) * scale
        if math.hypot(e, n) <= self.RADAR_RANGE_M:
            self.waypoint = (e, n)
            self.log_msg(f"Waypoint set -> E:{e:+.0f}m  N:{n:+.0f}m", THEME["cyan"])

    # -------------------------------------------------------------------------
    # Configuration & Networking
    # -------------------------------------------------------------------------
    def _parse_int(self, text: str, name: str, lo: int, hi: int) -> int:
        val = int(text.strip())
        if not (lo <= val <= hi):
            raise ValueError(f"{name} must be between {lo} and {hi}")
        return val

    def _current_entity_id(self) -> EntityID:
        return EntityID(
            self._parse_int(self.var_site.get(), "SITE", 0, 65535),
            self._parse_int(self.var_app.get(), "APP", 0, 65535),
            self._parse_int(self.var_entity.get(), "ENTITY", 0, 65535),
        )

    def _set_controls_enabled(self, enabled: bool) -> None:
        for w in self.net_entries:
            if isinstance(w, ttk.Combobox):
                w.configure(state="readonly" if enabled else "disabled")
            else:
                w.configure(state="normal" if enabled else "disabled")

    def toggle_connection(self) -> None:
        if self.net.connected:
            self.net.stop()
            self._set_controls_enabled(True)
            self.btn_connect.configure(text="CONNECT LINK", style="Futuristic.TButton")
            self.var_status.set("STANDBY")
            self.lbl_status.configure(fg=THEME["amber"])
            self.status_dot.itemconfigure(self.dot_id, fill=THEME["amber"])
            self.log_msg("Link disconnected.", THEME["amber"])
            return

        try:
            local_ip = str(ipaddress.ip_address(self.var_local_ip.get().strip()))
            remote_ip = str(ipaddress.ip_address(self.var_remote_ip.get().strip()))
            local_port = self._parse_int(self.var_local_port.get(), "LOCAL PORT", 1, 65535)
            remote_port = self._parse_int(self.var_remote_port.get(), "REMOTE PORT", 1, 65535)
            _ = self._parse_int(self.var_exercise.get(), "EX", 0, 255)
            _ = self._current_entity_id()
            self.net.start(local_ip, local_port, remote_ip, remote_port)
        except Exception as exc:
            self.var_status.set("ERROR")
            self.lbl_status.configure(fg=THEME["crimson"])
            self.status_dot.itemconfigure(self.dot_id, fill=THEME["crimson"])
            self.log_msg(f"Link error: {exc}", THEME["crimson"])
            return

        self._set_controls_enabled(False)
        self.btn_connect.configure(text="DISCONNECT LINK", style="Danger.TButton")
        self.var_status.set("ONLINE")
        self.lbl_status.configure(fg=THEME["emerald"])
        self.status_dot.itemconfigure(self.dot_id, fill=THEME["emerald"])
        self.last_tx_t = 0.0
        self.log_msg(
            f"ONLINE | Local {local_ip}:{local_port} <-> Remote {remote_ip}:{remote_port}",
            THEME["emerald"],
        )

    def send_espdu(self, silent: bool = False) -> None:
        if not self.net.connected:
            if not silent:
                self.log_msg("Cannot transmit: link is offline.", THEME["amber"])
            return
        try:
            ex_id = self._parse_int(self.var_exercise.get(), "EX", 0, 255)
            eid = self._current_entity_id()
        except ValueError as exc:
            self.log_msg(f"Invalid ID: {exc}", THEME["crimson"])
            return

        hdg_rad = math.radians(self.own_heading_deg)
        ve = self.own_speed_mps * math.sin(hdg_rad)
        vn = self.own_speed_mps * math.cos(hdg_rad)
        loc_xyz = self.geo.enu_to_ecef(self.own_e, self.own_n, self.own_alt)
        vel_xyz = self.geo.enu_vec_to_ecef(ve, vn, 0.0)
        force_id = FORCE_BY_LABEL.get(self.var_force.get(), 1)

        pdu = EntityStatePDU(
            exercise_id=ex_id,
            entity_id=eid,
            force_id=force_id,
            entity_type=EntityType(),
            velocity_xyz=vel_xyz,
            location_xyz=loc_xyz,
            orientation_rtp=(hdg_rad, 0.0, 0.0),
            marking=self.var_marking.get().strip() or "NODE-01",
        )
        if self.net.send_pdu(pdu.pack()) and not silent:
            self.log_msg(f"TX ESPDU [{eid}] E:{self.own_e:+.0f} N:{self.own_n:+.0f}", THEME["emerald"])

    def send_fire_pdu(self) -> None:
        if not self.net.connected:
            self.log_msg("Cannot fire: link is offline.", THEME["amber"])
            return
        try:
            ex_id = self._parse_int(self.var_exercise.get(), "EX", 0, 255)
            eid = self._current_entity_id()
        except ValueError as exc:
            self.log_msg(f"Invalid ID: {exc}", THEME["crimson"])
            return

        # Aim at closest remote entity if available; otherwise fire forward along heading
        target_id = EntityID(0, 0, 0)
        if self.remote_entities:
            closest = min(
                self.remote_entities.values(),
                key=lambda r: math.hypot(r.east - self.own_e, r.north - self.own_n),
            )
            target_id = closest.entity_id
            dx, dy = closest.east - self.own_e, closest.north - self.own_n
            dist = max(math.hypot(dx, dy), 1.0)
            ux, uy = dx / dist, dy / dist
            range_m = min(dist, 2200.0)
        else:
            hdg_rad = math.radians(self.own_heading_deg)
            ux, uy = math.sin(hdg_rad), math.cos(hdg_rad)
            range_m = 1200.0

        proj_speed = 650.0
        loc_xyz = self.geo.enu_to_ecef(self.own_e, self.own_n, self.own_alt)
        vel_xyz = self.geo.enu_vec_to_ecef(ux * proj_speed, uy * proj_speed, 0.0)
        evid = EntityID(eid.site, eid.app, self.event_seq & 0xFFFF)
        self.event_seq += 1

        pdu = FirePDU(
            exercise_id=ex_id,
            firing_entity_id=eid,
            target_entity_id=target_id,
            munition_entity_id=EntityID(eid.site, eid.app, 9000 + (self.event_seq % 500)),
            event_id=evid,
            location_xyz=loc_xyz,
            velocity_xyz=vel_xyz,
            range_m=range_m,
        )
        if self.net.send_pdu(pdu.pack()):
            self.fire_effects.append(
                FireEffect(
                    start_e=self.own_e,
                    start_n=self.own_n,
                    end_e=self.own_e + ux * range_m,
                    end_n=self.own_n + uy * range_m,
                    color=THEME["amber"],
                    created_at=time.monotonic(),
                )
            )
            self.log_msg(f"TX FIRE  [{eid}] -> [{target_id}] RNG:{range_m:.0f}m", THEME["amber"])

    # -------------------------------------------------------------------------
    # Logging & Event Processing
    # -------------------------------------------------------------------------
    def log_msg(self, msg: str, color: str = THEME["text_main"]) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.insert(tk.END, f"[{ts}] {msg}\n", color)
        # Keep log bounded
        line_count = int(self.txt_log.index("end-1c").split(".")[0])
        if line_count > 160:
            self.txt_log.delete("1.0", f"{line_count - 140}.0")
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _drain_rx_queue(self) -> None:
        now = time.monotonic()
        try:
            self_id = self._current_entity_id().as_tuple()
        except ValueError:
            self_id = (-1, -1, -1)

        while True:
            try:
                kind, payload = self.rx_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "error":
                self.log_msg(str(payload), THEME["crimson"])
            elif kind == "info":
                self.log_msg(str(payload), THEME["text_dim"])
            elif kind == "espdu":
                pdu, addr = payload  # type: ignore[misc]
                key = pdu.entity_id.as_tuple()
                if self.var_ignore_self.get() and key == self_id:
                    continue
                e, n, u = self.geo.ecef_to_enu(*pdu.location_xyz)
                ve, vn, _vu = self.geo.ecef_vec_to_enu(*pdu.velocity_xyz)
                spd = math.hypot(ve, vn)
                hdg = math.degrees(pdu.orientation_rtp[0]) % 360.0

                is_new = key not in self.remote_entities
                ent = self.remote_entities.get(key)
                if ent is None:
                    ent = RemoteEntity(
                        entity_id=pdu.entity_id,
                        force_id=pdu.force_id,
                        marking=pdu.marking,
                        east=e,
                        north=n,
                        alt=u,
                        heading_deg=hdg,
                        speed_mps=spd,
                        last_seen=now,
                        addr=addr,
                    )
                    self.remote_entities[key] = ent
                else:
                    ent.force_id = pdu.force_id
                    ent.marking = pdu.marking
                    ent.east = e
                    ent.north = n
                    ent.alt = u
                    ent.heading_deg = hdg
                    ent.speed_mps = spd
                    ent.last_seen = now
                    ent.addr = addr
                ent.trail.append((e, n))
                if is_new:
                    self.log_msg(
                        f"RX NEW   [{pdu.entity_id}] {pdu.marking} ({addr[0]}:{addr[1]})",
                        FORCE_COLORS.get(pdu.force_id, THEME["cyan"]),
                    )
            elif kind == "fire":
                pdu, addr = payload  # type: ignore[misc]
                if self.var_ignore_self.get() and pdu.firing_entity_id.as_tuple() == self_id:
                    continue
                e, n, _u = self.geo.ecef_to_enu(*pdu.location_xyz)
                ve, vn, _vu = self.geo.ecef_vec_to_enu(*pdu.velocity_xyz)
                vnorm = max(math.hypot(ve, vn), 1e-3)
                rng = max(min(pdu.range_m, 2500.0), 300.0)
                self.fire_effects.append(
                    FireEffect(
                        start_e=e,
                        start_n=n,
                        end_e=e + (ve / vnorm) * rng,
                        end_n=n + (vn / vnorm) * rng,
                        color=THEME["crimson"],
                        created_at=now,
                    )
                )
                self.log_msg(
                    f"RX FIRE  [{pdu.firing_entity_id}] -> [{pdu.target_entity_id}] ({addr[0]}:{addr[1]})",
                    THEME["crimson"],
                )

    # -------------------------------------------------------------------------
    # Simulation Tick & Rendering
    # -------------------------------------------------------------------------
    def _update_physics(self, dt: float) -> None:
        # Speed control
        manual_spd_delta = 0.0
        if "w" in self.pressed_keys or "up" in self.pressed_keys:
            manual_spd_delta += 120.0 * dt
        if "s" in self.pressed_keys or "down" in self.pressed_keys:
            manual_spd_delta -= 120.0 * dt
        if manual_spd_delta != 0.0:
            new_spd = max(0.0, min(350.0, self.var_speed.get() + manual_spd_delta))
            self.var_speed.set(new_spd)
        self.own_speed_mps = float(self.var_speed.get())

        # Heading control
        manual_turn = 0.0
        if "a" in self.pressed_keys or "left" in self.pressed_keys:
            manual_turn -= 95.0 * dt
        if "d" in self.pressed_keys or "right" in self.pressed_keys:
            manual_turn += 95.0 * dt

        if manual_turn != 0.0:
            self.own_heading_deg = (self.own_heading_deg + manual_turn) % 360.0
        elif self.var_auto_patrol.get():
            if self.waypoint is not None:
                we, wn = self.waypoint
                dist = math.hypot(we - self.own_e, wn - self.own_n)
                if dist < 60.0:
                    self.waypoint = None
                else:
                    target_hdg = math.degrees(math.atan2(we - self.own_e, wn - self.own_n)) % 360.0
                    diff = (target_hdg - self.own_heading_deg + 540.0) % 360.0 - 180.0
                    max_turn = 65.0 * dt
                    self.own_heading_deg = (
                        self.own_heading_deg + max(-max_turn, min(max_turn, diff))
                    ) % 360.0
            else:
                # Smooth orbital patrol inside scope radius
                dist_origin = math.hypot(self.own_e, self.own_n)
                if dist_origin > self.RADAR_RANGE_M * 0.72:
                    to_center = math.degrees(math.atan2(-self.own_e, -self.own_n)) % 360.0
                    diff = (to_center - self.own_heading_deg + 540.0) % 360.0 - 180.0
                    self.own_heading_deg = (
                        self.own_heading_deg + max(-55.0 * dt, min(55.0 * dt, diff))
                    ) % 360.0
                else:
                    self.own_heading_deg = (self.own_heading_deg + 14.0 * dt) % 360.0

        hdg_rad = math.radians(self.own_heading_deg)
        self.own_e += self.own_speed_mps * math.sin(hdg_rad) * dt
        self.own_n += self.own_speed_mps * math.cos(hdg_rad) * dt

        # Clamp within display radius softly
        r = math.hypot(self.own_e, self.own_n)
        max_r = self.RADAR_RANGE_M * 0.96
        if r > max_r:
            self.own_e *= max_r / r
            self.own_n *= max_r / r

        if not self.own_trail or math.hypot(self.own_e - self.own_trail[-1][0], self.own_n - self.own_trail[-1][1]) > 35.0:
            self.own_trail.append((self.own_e, self.own_n))

        self.sweep_angle = (self.sweep_angle + 85.0 * dt) % 360.0

    def _radar_geometry(self) -> Tuple[float, float, float]:
        w = max(self.radar.winfo_width(), 200)
        h = max(self.radar.winfo_height(), 200)
        cx = w / 2.0
        cy = h / 2.0
        radius = min(w, h) * 0.44
        return cx, cy, radius

    def _enu_to_px(self, e: float, n: float, cx: float, cy: float, radius: float) -> Tuple[float, float]:
        scale = radius / self.RADAR_RANGE_M
        return cx + e * scale, cy - n * scale

    def _draw_entity_marker(
        self,
        cx: float,
        cy: float,
        radius: float,
        e: float,
        n: float,
        heading_deg: float,
        color: str,
        label: str,
        sublabel: str,
        is_self: bool = False,
    ) -> None:
        px, py = self._enu_to_px(e, n, cx, cy, radius)
        rad = math.radians(heading_deg)
        size = 11 if is_self else 9

        # Directional triangle
        nose = (px + size * math.sin(rad), py - size * math.cos(rad))
        left_wing = (px + size * 0.72 * math.sin(rad + 2.45), py - size * 0.72 * math.cos(rad + 2.45))
        right_wing = (px + size * 0.72 * math.sin(rad - 2.45), py - size * 0.72 * math.cos(rad - 2.45))

        # Heading vector line
        vec_len = 28 if is_self else 20
        vx = px + vec_len * math.sin(rad)
        vy = py - vec_len * math.cos(rad)
        self.radar.create_line(px, py, vx, vy, fill=color, width=1)
        self.radar.create_polygon(
            nose[0], nose[1], left_wing[0], left_wing[1], right_wing[0], right_wing[1],
            fill=color if is_self else "",
            outline=color,
            width=2 if not is_self else 1,
        )
        self.radar.create_text(
            px + 14, py - 8,
            text=label,
            anchor="w",
            fill=color,
            font=("Consolas", 8, "bold"),
        )
        self.radar.create_text(
            px + 14, py + 4,
            text=sublabel,
            anchor="w",
            fill=THEME["text_dim"],
            font=("Consolas", 7),
        )

    def _render_radar(self, now: float) -> None:
        self.radar.delete("all")
        cx, cy, radius = self._radar_geometry()

        # Subtle sweep sector
        sweep_start_tk = 90.0 - self.sweep_angle
        for i in range(4):
            alpha_colors = ["#072436", "#061C2C", "#051522", "#040F1A"]
            self.radar.create_arc(
                cx - radius, cy - radius, cx + radius, cy + radius,
                start=sweep_start_tk + i * 7,
                extent=7,
                fill=alpha_colors[i],
                outline="",
            )

        # Range rings
        for frac in (0.25, 0.5, 0.75, 1.0):
            rr = radius * frac
            self.radar.create_oval(
                cx - rr, cy - rr, cx + rr, cy + rr,
                outline=THEME["cyan"] if frac == 1.0 else THEME["grid"],
                width=1,
            )
            dist_km = (self.RADAR_RANGE_M * frac) / 1000.0
            self.radar.create_text(
                cx + 4, cy - rr + 10,
                text=f"{dist_km:.2f}km",
                anchor="w",
                fill=THEME["text_dim"],
                font=("Consolas", 7),
            )

        # Crosshair axes
        self.radar.create_line(cx - radius, cy, cx + radius, cy, fill=THEME["grid"], width=1)
        self.radar.create_line(cx, cy - radius, cx, cy + radius, fill=THEME["grid"], width=1)
        for text, ox, oy in [("N", 0, -radius - 12), ("S", 0, radius + 12), ("E", radius + 12, 0), ("W", -radius - 12, 0)]:
            self.radar.create_text(cx + ox, cy + oy, text=text, fill=THEME["cyan"], font=("Consolas", 9, "bold"))

        # Sweep line
        srad = math.radians(self.sweep_angle)
        self.radar.create_line(
            cx, cy, cx + radius * math.sin(srad), cy - radius * math.cos(srad),
            fill=THEME["cyan"], width=1,
        )

        # Waypoint reticle
        if self.waypoint is not None:
            wx, wy = self._enu_to_px(self.waypoint[0], self.waypoint[1], cx, cy, radius)
            ox, oy = self._enu_to_px(self.own_e, self.own_n, cx, cy, radius)
            self.radar.create_line(ox, oy, wx, wy, fill=THEME["cyan_soft"], dash=(4, 4))
            self.radar.create_oval(wx - 7, wy - 7, wx + 7, wy + 7, outline=THEME["cyan"], width=1)
            self.radar.create_line(wx - 10, wy, wx + 10, wy, fill=THEME["cyan"], width=1)
            self.radar.create_line(wx, wy - 10, wx, wy + 10, fill=THEME["cyan"], width=1)

        # Fire tracer effects
        active_effects: List[FireEffect] = []
        for eff in self.fire_effects:
            age = now - eff.created_at
            if age < eff.duration:
                active_effects.append(eff)
                x1, y1 = self._enu_to_px(eff.start_e, eff.start_n, cx, cy, radius)
                x2, y2 = self._enu_to_px(eff.end_e, eff.end_n, cx, cy, radius)
                w_line = 3 if age < 0.35 else 1
                self.radar.create_line(x1, y1, x2, y2, fill=eff.color, width=w_line, dash=() if age < 0.35 else (6, 4))
                self.radar.create_oval(x2 - 5, y2 - 5, x2 + 5, y2 + 5, outline=eff.color, width=1)
        self.fire_effects = active_effects

        # Remote entity trails & markers
        stale_keys = [k for k, v in self.remote_entities.items() if now - v.last_seen > self.ENTITY_TIMEOUT_S]
        for k in stale_keys:
            rem = self.remote_entities.pop(k)
            self.log_msg(f"Entity timeout [{rem.entity_id}] {rem.marking}", THEME["text_dim"])

        for ent in self.remote_entities.values():
            color = FORCE_COLORS.get(ent.force_id, THEME["cyan"])
            if len(ent.trail) >= 2:
                pts = [coord for e, n in ent.trail for coord in self._enu_to_px(e, n, cx, cy, radius)]
                self.radar.create_line(*pts, fill=color, width=1, stipple="gray50")
            self._draw_entity_marker(
                cx, cy, radius, ent.east, ent.north, ent.heading_deg,
                color, ent.marking, f"{ent.entity_id}  {ent.speed_mps:.0f}m/s", is_self=False,
            )

        # Own trail & marker
        if len(self.own_trail) >= 2:
            pts = [coord for e, n in self.own_trail for coord in self._enu_to_px(e, n, cx, cy, radius)]
            self.radar.create_line(*pts, fill=THEME["emerald"], width=1)
        self._draw_entity_marker(
            cx, cy, radius, self.own_e, self.own_n, self.own_heading_deg,
            THEME["emerald"], self.var_marking.get().strip() or "SELF",
            f"HDG {self.own_heading_deg:05.1f}°  {self.own_speed_mps:.0f}m/s",
            is_self=True,
        )

    def _update_hud_text(self) -> None:
        self.var_tx_rx.set(f"TX {self.net.tx_count:04d}  |  RX {self.net.rx_count:04d}")
        self.var_clock.set(datetime.now().strftime("%Y-%m-%d  %H:%M:%S"))
        ecef_x, ecef_y, ecef_z = self.geo.enu_to_ecef(self.own_e, self.own_n, self.own_alt)
        self.var_telemetry.set(
            f"E {self.own_e:+07.1f}m   N {self.own_n:+07.1f}m   ALT {self.own_alt:05.1f}m   "
            f"HDG {self.own_heading_deg:05.1f}°   SPD {self.own_speed_mps:05.1f}m/s   "
            f"|  ECEF ({ecef_x:.0f}, {ecef_y:.0f}, {ecef_z:.0f})"
        )

        # Active remote entities compact list
        lines = []
        for ent in self.remote_entities.values():
            f_tag = FORCE_LABELS.get(ent.force_id, "OTH")[:3]
            lines.append(
                f"[{f_tag}] {ent.entity_id} {ent.marking:<10} "
                f"E:{ent.east:+6.0f} N:{ent.north:+6.0f} {ent.speed_mps:3.0f}m/s"
            )
        content = "\n".join(lines) if lines else "No remote entities detected..."
        self.txt_entities.configure(state=tk.NORMAL)
        self.txt_entities.delete("1.0", tk.END)
        self.txt_entities.insert("1.0", content)
        self.txt_entities.configure(state=tk.DISABLED)

    def _loop(self) -> None:
        if self.closing:
            return
        now = time.monotonic()
        dt = min(max(now - self.last_frame_t, 0.001), 0.1)
        self.last_frame_t = now

        self._drain_rx_queue()
        self._update_physics(dt)

        if self.net.connected:
            interval = 1.0 / max(float(self.var_tx_hz.get()), 0.5)
            if now - self.last_tx_t >= interval:
                self.send_espdu(silent=True)
                self.last_tx_t = now

        self._render_radar(now)
        self._update_hud_text()
        self.after_id = self.root.after(33, self._loop)

    def on_close(self) -> None:
        self.closing = True
        if self.after_id is not None:
            self.root.after_cancel(self.after_id)
        self.net.stop()
        self.root.destroy()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DIS (IEEE 1278.1 v6) Python Simulator")
    parser.add_argument("--local-ip", default="127.0.0.1")
    parser.add_argument("--local-port", type=int, default=3000)
    parser.add_argument("--remote-ip", default="127.0.0.1")
    parser.add_argument("--remote-port", type=int, default=3001)
    parser.add_argument("--exercise", type=int, default=1)
    parser.add_argument("--site", type=int, default=1)
    parser.add_argument("--app", type=int, default=1)
    parser.add_argument("--entity", type=int, default=1)
    parser.add_argument("--marking", default="ALPHA-01")
    parser.add_argument("--force", default="FRIENDLY", choices=list(FORCE_LABELS.values()))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    root = tk.Tk()
    DISSimulatorApp(root, args)
    root.mainloop()


if __name__ == "__main__":
    main()
