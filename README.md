# HWKB: Happy Witching Keyboard

A wireless, low-profile mechanical keyboard with a built-in touchpad. It uses a Unix layout in the style of the Happy Hacking Keyboard and works both at a desk and on the couch with a media center.

![Render of the keyboard with black keycaps](docs/render.jpg)

Layout inspired by the Happy Hacking Keyboard (HHKB), a trademark of PFU Limited. This project is not affiliated with or endorsed by PFU.

## What you get

If you build one, you get:

- A Bluetooth keyboard and touchpad in one device, running from a rechargeable battery.
- Kailh Choc low-profile switches under multicolor 3D-printed keycaps.
- A thin chassis made from two PCBs soldered into one 3.2 mm slab.
- Open hardware and firmware you can change.

[docs/product.md](docs/product.md) lists every feature.

## How the layout compares

Each image draws our keycaps over a dashed ghost of another keyboard, with both F keys centred on the same point.

### HHKB

Each letter key sits within 0.7 mm of its HHKB position across. Our rows are 0.55 mm closer together, and our modifiers are narrower to fit Choc keycap sizes.

![Our layout over the HHKB layout](docs/compare-hhkb.svg)

### Apple Magic Keyboard, US layout

The letter keys use the same 19.0 mm key pitch and 18.5 mm row pitch as the Magic Keyboard, and each sits within 0.5 mm of its Magic Keyboard position across. Our keycaps are 1.5 mm wider and 1 mm deeper, so the gaps between them are narrower.

![Our layout over the Apple Magic Keyboard layout](docs/compare-magic-keyboard.svg)

## Repository layout

| Directory    | Contents                                        |
| ------------ | ----------------------------------------------- |
| `docs`       | Product spec and images                         |
| `hardware`   | KiCad project                                   |
| `firmware`   | Firmware for the nRF54LM20A controller          |
| `production` | Gerbers and bill of materials for manufacturing |
| `mechanical` | Render and keycap print scripts and config      |

## Printing the keycaps

`mechanical/keycaps/keycaps.py` turns the keycap outlines and legends on the PCB into a Bambu Studio project, with every cap face down on one plate. It needs Blender, OpenSCAD, fontconfig and Bambu Studio, and Bambu Studio must have been opened once. Run it from the repository root:

```sh
blender -b -P mechanical/keycaps/keycaps.py -- mechanical/keyboard.toml
```

It writes `mechanical/keycaps/keycaps.3mf`. Set the printer, process and filament presets, colours, legend font, legend sizes and stroke width in `mechanical/keyboard.toml`, where `[keys]` can give single keys their own colours. The PCB sets only where each cap and legend sits. Each colour becomes one filament, and legend colours print first on every layer.

Choose the print and filament settings in Bambu Studio. Suggested settings for PLA:

- 100% sparse infill
- Hilbert curve top and bottom surface patterns
- 235 °C nozzle
- Part cooling fan at 20% minimum and 30% maximum

The stem legs are 1.3 mm wide. If a printed leg measures narrower or wider, set `stem_correction_mm` to 1.3 minus the measured width and generate the project again.

## Status

Early design. Nothing is ready to build yet.
