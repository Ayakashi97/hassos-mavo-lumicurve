# Troubleshooting

Work through the steps in order. Most problems are found in step 2.

## 1. Check the basics

- **Version:** Settings → Devices & services → Mavo Lumicurve shows the installed version. Update to the newest release first (Marketplace → Update, then restart Home Assistant).
- **Wake the scale:** it only talks over Bluetooth while it is on (put something on it or press the button). It switches itself off a few minutes after the last use.
- **Close the Mavo app** on every phone: the scale accepts only one connection at a time.

## 2. Press "Sync now" and read the message

Wake the scale, then open the device page and press **Sync now** (German: "Jetzt synchronisieren"). If the sync fails, Home Assistant shows the reason as a message:

| Message | What it means | Fix |
|---|---|---|
| *only heard by Bluetooth proxies that cannot connect* | The scale is heard, but only by an adapter that can listen and not connect (Shelly Bluetooth gateway, ESPHome proxy without active connections). | Put a USB or built-in Bluetooth adapter on the Home Assistant host, or an ESPHome Bluetooth proxy with `active: true`, within a few metres of the scale. |
| *no Bluetooth adapter or proxy has heard the scale recently* | No adapter received the scale's signal in the last minutes. | Wake the scale and press again within a minute. Move the adapter or proxy closer. Check the address (step 5). |
| *timeout*, *disconnected*, *failed to connect* | The scale is heard but the connection drops. | Usually range or another connection: close the Mavo app, move the adapter closer, press again. |
| *log download* error | The connection worked, but the log stopped half way. | Press again. If it keeps happening, send the debug log (step 3). |
| No message, but still 0 brews | The sync worked, but no brew has been made since the last read (each read empties the scale's log). | Make a brew, wait about 2 minutes with the scale on. |

## 3. Log of a manual sync

Every press of **Sync now** writes one warning to the log with every step (Settings → System → Logs, search "Manual sync"):

```text
Manual sync of CF:EA:07:16:71:7F done:
  08:02:31 heard by hci0 (58:D8:12:2E:2A:C9) (rssi -71, can connect)
  08:02:31 connecting
  08:02:33 connected, MTU 247
  08:02:33 battery 64 %
  08:02:33 downloading the log
  08:02:58 log downloaded: 4938 chars
  08:02:58 parsed: 2 brews in this log, 2 new, 209 stored
```

`heard by no adapter`, `listen only` or a `failed:` line name the problem (table in step 2). The same trace is in the diagnostics (`last_trace`).

## 3b. Debug log (automatic reads)

1. Settings → Devices & services → Mavo Lumicurve → ⋮ → **Enable debug logging**.
2. Wake the scale, wait a minute, press **Sync now**.
3. ⋮ → **Disable debug logging**. The browser downloads the log.

Useful lines:

- `Synced <address>: N chars of log, N log brews, N new`: the read worked.
- `Read of <address> failed: ...`: why a read failed.
- `<address> was seen but could not be read: ...`: the scale woke up and no read worked at all (also logged without debug logging).
- `<address> is off (two failed reads)`: normal, the scale switched off.

## 4. Diagnostics

Device page → ⋮ → **Download diagnostics**. The file contains no brews or notes.

- `heard_by`: every Bluetooth adapter that currently hears the scale, with `can_connect` and signal (`rssi`). Empty = nobody hears it (asleep, out of range, wrong address). Only `can_connect: false` = see the first row of the table in step 2. An `rssi` below about -90 is too weak for a stable connection.
- `last_error`: the reason of the last failed read.
- `last_sync`, `brews`: when the last read worked and how many brews are stored.

## 5. Wrong or changed address

The address is the scale's Bluetooth address (e.g. `CF:EA:07:16:71:7F`). Find it in Settings → Bluetooth → **Advertisement monitor** while the scale is awake (name `MAVO LUMICURVE`, or the device whose signal appears when you wake the scale).

If it differs from the address of the entry (for example after a reset of the scale): Devices & services → Mavo Lumicurve → ⋮ → **Reconfigure** and enter the new address. Brews, device and entities stay.

## 6. The scale is not discovered automatically

Since 1.2.2 the scale is recognised by its name or by its address (every Mavo Lumicurve so far starts with `CF:EA:07:16`). It still has to be awake and heard by an adapter that can connect. If it is not offered: wake it, wait a minute, then add it by hand: **Add integration** → Mavo Lumicurve → enter the address. If the form says the scale is not heard, wake it and submit again; submitting the same address twice adds it anyway.

## 7. Settings ("Configure") show "400: Bad Request"

Fixed in 1.2.1. Update and restart Home Assistant.

## 8. Brews appear late or with odd times

- A brew appears about 2 minutes after it ends while the scale stays on (setting "Minutes between reads while the scale is awake"). If the scale switches off before that, the brew comes with the next wake-up, still with its exact time.
- "≤ time" means "no later than": the brew was made before the scale's last full restart (empty battery) and its exact time could not be measured.

## 9. Reporting a problem

Open an issue at <https://github.com/Ayakashi97/hassos-mavo-lumicurve/issues> with:

- the integration and Home Assistant versions,
- your Bluetooth hardware (built-in, USB stick, ESPHome proxy, Shelly …),
- the message from step 2,
- the diagnostics file (step 4) and the debug log (step 3).
