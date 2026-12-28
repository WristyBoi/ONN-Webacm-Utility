# Webcam viewer with ring light control

A small self-hosted web page for viewing a USB webcam from your home network, with camera settings built in.
It includes control of the **ring light on the onn. USB 2.0 webcam** (USB ID `3938:1299`) from Linux.

- Low-latency live video over WebRTC
- Zoom, pan/tilt, focus, exposure and color settings, saved across restarts
- Ring light: off, low, medium, high (onn. `3938:1299` only)
- Snapshot and full screen
- The camera only runs while someone is watching

## Run it

You need Linux, Docker with Compose, and a webcam at `/dev/video0` that supports MJPEG at 1280x720.

```sh
docker compose up -d --build
```

Then open `http://<this-machine>:8095`.

| Port | Used for |
|---|---|
| 8095/tcp | Web page and settings API |
| 8889/tcp | WebRTC connection setup |
| 8189/udp | WebRTC video |

**There is no login.** Anyone who can reach these ports can watch the camera and change its settings.
Keep it on your own network or a VPN, and don't expose it to the internet.

## How it fits together

- `mediamtx` runs ffmpeg on demand and serves the video over WebRTC (`mediamtx.yml`)
- `page` is nginx serving `www/index.html` and passing `/api/` to the settings service
- `controls` is a small Python service that sets camera controls (`controls/server.py`)

## Settings API

```sh
curl http://localhost:8095/api/controls
curl -X POST -H 'Content-Type: application/json' -d '{"ring_light": 2}' http://localhost:8095/api/controls
curl -X POST http://localhost:8095/api/reset
```

## Ring light protocol

The light isn't a standard UVC control. It is a 5-byte vendor control on the camera's extension unit:

- Extension unit ID `3`, GUID `28f03370-6311-4a2e-ba2c-6890eb334016`
- Control selector `0x18`, length 5

| Byte | Value when setting |
|---|---|
| 0 | `level - 1`, or 0 when off |
| 1 | 0 |
| 2 | `level`, 0 to 3 |
| 3-4 | CRC-16/Modbus of bytes 0-2, inverted, high byte first |

When read back, byte 0 holds the current level.

The same extension unit can also reach the camera's chip registers and firmware. This project only ever writes
control `0x18`, and only when the USB ID matches. Don't experiment with the other controls.

This was worked out by studying the vendor's Windows software for interoperability. No vendor code is included.
This project isn't affiliated with or endorsed by onn. or Sonix.
