from __future__ import annotations

from argparse import ArgumentParser
import base64
import csv
from datetime import datetime, timezone
import hashlib
from html import escape
import io
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, mkdtemp
from typing import NamedTuple

import numpy as np
from pandas import to_datetime
from PIL import Image
from pingverter import gar


ROOT = Path(__file__).resolve().parent
WINDOW_SECONDS = 30
GARMIN_EPOCH_MS = int(datetime(1989, 12, 31, tzinfo=timezone.utc).timestamp()) * 1000


class SonarViewDecoder(gar):
    """Keep PINGVerter's RSD reader but only convert fields the view needs."""

    def _doUnitConversion(self, df):
        # The stock conversion requires GPS and uses it to interpolate position,
        # speed and course. A sonar image, its ranges and ping times need none of
        # these derived fields. Leave the two raw GPS columns untouched.
        for field in ("bottom_depth", "drawn_bottom_depth", "first_sample_depth", "last_sample_depth"):
            if field in df:
                depth = df[field]
                df[field] = depth.where((depth >= 0) & (depth < 0xFFFFFF00)) / 1000

        elapsed_ms = df["recording_time_ms"]
        start = self.file_header.get("date_time_of_recording")
        if start:
            utc = to_datetime(GARMIN_EPOCH_MS + start * 1000 + elapsed_ms, unit="ms", utc=True)
            df["date"] = utc.dt.date
            df["time"] = utc.dt.time
        df["recording_time_ms"] = elapsed_ms / 1000
        return df

    def _calcSpeedTrkDist(self, df, jump_thresh=1.0):
        # The optional speed and track columns are not used in the offline view.
        return df


class Ping(NamedTuple):
    time: float
    offset: int
    count: int
    low: float
    high: float
    latitude: float | None
    longitude: float | None
    depth: float | None
    sequence: int
    utc_ms: int | None


def finite_number(text):
    if not text:
        return None
    number = float(text)
    return number if np.isfinite(number) else None


def recorded_utc_ms(row):
    date, time = row.get("date"), row.get("time")
    if not date or not time:
        return None
    try:
        stamp = datetime.fromisoformat(f"{date}T{time}").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return round(stamp.timestamp() * 1000)


def recorded_position(row):
    # PINGVerter's lat/lon columns may contain filtered and interpolated values.
    # Use the original signed Garmin semicircle fields for the individual ping.
    latitude = finite_number(row.get("scposn_lat"))
    longitude = finite_number(row.get("scposn_lon"))
    if (latitude is None or longitude is None
            or not latitude.is_integer() or not longitude.is_integer()
            or abs(latitude) > 2**30 or not -2**31 <= longitude < 2**31
            or (latitude == 0 and longitude == 0)):
        return None, None
    scale = 180 / 2**31
    return latitude * scale, longitude * scale


def read_pings(folder, source_size):
    with (folder / "manifest.json").open() as stream:
        manifest = json.load(stream)
    channel_names = {
        ("SideVu", "Port"): "port",
        ("SideVu", "Starboard"): "starboard",
        ("Down Imaging", None): "clear",
        ("Traditional CHIRP", None): "chirp",
    }
    names = {
        c["channelId"]: channel_names.get((c["mode"], c["orientation"]))
        for c in manifest["channels"]
    }
    rows = {name: {} for name in names.values() if name is not None}
    truncated_record = False
    with (folder / "pings.csv").open() as stream:
        telemetry = {}
        for row in csv.DictReader(stream):
            # PINGVerter may read a record header whose sample body ends past EOF.
            bounds = [finite_number(row.get(key)) for key in ("index", "ping_header_len", "data_size")]
            if None not in bounds and sum(bounds) > source_size:
                truncated_record = True
            lat, lon = recorded_position(row)
            telemetry[int(row["channel_id"]), int(row["sequence_cnt"])] = (
                finite_number(row["time_s"]), lat, lon, finite_number(row.get("inst_dep_m")),
                recorded_utc_ms(row),
            )
    with (folder / "frames.jsonl").open() as stream:
        for line in stream:
            frame = json.loads(line)
            sequence = frame["sequenceCount"]
            for channel in frame["channels"]:
                cid = channel["channelId"]
                name = names.get(cid)
                if name is None:
                    continue
                count = channel["sampleCount"]
                lo, hi = channel["minRangeMeters"], channel["maxRangeMeters"]
                stamp, lat, lon, depth, utc_ms = telemetry.get((cid, sequence), (None,) * 5)
                if count and lo is not None and hi is not None and hi > lo and stamp is not None:
                    rows[name][sequence] = Ping(stamp, channel["sampleOffset"], count, lo, hi, lat, lon, depth,
                                                sequence, utc_ms)
    return {name: group for name, group in rows.items() if group}, truncated_record


def project(pings, raw, axis):
    values = np.full((len(pings), len(axis)), np.nan, dtype=np.float32)
    for row, ping in enumerate(pings):
        if ping is None:
            continue
        samples = raw[ping.offset // 2:ping.offset // 2 + ping.count]
        mask = (axis >= ping.low) & (axis < ping.high)
        indexes = (axis[mask] - ping.low) * ping.count / (ping.high - ping.low) - 0.5
        values[row, mask] = np.log1p(np.interp(indexes, np.arange(ping.count), samples))
    return values


def contrast_limits(values, axis):
    valid = values[np.isfinite(values) & (values > 0)]
    lo, hi = np.percentile(valid, [8, 99.7]) if valid.size else (0.0, 1.0)
    centers = np.arange(int(np.ceil(axis[-1]))) + 0.5
    estimates = []
    for center in centers:
        slab = values[:, (axis >= center - 0.5) & (axis < center + 0.5)]
        valid = slab[np.isfinite(slab) & (slab > 0)]
        estimates.append(np.percentile(valid, [12, 99.5]) if len(valid) >= 500 else (lo, hi))
    local_low, local_high = np.asarray(estimates).T
    return (lo, hi, np.interp(axis, centers, np.clip(local_low, lo - 0.8, lo + 0.9)),
            np.interp(axis, centers, np.clip(local_high, hi - 1.6, hi + 0.8)))


def encode(values, limits):
    low, high, local_low, local_high = limits

    def scale(lo, hi):
        norm = (values - lo) / np.maximum(hi - lo, 0.2)
        return (np.clip(np.nan_to_num(norm), 0, 1) * 255).astype(np.uint8)

    return np.stack((scale(low, high), scale(local_low, local_high),
                     np.isfinite(values).astype(np.uint8) * 255), axis=-1)


def ping_metadata(ping, origin):
    if ping is None:
        return None
    return [ping.latitude, ping.longitude, round(ping.time - origin, 3), ping.sequence,
            ping.low, ping.high, ping.depth, ping.utc_ms]


def write_view(stream, mode, groups, sequence_times, axis, raw, origin):
    sampling_step = max(1, len(sequence_times) // 4000)
    samples = [project(group[::sampling_step], raw, axis) for group in groups]
    limits = contrast_limits(np.concatenate(samples), axis)
    windows = (np.asarray(sequence_times) / WINDOW_SECONDS).astype(int)
    tile_count = 0
    for number in np.unique(windows):
        selected = np.flatnonzero(windows == number)
        strips = [encode(project([group[i] for i in selected], raw, axis), limits) for group in groups]
        if mode == "side":
            port, starboard = strips
            center = np.full((len(port), 2, 3), (185, 185, 255), dtype=np.uint8)
            image = np.concatenate((port[::-1, ::-1], center, starboard[::-1]), axis=1)
        else:
            image = strips[0].transpose(1, 0, 2)
        with io.BytesIO() as png:
            Image.fromarray(image).save(png, format="PNG", compress_level=3)
            payload = base64.b64encode(png.getvalue()).decode("ascii")
        stream.write(f'<script type="application/octet-stream" id="{mode}-{number:02d}">data:image/png;base64,{payload}</script>\n')
        display_order = selected[::-1] if mode == "side" else selected
        metadata = [[ping_metadata(group[i], origin) for i in display_order] for group in groups]
        stream.write(f'<script type="application/json" id="gps-{mode}-{number:02d}">'
                     f'{json.dumps(metadata, separators=(",", ":"), allow_nan=False)}</script>\n')
        tile_count += 1
    print(f"{mode}: {len(sequence_times)} Ping-Zeilen, {tile_count} Abschnitte")


def make_view(source, temp, destination):
    rows, truncated_record = read_pings(temp, source.stat().st_size)
    if not rows:
        raise ValueError("Keine unterstützten SideVü-, ClearVü- oder traditionellen CHIRP-Pings gefunden.")
    raw = np.memmap(temp / "samples.u16le", dtype="<u2", mode="r")
    origin = min(row.time for group in rows.values() for row in group.values())
    duration = max(row.time for group in rows.values() for row in group.values()) - origin
    first_utc = min((row.utc_ms for group in rows.values() for row in group.values()
                     if row.utc_ms is not None), default=None)
    port, starboard = rows.get("port", {}), rows.get("starboard", {})
    side_sequences = sorted(set(port) | set(starboard))
    depth_groups = {name: rows[name] for name in ("clear", "chirp") if name in rows}
    side_max = max((row.high for group in (port, starboard) for row in group.values()), default=22)
    depth_max = int(np.ceil(max((row.high for group in depth_groups.values() for row in group.values()), default=23)))
    modes = (["side"] if side_sequences else []) + list(depth_groups)
    gps_coverage = {}
    for mode in modes:
        groups = (port, starboard) if mode == "side" else (depth_groups[mode],)
        total = sum(len(group) for group in groups)
        located = sum(ping.latitude is not None and ping.longitude is not None
                      for group in groups for ping in group.values())
        gps_coverage[mode] = [located, total]
    minimum_depth, maximum_depth = float("inf"), float("-inf")
    for group in rows.values():
        for ping in group.values():
            if ping.latitude is not None and ping.longitude is not None and ping.depth is not None and ping.depth > 0:
                minimum_depth = min(minimum_depth, ping.depth)
                maximum_depth = max(maximum_depth, ping.depth)
    gps_depth_range = [minimum_depth, maximum_depth] if minimum_depth <= maximum_depth else None
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    config = {"modes": modes, "duration": round(duration, 3) + 0.001, "sideMax": side_max,
              "depthMax": depth_max, "recordingId": digest.hexdigest(), "truncatedRecord": truncated_record,
              "firstUtcMs": first_utc, "gpsCoverage": gps_coverage, "gpsDepthRange": gps_depth_range}
    if truncated_record:
        print("Teilansicht: Mindestens ein Sonardatensatz endet außerhalb der RSD.")
    template = (ROOT / "Ansicht.html").read_text().replace("Garmin-RSD", escape(source.stem))
    before, after = template.split("<!-- EMBEDDED_TILES -->")
    with destination.open("w", encoding="utf-8") as viewer:
        viewer.write(before)
        if side_sequences:
            groups = [[side.get(key) for key in side_sequences] for side in (port, starboard)]
            times = [float(np.mean([ping.time for ping in pair if ping is not None])) - origin
                     for pair in zip(*groups)]
            width = min(900, max(1, int(np.ceil(side_max * 22))))
            axis = (np.arange(width) + 0.5) * side_max / width
            write_view(viewer, "side", groups, times, axis, raw, origin)
        for mode, group in depth_groups.items():
            ordered = list(group.values())
            times = [row.time - origin for row in ordered]
            height = min(1000, depth_max * 22)
            axis = (np.arange(height) + 0.5) * depth_max / height
            write_view(viewer, mode, [ordered], times, axis, raw, origin)
        viewer.write(after.replace("/* VIEW_CONFIG */ null", json.dumps(config)))


def main():
    parser = ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    source = args.source.expanduser().resolve()
    if not source.is_file() or source.suffix.lower() != ".rsd":
        parser.error("Bitte eine .RSD-Datei auswählen.")
    output = ROOT / "Exporte"
    output.mkdir(exist_ok=True)
    print(f"Lese {source.name}. Größere Aufnahmen können einige Minuten dauern.")
    with TemporaryDirectory(prefix="Garmin-RSD-") as workdir:
        temp = Path(workdir)
        try:
            SonarViewDecoder(str(source), nchunk=500, exportUnknown=True).write_sonar_data_player_project(
                str(temp), include_pngs=False)
        except (IndexError, KeyError, ValueError, EOFError) as error:
            parser.exit(1, f"Die Sonaraufnahme konnte nicht gelesen werden. "
                        f"Prüfe, ob die RSD vollständig von der Speicherkarte kopiert wurde. "
                        f"Decoder: {type(error).__name__}.\n")
        partial = temp / "Sonar.html"
        try:
            make_view(source, temp, partial)
        except ValueError as error:
            parser.exit(1, f"Sonaransicht konnte nicht erzeugt werden. {error}\n")
        # Copy to a unique destination on the same volume as the export before publishing it.
        folder = Path(mkdtemp(prefix=f"{source.stem[:80]}-", dir=output))
        final = folder / "Garmin-Sonar-Offline.html"
        import shutil
        shutil.move(partial, final)
    print(f"Fertig. {final}")
    if not args.no_open:
        result = subprocess.run(["/usr/bin/open", "-a", "Safari", str(final)], check=False)
        if result.returncode:
            print("Öffne die fertige HTML-Datei aus dem Finder in Safari oder Chrome.")


if __name__ == "__main__":
    main()
