#!/usr/bin/env python3
import argparse
import csv
import glob
import os
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple


def _channel_to_kev(channel: int, coeffs: List[float]) -> float:
    """Energy from channel using polynomial coefficients a0 + a1*ch + a2*ch^2 + ..."""
    x = float(channel)
    return sum(c * (x**i) for i, c in enumerate(coeffs))


def load_spectrum_xml(path: str) -> Tuple[List[int], List[float], str, str, float]:
    """Parse Obsidian-style ResultDataFile spectrum export.

    Returns (counts per channel, energy coeffs low-to-high order, device name, time range label, live_time_s).
    """
    root = ET.parse(path).getroot()
    name_el = root.find(".//DeviceConfigReference/Name")
    device = (name_el.text or "").strip() if name_el is not None else ""
    start_el = root.find(".//StartTime")
    end_el = root.find(".//EndTime")
    time_lbl = ""
    if start_el is not None and end_el is not None and start_el.text and end_el.text:
        time_lbl = f"{start_el.text.strip()} … {end_el.text.strip()}"

    mt_el = root.find(".//EnergySpectrum/MeasurementTime")
    live_s = float(mt_el.text.strip()) if mt_el is not None and mt_el.text else 0.0

    order_el = root.find(".//EnergyCalibration/PolynomialOrder")
    order = int(order_el.text.strip()) if order_el is not None and order_el.text else 1
    coeff_els = root.findall(".//EnergyCalibration/Coefficients/Coefficient")
    coeffs: List[float] = []
    for c in coeff_els:
        if c.text is not None:
            coeffs.append(float(c.text.strip()))
    while len(coeffs) <= order:
        coeffs.append(0.0)
    coeffs = coeffs[: order + 1]

    points: List[int] = []
    for dp in root.findall(".//EnergySpectrum/Spectrum/DataPoint"):
        if dp.text is not None:
            points.append(int(dp.text.strip()))
    return points, coeffs, device, time_lbl, live_s


def _read_frame_csv(path: str) -> Tuple[List[int], List[int]]:
    bins: List[int] = []
    vals: List[int] = []
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                b = int(row["bin"])
                v = int(row["value"])
            except Exception:
                continue
            bins.append(b)
            vals.append(v)
    return bins, vals


def _robust_cap(values: List[int], percentile: float) -> float:
    if not values:
        return 1.0
    k = max(0, min(len(values) - 1, int((percentile / 100.0) * (len(values) - 1))))
    arr = sorted(values)
    return max(1.0, float(arr[k]))


def _plot_xml_spectrum(
    xml_path: str, out_png: str, y_mode: str, cap_pct: float, x_axis: str
) -> None:
    import matplotlib.pyplot as plt

    vals, coeffs, device, time_lbl, live_s = load_spectrum_xml(xml_path)
    if not vals:
        return
    n = len(vals)
    channels = list(range(n))
    if x_axis == "kev":
        xs = [_channel_to_kev(c, coeffs) for c in channels]
        xlab = "Энергия (keV), полином из XML"
    else:
        xs = channels
        xlab = "Канал (как в экспорте приложения)"
    capped = _robust_cap(vals, cap_pct)
    y = [min(v, capped) for v in vals]

    plt.figure(figsize=(14, 5))
    plt.plot(xs, y, linewidth=0.8, color="#0f766e")
    if y_mode == "log":
        plt.yscale("log")
    title = f"Спектр из XML ({os.path.basename(xml_path)})"
    if device:
        title += f" — {device}"
    plt.title(title)
    plt.xlabel(xlab)
    plt.ylabel("Счёты (накопленные за измерение)")
    if time_lbl:
        plt.figtext(0.99, 0.01, time_lbl, ha="right", fontsize=8, color="#555")
    if live_s > 0:
        plt.figtext(0.01, 0.01, f"MeasurementTime ≈ {live_s:.0f} s", ha="left", fontsize=8, color="#555")
    plt.grid(alpha=0.25)
    plt.tight_layout()
    plt.savefig(out_png, dpi=140, bbox_inches="tight")
    plt.close()


def _plot_single(path: str, out_png: str, y_mode: str, cap_pct: float) -> None:
    import matplotlib.pyplot as plt

    bins, vals = _read_frame_csv(path)
    if not bins:
        return
    capped = _robust_cap(vals, cap_pct)
    y = [min(v, capped) for v in vals]

    plt.figure(figsize=(14, 5))
    plt.plot(bins, y, linewidth=1.0)
    if y_mode == "log":
        plt.yscale("log")
    plt.title(f"Spectrum frame: {os.path.basename(path)}")
    plt.xlabel("Канал (0…1023, как в BLE-кадре)")
    plt.ylabel("Счёты за кадр")
    plt.grid(alpha=0.25)
    plt.tight_layout()
    plt.savefig(out_png, dpi=140)
    plt.close()


def _plot_overlay(frame_paths: List[str], out_png: str, y_mode: str, cap_pct: float) -> None:
    import matplotlib.pyplot as plt

    plt.figure(figsize=(15, 6))
    for p in frame_paths:
        bins, vals = _read_frame_csv(p)
        if not bins:
            continue
        capped = _robust_cap(vals, cap_pct)
        y = [min(v, capped) for v in vals]
        label = os.path.splitext(os.path.basename(p))[0]
        plt.plot(bins, y, linewidth=0.9, alpha=0.7, label=label)
    if y_mode == "log":
        plt.yscale("log")
    plt.title("Spectrum overlay (all frames)")
    plt.xlabel("Канал")
    plt.ylabel("Счёты")
    plt.grid(alpha=0.25)
    if len(frame_paths) <= 12:
        plt.legend(fontsize=8, ncol=2)
    plt.tight_layout()
    plt.savefig(out_png, dpi=140)
    plt.close()


def _plot_heatmap(frame_paths: List[str], out_png: str, cap_pct: float) -> None:
    import matplotlib.pyplot as plt

    matrix: List[List[float]] = []
    max_len = 0
    for p in frame_paths:
        _bins, vals = _read_frame_csv(p)
        max_len = max(max_len, len(vals))
        matrix.append([float(v) for v in vals])
    if not matrix:
        return

    for i, row in enumerate(matrix):
        if len(row) < max_len:
            row.extend([0.0] * (max_len - len(row)))
        cap = _robust_cap([int(x) for x in row], cap_pct)
        matrix[i] = [min(x, cap) for x in row]

    plt.figure(figsize=(14, 6))
    plt.imshow(matrix, aspect="auto", interpolation="nearest")
    plt.title("Spectrum heatmap (frame x bin)")
    plt.xlabel("Канал")
    plt.ylabel("Индекс кадра")
    plt.colorbar(label="Value (capped)")
    plt.tight_layout()
    plt.savefig(out_png, dpi=140)
    plt.close()


def main() -> int:
    p = argparse.ArgumentParser(description="Визуализация спектра: CSV кадры с BLE или экспорт XML приложения")
    p.add_argument(
        "--xml",
        metavar="PATH",
        help="Файл ResultDataFile с EnergySpectrum (экспорт приложения), вместо CSV",
    )
    p.add_argument(
        "--x-axis",
        choices=["channel", "kev"],
        default="kev",
        help="Для --xml: ось X по каналам или по энергии из EnergyCalibration (по умолчанию kev)",
    )
    p.add_argument(
        "--input-glob",
        default="docs/spectrum_frames/spectrum_frame_*.csv",
        help="Glob for frame CSV files",
    )
    p.add_argument(
        "--output-dir",
        default="docs/spectrum_plots",
        help="Where to save PNG plots",
    )
    p.add_argument(
        "--y-mode",
        choices=["linear", "log"],
        default="linear",
        help="Y axis mode for line charts",
    )
    p.add_argument(
        "--cap-percentile",
        type=float,
        default=99.5,
        help="Clip y-values to percentile to suppress spikes",
    )
    args = p.parse_args()
    try:
        import matplotlib  # noqa: F401
    except Exception:
        print("matplotlib is required. Install with: pip install matplotlib")
        return 2

    os.makedirs(args.output_dir, exist_ok=True)

    if args.xml:
        if not os.path.isfile(args.xml):
            print(f"XML not found: {args.xml}")
            return 1
        out = os.path.join(args.output_dir, "spectrum_from_xml.png")
        _plot_xml_spectrum(args.xml, out, args.y_mode, args.cap_percentile, args.x_axis)
        print(f"saved: {out}")
        return 0

    frame_paths = sorted(glob.glob(args.input_glob))
    if not frame_paths:
        print(f"No input frames matched: {args.input_glob}")
        return 1

    for fp in frame_paths:
        stem = os.path.splitext(os.path.basename(fp))[0]
        out = os.path.join(args.output_dir, f"{stem}.png")
        _plot_single(fp, out, args.y_mode, args.cap_percentile)
        print(f"saved: {out}")

    overlay = os.path.join(args.output_dir, "overlay_all_frames.png")
    _plot_overlay(frame_paths, overlay, args.y_mode, args.cap_percentile)
    print(f"saved: {overlay}")

    heatmap = os.path.join(args.output_dir, "heatmap_frames_vs_bins.png")
    _plot_heatmap(frame_paths, heatmap, args.cap_percentile)
    print(f"saved: {heatmap}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

