#!/usr/bin/env python3
import argparse
import asyncio
import binascii
import csv
import os
import re
import struct
import sys
import threading
import time
from datetime import datetime
from typing import List, Optional, Tuple

# Likely Obsidian BLE UUID family from macOS binary strings.
OBSIDIAN_UUID_BASE = "FE6416{xx}-B5A3-F393-E0A9-E50E24DCCA9E"
OBSIDIAN_UUIDS = [
    f"FE6416{i:02X}-B5A3-F393-E0A9-E50E24DCCA9E" for i in range(0x00, 0x12)
]
# Service …8AAB — измерения (macOS RadexDC + RadexM APK). 713 есть в Android-ветке.
OBSIDIAN_MEAS_UUIDS = [
    f"fe6417{i:02d}-00b0-4240-ba50-05ca45bf8aab" for i in range(1, 14)
]
# Подписи — эвристики для BLE. Смысл «мощность дозы в µSv/h» по USB/RPC см.
# https://github.com/Am6er/obsidian_test (MIS.med); прямого UUID↔RPC в репо нет.
OBSIDIAN_MEAS_HINTS = {
    "fe641701-00b0-4240-ba50-05ca45bf8aab": "f32_aux_small (often ~0.05–0.12; not main display; may be µSv-related)",
    "fe641702-00b0-4240-ba50-05ca45bf8aab": "f32_aux",
    "fe641703-00b0-4240-ba50-05ca45bf8aab": "f32_aux",
    "fe641704-00b0-4240-ba50-05ca45bf8aab": "unused_or_zero",
    "fe641705-00b0-4240-ba50-05ca45bf8aab": "u32_counter (interpret as u32, not f32)",
    "fe641706-00b0-4240-ba50-05ca45bf8aab": "unused_or_zero",
    "fe641707-00b0-4240-ba50-05ca45bf8aab": "unused_or_zero",
    "fe641708-00b0-4240-ba50-05ca45bf8aab": "unused_or_zero",
    "fe641709-00b0-4240-ba50-05ca45bf8aab": "f32_main_display_rate_guess_µSv_per_h (matches screen ~order)",
    "fe641710-00b0-4240-ba50-05ca45bf8aab": "f32_aux_rate_or_avg_guess",
    "fe641711-00b0-4240-ba50-05ca45bf8aab": "u16_status_or_level",
    "fe641712-00b0-4240-ba50-05ca45bf8aab": "u16_mode_or_flags",
    "fe641713-00b0-4240-ba50-05ca45bf8aab": "ch713_RadexM_extra_unknown",
}

def _hex(data: bytes) -> str:
    return binascii.hexlify(data).decode("ascii").upper()


def _is_obsidian_candidate(name: str, service_uuids: list[str], mfg_hex: str) -> bool:
    low_name = name.lower()
    if "obsidian" in low_name or "radex" in low_name or "quarta" in low_name:
        return True
    if any("fe64" in u.replace("-", "").lower() for u in service_uuids):
        return True
    if any("b5a3f393e0a9e50e24dcca9e" in u.replace("-", "").lower() for u in service_uuids):
        return True
    if "abba" in mfg_hex.lower() or "a00a" in mfg_hex.lower():
        return True
    return False


async def ble_scan(scan_seconds: float, candidates_only: bool) -> int:
    try:
        from bleak import BleakScanner
    except ImportError:
        print("ERROR: bleak is not installed. Install: pip install bleak")
        return 2

    print(f"[ble] scanning for {scan_seconds:.1f}s ...")
    discovered = await BleakScanner.discover(timeout=scan_seconds, return_adv=True)
    print(f"[ble] total devices found: {len(discovered)}")

    matches = 0
    for _, (d, adv) in discovered.items():
        name = d.name or adv.local_name or "<no-name>"
        service_uuids = adv.service_uuids or []
        mfg_parts = []
        for company_id, payload in (adv.manufacturer_data or {}).items():
            mfg_parts.append(f"{company_id:04X}:{_hex(bytes(payload))}")
        mfg_hex = " ".join(mfg_parts)
        candidate = _is_obsidian_candidate(name, service_uuids, mfg_hex)
        if candidates_only and not candidate:
            continue

        rssi = adv.rssi
        uuids = ",".join(service_uuids) if service_uuids else "-"
        mfg = mfg_hex if mfg_hex else "-"
        mark = "CANDIDATE" if candidate else "        "
        if candidate:
            matches += 1
        print(f"[ble] {mark} {d.address} | {name} | rssi={rssi} | uuids={uuids} | mfg={mfg}")

    if matches:
        print(f"[ble] candidates found: {matches}")
    else:
        print("[ble] no obvious Obsidian candidates in scan.")
    return 0


async def _ble_discover(scan_seconds: float):
    from bleak import BleakScanner

    return await BleakScanner.discover(timeout=scan_seconds, return_adv=True)


def _ble_pick_target(discovered, target: str):
    chosen = None
    target_low = target.lower()
    best_rssi = -9999
    for _, (d, adv) in discovered.items():
        name = d.name or adv.local_name or "<no-name>"
        service_uuids = adv.service_uuids or []
        mfg_parts = [f"{cid:04X}:{_hex(bytes(payload))}" for cid, payload in (adv.manufacturer_data or {}).items()]
        mfg_hex = " ".join(mfg_parts)
        candidate = _is_obsidian_candidate(name, service_uuids, mfg_hex)
        if target_low == "auto":
            if not candidate:
                continue
            rssi = adv.rssi if adv.rssi is not None else -9999
            if rssi > best_rssi:
                best_rssi = rssi
                chosen = (d, adv, name)
        else:
            if (
                target_low in (d.address or "").lower()
                or target_low in name.lower()
            ):
                chosen = (d, adv, name)
                break
    return chosen


def _ble_log_line(log_file: Optional[str], line: str) -> None:
    print(line)
    if not log_file:
        return
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ble_is_corebluetooth_uuid(s: str) -> bool:
    return bool(
        re.fullmatch(
            r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
            s.strip(),
        )
    )


async def _ble_gatt_dump(client, log_file: Optional[str], notify_seconds: float) -> bool:
    def on_notify(char, data: bytearray):
        _ble_log_line(log_file, f"[ble] NOTIFY {char.uuid} ({len(data)}): {_hex(bytes(data))}")

    if not client.is_connected:
        _ble_log_line(log_file, "[ble] failed to connect")
        return False
    _ble_log_line(log_file, "[ble] connected")

    services = client.services
    for svc in services:
        _ble_log_line(log_file, f"[ble] SERVICE {svc.uuid} | {svc.description}")
        for ch in svc.characteristics:
            props = ",".join(ch.properties)
            _ble_log_line(log_file, f"  [ble] CHAR {ch.uuid} | props={props}")

    readable = []
    for svc in services:
        for ch in svc.characteristics:
            if "read" in ch.properties:
                readable.append(ch.uuid)

    for uuid in OBSIDIAN_UUIDS:
        if uuid not in readable:
            readable.append(uuid)

    for uuid in readable:
        try:
            data = await client.read_gatt_char(uuid)
            _ble_log_line(log_file, f"[ble] READ {uuid} ({len(data)}): {_hex(bytes(data))}")
        except Exception:
            pass

    subscribed = []
    for svc in services:
        for ch in svc.characteristics:
            if "notify" in ch.properties:
                try:
                    await client.start_notify(ch.uuid, on_notify)
                    subscribed.append(ch.uuid)
                    _ble_log_line(log_file, f"[ble] notify on {ch.uuid}")
                except Exception:
                    pass

    if subscribed:
        _ble_log_line(log_file, f"[ble] waiting {notify_seconds:.1f}s for notifications")
        await asyncio.sleep(notify_seconds)
        for uuid in subscribed:
            try:
                await client.stop_notify(uuid)
            except Exception:
                pass
    else:
        _ble_log_line(log_file, "[ble] no notifiable characteristics found")
    return True


def _ble_decode_value(data: bytes) -> str:
    if len(data) == 4:
        f = struct.unpack("<f", data)[0]
        u = struct.unpack("<I", data)[0]
        return f"f32le={f:.6g} u32le={u}"
    if len(data) == 2:
        u_le = struct.unpack("<H", data)[0]
        u_be = struct.unpack(">H", data)[0]
        return f"u16le={u_le} u16be={u_be}"
    if len(data) == 1:
        return f"u8={data[0]}"
    return "raw"


def _ble_f32le_or_none(data: bytes) -> Optional[float]:
    if len(data) != 4:
        return None
    try:
        return float(struct.unpack("<f", data)[0])
    except Exception:
        return None


def _ble_u32le_or_none(data: bytes) -> Optional[int]:
    if len(data) != 4:
        return None
    try:
        return int(struct.unpack("<I", data)[0])
    except Exception:
        return None


def _ble_u16le_or_none(data: bytes) -> Optional[int]:
    if len(data) != 2:
        return None
    try:
        return int(struct.unpack("<H", data)[0])
    except Exception:
        return None


async def ble_poll(
    target: str,
    scan_seconds: float,
    reconnect_attempts: int,
    log_file: Optional[str],
    direct_connect: bool,
    interval: float,
    count: int,
) -> int:
    try:
        from bleak import BleakClient
    except ImportError:
        print("ERROR: bleak is not installed. Install: pip install bleak")
        return 2

    if log_file:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"\n=== BLE poll {datetime.now().isoformat()} ===\n")

    async def run_poll(client) -> int:
        if not client.is_connected:
            _ble_log_line(log_file, "[ble] failed to connect")
            return 1
        _ble_log_line(log_file, "[ble] connected; polling fe6417xx")
        loops = count if count > 0 else 10**9
        for i in range(loops):
            _ble_log_line(log_file, f"[ble] poll {i + 1}")
            values = {}
            for uuid in OBSIDIAN_MEAS_UUIDS:
                try:
                    data = await client.read_gatt_char(uuid)
                    raw = bytes(data)
                    values[uuid] = raw
                    pretty = _ble_decode_value(bytes(data))
                    hint = OBSIDIAN_MEAS_HINTS.get(uuid, "unknown")
                    _ble_log_line(
                        log_file,
                        f"[ble] READ {uuid} ({len(data)}): {_hex(bytes(data))} | {pretty} | {hint}",
                    )
                except Exception as exc:
                    _ble_log_line(log_file, f"[ble] READ {uuid} failed: {exc}")

            # SUMMARY: ориентир по интерпретации — как obsidian_test (USB MIS.med в µSv/h),
            # на BLE главный индикатор по полю ближе к fe641709, не к 701.
            u701 = "fe641701-00b0-4240-ba50-05ca45bf8aab"
            u709 = "fe641709-00b0-4240-ba50-05ca45bf8aab"
            u710 = "fe641710-00b0-4240-ba50-05ca45bf8aab"
            u705 = "fe641705-00b0-4240-ba50-05ca45bf8aab"
            u711 = "fe641711-00b0-4240-ba50-05ca45bf8aab"
            u712 = "fe641712-00b0-4240-ba50-05ca45bf8aab"
            ch701_f = _ble_f32le_or_none(values.get(u701, b""))
            rate709 = _ble_f32le_or_none(values.get(u709, b""))
            ch710_f = _ble_f32le_or_none(values.get(u710, b""))
            counter = _ble_u32le_or_none(values.get(u705, b""))
            status = _ble_u16le_or_none(values.get(u711, b""))
            mode = _ble_u16le_or_none(values.get(u712, b""))
            parts: List[str] = []
            if rate709 is not None:
                parts.append(
                    f"main_display_rate_guess(709)={rate709:.6f} µSv/h (heuristic; cf. obsidian_test MIS.med)"
                )
            if ch701_f is not None:
                parts.append(
                    f"701_f32={ch701_f:.6f} (aux; not equated to main display / µSv/h without vendor spec)"
                )
            if ch710_f is not None:
                parts.append(f"710_f32={ch710_f:.6f} (aux)")
            if counter is not None:
                parts.append(f"705_u32_counter={counter}")
            if status is not None:
                parts.append(f"711_u16={status}")
            if mode is not None:
                parts.append(f"712_u16_flags={mode}")
            if parts:
                _ble_log_line(log_file, "[ble] SUMMARY " + " | ".join(parts))
            if i + 1 < loops and interval > 0:
                await asyncio.sleep(interval)
        return 0

    if direct_connect and target.lower() != "auto" and _ble_is_corebluetooth_uuid(target):
        _ble_log_line(log_file, "[ble] direct connect by CoreBluetooth UUID for poll")
        try:
            async with BleakClient(target) as client:
                return await run_poll(client)
        except Exception as exc:
            _ble_log_line(log_file, f"[ble] direct connection error: {exc}")
            return 1

    attempts = max(1, reconnect_attempts)
    for attempt in range(1, attempts + 1):
        _ble_log_line(log_file, f"[ble] attempt {attempt}/{attempts}: scanning for {scan_seconds:.1f}s ...")
        discovered = await _ble_discover(scan_seconds)
        picked = _ble_pick_target(discovered, target)
        if not picked:
            _ble_log_line(log_file, f"[ble] target '{target}' not found")
            if attempt < attempts:
                continue
            return 1

        device, _adv, resolved_name = picked
        _ble_log_line(log_file, f"[ble] connect: {device.address} | {resolved_name}")
        try:
            async with BleakClient(device) as client:
                rc = await run_poll(client)
                if rc != 0 and attempt < attempts:
                    continue
                return rc
        except Exception as exc:
            _ble_log_line(log_file, f"[ble] connection error: {exc}")
            if attempt >= attempts:
                return 1
    return 1


def _ble_u32_tail_le_or_none(data: bytes) -> Optional[int]:
    if len(data) < 4:
        return None
    try:
        return int(struct.unpack("<I", data[-4:])[0])
    except Exception:
        return None


def _spectrum_stream_u16_le(carry: bytes, raw: bytes) -> tuple[list[int], bytes]:
    """Decode little-endian u16 bins from a BLE chunk with 1-byte carry across odd-sized packets.

    Packets alternate 61 / 59 bytes; 61 leaves one trailing byte that pairs with the next packet.
    Over 17*(61+59) bytes this yields 17*(30+30)=1020 counts; the 12-byte frame tail adds 4xu16.
    """
    combined = carry + raw
    n_pairs = len(combined) // 2
    vals = [int.from_bytes(combined[i * 2 : i * 2 + 2], "little") for i in range(n_pairs)]
    rest = combined[n_pairs * 2 :]
    return vals, rest


def _pad_spectrum_1024(values: List[int]) -> List[int]:
    if len(values) < 1024:
        return values + [0] * (1024 - len(values))
    if len(values) > 1024:
        return values[:1024]
    return list(values)


# Линейная калибровка из типичного экспорта Obsidian (EnergyCalibration, полином 0 + k1*ch + 0).
DEFAULT_PLOTLY_KEV_PER_CHANNEL = 2.2066667


class SpectrumLiveState:
    """Thread-safe snapshot for Dash/Plotly (updated from BLE notify callbacks)."""

    __slots__ = ("_lock", "bins", "frame_seq", "marker", "partial", "telemetry")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.bins: List[int] = []
        self.frame_seq = 0
        self.marker: Optional[int] = None
        self.partial = False
        self.telemetry: Optional[Tuple[float, float, float, float, float, float, int]] = None

    def set_partial(self, values: List[int]) -> None:
        with self._lock:
            # Без дополнения до 1024: иначе на графике «рисуются» фиктивные нули в хвосте до прихода 12-байтного пакета.
            self.bins = list(values)
            self.partial = True

    def set_complete(self, values: List[int], marker: Optional[int]) -> None:
        with self._lock:
            self.bins = _pad_spectrum_1024(values)
            self.frame_seq += 1
            self.marker = marker
            self.partial = False

    def set_telemetry(self, vals: Tuple[float, float, float, float, float, float, int]) -> None:
        with self._lock:
            self.telemetry = vals

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "bins": list(self.bins),
                "frame_seq": self.frame_seq,
                "marker": self.marker,
                "partial": self.partial,
                "telemetry": self.telemetry,
            }


def _start_plotly_dash_thread(
    state: SpectrumLiveState,
    host: str,
    port: int,
    interval_ms: int,
    open_browser: bool,
    *,
    x_axis: str = "kev",
    kev_per_channel: float = DEFAULT_PLOTLY_KEV_PER_CHANNEL,
    log_y: bool = False,
) -> None:
    try:
        import dash  # noqa: F401
    except ImportError:
        print("ERROR: live UI needs dash + plotly. Install: pip install dash plotly")
        raise

    def runner() -> None:
        import logging

        import plotly.graph_objects as go
        from dash import Dash, dcc, html
        from dash.dependencies import Input, Output

        logging.getLogger("werkzeug").setLevel(logging.ERROR)

        app = Dash(__name__, title="Radex spectrum live", suppress_callback_exceptions=True)
        app.layout = html.Div(
            style={"fontFamily": "system-ui, sans-serif", "padding": "12px"},
            children=[
                html.H3("Спектр (live)", style={"marginBottom": "8px"}),
                dcc.Graph(id="g-spec", style={"height": "500px"}),
                html.Pre(id="meta", style={"fontSize": "12px", "color": "#444", "whiteSpace": "pre-wrap"}),
                dcc.Interval(id="tick", interval=max(50, interval_ms), n_intervals=0),
            ],
        )

        @app.callback(
            [Output("g-spec", "figure"), Output("meta", "children")],
            Input("tick", "n_intervals"),
        )
        def _tick(_n: int):
            s = state.snapshot()
            nb = 1024
            use_kev = x_axis == "kev" and kev_per_channel > 0.0
            if use_kev:
                xs = [float(i) * kev_per_channel for i in range(nb)]
                x_title = f"Энергия (keV), E ≈ {kev_per_channel:.6g}·канал"
                x_max = float(nb - 1) * kev_per_channel
            else:
                xs = list(range(nb))
                x_title = "Канал (как в CSV/XML, 0…1023)"
                x_max = float(nb - 1)

            raw = list(s["bins"]) if s["bins"] else []
            if len(raw) > nb:
                raw = raw[:nb]
            n = len(raw)
            # Хвост без данных — None: линия обрывается, ось X не сжимается при partial / новом кадре.
            ys_plot: list[Optional[float]] = [
                float(raw[i]) if i < n else None for i in range(nb)
            ]

            st = "частичный кадр" if s["partial"] else "полный кадр"
            mk = s["marker"]
            mk_s = f" marker={mk}" if mk is not None else ""
            title = (
                "Спектр (live) — ожидание BLE…"
                if n == 0
                else f"Кадр #{s['frame_seq']} ({st}){mk_s}"
            )

            fig = go.Figure(
                data=[
                    go.Scatter(
                        x=xs,
                        y=ys_plot,
                        mode="lines",
                        line=dict(width=1, color="#2563eb"),
                        fill="tozeroy",
                        fillcolor="rgba(37,99,235,0.12)",
                        connectgaps=False,
                    )
                ]
            )
            fig.update_layout(
                title=title,
                xaxis_title=x_title,
                yaxis_title="Счёты за кадр (BLE, u16 + carry + хвост 4×канал)",
                margin=dict(l=50, r=20, t=50, b=40),
                template="plotly_white",
                height=480,
                # Стабильный «ключ» фигуры: меньше скачков при перерисовке.
                uirevision="radex-spectrum",
            )
            fig.update_xaxes(range=[0.0, x_max], autorange=False, fixedrange=True)
            if log_y:
                fig.update_layout(yaxis_type="log")
            meta_wait = n == 0
            lines = (
                ["нет данных (ждём уведомлений по спектру)"]
                if meta_wait
                else [
                    f"frame_seq={s['frame_seq']} partial={s['partial']} marker={s['marker']}  принято_каналов={n}/{nb}",
                    f"ось X: фиксирована 0…{x_max:.4g} ({'keV' if use_kev else 'канал'})"
                    + (f", {kev_per_channel:.6g} keV/канал" if use_kev else ""),
                ]
            )
            tel = s.get("telemetry")
            if tel:
                lines.append(
                    "telemetry (6xf32 + u16): "
                    + ", ".join(f"{x:.5g}" for x in tel[:6])
                    + f" u16={tel[6]}"
                )
            return fig, "\n".join(lines)

        app.run(
            debug=False,
            host=host,
            port=port,
            use_reloader=False,
            dev_tools_ui=False,
        )

    threading.Thread(target=runner, name="plotly-dash", daemon=True).start()
    url = f"http://{host}:{port}/"
    print(f"[plotly] веб-морда: {url}")
    if open_browser:

        def _open() -> None:
            time.sleep(0.8)
            import webbrowser

            webbrowser.open(url)

        threading.Thread(target=_open, name="plotly-browser", daemon=True).start()


async def ble_spectrum_auto(
    target: str,
    scan_seconds: float,
    reconnect_attempts: int,
    log_file: Optional[str],
    direct_connect: bool,
    cmd_char: str,
    ntf_char: str,
    refresh_count: int,
    refresh_interval: float,
    warmup_seconds: float,
    heartbeat_interval: float,
    response_timeout: float,
    save_dir: Optional[str],
    live_plotly: bool,
    plotly_host: str,
    plotly_port: int,
    plotly_interval_ms: int,
    plotly_open_browser: bool,
    plotly_x_axis: str,
    plotly_kev_per_channel: float,
    plotly_log_y: bool,
) -> int:
    try:
        from bleak import BleakClient
    except ImportError:
        print("ERROR: bleak is not installed. Install: pip install bleak")
        return 2

    if log_file:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"\n=== BLE spectrum-auto {datetime.now().isoformat()} ===\n")

    live_state: Optional[SpectrumLiveState] = None
    if live_plotly:
        try:
            live_state = SpectrumLiveState()
            _start_plotly_dash_thread(
                live_state,
                plotly_host,
                plotly_port,
                plotly_interval_ms,
                plotly_open_browser,
                x_axis=plotly_x_axis,
                kev_per_channel=plotly_kev_per_channel,
                log_y=plotly_log_y,
            )
        except ImportError:
            return 2
        except OSError as exc:
            print(f"[plotly] не удалось поднять сервер (порт занят?): {exc}")
            return 1
        time.sleep(0.35)

    cmd_payload = bytes.fromhex("20000200")
    heartbeat_payload = bytes.fromhex("88000000")

    async def run_session(client) -> int:
        if not client.is_connected:
            _ble_log_line(log_file, "[ble] failed to connect")
            return 1
        _ble_log_line(log_file, "[ble] connected; spectrum-auto start")

        pending_requests = []
        got_notifies = 0
        frame_index = 0
        frame_values: list[int] = []
        frame_packet_sizes: list[int] = []
        # Single-element list avoids nonlocal/+ scoping issues in notify callbacks
        frame_packet_count = [0]
        frame_carry = [b""]
        completed_frames = 0
        target_frames = max(1, refresh_count)

        if save_dir:
            os.makedirs(save_dir, exist_ok=True)

        def flush_frame(end_marker: Optional[int]) -> None:
            nonlocal frame_index, frame_values, frame_packet_sizes, completed_frames
            if not frame_values:
                frame_carry[0] = b""
                return

            # Device export XML reports 1024 channels. Keep this shape for downstream tools.
            if len(frame_values) < 1024:
                frame_values.extend([0] * (1024 - len(frame_values)))
            elif len(frame_values) > 1024:
                frame_values = frame_values[:1024]

            if live_state is not None:
                live_state.set_complete(list(frame_values), end_marker)

            frame_index += 1
            completed_frames += 1
            peak = max(frame_values) if frame_values else 0
            spikes = sum(1 for v in frame_values if v > 5000)
            _ble_log_line(
                log_file,
                f"[ble] FRAME#{frame_index} bins={len(frame_values)} peak={peak} "
                f"spikes_gt5000={spikes} packets={len(frame_packet_sizes)} lens={frame_packet_sizes} "
                + (f"marker={end_marker}" if end_marker is not None else "marker=?"),
            )
            if save_dir:
                out = os.path.join(save_dir, f"spectrum_frame_{frame_index:03d}.csv")
                with open(out, "w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(["bin", "value"])
                    for i, v in enumerate(frame_values):
                        w.writerow([i, v])
                _ble_log_line(log_file, f"[ble] FRAME#{frame_index} saved: {out}")
            frame_values = []
            frame_packet_sizes = []
            frame_packet_count[0] = 0
            frame_carry[0] = b""

        def on_notify(_char, data: bytearray):
            nonlocal got_notifies
            got_notifies += 1
            now = time.time()
            raw = bytes(data)
            tail = _ble_u32_tail_le_or_none(raw)
            latency = None
            if pending_requests:
                latency = now - pending_requests.pop(0)
            extra = ""
            if tail is not None:
                extra += f" | tail_u32le={tail} (0x{tail:08X})"
            if latency is not None:
                extra += f" | latency={latency:.3f}s"
            _ble_log_line(log_file, f"[ble] NTF {ntf_char} ({len(raw)}): {_hex(raw)}{extra}")

            # Spectrum stream framing observed in logs:
            # many packets of len 61/59 (u16 LE counts, byte carry across packets),
            # then len 12: 4xu16 (last bins) + u32 LE frame marker/sequence.
            if len(raw) in (59, 61):
                vals, frame_carry[0] = _spectrum_stream_u16_le(frame_carry[0], raw)
                frame_values.extend(vals)
                frame_packet_sizes.append(len(raw))
                frame_packet_count[0] += 1
                if live_state is not None:
                    live_state.set_partial(list(frame_values))
            elif len(raw) == 12:
                try:
                    last4 = list(struct.unpack("<4H", raw[:8]))
                    marker = int(struct.unpack("<I", raw[8:12])[0])
                except struct.error:
                    last4 = []
                    marker = _ble_u32_tail_le_or_none(raw)
                frame_values.extend(last4)
                frame_carry[0] = b""
                flush_frame(marker)
            elif live_state is not None and len(raw) == 26:
                try:
                    f0, f1, f2, f3, f4, f5, u16 = struct.unpack("<6fH", raw)
                    live_state.set_telemetry((f0, f1, f2, f3, f4, f5, u16))
                except struct.error:
                    pass

        await client.start_notify(ntf_char, on_notify)
        _ble_log_line(log_file, f"[ble] notify on {ntf_char}")

        try:
            if warmup_seconds > 0:
                _ble_log_line(log_file, f"[ble] warmup {warmup_seconds:.1f}s with heartbeat 88000000")
                t_end = time.time() + warmup_seconds
                last_hb = 0.0
                while time.time() < t_end:
                    now = time.time()
                    if now - last_hb >= heartbeat_interval:
                        await client.write_gatt_char(cmd_char, heartbeat_payload, response=True)
                        _ble_log_line(log_file, f"[ble] WR {cmd_char}: {_hex(heartbeat_payload)}")
                        last_hb = now
                    await asyncio.sleep(0.05)

            _ble_log_line(
                log_file,
                f"[ble] refresh cycle x{refresh_count}: write 20000200 each {refresh_interval:.2f}s",
            )
            for i in range(refresh_count):
                t0 = time.time()
                pending_requests.append(t0)
                await client.write_gatt_char(cmd_char, cmd_payload, response=True)
                _ble_log_line(log_file, f"[ble] WR#{i + 1} {cmd_char}: {_hex(cmd_payload)}")
                await asyncio.sleep(max(0.01, refresh_interval))

            _ble_log_line(log_file, f"[ble] waiting {response_timeout:.1f}s for trailing notifies")
            await asyncio.sleep(max(0.0, response_timeout))
            # In case the last frame didn't finish with a 12-byte marker.
            flush_frame(None)
            _ble_log_line(log_file, f"[ble] spectrum-auto done; notifies={got_notifies}")
            if save_dir:
                _ble_log_line(log_file, f"[ble] spectrum-auto saved_frames={completed_frames} dir={save_dir}")
            if completed_frames < target_frames:
                _ble_log_line(
                    log_file,
                    f"[ble] warning: expected ~{target_frames} frame(s), got {completed_frames}",
                )
            return 0
        finally:
            try:
                await client.stop_notify(ntf_char)
            except Exception:
                pass

    if direct_connect and target.lower() != "auto" and _ble_is_corebluetooth_uuid(target):
        _ble_log_line(log_file, "[ble] direct connect by CoreBluetooth UUID for spectrum-auto")
        try:
            async with BleakClient(target) as client:
                return await run_session(client)
        except Exception as exc:
            _ble_log_line(log_file, f"[ble] direct connection error: {exc}")
            return 1

    attempts = max(1, reconnect_attempts)
    for attempt in range(1, attempts + 1):
        _ble_log_line(log_file, f"[ble] attempt {attempt}/{attempts}: scanning for {scan_seconds:.1f}s ...")
        discovered = await _ble_discover(scan_seconds)
        picked = _ble_pick_target(discovered, target)
        if not picked:
            _ble_log_line(log_file, f"[ble] target '{target}' not found")
            if attempt < attempts:
                continue
            return 1

        device, _adv, resolved_name = picked
        _ble_log_line(log_file, f"[ble] connect: {device.address} | {resolved_name}")
        try:
            async with BleakClient(device) as client:
                rc = await run_session(client)
                if rc != 0 and attempt < attempts:
                    continue
                return rc
        except Exception as exc:
            _ble_log_line(log_file, f"[ble] connection error: {exc}")
            if attempt >= attempts:
                return 1
    return 1


async def ble_probe(
    target: str,
    notify_seconds: float,
    scan_seconds: float,
    reconnect_attempts: int,
    log_file: Optional[str],
    direct_connect: bool,
) -> int:
    try:
        from bleak import BleakClient
    except ImportError:
        print("ERROR: bleak is not installed. Install: pip install bleak")
        return 2

    if log_file:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"\n=== BLE session {datetime.now().isoformat()} ===\n")

    if direct_connect and target.lower() != "auto" and _ble_is_corebluetooth_uuid(target):
        _ble_log_line(
            log_file,
            "[ble] direct connect by CoreBluetooth UUID (no scan; same id as RadexDC log `connect ...`)",
        )
        try:
            async with BleakClient(target) as client:
                ok = await _ble_gatt_dump(client, log_file, notify_seconds)
                return 0 if ok else 1
        except Exception as exc:
            _ble_log_line(log_file, f"[ble] direct connection error: {exc}")
            return 1

    attempts = max(1, reconnect_attempts)
    for attempt in range(1, attempts + 1):
        _ble_log_line(log_file, f"[ble] attempt {attempt}/{attempts}: scanning for {scan_seconds:.1f}s ...")
        discovered = await _ble_discover(scan_seconds)
        picked = _ble_pick_target(discovered, target)
        if not picked:
            _ble_log_line(log_file, f"[ble] target '{target}' not found")
            if attempt < attempts:
                continue
            return 1

        device, _adv, resolved_name = picked
        _ble_log_line(log_file, f"[ble] connect: {device.address} | {resolved_name}")

        try:
            async with BleakClient(device) as client:
                ok = await _ble_gatt_dump(client, log_file, notify_seconds)
                if not ok and attempt < attempts:
                    continue
                return 0 if ok else 1
        except Exception as exc:
            _ble_log_line(log_file, f"[ble] connection error: {exc}")
            if attempt >= attempts:
                return 1
    return 1


def _ble_spectrum_auto_entry(args):
    save = args.save_dir
    if not args.live_plotly and save is None:
        save = "docs/spectrum_frames"
    return ble_spectrum_auto(
        target=args.target,
        scan_seconds=args.scan_seconds,
        reconnect_attempts=args.reconnect_attempts,
        log_file=args.log_file,
        direct_connect=args.direct,
        cmd_char=args.cmd_char,
        ntf_char=args.ntf_char,
        refresh_count=args.refresh_count,
        refresh_interval=args.refresh_interval,
        warmup_seconds=args.warmup_seconds,
        heartbeat_interval=args.heartbeat_interval,
        response_timeout=args.response_timeout,
        save_dir=save,
        live_plotly=args.live_plotly,
        plotly_host=args.plotly_host,
        plotly_port=args.plotly_port,
        plotly_interval_ms=args.plotly_interval_ms,
        plotly_open_browser=not args.plotly_no_browser,
        plotly_x_axis=args.plotly_x_axis,
        plotly_kev_per_channel=args.plotly_kev_per_channel,
        plotly_log_y=args.plotly_log_y,
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Radex Obsidian 2 BLE PoC (stable path)")
    sub = p.add_subparsers(dest="mode", required=True)

    ble = sub.add_parser("ble", help="Bluetooth Low Energy mode")
    ble_sub = ble.add_subparsers(dest="ble_cmd", required=True)

    ble_probe_p = ble_sub.add_parser("probe", help="Connect and dump GATT + read/notify")
    ble_probe_p.add_argument(
        "--target",
        default="auto",
        help="Target BLE address or name substring, default: auto (best Obsidian candidate)",
    )
    ble_probe_p.add_argument(
        "--notify-seconds", type=float, default=15.0, help="Notification capture duration"
    )
    ble_probe_p.add_argument("--scan-seconds", type=float, default=8.0, help="Pre-connect BLE scan duration")
    ble_probe_p.add_argument("--reconnect-attempts", type=int, default=1, help="Reconnect attempts")
    ble_probe_p.add_argument("--log-file", help="Optional log file path")
    ble_probe_p.add_argument(
        "--direct",
        action="store_true",
        help="macOS: connect by full CoreBluetooth UUID (from RadexDC `connect ...` log), skip scan",
    )
    ble_probe_p.set_defaults(
        func=lambda args: ble_probe(
            target=args.target,
            notify_seconds=args.notify_seconds,
            scan_seconds=args.scan_seconds,
            reconnect_attempts=args.reconnect_attempts,
            log_file=args.log_file,
            direct_connect=args.direct,
        )
    )

    ble_poll_p = ble_sub.add_parser(
        "poll",
        help="Poll fe641701–fe641713 measurement characteristics (service …8AAB)",
    )
    ble_poll_p.add_argument(
        "--target",
        default="auto",
        help="Target BLE address or name substring, default: auto (best Obsidian candidate)",
    )
    ble_poll_p.add_argument("--scan-seconds", type=float, default=8.0, help="Pre-connect BLE scan duration")
    ble_poll_p.add_argument("--reconnect-attempts", type=int, default=1, help="Reconnect attempts")
    ble_poll_p.add_argument("--log-file", help="Optional log file path")
    ble_poll_p.add_argument(
        "--direct",
        action="store_true",
        help="macOS: connect by full CoreBluetooth UUID (from RadexDC `connect ...` log), skip scan",
    )
    ble_poll_p.add_argument("--interval", type=float, default=1.0, help="Polling interval seconds")
    ble_poll_p.add_argument("--count", type=int, default=0, help="Number of polls, 0 means infinite")
    ble_poll_p.set_defaults(
        func=lambda args: ble_poll(
            target=args.target,
            scan_seconds=args.scan_seconds,
            reconnect_attempts=args.reconnect_attempts,
            log_file=args.log_file,
            direct_connect=args.direct,
            interval=args.interval,
            count=args.count,
        )
    )

    ble_spectrum_p = ble_sub.add_parser(
        "spectrum-auto",
        help="Replay spectrum refresh command pattern: notify + write 20000200",
    )
    ble_spectrum_p.add_argument(
        "--target",
        default="auto",
        help="Target BLE address or name substring, default: auto (best Obsidian candidate)",
    )
    ble_spectrum_p.add_argument("--scan-seconds", type=float, default=8.0, help="Pre-connect BLE scan duration")
    ble_spectrum_p.add_argument("--reconnect-attempts", type=int, default=1, help="Reconnect attempts")
    ble_spectrum_p.add_argument("--log-file", help="Optional log file path")
    ble_spectrum_p.add_argument(
        "--direct",
        action="store_true",
        help="macOS: connect by full CoreBluetooth UUID (from RadexDC `connect ...` log), skip scan",
    )
    ble_spectrum_p.add_argument(
        "--cmd-char",
        default="6e400002-b5a3-f393-e0a9-e50e24dcca9e",
        help="Write characteristic UUID (default: NUS RX)",
    )
    ble_spectrum_p.add_argument(
        "--ntf-char",
        default="6e400003-b5a3-f393-e0a9-e50e24dcca9e",
        help="Notify characteristic UUID (default: NUS TX)",
    )
    ble_spectrum_p.add_argument("--refresh-count", type=int, default=8, help="How many times send 20000200")
    ble_spectrum_p.add_argument("--refresh-interval", type=float, default=2.5, help="Delay between refresh writes")
    ble_spectrum_p.add_argument(
        "--warmup-seconds",
        type=float,
        default=5.0,
        help="Optional warmup phase: heartbeat 88000000 writes",
    )
    ble_spectrum_p.add_argument(
        "--heartbeat-interval",
        type=float,
        default=1.0,
        help="Heartbeat period during warmup (for 88000000)",
    )
    ble_spectrum_p.add_argument(
        "--response-timeout",
        type=float,
        default=6.0,
        help="Extra wait after last write for late notifications",
    )
    ble_spectrum_p.add_argument(
        "--save-dir",
        default=None,
        help="Save decoded frames as CSV. Default without --live-plotly: docs/spectrum_frames. "
        "With --live-plotly: no save unless you pass this path.",
    )
    ble_spectrum_p.add_argument(
        "--live-plotly",
        action="store_true",
        help="Поднять локальный Dash+Plotly в браузере (live график спектра + телеметрия)",
    )
    ble_spectrum_p.add_argument(
        "--plotly-host",
        default="127.0.0.1",
        help="Адрес HTTP-сервера для live UI",
    )
    ble_spectrum_p.add_argument(
        "--plotly-port",
        type=int,
        default=8050,
        help="Порт HTTP-сервера для live UI",
    )
    ble_spectrum_p.add_argument(
        "--plotly-interval-ms",
        type=int,
        default=200,
        help="Интервал обновления графика в браузере (мс)",
    )
    ble_spectrum_p.add_argument(
        "--plotly-no-browser",
        action="store_true",
        help="Не открывать вкладку браузера автоматически",
    )
    ble_spectrum_p.add_argument(
        "--plotly-x-axis",
        choices=["kev", "channel"],
        default="kev",
        help="Ось X live-графика: keV (как в XML, линейно) или номер канала",
    )
    ble_spectrum_p.add_argument(
        "--plotly-kev-per-channel",
        type=float,
        default=DEFAULT_PLOTLY_KEV_PER_CHANNEL,
        help="При --plotly-x-axis kev: коэффициент E(keV) ≈ k * канал (как Coefficient[1] в XML)",
    )
    ble_spectrum_p.add_argument(
        "--plotly-log-y",
        action="store_true",
        help="Логарифмическая ось Y (удобно для фона и слабых пиков)",
    )
    ble_spectrum_p.set_defaults(func=_ble_spectrum_auto_entry)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    result = args.func(args)
    if asyncio.iscoroutine(result):
        try:
            return asyncio.run(result)
        except KeyboardInterrupt:
            print("[main] interrupted by user")
            return 130
    return int(result)


if __name__ == "__main__":
    sys.exit(main())
