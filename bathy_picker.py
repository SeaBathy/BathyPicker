#!/usr/bin/env python3
"""
bathy_picker.py - pick an area of Australia on a map and get ONE GeoTIFF of its seafloor depth.

What it does
    Opens a small map page. You drag a box over any Australian waters, choose which depth layers
    and where to save, press "Check size", then "Build GeoTIFF". The script streams just that area
    out of the IMAS multi-resolution bathymetry composite (the 8 depth-zone files: shallow,
    mesophotic, rariphotic, upper slope, mid slope, lower slope, abyss, hadal), merges the zones
    into a single Cloud-Optimized GeoTIFF and saves it in the folder you picked.

Data source (plain file listing):
    https://data.imas.utas.edu.au/attachments/69e9ac91-babe-47ed-8c37-0ef08f29338a/bathymetry/
    If IMAS's server refuses or fails (it closed from 25 Nov 2026), the same area is put together
    from Geoscience Australia's AusSeabed instead (catalogue/ausseabed.json): the national 250 m
    model underneath, the 30 m regional models and compilations, and the AusSeabed surveys on top.

What you need
    * Python 3.8 or newer, and an internet connection. Nothing to pip install.
    * GDAL (the gdalinfo and gdalwarp programs). If it isn't installed the page offers to download
      a private copy for you on first run (a few hundred MB, once, no admin rights, nothing else on
      the computer is touched). It comes from the micromamba installer (micro.mamba.pm) and the
      conda-forge package "libgdal-core". Or install GDAL yourself:
        Ubuntu/Debian: sudo apt install gdal-bin      macOS: brew install gdal
        Windows: install QGIS or OSGeo4W               conda: conda install -c conda-forge gdal

Usage
    python3 bathy_picker.py                      # open the map at http://127.0.0.1:8765
    python3 bathy_picker.py --setup              # just download GDAL, then exit
    python3 bathy_picker.py --check              # test GDAL and the IMAS server, then exit
    python3 bathy_picker.py --host 0.0.0.0       # reach it from your phone (prints a URL with a key)
    python3 bathy_picker.py --bbox 148.70 -20.40 149.10 -20.10 --yes     # no map, straight to a file

Not for navigation. Cite the data as:
    Flukes, E. (2026). Multi-resolution bathymetry composite surface for Australian waters (EEZ)
    [Data set]. Institute for Marine and Antarctic Studies. https://doi.org/10.25959/Y9VF-V723
"""
from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import platform
import re
import secrets
import shutil
import ssl
import string
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

APP_VERSION = "1.2.8"
BASE_URL = "https://data.imas.utas.edu.au/attachments/69e9ac91-babe-47ed-8c37-0ef08f29338a/bathymetry/"
DOI_URL = "https://doi.org/10.25959/Y9VF-V723"
CITATION = (
    "Flukes, E. (2026). Multi-resolution bathymetry composite surface for Australian waters (EEZ) "
    "[Data set]. Institute for Marine and Antarctic Studies. " + DOI_URL
)
# Original surveys finer than the composite (built by tools/build_catalogue.py). The newest list is
# read from the repo; a copy is cached in the GDAL home and one ships next to this script.
CATALOGUE_URL = "https://raw.githubusercontent.com/SeaBathy/BathyPicker/main/catalogue/surveys.json"
SURVEY_HOSTS = ("https://ausseabed-public-bathymetry.s3.ap-southeast-2.amazonaws.com/",)
REPORT_URL = "https://github.com/SeaBathy/BathyPicker/issues/new"
# When IMAS's server refuses or fails: the same depths from Geoscience Australia's AusSeabed (the
# sources IMAS built its composite from). The list ships next to this script; the newest is in the repo.
AUSSEABED_LIST_URL = "https://raw.githubusercontent.com/SeaBathy/BathyPicker/main/catalogue/ausseabed.json"
AUSSEABED_WCS = "https://warehouse.ausseabed.gov.au/geoserver/ows"
AUS_PING_URL = (AUSSEABED_WCS + "?service=WCS&version=2.0.1&request=DescribeCoverage"
                "&coverageId=ausseabed__AusBathyTopo__Australia__Bathymetry__250m_2026_OV")  # a few KB
AUS_RES_M = 10.0          # built at IMAS's shelf detail; finer surveys are thinned to it
AUS_MAX_SURVEYS = 30      # at most this many surveys in one box: the finest and newest
AUS_CHUNK = 2048          # biggest piece (pixels a side) asked of AusSeabed's map server at once
IMAS_DOWN_FOR = 600       # seconds to go straight to AusSeabed once IMAS has refused
CREDIT_MODEL = "Depths: Geoscience Australia, AusBathyTopo depth models and compilations (CC BY 4.0)"
CREDIT_SURVEY = "Depths: AusSeabed surveys, Geoscience Australia and partners (CC BY 4.0)"
# Blending survey edges into IMAS: band width in metres (wider where the survey and IMAS differ more).
BLEND_MIN_M, BLEND_MAX_M = 200.0, 500.0
BLEND_NODATA = -99999.0  # marks empty pixels in the temporary blend files
# Official "latest micromamba" address from the mamba docs; {plat} is e.g. linux-64, osx-arm64, win-64.
MAMBA_API = "https://micro.mamba.pm/api/micromamba/{plat}/latest"

# Only the first three depth ranges are stated in the dataset record; the rest are named, not guessed.
ZONES = [
    {"key": "shallow", "file": "01_shallow_bathy.tif", "label": "Shallow (0-30 m)"},
    {"key": "mesophotic", "file": "02_mesophotic_bathy.tif", "label": "Mesophotic (30-70 m)"},
    {"key": "rariphotic", "file": "03_rariphotic_bathy.tif", "label": "Rariphotic (70-200 m)"},
    {"key": "upperslope", "file": "04_upperslope_bathy.tif", "label": "Upper slope"},
    {"key": "midslope", "file": "05_midslope_bathy.tif", "label": "Mid slope"},
    {"key": "lowerslope", "file": "06_lowerslope_bathy.tif", "label": "Lower slope"},
    {"key": "abyss", "file": "07_abyss_bathy.tif", "label": "Abyss"},
    {"key": "hadal", "file": "08_hadal_bathy.tif", "label": "Hadal"},
]
for _i, _z in enumerate(ZONES):
    _z["idx"] = _i

CRS_CODES = {"wgs84": "EPSG:4326", "albers": "EPSG:9473"}
CRS_LABELS = {"wgs84": "WGS84 lat/long", "albers": "GDA2020 Australian Albers (metres)"}
RESAMPLING = ("auto", "near", "average", "bilinear", "cubic")
M_PER_DEG = 111_320.0
GB = 1024 ** 3
DEFAULT_MAX_GB = 8.0
SETUP_FREE_BYTES = int(1.5 * GB)
RES_LADDER = [0.5, 1, 2, 5, 10, 15, 20, 25, 30, 50, 100, 200, 250, 500, 1000, 2000, 5000]
LOOPBACK = {"127.0.0.1", "localhost", "[::1]", "::1"}
FILE_NAME_RE = re.compile(r"^((IMAS|AusSeabed)-bathymetry_[A-Za-z0-9._-]+|Satellite_[A-Za-z0-9._-]+|[A-Za-z0-9._ ()-]+_(satellite|land))\.tif$")
BAD_FOLDER_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


# --------------------------------------------------------------------------- helpers

class NotReady(Exception):
    """GDAL isn't installed yet."""


def fmt_bytes(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def nearest_existing(p) -> Path:
    p = Path(os.path.abspath(p))
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


def is_inside(child, parent) -> bool:
    c, q = os.path.realpath(child), os.path.realpath(parent)
    try:
        return os.path.commonpath([c, q]) == q
    except ValueError:  # different drives on Windows
        return False


def default_home() -> Path:
    """Where the private GDAL copy lives."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "bathy_picker"


def box_metres(bbox):
    w, s, e, n = bbox
    mid = math.radians((s + n) / 2)
    return (e - w) * M_PER_DEG * math.cos(mid), (n - s) * M_PER_DEG


def output_pixels(bbox, res_m: float, crs: str):
    """Approximate output raster size for a box at a given resolution."""
    w, s, e, n = bbox
    if crs == "wgs84":
        res_deg = res_m / M_PER_DEG
        return max(1, math.ceil((e - w) / res_deg)), max(1, math.ceil((n - s) / res_deg))
    wm, hm = box_metres(bbox)
    return max(1, math.ceil(wm / res_m)), max(1, math.ceil(hm / res_m))


def boxes_intersect(a, b) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def choose_resolution(bbox, finest_m: float, crs: str, mode: str, cap_bytes: float):
    """Return (resolution in metres, short explanation)."""
    finest = max(round(finest_m, 3), 0.5)
    if mode == "finest":
        return finest, "Finest detail in the layers you picked."
    if mode != "auto":
        return float(mode), "As you asked."
    ladder = [finest] + [r for r in RES_LADDER if r > finest * 1.01]
    for r in ladder:
        nx, ny = output_pixels(bbox, r, crs)
        if nx * ny * 4 <= cap_bytes:
            return r, ("Full detail." if r == finest else "Finest detail that fits under the size limit.")
    return ladder[-1], "Even the coarsest option is over the size limit."


def make_filename(bbox, res_m: float, crs: str, n_surveys: int = 0, source: str = "IMAS") -> str:
    w, s, e, n = bbox

    def lat(v):
        return f"{abs(v):.2f}{'N' if v >= 0 else 'S'}"

    def lon(v):
        return f"{abs(v):.2f}{'E' if v >= 0 else 'W'}"

    res = f"{res_m:g}".replace(".", "p")
    suffix = "" if crs == "wgs84" else "_albers"
    if n_surveys:
        suffix += f"_plus{n_surveys}survey{'s' if n_surveys > 1 else ''}"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return f"{source}-bathymetry_{lat(s)}-{lat(n)}_{lon(w)}-{lon(e)}_{res}m{suffix}_{stamp}.tif"


def gdal_env() -> dict:
    env = dict(os.environ)
    env.update({
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff",
        "GDAL_HTTP_MAX_RETRY": "6",
        "GDAL_HTTP_RETRY_DELAY": "3",
        "GDAL_HTTP_TIMEOUT": "120",
        "GDAL_HTTP_CONNECTTIMEOUT": "30",
        "VSI_CACHE": "TRUE",
        "VSI_CACHE_SIZE": str(256 * 1024 * 1024),
    })
    return env


# --------------------------------------------------------------------------- GDAL access

@dataclass
class Tools:
    gdalinfo: str
    gdalwarp: str
    has_cog: bool
    version: str
    env: dict = field(default_factory=dict)
    managed: bool = False  # True when it's the private copy this script downloaded
    gdal_cli: str = ""     # the "gdal" command (GDAL 3.11+), needed to blend survey edges; "" if missing


def probe_tools(gi: str, gw: str, env: dict, managed: bool = False):
    try:
        r = subprocess.run([gw, "--version"], capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    version = (r.stdout.strip().splitlines() or [""])[0]
    has_cog = False
    try:
        r2 = subprocess.run([gi, "--formats"], capture_output=True, text=True, timeout=60, env=env)
        has_cog = bool(re.search(r"^\s*COG\b", r2.stdout, re.M))
    except (OSError, subprocess.SubprocessError):
        pass
    return Tools(gi, gw, has_cog, version, env, managed, find_gdal_cli(gw, env))


def find_gdal_cli(gw: str, env: dict) -> str:
    """The "gdal" command next to gdalwarp, if it has raster calc and proximity (GDAL 3.11+)."""
    cand = Path(gw).with_name("gdal.exe" if os.name == "nt" else "gdal")
    if not cand.exists():
        return ""
    try:
        for sub in ("calc", "proximity"):
            r = subprocess.run([str(cand), "raster", sub, "--help"], capture_output=True, text=True, timeout=60, env=env)
            if r.returncode != 0:
                return ""
    except (OSError, subprocess.SubprocessError):
        return ""
    return str(cand)


def find_in_prefix(prefix: Path, name: str):
    for cand in (prefix / "bin" / name, prefix / "Library" / "bin" / (name + ".exe"),
                 prefix / "Scripts" / (name + ".exe"), prefix / "bin" / (name + ".exe"), prefix / (name + ".exe")):
        if cand.exists():
            return str(cand)
    return None


def setup_paths(home: Path) -> dict:
    return {
        "root": home / "mamba-root",
        "prefix": home / "gdal-env",
        "exe": home / ("micromamba.exe" if os.name == "nt" else "micromamba"),
        "envfile": home / "gdal-env.json",
    }


def load_managed_tools(home: Path):
    P = setup_paths(home)
    if not (P["envfile"].exists() and P["prefix"].exists()):
        return None
    try:
        saved = json.loads(P["envfile"].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if saved.get("prefix") != str(P["prefix"]):
        return None
    env = gdal_env()
    env.update(saved.get("env", {}))
    entries = saved.get("path", [])
    if entries:
        env["PATH"] = os.pathsep.join(entries + [env.get("PATH", "")])
    gi, gw = find_in_prefix(P["prefix"], "gdalinfo"), find_in_prefix(P["prefix"], "gdalwarp")
    if not (gi and gw):
        return None
    return probe_tools(gi, gw, env, managed=True)


def find_tools(gdal_bin, home: Path):
    """GDAL on the given folder or PATH first, then the private copy from --setup."""
    def which(name):
        if gdal_bin:
            for cand in (name, name + ".exe"):
                p = Path(gdal_bin) / cand
                if p.exists():
                    return str(p)
        return shutil.which(name)

    gi, gw = which("gdalinfo"), which("gdalwarp")
    if gi and gw:
        tools = probe_tools(gi, gw, gdal_env())
        if tools:
            return tools
    return load_managed_tools(home)


def run_capture(cmd, env=None, timeout=180):
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


class ImasError(RuntimeError):
    """IMAS's file couldn't be read; detail holds what GDAL said (see imas_down_reason)."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail


def read_zone_info(tools: Tools, zone: dict) -> dict:
    """Read just the header of a remote zone file (a few KB, not the 20+ GB)."""
    url = "/vsicurl/" + BASE_URL + zone["file"]
    try:
        code, out, err = run_capture([tools.gdalinfo, "-json", "-nomd", url], env=tools.env, timeout=180)
    except subprocess.TimeoutExpired:
        raise ImasError(f"Timed out reading {zone['file']} from IMAS. Check your internet connection.", "timed out")
    if code != 0:
        raise ImasError(
            f"Could not read {zone['file']} from IMAS ({last_line(err) or 'no details'}). "
            "Check your internet connection.", err or ""
        )
    info = json.loads(out)
    gt = info.get("geoTransform")
    if not gt:
        raise RuntimeError(f"{zone['file']} has no geotransform, so it can't be used.")
    px = min(abs(gt[1]), abs(gt[5]))
    if px < 1:  # geographic degrees -> approximate metres
        px *= M_PER_DEG
    extent = None
    ring = (info.get("wgs84Extent") or {}).get("coordinates")
    if ring and ring[0]:
        lons = [p[0] for p in ring[0]]
        lats = [p[1] for p in ring[0]]
        extent = (min(lons), min(lats), max(lons), max(lats))
    crs_name = ""
    m = re.match(r'\s*\w+\["([^"]+)"', (info.get("coordinateSystem") or {}).get("wkt", ""))
    if m:
        crs_name = m.group(1)
    nodata = ((info.get("bands") or [{}])[0]).get("noDataValue")
    return {"px_m": px, "size": info.get("size"), "extent": extent, "crs": crs_name,
            "nodata": nodata if isinstance(nodata, (int, float)) else None}


class ZoneInfoCache:
    def __init__(self, tools: Tools):
        self.tools = tools
        self._data = {}
        self._lock = threading.Lock()

    def get_many(self, zones):
        with self._lock:
            missing = [z for z in zones if z["key"] not in self._data]
        if missing:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for z, info in zip(missing, pool.map(lambda z: read_zone_info(self.tools, z), missing)):
                    with self._lock:
                        self._data[z["key"]] = info
        with self._lock:
            return {z["key"]: self._data[z["key"]] for z in zones}


# --------------------------------------------------------------------------- original surveys

def gdal_version_tuple(tools: Tools) -> tuple:
    m = re.search(r"(\d+)\.(\d+)", tools.version or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def bundled_catalogue_path() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / "catalogue" / "surveys.json"


def licence_text() -> str:
    """The notices, the GPL and every licence text, from beside the script or inside the exe."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    parts = []
    for path in [base / "THIRD_PARTY_NOTICES.md", base / "LICENSE", *sorted((base / "licenses").glob("*.txt"))]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        parts.append(f"==== {path.name} ====\n\n{text.strip()}\n")
    if not parts:
        return ("BathyPicker is free software under the GNU GPL-3.0. Its licence and the notices for what it uses are at "
                "https://github.com/SeaBathy/BathyPicker\n")
    return f"BathyPicker {APP_VERSION}: licences and credits\n\n" + "\n\n".join(parts)


def clean_survey(s: dict):
    """Keep a catalogue entry only if it is well-formed and points at a known public host."""
    try:
        files = []
        for f in s["files"]:
            url = str(f["url"])
            if not url.startswith(SURVEY_HOSTS) or any(c in url for c in ' "<>\\?#&'):
                return None
            fb = [float(v) for v in f["bbox"]]
            # Rectangles where the file really has data (from its tile sizes); the file's box if unknown.
            cells = [[float(v) for v in c] for c in (f.get("cells") or [fb])[:600] if len(c) == 4]
            files.append({"url": url, "bytes": max(0, int(f.get("bytes", 0))), "bbox": fb,
                          "cells": cells or [fb], "tiled": bool(f.get("tiled", True))})
        sign = int(s.get("sign", 1))
        shift = float(s.get("shift_m", 0))
        res = float(s["res_m"])
        bbox = [float(v) for v in s["bbox"]]
        if sign not in (1, -1) or abs(shift) > 10 or not (0.05 <= res <= 10000) or not files:
            return None
        year = s.get("year")
        return {
            "id": str(s["id"])[:120], "name": str(s.get("name") or s["id"])[:120],
            "year": int(year) if isinstance(year, int) else None, "res_m": res, "files": files, "bbox": bbox,
            "sign": sign, "shift_m": shift, "stated_datum": s.get("stated_datum"),
            "verdict": str((s.get("check") or {}).get("verdict", ""))[:200],
            "updated": str(s.get("updated", ""))[:10], "credit": str(s.get("credit", ""))[:300],
            "source": str(s.get("source", ""))[:120], "licence": str(s.get("licence", ""))[:40],
            "default_off": bool(s.get("default_off")), "note": str(s.get("note") or "")[:300],
            "step_m": step_estimate(s.get("check") or {}, shift),
        }
    except (KeyError, TypeError, ValueError):
        return None


def step_estimate(check: dict, shift: float) -> float:
    """Rough size of the depth step between a survey (after its shift) and IMAS, in metres (0-3)."""
    try:
        diff, spread = float(check.get("median_diff_m", 0)), abs(float(check.get("mad_m", 0)))
    except (TypeError, ValueError):
        return 0.0
    left = min(abs(diff - shift), abs(diff + shift)) if shift else abs(diff)
    return round(min(3.0, left + spread), 2)


def blend_band_m(s: dict, res_m: float) -> float:
    """How far into a survey its edge fades from IMAS: 200 m, up to 500 m where the step is bigger,
    and never less than a few output pixels."""
    return max(4 * res_m, min(BLEND_MAX_M, BLEND_MIN_M + 100.0 * s.get("step_m", 0.0)))


class SurveyCatalogue:
    """The list of original surveys. Starts from the cached or bundled copy, then refreshes online."""

    def __init__(self, home: Path, override: Path = None):
        self.cache_path = home / "surveys.json"
        self.surveys, self.built, self.origin = [], "", "none"
        self.lock = threading.Lock()
        if override:
            self._use(json.loads(Path(override).read_text(encoding="utf-8")), "file " + str(override))
            return
        for path, origin in ((self.cache_path, "cached"), (bundled_catalogue_path(), "bundled")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if self._use(data, origin):
                break
        threading.Thread(target=self.refresh, daemon=True).start()

    def _use(self, data: dict, origin: str) -> bool:
        if not isinstance(data, dict) or data.get("schema") != "bathypicker-surveys/v1":
            return False
        built = str(data.get("built", ""))
        if self.surveys and built and built < self.built:
            return False  # never go back to an older list
        surveys = [c for c in (clean_survey(s) for s in data.get("surveys", []) if isinstance(s, dict)) if c]
        with self.lock:
            self.surveys, self.built, self.origin = surveys, built, origin
        return True

    def refresh(self):
        try:
            with urllib.request.urlopen(CATALOGUE_URL, timeout=20) as r:
                raw = r.read(5_000_000)
            data = json.loads(raw)
        except (OSError, ValueError):
            return
        if self._use(data, "online"):
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_bytes(raw)
            except OSError:
                pass

    def in_box(self, bbox) -> list:
        with self.lock:
            surveys = list(self.surveys)
        out = []
        for s in surveys:
            if not boxes_intersect(bbox, s["bbox"]):
                continue
            files = [f for f in s["files"] if any(boxes_intersect(bbox, c) for c in f["cells"])]
            if files:
                out.append({**s, "files": files})
        return out


def overlap_fraction(a, b) -> float:
    """Share of box a covered by box b (lon/lat rectangles)."""
    w, s, e, n = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    if e <= w or n <= s:
        return 0.0
    return (e - w) * (n - s) / max(1e-12, (a[2] - a[0]) * (a[3] - a[1]))


def cells_cover(bbox, f: dict) -> float:
    """Share of the box where this file has data (its data rectangles don't overlap each other)."""
    return sum(overlap_fraction(bbox, c) for c in f["cells"])


def survey_read_bytes(bbox, f: dict) -> float:
    """Rough bytes read from one survey file for this box (tiled files: the area; strips: whole rows)."""
    fb = f["bbox"]
    if not f["tiled"]:
        n, s = min(bbox[3], fb[3]), max(bbox[1], fb[1])
        return f["bytes"] * max(0.0, n - s) / max(1e-12, fb[3] - fb[1])
    # Bytes sit where the data is, so share them out by data area, not by the whole file's box.
    area = sum((c[2] - c[0]) * (c[3] - c[1]) for c in f["cells"]) or 1e-12
    inside = sum(overlap_fraction(c, bbox) * (c[2] - c[0]) * (c[3] - c[1]) for c in f["cells"])
    return f["bytes"] * inside / area


def survey_source(f: dict, s: dict) -> str:
    """The gdalwarp input for one survey file; shifted or flipped surveys go through vrt://."""
    src = "/vsicurl/" + f["url"]
    if s["sign"] == 1 and s["shift_m"] == 0:
        return src
    lo, hi = s["shift_m"], s["shift_m"] + s["sign"]  # value -> shift + sign * value
    return f"vrt://{src}?scale=0,1,{lo:g},{hi:g}"


def default_survey_order(surveys: list) -> list:
    """Top of the list wins: finest detail, then newest survey, then newest upload."""
    return sorted(surveys, key=lambda s: (s["res_m"], -(s["year"] or 0), tuple(-ord(c) for c in s["updated"])))


def blended_note(note: str) -> str:
    """The catalogue's step warnings, reworded for when survey edges are blended into IMAS."""
    note = note.replace("; expect small steps at its edges.", "; its edges are blended into IMAS.")
    if "IMAS may not be on sea level at this spot." in note:
        note += " The edge is blended into IMAS, so there's no step, and the middle of the survey stays as surveyed."
    return note


def plan_surveys(p: dict, app, bbox, imas_res) -> tuple:
    """Returns (rows for the page, chosen surveys top-to-bottom, warnings)."""
    cat = app.catalogue
    if cat is None or p["surveys"] == "none":
        return [], [], []
    found = default_survey_order(cat.in_box(bbox))
    order = p["survey_order"]
    if order:
        pos = {sid: i for i, sid in enumerate(order)}
        found.sort(key=lambda s: (pos.get(s["id"], len(pos)),))
    can_vrt = gdal_version_tuple(app.tools) >= (3, 7)
    rows, chosen, warnings = [], [], []
    for s in found:
        needs_vrt = s["sign"] != 1 or s["shift_m"] != 0
        usable = can_vrt or not needs_vrt
        coarser = imas_res is not None and s["res_m"] >= imas_res * 0.99
        default_on = not s["default_off"] and not coarser
        on = usable and bool(p["survey_prefs"].get(s["id"], default_on))
        extra = sum(survey_read_bytes(bbox, f) for f in s["files"])
        rows.append({
            "id": s["id"], "name": s["name"], "year": s["year"], "res_m": s["res_m"], "on": on,
            "default_on": default_on, "usable": usable, "shift_m": s["shift_m"],
            "note": blended_note(s["note"]) if p["blend"] and imas_res else s["note"],
            "stated_datum": s["stated_datum"], "verdict": s["verdict"], "bbox": s["bbox"],
            "cells": [c for f in s["files"] for c in f["cells"] if boxes_intersect(bbox, c)][:200],
            "cover_pct": round(100 * sum(cells_cover(bbox, f) for f in s["files"]), 1),
            "read_bytes": int(extra), "coarser": coarser,
        })
        if on:
            chosen.append(s)
        if not usable:
            warnings.append(f"{s['name']} needs GDAL 3.7 or newer (its depths have to be shifted), so it's left out.")
    for r in rows:
        r["cover_pct"] = min(100.0, r["cover_pct"])
    return rows, chosen, warnings


# --------------------------------------------------------------------------- folders

def browse_start(app, raw) -> Path:
    root = app.browse_root()
    if raw and str(raw).strip():
        p = Path(os.path.abspath(Path(str(raw).strip()).expanduser()))
    else:
        p = app.out_dir
    p = nearest_existing(p)
    if not p.is_dir():
        p = p.parent
    if root is not None and not is_inside(p, root):
        p = root
    return p


def list_dirs(app, raw) -> dict:
    base = browse_start(app, raw)
    root = app.browse_root()
    names = []
    try:
        with os.scandir(base) as it:
            for entry in it:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir():
                        names.append(entry.name)
                except OSError:
                    continue
    except OSError:
        raise ValueError(f"Can't open {base}.")
    names.sort(key=str.lower)
    parent = None
    if base.parent != base and (root is None or is_inside(base.parent, root)):
        parent = str(base.parent)
    roots = []
    if root is None and os.name == "nt":
        roots = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
    return {
        "path": str(base), "parent": parent, "roots": roots, "home": str(Path.home()),
        "dirs": [{"name": n, "path": str(base / n)} for n in names[:500]],
        "truncated": len(names) > 500, "writable": os.access(base, os.W_OK),
    }


def make_dir(app, parent_raw, name) -> str:
    name = str(name or "").strip()
    if not name or len(name) > 100 or BAD_FOLDER_CHARS.search(name) or name in (".", "..") or name.endswith("."):
        raise ValueError('Folder names can\'t be empty or contain / \\ : * ? " < > |')
    target = browse_start(app, parent_raw) / name
    try:
        target.mkdir(exist_ok=True)
    except OSError as exc:
        raise ValueError(f"Couldn't create that folder ({exc.strerror or exc}).")
    return str(target)


def resolve_out_dir(value, app) -> Path:
    if value is None or not str(value).strip():
        return app.out_dir
    s = str(value).strip()
    if len(s) > 1000 or "\x00" in s:
        raise ValueError("That save folder isn't valid.")
    p = Path(s).expanduser()
    if not p.is_absolute():
        p = app.out_dir / p
    p = Path(os.path.abspath(p))
    if p.exists() and not p.is_dir():
        raise ValueError(f"{p} is a file, not a folder.")
    root = app.browse_root()
    if root is not None and not is_inside(nearest_existing(p), root):
        raise ValueError("While the script is reachable over the network, files can only be saved inside your home folder.")
    return p


# --------------------------------------------------------------------------- planning

def resolve_match_tif(value, app):
    """A depth GeoTIFF the person already has, to make the satellite picture for (its area, saved next to it)."""
    if value is None or not str(value).strip():
        return None
    s = str(value).strip().strip('"')
    if len(s) > 1000 or "\x00" in s:
        raise ValueError("That GeoTIFF path isn't valid.")
    p = Path(os.path.abspath(Path(s).expanduser()))
    if not p.is_file():
        raise ValueError(f"There's no file at {p}.")
    if p.suffix.lower() not in (".tif", ".tiff"):
        raise ValueError("Pick a GeoTIFF (.tif or .tiff).")
    root = app.browse_root()
    if root is not None and not is_inside(p, root):
        raise ValueError("While the script is reachable over the network, only files inside your home folder can be used.")
    return p


def tif_bbox(tools, path: Path):
    """The lon/lat box (west, south, east, north) a GeoTIFF covers, in any coordinate system GDAL knows."""
    code, out, _ = run_capture([tools.gdalinfo, "-json", "-nomd", "-norat", "-noct", str(path)], env=tools.env, timeout=120)
    if code != 0:
        raise ValueError(f"GDAL can't read {path.name}: " + last_line(out or ""))
    try:
        ring = json.loads(out)["wgs84Extent"]["coordinates"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        raise ValueError(f"{path.name} has no map position (it isn't georeferenced), so its area isn't known.")
    lons, lats = [c[0] for c in ring], [c[1] for c in ring]
    return min(lons), min(lats), max(lons), max(lats)


def parse_params(raw: dict, app) -> dict:
    if raw.get("satellite_only") is True and raw.get("match_tif") and app.tools is not None:
        # the box is the GeoTIFF's own area
        raw = dict(raw, bbox=list(tif_bbox(app.tools, resolve_match_tif(raw.get("match_tif"), app))))
    try:
        w, s, e, n = [float(v) for v in raw["bbox"]]
    except (KeyError, TypeError, ValueError):
        raise ValueError("Pick an area first: west, south, east and north are all needed.")
    if not all(math.isfinite(v) for v in (w, s, e, n)):
        raise ValueError("The box edges must be numbers.")
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise ValueError("West must be less than east and south less than north (latitude -90 to 90, longitude -180 to 180).")
    if e - w < 0.0005 or n - s < 0.0005:
        raise ValueError("The box is too small. Drag the corners further apart.")
    if e - w > 90 or n - s > 70:
        raise ValueError("The box is too large. Zoom in and pick a smaller area.")
    wanted = raw.get("zones")
    if wanted is None or wanted == "all":
        wanted = [z["key"] for z in ZONES]
    if not isinstance(wanted, list):
        raise ValueError("Pick at least one depth layer.")
    known = {z["key"] for z in ZONES}
    bad = [k for k in wanted if k not in known]
    if bad:
        raise ValueError("Unknown depth layer: " + ", ".join(map(str, bad)))
    # "base": false leaves the IMAS composite out (surveys only).
    keys = [z["key"] for z in ZONES if z["key"] in wanted] if raw.get("base", True) is not False else []
    surveys = raw.get("surveys", "default")
    if surveys not in ("default", "none"):
        raise ValueError("surveys must be default or none.")
    prefs = raw.get("survey_prefs") or {}
    order = raw.get("survey_order") or []
    if not isinstance(prefs, dict) or not isinstance(order, list) or len(prefs) > 2000 or len(order) > 2000:
        raise ValueError("The survey choices weren't understood.")
    prefs = {str(k): bool(v) for k, v in prefs.items()}
    order = [str(v) for v in order]
    if not keys and surveys == "none":
        raise ValueError("Pick at least one depth layer.")
    crs = raw.get("crs", "wgs84")
    if crs not in CRS_CODES:
        raise ValueError("Unknown output coordinate system.")
    resolution = str(raw.get("resolution", "auto")).strip().lower()
    if resolution not in ("auto", "finest"):
        try:
            r = float(resolution)
        except ValueError:
            raise ValueError("Resolution must be auto, finest, or a number of metres.")
        if not (0.5 <= r <= 20000):
            raise ValueError("Resolution must be between 0.5 and 20000 metres.")
        resolution = f"{r:g}"
    resampling = raw.get("resampling", "auto")
    if resampling not in RESAMPLING:
        raise ValueError("Unknown resampling method.")
    return {"bbox": (w, s, e, n), "zones": keys, "crs": crs, "resolution": resolution,
            "resampling": resampling, "out_dir": resolve_out_dir(raw.get("out_dir"), app),
            "surveys": surveys, "survey_prefs": prefs, "survey_order": order,
            "blend": raw.get("blend", True) is not False, "satellite": raw.get("satellite") is True,
            "satellite_only": raw.get("satellite_only") is True,
            "match_tif": resolve_match_tif(raw.get("match_tif"), app) if raw.get("satellite_only") is True else None}


def assess(p: dict, app) -> dict:
    tools, cache = app.tools, app.cache
    if tools is None or cache is None:
        raise NotReady("GDAL isn't set up yet. Use the setup card first.")
    zones = [z for z in ZONES if z["key"] in p["zones"]]
    # IMAS's server refusing or failing (not this computer's internet): the same area from AusSeabed.
    down = app.imas_down_recently() if zones else None
    if down:
        return assess_ausseabed(p, app, down)
    try:
        infos = cache.get_many(zones) if zones else {}
    except ImasError as exc:
        down = imas_down_reason(exc.detail)
        if not down:
            raise
        app.mark_imas_down(down)
        return assess_ausseabed(p, app, down)
    bbox, crs = p["bbox"], p["crs"]
    bw_m, bh_m = box_metres(bbox)
    cap_bytes = app.max_gb * GB
    errors, warnings, rows, covered = [], [], [], []
    for z in zones:
        info = infos[z["key"]]
        hit = info["extent"] is None or boxes_intersect(bbox, info["extent"])
        rows.append({
            "key": z["key"], "label": z["label"], "file": z["file"],
            "native_res_m": round(info["px_m"], 3),
            "window_px": [math.ceil(bw_m / info["px_m"]), math.ceil(bh_m / info["px_m"])],
            "covered": hit,
        })
        if hit:
            covered.append((z, info))
    imas_res = min(info["px_m"] for _, info in covered) if covered else None
    survey_rows, chosen, survey_warn = plan_surveys(p, app, bbox, imas_res)
    if not covered and not chosen:
        if zones:
            errors.append("This box is outside the area the dataset covers (Australia's exclusive economic zone).")
        else:
            errors.append("Tick the IMAS composite or at least one survey.")
        return {"ok": False, "errors": errors, "warnings": warnings, "zones": rows, "surveys": survey_rows}

    finest = min(([imas_res] if imas_res else []) + [s["res_m"] for s in chosen])
    res_m, note = choose_resolution(bbox, finest, crs, p["resolution"], cap_bytes)
    nx, ny = output_pixels(bbox, res_m, crs)
    est = nx * ny * 4
    if p["resolution"] not in ("auto", "finest") and res_m < finest * 0.99:
        warnings.append(f"{res_m:g} m is finer than the data itself ({round(finest, 1):g} m). The file gets bigger with no extra detail.")
    warnings += survey_warn
    blend = bool(p["blend"] and chosen and covered and tools.gdal_cli)
    bands = {s["id"]: blend_band_m(s, res_m) for s in chosen} if blend else {}
    if chosen:
        cover = min(100.0, sum(r["cover_pct"] for r in survey_rows if r["on"]))
        rest = f" The rest is the IMAS composite at {imas_res:g} m." if imas_res else " The rest stays empty."
        if blend:
            edge = (f" Survey edges and gaps are blended into what's underneath over up to {max(bands.values()):.0f} m, "
                    "so there's no step; "
                    "further in, the survey is used exactly.")
        elif p["blend"] and covered and not tools.gdal_cli:
            edge = " Survey edges may show a small step (blending them needs GDAL 3.11 or newer)."
        else:
            edge = " Survey edges may show a small step."
        warnings.append(f"The surveys you ticked cover up to {cover:.0f}% of the box.{rest}{edge}")
    if est > cap_bytes:
        errors.append(
            f"About {fmt_bytes(est)} is over the {app.max_gb:g} GB limit. Pick a smaller box or a coarser resolution "
            "(or start the script with a higher --max-gb)."
        )
    skipped = [r["label"] for r in rows if not r["covered"]]
    if skipped:
        warnings.append("No coverage in this box for: " + ", ".join(skipped) + ".")
    warnings.append("Only seafloor inside Australian waters has data. Land and other countries' waters stay empty (NoData).")

    out_dir = p["out_dir"]
    free = check_out_dir(out_dir, est, errors, warnings)

    ordered = sorted(covered, key=lambda zi: (-zi[1]["px_m"], -zi[0]["idx"]))  # coarse first, finest last = finest wins
    # gdalwarp paints later inputs on top, so surveys go after IMAS, bottom of the list first.
    survey_inputs = [survey_source(f, s) for s in reversed(chosen) for f in s["files"]]
    # For blending, each survey is laid on separately, bottom of the list first.
    survey_layers = [{"id": s["id"], "name": s["name"], "band_m": bands.get(s["id"], 0.0),
                      "inputs": [survey_source(f, s) for f in s["files"]]} for s in reversed(chosen)]
    cat = app.catalogue
    return {
        "surveys": survey_rows, "survey_inputs": survey_inputs, "imas_res_m": imas_res,
        "blend": blend, "survey_layers": survey_layers,
        "nodata": next((info["nodata"] for _, info in covered if info.get("nodata") is not None), None),
        "survey_used": [dict({k: s[k] for k in ("id", "name", "year", "res_m", "shift_m", "sign", "stated_datum",
                                                "credit", "source", "licence")}, urls=[f["url"] for f in s["files"]])
                        for s in chosen],
        "catalogue": {"built": cat.built if cat else "", "origin": cat.origin if cat else "none",
                      "count": len(cat.surveys) if cat else 0, "report_url": REPORT_URL},
        "ok": not errors, "errors": errors, "warnings": warnings, "zones": rows,
        "bbox": list(bbox), "box_km": [round(bw_m / 1000, 1), round(bh_m / 1000, 1)],
        "crs": crs, "crs_label": CRS_LABELS[crs],
        "finest_res_m": round(finest, 3), "res_m": res_m, "res_note": note,
        "output_px": [nx, ny], "est_bytes": est, "cap_bytes": cap_bytes, "free_bytes": free,
        "format": "Cloud-Optimized GeoTIFF" if tools.has_cog else "tiled GeoTIFF (this GDAL has no COG driver)",
        "files": [z["file"] for z, _ in ordered],
        "filename": make_filename(bbox, res_m, crs, len(chosen)), "out_dir": str(out_dir),
    }


def check_out_dir(out_dir: Path, est: float, errors: list, warnings: list) -> int:
    """Adds a note if the save folder can't be written or is short of space; returns the free bytes."""
    anchor = nearest_existing(out_dir)
    if not os.access(anchor, os.W_OK):
        errors.append(f"Can't write to {out_dir}. Pick another folder.")
    free = shutil.disk_usage(anchor).free
    if free < est * 0.7:
        errors.append(f"Not enough free disk space for {out_dir} ({fmt_bytes(free)} free, roughly {fmt_bytes(est * 0.7)} needed).")
    elif free < est * 1.2:
        warnings.append(f"Disk space is tight for {out_dir} ({fmt_bytes(free)} free).")
    return free


def base_inputs(plan: dict) -> list:
    """gdalwarp inputs for the bottom layer: IMAS's zone files, or AusSeabed's national model."""
    return plan.get("base_inputs") or ["/vsicurl/" + BASE_URL + f for f in plan["files"]]


def warp_base_args(tools: Tools, plan: dict, resampling: str) -> list:
    """gdalwarp's options for the output grid: box, coordinate system, detail and resampling."""
    w, s, e, n = plan["bbox"]
    crs_key = plan["crs"]
    res = plan["res_m"] / M_PER_DEG if crs_key == "wgs84" else plan["res_m"]
    if resampling == "auto":
        resampling = "near" if plan["res_m"] <= plan["finest_res_m"] * 1.01 else "average"
        # Surveys finer than IMAS: the 10 m composite underneath would show as blocks with "near".
        if (plan.get("survey_inputs") or plan.get("ausseabed")) and plan.get("imas_res_m") and plan["res_m"] < plan["imas_res_m"] * 0.99:
            resampling = "bilinear"
    return [
        tools.gdalwarp, "-overwrite", "-multi", "-wo", "NUM_THREADS=ALL_CPUS", "-wm", "512",
        "-te", f"{w:.8f}", f"{s:.8f}", f"{e:.8f}", f"{n:.8f}", "-te_srs", "EPSG:4326",
        "-t_srs", CRS_CODES[crs_key], "-tr", f"{res:.12f}", f"{res:.12f}", "-r", resampling,
    ]


def output_format(tools: Tools) -> tuple:
    """(driver, creation options) for the finished GeoTIFF."""
    if tools.has_cog:
        return "COG", ["COMPRESS=DEFLATE", "PREDICTOR=3", "BLOCKSIZE=256", "RESAMPLING=AVERAGE",
                       "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS"]
    return "GTiff", ["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=3", "BIGTIFF=IF_SAFER", "NUM_THREADS=ALL_CPUS"]


def build_warp_cmd(tools: Tools, plan: dict, resampling: str, out_path: Path) -> list:
    driver, opts = output_format(tools)
    cmd = warp_base_args(tools, plan, resampling) + ["-of", driver]
    if plan.get("dstnodata") is not None:  # AusSeabed's sources don't share one NoData value
        cmd += ["-dstnodata", repr(plan["dstnodata"])]
    for o in opts:
        cmd += ["-co", o]
    cmd += base_inputs(plan)
    cmd += plan.get("survey_inputs", [])
    cmd.append(str(out_path))
    return cmd


# Temporary files of a blended build: tiled, quick to write, no NoData tag (gdal raster calc would
# turn tagged NoData into 0; empty pixels are BLEND_NODATA instead).
TMP_CO = ["TILED=YES", "COMPRESS=DEFLATE", "ZLEVEL=1", "BIGTIFF=YES", "NUM_THREADS=ALL_CPUS"]
FAR = 1e9  # "further than we looked" in the distance files


def smoothstep(t: str) -> str:
    """muparser text for a smooth 0..1 ramp (no kink where the blend starts or ends)."""
    return f"(({t})*({t})*(3-2*({t})))"


def blend_cmds(tools: Tools, plan: dict, resampling: str, tmp: Path, part: Path) -> list:
    """The steps of a blended build, as (stage text, command, shows progress) tuples.

    IMAS is laid down first, then each ticked survey from the bottom of the list up. Where a survey
    meets what's underneath (its outer edge, and gaps inside it), its depths fade in from the layer
    below over a band (200-500 m, narrower for small surveys): a smooth ramp on the distance from
    the survey's data edge. Further in, the survey's own values are used exactly. Edges against
    empty areas (land, outside the box) are left as they are."""
    G, nd = tools.gdal_cli, f"{BLEND_NODATA:g}"
    warp = warp_base_args(tools, plan, resampling) + ["-dstnodata", nd, "-of", "GTiff"]
    for o in TMP_CO + ["PREDICTOR=3"]:
        warp += ["-co", o]

    def co(extra=()):
        out = []
        for o in list(TMP_CO) + list(extra):
            out += ["--co", o]
        return out

    def untag(path):
        return [G, "raster", "edit", "--nodata", "none", str(path)]

    steps = [("Reading " + plan.get("base_label", "the IMAS composite"), warp + base_inputs(plan) + [str(tmp / "c0.tif")], True),
             ("", untag(tmp / "c0.tif"), False)]
    res_px_m = plan["res_m"]
    layers = plan["survey_layers"]
    for i, lay in enumerate(layers, 1):
        cur, nxt = tmp / f"c{i - 1}.tif", tmp / f"c{i}.tif"
        s, m, d, k = tmp / f"s{i}.tif", tmp / f"m{i}.tif", tmp / f"d{i}.tif", tmp / f"k{i}.tif"
        band_px = max(1.0, lay["band_m"] / res_px_m)
        look = 2 * band_px
        word = "layer" if plan.get("ausseabed") else "survey"
        tag = f"{word} {i} of {len(layers)}" if len(layers) > 1 else f"the {word}"
        steps += [
            (f"Reading {tag}: {lay['name']}", warp + lay["inputs"] + [str(s)], True),
            ("", untag(s), False),
            # Where the layer below has data but this survey doesn't: its outer edge and its gaps.
            (f"Finding the edges of {tag}", [G, "raster", "calc", "-i", f"C={cur}", "-i", f"S={s}", "--calc",
              f"(S == {nd} && C != {nd}) ? 1 : 0", "--ot", "UInt8", "--nodata", "none", "-f", "GTiff",
              *co(), "-o", str(m), "--overwrite", "-q"], False),
            (f"Measuring distances in {tag}", [G, "raster", "proximity", "-i", str(m), "-o", str(d), "--target-values", "1",
              "--distance-units", "pixel", "--max-distance", f"{look:g}", "--nodata", f"{FAR:g}", "-f", "GTiff",
              *co(["PREDICTOR=3"]), "--overwrite", "-q"], False),
            ("", untag(d), False),
            # How deep into the survey its middle is (capped): small surveys get a narrower band.
            (f"Measuring distances in {tag}", [G, "raster", "calc", "-i", f"S={s}", "-i", f"D={d}", "--calc",
              f"S == {nd} ? 0 : min(D, {look:g})", "--ot", "Float32", "--nodata", "none", "-f", "GTiff",
              *co(["PREDICTOR=3"]), "-o", str(k), "--overwrite", "-q"], False),
            ("@blend", {"cur": cur, "nxt": nxt, "s": s, "d": d, "k": k, "band_px": band_px, "tag": tag, "i": i - 1}, False),
        ]
    # The finished file, on the same grid (so "near" copies every value as is), with IMAS's own NoData
    # value, which gdal raster calc can't always write exactly (e.g. 3.4e+38).
    final_nd = plan.get("nodata")
    final_nd = BLEND_NODATA if final_nd is None else final_nd
    driver, opts = output_format(tools)
    fin = warp_base_args(tools, plan, "near") + ["-srcnodata", nd, "-dstnodata", repr(final_nd), "-of", driver]
    for o in opts:
        fin += ["-co", o]
    steps.append(("Writing the GeoTIFF", fin + [str(tmp / f"c{len(layers)}.tif"), str(part)], True))
    return steps


def blend_calc(tools: Tools, b: dict, inner_px: float) -> list:
    """The calc step that lays one survey on what's underneath, fading in across its edge band."""
    nd = f"{BLEND_NODATA:g}"
    band = max(1.0, min(b["band_px"], 0.5 * inner_px))
    t = f"(D / {band:g})"
    expr = (f"S == {nd} ? C : (C == {nd} ? S : (D >= {band:g} ? S : C + (S - C) * {smoothstep(t)}))")
    cmd = [tools.gdal_cli, "raster", "calc", "-i", f"C={b['cur']}", "-i", f"S={b['s']}", "-i", f"D={b['d']}",
           "--calc", expr, "--ot", "Float32", "--nodata", "none", "-f", "GTiff"]
    for o in TMP_CO + ["PREDICTOR=3"]:
        cmd += ["--co", o]
    return cmd + ["-o", str(b["nxt"]), "--overwrite", "-q"], band


def raster_max(tools: Tools, path: Path) -> float:
    code, out, _ = run_capture([tools.gdalinfo, "-json", "-stats", "-nomd", str(path)], env=tools.env, timeout=3600)
    try:
        Path(str(path) + ".aux.xml").unlink()
    except OSError:
        pass
    if code != 0:
        raise RuntimeError("couldn't measure the survey's size")
    band = (json.loads(out).get("bands") or [{}])[0]
    return float(band.get("maximum", 0.0))


# What CC BY 4.0 asks for besides the credits themselves: say the data was changed, and link the licence.
CHANGES_NOTE = ("Changes: the data above was reprojected and resampled onto this file's grid and merged into one "
                "layer; surveys shifted to sea level or blended at their edges are noted above.")
LICENCE_NOTE = "Licence for all data above: CC BY 4.0, https://creativecommons.org/licenses/by/4.0/"


def sources_text(plan: dict, final_name: str) -> str:
    """Credits for everything that went into one GeoTIFF (CC BY 4.0 asks for them)."""
    if plan.get("ausseabed"):
        return aus_sources_text(plan, final_name)
    lines = [f"Sources for {final_name}", f"Made with BathyPicker {APP_VERSION} on {time.strftime('%Y-%m-%d')}. Not for navigation.", ""]
    if plan["files"]:
        lines += ["Base layer:", "  " + CITATION, "  Licence: CC BY 4.0", ""]
    used = plan.get("survey_used") or []
    if used:
        lines.append("Original surveys on top (first one wins where they overlap):")
        if plan.get("blend"):
            bands_used = [lay.get("band_used_m", lay["band_m"]) for lay in plan["survey_layers"]]
            lines.append("  Each survey's edges and gaps fade in from the layer underneath over a band of up to "
                         f"{max(bands_used):.0f} m (narrower for small surveys), so there is no step; further in, "
                         "the survey's own depths are used exactly.")
        for s in used:
            how = "depths used as stated" if s["shift_m"] == 0 and s["sign"] == 1 else \
                f"depths {'flipped and ' if s['sign'] < 0 else ''}shifted {s['shift_m']:+g} m to match sea level"
            lines.append(f"  {s['name']} ({s['year'] or 'year unknown'}), {s['res_m']:g} m, {how}"
                         f"{', stated datum ' + s['stated_datum'] if s['stated_datum'] else ''}.")
            credit = s["credit"] or s["source"]
            lic = s["licence"] or "see source"
            lines.append(f"    {credit}" + ("" if lic in credit else f" Licence: {lic}."))
            for u in s["urls"]:
                lines.append(f"    {u}")
        lines.append("")
    lines += [CHANGES_NOTE, LICENCE_NOTE, ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- AusSeabed, when IMAS fails

IMAS_DOWN_CODES = (401, 403, 404, 409, 410)
COVERAGE_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def http_probe(url: str, timeout: float = 20):
    """(HTTP status, problem) for one small request: (206, "") when it answers, (None, why) when nothing does."""
    req = urllib.request.Request(url, headers={"User-Agent": f"bathy_picker/{APP_VERSION}", "Range": "bytes=0-1023"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(1024)
            return resp.status, ""
    except urllib.error.HTTPError as exc:
        return exc.code, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:  # timeouts and resets are OSErrors too
        return None, str(getattr(exc, "reason", exc) or exc.__class__.__name__)


def imas_down_reason(detail: str = ""):
    """Why IMAS's server isn't sending depths, in a few plain words, or None when it isn't IMAS's fault.

    IMAS is down when it answers 401, 403, 404, 409, 410 or 5xx, or doesn't answer at all (times out,
    can't be reached, resets the connection) while AusSeabed answers fine, so this computer's
    internet works. detail is what GDAL said when reading IMAS's files; without an HTTP code in
    it, IMAS is asked once more directly."""
    m = re.search(r"HTTP response code:\s*(\d{3})", detail or "")
    code = int(m.group(1)) if m else http_probe(BASE_URL + ZONES[-1]["file"])[0]
    if code is not None:
        return f"it answered HTTP {code}" if code in IMAS_DOWN_CODES or 500 <= code <= 599 else None
    # No answer from IMAS: its server, or this computer's internet? AusSeabed tells.
    aus_code, _ = http_probe(AUS_PING_URL)
    if aus_code is None or aus_code >= 400:
        return None
    return "it didn't answer"


def clean_aus_layer(r: dict, group: str):
    """Keep a source-list entry only if it's well-formed, in lon/lat, and on AusSeabed's own servers."""
    try:
        k = str(r["k"])
        bbox = [float(v) for v in r["bbox"]]
        if not (-180 <= bbox[0] < bbox[2] <= 180 and -90 <= bbox[1] < bbox[3] <= 90):
            return None  # a few map-server surveys are listed in metres; they can't be placed without their grid
        L = {"k": k, "g": str(r.get("g") or group), "name": str(r.get("name") or "")[:160],
             "year": int(r.get("year") or 0), "res": float(r["res"]), "bbox": bbox,
             "cells": [[float(v) for v in c] for c in (r.get("cells") or [])[:600] if len(c) == 4]}
        if not (0.05 <= L["res"] <= 10000):
            return None
        if k in ("model", "wcs"):
            cov = str(r["cov"])
            if not COVERAGE_RE.match(cov):
                return None
            L["cov"] = cov
        elif k == "cog":
            url = str(r["url"])
            if not url.startswith(SURVEY_HOSTS) or any(c in url for c in ' "<>\\?#&'):
                return None
            L["url"] = url
        else:
            return None
        return L
    except (KeyError, TypeError, ValueError):
        return None


def parse_ausseabed(data) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ValueError("not a BathyPicker AusSeabed list")
    out = {"models": [], "surveys": [], "note": str(data.get("note") or "")[:500]}
    for key, group in (("models", "regional"), ("surveys", "surveys")):
        for r in data.get(key) or []:
            L = clean_aus_layer(r, group) if isinstance(r, dict) else None
            if L:
                out[key].append(L)
    if not any(L["g"] == "base" for L in out["models"]):
        raise ValueError("the list has no national model")
    return out


def load_ausseabed(home: Path) -> dict:
    """The AusSeabed source list: the copy next to this script, else a cached one, else the repo's."""
    for path in (bundled_catalogue_path().with_name("ausseabed.json"), home / "ausseabed.json"):
        try:
            return parse_ausseabed(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    try:
        with urllib.request.urlopen(AUSSEABED_LIST_URL, timeout=20) as r:
            raw = r.read(5_000_000)
        out = parse_ausseabed(json.loads(raw))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"the AusSeabed source list couldn't be read ({exc})")
    try:
        home.mkdir(parents=True, exist_ok=True)
        (home / "ausseabed.json").write_bytes(raw)
    except OSError:
        pass
    return out


def aus_in_box(L: dict, bbox) -> bool:
    return boxes_intersect(bbox, L["bbox"]) and (not L["cells"] or any(boxes_intersect(bbox, c) for c in L["cells"]))


def aus_choose(src: dict, bbox, surveys: bool = True) -> list:
    """What covers the box, bottom first: the national model, the regional models and compilations
    coarsest first, then the surveys coarsest and oldest first, so the finest and newest win."""
    rank = {"base": 0, "regional": 1, "compilations": 2}
    models = sorted((L for L in src["models"] if aus_in_box(L, bbox)), key=lambda L: (rank.get(L["g"], 3), -L["res"]))
    found = [L for L in src["surveys"] if aus_in_box(L, bbox)] if surveys else []
    if len(found) > AUS_MAX_SURVEYS:
        found = sorted(found, key=lambda L: (L["res"], -L["year"]))[:AUS_MAX_SURVEYS]
    found.sort(key=lambda L: (-L["res"], L["year"]))
    return models + found


def aus_band_m(L: dict, res_m: float) -> float:
    """Edges fade over 200 m for models that cover most of the sea, 30 m for patchy surveys."""
    return max(3 * res_m, 30.0) if L["g"] == "surveys" else max(4 * res_m, 200.0)


def aus_summary(layers: list) -> str:
    """e.g. "Geoscience Australia's national 250 m model, 2 regional models and up to 3 AusSeabed surveys"."""
    base = next(L for L in layers if L["g"] == "base")
    n_mod = sum(1 for L in layers if L["g"] in ("regional", "compilations"))
    n_sv = sum(1 for L in layers if L["g"] == "surveys")
    bits = [f"Geoscience Australia's national {base['res']:g} m model"]
    if n_mod:
        bits.append(f"{n_mod} regional model{'s' if n_mod > 1 else ''}")
    if n_sv:
        bits.append(f"up to {n_sv} AusSeabed survey{'s' if n_sv > 1 else ''}")
    return bits[0] if len(bits) == 1 else ", ".join(bits[:-1]) + " and " + bits[-1]


def assess_ausseabed(p: dict, app, reason: str) -> dict:
    """The plan when IMAS's server fails: the same area from AusSeabed. Same shape as assess()'s."""
    tools = app.tools
    if app.aus_sources is None:
        try:
            app.aus_sources = load_ausseabed(app.home)
        except RuntimeError as exc:
            raise RuntimeError(f"IMAS's server isn't sending depths ({reason}), and {exc}. Try again later.")
    bbox, crs = p["bbox"], p["crs"]
    bw_m, bh_m = box_metres(bbox)
    cap_bytes = app.max_gb * GB
    layers = aus_choose(app.aus_sources, bbox, p["surveys"] != "none")
    lead = f"IMAS's server isn't sending depths ({reason}), so they're being put together from AusSeabed instead"
    if not any(L["g"] == "base" for L in layers):
        return {"ok": False, "errors": [lead + ", and this box is outside the area AusSeabed's national model covers."],
                "warnings": [], "zones": [], "surveys": []}
    errors, warnings = [], [lead + ": " + aus_summary(layers) + "."]
    res_m, note = choose_resolution(bbox, AUS_RES_M, crs, p["resolution"], cap_bytes)
    nx, ny = output_pixels(bbox, res_m, crs)
    est = nx * ny * 4
    if p["resolution"] not in ("auto", "finest") and res_m < AUS_RES_M * 0.99:
        warnings.append(f"{res_m:g} m is finer than these depths are put together at ({AUS_RES_M:g} m). "
                        "The file gets bigger with no extra detail.")
    if len(p["zones"]) < len(ZONES):
        warnings.append("AusSeabed's depths come as one layer, so the depth-layer choices don't apply: every depth in the box is included.")
    if est > cap_bytes:
        errors.append(
            f"About {fmt_bytes(est)} is over the {app.max_gb:g} GB limit. Pick a smaller box or a coarser resolution "
            "(or start the script with a higher --max-gb)."
        )
    warnings.append("Each AusSeabed source keeps its own depth reference, so small steps between them are possible. "
                    "The national model also has land heights, so land shows as positive values.")
    free = check_out_dir(p["out_dir"], est, errors, warnings)
    blend = bool(p["blend"] and tools.gdal_cli)
    base = next(L for L in layers if L["g"] == "base")
    return {
        "ausseabed": {"reason": reason, "layers": layers}, "imas_res_m": base["res"], "base_label": "Geoscience Australia's national depth model",
        "blend": blend, "surveys": [], "survey_inputs": [], "survey_layers": [], "survey_used": [],
        "nodata": BLEND_NODATA, "dstnodata": BLEND_NODATA,
        "catalogue": {"built": "", "origin": "ausseabed", "count": 0, "report_url": REPORT_URL},
        "ok": not errors, "errors": errors, "warnings": warnings, "zones": [],
        "bbox": list(bbox), "box_km": [round(bw_m / 1000, 1), round(bh_m / 1000, 1)],
        "crs": crs, "crs_label": CRS_LABELS[crs],
        "finest_res_m": AUS_RES_M, "res_m": res_m, "res_note": note,
        "output_px": [nx, ny], "est_bytes": est, "cap_bytes": cap_bytes, "free_bytes": free,
        "format": "Cloud-Optimized GeoTIFF" if tools.has_cog else "tiled GeoTIFF (this GDAL has no COG driver)",
        "files": [], "filename": make_filename(bbox, res_m, crs, 0, "AusSeabed"), "out_dir": str(p["out_dir"]),
    }


def wcs_url(cov: str, b, cols: int = 0, rows: int = 0) -> str:
    """One GetCoverage request for box b (lon/lat), thinned by the server to cols x rows when given."""
    u = (f"{AUSSEABED_WCS}?service=WCS&version=2.0.1&request=GetCoverage&coverageId={urllib.parse.quote(cov)}"
         f"&format=image/tiff&subset=Long({b[0]:.6f},{b[2]:.6f})&subset=Lat({b[1]:.6f},{b[3]:.6f})"
         "&subsettingCrs=http://www.opengis.net/def/crs/EPSG/0/4326")
    if cols > 0 and rows > 0:
        u += f"&scalesize=i({cols}),j({rows})"
    return u + "&geotiff:compression=Deflate&geotiff:tiling=true&geotiff:tilewidth=256&geotiff:tileheight=256"


def wcs_pieces(L: dict, plan: dict) -> list:
    """The requests for one map-server layer: its own cells where it's coarser than the output,
    thinned by the server to the output's cells where it's finer, cut into pieces of at most AUS_CHUNK."""
    w, s, e, n = plan["bbox"]
    grid = plan["res_m"] / M_PER_DEG
    cell = max(L["res"] / M_PER_DEG, grid)
    margin = max(0.01, 4 * cell)
    b = [max(w - margin, L["bbox"][0]), max(s - margin, L["bbox"][1]), min(e + margin, L["bbox"][2]), min(n + margin, L["bbox"][3])]
    if b[2] <= b[0] or b[3] <= b[1]:
        return []
    cols, rows = max(2, math.ceil((b[2] - b[0]) / cell)), max(2, math.ceil((b[3] - b[1]) / cell))
    thin = L["res"] < plan["res_m"] * 0.9
    nx, ny = math.ceil(cols / AUS_CHUNK), math.ceil(rows / AUS_CHUNK)
    out = []
    for j in range(ny):
        for i in range(nx):
            pb = [b[0] + (b[2] - b[0]) * i / nx, b[1] + (b[3] - b[1]) * j / ny,
                  b[0] + (b[2] - b[0]) * (i + 1) / nx, b[1] + (b[3] - b[1]) * (j + 1) / ny]
            pc, pr = (max(2, round(cols / nx)), max(2, round(rows / ny))) if thin else (0, 0)
            out.append(wcs_url(L["cov"], pb, pc, pr))
    return out


def aus_where(L: dict) -> str:
    return f"{AUSSEABED_WCS} (WCS {L['cov']})" if L.get("cov") else L["url"]


def aus_sources_text(plan: dict, final_name: str) -> str:
    """Credits for a GeoTIFF put together from AusSeabed."""
    aus = plan["ausseabed"]
    used = aus.get("used") or aus["layers"]
    lines = [f"Sources for {final_name}", f"Made with BathyPicker {APP_VERSION} on {time.strftime('%Y-%m-%d')}. Not for navigation.", "",
             f"IMAS's composite wasn't available ({aus['reason']}), so these depths at {plan['res_m']:g} m were put together "
             "from AusSeabed, the sources IMAS built its composite from.",
             "Layers, bottom first (later ones win where they overlap):"]
    for L in used:
        lines.append(f"  {L['name']}, about {L['res']:g} m. {aus_where(L)}")
    if plan.get("blend") and plan.get("survey_layers"):
        lines.append("  Each layer's edges fade in from the layer underneath (over up to 200 m for the models, "
                     "30 m for the surveys), so there is no step; further in, its own depths are used exactly.")
    left = aus.get("left_out") or []
    if left:
        lines.append("Left out (AusSeabed sent nothing usable just now): " + ", ".join(left) + ".")
    lines += ["", CREDIT_MODEL]
    if any(L["g"] == "surveys" for L in used):
        lines.append(CREDIT_SURVEY)
    lines += ["Each source keeps its own vertical datum. Depths are heights: negative below sea level.", "",
              "Changes: the data above was reprojected and resampled onto this file's grid and merged into one layer.",
              LICENCE_NOTE, ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- jobs

class Job:
    """One long-running task (a build or the GDAL setup) that the page polls."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = "idle"  # idle | running | done | error | cancelled
        self.percent = 0.0   # -1 means "working, no percentage"
        self.passes = 0
        self.stage = ""
        self.log = deque(maxlen=120)
        self.result = None
        self.error = None
        self.proc = None
        self.cancel_requested = False
        self.started = None
        self.ended = None

    def start(self) -> bool:
        with self.lock:
            if self.state == "running":
                return False
            self.state, self.percent, self.passes, self.stage = "running", 0.0, 1, "Starting"
            self.log.clear()
            self.result = self.error = self.proc = None
            self.cancel_requested = False
            self.started, self.ended = time.time(), None
            return True

    def update(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def add_log(self, line: str):
        with self.lock:
            self.log.append(line)

    def snapshot(self) -> dict:
        with self.lock:
            end = self.ended or time.time()
            return {
                "state": self.state, "percent": self.percent, "passes": self.passes, "stage": self.stage,
                "log": list(self.log)[-40:], "result": self.result, "error": self.error,
                "elapsed": round(end - self.started, 1) if self.started else 0,
            }

    def cancel(self) -> bool:
        with self.lock:
            if self.state != "running":
                return False
            self.cancel_requested = True
            proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        return True


PROGRESS_RE = re.compile(r"(\d{1,3})(?:\.\.\.|(?=\s*-\s*done))")
PROGRESS_LINE_RE = re.compile(r"^[0-9.\s]*(-\s*done\.?)?$")


def pump_output(proc, job: Job):
    """Read gdalwarp output: GDAL prints '0...10...20...100 - done.' for progress."""
    acc, line_buf = "", ""
    while True:
        chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1)
        if not chunk:
            break
        text = chunk.decode("utf-8", "replace")
        acc += text
        found = PROGRESS_RE.findall(acc)
        if found:
            pct = min(100, int(found[-1]))
            with job.lock:
                if pct < job.percent:
                    job.passes += 1
                job.percent = float(pct)
        line_buf += text
        while "\n" in line_buf:
            line, line_buf = line_buf.split("\n", 1)
            acc = ""
            line = line.strip()
            if line and not PROGRESS_LINE_RE.match(line):
                job.add_log(line)
    tail = line_buf.strip()
    if tail and not PROGRESS_LINE_RE.match(tail):
        job.add_log(tail)


def pump_lines(proc, job: Job):
    """Read installer output line by line (carriage returns count as line breaks)."""
    buf = ""
    while True:
        chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1)
        if not chunk:
            break
        buf += chunk.decode("utf-8", "replace")
        parts = re.split(r"[\r\n]+", buf)
        buf = parts.pop()
        for line in parts:
            if line.strip():
                job.add_log(line.strip())
    if buf.strip():
        job.add_log(buf.strip())


def cleanup_partials(out_dir: Path, filename: str):
    for p in out_dir.glob(filename + ".part*"):
        try:
            p.unlink()
        except OSError:
            pass


def run_step(job: Job, tools: Tools, cmd: list, stage: str = "", progress: bool = True):
    """Run one GDAL command for a build. Returns its exit code, or None if it couldn't start."""
    job.add_log("$ " + " ".join(cmd))
    if stage:
        job.update(stage=stage, percent=0.0 if progress else -1.0)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=tools.env)
    except OSError as exc:
        job.update(state="error", error=f"Could not start {Path(cmd[0]).name}: {exc}", ended=time.time())
        return None
    job.update(proc=proc)
    if job.cancel_requested and proc.poll() is None:
        proc.terminate()
    reader = threading.Thread(target=pump_output, args=(proc, job), daemon=True)
    reader.start()
    rc = proc.wait()
    reader.join(timeout=5)
    return rc


def run_blended(app, job: Job, plan: dict, resampling: str, part: Path):
    """A build with survey edges blended into IMAS (see blend_cmds). Returns an exit code like run_step."""
    tools = app.tools
    tmp = part.with_name(part.name + "-blend")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        for stage, cmd, progress in blend_cmds(tools, plan, resampling, tmp, part):
            if job.cancel_requested:
                return 1
            if stage == "@blend":
                try:
                    inner = raster_max(tools, cmd["k"])
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                    job.add_log(f"Blend: {exc}")
                    return 1
                calc, band = blend_calc(tools, cmd, inner)
                plan["survey_layers"][cmd["i"]]["band_used_m"] = band * plan["res_m"]
                job.add_log(f"Blending {cmd['tag']} over {band * plan['res_m']:.0f} m")
                rc = run_step(job, tools, calc, f"Blending the edges of {cmd['tag']}", False)
            else:
                rc = run_step(job, tools, cmd, stage, progress)
            if rc is None or rc != 0:
                return rc
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def download_piece(url: str, dest: Path, job: Job, counter: list):
    """One map-server cut to a file. Raises RuntimeError with what went wrong."""
    req = urllib.request.Request(url, headers={"User-Agent": f"bathy_picker/{APP_VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp, open(dest, "wb") as out:
            head = resp.read(4)
            if head[:2] not in (b"II", b"MM"):
                raise RuntimeError("it sent a message, not depths: " + last_line((head + resp.read(2000)).decode("utf-8", "replace"))[:200])
            out.write(head)
            while True:
                if job.cancel_requested:
                    raise RuntimeError("cancelled")
                block = resp.read(256 * 1024)
                if not block:
                    break
                out.write(block)
                counter[0] += len(block)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}")
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(str(getattr(exc, "reason", exc)))


def run_quiet(job: Job, tools: Tools, cmd: list, timeout: float = 3600):
    """Run one GDAL command without showing progress; stops it if the build is cancelled.
    Returns (exit code or None if it couldn't run, last line it printed)."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=tools.env)
    except OSError as exc:
        return None, str(exc)
    deadline = time.time() + timeout
    while True:
        try:
            out, _ = proc.communicate(timeout=1)
            break
        except subprocess.TimeoutExpired:
            if job.cancel_requested or time.time() > deadline:
                proc.kill()
                proc.communicate()
                return None, "cancelled" if job.cancel_requested else "timed out"
    return proc.returncode, last_line((out or b"").decode("utf-8", "replace"))


def has_data(tools: Tools, path: Path) -> bool:
    """True if the file has at least one depth (not all NoData)."""
    code, out, _ = run_capture([tools.gdalinfo, "-json", "-stats", "-nomd", str(path)], env=tools.env, timeout=900)
    try:
        Path(str(path) + ".aux.xml").unlink()
    except OSError:
        pass
    if code != 0:
        return False
    try:
        band = (json.loads(out).get("bands") or [{}])[0]
    except ValueError:
        return False
    valid = ((band.get("metadata") or {}).get("") or {}).get("STATISTICS_VALID_PERCENT")
    return float(valid) > 0 if valid is not None else "minimum" in band


def fetch_ausseabed(app, job: Job, plan: dict, resampling: str, tmp: Path):
    """Gets what AusSeabed's map server cuts for the box into tmp, reads the box out of the survey
    files on S3 (onto the output grid), and fills in the plan's layers: the national model as the
    base, the rest on top, bottom first. Layers with no depths in the box are dropped. The national
    model must come; any other layer that fails is left out. Returns False if cancelled."""
    tools = app.tools
    layers = plan["ausseabed"]["layers"]
    nd = f"{BLEND_NODATA:g}"
    tasks = []  # (layer index, "wcs" or "cog", url, file)
    for li, L in enumerate(layers):
        if L["k"] in ("model", "wcs"):
            for url in wcs_pieces(L, plan):
                tasks.append((li, "wcs", url, tmp / f"w{len(tasks)}.tif"))
        else:
            tasks.append((li, "cog", L["url"], tmp / f"g{len(tasks)}.tif"))
    counter, failed, got = [0], {}, {}
    warp = warp_base_args(tools, plan, resampling) + ["-dstnodata", nd, "-of", "GTiff"]
    for o in TMP_CO + ["PREDICTOR=3"]:
        warp += ["-co", o]
    job.update(stage="Downloading the depths from AusSeabed", percent=0.0)

    def one(task):
        li, kind, url, dest = task
        if job.cancel_requested:
            return li, None, "cancelled"
        job.add_log("GET " + url)
        if kind == "wcs":
            try:
                download_piece(url, dest, job, counter)
            except RuntimeError as exc:
                return li, None, str(exc)
        else:
            code, msg = run_quiet(job, tools, warp + ["/vsicurl/" + url, str(dest)])
            if code != 0 or not dest.exists():
                return li, None, msg or "couldn't be read"
        return li, (str(dest) if has_data(tools, dest) else ""), ""

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(one, t) for t in tasks]
        for done, fut in enumerate(futures, 1):
            while True:
                if job.cancel_requested:
                    for f in futures:
                        f.cancel()
                    return False
                try:
                    li, src, err = fut.result(timeout=0.5)
                    break
                except FutureTimeout:
                    job.update(stage=f"Downloading the depths from AusSeabed ({fmt_bytes(counter[0])})")
            job.update(stage=f"Downloading the depths from AusSeabed ({fmt_bytes(counter[0])})", percent=100.0 * done / max(1, len(tasks)))
            if err:
                failed[li] = err
            elif src:
                got.setdefault(li, []).append(src)
    if job.cancel_requested:
        return False
    base_i = next(i for i, L in enumerate(layers) if L["g"] == "base")
    if base_i in failed or base_i not in got:
        raise RuntimeError("AusSeabed's server didn't send Geoscience Australia's national depth model "
                           f"({failed.get(base_i, 'nothing for this box')}). Try again in a few minutes.")
    used, left = [], []
    for li, L in enumerate(layers):
        if li in failed:
            # A piece of a layer that failed leaves the whole layer out, rather than half of it.
            left.append(L["name"])
            job.add_log(f"Left out (AusSeabed sent nothing usable): {L['name']} ({failed[li]})")
            continue
        if li not in got:
            job.add_log(f"No depths in this box: {L['name']}")
            continue
        used.append(L)
        if li == base_i:
            plan["base_inputs"] = got[li]
            continue
        plan["survey_layers"].append({"id": f"aus{li}", "name": L["name"], "band_m": aus_band_m(L, plan["res_m"]), "inputs": got[li]})
        plan["survey_inputs"] += got[li]
    plan["ausseabed"]["used"], plan["ausseabed"]["left_out"] = used, left
    return True


def run_ausseabed(app, job: Job, plan: dict, resampling: str, part: Path):
    """A build from AusSeabed (see fetch_ausseabed). Returns an exit code like run_step."""
    tmp = part.with_name(part.name + "-aus")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        try:
            if not fetch_ausseabed(app, job, plan, resampling, tmp):
                return 1
        except RuntimeError as exc:
            job.update(state="error", error=str(exc), ended=time.time())
            return None
        if plan["blend"] and plan["survey_layers"]:
            return run_blended(app, job, plan, resampling, part)
        n = len(plan["survey_layers"])
        cmd = build_warp_cmd(app.tools, plan, resampling, part)
        return run_step(job, app.tools, cmd, "Merging the AusSeabed depths" if not n else
                        f"Merging Geoscience Australia's national model and {n} more layer{'s' if n > 1 else ''} from AusSeabed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_build(app, job: Job, p: dict, plan: dict):
    out_dir = p["out_dir"]
    final = out_dir / plan["filename"]
    part = out_dir / (plan["filename"] + ".part")
    tools = app.tools
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        app.remember_dir(out_dir)
        cleanup_partials(out_dir, plan["filename"])
        if plan.get("ausseabed"):
            rc = run_ausseabed(app, job, plan, p["resampling"], part)
        elif plan.get("blend"):
            rc = run_blended(app, job, plan, p["resampling"], part)
        else:
            cmd = build_warp_cmd(tools, plan, p["resampling"], part)
            n_sv = len(plan.get("survey_used") or [])
            rc = run_step(job, tools, cmd, "Reading from IMAS and merging the depth layers" if not n_sv else
                          f"Reading from IMAS and {n_sv} original survey{'s' if n_sv > 1 else ''}, and merging them")
        if rc is not None and rc != 0 and not job.cancel_requested and plan["files"]:
            # IMAS's server refusing or failing part way through (not this computer's internet):
            # start again from AusSeabed.
            down = imas_down_reason()
            aus = None
            if down:
                app.mark_imas_down(down)
                try:
                    aus = assess_ausseabed(p, app, down)
                except RuntimeError as exc:
                    job.add_log(str(exc))
            if aus and aus["ok"]:
                cleanup_partials(out_dir, plan["filename"])
                job.add_log(aus["warnings"][0])
                job.update(stage="IMAS's server isn't sending depths, so they're being put together from AusSeabed", percent=-1.0)
                plan = aus
                final = out_dir / plan["filename"]
                part = out_dir / (plan["filename"] + ".part")
                rc = run_ausseabed(app, job, plan, p["resampling"], part)
        if rc is None:
            return

        if job.cancel_requested:
            cleanup_partials(out_dir, plan["filename"])
            job.update(state="cancelled", stage="Cancelled", ended=time.time())
            return
        if rc != 0 or not part.exists():
            cleanup_partials(out_dir, plan["filename"])
            tail = [ln for ln in job.snapshot()["log"] if not ln.startswith("$ ")][-3:]
            job.update(state="error", ended=time.time(),
                       error="GDAL failed: " + (" | ".join(tail) if tail else f"exit code {rc}"))
            return

        os.replace(part, final)
        job.update(stage="Checking the result")
        sources_path = final.with_name(final.stem + "_sources.txt")
        try:
            sources_path.write_text(sources_text(plan, final.name), encoding="utf-8")
        except OSError:
            sources_path = None
        result = {
            "sources_path": str(sources_path) if sources_path else None,
            "surveys_used": [s["name"] for s in plan.get("survey_used") or []] or
                            [L["name"] for L in (plan.get("ausseabed") or {}).get("used", []) if L["g"] != "base"],
            "source": "AusSeabed" if plan.get("ausseabed") else "IMAS",
            "name": final.name, "path": str(final), "bytes": final.stat().st_size,
            "bbox": plan["bbox"], "res_m": plan["res_m"], "crs_label": plan["crs_label"],
            "format": plan["format"], "min": None, "max": None, "valid_percent": None, "size_px": None,
        }
        try:
            code, out, _ = run_capture([tools.gdalinfo, "-json", "-approx_stats", str(final)], env=tools.env, timeout=900)
            if code == 0:
                info = json.loads(out)
                result["size_px"] = info.get("size")
                band = (info.get("bands") or [{}])[0]
                md = (band.get("metadata") or {}).get("", {})
                for key, fld in (("STATISTICS_MINIMUM", "min"), ("STATISTICS_MAXIMUM", "max"),
                                 ("STATISTICS_VALID_PERCENT", "valid_percent")):
                    if key in md:
                        result[fld] = float(md[key])
                if result["min"] is None and "minimum" in band:
                    result["min"], result["max"] = band.get("minimum"), band.get("maximum")
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
        finally:
            try:
                Path(str(final) + ".aux.xml").unlink()
            except OSError:
                pass
        if p.get("satellite"):
            sat = run_satellite(app, job, p, final)
            result["satellite"] = sat
            if job.cancel_requested:
                job.update(state="cancelled", stage="Cancelled (the depth file was kept)", ended=time.time())
                return
            if "error" not in sat and sources_path:
                try:
                    with open(sources_path, "a", encoding="utf-8") as f:
                        f.write(f"\nSatellite picture {sat['name']}\n  {SAT_CREDIT}\n  {SAT_TERMS}\n")
                        land = sat.get("land") or {}
                        if land.get("credits"):
                            f.write(f"\nLand map {land['name']}\n" + "".join(f"  {c}\n" for c in land["credits"]))
                except OSError:
                    pass
        job.update(state="done", stage="Done", percent=100.0, result=result, ended=time.time())
    except Exception as exc:  # keep the server alive whatever happens
        cleanup_partials(out_dir, plan["filename"])
        job.update(state="error", error=f"Unexpected error: {exc}", ended=time.time())


# --------------------------------------------------------------------------- satellite picture (EOX)
# A picture of the same box from EOX's Sentinel-2 cloudless map, as an RGB GeoTIFF in WGS84 lat/long,
# cut to the box: AT5 Chart Maker lays it over the land of a depth picture. EOX's map is free for
# non-commercial use with its credit, and EOX sells offline copies, so only small areas are saved:
# SAT_MAX_TILES is SeaBathy's own limit, the same as in the SeaBathy app (EOX publishes no number).
# The credit goes inside the picture's file as well as in _sources.txt, so it stays with a copy.

SAT_URL = "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2024_3857/default/g/{z}/{y}/{x}.jpg"
SAT_CREDIT = ("EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH "
              "(Contains modified Copernicus Sentinel data 2024)")
SAT_TERMS = "Free for non-commercial use with the credit above (CC BY-NC-SA 4.0); see https://cloudless.eox.at"
SAT_MAX_ZOOM = 14          # about 10 m, the pictures' own detail
SAT_MAX_TILES = 30_000
SAT_THREADS = 4
WEB_R = 6378137.0


def sat_tile_range(bbox, z: int):
    """The tiles at zoom z that cover the box: (x0, y0, x1, y1), inclusive."""
    w, s, e, n = bbox
    k = 2 ** z

    def tx(lon):
        return (lon + 180.0) / 360.0 * k

    def ty(lat):
        r = math.radians(max(min(lat, 85.05112878), -85.05112878))
        return (1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * k

    x0, x1 = int(math.floor(tx(w))), int(math.floor(tx(e) - 1e-9))
    y0, y1 = int(math.floor(ty(n))), int(math.floor(ty(s) - 1e-9))
    lim = k - 1
    return max(0, x0), max(0, y0), min(lim, max(x0, x1)), min(lim, max(y0, y1))


def sat_plan(bbox):
    """Zoom, tile count and output size for the box, or None if it's too big to save."""
    w, s, e, n = bbox
    lat = (s + n) / 2
    wm, hm = box_metres(bbox)
    for z in range(SAT_MAX_ZOOM, 5, -1):
        x0, y0, x1, y1 = sat_tile_range(bbox, z)
        tiles = (x1 - x0 + 1) * (y1 - y0 + 1)
        res_m = 2 * math.pi * WEB_R / (256 * 2 ** z) * math.cos(math.radians(lat))
        px = (max(1, math.ceil(wm / res_m)), max(1, math.ceil(hm / res_m)))
        if tiles <= SAT_MAX_TILES:   # BathyPicker's own limit on map pieces; none on the picture's size
            return {"zoom": z, "tiles": tiles, "range": (x0, y0, x1, y1), "res_m": round(res_m, 2), "px": px,
                    "bbox": bbox, "credit": SAT_CREDIT}
    return None


def add_satellite_plan(plan: dict, p: dict):
    """Adds what the satellite picture will be to an assessed plan (shown before building)."""
    if not p.get("satellite"):
        return
    sp = sat_plan(p["bbox"])
    plan["satellite"] = sp
    if sp is None:
        plan["warnings"].append("The box is too big for a satellite picture (BathyPicker saves small areas only). "
                                "The depths are still built; pick a smaller box for the picture.")
    elif sp["zoom"] < SAT_MAX_ZOOM:
        plan["warnings"].append(f"The satellite picture will be at about {sp['res_m']:g} m, coarser than the pictures' "
                                f"10 m: at full detail the box needs more than the {SAT_MAX_TILES:,} map pieces "
                                "BathyPicker saves at a time. A smaller box gets full detail.")


def credit_tags(credit: str) -> str:
    """Virtual-file metadata that gdalwarp copies into the GeoTIFF itself (its Copyright tag)."""
    text = credit.replace("\u00a9", "(c)").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (f'<Metadata><MDI key="TIFFTAG_COPYRIGHT">{text}</MDI>'
            f'<MDI key="TIFFTAG_SOFTWARE">BathyPicker {APP_VERSION}</MDI></Metadata>')


def sat_name(depth_name: str) -> str:
    return depth_name[:-4] + "_satellite.tif"


def sat_only_plan(p: dict, app) -> dict:
    """What a satellite-only build will make (the page's Check size, and the build)."""
    if app.tools is None:
        raise NotReady("GDAL isn't set up yet. Use the setup card first.")
    sp = sat_plan(p["bbox"])
    w, s, e, n = p["bbox"]
    plan = {"ok": sp is not None, "errors": [], "warnings": [], "satellite_only": True, "satellite": sp,
            "bbox": p["bbox"], "box_km": [round(v / 1000, 1) for v in box_metres(p["bbox"])]}
    if p.get("match_tif"):
        t = p["match_tif"]
        plan["out_path"] = str(t.with_name(t.stem + "_satellite.tif"))
        plan["match_note"] = f"For {t.name}: its whole area, saved next to it, where AT5 Chart Maker finds it by itself."
    else:
        def lat(v):
            return f"{abs(v):.2f}{'N' if v >= 0 else 'S'}"

        def lon(v):
            return f"{abs(v):.2f}{'E' if v >= 0 else 'W'}"
        name = f"Satellite_{lat(s)}-{lat(n)}_{lon(w)}-{lon(e)}_{time.strftime('%Y%m%d-%H%M%S')}.tif"
        plan["out_path"] = str(p["out_dir"] / name)
    plan["filename"] = Path(plan["out_path"]).name
    plan["out_dir"] = str(Path(plan["out_path"]).parent)
    if sp is None:
        plan["errors"].append("The box is too big for a satellite picture: BathyPicker saves small areas only. "
                              "Pick a smaller box.")
    elif sp["zoom"] < SAT_MAX_ZOOM:
        plan["warnings"].append(f"The picture will be at about {sp['res_m']:g} m, coarser than the pictures' 10 m: at full "
                                f"detail the box needs more than the {SAT_MAX_TILES:,} map pieces BathyPicker saves at a "
                                "time. A smaller box gets full detail.")
    if Path(plan["out_path"]).exists():
        plan["warnings"].append(f"{plan['filename']} is already there; it will be replaced.")
    return plan


def run_sat_only(app, job: Job, p: dict, plan: dict):
    try:
        out = Path(plan["out_path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        app.remember_dir(out.parent)
        sat = run_satellite(app, job, p, out, exact=True)
        if job.cancel_requested:
            job.update(state="cancelled", stage="Cancelled", ended=time.time())
            return
        if "error" in sat:
            job.update(state="error", error=sat["error"], ended=time.time())
            return
        credits = out.with_name(out.stem + "_sources.txt")
        try:
            land = sat.get("land") or {}
            extra = (f"\nLand map {land['name']}\n" + "".join(f"  {c}\n" for c in land["credits"])) if land.get("credits") else ""
            credits.write_text(f"Sources for {out.name}\nMade with BathyPicker {APP_VERSION} on {time.strftime('%Y-%m-%d')}. "
                               f"Not for navigation.\n\n  {SAT_CREDIT}\n  {SAT_TERMS}\n{extra}", encoding="utf-8")
        except OSError:
            credits = None
        result = {"name": sat["name"], "path": sat["path"], "bytes": sat["bytes"], "size_px": sat["px"],
                  "res_m": sat["res_m"], "min": None, "max": None, "valid_percent": None, "surveys_used": [],
                  "sources_path": str(credits) if credits else None, "satellite_only": True,
                  "bbox": p["bbox"], "crs_label": "WGS84 lat/long", "format": "GeoTIFF (RGB)", "land": sat.get("land")}
        job.update(state="done", stage="Done", percent=100.0, result=result, ended=time.time())
    except Exception as exc:  # keep the server alive whatever happens
        job.update(state="error", error=f"Unexpected error: {exc}", ended=time.time())


def fetch_sat_tile(z: int, x: int, y: int, dest: Path, job: Job):
    url = SAT_URL.format(z=z, x=x, y=y)
    last = ""
    for attempt in range(3):
        if job.cancel_requested:
            raise RuntimeError("cancelled")
        req = urllib.request.Request(url, headers={"User-Agent": f"bathy_picker/{APP_VERSION}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            if data[:2] != b"\xff\xd8":
                raise RuntimeError("it didn't send a picture")
            dest.write_bytes(data)
            return
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
            if exc.code == 404:
                return  # no picture here; that part stays empty
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            last = str(getattr(exc, "reason", exc))
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"EOX's map server didn't send part of the picture ({last}).")


def sat_vrt(sp: dict, tmp: Path) -> Path:
    """A virtual mosaic of the downloaded tiles, in Web Mercator."""
    z = sp["zoom"]
    x0, y0, x1, y1 = sp["range"]
    res = 2 * math.pi * WEB_R / (256 * 2 ** z)
    ox, oy = -math.pi * WEB_R + x0 * 256 * res, math.pi * WEB_R - y0 * 256 * res
    W, H = (x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256
    lines = [f'<VRTDataset rasterXSize="{W}" rasterYSize="{H}">', "  <SRS>EPSG:3857</SRS>",
             f"  <GeoTransform>{ox!r}, {res!r}, 0, {oy!r}, 0, {-res!r}</GeoTransform>",
             "  " + credit_tags(f"{SAT_CREDIT}. {SAT_TERMS}")]
    for band, colour in ((1, "Red"), (2, "Green"), (3, "Blue")):
        lines.append(f'  <VRTRasterBand dataType="Byte" band="{band}">')
        lines.append(f"    <ColorInterp>{colour}</ColorInterp>")
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                name = f"{z}_{x}_{y}.jpg"
                if not (tmp / name).exists():
                    continue
                lines.append(f'    <SimpleSource><SourceFilename relativeToVRT="1">{name}</SourceFilename>'
                             f"<SourceBand>{band}</SourceBand>"
                             '<SourceProperties RasterXSize="256" RasterYSize="256" DataType="Byte" BlockXSize="256" BlockYSize="1"/>'
                             '<SrcRect xOff="0" yOff="0" xSize="256" ySize="256"/>'
                             f'<DstRect xOff="{(x - x0) * 256}" yOff="{(y - y0) * 256}" xSize="256" ySize="256"/></SimpleSource>')
        lines.append("  </VRTRasterBand>")
    lines.append("</VRTDataset>")
    vrt = tmp / "mosaic.vrt"
    vrt.write_text("\n".join(lines), encoding="utf-8")
    return vrt


def run_satellite(app, job: Job, p: dict, depth_final: Path, exact: bool = False) -> dict:
    """Downloads and cuts the satellite picture for the box. Returns what was saved, or {"error": ...}.
    A failure here never undoes the depth file. exact: depth_final is the picture's own path."""
    sp = sat_plan(p["bbox"])
    if sp is None:
        return {"error": "The box is too big for a satellite picture."}
    out = depth_final if exact else depth_final.with_name(sat_name(depth_final.name))
    part = out.with_name(out.name + ".part")
    tmp = out.with_name(out.name + ".part-tiles")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        z = sp["zoom"]
        x0, y0, x1, y1 = sp["range"]
        todo = [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
        job.update(stage=f"Downloading the satellite picture from EOX ({len(todo):,} pieces)", percent=0.0)
        done = [0]
        lock = threading.Lock()

        def one(xy):
            fetch_sat_tile(z, xy[0], xy[1], tmp / f"{z}_{xy[0]}_{xy[1]}.jpg", job)
            with lock:
                done[0] += 1
                job.update(percent=90.0 * done[0] / len(todo))

        with ThreadPoolExecutor(max_workers=SAT_THREADS) as pool:
            for _ in pool.map(one, todo):
                pass
        if job.cancel_requested:
            return {"error": "cancelled"}
        if not any(tmp.glob("*.jpg")):
            return {"error": "EOX has no satellite picture for this box."}
        vrt = sat_vrt(sp, tmp)
        w, s, e, n = sp["bbox"]
        lat = (s + n) / 2
        rx = sp["res_m"] / (M_PER_DEG * math.cos(math.radians(lat)))
        ry = sp["res_m"] / M_PER_DEG
        cmd = [app.tools.gdalwarp, "-overwrite", "-q", "-s_srs", "EPSG:3857", "-t_srs", "EPSG:4326",
               "-te", repr(w), repr(s), repr(e), repr(n), "-tr", repr(rx), repr(ry), "-r", "cubic",
               "-co", "COMPRESS=LZW", "-co", "PHOTOMETRIC=RGB", "-of", "GTiff", str(vrt), str(part)]
        job.add_log("$ " + " ".join(cmd))
        job.update(stage="Cutting the satellite picture to the box", percent=92.0)
        rc, tail = run_quiet(job, app.tools, cmd)
        if rc != 0 or not part.exists():
            return {"error": "GDAL couldn't make the satellite picture: " + (tail or f"exit code {rc}")}
        os.replace(part, out)
        land = make_land_map(app, job, sp["bbox"], out)
        return {"name": out.name, "path": str(out), "bytes": out.stat().st_size, "px": list(sp["px"]),
                "res_m": sp["res_m"], "zoom": z, "credit": SAT_CREDIT, "land": land}
    except RuntimeError as exc:
        return {"error": str(exc)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            part.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- land map (beside the satellite picture)
# Where the picture may show: land that stays dry, ground the tide covers and uncovers, and water, at about 10 m.
# Australia: DEA Intertidal's coastal extents (from years of satellite passes at every tide). Everywhere (and where
# DEA has no answer): ESA WorldCover (sea and mud flats count as water). Saved as an RGB GeoTIFF: red = land,
# green = tidal ground, blue = water, black = no answer. AT5 Chart Maker reads <name>_land.tif beside the picture.

DEA_EXTENTS = ("https://dea-public-data.s3.ap-southeast-2.amazonaws.com/derivative/ga_s2ls_intertidal_cyear_3/2-1-0/"
               "continental_mosaics/{y}--P1Y/ga_s2ls_intertidal_cyear_3_mosaic_{y}--P1Y_extents.tif")
DEA_BOX = (112.0, -44.0, 154.0, -9.0)
DEA_CREDIT = ("Digital Earth Australia Intertidal, Geoscience Australia (CC BY 4.0), "
              "https://knowledge.dea.ga.gov.au/data/product/dea-intertidal/")
WC_TILE = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{t}_Map.tif"
WC_CREDIT = ("\u00a9 ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA "
             "WorldCover consortium (CC BY 4.0), https://esa-worldcover.org")
LAND_RES_DEG = 0.00009          # about 10 m, the maps' own detail
LAND_MAX_PX = 16000             # a side; AT5 smooths between the cells anyway


def land_name(sat_path: Path) -> Path:
    stem = sat_path.stem
    if stem.lower().endswith("_satellite"):
        stem = stem[: -len("_satellite")]
    return sat_path.with_name(stem + "_land.tif")


def url_exists(url: str) -> bool:
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": f"bathy_picker/{APP_VERSION}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return 200 <= r.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def worldcover_tiles(bbox):
    w, s, e, n = bbox
    out = []
    for lat0 in range(int(math.floor(s / 3)) * 3, int(math.ceil(n / 3)) * 3, 3):
        for lon0 in range(int(math.floor(w / 3)) * 3, int(math.ceil(e / 3)) * 3, 3):
            out.append(f"{'N' if lat0 >= 0 else 'S'}{abs(lat0):02d}{'E' if lon0 >= 0 else 'W'}{abs(lon0):03d}")
    return out


def _lut_source(path: str, band: int, lut: str, nodata=None, size=(0, 0)) -> str:
    nd = f"<NODATA>{nodata}</NODATA>" if nodata is not None else ""
    return (f'<ComplexSource><SourceFilename relativeToVRT="0">{path}</SourceFilename><SourceBand>{band}</SourceBand>'
            f'<SrcRect xOff="0" yOff="0" xSize="{size[0]}" ySize="{size[1]}"/>'
            f'<DstRect xOff="0" yOff="0" xSize="{size[0]}" ySize="{size[1]}"/>{nd}<LUT>{lut}</LUT></ComplexSource>')


def make_land_map(app, job: Job, bbox, sat_path: Path) -> dict:
    """Makes <name>_land.tif for the box. Returns {"name","path","bytes","from","credits"} or {"error": ...};
    a failure never undoes the picture."""
    out = land_name(sat_path)
    tmp = out.with_name(out.name + ".part-land")
    part = out.with_name(out.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    w, s, e, n = bbox
    res = max(LAND_RES_DEG, (e - w) / LAND_MAX_PX, (n - s) / LAND_MAX_PX)
    nx, ny = max(1, round((e - w) / res)), max(1, round((n - s) / res))
    grid = ["-te", repr(w), repr(s), repr(e), repr(n), "-ts", str(nx), str(ny), "-t_srs", "EPSG:4326", "-r", "mode"]
    cfg = ["--config", "GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR", "--config", "GDAL_HTTP_USERAGENT",
           f"bathy_picker/{APP_VERSION}"]
    used, credits = [], []
    try:
        job.update(stage="Making the land map (where the picture shows)", percent=95.0)
        layers = []   # (file, LUT to classes 0 none, 1 water, 2 tidal ground, 3 inland water, 4 land, nodata)
        tiles = [WC_TILE.format(t=t) for t in worldcover_tiles(bbox)]
        tiles = [u for u in tiles if url_exists(u)]
        if tiles:
            wc = tmp / "worldcover.tif"
            cmd = [app.tools.gdalwarp, "-q", "-overwrite", *cfg, *grid, "-wo", "INIT_DEST=80", "-ot", "Byte",
                   *["/vsicurl/" + u for u in tiles], str(wc)]
            job.add_log("$ " + " ".join(cmd))
            rc, tail = run_quiet(job, app.tools, cmd)
            if rc == 0 and wc.exists():
                # 80 permanent water (sea, lakes, mud flats) -> water; 0 no data -> none; the rest is land
                layers.append((wc, "0:0,9:0,10:4,79:4,80:1,81:4,255:4", None))
                used.append("ESA WorldCover")
                credits.append(WC_CREDIT)
        if job.cancel_requested:
            return {"error": "cancelled"}
        if w < DEA_BOX[2] and e > DEA_BOX[0] and s < DEA_BOX[3] and n > DEA_BOX[1]:
            year = next((y for y in range(int(time.strftime("%Y")), 2015, -1) if url_exists(DEA_EXTENTS.format(y=y))), None)
            if year:
                dea = tmp / "dea.tif"
                cmd = [app.tools.gdalwarp, "-q", "-overwrite", *cfg, *grid, "-dstnodata", "255",
                       "/vsicurl/" + DEA_EXTENTS.format(y=year), str(dea)]
                job.add_log("$ " + " ".join(cmd))
                rc, tail = run_quiet(job, app.tools, cmd)
                if rc == 0 and dea.exists():
                    # 1 ocean, 2-3 exposed intertidal, 4 inland water, 5 land
                    layers.append((dea, "0:0,1:1,2:2,3:2,4:3,5:4", 255))
                    used.append(f"DEA Intertidal {year}")
                    credits.append(DEA_CREDIT)
        if not layers:
            return {"error": "No land map is available here (the map services didn't answer)."}
        size = (nx, ny)
        gt = f"{w!r}, {res!r}, 0, {n!r}, 0, {-res!r}"
        srs = "EPSG:4326"
        cls = tmp / "classes.vrt"
        cls.write_text(f'<VRTDataset rasterXSize="{nx}" rasterYSize="{ny}"><SRS>{srs}</SRS><GeoTransform>{gt}</GeoTransform>'
                       f'<VRTRasterBand dataType="Byte" band="1">'
                       + "".join(_lut_source(str(f), 1, lut, nd, size) for f, lut, nd in layers)
                       + "</VRTRasterBand></VRTDataset>", encoding="utf-8")
        bands = ("0:0,1:0,2:0,3:0,4:255", "0:0,1:0,2:255,3:0,4:0", "0:0,1:255,2:0,3:255,4:0")
        rgb = tmp / "rgb.vrt"
        rgb.write_text(f'<VRTDataset rasterXSize="{nx}" rasterYSize="{ny}"><SRS>{srs}</SRS><GeoTransform>{gt}</GeoTransform>'
                       + credit_tags("Made from: " + "; ".join(credits))
                       + "".join(f'<VRTRasterBand dataType="Byte" band="{i + 1}">{_lut_source(str(cls), 1, lut, None, size)}'
                                 f'</VRTRasterBand>' for i, lut in enumerate(bands))
                       + "</VRTDataset>", encoding="utf-8")
        cmd = [app.tools.gdalwarp, "-q", "-overwrite", "-r", "near", "-co", "COMPRESS=LZW", "-co", "PHOTOMETRIC=RGB",
               "-of", "GTiff", str(rgb), str(part)]
        job.add_log("$ " + " ".join(cmd))
        rc, tail = run_quiet(job, app.tools, cmd)
        if rc != 0 or not part.exists():
            return {"error": "GDAL couldn't make the land map: " + (tail or f"exit code {rc}")}
        os.replace(part, out)
        return {"name": out.name, "path": str(out), "bytes": out.stat().st_size, "from": " + ".join(used),
                "credits": credits}
    except RuntimeError as exc:
        return {"error": str(exc)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            part.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- GDAL setup (private copy)

class SetupError(Exception):
    pass


class SetupCancelled(Exception):
    pass


def mamba_platform():
    sysname, machine = platform.system(), platform.machine().lower()
    if sysname == "Linux":
        return {"x86_64": "linux-64", "amd64": "linux-64", "aarch64": "linux-aarch64",
                "arm64": "linux-aarch64", "ppc64le": "linux-ppc64le"}.get(machine)
    if sysname == "Darwin":
        return {"arm64": "osx-arm64", "x86_64": "osx-64"}.get(machine)
    if sysname == "Windows":
        return {"amd64": "win-64", "x86_64": "win-64", "arm64": "win-64"}.get(machine)
    return None


def download_file(url: str, dest: Path, job: Job, lo: float, hi: float):
    req = urllib.request.Request(url, headers={"User-Agent": f"bathy_picker/{APP_VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if job.cancel_requested:
                    raise SetupCancelled()
                block = resp.read(256 * 1024)
                if not block:
                    break
                out.write(block)
                done += len(block)
                if total:
                    job.update(percent=lo + (hi - lo) * done / total)
    except urllib.error.HTTPError as exc:
        raise SetupError(f"The download failed (HTTP {exc.code}) from {url}.")
    except (urllib.error.URLError, ssl.SSLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if "CERTIFICATE_VERIFY_FAILED" in str(reason):
            raise SetupError("Python couldn't verify the download's HTTPS certificate. On macOS, run "
                             "'Install Certificates.command' from your Python folder in Applications, then try again.")
        raise SetupError(f"Couldn't download {url} ({reason}). Check your internet connection.")


def extract_micromamba(archive: Path, exe: Path, plat: str):
    want = "Library/bin/micromamba.exe" if plat.startswith("win") else "bin/micromamba"
    try:
        with tarfile.open(archive, "r:bz2") as tf:
            member = None
            for m in tf.getmembers():
                if m.name.lstrip("./") == want:
                    member = m
                    break
            if member is None:
                raise SetupError(f"The installer download didn't contain {want}.")
            src = tf.extractfile(member)
            if src is None:
                raise SetupError("The installer download was damaged.")
            tmp = exe.with_name(exe.name + ".tmp")
            with src, open(tmp, "wb") as out:
                shutil.copyfileobj(src, out)
            os.replace(tmp, exe)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise SetupError(f"Couldn't unpack the installer ({exc}).")
    if os.name != "nt":
        os.chmod(exe, 0o755)


def capture_activated_env(exe: Path, root: Path, prefix: Path):
    """Ask micromamba what the environment looks like once activated, using this Python to print it."""
    code = "import os,json,sys;sys.stdout.write('@@ENV@@'+json.dumps(dict(os.environ)))"
    try:
        r = subprocess.run([str(exe), "run", "-r", str(root), "-p", str(prefix), sys.executable, "-c", code],
                           capture_output=True, text=True, timeout=180,
                           env=dict(os.environ, MAMBA_ROOT_PREFIX=str(root)))
        if r.returncode == 0 and "@@ENV@@" in r.stdout:
            return json.loads(r.stdout.split("@@ENV@@", 1)[1])
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def compute_overrides(active: dict, prefix: Path):
    """Keep only what activation changed: PATH entries inside the prefix, plus changed variables."""
    pre = os.path.normcase(str(prefix))
    path_entries, overrides = [], {}
    for k, v in active.items():
        if k.upper() == "PATH":
            path_entries = [e for e in v.split(os.pathsep) if e and os.path.normcase(e).startswith(pre)]
        elif os.environ.get(k) != v and not k.startswith("_") and k.upper() not in ("PS1", "SHLVL", "OLDPWD", "PWD"):
            overrides[k] = v
    return overrides, path_entries


def manual_overrides(prefix: Path):
    """Fallback if activation couldn't be captured: what conda activation sets for GDAL."""
    if os.name == "nt":
        dirs = [prefix / "Library" / "mingw-w64" / "bin", prefix / "Library" / "usr" / "bin",
                prefix / "Library" / "bin", prefix / "Scripts", prefix / "bin", prefix]
        data = prefix / "Library" / "share"
    else:
        dirs = [prefix / "bin"]
        data = prefix / "share"
    overrides = {"CONDA_PREFIX": str(prefix)}
    for var, sub in (("GDAL_DATA", "gdal"), ("PROJ_DATA", "proj"), ("PROJ_LIB", "proj")):
        if (data / sub).exists():
            overrides[var] = str(data / sub)
    return overrides, [str(d) for d in dirs if d.exists()]


def run_setup(app, job: Job):
    P = setup_paths(app.home)
    try:
        plat = mamba_platform()
        if not plat:
            raise SetupError(f"Automatic setup isn't available for {platform.system()} {platform.machine()}. "
                             "Install GDAL yourself (see the top of the script) and restart.")
        try:
            app.home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SetupError(f"Can't create {app.home} ({exc.strerror or exc}). Use --home to pick another folder.")
        free = shutil.disk_usage(app.home).free
        if free < SETUP_FREE_BYTES:
            raise SetupError(f"About {fmt_bytes(SETUP_FREE_BYTES)} of free space is needed in {app.home} "
                             f"({fmt_bytes(free)} free). Free some space or use --home to pick another drive.")
        if not P["exe"].exists():
            job.update(stage="Downloading the installer", percent=0.0)
            archive = app.home / "micromamba.tar.bz2"
            download_file(MAMBA_API.format(plat=plat), archive, job, 0.0, 12.0)
            job.update(stage="Unpacking the installer", percent=12.0)
            extract_micromamba(archive, P["exe"], plat)
            try:
                archive.unlink()
            except OSError:
                pass
        if P["prefix"].exists():  # a half-finished earlier attempt
            shutil.rmtree(P["prefix"], ignore_errors=True)
        job.update(stage="Installing GDAL (a few minutes, one time)", percent=-1.0)
        env = dict(os.environ, MAMBA_ROOT_PREFIX=str(P["root"]))
        cmd = [str(P["exe"]), "create", "-y", "--no-rc", "-r", str(P["root"]), "-p", str(P["prefix"]),
               "-c", "conda-forge", "--override-channels", "libgdal-core"]
        job.add_log("$ " + " ".join(cmd))
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        except OSError as exc:
            raise SetupError(f"Couldn't run the installer ({exc}).")
        job.update(proc=proc)
        if job.cancel_requested and proc.poll() is None:
            proc.terminate()
        reader = threading.Thread(target=pump_lines, args=(proc, job), daemon=True)
        reader.start()
        rc = proc.wait()
        reader.join(timeout=5)
        if job.cancel_requested:
            raise SetupCancelled()
        if rc != 0:
            tail = [ln for ln in job.snapshot()["log"] if not ln.startswith("$ ")][-3:]
            raise SetupError("The GDAL install failed: " + (" | ".join(tail) if tail else f"exit code {rc}"))

        job.update(stage="Checking GDAL", percent=96.0)
        active = capture_activated_env(P["exe"], P["root"], P["prefix"])
        overrides, entries = compute_overrides(active, P["prefix"]) if active else manual_overrides(P["prefix"])
        P["envfile"].write_text(json.dumps({"prefix": str(P["prefix"]), "env": overrides, "path": entries}), encoding="utf-8")
        tools = load_managed_tools(app.home)
        if tools is None:
            raise SetupError("GDAL installed, but its programs wouldn't start. The details below may say why.")
        job.update(stage="Tidying up", percent=98.0)
        try:  # drop the installer's package cache; the environment keeps what it needs
            subprocess.run([str(P["exe"]), "clean", "--all", "--yes", "-r", str(P["root"])],
                           capture_output=True, timeout=300, env=env)
        except (OSError, subprocess.SubprocessError):
            pass
        app.install_tools(tools)
        job.update(state="done", stage="GDAL is ready", percent=100.0, ended=time.time(),
                   result={"version": tools.version, "cog": tools.has_cog})
    except SetupCancelled:
        shutil.rmtree(P["prefix"], ignore_errors=True)
        job.update(state="cancelled", stage="Cancelled", ended=time.time())
    except SetupError as exc:
        job.update(state="error", error=str(exc), ended=time.time())
    except Exception as exc:  # keep the server alive whatever happens
        job.update(state="error", error=f"Unexpected error during setup: {exc}", ended=time.time())


# --------------------------------------------------------------------------- web server

class App:
    def __init__(self, tools, home, out_dir, max_gb, host, token):
        self.home = Path(home)
        self.out_dir = Path(out_dir).expanduser().resolve()
        self.out_dirs = [self.out_dir]
        self.max_gb = max_gb
        self.token = token
        self.job = Job()
        self.setup_job = Job()
        self.strict_host = host in LOOPBACK
        self.lock = threading.Lock()
        self.tools = None
        self.cache = None
        self.catalogue = None  # SurveyCatalogue, set by main()
        self.aus_sources = None  # the AusSeabed source list, read when IMAS first fails
        self._imas_down = None   # (when, why) IMAS's server last refused or failed
        if tools:
            self.install_tools(tools)

    def install_tools(self, tools: Tools):
        with self.lock:
            self.tools = tools
            self.cache = ZoneInfoCache(tools)

    def mark_imas_down(self, reason: str):
        with self.lock:
            self._imas_down = (time.time(), reason)

    def imas_down_recently(self):
        """Why IMAS failed, if it did in the last few minutes (then it isn't asked again yet)."""
        with self.lock:
            if self._imas_down and time.time() - self._imas_down[0] < IMAS_DOWN_FOR:
                return self._imas_down[1]
            return None

    def remember_dir(self, d: Path):
        d = Path(os.path.abspath(d))
        with self.lock:
            if d not in self.out_dirs:
                self.out_dirs.append(d)

    def browse_root(self):
        """None means the whole disk. When the page is reachable over the network it's limited to the home folder."""
        return None if self.strict_host else Path.home()

    def config_json(self) -> str:
        plat = mamba_platform()
        tools = self.tools
        cfg = {
            "zones": [{"key": z["key"], "label": z["label"]} for z in ZONES],
            "maxGb": self.max_gb, "outDir": str(self.out_dir), "citation": CITATION, "doi": DOI_URL,
            "gdalVersion": tools.version if tools else "",
            "crs": [{"key": k, "label": v} for k, v in CRS_LABELS.items()],
            "setup": {"needed": tools is None, "home": str(self.home), "supported": plat is not None},
        }
        return json.dumps(cfg).replace("<", "\\u003c")


class Handler(BaseHTTPRequestHandler):
    server_version = f"BathyPicker/{APP_VERSION}"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    def _send(self, code, body: bytes, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode("utf-8"))

    def _host_ok(self) -> bool:
        if not self.app.strict_host:
            return True
        m = re.match(r"^(\[[^\]]+\]|[^:]+)", self.headers.get("Host", ""))
        return bool(m) and m.group(1).lower() in LOOPBACK

    def _token_ok(self, supplied) -> bool:
        return bool(supplied) and hmac.compare_digest(str(supplied), self.app.token)

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if not self._host_ok():
            return self._json(403, {"error": "Unexpected Host header."})
        if url.path == "/":
            if not self.app.strict_host and not self._token_ok((query.get("t") or [""])[0]):
                return self._json(403, {"error": "Open the URL the script printed, including the ?t= key."})
            page = HTML.replace("__CONFIG__", self.app.config_json()).replace("__TOKEN__", self.app.token)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if url.path == "/licences.txt":
            return self._send(200, licence_text().encode("utf-8"), "text/plain; charset=utf-8")
        if url.path.startswith("/files/"):
            if not self._token_ok((query.get("t") or [""])[0]):
                return self._json(403, {"error": "Missing or wrong key."})
            return self._serve_file(url.path[len("/files/"):])
        if url.path in ("/api/status", "/api/setup/status", "/api/dirs"):
            if not self._token_ok(self.headers.get("X-Token")):
                return self._json(403, {"error": "Missing or wrong key."})
            if url.path == "/api/status":
                return self._json(200, self.app.job.snapshot())
            if url.path == "/api/setup/status":
                snap = self.app.setup_job.snapshot()
                snap["needed"] = self.app.tools is None
                snap["version"] = self.app.tools.version if self.app.tools else ""
                return self._json(200, snap)
            try:
                return self._json(200, list_dirs(self.app, (query.get("path") or [""])[0]))
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
        return self._json(404, {"error": "Not found."})

    def _serve_file(self, name: str):
        name = unquote(name)
        found = None
        if FILE_NAME_RE.match(name):
            with self.app.lock:
                dirs = list(reversed(self.app.out_dirs))
            for d in dirs:
                path = d / name
                try:
                    if path.is_file() and os.path.realpath(path.parent) == os.path.realpath(d):
                        found = path
                        break
                except OSError:
                    continue
        if found is None:
            return self._json(404, {"error": "No such file."})
        size = found.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "image/tiff")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        try:
            with open(found, "rb") as fh:
                while True:
                    block = fh.read(1024 * 1024)
                    if not block:
                        break
                    self.wfile.write(block)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        url = urlparse(self.path)
        if not self._host_ok():
            return self._json(403, {"error": "Unexpected Host header."})
        if not self._token_ok(self.headers.get("X-Token")):
            return self._json(403, {"error": "Missing or wrong key."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length < 0 or length > 65536:
            return self._json(413, {"error": "Request too large."})
        try:
            raw = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(raw, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "Request wasn't valid JSON."})

        if url.path == "/api/cancel":
            return self._json(200, {"cancelled": self.app.job.cancel()})
        if url.path == "/api/setup/cancel":
            return self._json(200, {"cancelled": self.app.setup_job.cancel()})
        if url.path == "/api/setup/start":
            if self.app.tools is not None:
                return self._json(200, {"started": False, "already": True})
            if not self.app.setup_job.start():
                return self._json(409, {"error": "Setup is already running."})
            threading.Thread(target=run_setup, args=(self.app, self.app.setup_job), daemon=True).start()
            return self._json(200, {"started": True})
        if url.path == "/api/mkdir":
            try:
                return self._json(200, {"path": make_dir(self.app, raw.get("parent"), raw.get("name"))})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
        if url.path == "/api/tifbox":
            try:
                if self.app.tools is None:
                    raise NotReady("GDAL isn't set up yet. Use the setup card first.")
                t = resolve_match_tif(raw.get("path"), self.app)
                if t is None:
                    raise ValueError("Type the full path of your GeoTIFF first.")
                return self._json(200, {"bbox": list(tif_bbox(self.app.tools, t)), "name": t.name, "path": str(t)})
            except NotReady as exc:
                return self._json(409, {"error": str(exc)})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
        if url.path not in ("/api/assess", "/api/download"):
            return self._json(404, {"error": "Not found."})
        if raw.get("satellite_only") is True:
            try:
                p = parse_params(raw, self.app)
                plan = sat_only_plan(p, self.app)
            except NotReady as exc:
                return self._json(409, {"error": str(exc)})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            if url.path == "/api/assess":
                return self._json(200, plan)
            if not plan["ok"]:
                return self._json(400, {"error": " ".join(plan["errors"])})
            if not self.app.job.start():
                return self._json(409, {"error": "A build is already running. Wait for it or cancel it first."})
            threading.Thread(target=run_sat_only, args=(self.app, self.app.job, p, plan), daemon=True).start()
            return self._json(200, {"started": True, "filename": plan["filename"]})
        try:
            p = parse_params(raw, self.app)
            plan = assess(p, self.app)
            add_satellite_plan(plan, p)
        except NotReady as exc:
            return self._json(409, {"error": str(exc)})
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        except RuntimeError as exc:
            return self._json(502, {"error": str(exc)})
        if url.path == "/api/assess":
            return self._json(200, plan)
        if not plan["ok"]:
            return self._json(400, {"error": " ".join(plan["errors"])})
        if not self.app.job.start():
            return self._json(409, {"error": "A build is already running. Wait for it or cancel it first."})
        threading.Thread(target=run_build, args=(self.app, self.app.job, p, plan), daemon=True).start()
        return self._json(200, {"started": True, "filename": plan["filename"]})


# --------------------------------------------------------------------------- the page

HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Seafloor GeoTIFF picker</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
:root{
  --paper:#e9f1f3; --paper-2:#dbe7eb; --ink:#10303a; --ink-2:#425f69; --line:#b6cad1;
  --sea:#0a5c6b; --mark:#b3267a; --shoal:#8f5300; --ok:#17674a; --bad:#a1262d;
}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{font:15px/1.45 "Avenir Next","Segoe UI",system-ui,-apple-system,Roboto,sans-serif;color:var(--ink);background:#0b2530}
#map{position:absolute;inset:0}
#panel{position:absolute;z-index:1000;display:flex;flex-direction:column;gap:16px;overflow:auto;padding:16px;
  background:var(--paper);box-shadow:0 8px 28px rgba(8,38,48,.35)}
#panel.collapsed{display:none}
@media (min-width:820px){#panel{left:12px;top:12px;bottom:12px;width:392px;border-radius:10px}.maptoggle{display:none!important}}
@media (max-width:819px){#panel{left:0;right:0;bottom:0;max-height:54vh;border-radius:14px 14px 0 0;padding-bottom:calc(18px + env(safe-area-inset-bottom))}}
h1{font-size:18px;line-height:1.25;margin:0 0 4px;font-weight:650}
h2{font-size:13px;margin:0 0 8px;font-weight:650;color:var(--ink-2)}
dialog h2{font-size:16px;color:var(--ink)}
p{margin:0}
.lede{color:var(--ink-2)}
section{padding-top:14px;border-top:1px solid var(--line)}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.f{display:flex;flex-direction:column;gap:2px;font-size:13px;color:var(--ink-2)}
input[type=number],input[type=text],select{width:100%;height:42px;padding:0 10px;font:inherit;color:var(--ink);background:#fff;border:1px solid var(--line);border-radius:6px;font-variant-numeric:tabular-nums}
button{font:inherit;min-height:44px;padding:0 16px;border-radius:6px;border:1px solid var(--sea);background:transparent;color:var(--sea);font-weight:600;cursor:pointer}
button.primary{background:var(--sea);color:#fff}
button:disabled{opacity:.45;cursor:not-allowed}
:focus-visible{outline:3px solid var(--mark);outline-offset:2px}
.row{display:flex;gap:8px;flex-wrap:wrap}
.row>*{flex:1 1 auto}
.pick{display:flex;gap:8px}
.pick input{flex:1 1 auto;min-width:0}
.pick button{flex:0 0 auto}
.hint{font-size:13px;color:var(--ink-2);margin-top:6px}
.zone{display:flex;align-items:center;gap:10px;min-height:36px}
.zone input{width:18px;height:18px;accent-color:var(--sea)}
.zone .zres{margin-left:auto;color:var(--ink-2);font-size:13px;font-variant-numeric:tabular-nums}
.box{padding:10px 12px;border-radius:6px;background:var(--paper-2);margin-top:10px}
.box.err{background:#f6dcdc;color:var(--bad)}
.box.warn{background:#f4e6cf;color:var(--shoal)}
.box.ok{background:#d7ebe2;color:var(--ok)}
.stale{opacity:.5}
table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
td,th{text-align:left;padding:3px 6px 3px 0;vertical-align:top}
th{color:var(--ink-2);font-weight:600}
progress{width:100%;height:12px;accent-color:var(--sea)}
pre{margin:8px 0 0;max-height:140px;overflow:auto;font-size:12px;white-space:pre-wrap;word-break:break-word;background:#fff;border:1px solid var(--line);border-radius:6px;padding:8px}
footer{font-size:12px;color:var(--ink-2)}
footer a,.box a{color:inherit}
dialog{border:0;border-radius:10px;padding:16px;width:min(520px,92vw);background:var(--paper);color:var(--ink);box-shadow:0 12px 40px rgba(8,38,48,.5)}
dialog::backdrop{background:rgba(8,38,48,.55)}
.dirs{list-style:none;margin:8px 0;padding:0;max-height:34vh;overflow:auto;border:1px solid var(--line);border-radius:6px;background:#fff}
.dirs button{width:100%;min-height:42px;text-align:left;border:0;border-bottom:1px solid var(--line);border-radius:0;color:var(--ink);font-weight:500}
.dirs .empty{padding:10px 12px;color:var(--ink-2)}
.handle{position:absolute;width:26px;height:26px;border:2px solid var(--mark);background:#fff;border-radius:3px;box-shadow:0 0 0 2px rgba(255,255,255,.85);cursor:grab;touch-action:none}
.handle.m{border-radius:50%;background:var(--mark)}
.handle.m::after{content:"";position:absolute;inset:5px;border:2px solid #fff;border-radius:50%}
.tagwrap .tag{position:absolute;transform:translate(-50%,-140%);background:var(--mark);color:#fff;padding:3px 9px;border-radius:3px;font:600 12px/1.3 "Avenir Next","Segoe UI",system-ui,sans-serif;white-space:nowrap;box-shadow:0 1px 4px rgba(0,0,0,.35)}
.layers{margin-top:10px;border:1px solid var(--line);border-radius:6px;background:#fff}
.layers .lt{padding:8px 10px;font-size:13px;color:var(--ink-2);border-bottom:1px solid var(--line)}
.lyr{display:grid;grid-template-columns:auto 1fr auto;gap:4px 8px;align-items:start;padding:8px 10px;border-bottom:1px solid var(--line)}
.lyr:last-child{border-bottom:0}
.lyr.off .ln{color:var(--ink-2)}
.lyr.hi{background:#f2e3ec}
.lyr input{width:18px;height:18px;margin:2px 0 0;accent-color:var(--sea)}
.lyr .ln{font-size:14px;font-weight:600;line-height:1.3}
.lyr .lm{grid-column:2;font-size:12px;color:var(--ink-2);font-variant-numeric:tabular-nums}
.lyr .lnote{grid-column:2/4;font-size:12px;color:var(--shoal)}
.lyr .mv{display:flex;gap:4px}
.lyr .mv button{min-height:30px;width:30px;padding:0;font-size:14px;line-height:1}
.lyr a{font-size:12px;color:var(--ink-2)}
.maptoggle{display:none;min-height:36px;padding:0 12px;background:var(--paper);border:1px solid var(--line);color:var(--ink);border-radius:6px}
@media (max-width:819px){.maptoggle{display:block}}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style>
</head>
<body>
<div id="map" role="application" aria-label="Map for choosing an area"></div>

<div id="panel">
  <div>
    <h1>Seafloor GeoTIFF picker</h1>
    <p class="lede">Drag the box over Australian waters. The script pulls every depth layer for it from IMAS, with any finer original surveys on top, and merges them into one GeoTIFF.</p>
  </div>

  <section id="setup" hidden aria-labelledby="h-setup">
    <h2 id="h-setup">One-time setup</h2>
    <p>GDAL does the merging and it isn't installed here. This script can download its own private copy into <strong id="setup-home"></strong>. That's a few hundred MB once, needs no admin rights, and changes nothing else on this computer.</p>
    <p class="hint">It fetches the installer from micro.mamba.pm and GDAL from conda-forge. Prefer your own install? Install GDAL 3.1 or newer and restart the script.</p>
    <div class="row" style="margin-top:10px">
      <button id="setup-go" type="button" class="primary">Download GDAL</button>
      <button id="setup-cancel" type="button" hidden>Cancel</button>
    </div>
    <progress id="setup-bar" max="100" hidden style="margin-top:10px"></progress>
    <p id="setup-text" class="hint"></p>
    <div id="setup-msg" aria-live="polite"></div>
    <details><summary>Details</summary><pre id="setup-log"></pre></details>
  </section>

  <section aria-labelledby="h-area">
    <h2 id="h-area">Area</h2>
    <div class="grid">
      <label class="f">North<input id="in-n" type="number" step="any" inputmode="decimal"></label>
      <label class="f">South<input id="in-s" type="number" step="any" inputmode="decimal"></label>
      <label class="f">West<input id="in-w" type="number" step="any" inputmode="decimal"></label>
      <label class="f">East<input id="in-e" type="number" step="any" inputmode="decimal"></label>
    </div>
    <div class="row" style="margin-top:10px">
      <button id="fit" type="button">Use what's on screen</button>
      <select id="preset" aria-label="Jump to a place">
        <option value="">Jump to&hellip;</option>
        <option value="148.6,-20.5,149.2,-20.0">Whitsunday Islands</option>
        <option value="152.9,-28.3,153.7,-27.0">Gold Coast and Moreton Bay</option>
        <option value="150.9,-34.4,151.6,-33.5">Sydney coast</option>
        <option value="115.2,-32.4,116.0,-31.6">Perth and Rottnest</option>
        <option value="147.0,-43.4,148.4,-42.6">South-east Tasmania</option>
        <option value="112,-44,154,-10">All of Australia</option>
      </select>
    </div>
    <p class="hint">Corners resize the box. The round handle in the middle moves it.</p>
  </section>

  <section aria-labelledby="h-layers">
    <h2 id="h-layers">Depth layers to merge</h2>
    <div id="zones"></div>
  </section>

  <section aria-labelledby="h-out">
    <h2 id="h-out">Output</h2>
    <div class="grid">
      <label class="f">Detail
        <select id="res">
          <option value="auto">Automatic</option>
          <option value="finest">Full detail</option>
          <option value="0.5">0.5 m</option><option value="1">1 m</option><option value="2">2 m</option><option value="5">5 m</option>
          <option value="10">10 m</option><option value="20">20 m</option><option value="30">30 m</option>
          <option value="50">50 m</option><option value="100">100 m</option><option value="250">250 m</option>
          <option value="500">500 m</option><option value="1000">1 km</option>
        </select>
      </label>
      <label class="f">Coordinates<select id="crs"></select></label>
    </div>
    <div class="f" style="margin-top:10px">
      <label for="outdir">Save to</label>
      <div class="pick"><input id="outdir" type="text" autocomplete="off" spellcheck="false"><button id="browse" type="button">Browse</button></div>
    </div>
    <label class="chk" style="display:flex;gap:8px;align-items:flex-start;margin-top:10px">
      <input id="sat" type="checkbox" style="margin-top:3px">
      <span>Also save a satellite picture of the box (EOX Sentinel-2 cloudless, about 10 m), cut to the same box.
        For laying over the land in AT5 Chart Maker. Small areas only; free for non-commercial use with EOX's credit.</span>
    </label>
    <label class="chk" style="display:flex;gap:8px;align-items:flex-start;margin-top:6px">
      <input id="satonly" type="checkbox" style="margin-top:3px">
      <span>Only the satellite picture, no depths: for a depth GeoTIFF you already have.</span>
    </label>
    <div id="matchrow" class="f" style="margin-top:6px" hidden>
      <label for="matchtif">Your GeoTIFF (optional)</label>
      <div class="pick"><input id="matchtif" type="text" autocomplete="off" spellcheck="false" placeholder="Full path, e.g. C:\Maps\reef.tif"><button id="matchbtn" type="button">Use its area</button></div>
      <p class="hint" id="matchnote">With a GeoTIFF, the picture covers exactly its area and is saved next to it as <i>name</i>_satellite.tif, so AT5 Chart Maker fills it in by itself. Without one, it covers the box on the map and goes in the Save to folder.</p>
    </div>
    <details style="margin-top:10px">
      <summary>More options</summary>
      <label class="f" style="margin-top:8px">Resampling
        <select id="resamp">
          <option value="auto">Automatic</option><option value="near">Nearest</option><option value="average">Average</option>
          <option value="bilinear">Bilinear</option><option value="cubic">Cubic</option>
        </select>
      </label>
    </details>
    <p class="hint">Automatic picks the finest detail that stays under <span id="cap"></span> GB. WGS84 lat/long is what SeaBathy reads. The folder is on the computer running this script.</p>
  </section>

  <section aria-labelledby="h-go">
    <h2 id="h-go">Build</h2>
    <div class="row">
      <button id="check" type="button">Check size</button>
      <button id="build" type="button" class="primary" disabled>Build GeoTIFF</button>
    </div>
    <div id="assess" aria-live="polite"></div>
    <div id="job" hidden>
      <div class="box" style="margin-top:12px">
        <div id="jobtext"></div>
        <progress id="bar" max="100" value="0" style="margin-top:8px"></progress>
        <div class="row" style="margin-top:8px"><button id="cancel" type="button">Cancel</button></div>
        <details><summary>Details</summary><pre id="joblog"></pre></details>
      </div>
    </div>
    <div id="result" aria-live="polite"></div>
  </section>

  <footer>
    <p id="cite"></p>
    <p style="margin-top:6px">Not for navigation. Depths can be old, coarse or wrong. Free software with no warranty, to the extent the law allows. Terms: <a href="https://seabathy.com/terms" target="_blank" rel="noopener">https://seabathy.com/terms</a>. GDAL: <span id="gdalver"></span></p>
    <details id="licences" style="margin-top:6px"><summary>Licences and credits</summary><pre id="lictext"></pre></details>
  </footer>
</div>

<dialog id="picker" aria-labelledby="pk-title">
  <h2 id="pk-title">Choose where to save</h2>
  <p id="pk-path" class="hint" style="word-break:break-all"></p>
  <div class="row" id="pk-roots" style="margin-top:8px"></div>
  <div class="row" style="margin-top:8px"><button id="pk-up" type="button">Up one level</button></div>
  <ul id="pk-list" class="dirs"></ul>
  <div class="pick"><input id="pk-new" type="text" placeholder="New folder name" maxlength="100" aria-label="New folder name"><button id="pk-mk" type="button">Create</button></div>
  <p id="pk-msg" class="hint" role="status"></p>
  <div class="row" style="margin-top:10px"><button id="pk-cancel" type="button">Cancel</button><button id="pk-use" type="button" class="primary">Use this folder</button></div>
</dialog>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
(function () {
  "use strict";
  const CFG = __CONFIG__;
  const TOKEN = "__TOKEN__";
  const $ = (id) => document.getElementById(id);
  const MIN_SPAN = 0.0005;
  const panel = $("panel");
  let toolsReady = !CFG.setup.needed;
  let busy = false;
  let assessedKey = null;

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const sz = (b) => b < 1073741824 ? (b / 1048576 < 10 ? (b / 1048576).toFixed(1) : Math.round(b / 1048576)) + " MB" : (b / 1073741824).toFixed(1) + " GB";
  const note = (cls, text) => el("div", "box " + cls, text);
  function reveal(node) { if (node && node.scrollIntoView) node.scrollIntoView({ block: "nearest" }); }

  async function api(path, body) {
    const opt = { headers: { "X-Token": TOKEN } };
    if (body !== undefined) {
      opt.method = "POST";
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body);
    }
    let res, data = {};
    try { res = await fetch(path, opt); } catch (e) { return { error: "Can't reach the script. Is it still running?" }; }
    try { data = await res.json(); } catch (e) { data = {}; }
    if (!res.ok && !data.error) data.error = "The script answered with HTTP " + res.status + ".";
    return data;
  }
  function refreshButtons() {
    $("check").disabled = busy || !toolsReady;
    $("build").disabled = busy || !toolsReady || !assessedKey;
  }

  // ---------- static bits
  $("cap").textContent = CFG.maxGb;
  $("outdir").value = CFG.outDir;
  $("cite").textContent = "Data: " + CFG.citation;
  $("gdalver").textContent = CFG.gdalVersion || "not installed yet";
  $("setup-home").textContent = CFG.setup.home;
  CFG.crs.forEach((c) => { const o = el("option", "", c.label); o.value = c.key; $("crs").appendChild(o); });
  CFG.zones.forEach((z) => {
    const lab = el("label", "zone");
    const cb = el("input"); cb.type = "checkbox"; cb.value = z.key; cb.checked = true;
    cb.addEventListener("change", markDirty);
    lab.appendChild(cb);
    lab.appendChild(el("span", "", z.label));
    const r = el("span", "zres"); r.dataset.res = z.key; lab.appendChild(r);
    $("zones").appendChild(lab);
  });

  // ---------- licences, read when opened
  $("licences").addEventListener("toggle", () => {
    const out = $("lictext");
    if (!$("licences").open || out.textContent) return;
    out.textContent = "Loading\u2026";
    fetch("licences.txt").then((r) => { if (!r.ok) throw new Error(); return r.text(); })
      .then((t) => { out.textContent = t; })
      .catch(() => { out.textContent = "Couldn't read them here. They are at https://github.com/SeaBathy/BathyPicker"; });
  });

  // ---------- map
  const map = L.map("map", { zoomControl: false, minZoom: 3, maxBounds: [[-68, 60], [2, 180]], maxBoundsViscosity: 1.0 });
  const street = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxZoom: 19, attribution: "&copy; OpenStreetMap contributors" });
  // EOxCloudless by EOX (10 m, CC BY-NC-SA 4.0): free to use with its credit, viewed online only.
  const sat = L.tileLayer("https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2024_3857/default/g/{z}/{y}/{x}.jpg",
    { maxZoom: 19, maxNativeZoom: 14, attribution: 'EOxCloudless <a href="https://cloudless.eox.at">https://cloudless.eox.at</a> by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2024)' });
  // Any other tile map, under your own terms with its provider.
  const own = L.tileLayer("", { maxZoom: 19 });
  const OWN_KEY = "bathypicker-map-link";
  let ownCredit = "";   // shown only while your own map is on screen
  own.on("remove", () => { if (ownCredit) map.attributionControl.removeAttribution(ownCredit); ownCredit = ""; });
  function useOwnLink() {
    let url = "";
    try { url = localStorage.getItem(OWN_KEY) || ""; } catch (e) {}
    const typed = prompt("Your own map link: a tile address with {z}, {x} and {y} in it, from a provider " +
      "whose terms allow your use.", url);
    if (typed === null) return false;
    url = typed.trim();
    if (!/^https?:\/\//i.test(url) || !/\{z\}/.test(url) || !/\{x\}/.test(url) || !/\{y\}/.test(url)) {
      if (url) alert("That link needs to start with http:// or https:// and have {z}, {x} and {y} in it.");
      return false;
    }
    try { localStorage.setItem(OWN_KEY, url); } catch (e) {}
    if (ownCredit) map.attributionControl.removeAttribution(ownCredit);
    ownCredit = "Your map link";
    map.attributionControl.addAttribution(ownCredit);
    own.setUrl(url);
    return true;
  }
  map.fitBounds([[-44, 112], [-10, 154]]);
  sat.addTo(map);
  L.control.zoom({ position: "topright" }).addTo(map);
  L.control.layers({ "Satellite (Sentinel-2)": sat, "Street map": street, "Your own map link\u2026": own }, null, { position: "topright" }).addTo(map);
  map.on("baselayerchange", (e) => {
    // Cancelled or not a link: back to Sentinel-2, once the layer menu has finished handling the click.
    if (e.layer === own && !useOwnLink()) setTimeout(() => { map.removeLayer(own); sat.addTo(map); }, 0);
  });
  const Toggle = L.Control.extend({
    options: { position: "topright" },
    onAdd: function () {
      const b = L.DomUtil.create("button", "maptoggle");
      b.type = "button"; b.textContent = "Panel";
      L.DomEvent.disableClickPropagation(b);
      b.addEventListener("click", () => panel.classList.toggle("collapsed"));
      return b;
    }
  });
  new Toggle().addTo(map);

  // ---------- the box
  let box = { w: 131, s: -28, e: 137, n: -23 };
  const rect = L.rectangle([[box.s, box.w], [box.n, box.e]],
    { color: "#b3267a", weight: 2, fillColor: "#b3267a", fillOpacity: 0.1 }).addTo(map);
  const mk = (cls) => L.marker([0, 0], { draggable: true, keyboard: false,
    icon: L.divIcon({ className: "handle " + cls, iconSize: [26, 26], iconAnchor: [13, 13] }) }).addTo(map);
  const hSW = mk("c"), hSE = mk("c"), hNE = mk("c"), hNW = mk("c"), hMove = mk("m");
  const tag = L.marker([0, 0], { interactive: false, keyboard: false,
    icon: L.divIcon({ className: "tagwrap", html: '<div class="tag"></div>', iconSize: [0, 0] }) }).addTo(map);

  let lastEstimate = "";
  function dims() {
    const mid = (box.s + box.n) / 2;
    return [(box.e - box.w) * 111.32 * Math.cos(mid * Math.PI / 180), (box.n - box.s) * 111.32];
  }
  function refreshTag() {
    const d = dims();
    const fmt = (v) => (v >= 100 ? v.toFixed(0) : v.toFixed(1));
    const node = tag.getElement();
    if (node && node.firstChild) node.firstChild.textContent = fmt(d[0]) + " \u00d7 " + fmt(d[1]) + " km" + lastEstimate;
  }
  function syncInputs(force) {
    [["n", box.n], ["s", box.s], ["w", box.w], ["e", box.e]].forEach(([k, v]) => {
      const input = $("in-" + k);
      if (force || document.activeElement !== input) input.value = v.toFixed(4);
    });
  }
  function place(skip) {
    rect.setBounds([[box.s, box.w], [box.n, box.e]]);
    if (skip !== hSW) hSW.setLatLng([box.s, box.w]);
    if (skip !== hSE) hSE.setLatLng([box.s, box.e]);
    if (skip !== hNE) hNE.setLatLng([box.n, box.e]);
    if (skip !== hNW) hNW.setLatLng([box.n, box.w]);
    if (skip !== hMove) hMove.setLatLng([(box.s + box.n) / 2, (box.w + box.e) / 2]);
    tag.setLatLng([box.n, (box.w + box.e) / 2]);
    refreshTag();
    syncInputs(false);
  }
  function wireCorner(h, fx, fy) {
    h.on("drag", () => {
      const p = h.getLatLng();
      if (fx === "w") box.w = clamp(Math.min(p.lng, box.e - MIN_SPAN), -180, 180); else box.e = clamp(Math.max(p.lng, box.w + MIN_SPAN), -180, 180);
      if (fy === "s") box.s = clamp(Math.min(p.lat, box.n - MIN_SPAN), -90, 90); else box.n = clamp(Math.max(p.lat, box.s + MIN_SPAN), -90, 90);
      place(h); markDirty();
    });
    h.on("dragend", () => place());
  }
  wireCorner(hSW, "w", "s"); wireCorner(hSE, "e", "s"); wireCorner(hNE, "e", "n"); wireCorner(hNW, "w", "n");
  let half = null;
  hMove.on("dragstart", () => { half = { x: (box.e - box.w) / 2, y: (box.n - box.s) / 2 }; });
  hMove.on("drag", () => {
    const c = hMove.getLatLng();
    const cx = clamp(c.lng, -180 + half.x, 180 - half.x), cy = clamp(c.lat, -90 + half.y, 90 - half.y);
    box = { w: cx - half.x, e: cx + half.x, s: cy - half.y, n: cy + half.y };
    place(hMove); markDirty();
  });
  hMove.on("dragend", () => place());

  function visibleBounds(frac) {
    const m = $("map").getBoundingClientRect();
    const open = !panel.classList.contains("collapsed");
    const p = open ? panel.getBoundingClientRect() : null;
    let left = 0, top = 0, right = m.width, bottom = m.height;
    if (p) { if (window.innerWidth >= 820) left = p.right - m.left + 8; else bottom = p.top - m.top - 8; }
    const dx = (right - left) * frac, dy = (bottom - top) * frac;
    const nw = map.containerPointToLatLng([left + dx, top + dy]);
    const se = map.containerPointToLatLng([right - dx, bottom - dy]);
    return { w: clamp(nw.lng, -180, 180), n: clamp(nw.lat, -90, 90), e: clamp(se.lng, -180, 180), s: clamp(se.lat, -90, 90) };
  }
  $("fit").addEventListener("click", () => { box = visibleBounds(0.12); place(); markDirty(); });

  ["n", "s", "w", "e"].forEach((k) => $("in-" + k).addEventListener("change", () => {
    const v = {}; let good = true;
    ["n", "s", "w", "e"].forEach((q) => { const raw = $("in-" + q).value; v[q] = Number(raw); if (raw === "" || !Number.isFinite(v[q])) good = false; });
    if (!good) { syncInputs(true); return; }
    if (!(v.w < v.e && v.s < v.n)) { alert("West must be less than east, and south less than north."); syncInputs(true); return; }
    box = v; place(); markDirty();
    map.fitBounds(rect.getBounds().pad(0.35));
  }));
  $("preset").addEventListener("change", () => {
    const val = $("preset").value; if (!val) return;
    const [w, s, e, n] = val.split(",").map(Number);
    box = { w, s, e, n }; place(); markDirty();
    map.fitBounds(rect.getBounds().pad(0.25));
    $("preset").value = "";
  });
  ["res", "crs", "resamp", "outdir", "sat", "matchtif"].forEach((id) => $(id).addEventListener("change", markDirty));
  $("satonly").addEventListener("change", () => {
    $("matchrow").hidden = !$("satonly").checked;
    if ($("satonly").checked) $("sat").checked = true;
    $("sat").disabled = $("satonly").checked;
    markDirty();
  });
  $("matchbtn").addEventListener("click", async () => {
    const path = $("matchtif").value.trim();
    const r = await api("/api/tifbox", { path: path });
    if (r.error) { alert(r.error); return; }
    $("matchtif").value = r.path;
    box = { w: r.bbox[0], s: r.bbox[1], e: r.bbox[2], n: r.bbox[3] }; place(); markDirty();
    map.fitBounds(rect.getBounds().pad(0.25));
  });

  // ---------- save-to folder chooser
  let pk = null;
  async function loadDir(path) {
    const d = await api("/api/dirs?path=" + encodeURIComponent(path || ""));
    if (d.error) { $("pk-msg").textContent = d.error; return; }
    pk = d;
    $("pk-path").textContent = d.path;
    $("pk-msg").textContent = d.writable ? (d.truncated ? "Only the first 500 folders are shown." : "") : "This folder is read-only. Pick another one.";
    $("pk-up").hidden = !d.parent;
    $("pk-up").disabled = !d.parent;
    $("pk-roots").textContent = "";
    (d.roots || []).forEach((r) => { const b = el("button", "", r); b.type = "button"; b.addEventListener("click", () => loadDir(r)); $("pk-roots").appendChild(b); });
    const list = $("pk-list"); list.textContent = "";
    if (!d.dirs.length) list.appendChild(el("li", "empty", "No folders here. Create one below, or use this folder."));
    d.dirs.forEach((f) => {
      const li = el("li"); const b = el("button", "", "\ud83d\udcc1  " + f.name); b.type = "button";
      b.addEventListener("click", () => loadDir(f.path)); li.appendChild(b); list.appendChild(li);
    });
    $("pk-use").disabled = !d.writable;
  }
  $("browse").addEventListener("click", async () => { $("pk-new").value = ""; await loadDir($("outdir").value); $("picker").showModal(); });
  $("pk-up").addEventListener("click", () => { if (pk && pk.parent) loadDir(pk.parent); });
  $("pk-cancel").addEventListener("click", () => $("picker").close());
  $("pk-use").addEventListener("click", () => { if (pk) { $("outdir").value = pk.path; markDirty(); } $("picker").close(); });
  $("pk-mk").addEventListener("click", async () => {
    const name = $("pk-new").value.trim(); if (!name || !pk) return;
    const r = await api("/api/mkdir", { parent: pk.path, name: name });
    if (r.error) { $("pk-msg").textContent = r.error; return; }
    $("pk-new").value = ""; loadDir(r.path);
  });

  // ---------- assess
  // Original surveys: a layer list, the top of the list wins where they overlap. (This sits after
  // the "assess" marker on purpose: android/tools/make_page.py cuts everything above it up to the
  // folder chooser.) The phone app sends the same list, so it shows there too.
  const PREFS_KEY = "bathypicker-survey-prefs", ORDER_KEY = "bathypicker-survey-order";
  function loadJson(key, fallback) { try { const v = JSON.parse(localStorage.getItem(key) || "null"); return v || fallback; } catch (e) { return fallback; } }
  function saveJson(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch (e) {} }
  let surveyPrefs = loadJson(PREFS_KEY, {});   // only what the user changed: id -> on/off
  let surveyOrder = loadJson(ORDER_KEY, []);   // ids, top first, once the user has reordered
  let baseOn = true;
  const BLEND_KEY = "bathypicker-blend";
  let blendOn = loadJson(BLEND_KEY, "on") !== "off";
  const outlines = L.layerGroup().addTo(map);
  const outlineOf = {};
  function lyrStyle(on, hi) {
    return { color: on ? "#0a5c6b" : "#6d8790", weight: hi ? 3 : 1.5, dashArray: on ? null : "4 4",
             fillColor: on ? "#0a5c6b" : "#6d8790", fillOpacity: hi ? 0.3 : (on ? 0.12 : 0.04) };
  }
  function drawOutlines(rows) {
    outlines.clearLayers();
    Object.keys(outlineOf).forEach((k) => delete outlineOf[k]);
    rows.slice().reverse().forEach((s) => {
      const g = L.featureGroup();
      (s.cells || []).forEach((c) => L.rectangle([[c[1], c[0]], [c[3], c[2]]], lyrStyle(s.on, false)).addTo(g));
      g.bindTooltip(s.name + " (" + s.res_m + " m)", { sticky: true });
      g.addTo(outlines);
      outlineOf[s.id] = g;
    });
  }
  function highlight(id, on, state) {
    const g = outlineOf[id];
    if (g) { g.setStyle(lyrStyle(on, state)); if (state) g.bringToFront(); }
  }
  function rerun() { markDirty(); $("check").click(); }
  function moveSurvey(rows, i, d) {
    const ids = rows.map((r) => r.id);
    const j = i + d;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    surveyOrder = ids.concat(surveyOrder.filter((x) => !ids.includes(x)));
    saveJson(ORDER_KEY, surveyOrder);
    rerun();
  }
  function renderSurveys(a, out) {
    const rows = a.surveys || [];
    drawOutlines(rows);
    if (!rows.length) return;
    const wrap = el("div", "layers");
    wrap.appendChild(el("div", "lt", "Original surveys in this box. The top of the list wins where they overlap. " +
      "Untick any you don't want; the arrows change the order."));
    rows.forEach((s, i) => {
      const row = el("div", "lyr" + (s.on ? "" : " off"));
      const cb = el("input"); cb.type = "checkbox"; cb.checked = s.on; cb.disabled = !s.usable || busy;
      cb.setAttribute("aria-label", "Use " + s.name);
      cb.addEventListener("change", () => {
        if (cb.checked === s.default_on) delete surveyPrefs[s.id]; else surveyPrefs[s.id] = cb.checked;
        saveJson(PREFS_KEY, surveyPrefs);
        rerun();
      });
      row.appendChild(cb);
      row.appendChild(el("div", "ln", s.name + (s.year && !s.name.includes(String(s.year)) ? " " + s.year : "")));
      const mv = el("div", "mv");
      [["↑", -1, "Move up"], ["↓", 1, "Move down"]].forEach(([t, d, lab]) => {
        const b = el("button", "", t); b.type = "button"; b.title = lab; b.setAttribute("aria-label", lab + ": " + s.name);
        b.disabled = busy || (i + d < 0) || (i + d >= rows.length);
        b.addEventListener("click", () => moveSurvey(rows, i, d));
        mv.appendChild(b);
      });
      row.appendChild(mv);
      const bits = [s.res_m + " m", "up to " + Math.round(s.cover_pct) + "% of box", "reads ~" + sz(s.read_bytes)];
      if (s.shift_m) bits.push("shifted " + (s.shift_m > 0 ? "+" : "") + s.shift_m + " m");
      if (s.coarser) bits.push("coarser than IMAS here");
      const meta = el("div", "lm", bits.join(" · ") + " · ");
      const rep = el("a", "", "report a problem");
      rep.href = (a.catalogue && a.catalogue.report_url || "") + "?title=" + encodeURIComponent("Survey: " + s.name + " (" + s.res_m + " m)") +
        "&body=" + encodeURIComponent("Survey id: " + s.id + "\nBox: " + (a.bbox || [box.w, box.s, box.e, box.n]).map((v) => v.toFixed(4)).join(", ") + "\n\nWhat looks wrong:\n");
      rep.target = "_blank"; rep.rel = "noopener";
      meta.appendChild(rep);
      row.appendChild(meta);
      if (s.note) row.appendChild(el("div", "lnote", s.note));
      if (!s.usable) row.appendChild(el("div", "lnote", s.unusable_note || "Needs GDAL 3.7 or newer."));
      row.addEventListener("mouseenter", () => { row.classList.add("hi"); highlight(s.id, s.on, true); });
      row.addEventListener("mouseleave", () => { row.classList.remove("hi"); highlight(s.id, s.on, false); });
      wrap.appendChild(row);
    });
    const base = el("div", "lyr" + (baseOn ? "" : " off"));
    const bcb = el("input"); bcb.type = "checkbox"; bcb.checked = baseOn; bcb.disabled = busy;
    bcb.setAttribute("aria-label", "Use the IMAS composite underneath");
    bcb.addEventListener("change", () => { baseOn = bcb.checked; rerun(); });
    base.appendChild(bcb);
    base.appendChild(el("div", "ln", "IMAS composite (underneath)"));
    base.appendChild(el("div"));
    base.appendChild(el("div", "lm", (a.imas_res_m ? a.imas_res_m + " m" : "") + " · fills everywhere the surveys don't. Untick for surveys only."));
    wrap.appendChild(base);
    if (baseOn) {
      const bl = el("div", "lyr" + (blendOn ? "" : " off"));
      const lcb = el("input"); lcb.type = "checkbox"; lcb.checked = blendOn; lcb.disabled = busy;
      lcb.setAttribute("aria-label", "Blend survey edges into the layer underneath");
      lcb.addEventListener("change", () => { blendOn = lcb.checked; saveJson(BLEND_KEY, blendOn ? "on" : "off"); rerun(); });
      bl.appendChild(lcb);
      bl.appendChild(el("div", "ln", "Blend survey edges"));
      bl.appendChild(el("div"));
      bl.appendChild(el("div", "lm", "Fades each survey in from what's underneath over 200\u2013500 m at its edges and gaps, " +
        "so there's no step. Further in, the survey is used exactly. Untick for hard edges."));
      wrap.appendChild(bl);
    }
    out.appendChild(wrap);
  }

  function payload() {
    return {
      bbox: [box.w, box.s, box.e, box.n],
      zones: Array.from(document.querySelectorAll("#zones input:checked")).map((c) => c.value),
      crs: $("crs").value, resolution: $("res").value, resampling: $("resamp").value, out_dir: $("outdir").value.trim(),
      base: baseOn, survey_prefs: surveyPrefs, survey_order: surveyOrder, blend: blendOn, satellite: $("sat").checked,
      satellite_only: $("satonly").checked, match_tif: $("satonly").checked ? $("matchtif").value.trim() : ""
    };
  }
  function markDirty() {
    assessedKey = null;
    $("assess").classList.add("stale");
    lastEstimate = ""; refreshTag(); refreshButtons();
  }
  function renderAssess(a, body) {
    const out = $("assess");
    out.textContent = ""; out.classList.remove("stale");
    if (a.error) { out.appendChild(note("err", a.error)); reveal(out.lastElementChild); return; }
    (a.zones || []).forEach((z) => {
      const s = document.querySelector('[data-res="' + z.key + '"]');
      if (s) s.textContent = z.covered ? (z.native_res_m + " m") : "no coverage";
    });
    if (!a.satellite_only) renderSurveys(a, out);
    if (a.satellite_only && a.satellite) {
      const t = el("table");
      const add = (k, v) => { const tr = el("tr"); tr.appendChild(el("th", "", k)); tr.appendChild(el("td", "", v)); t.appendChild(tr); };
      add("Box", a.box_km[0] + " \u00d7 " + a.box_km[1] + " km");
      add("Satellite", "EOX Sentinel-2 cloudless, " + a.satellite.res_m + " m, " + a.satellite.px[0].toLocaleString() + " \u00d7 " +
        a.satellite.px[1].toLocaleString() + " pixels (" + a.satellite.tiles.toLocaleString() + " pieces)");
      add("Save as", a.out_path);
      if (a.match_note) add("Note", a.match_note);
      const b = el("div", "box"); b.appendChild(t); out.appendChild(b);
      lastEstimate = ""; refreshTag();
    }
    if (a.res_m) {
      const t = el("table");
      const add = (k, v) => { const tr = el("tr"); tr.appendChild(el("th", "", k)); tr.appendChild(el("td", "", v)); t.appendChild(tr); };
      add("Box", a.box_km[0] + " \u00d7 " + a.box_km[1] + " km");
      add("Detail", a.res_m + " m. " + a.res_note);
      add("Output", a.output_px[0].toLocaleString() + " \u00d7 " + a.output_px[1].toLocaleString() + " pixels, " + a.crs_label);
      add("Size", "up to " + sz(a.est_bytes) + " uncompressed. The finished file is usually 2\u20134\u00d7 smaller.");
      add("Format", a.format);
      if (a.satellite) add("Satellite", "EOX Sentinel-2 cloudless, " + a.satellite.res_m + " m, " +
        a.satellite.px[0].toLocaleString() + " \u00d7 " + a.satellite.px[1].toLocaleString() + " pixels (" + a.satellite.tiles.toLocaleString() + " pieces), saved next to the depths");
      add("Save in", a.out_dir);
      const b = el("div", "box"); b.appendChild(t); out.appendChild(b);
      lastEstimate = " \u00b7 \u2264 " + sz(a.est_bytes); refreshTag();
    }
    (a.errors || []).forEach((m) => out.appendChild(note("err", m)));
    (a.warnings || []).forEach((m) => out.appendChild(note("warn", m)));
    if (a.ok) assessedKey = JSON.stringify(body);
    refreshButtons();
    reveal(out.lastElementChild);
  }
  $("check").addEventListener("click", async () => {
    const body = payload();
    $("check").disabled = true; $("check").textContent = "Checking\u2026";
    const a = await api("/api/assess", body);
    $("check").textContent = "Check size";
    renderAssess(a, body);
  });

  // ---------- build
  let timer = null, lastState = "idle";
  function showJob(s) {
    const jobBox = $("job"), res = $("result");
    const changed = s.state !== lastState; lastState = s.state;
    if (s.state === "idle") { jobBox.hidden = true; return; }
    if (s.state === "running") {
      jobBox.hidden = false; res.textContent = "";
      $("jobtext").textContent = s.stage + " \u2014 " + Math.round(s.percent) + "%" + (s.passes > 1 ? " (pass " + s.passes + ", the GeoTIFF is being finished)" : "") + ", " + Math.round(s.elapsed) + " s";
      $("bar").value = s.percent;
      $("joblog").textContent = (s.log || []).join("\n");
      $("cancel").disabled = false;
      busy = true; refreshButtons();
      if (changed) reveal(jobBox);
      return;
    }
    jobBox.hidden = true; busy = false;
    res.textContent = "";
    if (s.state === "error") { res.appendChild(note("err", s.error || "The build failed.")); const d = el("details"); d.appendChild(el("summary", "", "Details")); d.appendChild(el("pre", "", (s.log || []).join("\n"))); res.appendChild(d); }
    else if (s.state === "cancelled") { res.appendChild(note("warn", "Cancelled. Nothing was saved.")); }
    else if (s.state === "done" && s.result) {
      const r = s.result, b = el("div", "box ok");
      b.appendChild(el("p", "", "Saved " + r.name + " (" + sz(r.bytes) + ")"));
      const t = el("table"); t.style.marginTop = "6px";
      const add = (k, v) => { const tr = el("tr"); tr.appendChild(el("th", "", k)); tr.appendChild(el("td", "", v)); t.appendChild(tr); };
      add("Where", r.path);
      if (r.size_px) add("Size", r.size_px[0].toLocaleString() + " \u00d7 " + r.size_px[1].toLocaleString() + " px at " + r.res_m + " m");
      if (r.min !== null && r.max !== null) add("Values", r.min.toFixed(1) + " to " + r.max.toFixed(1));
      if (r.valid_percent !== null) add("Has data", r.valid_percent.toFixed(0) + "% of the box");
      if (r.surveys_used && r.surveys_used.length) add("Surveys", r.surveys_used.join(", "));
      if (r.sources_path) add("Credits", r.sources_path);
      if (r.satellite) add("Satellite", r.satellite.error ? "Not saved: " + r.satellite.error :
        r.satellite.path + " (" + sz(r.satellite.bytes) + ")");
      const lm = r.land || (r.satellite && r.satellite.land);
      if (lm) add("Land map", lm.error ? "Not saved: " + lm.error : lm.path + " (" + lm.from + ")");
      b.appendChild(t);
      if (r.valid_percent !== null && r.valid_percent < 1) b.appendChild(el("p", "", "Almost all of this box is empty. It may be land or outside Australian waters."));
      const dl = el("a", "", "Save a copy to this device");
      dl.href = "/files/" + encodeURIComponent(r.name) + "?t=" + encodeURIComponent(TOKEN); dl.setAttribute("download", r.name);
      dl.style.display = "inline-block"; dl.style.marginTop = "8px";
      b.appendChild(dl);
      b.appendChild(el("p", "", "In SeaBathy, import it by browsing to the folder under This device, not Recent."));
      res.appendChild(b);
    }
    refreshButtons();
    if (changed) reveal(res.lastElementChild);
  }
  async function poll() {
    const s = await api("/api/status");
    if (s.error) { $("result").textContent = ""; $("result").appendChild(note("err", s.error)); stopPolling(); busy = false; refreshButtons(); return; }
    showJob(s);
    if (s.state !== "running") stopPolling();
  }
  function stopPolling() { if (timer) { clearInterval(timer); timer = null; } }
  function startPolling() { stopPolling(); poll(); timer = setInterval(poll, 1500); }

  $("build").addEventListener("click", async () => {
    const body = payload();
    if (!assessedKey || assessedKey !== JSON.stringify(body)) { markDirty(); return; }
    busy = true; refreshButtons();
    const r = await api("/api/download", body);
    if (r.error) { busy = false; refreshButtons(); $("result").textContent = ""; $("result").appendChild(note("err", r.error)); return; }
    startPolling();
  });
  $("cancel").addEventListener("click", async () => { $("cancel").disabled = true; await api("/api/cancel", {}); });

  // ---------- one-time GDAL setup
  let stimer = null;
  function renderSetup(s) {
    const run = s.state === "running";
    $("setup-go").disabled = run;
    $("setup-cancel").hidden = !run; $("setup-cancel").disabled = false;
    const bar = $("setup-bar"); bar.hidden = !run;
    if (s.percent < 0) bar.removeAttribute("value"); else bar.value = s.percent;
    $("setup-text").textContent = run ? s.stage + (s.percent >= 0 ? " \u2014 " + Math.round(s.percent) + "%" : "") + ", " + Math.round(s.elapsed) + " s" : "";
    $("setup-log").textContent = (s.log || []).join("\n");
    const msg = $("setup-msg"); msg.textContent = "";
    if (s.state === "error") msg.appendChild(note("err", s.error || "Setup failed."));
    if (s.state === "cancelled") msg.appendChild(note("warn", "Setup cancelled."));
    if (s.state === "done" || s.needed === false) {
      toolsReady = true; $("setup").hidden = true; busy = false;
      $("gdalver").textContent = s.version || (s.result && s.result.version) || "ready";
      refreshButtons();
    } else {
      busy = run; refreshButtons();
    }
  }
  async function pollSetup() {
    const s = await api("/api/setup/status");
    if (s.error) { $("setup-msg").textContent = ""; $("setup-msg").appendChild(note("err", s.error)); stopSetupPolling(); return; }
    renderSetup(s);
    if (s.state !== "running") stopSetupPolling();
  }
  function stopSetupPolling() { if (stimer) { clearInterval(stimer); stimer = null; } }
  function startSetupPolling() { stopSetupPolling(); pollSetup(); stimer = setInterval(pollSetup, 1500); }
  $("setup-go").addEventListener("click", async () => {
    $("setup-go").disabled = true;
    const r = await api("/api/setup/start", {});
    if (r.error) { $("setup-msg").textContent = ""; $("setup-msg").appendChild(note("err", r.error)); $("setup-go").disabled = false; return; }
    startSetupPolling();
  });
  $("setup-cancel").addEventListener("click", async () => { $("setup-cancel").disabled = true; await api("/api/setup/cancel", {}); });
  if (CFG.setup.needed) {
    $("setup").hidden = false;
    if (!CFG.setup.supported) {
      $("setup-go").hidden = true;
      $("setup-msg").appendChild(note("warn", "Automatic setup isn't available for this computer. Install GDAL 3.1 or newer yourself (see the top of the script), then restart it."));
    }
    api("/api/setup/status").then((s) => { if (s && s.state === "running") startSetupPolling(); });
  }

  place(); syncInputs(true); refreshButtons();
  api("/api/status").then((s) => { if (s && s.state === "running") startPolling(); else if (s && s.state && s.state !== "idle") showJob(s); });
})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------- modes

INSTALL_HELP = (
    "GDAL command-line tools (gdalinfo, gdalwarp) were not found.\n"
    "  Easiest: run  python3 bathy_picker.py --setup  and it downloads a private copy for you.\n"
    "  Or install it yourself:\n"
    "    Ubuntu/Debian:  sudo apt install gdal-bin\n"
    "    macOS:          brew install gdal\n"
    "    Windows:        install QGIS or OSGeo4W, then run this from the OSGeo4W Shell\n"
    "    conda:          conda install -c conda-forge gdal\n"
    "  Or point at them with --gdal-bin /path/to/folder"
)


def run_check(tools: Tools) -> int:
    print(f"GDAL tools : {tools.gdalwarp}{'  (private copy downloaded by this script)' if tools.managed else ''}")
    print(f"Version    : {tools.version or 'unknown'}")
    print(f"COG driver : {'yes' if tools.has_cog else 'NO - output will be a tiled GeoTIFF without overviews (GDAL 3.1+ has COG)'}")
    zone = ZONES[-1]  # the smallest file, header read only
    print(f"IMAS server: reading the header of {zone['file']} ...")
    try:
        info = read_zone_info(tools, zone)
    except RuntimeError as exc:
        print("FAILED     : " + str(exc))
        down = imas_down_reason(getattr(exc, "detail", ""))
        if down:
            code, why = http_probe(AUS_PING_URL)
            ok = code is not None and code < 400
            print(f"AusSeabed  : {'OK, so builds are put together from AusSeabed instead' if ok else 'FAILED (' + why + ')'}"
                  f" (IMAS's server: {down})")
        return 1
    print(f"OK         : {info['size'][0]} x {info['size'][1]} px, {info['px_m']:.0f} m pixels, {info['crs'] or 'CRS unknown'}")
    return 0


def run_setup_cli(app: App, assume_yes: bool) -> int:
    plat = mamba_platform()
    print("GDAL (the tool that merges the depth layers) wasn't found.")
    if not plat:
        print(INSTALL_HELP)
        return 2
    print(f"This script can download its own private copy into:\n  {app.home}")
    print("It is a few hundred MB, needs about 1.5 GB free while installing, and changes nothing else on this computer.")
    print("Sources: the micromamba installer from micro.mamba.pm, then GDAL from conda-forge.")
    if not assume_yes and input("Download it now? [y/N] ").strip().lower() not in ("y", "yes"):
        print(INSTALL_HELP)
        return 1
    job = app.setup_job
    job.start()
    worker = threading.Thread(target=run_setup, args=(app, job), daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            s = job.snapshot()
            pct = "" if s["percent"] < 0 else f" {s['percent']:.0f}%"
            print(f"\r{s['stage']}{pct} ({int(s['elapsed'])} s)        ", end="", flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        job.cancel()
        worker.join(timeout=15)
        print("\nCancelled.")
        return 1
    s = job.snapshot()
    print()
    if s["state"] == "done":
        print("GDAL ready: " + s["result"]["version"])
        return 0
    print("Setup failed: " + (s["error"] or s["state"]))
    return 1


def run_sat_only_cli(args, app: App) -> int:
    """--satellite-only (the --bbox box) or --satellite-for <GeoTIFF> (its area, saved next to it)."""
    raw = {"bbox": args.bbox or [0, 0, 1, 1], "satellite_only": True, "satellite": True,
           "match_tif": args.satellite_for or "", "out_dir": args.out}
    try:
        p = parse_params(raw, app)
        plan = sat_only_plan(p, app)
    except (ValueError, RuntimeError, NotReady) as exc:
        print("Error: " + str(exc))
        return 2
    w, s, e, n = p["bbox"]
    print(f"Box        : {w:.5f} {s:.5f} {e:.5f} {n:.5f} ({plan['box_km'][0]} x {plan['box_km'][1]} km)")
    if plan["satellite"]:
        sp = plan["satellite"]
        print(f"Satellite  : EOX Sentinel-2 cloudless, {sp['res_m']:g} m, {sp['px'][0]} x {sp['px'][1]} px ({sp['tiles']} pieces)")
    print(f"Save as    : {plan['out_path']}")
    for msg in plan["warnings"]:
        print("Note       : " + msg)
    for msg in plan["errors"]:
        print("Error      : " + msg)
    if not plan["ok"]:
        return 2
    try:
        answer = "y" if args.yes else input("Download it? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("Cancelled.")
        return 1
    job = app.job
    job.start()
    worker = threading.Thread(target=run_sat_only, args=(app, job, p, plan), daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            snap = job.snapshot()
            print(f"\r{snap['stage']}: {snap['percent']:.0f}%  ", end="", flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        job.cancel()
        worker.join(timeout=10)
        print("\nCancelled.")
        return 1
    snap = job.snapshot()
    print()
    if snap["state"] == "done":
        r = snap["result"]
        print(f"Saved {r['path']} ({fmt_bytes(r['bytes'])})")
        lm = r.get("land") or {}
        if lm:
            print(f"Land map {lm['path']} ({lm['from']})" if "path" in lm else f"Land map not saved: {lm.get('error')}")
        if r.get("sources_path"):
            print(f"Credits {r['sources_path']}")
        return 0
    print("Failed: " + (snap["error"] or snap["state"]))
    return 1


def run_cli(args, app: App) -> int:
    zones = "all" if args.zones == "all" else [z.strip() for z in args.zones.split(",") if z.strip()]
    raw = {"bbox": args.bbox, "zones": zones, "crs": args.crs, "resolution": args.res,
           "resampling": args.resampling, "out_dir": args.out, "base": not args.no_base, "blend": not args.no_blend,
           "satellite": args.satellite}
    if args.surveys in ("default", "none"):
        raw["surveys"] = args.surveys
    else:  # a list of survey ids: just those, in this order (first wins)
        ids = [v.strip() for v in args.surveys.split(",") if v.strip()]
        known = [s["id"] for s in (app.catalogue.surveys if app.catalogue else [])]
        raw["survey_prefs"] = dict({k: False for k in known}, **{k: True for k in ids})
        raw["survey_order"] = ids
    try:
        p = parse_params(raw, app)
        plan = assess(p, app)
        add_satellite_plan(plan, p)
    except (ValueError, RuntimeError, NotReady) as exc:
        print("Error: " + str(exc))
        return 2
    print(f"Box        : {plan.get('box_km', ['?', '?'])[0]} x {plan.get('box_km', ['?', '?'])[1]} km")
    for z in plan["zones"]:
        print(f"  {z['label']:<24} {z['native_res_m']:>8} m  {'' if z['covered'] else '(no coverage)'}")
    if plan.get("surveys"):
        print("Surveys    : (top wins; * = used)")
        for s in plan["surveys"]:
            extra = f"shift {s['shift_m']:+g} m" if s["shift_m"] else ""
            print(f"  {'*' if s['on'] else ' '} {s['id']:<52} {s['res_m']:>5g} m  {s['cover_pct']:>5.1f}% of box  "
                  f"~{fmt_bytes(s['read_bytes'])} read  {extra}{'  ' + s['note'] if s['note'] else ''}")
    if "res_m" in plan:
        print(f"Detail     : {plan['res_m']:g} m. {plan['res_note']}")
        print(f"Output     : {plan['output_px'][0]} x {plan['output_px'][1]} px, up to {fmt_bytes(plan['est_bytes'])} uncompressed ({plan['format']})")
        print(f"Save in    : {plan['out_dir']}")
    if plan.get("satellite"):
        sp = plan["satellite"]
        print(f"Satellite  : EOX Sentinel-2 cloudless, {sp['res_m']:g} m, {sp['px'][0]} x {sp['px'][1]} px ({sp['tiles']} pieces)")
    for msg in plan["warnings"]:
        print("Note       : " + msg)
    for msg in plan["errors"]:
        print("Error      : " + msg)
    if not plan["ok"]:
        return 2
    try:
        answer = "y" if args.yes else input("Build it? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("Cancelled.")
        return 1
    job = app.job
    job.start()
    worker = threading.Thread(target=run_build, args=(app, job, p, plan), daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            snap = job.snapshot()
            print(f"\r{snap['stage']}: {snap['percent']:.0f}%  ", end="", flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        job.cancel()
        worker.join(timeout=10)
        print("\nCancelled.")
        return 1
    snap = job.snapshot()
    print()
    if snap["state"] == "done":
        r = snap["result"]
        print(f"Saved {r['path']} ({fmt_bytes(r['bytes'])})")
        lm = r.get("land") or {}
        if lm:
            print(f"Land map {lm['path']} ({lm['from']})" if "path" in lm else f"Land map not saved: {lm.get('error')}")
        if r.get("sources_path"):
            print(f"Credits {r['sources_path']}")
        sat = r.get("satellite")
        if sat:
            print(f"Satellite {sat['path']} ({fmt_bytes(sat['bytes'])})" if "error" not in sat else f"Satellite picture not saved: {sat['error']}")
            lm = sat.get("land") or {}
            if lm:
                print(f"Land map {lm['path']} ({lm['from']})" if "path" in lm else f"Land map not saved: {lm.get('error')}")
        if r["min"] is not None:
            print(f"Values {r['min']:.1f} to {r['max']:.1f}" + (f", data in {r['valid_percent']:.0f}% of the box" if r["valid_percent"] is not None else ""))
        return 0
    print("Failed: " + (snap["error"] or snap["state"]))
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pick an area of Australia and build one seafloor-depth GeoTIFF from the IMAS bathymetry composite.")
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (use 0.0.0.0 to reach it from a phone)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--out", default=None, help="default folder for finished GeoTIFFs (you can change it in the page). Default: ~/bathy_exports")
    ap.add_argument("--max-gb", type=float, default=DEFAULT_MAX_GB, help="refuse outputs bigger than this (uncompressed estimate)")
    ap.add_argument("--gdal-bin", help="folder containing gdalinfo and gdalwarp")
    ap.add_argument("--home", help="where the private GDAL copy is kept (default: %s)" % default_home())
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--setup", action="store_true", help="download GDAL if it's missing, then exit")
    ap.add_argument("--check", action="store_true", help="test GDAL and the IMAS server, then exit")
    ap.add_argument("--bbox", nargs=4, type=float, metavar=("WEST", "SOUTH", "EAST", "NORTH"), help="skip the map and build this box")
    ap.add_argument("--zones", default="all", help="comma-separated zone keys (default all): " + ",".join(z["key"] for z in ZONES))
    ap.add_argument("--crs", choices=list(CRS_CODES), default="wgs84")
    ap.add_argument("--res", default="auto", help="auto, finest, or metres")
    ap.add_argument("--resampling", choices=RESAMPLING, default="auto")
    ap.add_argument("--surveys", default="default",
                    help="with --bbox: default (the usual picks), none, or survey ids separated by commas (first wins)")
    ap.add_argument("--no-base", action="store_true", help="with --bbox: leave out the IMAS composite (surveys only)")
    ap.add_argument("--no-blend", action="store_true",
                    help="with --bbox: don't blend survey edges into IMAS (keep hard edges; needs GDAL 3.11+ to blend)")
    ap.add_argument("--satellite", action="store_true",
                    help="with --bbox: also save EOX's Sentinel-2 cloudless picture of the box (small areas only)")
    ap.add_argument("--satellite-only", action="store_true",
                    help="with --bbox: only the satellite picture of the box, no depths")
    ap.add_argument("--satellite-for", metavar="GEOTIFF",
                    help="only the satellite picture for a depth GeoTIFF you already have: its area, saved next to it "
                         "as <name>_satellite.tif (where AT5 Chart Maker finds it)")
    ap.add_argument("--catalogue", help="use this surveys.json instead of the online list (testing)")
    ap.add_argument("--yes", action="store_true", help="don't ask for confirmation (with --bbox or --setup)")
    ap.add_argument("--licences", action="store_true", help="print BathyPicker's licence and every notice, then exit")
    args = ap.parse_args(argv)

    if args.licences:
        sys.stdout.buffer.write(licence_text().encode("utf-8"))
        sys.stdout.flush()
        return 0

    home = Path(args.home).expanduser() if args.home else default_home()
    tools = find_tools(args.gdal_bin, home)
    out = args.out or str(Path.home() / "bathy_exports")
    token = secrets.token_urlsafe(18)
    app = App(tools, home, out, args.max_gb, args.host, token)
    try:
        app.catalogue = SurveyCatalogue(home, Path(args.catalogue) if args.catalogue else None)
    except (OSError, ValueError) as exc:
        print(f"Survey list not loaded ({exc}); carrying on with the IMAS composite only.")

    if args.setup:
        if tools is not None:
            print(f"GDAL is already available: {tools.version or tools.gdalwarp}")
            return 0
        return run_setup_cli(app, args.yes)
    if args.check:
        if tools is None:
            print(INSTALL_HELP)
            return 2
        return run_check(tools)
    if args.bbox or args.satellite_for:
        if tools is None:
            rc = run_setup_cli(app, args.yes)
            if rc != 0:
                return rc
        if args.satellite_only or args.satellite_for:
            return run_sat_only_cli(args, app)
        return run_cli(args, app)

    try:
        httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        print(f"Could not listen on {args.host}:{args.port} ({exc}). Try --port 8766.")
        return 2
    httpd.app = app  # type: ignore[attr-defined]
    shown_host = "127.0.0.1" if args.host in ("0.0.0.0", "") else args.host
    url = f"http://{shown_host}:{args.port}/" + ("" if app.strict_host else f"?t={token}")
    print(f"Seafloor picker running. Open: {url}")
    if not app.strict_host:
        print("Listening on the network. Replace the address with this machine's IP address or network name, e.g. "
              f"http://<this-machine>:{args.port}/?t={token}")
        print("Anyone with that link can start downloads on this machine, so only share it with yourself.")
    if tools is None:
        print("GDAL wasn't found. The page will offer to download a private copy (a few hundred MB, once).")
    else:
        print(f"GDAL: {tools.version or tools.gdalwarp}")
    print(f"Saving to: {app.out_dir} (changeable in the page)   Size limit: {args.max_gb:g} GB")
    print("Press Ctrl+C to stop.")
    if app.strict_host and not args.no_browser:
        try:
            webbrowser.open(url)
        except webbrowser.Error:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        app.job.cancel()
        app.setup_job.cancel()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
