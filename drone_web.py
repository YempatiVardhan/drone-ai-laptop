"""
drone_web.py - full phone controller for the DW-M3 drone (v2).

The laptop does the AI + flying; your phone's browser is the remote.

Phone screen (turn the phone sideways, tap "Full screen"):
  * live video with detection boxes - tap an object to lock on
  * two virtual joysticks (left: up/down + turn, right: forward/back + sideways)
  * Takeoff, Land, Hover, Give-to-remote, EMERGENCY STOP
  * Follow on/off, follow speed, people-only, vertical follow
  * Camera: lens switch, rotate 180
  * Speed 30/60/100%, headless mode, gyro calibration, pair drone, fix flying status
  * Smooth follow (follow_ctrl.py), reverse-turn option
  * Snapshot (download to phone), video recording (saved on the laptop)
  * Arm gestures (More > Gestures): one arm up = pilot + follow, both up = hover,
    arms stretched out sideways = land. Only the pilot is obeyed; no takeoff gesture.
  * Known people (faces.py): photos in ~/drone_faces/<name>/ -> their name on the video
    (--no-faces turns it off).
  * Find Person (find_search.py): the drone searches the room for one known person - turns in
    steps, checks faces, optionally flies closer, moves on after a full turn - then locks on and
    follows them. Dry run (on at start, --fly turns it off) shows the commands instead of sending
    them. Settings in ~/drone_media/find_settings.json, one log per Find in ~/drone_media.

Setup each time
  1. Drone on. Laptop on FLOW-UFO WiFi. KY UFO app closed.
  2. Windows Mobile Hotspot ON, phone joined to it (phone mobile data OFF).
  3. python drone_web.py          (or double-click drone_web.bat)
  4. Phone browser: http://192.168.137.1:8000
     or the AI Ready School "Drone" tool in Chrome on this laptop
     (it talks to http://127.0.0.1:8000; other websites are refused, see web_access.py)

Safety
  * The laptop only takes control at Takeoff / Calibrate / E-STOP. Before that,
    and after "Remote", the physical remote flies the drone.
  * Follow moves the drone only with a locked target; lost target / frozen video -> hover.
  * Find Person: every stick capped (30 % by default); Emergency stop, Land, Hover, Remote,
    Unlock, the joysticks and a silent page stop it at once; time limit -> hover (or land).
  * Phone page silent for 2 s -> follow off + hover. Joystick packets stop -> sticks centre.
  * Laptop keys in the video window: x = E-STOP, space = hover, q = land + quit.

Detects ALL object types by default ("People only" toggle in the More panel).

"""
import faulthandler
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import cv2
import numpy as np
from ultralytics import YOLO

from drone_control import Drone
from display_utils import BigWindow
from faces import MAX_UPLOAD_BYTES, FaceID, clean_name, label_ascii
from find_search import FindSearch, Move, SearchLog, clean_settings, load_settings, save_settings, settings_spec
from gestures import GestureController
from follow_ctrl import FollowMotion
from web_access import cors_headers, request_allowed

faulthandler.enable()     # a crash inside OpenCV prints where it happened instead of closing silently

URL = "rtsp://192.168.1.1:7070/webcam"
PORT = 8000
HELPER_API = 4          # bumped when the web API changes (the AI Ready School page checks it)
# 4: Find Person search (search/dry_run/would_send in /status, /search/settings, /raw.jpg)
SHOW_WINDOW = "--no-window" not in sys.argv
# --local-only (the packaged app): answer only this laptop. No firewall prompt, and
# the phone controller is off because no other device can reach the page.
LOCAL_ONLY = "--local-only" in sys.argv
SAVE_DIR = os.path.join(os.path.expanduser("~"), "drone_media")

CONF = 0.4
DEADZONE = 0.12
# follow steering lives in follow_ctrl.py (smooth, delay-tolerant; same as the Android app)
RELOCK_SEC = 3.0        # after losing the target, re-lock onto the same-looking object for this long
FREEZE_SEC = 0.7
PHONE_TIMEOUT = 2.0
MANUAL_HOLD = 0.35        # joystick input overrides follow for this long after the last packet


# ================================================================ shared state
class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.jpeg = None
        self.frame_size = (640, 352)
        self.boxes = []
        self.target_id = None
        self.target_size = None
        self.last_target = None         # (cx, cy, h_frac, name, time) of the locked object
        self.lost_frames = 0
        self.follow = False
        self.follow_speed = 0.5         # 0.3 .. 1.0, scales the follow turn/forward speed
        self.people_only = "--person" in sys.argv
        # On by default: follow also climbs/descends to keep the target centred.
        self.vertical = "--no-vertical" not in sys.argv
        self.rotate = False
        self.recording = False
        self.writer = None
        self.last_snapshot = None
        self.mode = "starting"
        self.fps = 0.0
        self.last_phone = 0.0
        self.manual_t = 0.0
        self.find_name = None           # Find Person: who is being searched for (mirrors FS.name)
        # Dry run: Find Person runs fully but its moves are only shown and logged; the drone hovers.
        self.dry_run = "--fly" not in sys.argv
        self.would_send = ""
        self.raw = None                 # last frame without drawings, for photos from the drone camera
        self.log = []

    def note(self, msg):
        print(msg)
        with self.lock:
            self.log = (self.log + [time.strftime("%H:%M:%S ") + msg])[-12:]


S = State()
drone = Drone(speed=1)
drone.on_log = S.note             # drone messages (e.g. why a takeoff was refused) reach the page log
G = GestureController()
F = FaceID()
FM = FollowMotion()
os.makedirs(SAVE_DIR, exist_ok=True)
SEARCH_SETTINGS = os.path.join(SAVE_DIR, "find_settings.json")
FS = FindSearch(load_settings(SEARCH_SETTINGS))
FLOG = SearchLog(SAVE_DIR)


def apply_face_settings():
    F.match = FS.s["match_threshold"]
    F.min_face_px = FS.s["min_face_px"]
    F.memory.confirm_hits = FS.s["confirm_hits"]


apply_face_settings()


def beep(kind):
    """Found / gave up: a sound on the laptop too (best effort, Windows only)."""
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_OK if kind == "found" else winsound.MB_ICONHAND)
    except Exception:
        pass


def flush_search_events():
    for e in FS.take_events():
        S.note("find: " + e)
        FLOG.write(e)


def lock_at(x, y):
    with S.lock:
        hits = [b for b in S.boxes if b["x1"] <= x <= b["x2"] and b["y1"] <= y <= b["y2"]]
        if not hits:
            return None
        b = min(hits, key=lambda b: (b["x2"] - b["x1"]) * (b["y2"] - b["y1"]))
        S.target_id, S.target_size = b["id"], b["h_frac"]
    stop_find("you locked something else")
    S.note(f"LOCKED #{b['id']} {b.get('who') or b['name']}")
    return b


def stop_find(why):
    """Any override (buttons, joysticks, lock, gestures) ends Find Person at once."""
    if FS.active:
        FS.stop(why)
        flush_search_events()
        FLOG.close()
    S.find_name, S.would_send, F.target = None, "", None


def start_find(who):
    who = (who or "").strip()
    if not F.enabled or who not in F.gallery:
        S.note(f"can't find {who}: " + ("turn face recognition on first" if not F.enabled
                                         else "no photos of them in " + F.faces_dir))
        return False
    if not S.dry_run and not (drone.control_on and drone.flying):
        S.note(f"can't search for {who}: take off first (or turn Dry run on to try it on the ground)")
        return False
    stop_find("a new search")
    with S.lock:
        S.target_id, S.follow = None, False      # the search drives until it finds them
    FS.start(who, time.time())
    S.find_name, F.target = who, who
    FLOG.open(who)
    FLOG.write("settings " + json.dumps(FS.s) + (" DRY RUN" if S.dry_run else " FLYING"))
    flush_search_events()
    if S.dry_run:
        S.note("find: DRY RUN - the moves are shown, the drone only hovers")
    return True


def command(name, value=None):
    """All phone buttons and laptop keys end up here."""
    if name == "takeoff":
        if drone.takeoff():
            S.note("takeoff sent (laptop has control) - motors should start within 1 s")
        else:
            S.note("takeoff NOT sent - see the message above (drone connected? lights steady?)")
            return False                  # the page shows the refusal
    elif name == "pair":
        if not drone.pair():
            return False
        S.note("pairing: throttle up, then down - watch the drone's lights turn steady")
    elif name == "fixstatus":
        drone.reset_flying(not drone.flying)
        S.note("status fixed: drone is " + ("FLYING" if drone.flying else "ON THE GROUND"))
    elif name == "reverse":
        FM.reverse_yaw = not FM.reverse_yaw
        S.note("follow turn direction " + ("REVERSED" if FM.reverse_yaw else "normal"))
    elif name == "land":
        S.follow = False; stop_find("you pressed Land")
        if drone.land() is False:         # refused: the reason is already in the log
            return False
        S.note("land")
    elif name == "hover":
        S.follow = False; stop_find("you pressed Hover"); drone.hover(); S.note("hover")
    elif name == "estop":
        S.follow = False; stop_find("EMERGENCY STOP")
        drone.enable_control(); drone.emergency_stop(); S.note("EMERGENCY STOP")
    elif name == "release":
        S.follow = False; stop_find("control given to the remote")
        drone.disable_control(); S.note("control given back to the remote")
    elif name == "calibrate":
        if drone.flying:
            S.note("calibrate only on the ground"); return False
        drone.enable_control(); drone.calibrate(); S.note("gyro calibration - keep drone flat")
    elif name == "follow":
        S.follow = not S.follow; S.note("follow " + ("ON" if S.follow else "OFF"))
    elif name == "unlock":
        S.target_id = None; G.release(); stop_find("unlocked"); S.note("unlocked (gesture pilot released)")
    elif name == "faces":
        if F.enabled:
            F.enabled = False; stop_find("face recognition off"); S.note("face recognition OFF")
        elif F.load(S.note):
            S.note("face recognition ON - " + F.status())
        else:
            S.note(F.status()); return False
    elif name == "reloadfaces":
        F.load(S.note)
        apply_face_settings()
        if S.find_name and S.find_name not in F.gallery:
            stop_find("no photos of them any more")
        S.note("photos reloaded - " + F.status())
        return F.enabled
    elif name == "find":
        if (value or "").strip():
            return start_find(value)
        stop_find("you pressed Stop search"); S.follow = False; drone.hover()
    elif name == "stopsearch":
        stop_find("you pressed Stop search"); S.follow = False; drone.hover()
    elif name == "dryrun":
        stop_find("Dry run switched")             # never turn real moves on in the middle of a search
        S.dry_run = not S.dry_run
        S.note("dry run " + ("ON - Find Person only shows its moves" if S.dry_run
                             else "OFF - Find Person flies the drone"))
    elif name == "searchturn":
        if S.dry_run or not (drone.control_on and drone.flying):
            S.note("test turn: needs a flying drone with Dry run off"); return False
        stop_find("test turn"); S.follow = False
        FS.start_test_turn(time.time()); flush_search_events()
    elif name == "searchreset":
        FS.s = clean_settings({}); save_settings(SEARCH_SETTINGS, FS.s); apply_face_settings()
        S.note("find settings back to the defaults")
    elif name == "openfaces":
        os.makedirs(F.faces_dir, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(F.faces_dir)        # Explorer on this laptop
        S.note("photos folder: " + F.faces_dir + " (one folder per person, named after them)")
    elif name == "gestures":
        try:
            G.set_enabled(not G.enabled)
            S.note("gestures " + ("ON - raise one arm for 2 s to become pilot" if G.enabled else "OFF"))
        except Exception as e:
            G.enabled = False
            S.note(f"gestures unavailable: {e} (run Drone AI once with internet to download the pose model)")
    elif name == "speed":
        drone.set_speed(int(value)); S.note(f"speed {[30, 60, 100][int(value) - 1]}%")
    elif name == "headless":
        S.note("headless " + ("ON" if drone.toggle_headless() else "OFF"))
    elif name == "lens":
        drone.switch_lens(); S.note("lens switched - video reconnecting...")
        if STREAM is not None:
            STREAM.request_reconnect(1.5)
    elif name == "rotate":
        S.rotate = not S.rotate; S.note("rotate 180 " + ("ON" if S.rotate else "OFF"))
    elif name == "followspeed":
        S.follow_speed = max(0.3, min(1.0, float(value)))
    elif name == "people":
        S.people_only = not S.people_only; S.target_id = None
        S.note("detect " + ("people only" if S.people_only else "all objects"))
    elif name == "vertical":
        S.vertical = not S.vertical; S.note("vertical follow " + ("ON" if S.vertical else "OFF"))
    elif name == "snapshot":
        if S.jpeg:
            fn = os.path.join(SAVE_DIR, f"snap_{time.strftime('%Y%m%d_%H%M%S')}.jpg")
            open(fn, "wb").write(S.jpeg)
            S.last_snapshot = S.jpeg
            S.note("snapshot saved: " + os.path.basename(fn))
    elif name == "record":
        S.recording = not S.recording
        if not S.recording and S.writer is not None:
            S.writer.release(); S.writer = None
        S.note("recording " + ("STARTED" if S.recording else f"saved in {SAVE_DIR}"))
    else:
        return False
    return True


def manual_sticks(lx, ly, rx, ry):
    """Phone joysticks: left x = turn, left y = up/down, right x = sideways, right y = fwd/back."""
    if not drone.control_on:
        return False
    vals = [max(-1.0, min(1.0, float(v))) for v in (lx, ly, rx, ry)]
    if any(abs(v) > 0.05 for v in vals):
        S.manual_t = time.time()
        if S.follow:                      # touching a joystick cancels follow
            S.follow = False
            S.note("joystick used - follow OFF")
        if FS.active:
            stop_find("joystick used")
    drone.set_sticks(roll=vals[2], pitch=vals[3], throttle=vals[1], yaw=vals[0])
    return True


# ================================================================ phone page
PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="mobile-web-app-capable" content="yes">
<title>Drone</title><style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent;user-select:none;-webkit-user-select:none}
html,body{margin:0;height:100%;background:#000;color:#fff;font-family:system-ui,sans-serif;overflow:hidden;touch-action:none}
#v{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#000}
.bar{position:absolute;left:0;right:0;display:flex;gap:6px;padding:6px;align-items:center;flex-wrap:wrap;pointer-events:none}
.bar>*{pointer-events:auto}
#top{top:0;background:linear-gradient(#000c,#0000)}
#bottom{bottom:0;justify-content:center;background:linear-gradient(#0000,#000c)}
button{border:0;border-radius:10px;padding:9px 11px;font-size:14px;background:#ffffff26;color:#fff;backdrop-filter:blur(6px)}
button:active{transform:scale(.95);opacity:.7}
button.on{background:#1e88e5}
button.warn{background:#ef6c00}
#estop{background:#d50000;font-weight:800;padding:12px 18px;font-size:16px}
#follow.on{background:#c62828}
#st{flex:1;min-width:150px;font-size:13px;text-shadow:0 1px 2px #000}
#rec.on{background:#d50000}
.stick{position:absolute;bottom:58px;width:150px;height:150px;border-radius:50%;background:#ffffff1a;border:2px solid #ffffff40;touch-action:none}
.stick .knob{position:absolute;left:50%;top:50%;width:60px;height:60px;margin:-30px 0 0 -30px;border-radius:50%;background:#ffffff80}
.stick .lbl{position:absolute;width:100%;top:-18px;text-align:center;font-size:11px;color:#ccc}
#sl{left:16px}#sr{right:16px}
#panel{position:absolute;top:52px;right:8px;width:260px;max-height:calc(100% - 120px);overflow:auto;background:#111e;border-radius:12px;padding:10px;display:none;font-size:13px}
#panel h4{margin:8px 0 4px;color:#90caf9;font-size:12px;text-transform:uppercase}
#panel .row{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:6px;align-items:center}
#panel input[type=range]{width:100%}
#log{position:absolute;left:180px;right:180px;bottom:60px;font-size:11px;color:#ddd;text-align:center;white-space:pre-line;text-shadow:0 1px 2px #000;pointer-events:none}
#warn{position:absolute;inset:0;display:none;align-items:center;justify-content:center;background:#000a;font-size:18px;pointer-events:none}
@media (orientation:portrait){#rot{display:flex!important}}
#rot{position:absolute;inset:0;display:none;align-items:center;justify-content:center;background:#000e;font-size:18px;text-align:center;padding:30px;z-index:9}
</style></head><body>
<img id="v" alt="">
<div id="top" class="bar">
  <span id="st">connecting...</span>
  <button onclick="c('takeoff',null,'Take off now? Area clear?\n\nThe drone lights must be STEADY. If they keep blinking, cancel and use More > Pair drone first.')">Takeoff</button>
  <button onclick="c('land')">Land</button>
  <button onclick="c('hover')">Hover</button>
  <button id="follow" onclick="c('follow')">Follow</button>
  <button onclick="c('unlock')">Unlock</button>
  <button onclick="togglePanel()">&#9881; More</button>
  <button onclick="fs()">Full screen</button>
</div>
<div id="sl" class="stick"><div class="lbl">UP/DOWN + TURN</div><div class="knob"></div></div>
<div id="sr" class="stick"><div class="lbl">FWD/BACK + SIDE</div><div class="knob"></div></div>
<div id="log"></div>
<div id="bottom" class="bar">
  <button onclick="c('lens')">&#128247; Lens</button>
  <button onclick="c('snapshot');setTimeout(()=>window.open('/last.jpg'),400)">Snapshot</button>
  <button id="rec" onclick="c('record')">&#9679; Rec</button>
  <button id="gest2" onclick="c('gestures')">&#9995; Gestures</button>
  <button onclick="c('release',null,'Give control back to the physical remote?')">Remote</button>
  <button id="estop" onclick="c('estop')">EMERGENCY STOP</button>
</div>
<div id="panel">
  <h4>Camera</h4>
  <div class="row"><button id="rotate" onclick="c('rotate')">Rotate 180&deg;</button></div>
  <h4>Flight</h4>
  <div class="row">Speed
    <button id="sp1" onclick="c('speed',1)">30%</button>
    <button id="sp2" onclick="c('speed',2)">60%</button>
    <button id="sp3" onclick="c('speed',3)">100%</button></div>
  <div class="row"><button id="headless" onclick="c('headless')">Headless</button>
    <button class="warn" onclick="c('calibrate',null,'Drone flat and still on the ground?')">Calibrate gyro</button></div>
  <div class="row"><button class="warn" onclick="c('pair',null,'Pair the drone? Drone on the ground, physical remote OFF. Throttle goes full up then full down (motors stay off). Watch the lights turn steady.')">Pair drone (lights blinking?)</button></div>
  <div class="row"><button onclick="c('fixstatus',null,'Correct the flying / on-the-ground status?')">Fix flying status</button>
    <button id="reverse" onclick="c('reverse')">Reverse turn</button></div>
  <h4>Follow</h4>
  <div class="row">Follow speed <b id="fv">50%</b></div>
  <input type="range" min="0.3" max="1" step="0.05" value="0.5" id="fsp" oninput="fv.textContent=Math.round(this.value*100)+'%';c('followspeed',this.value)">
  <div class="row"><button id="people" onclick="c('people')">People only</button>
    <button id="vertical" onclick="c('vertical')">Vertical follow</button></div>
  <h4>Gestures</h4>
  <div class="row"><button id="gest" onclick="c('gestures')">Gestures OFF</button></div>
  <div class="row" style="color:#aaa;line-height:1.5">
    &#9757; One arm up 2 s: become pilot + follow<br>
    &#9757; One arm up 1.5 s (pilot): follow again<br>
    &#128080; Both arms up 1.5 s: hover<br>
    &#8596; Both arms out sideways (T) 2 s: land<br>
    Only the pilot is obeyed. No takeoff gesture. Unlock releases the pilot.</div>
  <h4>Find person</h4>
  <div class="row"><select id="fsel" style="flex:1;padding:8px;border-radius:8px;border:0;background:#333;color:#fff"></select></div>
  <div class="row"><button id="fgo" onclick="findGo()">Find</button>
    <button onclick="c('stopsearch')">Stop search</button>
    <button id="dry" onclick="c('dryrun')">Dry run</button></div>
  <div class="row" id="fst" style="color:#aaa"></div>
</div>
<div id="rot">Turn your phone sideways<br>for the controller</div>
<div id="warn">Lost connection to laptop</div>
<script>
const $=id=>document.getElementById(id);
let fw=640,fh=352,control=false;
function c(n,v,ask){ if(ask&&!confirm(ask))return;
  fetch('/cmd/'+n+(v!==null&&v!==undefined?'?v='+v:''),{method:'POST'}).catch(()=>{}); }
function findGo(){const n=$('fsel').value;if(n)c('find',encodeURIComponent(n));}
let fnames='';
function togglePanel(){const p=$('panel');p.style.display=p.style.display=='block'?'none':'block';}
function fs(){const d=document.documentElement;(d.requestFullscreen||d.webkitRequestFullscreen).call(d)
  .then(()=>screen.orientation&&screen.orientation.lock&&screen.orientation.lock('landscape').catch(()=>{})).catch(()=>{});}
// video: fetch one JPEG after another (works on every phone browser)
(function videoLoop(){
  const img=$('v');let busy=false,lastUrl=null;
  async function next(){
    if(busy)return;busy=true;
    try{const r=await fetch('/frame.jpg?t='+Date.now(),{cache:'no-store'});
      if(r.ok){const b=await r.blob(),u=URL.createObjectURL(b);
        img.onload=()=>{if(lastUrl)URL.revokeObjectURL(lastUrl);lastUrl=u;};img.src=u;}
    }catch(e){}
    busy=false;
  }
  setInterval(next,70);
})();
// tap on video = lock target
$('v').addEventListener('click',e=>{
  const img=$('v'),r=img.getBoundingClientRect(),s=Math.min(r.width/fw,r.height/fh);
  const ox=(r.width-fw*s)/2,oy=(r.height-fh*s)/2;
  const x=(e.clientX-r.left-ox)/s,y=(e.clientY-r.top-oy)/s;
  if(x<0||y<0||x>fw||y>fh)return;
  fetch('/click',{method:'POST',body:JSON.stringify({x:Math.round(x),y:Math.round(y)})});
});
// joysticks
const sticks={sl:[0,0],sr:[0,0]};
function setupStick(id){
  const el=$(id),knob=el.querySelector('.knob');let pid=null;
  function move(e){const r=el.getBoundingClientRect(),R=r.width/2;
    let dx=e.clientX-r.left-R,dy=e.clientY-r.top-R;const d=Math.hypot(dx,dy);
    if(d>R){dx*=R/d;dy*=R/d;}
    knob.style.transform=`translate(${dx}px,${dy}px)`;sticks[id]=[dx/R,-dy/R];}
  el.addEventListener('pointerdown',e=>{pid=e.pointerId;el.setPointerCapture(pid);move(e);e.preventDefault();});
  el.addEventListener('pointermove',e=>{if(e.pointerId===pid)move(e);});
  const end=e=>{if(e.pointerId!==pid)return;pid=null;knob.style.transform='';sticks[id]=[0,0];send(true);};
  el.addEventListener('pointerup',end);el.addEventListener('pointercancel',end);
}
setupStick('sl');setupStick('sr');
let lastActive=false;
function send(force){
  const a=sticks.sl,b=sticks.sr,active=[...a,...b].some(v=>Math.abs(v)>0.05);
  if(active||force||lastActive){
    fetch('/sticks',{method:'POST',body:JSON.stringify({lx:a[0],ly:a[1],rx:b[0],ry:b[1]})}).catch(()=>{});}
  lastActive=active;
}
setInterval(send,80);
// status
async function poll(){
  try{const s=await (await fetch('/status')).json();
    fw=s.w;fh=s.h;control=s.control;
    $('st').textContent=(s.control?'LAPTOP CONTROL':'REMOTE CONTROL')+' | '+s.mode+' | '+s.fps.toFixed(0)+' FPS';
    $('follow').className=s.follow?'on':'';$('follow').textContent=s.follow?'Follow ON':'Follow';
    $('rec').className=s.recording?'on':'';$('rec').innerHTML=s.recording?'&#9632; Stop rec':'&#9679; Rec';
    ['sp1','sp2','sp3'].forEach((id,i)=>$(id).className=s.speed==i+1?'on':'');
    $('headless').className=s.headless?'on':'';$('people').className=s.people?'on':'';
    $('vertical').className=s.vertical?'on':'';
    $('reverse').className=s.reverse?'on':'';
    if(s.pairing)$('st').textContent+=' | PAIRING';
    if(!s.linked)$('st').textContent+=' | NO DRONE LINK';
    $('gest').className=s.gestures?'on':'';$('gest').textContent=s.gestures?'Gestures ON':'Gestures OFF';
    $('gest2').className=s.gestures?'on':'';$('gest2').innerHTML=s.gestures?'&#9995; Gestures ON':'&#9995; Gestures';
    if(s.gestures)$('st').textContent+=' | '+s.gstatus;$('rotate').className=s.rotate?'on':'';
    document.querySelectorAll('.stick').forEach(el=>el.style.opacity=s.control?1:.35);
    if(s.video_age>2)$('st').textContent+=' | NO VIDEO '+s.video_age+'s';
    const names=(s.face_names||[]).join('\n');
    if(names!==fnames){fnames=names;const sel=$('fsel'),keep=sel.value;sel.innerHTML='';
      (s.face_names||[]).forEach(n=>sel.add(new Option(n,n)));if(keep)sel.value=keep;}
    $('dry').className=s.dry_run?'on':'';$('dry').textContent=s.dry_run?'Dry run ON':'Dry run OFF';
    const f=s.search||{};
    $('fst').textContent=f.active?(f.state+' '+f.name+' - '+f.left_sec+' s left'):(f.message||'No one with photos? Add them on the AI Ready School Drone page.');
    if(f.active)$('st').textContent+=' | FIND '+f.name+(s.dry_run?' (dry run)':'');
    $('log').textContent=s.log.slice(-3).join('\n');$('warn').style.display='none';
  }catch(e){$('warn').style.display='flex';}
  setTimeout(poll,400);
}
poll();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors(self):
        for k, v in cors_headers(self.headers.get("Origin"), self.headers.get("Host")):
            self.send_header(k, v)

    def _allowed(self):
        """Refuse other websites (see web_access.py). Answers 403 and returns False."""
        if request_allowed(self.headers.get("Origin"), self.headers.get("Host")):
            return True
        self._send(403, json.dumps({"ok": False, "error": "origin not allowed"}))
        return False

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        # CORS / Chrome local-network preflight from the AI Ready School page
        if not request_allowed(self.headers.get("Origin"), self.headers.get("Host")):
            self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        if not self._allowed():
            return
        path = self.path.split("?")[0]
        if path == "/test":
            # quick check page: if this shows the video, the stream works on the phone
            self._send(200, '<html><body style="margin:0;background:#000"><img src="/video" style="width:100%"></body></html>',
                       "text/html")
            return
        if path == "/":
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif path == "/status":
            S.last_phone = time.time()
            with S.lock:
                body = json.dumps(dict(
                    helper=HELPER_API, follow_speed=S.follow_speed,
                    mode=S.mode, follow=S.follow, fps=S.fps, w=S.frame_size[0], h=S.frame_size[1],
                    log=S.log, control=drone.control_on, flying=drone.flying, speed=drone.speed,
                    headless=drone.headless, people=S.people_only, vertical=S.vertical,
                    gestures=G.enabled, gstatus=G.status(),
                    reverse=FM.reverse_yaw, pairing=drone.pairing, linked=drone.connected,
                    rotate=S.rotate, recording=S.recording,
                    faces=F.enabled, face_names=F.names, face_counts=F.counts,
                    find=S.find_name or "", fstatus=F.status(),
                    search=dict(FS.info(time.time()), active=FS.active), dry_run=S.dry_run,
                    would_send=S.would_send,
                    video_age=round(time.time() - STREAM.t, 1) if STREAM and STREAM.t else -1))
            self._send(200, body)
        elif path == "/frame.jpg":
            S.last_phone = time.time()
            if S.jpeg:
                self._send(200, S.jpeg, "image/jpeg")
            else:
                self._send(503, "no frame", "text/plain")
        elif path == "/raw.jpg":
            # the drone camera's picture without boxes, for Add person > Drone camera
            raw = S.raw
            if raw is None:
                self._send(503, "no frame", "text/plain")
            else:
                self._send(200, cv2.imencode(".jpg", raw, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes(),
                           "image/jpeg")
        elif path == "/search/settings":
            self._send(200, json.dumps(settings_spec(FS.s)))
        elif path == "/last.jpg":
            if S.last_snapshot:
                self._send(200, S.last_snapshot, "image/jpeg")
            else:
                self._send(404, "no snapshot yet", "text/plain")
        elif path == "/video":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while True:
                    jpg = S.jpeg
                    if jpg:
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                    time.sleep(0.07)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
        else:
            self._send(404, "{}")

    def do_POST(self):
        if not self._allowed():
            return
        S.last_phone = time.time()
        path, _, query = self.path.partition("?")
        if path.startswith("/cmd/"):
            value = (parse_qs(query).get("v") or [None])[0]     # names may hold spaces (%20)
            try:
                ok = command(path[5:], value)
            except Exception as e:
                S.note(f"command error: {e}"); ok = False
            self._send(200 if ok else 400, json.dumps({"ok": ok}))
        elif path == "/sticks":
            p = self._body()
            ok = manual_sticks(p.get("lx", 0), p.get("ly", 0), p.get("rx", 0), p.get("ry", 0))
            self._send(200, json.dumps({"ok": ok}))
        elif path in ("/faces/add", "/faces/remove"):
            # Photos sent from the app's Add person dialog, and Remove person.
            name = (parse_qs(query).get("name") or [""])[0]
            if path == "/faces/add":
                n = int(self.headers.get("Content-Length", 0) or 0)
                if n > MAX_UPLOAD_BYTES:
                    self._send(413, json.dumps({"ok": False, "error": "photo bigger than 12 MB"}))
                    return
                ok, msg = F.add_photo(name, self.rfile.read(n) if n else b"", S.note)
                if ok:
                    S.note(f"photo added for {clean_name(name)} ({msg}) - " + F.status())
            else:
                ok, msg = F.remove_person(name)
                if ok:
                    if S.find_name and S.find_name == clean_name(name):
                        stop_find("they were removed")
                    S.note(f"removed {clean_name(name)} and their photos")
            self._send(200 if ok else 400, json.dumps({"ok": ok, "error": None if ok else msg,
                                                       "note": msg if ok else None}))
        elif path == "/search/settings":
            FS.s = clean_settings(self._body(), FS.s)
            save_settings(SEARCH_SETTINGS, FS.s)
            apply_face_settings()
            S.note("find settings saved")
            self._send(200, json.dumps(settings_spec(FS.s)))
        elif path == "/click":
            p = self._body()
            try:
                b = lock_at(int(p["x"]), int(p["y"]))
            except Exception:
                b = None
            self._send(200, json.dumps({"locked": b["id"] if b else None}))
        else:
            self._send(404, "{}")


def laptop_ips():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    ips = [ip for ip in ips if not ip.startswith(("127.", "169.254.", "192.168.1."))]
    return sorted(ips, key=lambda ip: (not ip.startswith("192.168.137."), ip))


# ================================================================ video
class LatestFrame:
    """Newest frame from the drone. Uses read timeouts so a dead stream can never
    hang it, and reconnects when the video stops (e.g. after a lens switch)."""

    def __init__(self, url):
        self.url, self.frame, self.t, self.running = url, None, 0.0, True
        self.cap, self.opened_t, self.reconnect_at = None, 0.0, 0.0
        threading.Thread(target=self._loop, daemon=True).start()

    def request_reconnect(self, delay=1.5):
        self.reconnect_at = time.time() + delay

    def _open(self):
        if self.cap is not None:
            self.cap.release()
        params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 4000]
        if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
            params += [cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2000]
        self.cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG, params)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.opened_t = time.time()

    def _loop(self):
        self._open()
        while self.running:
            if self.reconnect_at and time.time() >= self.reconnect_at:
                self.reconnect_at = 0.0
                print("video: reconnecting (lens switch)...")
                self._open()
            ok, f = self.cap.read() if self.cap.isOpened() else (False, None)
            if ok:
                self.frame, self.t = f, time.time()
            else:
                time.sleep(0.05)
                if time.time() - max(self.t, self.opened_t) > 2.5:
                    print("video: no frames - reconnecting...")
                    self._open()

    def stop(self):
        self.running = False
        if self.cap is not None:
            self.cap.release()


STREAM = None


def view_transform(frame):
    """Optional 180-degree rotation. Detection runs on what the phone sees."""
    if S.rotate:
        frame = cv2.rotate(frame, cv2.ROTATE_180)
    return frame


def relock(target, boxes, W, H):
    """Keep following the same object when the tracker gives it a new ID
    (after turning, a short occlusion or fast movement)."""
    if S.target_id is None:
        S.last_target, S.lost_frames = None, 0
        return None
    if target is not None:
        cx, cy = (target["x1"] + target["x2"]) / 2, (target["y1"] + target["y2"]) / 2
        S.last_target, S.lost_frames = (cx, cy, target["h_frac"], target["name"], time.time()), 0
        return target
    S.lost_frames += 1
    lt = S.last_target
    if lt is None or time.time() - lt[4] > RELOCK_SEC:
        return None
    best, best_d = None, 0.3 * W
    for b in boxes:
        if b["name"] != lt[3]:
            continue
        bx, by = (b["x1"] + b["x2"]) / 2, (b["y1"] + b["y2"]) / 2
        d = ((bx - lt[0]) ** 2 + (by - lt[1]) ** 2) ** 0.5
        if d < best_d and 0.55 < b["h_frac"] / max(lt[2], 1e-3) < 1.8:
            best, best_d = b, d
    if best is None:
        return None
    old = S.target_id
    S.target_id = best["id"]
    F.memory.carry(old, best["id"], time.time())
    if G.pilot_id == old:
        G.pilot_id = best["id"]          # gesture pilot follows the new ID too
    S.note(f"re-locked #{old} -> #{best['id']}")
    return best


def handle_gesture(ev, boxes):
    """Turn an accepted gesture into an action (only the pilot's gestures get here)."""
    kind = ev[0]
    if kind in ("claim", "follow"):
        stop_find("a gesture pilot took over")
        b = next((b for b in boxes if b["id"] == ev[1]), None)
        if b:
            with S.lock:
                S.target_id, S.target_size = b["id"], b["h_frac"]
        S.follow = True
        S.note(f"gesture: {'pilot #' + str(ev[1]) + ' claimed, ' if kind == 'claim' else ''}FOLLOW")
        if not drone.control_on:
            S.note("(drone moves only after Takeoff from the phone)")
    elif kind == "hover":
        command("hover"); S.note("gesture: HOVER")
    elif kind == "land":
        if drone.flying:
            command("land"); S.note("gesture: LAND")
        else:
            S.note("gesture: land ignored (not flying)")
    elif kind == "pilot_lost":
        S.follow = False
        S.note("gesture pilot out of view 10 s - released, hovering")


def clamp(v, m):
    return max(-m, min(m, v))


def drive(yaw, pitch, thr, find, now, kind="move"):
    """Send sticks - or, for Find Person in Dry run, only show and log them (the drone hovers)."""
    if find:
        FLOG.command(Move(kind, yaw, pitch, thr), S.dry_run, now)
        if S.dry_run:
            S.would_send = f"{kind}: turn {yaw:+.2f}  forward {pitch:+.2f}  up {thr:+.2f}"
            drone.hover()
            return
    S.would_send = ""
    drone.set_sticks(pitch=pitch, throttle=thr, yaw=yaw, full_range=True)


def lock_found(b):
    with S.lock:
        S.target_id, S.target_size = b["id"], b["h_frac"]
    S.last_target = None
    S.follow = True


def end_find():
    """Find Person ended by itself: time limit, last round, or the test turn finished."""
    result = FS.result
    FLOG.close()
    S.find_name, F.target, S.would_send = None, None, ""
    if result in ("timed_out", "gave_up"):
        S.follow = False
        beep("end")
        if FS.s["auto_land"] and drone.flying and drone.control_on and not S.dry_run:
            command("land")


def dz(v):
    return 0.0 if abs(v) < DEADZONE else v


def on_mouse(event, x, y, flags, _):
    if event == cv2.EVENT_LBUTTONDOWN:
        lock_at(x, y)
    elif event == cv2.EVENT_RBUTTONDOWN:
        command("unlock")


# ================================================================ main loop
def main():
    print("Loading YOLO model...")
    model = YOLO("yolo11n.pt")

    # Gestures start ON (there is no takeoff gesture; buttons always win).
    if "--no-gestures" not in sys.argv:
        try:
            print("Loading pose model for gestures...")
            G.set_enabled(True)
            S.note("gestures ON - raise one arm for 2 s to become pilot")
        except Exception as e:
            G.enabled = False
            S.note(f"gestures unavailable: {e} (run Drone AI once with internet to download the pose model)")

    if "--no-faces" not in sys.argv:
        print("Loading known faces...")
        F.load(S.note)
        S.note("known people: " + F.status())

    if not drone.start():
        print("No reply from drone control port - check WiFi / close the phone app.")
    print("Physical remote still in control. Laptop takes over at Takeoff / Calibrate / E-STOP.")

    server = ThreadingHTTPServer(("127.0.0.1" if LOCAL_ONLY else "0.0.0.0", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ips = [] if LOCAL_ONLY else laptop_ips()
    print("\n" + "=" * 60)
    if ips:
        print("  On your phone open (type it exactly, no spaces):")
        for ip in ips:
            print(f"      http://{ip}:{PORT}")
    elif not LOCAL_ONLY:
        print("  No phone link (fine for the AI Ready School page). For the phone controller,")
        print("  turn on Windows Mobile Hotspot, then restart this script.")
    print(f"  AI Ready School: open the Drone tool in Chrome on THIS laptop")
    print(f"  (it connects to http://127.0.0.1:{PORT} by itself).")
    print(f"  Snapshots / recordings are saved in {SAVE_DIR}")
    print("=" * 60 + "\n")

    win = BigWindow("drone web", on_left_click=lambda x, y: lock_at(x, y),
                    on_right_click=lambda x, y: command("unlock")) if SHOW_WINDOW else None
    HELP = "t takeoff  l land  f follow  space hover  g gestures  p pair  c lens  s snap  r remote  v full  x E-STOP  q quit"

    global STREAM
    stream = STREAM = LatestFrame(URL)
    frames, t0 = 0, time.time()
    try:
        while True:
            raw = stream.frame
            if raw is None:
                if FS.active and FS.expire(time.time()):     # the time limit runs on without video
                    flush_search_events(); end_find()
                if time.time() - S.manual_t > MANUAL_HOLD and not drone.pairing:
                    drone.hover()
                S.mode = "laptop is not getting video from the drone"
                blank = np.zeros((352, 640, 3), np.uint8)
                cv2.putText(blank, "Laptop: waiting for drone video...", (20, 160),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
                cv2.putText(blank, "Check laptop is on FLOW-UFO WiFi, phone app closed", (20, 195),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 200, 255), 1)
                S.jpeg = cv2.imencode(".jpg", blank)[1].tobytes()   # phone sees this instead of black
                if win:
                    if win.show(blank, "Waiting for drone video...", HELP) == ord("q"):
                        break
                    time.sleep(0.03)
                else:
                    time.sleep(0.03)
                continue

            frame = view_transform(raw.copy())
            H, W = frame.shape[:2]
            frozen = time.time() - stream.t > FREEZE_SEC
            phone_ok = S.last_phone == 0 or time.time() - S.last_phone < PHONE_TIMEOUT
            manual = time.time() - S.manual_t < MANUAL_HOLD

            res = model.track(frame, persist=True, conf=CONF, verbose=False,
                              tracker="bytetrack.yaml", classes=[0] if S.people_only else None)[0]
            boxes = []
            if res.boxes is not None and res.boxes.id is not None:
                for xyxy, tid, cls in zip(res.boxes.xyxy.tolist(), res.boxes.id.int().tolist(),
                                          res.boxes.cls.int().tolist()):
                    x1, y1, x2, y2 = map(int, xyxy)
                    boxes.append(dict(id=tid, name=model.names[cls], x1=x1, y1=y1, x2=x2, y2=y2,
                                      h_frac=(y2 - y1) / H))
            S.raw = frame.copy()          # before anything is drawn on it
            with S.lock:
                S.boxes, S.frame_size = boxes, (W, H)
            for tid, who in F.update(frame, boxes).items():
                for b in boxes:
                    if b["id"] == tid:
                        b["who"] = who
            for ev in G.update(frame, boxes, H):
                handle_gesture(ev, boxes)
            target = next((b for b in boxes if b["id"] == S.target_id), None)
            target = relock(target, boxes, W, H)

            # ---- Find Person: the search decides, this loop does it (or only shows it in Dry run)
            now = time.time()
            find_move = None
            if FS.active and not phone_ok:
                stop_find("the page stopped answering"); S.follow = False
            elif FS.active:
                if FS.state == "found" and target is None:
                    hit = next((b for b in boxes if b.get("who") == FS.name), None)
                    if hit:                       # recognised again under a new track ID
                        lock_found(hit); target = hit
                for tid, small, who, score in F.observed:
                    FLOG.write(f"face #{tid}: " + ("too small" if small else f"{who or '?'} score {score:.2f}"))
                found_before = FS.found_at
                find_move = FS.tick(now, W, H, [b for b in boxes if b["name"] == "person"],
                                    F.observed, target is not None)
                if FS.state == "found" and FS.found_at != found_before:
                    hit = next((b for b in boxes if b["id"] == FS.found_id), None)
                    if hit:
                        lock_found(hit); target = hit
                    beep("found")
                flush_search_events()
                if not FS.active:
                    end_find()

            for b in boxes:
                locked = target is not None and b["id"] == target["id"]
                color = (0, 0, 255) if locked else (0, 200, 0)
                cv2.rectangle(frame, (b["x1"], b["y1"]), (b["x2"], b["y2"]), color, 3 if locked else 1)
                label = label_ascii(b["who"]) if b.get("who") else b["name"]
                cv2.putText(frame, f"#{b['id']} {label}", (b["x1"], max(15, b["y1"] - 5)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2 if locked else 1)
            cv2.drawMarker(frame, (W // 2, H // 2), (255, 255, 255), cv2.MARKER_CROSS, 20, 1)
            G.draw(frame, cv2)
            F.draw(frame, cv2)

            yaw = pitch = thr = 0.0
            if target:
                cx, cy = (target["x1"] + target["x2"]) / 2, (target["y1"] + target["y2"]) / 2
                cv2.line(frame, (W // 2, H // 2), (int(cx), int(cy)), (0, 0, 255), 2)
            if S.follow and target and not frozen and not manual:
                yaw, pitch, thr, runaway = FM.compute(
                    (target["x1"], target["y1"], target["x2"], target["y2"]),
                    S.target_size, W, H, S.follow_speed, S.vertical)
                if runaway:
                    S.follow = False
                    S.note("target keeps escaping - follow stopped (wrong way? More > Reverse turn)")
            else:
                FM.reset()
            find_follow = FS.active and FS.state == "found"
            if find_follow:                       # Find Person's follow stays under its speed cap too
                cap = FS.s["max_speed"]
                yaw, pitch, thr = clamp(yaw, cap), clamp(pitch, cap), clamp(thr, cap)

            if S.follow and not phone_ok:
                S.follow = False
                S.note("phone not responding - follow OFF, hovering")

            if manual:
                mode = "MANUAL (joysticks)"
            elif S.follow and target and not frozen:
                drive(yaw, pitch, thr, find_follow, now, "follow")
                mode = f"FOLLOWING #{target['id']}" + (f" {label_ascii(target['who'])}" if target.get("who") else "")
            elif find_move is not None and find_move.kind == "move" and not frozen:
                drive(find_move.yaw, find_move.pitch, find_move.throttle, True, now)
                mode = label_ascii(FS.label(now))
            else:
                if not drone.pairing:
                    drone.hover()
                if FS.active:
                    FLOG.command(Move(), S.dry_run, now)
                    S.would_send = "hover" if S.dry_run else ""
                if frozen:
                    mode = "VIDEO FROZEN - hovering"
                elif FS.active:
                    mode = label_ascii(FS.label(now))
                elif S.follow and S.target_id is not None:
                    mode = f"TARGET #{S.target_id} LOST - hovering"
                elif S.follow:
                    mode = "FOLLOW ON - tap a target"
                elif target:
                    mode = f"LOCKED #{target['id']}" + (f" {label_ascii(target['who'])}" if target.get("who") else "") + " - press Follow"
                else:
                    mode = "tap an object to lock"
            if FS.active:
                mode += "  [DRY RUN]" if S.dry_run else ""
                cv2.putText(frame, label_ascii(FS.label(now)), (8, H - 12),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
                if S.dry_run and S.would_send:
                    cv2.putText(frame, "DRY RUN - would send " + S.would_send, (8, H - 30),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 200, 255), 1)
            S.mode = mode

            frames += 1
            if time.time() - t0 >= 1:
                S.fps, frames, t0 = frames / (time.time() - t0), 0, time.time()
            if S.recording:
                cv2.circle(frame, (W - 15, 15), 6, (0, 0, 255), -1)
                if S.writer is None:
                    fn = os.path.join(SAVE_DIR, f"rec_{time.strftime('%Y%m%d_%H%M%S')}.mp4")
                    S.writer = cv2.VideoWriter(fn, cv2.VideoWriter_fourcc(*"mp4v"), max(5, S.fps or 10), (W, H))
                S.writer.write(frame)

            ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            if ok:
                S.jpeg = jpg.tobytes()

            if win:
                status = (("" if drone.connected else "NO DRONE LINK  |  ")
                          + ("LAPTOP CONTROL" if drone.control_on else "REMOTE CONTROL")
                          + ("  |  PAIRING" if drone.pairing else "")
                          + f"  |  {mode}  |  {S.fps:.0f} FPS"
                          + (f"  |  {G.status()}" if G.enabled else ""))
                key = win.show(frame, status, HELP)
                keymap = {ord("x"): "estop", ord(" "): "hover", ord("t"): "takeoff",
                          ord("l"): "land", ord("f"): "follow", ord("r"): "release",
                          ord("c"): "lens", ord("s"): "snapshot", ord("g"): "gestures",
                          ord("p"): "pair"}
                if key == ord("q"):
                    break
                if key in keymap:
                    command(keymap[key])
    except KeyboardInterrupt:
        print("\nCtrl+C")
    finally:
        print("Shutting down...")
        S.follow = False
        if drone.control_on and drone.flying:
            drone.land()
            time.sleep(1.5)
        if S.writer is not None:
            S.writer.release()
        drone.stop()
        stream.stop()
        server.shutdown()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
