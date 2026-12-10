# Changes

## 1.2.8 (2026-12-10)

Credits and wording; GeoTIFFs are built exactly as before.

- **Licences inside.** The exe now carries BathyPicker's licence, the notices and every licence text:
  *Licences and credits* at the foot of the page, or `--licences`.
- **Credits stay with the pictures.** EOX's credit and terms are written inside `_satellite.tif`, and
  Digital Earth Australia's and ESA WorldCover's inside `_land.tif`, as well as in the `_sources.txt`.
- **Whose limit it is.** The limit of 30,000 map pieces for a satellite picture is BathyPicker's own.
  The messages called it EOX's, which was wrong: EOX publishes no number.
- The notices and README now cover the satellite picture and the land map's sources, and "no
  warranty" says "to the extent the law allows".
- The Android download is still 1.2.5. Its update, with the same licences inside, follows once it has
  been tried on a phone. It still has no satellite picture.

## 1.2.7 (2026-12-09)

- **Land map with every satellite picture.** BathyPicker also saves `<name>_land.tif`: what is land
  that stays dry, what the tide covers and uncovers (mud flats, sand bars, reef), and what is water,
  at about 10 m. In Australia from Digital Earth Australia Intertidal (Geoscience Australia, years of
  satellite passes at every tide); everywhere else from ESA WorldCover. AT5 Chart Maker 1.4.8 uses
  it to put the picture on the real land only, whatever colour the water is (muddy water and mud
  flats no longer get the photo). Credits go in the sources file.
- **Satellite pictures at full detail, any size.** The 8,000-pixel limit is gone: the picture is
  always EOX's full 10 m detail. Only boxes needing more than 30,000 map pieces (about
  440 km a side) get a coarser picture.

## 1.2.6 (2026-12-09)

- **Only the satellite picture (computer).** For a depth GeoTIFF you already have: tick *Only the
  satellite picture, no depths*, type your GeoTIFF's path and press *Use its area*. BathyPicker
  downloads EOX's picture of exactly that area (in any coordinate system GDAL reads) and saves it
  next to your file as `<name>_satellite.tif`, where AT5 Chart Maker 1.4.7 finds it by itself. Or
  leave the path empty for a picture of the box on the map, saved in the Save to folder. On the
  command line: `--satellite-for <GeoTIFF>`, or `--bbox ... --satellite-only`.
- The Android app is unchanged (still 1.2.5).

## 1.2.5 (2026-12-09)

- **Satellite picture of the box (computer).** Tick *Also save a satellite picture of the box* (or add
  `--satellite` on the command line) and BathyPicker also saves EOX's Sentinel-2 cloudless picture
  of the same box, about 10 m, as `<depth file>_satellite.tif` (RGB GeoTIFF, WGS84 lat/long), cut
  exactly to the box. AT5 Chart Maker lays it over the land of the depth picture. Small areas only
  (as in SeaBathy: at most 30,000 map pieces and 8,000 pixels a side; bigger boxes get a coarser
  picture or none), and EOX's credit goes in the `_sources.txt`. A failed picture never undoes the
  depth file. Not in the Android app yet.

Wording; building GeoTIFFs otherwise works the same as in 1.2.4.

- The page footer, on the computer and the phone, now says depths can be old, coarse or wrong,
  that BathyPicker is free software with no warranty, and links the terms at
  https://seabathy.com/terms.
- The README adds the same no-warranty line and terms link, and says that further in from a
  survey's edge, the survey's depths are used unchanged.

## 1.2.4 (2026-12-02)

Credits and licences only; building GeoTIFFs works the same as in 1.2.3.

- The Android app now includes the licence for its LERC decoder (a port of Esri's LERC,
  Apache License 2.0) with Esri's notice, in `licenses/LERC-LICENSE.txt` inside the app.
- The Android app's map now tells the tile servers which app is asking and where to find it,
  as its depth downloads already did.
- The satellite map's credit now reads "EOxCloudless https://cloudless.eox.at by EOX IT Services
  GmbH (Contains modified Copernicus Sentinel data 2024)", on the computer and the phone.
- `THIRD_PARTY_NOTICES.md` lists the LERC decoder and the depth sources outside Australia that
  the Android engine has code for (GMRT, EMODnet, LINZ, NOAA NCEI, CHS NONNA and Digital Earth
  Pacific), with their credits and licences.
