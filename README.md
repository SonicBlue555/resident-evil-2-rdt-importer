# Resident Evil 2 RDT Cameras Importer for Blender

Blender importer for Resident Evil 2 RDT room cameras, RoomCut backgrounds, SCA collision and MD1 object models.

No game data is included: you need your own copy of Resident Evil 2 (PC) to use
the importer.

Supported source: Resident Evil 2 PC game folder (e.g. SourceNext) with
`Pl0/Pl1/Rdt/ROOM*.RDT` and `Common/bin/roomcut.bin`, or individual `.RDT` files.

## Features

- **Import Room picker** (floating dialog): set the **Game Folder**, pick a **Stage** (`STAGE1`..`STAGE7`, `STAGEA`..`STAGEG` alternate sets), optionally type in **Search** to filter the **Room** dropdown, then OK. Reads the `.RDT` files straight from the PC game folder (Pl0/Pl1 `Rdt` folders are found automatically; 502 rooms).
- **Create Room Origin** option (off by default): when ticked, the room's cameras, focus targets, collision and object models are parented to a `ROOMxxx_ORIGIN` empty so the whole room can be moved/scaled as one object. Off = every object sits directly in its collection at world coordinates (Tracking constraints and markers work the same either way).
- Imports all RDT cut cameras with focus empties and `TRACK_TO` constraints.
- Separate **Import Backgrounds** and **Import Collision** options.
- Uses each cut's real screen distance for the camera FOV.
- Optional timeline markers, one per camera cut.
- Extracts RoomCut backgrounds and packs them into the `.blend`.
- Builds SCA collision wireframes in metres using the real SCA shapes (`Id & 0xF`): boxes (incl. climb/drop/stairs), diagonal walls (naname A-D), rhombus, cylinders (circle), oblong cylinders along X/Z (koban), slopes (wedge) and curve troughs, each extruded to its height (`floors + steps/18` m).
- Imports MD1/TIM object models when available.
- Toggle between background planes and per-camera background images.
- Toggle collision display between wireframe modifier and wire mode.
- Re-importing a room replaces its previous cameras, backgrounds and collision.

## Requirements

- Resident Evil 2 PC game folder (e.g. `Biohazard 2 SourceNext` with `Pl0/Rdt`, `Pl1/Rdt`, `Common/bin/roomcut.bin`), or the `.RDT` files from Resident Evil 2.
- For backgrounds: `Common/bin/roomcut.bin` somewhere in a parent folder of the RDT. The add-on searches parent folders automatically.
- For models: the corresponding MD1/TIM data in the RDT.

## Installation

1. Open Blender.
2. `Edit > Preferences > Add-ons`.
3. Use `Install from Disk...` and select `re2_rdt_camera_import-2.4.0.zip` (from the Releases page).
4. Enable **Resident Evil 2 RDT Cameras**.

## Usage

- `File > Import > Resident Evil 2 Room...` (room picker), or the **RE2 RDT** tab in the 3D View N-panel → **Import Room...**. Set the **Game Folder** (also available as a preference), pick the **Stage**, filter with **Search** if wanted, pick the **Room** and OK.
- The older single-file / batch RDT operator is no longer in the menu (it is kept internally for the room picker).
- Set **Axis Mapping** to `PSX` unless a specific room needs another mapping.
- Enable **Import Backgrounds** and/or **Import Collision** for a single room.
  Cameras always import; the two options only control RoomCut backgrounds and SCA collision.
- Scrub the timeline: each cut has its own camera and background.

### Controls

- **Toggle Background Mode** - switches between background planes and camera background images.
  Camera background images are viewport-only; use plane mode for final renders.
- **Toggle Collision Style** - switches between the wireframe modifier and Blender's wire display.
- Collection boxes show Viewport and Render visibility for `Backgrounds`, `Collisions`, `Models` and `Cameras`.
- **Game Folder / Background Storage** preferences:
  - `Game Folder` - RE2 PC game folder used by the Import Room picker.
  - `Background Folder` - where extracted RoomCut PNGs are written. Empty uses `<system temp>\re2_roomcut`.
  - `Pack Textures into .blend` - embeds background and model images in the file.

## Data Notes

- Scale: **1800 game units = 1 metre**.
- Default axis mapping: PSX `(X, Z, -Y)`.
- Camera FOV comes from the cut's `view_r >> 7` screen distance.
- RoomCut backgrounds are generated at 320x240-style cut framing.
- Collision is built from SCA data in metres.

## Known Limits

- RoomCut backgrounds require `Common/bin/roomcut.bin`; without it, cameras and collision still import.
- Camera background images are not included in final renders.
- Object models depend on MD1/TIM data being present and valid.
- Axis mapping is a per-import choice, not per-room automatic detection.

## License

GPL-3.0 — see [LICENSE](LICENSE).

The RDT camera cuts, SCA collision shapes and MD1 data follow the Resident
Evil 2 Dual Shock decompilation
[MeganGrass/bio2-ds](https://github.com/MeganGrass/bio2-ds); the RoomCut ADT
decompressor follows the reevengi-tools algorithm
[pmandin/reevengi-tools](https://github.com/pmandin/reevengi-tools) (GPL-2.0).

Resident Evil is a trademark of Capcom. This project is not affiliated with or
endorsed by Capcom and ships no game data.
