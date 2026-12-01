# Design decisions

Decisions not yet recorded in firmware code or KiCad files.

## Switches

- The switches form a key matrix with one 1N4148W diode (Diodes Inc. 1N4148W-7-F, SOD-123) per switch, hand soldered.

## Layout

- Key tops sit 10 mm above the top board, measured with the printed caps.
- The battery sits under the touchpad in a 52 × 35 × 5 mm space, which needs the mouse bites filed flush. It is the largest pouch cell that fits. The force sensors, actuators and drivers sit beside it.
- The battery area is a section held by mouse bites. It is broken out of the top board and kept in the bottom board, so the cell sits in a pocket 1.6 mm deep. The section holds only the RF calibration token (J6–J8, R10–R12) and carries no keyboard traces or copper. The joining holes and touchpad parts stay outside it.
- The LRAs are mounted to the underside of the touchpad. They hang above the haptic drivers and the parts around them, with a gap.
- The touchpad height stays TBD until the parts arrive. It must clear the cell and leave a gap under the LRAs, and may rise to the key tops.

## Touchpad

- Touch sensor: Azoteq TPS65-201A-S, 65 × 49 mm, IQS550 controller. I2C at 7-bit address 0x74, plus RDY and NRST lines.
- Wires join the touchpad module to six solder pads on the top board. The board has no FPC connector.
- Force sensing: one Alps Alpine HSFPAR under each corner of the touchpad, soldered to the top board.

## Controller and power

- Antenna: Ignion NN02-101 in a board corner, with a pi matching network tuned with a VNA. C15, C16 and L4 stay TBD until they are hand tuned on the first assembled boards.
- USB-C connector for charging and firmware updates: GCT USB4105-GF-A, USB 2.0, top mount. Its 0.95 mm shell stakes stay inside the top board.

## Chassis

- Both boards come from the same Gerbers. Clamp them together and solder each switch pin through both, so the solder joins the pin and both boards.
- Pads connected to a copper pour use thermal relief spokes.
- The bottom layer has no exposed copper except through-hole pads. This stops pads on the bottom board's top face from shorting to the top board.
- Extra plated holes, filled with solder or short wire pins, join the boards under the touchpad where there are no switch pins.
- Check both boards sit flat on glass before soldering them together.

## Firmware

- ZMK, starting from Framework's nRF54LM20A fork until main-line ZMK supports the chip.
- Matrix position ROW7/COL8 is the power switch (SW1). It is held closed while the switch is off.
- When the switch turns off, save the fuel gauge state to flash and put the nPM1300 in ship mode. Restore the saved state at boot.
- Before entering ship mode, set nPM1300 `SHPHLDTIM` to 16 ms and apply it with `TASKSHPHLDCFGSTROBE`. Sliding the switch on pulls SHPHLD low through C20 for only about 50 ms, which is shorter than the 96 ms default.
- USB power wakes the nPM1300 from ship mode. While USB is connected and the switch is off, keep the radio off and charge. Enter ship mode once USB is disconnected.
