# Changes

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
