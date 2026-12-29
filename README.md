# neoVI-PI Utilities
Anything and everything related to the neoVI-PI logger.

Note: We can determine any file structure later

## Running Zelos next to the logger

The logger can copy every raw frame onto virtual CAN buses so the Zelos agent
(or `candump`) can watch the bus without opening the neoVI itself:

```bash
sudo bash scripts/setup_vcan.sh --persist          # vcan0 = MAIN, vcan1 = SENSOR
python3 src/new_logger.py --channels HSCAN HSCAN2 --mirror HSCAN=vcan0 HSCAN2=vcan1 --stats
candump vcan0                                       # quick check
```

In the Zelos CAN extension, add two SocketCAN buses on `vcan0` and `vcan1`
with `epbr2026_DBC_v1.0.dbc`. The mirror never blocks the logger: if nothing
keeps up, frames are dropped from the copy and counted in `--stats`, and the CSV
log is unaffected. Tests: `python3 -m unittest discover -s tests`.
