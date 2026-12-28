"""Tiny HTTP API to read and set the webcam's V4L2 controls (zoom, focus, exposure, ...).
GET  /api/controls        -> list of allowed controls with range/value/flags
POST /api/controls        -> {"name": value, ...} sets them, returns the new list
POST /api/reset           -> sets every allowed control back to its default
Settings are saved to /data/settings.json and re-applied on start."""
import ctypes, fcntl, json, os, re, subprocess, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEV = os.environ.get("VIDEO_DEVICE", "/dev/video0")
SAVE = "/data/settings.json"
# Order matters: the auto switches go first so the manual values they unlock can be set after.
ALLOWED = [
    "focus_automatic_continuous", "auto_exposure", "white_balance_automatic", "exposure_dynamic_framerate",
    "zoom_absolute", "pan_absolute", "tilt_absolute", "focus_absolute", "exposure_time_absolute", "gain",
    "brightness", "contrast", "saturation", "hue", "sharpness", "gamma",
    "white_balance_temperature", "backlight_compensation", "power_line_frequency", "ring_light",
]
LINE = re.compile(r"^\s*(\w+) 0x[0-9a-f]+ \((\w+)\)\s*:(.*)$")

def v4l2(*args):
    return subprocess.run(["v4l2-ctl", "-d", DEV, *args], capture_output=True, text=True, timeout=10)

# --- Ring light -------------------------------------------------------------------------------
# Not a standard V4L2 control. onn's Windows app sets it with a 5-byte message to the camera's vendor
# extension unit (unit 3, control 0x18): [level-1 (0 if off), 0, level, crc_hi, crc_lo], where the
# checksum is CRC-16/Modbus inverted. Reading it back gives the level in byte 0.
# Only this one control is ever touched, and only on this exact camera model.
LIGHT_USB_ID = ("3938", "1299")
LIGHT_LEVELS = ["Off", "Low", "Medium", "High"]

class XuQuery(ctypes.Structure):
    _fields_ = [("unit", ctypes.c_uint8), ("selector", ctypes.c_uint8), ("query", ctypes.c_uint8),
                ("size", ctypes.c_uint16), ("data", ctypes.c_void_p)]
UVCIOC_CTRL_QUERY = (3 << 30) | (ctypes.sizeof(XuQuery) << 16) | (ord("u") << 8) | 0x21
SET_CUR, GET_CUR = 0x01, 0x81

def crc16(data):
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return (c ^ 0xFFFF).to_bytes(2, "big")

def light_xfer(query, data=bytes(5)):
    buf = (ctypes.c_uint8 * 5)(*data)
    fd = os.open(DEV, os.O_RDWR)
    try:
        fcntl.ioctl(fd, UVCIOC_CTRL_QUERY, XuQuery(3, 0x18, query, 5, ctypes.addressof(buf)))
    finally:
        os.close(fd)
    return bytes(buf)

def light_supported():
    base = f"/sys/class/video4linux/{os.path.basename(DEV)}/device/../"
    try:
        return tuple(open(base + f).read().strip() for f in ("idVendor", "idProduct")) == LIGHT_USB_ID
    except OSError:
        return False

def read_light():
    """Current level 0-3, or None if this camera has no such light or the reply looks wrong."""
    if not light_supported():
        return None
    try:
        r = light_xfer(GET_CUR)
    except OSError:
        return None
    return r[0] if crc16(r[:3]) == r[3:] and r[0] < len(LIGHT_LEVELS) else None

def write_light(level):
    d = bytes([max(level - 1, 0), 0, level])
    light_xfer(SET_CUR, d + crc16(d))

def read_controls():
    out = v4l2("--list-ctrls-menus").stdout
    ctrls, cur = {}, None
    for line in out.splitlines():
        m = LINE.match(line)
        if m:
            name, typ, rest = m.groups()
            kv = dict(re.findall(r"(\w+)=(-?\w+)", rest))
            cur = {"name": name, "type": typ, "flags": kv.get("flags", "")}
            for k in ("min", "max", "step", "default", "value"):
                if k in kv:
                    cur[k] = int(kv[k])
            if typ == "menu":
                cur["options"] = []
            ctrls[name] = cur
            continue
        mm = re.match(r"^\s+(\d+): (.+)$", line)
        if mm and cur is not None and cur.get("type") == "menu":
            cur["options"].append({"value": int(mm.group(1)), "label": mm.group(2).strip()})
    level = read_light()
    if level is not None:
        ctrls["ring_light"] = {"name": "ring_light", "type": "menu", "flags": "", "min": 0,
                               "max": len(LIGHT_LEVELS) - 1, "step": 1, "default": 0, "value": level,
                               "options": [{"value": i, "label": n} for i, n in enumerate(LIGHT_LEVELS)]}
    return [ctrls[n] for n in ALLOWED if n in ctrls]

def set_controls(values):
    known = {c["name"]: c for c in read_controls()}
    errors = []
    for name in ALLOWED:  # apply in the safe order
        if name not in values:
            continue
        c = known.get(name)
        try:
            v = int(values[name])
        except (TypeError, ValueError):
            errors.append(f"{name}: not a number"); continue
        if c is None:
            errors.append(f"{name}: not supported"); continue
        if c["type"] == "bool":
            v = 1 if v else 0
        elif c["type"] == "menu":
            if v not in [o["value"] for o in c.get("options", [])]:
                errors.append(f"{name}: invalid option"); continue
        else:
            v = max(c["min"], min(c["max"], v))
            step = c.get("step", 1) or 1
            v = c["min"] + round((v - c["min"]) / step) * step
        if name == "ring_light":
            try:
                write_light(v)
            except OSError as e:
                errors.append(f"{name}: {e}")
            continue
        r = v4l2("-c", f"{name}={v}")
        # A manual value (focus, exposure time, colour temperature) can't be set while its auto mode is on.
        # That's expected, not an error, so don't report it.
        if r.returncode != 0 and "inactive" not in c["flags"]:
            errors.append(f"{name}: {r.stderr.strip() or 'failed'}")
    save()
    return errors

def save():
    try:
        os.makedirs(os.path.dirname(SAVE), exist_ok=True)
        with open(SAVE + ".tmp", "w") as f:
            json.dump({c["name"]: c["value"] for c in read_controls() if "value" in c}, f, indent=1)
        os.replace(SAVE + ".tmp", SAVE)
    except OSError as e:
        print("save failed:", e)

class H(BaseHTTPRequestHandler):
    def send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/controls":
            return self.send(200, {"controls": read_controls()})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10000:
            return self.send(413, {"error": "too large"})
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad json"})
        if self.path == "/api/controls" and isinstance(data, dict):
            errs = set_controls(data)
            return self.send(200, {"controls": read_controls(), "errors": errs})
        if self.path == "/api/reset":
            vals = {c["name"]: c["default"] for c in read_controls() if "default" in c}
            # The camera's default turns low-light boost off, which makes a dim room look black. Keep it on.
            vals["exposure_dynamic_framerate"] = 1
            errs = set_controls(vals)
            return self.send(200, {"controls": read_controls(), "errors": errs})
        self.send(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        pass

if __name__ == "__main__":
    for _ in range(30):  # wait for the camera after a boot or replug
        if os.path.exists(DEV):
            break
        time.sleep(2)
    if os.path.exists(SAVE):
        try:
            print("re-applying saved settings:", set_controls(json.load(open(SAVE))) or "ok")
        except Exception as e:
            print("could not re-apply settings:", e)
    ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
