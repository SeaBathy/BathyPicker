# Third-party software and data

BathyPicker's own code is under the GNU GPL-3.0 in [`LICENSE`](LICENSE). It uses, or
`BathyPicker.exe` and `BathyPicker.apk` include, the software and data below under their own licences. The full
licence texts are in the [`licenses`](licenses) folder, and inside the exe and the app (the app from 1.2.8): *Licences and credits*
at the foot of the page (or `BathyPicker.exe --licences`).

## Included in `BathyPicker.exe`

| Component | Version | Licence | Full text |
| --- | --- | --- | --- |
| Python (interpreter and standard library, with its bundled libraries: bzip2, libffi, OpenSSL, SQLite, xz, zlib and others listed in the file) | 3.13 | Python Software Foundation License | [`licenses/Python-3.13-LICENSE.txt`](licenses/Python-3.13-LICENSE.txt) |
| PyInstaller bootloader | — | GPL 2.0 with the bootloader exception, which allows the exe to be distributed under any licence | https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt |

`bathy_picker.py` on its own uses only Python's standard library.

## Included in `BathyPicker.apk` (Android)

| Component | Version | Licence | Full text |
| --- | --- | --- | --- |
| Leaflet (in the app's assets) | 1.9.4 | BSD 2-Clause | [`licenses/Leaflet-1.9.4-LICENSE.txt`](licenses/Leaflet-1.9.4-LICENSE.txt) |
| Code that follows GDAL: `Proximity.java` (from `gdalproximity.cpp`) and the resampling and scale steps in `Builder.java` (from `gdalwarpkernel.cpp` and `gdalwarpoperation.cpp`), so the phone matches the desktop | 3.13.3 | MIT (© Frank Warmerdam, Even Rouault) | [`licenses/GDAL-LICENSE.txt`](licenses/GDAL-LICENSE.txt), also inside the app |
| LERC decoder: `Lerc2.java` is a port of the Lerc2 decoder from Esri's LercDecode.js 3.0.0 (https://github.com/Esri/lerc), modified by SeaBathy, to read LERC-compressed survey tiles | 3.0.0 | Apache License 2.0 (Copyright 2015-2021 Esri), with Esri's NOTICE | [`licenses/LERC-LICENSE.txt`](licenses/LERC-LICENSE.txt), also inside the app |

The rest of the app is BathyPicker's own code (GPL-3.0) and Android's built-in libraries. It doesn't
include GDAL itself.

## Loaded by the desktop map page (not included)

| Component | Version | Licence | Full text |
| --- | --- | --- | --- |
| Leaflet (loaded from unpkg.com) | 1.9.4 | BSD 2-Clause | [`licenses/Leaflet-1.9.4-LICENSE.txt`](licenses/Leaflet-1.9.4-LICENSE.txt) |

## Downloaded on first use if needed (not included)

| Component | Licence | Source |
| --- | --- | --- |
| GDAL (`libgdal-core` from conda-forge), with its dependencies; its `gdalinfo`, `gdalwarp` and `gdal` commands are used | MIT, with each dependency under its own licence | https://gdal.org, https://conda-forge.org |
| micromamba (fetches GDAL) | BSD 3-Clause | https://github.com/mamba-org/mamba |

## Maps and data

| Data | Credit | Terms |
| --- | --- | --- |
| Depth data | Flukes, E. (2026). *Multi-resolution bathymetry composite surface for Australian waters (EEZ)* [Data set]. Institute for Marine and Antarctic Studies. https://doi.org/10.25959/Y9VF-V723 | [CC BY 4.0](licenses/CC-BY-4.0.txt): credit IMAS when you share files you make with it. Not for navigation. |
| Original surveys (on top of the depth data, computer and phone) | © Commonwealth of Australia (Geoscience Australia). AusSeabed bathymetry data. Each GeoTIFF's `_sources.txt` names every survey used, with its link | [CC BY 4.0](licenses/CC-BY-4.0.txt): keep the credit when you share files made with them. Read straight from AusSeabed's public download site; not hosted or changed by BathyPicker, apart from a stated depth shift to sea level where the list says so. Not for navigation. |
| Satellite map in the page | EOxCloudless by EOX: "EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2024)", shown on the map | [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): non-commercial use with the credit. The map in the page is viewed online only |
| Satellite picture of the box (computer only, if you tick it or use `--satellite`, `--satellite-only` or `--satellite-for`) | The same EOxCloudless map and credit, written in the picture's file and its `_sources.txt` | [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): non-commercial use, keep the credit, and share what you make from it under the same licence. Cut to the box and reprojected. At most 30,000 map pieces a picture, BathyPicker's own limit |
| Land map made with a satellite picture, in Australia | Digital Earth Australia Intertidal, Geoscience Australia, https://knowledge.dea.ga.gov.au/data/product/dea-intertidal/ | [CC BY 4.0](licenses/CC-BY-4.0.txt). Read straight from Digital Earth Australia's public files; its classes are sorted into land, tidal ground and water |
| Land map made with a satellite picture, everywhere | © ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium, https://esa-worldcover.org | [CC BY 4.0](licenses/CC-BY-4.0.txt). Read straight from ESA WorldCover's public files; its classes are sorted into land and water |
| Your own map link (optional) | Whatever map you add | That provider's own terms, which are up to you to check |
| Street map in the page | © OpenStreetMap contributors, shown on the map | Viewed online only, under the [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/) |

## Depth sources outside Australia (Android engine)

The Android app's depth engine includes code (`World.java`, shared with the SeaBathy app) that can
read depths outside Australia from the sources below. BathyPicker builds Australian boxes
only and doesn't start these downloads; they are listed so their credits and terms are on record.
When used, each GeoTIFF's `_sources.txt` gives the credit and licence below.

| Source | What it is | Credit and licence as the app states them |
| --- | --- | --- |
| GMRT, Global Multi-Resolution Topography (www.gmrt.org) | Worldwide depth grid (Ryan et al. 2009, doi:10.1029/2008GC002332), used under all the others so the sea has no holes | "Depths: GMRT, Ryan et al. 2009 (CC BY 4.0)". [CC BY 4.0](licenses/CC-BY-4.0.txt) |
| EMODnet Bathymetry (https://emodnet.ec.europa.eu/en/bathymetry) | European seas depth model, about 115 m | "Depths: EMODnet Bathymetry Consortium (2024), EMODnet Digital Bathymetry (DTM 2024), CC BY 4.0". [CC BY 4.0](licenses/CC-BY-4.0.txt) |
| LINZ, Toitū Te Whenua Land Information New Zealand (nz-coastal.s3.ap-southeast-2.amazonaws.com) | New Zealand coastal lidar elevation model, 1 m, near shore | "Depths: Toitū Te Whenua Land Information New Zealand, Coastal LiDAR DEM, CC BY 4.0". [CC BY 4.0](licenses/CC-BY-4.0.txt) |
| NOAA NCEI (https://www.ncei.noaa.gov/products/coastal-elevation-models) | United States coastal elevation models (DEMs) | "Depths: NOAA NCEI coastal DEMs (public domain)". US public domain |
| Canadian Hydrographic Service NONNA (https://data.chs-shc.ca) | Canadian survey depths, NONNA-10, 10 m where surveyed | "Contains information licensed under the Open Government Licence - Canada (CHS NONNA, not for navigation)". [Open Government Licence - Canada](https://open.canada.ca/en/open-government-licence-canada) |
| Digital Earth Pacific, Pacific Community (SPC) (stac.digitalearthpacific.org) | Satellite-derived depths (Sentinel-2) for Pacific island reef shallows, 10 m, an estimate | "Depths (estimate): Digital Earth Pacific, Pacific Community (SPC), satellite-derived bathymetry, CC BY 4.0". [CC BY 4.0](licenses/CC-BY-4.0.txt) |

None of these are for navigation.

BathyPicker is an independent project, not made or endorsed by IMAS, the University of
Tasmania, Geoscience Australia, AusSeabed, EOX, ESA, the OpenStreetMap Foundation or any of the
depth sources above.
